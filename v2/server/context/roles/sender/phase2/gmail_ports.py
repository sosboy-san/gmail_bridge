"""Replaceable Gmail queue/history ports. Constructors never contact Google."""

import base64
from email import policy
from email.parser import BytesHeaderParser, BytesParser
import json
import re
import uuid

from phase2.gmail_journal import GmailJournal
from phase2.gmail_transport import GmailClient, GmailError
from phase2.history_content import same_history_message
from phase2.ports import HistoryConflict, HistoryFailure, HistoryRecord, QueueItem
from phase2.queue_mime import decode_queue_mime, encode_queue_mime
from phase2.request import MAX_REQUEST, Rejected, canonical, digest, verify


QUEUE_LABEL = "Send Bridge/Queue"
HISTORY_LABEL = "Send Bridge/Sent"
REMOTE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def checked_job(job):
    try:
        if uuid.UUID(job).hex != job:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise HistoryConflict("INVALID_REMOTE_JOB_ID") from None
    return job


def _encoded(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _history_fingerprint(record, required_labels):
    return digest(canonical({"content": record.content_digest, "thread": record.thread_id,
                             "labels": sorted(required_labels)}))


class _MailboxPort:
    kind = None

    def __init__(self, client, journal, role):
        if client.role != role:
            raise ValueError("Gmail role mismatch")
        self.client, self.journal = client, journal
        self.account_id, self.mailbox = client.account_id, client.mailbox
        journal.bind(self.account_id, self.mailbox)
        self._known_labels = {}

    def _labels(self):
        response = self.client.request("GET", "labels")
        labels = response.get("labels", [])
        if not isinstance(labels, list) or len(labels) > 10000:
            raise HistoryFailure("LABEL_RESPONSE_INVALID")
        self._known_labels = {item["name"]: item["id"] for item in labels
                              if isinstance(item, dict) and isinstance(item.get("name"), str)
                              and isinstance(item.get("id"), str)}
        return self._known_labels

    def _label_id(self, name, *, create=False):
        labels = self._labels()
        if name in labels:
            return labels[name]
        if not create:
            return None
        response = self.client.request("POST", "labels", body={"name": name,
                    "labelListVisibility": "labelShow", "messageListVisibility": "show"})
        if not isinstance(response.get("id"), str):
            raise HistoryFailure("LABEL_CREATE_UNCONFIRMED")
        self._known_labels[name] = response["id"]
        return response["id"]

    def _message(self, message_id):
        if not isinstance(message_id, str) or not REMOTE_ID.fullmatch(message_id):
            raise HistoryFailure("REMOTE_ID_INVALID")
        got = self.client.request("GET", "messages/" + message_id, params={"format": "raw"})
        try:
            if got.get("id") != message_id:
                raise ValueError()
            encoded = got["raw"]
            if not isinstance(encoded, str) or len(encoded) > MAX_REQUEST * 3:
                raise ValueError()
            raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
            if not isinstance(got["threadId"], str) or not REMOTE_ID.fullmatch(got["threadId"]):
                raise ValueError()
            if not isinstance(got.get("labelIds", []), list):
                raise ValueError()
            return got, raw
        except (ValueError, KeyError, TypeError):
            raise HistoryFailure("MESSAGE_RESPONSE_INVALID") from None

    def _list_ids(self, *, query=None, label_id=None, limit=2, strict_limit=False):
        result, seen_tokens, page = [], set(), None
        for _ in range(20):
            params = {"includeSpamTrash": "true", "maxResults": min(limit, 100)}
            if query:
                params["q"] = query
            if label_id:
                params["labelIds"] = [label_id]
            if page:
                params["pageToken"] = page
            response = self.client.request("GET", "messages", params=params)
            messages = response.get("messages", [])
            if not isinstance(messages, list):
                raise HistoryFailure("MESSAGE_LIST_INVALID")
            for item in messages:
                mid = item.get("id") if isinstance(item, dict) else None
                if not isinstance(mid, str) or not REMOTE_ID.fullmatch(mid):
                    raise HistoryFailure("MESSAGE_LIST_INVALID")
                if mid not in result:
                    result.append(mid)
                if len(result) >= limit:
                    if strict_limit:
                        raise HistoryFailure("MESSAGE_SCAN_LIMIT")
                    return result
            page = response.get("nextPageToken")
            if not page:
                return result
            if not isinstance(page, str) or page in seen_tokens:
                raise HistoryFailure("MESSAGE_PAGINATION_INVALID")
            seen_tokens.add(page)
        raise HistoryFailure("MESSAGE_SCAN_LIMIT")

    def _candidate(self, job, message_id):
        row = self.journal.get(self.account_id, self.kind, job)
        if row and row["state"] in {"REJECTED", "CONFLICT"}:
            raise HistoryFailure("REMOTE_OPERATION_REQUIRES_REVIEW")
        if row and row["remote_id"]:
            return self._message(row["remote_id"])
        ids = self._list_ids(query="rfc822msgid:" + message_id)
        if len(ids) > 1:
            if row:
                self.journal.mark(self.account_id, self.kind, job, "CONFLICT")
            raise HistoryConflict("REMOTE_DUPLICATE_MESSAGE_ID")
        if ids:
            return self._message(ids[0])
        if row and row["state"] != "PREPARED":
            # Neither elapsed time nor an empty search proves that POST failed.
            raise HistoryFailure("REMOTE_SAVE_UNCONFIRMED_HOLD")
        return None

    def _post_once(self, job, body):
        row = self.journal.get(self.account_id, self.kind, job)
        if row is None or row["state"] != "PREPARED":
            raise HistoryFailure("REMOTE_POST_BLOCKED")
        # Commit intent BEFORE handing bytes to the transport. A crash here is
        # deliberately held even if the request never reached Google.
        begin_post = getattr(self.client, 'begin_post', None)
        if begin_post is None:
            self.journal.mark(self.account_id, self.kind, job, "POSTING")
            send = lambda: self.client.request("POST", "messages", body=body)
        else:
            send = begin_post(job, body)
        try:
            response = send()
            mid = response.get("id")
            if not isinstance(mid, str) or not REMOTE_ID.fullmatch(mid):
                raise GmailError("POST_RESPONSE_INVALID", uncertain=True)
            self.journal.mark(self.account_id, self.kind, job, "VERIFY_PENDING", mid)
            return self._message(mid)
        except GmailError as exc:
            # A readback failure must not downgrade a successful POST to REJECTED.
            current = self.journal.get(self.account_id, self.kind, job)
            if current and current["state"] in ("POSTING", "VERIFY_PENDING"):
                state = "HOLD" if current["remote_id"] or exc.uncertain else "REJECTED"
                self.journal.mark(self.account_id, self.kind, job, state)
            raise HistoryFailure("REMOTE_SAVE_REQUIRES_RECONCILIATION") from None


class GmailQueue(_MailboxPort):
    kind = "queue"

    def __init__(self, client, journal, config, keys, clock):
        super().__init__(client, journal, "queue")
        self.config, self.keys, self.clock = config, keys, clock

    def _check_saved(self, job, candidate, wire, label_id):
        got, raw = candidate
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if (str(msg.get("Message-ID", "")) != f"<{job}.queue@phase2.example.invalid>"
                or decode_queue_mime(raw) != wire or label_id not in got.get("labelIds", [])):
            self.journal.mark(self.account_id, self.kind, job, "CONFLICT")
            raise HistoryConflict("QUEUE_READBACK_MISMATCH")
        self.journal.mark(self.account_id, self.kind, job, "VERIFIED", got["id"])
        return got["id"]

    def put(self, wire):
        verified = verify(wire, self.keys, self.config, self.clock())
        job = verified.job_id
        message_id = f"<{job}.queue@phase2.example.invalid>"
        self.journal.reserve(self.account_id, self.kind, job, digest(wire), canonical([QUEUE_LABEL]).decode())
        try:
            label = self._label_id(QUEUE_LABEL, create=True)
            candidate = self._candidate(job, message_id)
            if candidate:
                return self._check_saved(job, candidate, wire, label)
            msg = BytesParser(policy=policy.SMTP).parsebytes(encode_queue_mime(wire))
            msg["Message-ID"] = message_id
            candidate = self._post_once(job, {"raw": _encoded(msg.as_bytes()), "labelIds": [label]})
            return self._check_saved(job, candidate, wire, label)
        except GmailError:
            raise HistoryFailure("QUEUE_API_UNAVAILABLE") from None

    def poll(self):
        try:
            label = self._label_id(QUEUE_LABEL)
            if label is None:
                return []
            ids = self._list_ids(label_id=label, limit=2000, strict_limit=True)
            items = []
            for mid in ids:
                if self.journal.acknowledged(self.account_id, mid):
                    continue
                got, raw = self._message(mid)
                if label not in got.get("labelIds", []):
                    raise HistoryFailure("QUEUE_LABEL_CHANGED")
                try:
                    wire = decode_queue_mime(raw)
                except Rejected:
                    wire = b""
                items.append(QueueItem(mid, wire))
            return items
        except GmailError:
            raise HistoryFailure("QUEUE_API_UNAVAILABLE") from None

    def acknowledge(self, source_id, disposition):
        # Durable local acknowledgement; no gmail.modify or remote deletion.
        self.journal.acknowledge(self.account_id, source_id, disposition)


class GmailHistory(_MailboxPort):
    kind = "history"
    allow_bcc = False
    history_label = HISTORY_LABEL

    def __init__(self, client, journal):
        super().__init__(client, journal, "history")

    def validate_target(self, verified):
        thread = verified.payload["thread_id"]
        if thread is None:
            return True
        msg = BytesParser(policy=policy.default).parsebytes(verified.mime)
        try:
            response = self.client.request("GET", "threads/" + thread,
                    params={"format": "metadata", "metadataHeaders": ["Message-ID", "Subject"]})
            if response.get("id") != thread:
                return False
            for item in response.get("messages", []):
                headers = item.get("payload", {}).get("headers", [])
                def values(name):
                    return [h.get("value") for h in headers if h.get("name", "").casefold() == name.casefold()]
                if values("Message-ID") == [str(msg["In-Reply-To"])] and values("Subject") == [str(msg["Subject"])]:
                    return True
            return False
        except GmailError as exc:
            if exc.status == 404:
                return False
            raise HistoryFailure("THREAD_LOOKUP_UNAVAILABLE") from None

    def _record(self, job, candidate):
        got, raw = candidate
        end = raw.find(b'\r\n\r\n')
        if end < 0:
            end = raw.find(b'\n\n')
        msg = BytesHeaderParser(policy=policy.default).parsebytes(raw if end < 0 else raw[:end])
        if (str(msg.get("Message-ID", "")) != f"<{job}@phase2.example.invalid>"
                or msg.get_all("X-Send-Bridge-Job", []) != [job]):
            raise HistoryConflict("HISTORY_JOB_MISMATCH")
        labels = tuple(name for name in dict.fromkeys((self.history_label, "SENT"))
                       if (name if name == "SENT" else self._known_labels.get(name)) in got.get("labelIds", []))
        # HistoryRecord.thread_id means requested target; a new message has no
        # requested target although Gmail necessarily assigns an actual threadId.
        target = got["threadId"] if msg.get("In-Reply-To") else None
        record = HistoryRecord(job, raw, target, labels, bcc_history=self.allow_bcc)
        operation = self.journal.get(self.account_id, self.kind, job)
        if operation:
            required = json.loads(operation["required_labels"])
            if not set(required) <= set(labels) or _history_fingerprint(record, required) != operation["fingerprint"]:
                self.journal.mark(self.account_id, self.kind, job, "CONFLICT")
                raise HistoryConflict("HISTORY_READBACK_MISMATCH")
            self.journal.mark(self.account_id, self.kind, job, "VERIFIED", got["id"])
        return record

    def find(self, job_id):
        job = checked_job(job_id)
        try:
            self._labels()
            candidate = self._candidate(job, f"<{job}@phase2.example.invalid>")
            return None if candidate is None else self._record(job, candidate)
        except (GmailError, ValueError, KeyError, TypeError):
            raise HistoryFailure("HISTORY_RECONCILIATION_UNAVAILABLE") from None

    def insert(self, record):
        job = checked_job(record.job_id)
        if record.bcc_history and not self.allow_bcc:
            raise HistoryConflict('HISTORY_RECIPIENT_PROFILE')
        if self.history_label not in record.labels or set(record.labels) - {self.history_label, "SENT"}:
            raise HistoryConflict("HISTORY_LABEL_POLICY")
        required = sorted(record.labels)
        fingerprint = _history_fingerprint(record, required)
        self.journal.reserve(self.account_id, self.kind, job, fingerprint, canonical(required).decode())
        try:
            label = self._label_id(self.history_label, create=True)
            candidate = self._candidate(job, f"<{job}@phase2.example.invalid>")
            if candidate:
                existing = self._record(job, candidate)
                if not same_history_message(existing, record):
                    raise HistoryConflict("HISTORY_CONTENT_CONFLICT")
                return
            ids = [label] + (["SENT"] if "SENT" in required and label != "SENT" else [])
            body = {"raw": _encoded(record.raw), "labelIds": ids}
            if record.thread_id:
                body["threadId"] = record.thread_id
            candidate = self._post_once(job, body)
            existing = self._record(job, candidate)
            if not same_history_message(existing, record):
                raise HistoryConflict("HISTORY_CONTENT_CONFLICT")
        except GmailError:
            raise HistoryFailure("HISTORY_API_UNAVAILABLE") from None


def make_gmail_ports(queue_binding, history_binding, store, config, keys, clock, *, allow_network=False, allow_writes=False):
    if (queue_binding.role != "queue" or history_binding.role != "history"
            or queue_binding.mailbox.casefold() == history_binding.mailbox.casefold()
            or queue_binding.access_token_file == history_binding.access_token_file
            or queue_binding.account_id != config.queue_account_id
            or history_binding.account_id != config.history_account_id):
        raise ValueError("Separate matching Gmail bindings and credential files are required")
    journal = GmailJournal(store)
    queue_client = GmailClient(queue_binding, allow_network=allow_network, allow_writes=allow_writes)
    history_client = GmailClient(history_binding, allow_network=allow_network, allow_writes=allow_writes)
    return (GmailQueue(queue_client, journal, config, keys, clock), GmailHistory(history_client, journal))
