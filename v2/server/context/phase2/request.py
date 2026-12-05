"""Versioned signed request format, policy checks and MIME construction."""

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy as email_policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, format_datetime
import hashlib
import hmac
import json
import re
import uuid


from phase2.send_limits import REQUEST_BYTES as MAX_REQUEST, MIME_BYTES as MAX_MIME, EXTENDED
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@example\.invalid\Z")
MID = re.compile(r"<[^\s<>@]+@[^\s<>@]+>\Z")
FIELDS = {"version", "job_id", "sender_account_id", "history_account_id", "created_at",
          "expires_at", "to", "cc", "bcc", "thread_id", "mime_b64"}
EML_MAGIC = b'GSB-EML\x01'


class Rejected(Exception):
    """Only a fixed reason code; never include content or exception details."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sign(payload, key, key_id="test-v1"):
    if len(key) < 32:
        raise ValueError("HMAC key must contain at least 32 bytes")
    signed = {"key_id": key_id, "payload": payload}
    return canonical({**signed, "mac": hmac.new(key, canonical(signed), hashlib.sha256).hexdigest()})


def sign_eml(payload, raw, key, key_id):
    metadata = sign({**payload, 'mime_sha256':digest(raw)}, key, key_id)
    return EML_MAGIC + len(metadata).to_bytes(4,'big') + metadata + raw


def read_envelope(wire):
    if not wire.startswith(EML_MAGIC):
        return json.loads(wire, object_pairs_hook=_no_duplicates), None
    offset = len(EML_MAGIC) + 4
    length = int.from_bytes(wire[len(EML_MAGIC):offset], 'big')
    if not 0 < length <= 65536 or len(wire) <= offset + length:
        raise Rejected('REQUEST_SCHEMA')
    return json.loads(wire[offset:offset + length], object_pairs_hook=_no_duplicates), memoryview(wire)[offset + length:]


def read_message(wire):
    envelope, raw = read_envelope(wire)
    payload = envelope['payload']
    return payload, bytes(raw) if raw is not None else base64.b64decode(payload['mime_b64'],validate=True)


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Rejected("JSON_DUPLICATE_KEY")
        result[key] = value
    return result


@dataclass(frozen=True)
class Policy:
    senders: dict
    recipients: frozenset
    history_account_id: str
    max_lifetime: int = 3600
    queue_account_id: str = "queue-test"
    smtp_trial: bool = False
    smtp_beta: bool = False

    def __post_init__(self):
        if self.smtp_trial or self.smtp_beta:
            addresses = [*self.senders.values(), *self.recipients]
            if len(self.senders) != 1 or not 1 <= len(self.recipients) <= (20 if self.smtp_beta else 1) or any(
                not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", a)
                for a in addresses
            ):
                raise ValueError("SMTP trial requires one sender and one recipient")
            return
        if (not self.senders or not self.recipients
                or any(not ADDRESS.fullmatch(x) for x in [*self.senders.values(), *self.recipients])):
            raise ValueError("Offline policy requires explicit example.invalid addresses")


@dataclass(frozen=True)
class Verified:
    payload: dict
    mime: bytes
    request_digest: str

    @property
    def job_id(self):
        return self.payload["job_id"]

    @property
    def recipients(self):
        return list(dict.fromkeys(self.payload["to"] + self.payload["cc"] + self.payload["bcc"]))


def verify(wire, keys, config, now, *, check_expiry=True):
    try:
        return _verify(wire, keys, config, now, check_expiry)
    except Rejected:
        raise
    except Exception:
        raise Rejected("MALFORMED_REQUEST") from None


def _verify(wire, keys, config, now, check_expiry, *, admitted_eml=False):
    if not isinstance(wire, bytes) or len(wire) > MAX_REQUEST:
        raise Rejected("REQUEST_SIZE")
    envelope, raw = read_envelope(wire)
    if not isinstance(envelope, dict) or set(envelope) != {"key_id", "payload", "mac"}:
        raise Rejected("REQUEST_SCHEMA")
    key = keys.get(envelope["key_id"])
    if key is None or len(key) < 32:
        raise Rejected("UNKNOWN_KEY")
    signed = {"key_id": envelope["key_id"], "payload": envelope["payload"]}
    expected = hmac.new(key, canonical(signed), hashlib.sha256).hexdigest()
    if not isinstance(envelope["mac"], str) or not hmac.compare_digest(expected, envelope["mac"]):
        raise Rejected("SIGNATURE_INVALID")
    data = envelope["payload"]
    if admitted_eml and raw is None:
        raise Rejected("REQUEST_SCHEMA")
    sender = _verify_policy(data, config, now, check_expiry, eml=raw is not None)
    if raw is None:
        raw = base64.b64decode(data['mime_b64'],validate=True)
    else:
        if digest(raw) != data['mime_sha256']:
            raise Rejected('MIME_DIGEST')
        raw = bytes(raw)
    if len(raw) > MAX_MIME:
        raise Rejected("MIME_SIZE")
    if admitted_eml:
        end = raw.find(b"\r\n\r\n")
        if end < 0:
            raise Rejected("MIME_INVALID")
        msg = BytesHeaderParser(policy=email_policy.default).parsebytes(raw[:end + 4])
    else:
        msg = BytesParser(policy=email_policy.default).parsebytes(raw)
        _verify_mime_body(raw, msg)
    _verify_mime_headers(data, sender, msg)
    return Verified(data, raw, digest(canonical(signed)))


def prepare_eml(payload, raw, message, key, key_id, config, now):
    """Validate against the MIME tree parsed by the EML admission route."""
    data = {**payload, 'mime_sha256': digest(raw)}
    sender = _verify_policy(data, config, now, True, eml=True)
    _verify_mime_body(raw, message)
    _verify_mime_headers(data, sender, message)
    metadata = sign(data, key, key_id)
    wire = EML_MAGIC + len(metadata).to_bytes(4, 'big') + metadata + raw
    if len(wire) > MAX_REQUEST:
        raise Rejected("REQUEST_SIZE")
    return Verified(data, raw, digest(canonical({"key_id": key_id, "payload": data}))), wire


def verify_admitted_eml(wire, keys, config, now):
    """Recheck authentication, integrity and current routing for an admitted EML."""
    try:
        return _verify(wire, keys, config, now, True, admitted_eml=True)
    except Rejected:
        raise
    except Exception:
        raise Rejected("MALFORMED_REQUEST") from None


def _verify_policy(data, config, now, check_expiry, *, eml):
    fields = (FIELDS - {'mime_b64'}) | {'mime_sha256'} if eml else FIELDS
    if not isinstance(data, dict) or set(data) != fields or type(data["version"]) is not int or data["version"] != (2 if eml else 1):
        raise Rejected("REQUEST_SCHEMA")
    if not isinstance(data["job_id"], str) or uuid.UUID(data["job_id"]).hex != data["job_id"]:
        raise Rejected("JOB_ID")
    if any(type(data[k]) is not int for k in ("created_at", "expires_at")):
        raise Rejected("TIME_INVALID")
    if not 0 < data["expires_at"] - data["created_at"] <= config.max_lifetime or data["created_at"] > now + 30:
        raise Rejected("TIME_INVALID")
    if check_expiry and now >= data["expires_at"]:
        raise Rejected("EXPIRED")
    sender = config.senders.get(data["sender_account_id"])
    if sender is None:
        raise Rejected("SENDER_NOT_ALLOWED")
    if data["history_account_id"] != config.history_account_id:
        raise Rejected("HISTORY_ACCOUNT")
    for name in ("to", "cc", "bcc"):
        addresses = data[name]
        if not isinstance(addresses, list) or len(addresses) > 20 or any(
                not isinstance(a, str) or a not in config.recipients
                for a in addresses):
            raise Rejected("RECIPIENT_NOT_ALLOWED")
        if len(addresses) != len(set(addresses)):
            raise Rejected("DUPLICATE_RECIPIENT")
    if not data["to"] + data["cc"] + data["bcc"]:
        raise Rejected("NO_RECIPIENT")
    return sender


def _verify_mime_body(raw, message):
    if len(raw) > MAX_MIME:
        raise Rejected("MIME_SIZE")
    without_crlf = raw.replace(b"\r\n", b"")
    if b"\n" in without_crlf or b"\r" in without_crlf:
        raise Rejected("MIME_LINE_ENDINGS")
    count = 0
    for part in message.walk():
        if part.defects or part.get_content_type() == "message/rfc822":
            raise Rejected("MIME_INVALID")
        count += 1
    if count > 40:
        raise Rejected("MIME_PARTS")


def _verify_mime_headers(data, sender, msg):
    for name in ("From", "To", "Cc", "Subject", "Date", "Message-ID", "Reply-To", "In-Reply-To", "References"):
        if len(msg.get_all(name, [])) > 1:
            raise Rejected("DUPLICATE_HEADER")
    if any(name.lower() in {"bcc", "resent-bcc", "sender"} or name.lower().startswith("resent-") for name in msg.keys()):
        raise Rejected("HIDDEN_HEADER")
    for name, required in (("From", [sender]), ("To", data["to"]), ("Cc", data["cc"])):
        actual = [a for _, a in getaddresses(msg.get_all(name, []))]
        if actual != required:
            raise Rejected("MIME_ENVELOPE_MISMATCH")
    if msg.get("Reply-To") and [a for _, a in getaddresses(msg.get_all("Reply-To"))] != [sender]:
        raise Rejected("REPLY_TO_NOT_ALLOWED")
    if str(msg.get("Message-ID", "")) != f"<{data['job_id']}@phase2.example.invalid>":
        raise Rejected("MESSAGE_ID")
    if msg.get("Subject") is None or not msg.get("Date"):
        raise Rejected("REQUIRED_HEADER")
    if msg.get("X-Send-Bridge-Job") != data["job_id"] or len(msg.get_all("X-Send-Bridge-Job", [])) != 1:
        raise Rejected("MIME_JOB_ID")
    thread = data["thread_id"]
    if thread is not None and (not isinstance(thread, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", thread)):
        raise Rejected("THREAD_ID")
    parent = str(msg.get("In-Reply-To", ""))
    references = str(msg.get("References", "")).split()
    if thread is not None:
        if not MID.fullmatch(parent) or not references or references[-1] != parent or any(not MID.fullmatch(x) for x in references):
            raise Rejected("REPLY_HEADERS")
    elif parent or references:
        raise Rejected("THREAD_REQUIRED")


def validate_attachment_type(value, filename):
    """Accept a single ordinary leaf Content-Type; never interpret multipart/message."""
    if (not isinstance(value, str) or not value or len(value.encode('utf-8')) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise Rejected('ATTACHMENT_TYPE')
    msg = EmailMessage(policy=email_policy.SMTP)
    msg['Content-Type'] = value
    head = msg['Content-Type']
    if head.defects or not re.fullmatch(r'[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+', value.split(';', 1)[0].strip()):
        raise Rejected('ATTACHMENT_TYPE')
    if msg.get_content_maintype() in {'multipart', 'message'}:
        raise Rejected('ATTACHMENT_TYPE')
    params = msg.get_params()[1:]
    names = [key.lower() for key, _ in params]
    if len(names) != len(set(names)) or not set(names) <= {'charset', 'name'}:
        raise Rejected('ATTACHMENT_TYPE')
    if msg.get_param('name') is not None and msg.get_param('name') != filename:
        raise Rejected('ATTACHMENT_TYPE')
    if msg.get_param('charset') is not None and not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', msg.get_param('charset')):
        raise Rejected('ATTACHMENT_TYPE')
    return str(head)


def make_payload(*, now, sender_account_id="company-test", history_account_id="history-test",
                 sender="sender@example.invalid", to=("to@example.invalid",), cc=(), bcc=(),
                 subject="Phase 2 日本語テスト", text="日本語の本文\n.line\n", html="<p>日本語の本文</p>",
                 attachments=(("test.txt", b"synthetic attachment\n"),), thread_id=None,
                 parent_id=None, references=(), job_id=None, lifetime=600):
    job_id = job_id or uuid.uuid4().hex
    msg = EmailMessage(policy=email_policy.SMTP)
    msg["From"] = sender
    if to:
        msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Reply-To"] = sender
    msg["Subject"] = subject
    msg["Date"] = format_datetime(datetime.fromtimestamp(now, timezone.utc))
    msg["Message-ID"] = f"<{job_id}@phase2.example.invalid>"
    msg["X-Send-Bridge-Job"] = job_id
    if parent_id:
        msg["In-Reply-To"] = parent_id
        msg["References"] = " ".join([*references, parent_id])
    msg.set_content(text)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    html_part=msg.get_payload()[-1] if html is not None else None
    for attachment in attachments:
        if len(attachment) not in ((2,3,4) if EXTENDED else (2,3)):
            raise Rejected('ATTACHMENT_TYPE')
        filename, data = attachment[:2]
        content_type = validate_attachment_type(attachment[2], filename) if len(attachment) >= 3 else None
        if len(attachment)==4:
            cid=attachment[3]
            if html_part is None or not isinstance(cid,str) or not re.fullmatch(r'[A-Za-z0-9_.@+-]{1,200}',cid) or not content_type.lower().startswith('image/'):
                raise Rejected('INLINE_MIME_UNSUPPORTED')
            html_part.add_related(data,maintype='image',subtype=content_type.split(';')[0].split('/')[1],cid='<'+cid+'>',filename=filename,disposition='inline')
            html_part.get_payload()[-1].replace_header('Content-Type',content_type)
            continue
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=filename)
        if content_type is not None:
            msg.get_payload()[-1].replace_header('Content-Type', content_type)
    return {"version": 1, "job_id": job_id, "sender_account_id": sender_account_id,
            "history_account_id": history_account_id, "created_at": now, "expires_at": now + lifetime,
            "to": list(to), "cc": list(cc), "bcc": list(bcc), "thread_id": thread_id,
            "mime_b64": base64.b64encode(msg.as_bytes()).decode("ascii")}
