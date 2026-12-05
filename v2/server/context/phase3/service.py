"""Compose DTO -> frozen signed Phase 2 v1 -> durable inbox. No SMTP/API calls."""

import base64
import re
from phase2.send_limits import ATTACHMENT_BYTES, EXTENDED
from phase2.request import Policy, Rejected, canonical, digest, make_payload, sign, verify, validate_attachment_type
from phase3.errors import ApiError, check
from phase3.inbox import identifier


class ProducerService:
    def __init__(self, inbox, config, signing_key, *, key_id="phase3-test-v1", reply_contexts=None, can_submit=None, reply_resolver=None):
        check(isinstance(config, Policy) and len(signing_key) >= 32, "POLICY_CONFIGURATION")
        check(config.queue_account_id == "nas-queue", "QUEUE_CONFIGURATION")
        self.inbox, self.config = inbox, config
        self.keys, self.key_id = {key_id: signing_key}, key_id
        self.contexts = dict(reply_contexts or {})  # Synthetic fixture aliases, no Gmail lookup.
        self.can_submit = can_submit or (lambda: True)
        self.reply_resolver = reply_resolver

    def normalize(self, data):
        fields = {"sender_account_id", "history_account_id", "to", "cc", "bcc", "subject", "text", "html", "attachments", "reply_context_alias"}
        check(isinstance(data, dict) and set(data) <= fields)
        check(isinstance(data.get("sender_account_id"), str) and data["sender_account_id"] in self.config.senders, "SENDER_NOT_ALLOWED")
        check(data.get("history_account_id") == self.config.history_account_id, "HISTORY_ACCOUNT")
        normalized = dict(data)
        for name in ("to", "cc", "bcc"):
            value = data.get(name, [])
            check(isinstance(value, list) and all(isinstance(x, str) and x in self.config.recipients for x in value), "RECIPIENT_NOT_ALLOWED")
            check(len(value) == len(set(value)), "DUPLICATE_RECIPIENT")
            normalized[name] = value[:]
        check(1 <= sum(len(normalized[n]) for n in ("to", "cc", "bcc")) <= 20, "RECIPIENT_COUNT")
        if self.config.smtp_trial:
            check(len(normalized["to"]) == 1 and not normalized["cc"] and not normalized["bcc"]
                  and normalized["to"][0] in self.config.recipients, "REQUEST_POLICY_REJECTED")
        subject = data.get("subject")
        check(isinstance(subject, str) and len(subject.encode("utf-8")) <= 998
              and all(ord(c) >= 32 and ord(c) != 127 for c in subject), "SUBJECT_INVALID")
        for name, default in (("text", ""), ("html", None)):
            value = data.get(name, default)
            check((name == "html" and value is None) or (isinstance(value, str) and len(value.encode("utf-8")) <= 65536), "BODY_SIZE")
            normalized[name] = value
        attachments = data.get("attachments", [])
        check(isinstance(attachments, list) and len(attachments) <= 10, "ATTACHMENTS_INVALID")
        files, normalized_files, total = [], [], 0
        for item in attachments:
            check(isinstance(item, dict) and set(item) <= ({"name", "data_b64", "mime_type", "content_id"} if EXTENDED else {"name", "data_b64", "mime_type"}) and {"name", "data_b64"} <= set(item), "ATTACHMENTS_INVALID")
            name = item["name"]
            check(isinstance(name, str) and 0 < len(name.encode("utf-8")) <= 255
                  and name not in {".", ".."} and not any(c in name for c in "/\\:")
                  and all(ord(c) >= 32 and ord(c) != 127 for c in name), "ATTACHMENT_NAME")
            mime_type = item.get("mime_type")
            if "mime_type" in item:
                try:
                    validate_attachment_type(mime_type, name)
                except Rejected:
                    raise ApiError(400, "ATTACHMENT_TYPE") from None
            try:
                check(isinstance(item["data_b64"], str) and len(item["data_b64"]) <= (ATTACHMENT_BYTES+2)//3*4, "ATTACHMENT_SIZE")
                raw = base64.b64decode(item["data_b64"], validate=True)
            except (ValueError, TypeError):
                raise ApiError(400, "ATTACHMENTS_INVALID") from None
            total += len(raw)
            check(total <= ATTACHMENT_BYTES, "ATTACHMENT_SIZE")
            cid = item.get('content_id')
            if 'content_id' in item:
                check(EXTENDED and isinstance(cid,str) and re.fullmatch(r"[A-Za-z0-9_.@+-]{1,200}",cid)
                      and isinstance(mime_type,str) and mime_type.lower().startswith('image/') and normalized['html'] is not None,'INLINE_MIME_UNSUPPORTED')
            files.append((name, raw, mime_type, cid) if cid else (name, raw, mime_type) if mime_type is not None else (name, raw))
            normalized_files.append({"name": name, "data_b64": base64.b64encode(raw).decode(),
                                     **({"mime_type": mime_type} if mime_type is not None else {}), **({"content_id":cid} if cid else {})})
        if EXTENDED:
            ids=[f['content_id'] for f in normalized_files if 'content_id' in f]
            refs=set(re.findall(r'\bcid:([^\s"\'<>);]+)',normalized['html'] or '',re.I))
            check(len(ids)==len(set(ids)) and set(ids)==refs,'INLINE_MIME_UNSUPPORTED')
        normalized["attachments"] = normalized_files
        alias = data.get("reply_context_alias")
        check(alias is None or (isinstance(alias, str) and alias in self.contexts), "REPLY_CONTEXT")
        normalized["reply_context_alias"] = alias
        context = dict(self.contexts[alias]) if alias else {}
        if context:
            check(subject == context["subject"], "REPLY_SUBJECT")
        return normalized, files, context

    def prepare(self, operation, principal, data, *, _source_verified=False, record_source=None):
        identifier(operation)
        alias = data.get('reply_context_alias') if isinstance(data, dict) else None
        if isinstance(alias,str) and alias.startswith('reply-compose-v1.'):
            check(_source_verified is True, 'REPLY_CONTEXT_INVALID')
        if alias and self.reply_resolver:
            try:
                # The ID-bound source path already built this DTO from the
                # verified MIME. Authenticate its reply headers without another
                # MIME download/content comparison. This flag is server-only.
                self.contexts[alias] = self.reply_resolver.resolve(alias, data, existing=_source_verified is True or self.inbox.row(operation) is not None)
            except ApiError:
                raise
            except Exception:
                raise ApiError(409, 'REPLY_CONTEXT_INVALID') from None
        normalized, files, context = self.normalize(data)
        input_digest = digest(canonical({"dto": normalized, "context": context}))

        def build():
            check(self.can_submit() is True, "SEND_DISABLED_BY_MODE", 409)
            payload = make_payload(now=int(self.inbox.clock()), lifetime=600,
                sender_account_id=normalized["sender_account_id"], history_account_id=self.config.history_account_id,
                sender=self.config.senders[normalized["sender_account_id"]],
                to=normalized["to"], cc=normalized["cc"], bcc=normalized["bcc"], subject=normalized["subject"],
                text=normalized["text"], html=normalized["html"], attachments=files,
                thread_id=context.get("thread_id"), parent_id=context.get("parent_id"), references=context.get("references", ()))
            wire = sign(payload, self.keys[self.key_id], self.key_id)
            return verify(wire, self.keys, self.config, self.inbox.clock()), wire

        try:
            row = self.inbox.prepare(operation, input_digest, principal.session_tag, build, record_source=record_source)
            return self.summary(row)
        except Rejected:
            raise ApiError(400, "REQUEST_POLICY_REJECTED") from None

    def commit(self, operation, principal, body):
        check(isinstance(body, dict) and set(body) == {"revision", "digest"}
              and type(body["revision"]) is int and body["revision"] == 1, "REVISION_INVALID")
        check(isinstance(body["digest"], str) and len(body["digest"]) == 64, "DIGEST_INVALID")
        def validate(wire):
            check(self.can_submit() is True, "SEND_DISABLED_BY_MODE", 409)
            return verify(wire, self.keys, self.config, self.inbox.clock())
        try:
            row = self.inbox.commit(identifier(operation), principal.session_tag, body["digest"],
                validate)
            return self.summary(row)
        except Rejected:
            raise ApiError(409, "REQUEST_EXPIRED_OR_REJECTED") from None

    def status(self, operation):
        row = self.inbox.row(operation)
        check(row is not None, "NOT_FOUND", 404)
        return self.summary(row)

    @staticmethod
    def summary(row):
        # No MIME, recipients, body, token or raw exception in status responses.
        state = row["worker_state"] or {"PREPARED": "PREPARED", "READY": "ACCEPTED", "LEASED": "ACCEPTED",
            "INGESTED": "ACCEPTED", "REJECTED": "FAILED", "CANCELLED": "CANCELLED"}[row["state"]]
        return {"operation_id": row["operation_id"], "job_id": row["job_id"], "revision": 1,
                "digest": row["request_digest"], "state": state, "receipt_state": row["state"],
                "worker_state": row["worker_state"], "worker_updated": row["worker_updated"],
                "smtp_attempts": row["smtp_attempts"], "expires_at": row["expires"]}
