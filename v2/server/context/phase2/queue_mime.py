"""Offline MIME envelope for a future Gmail messages.insert queue adapter."""

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from phase2.request import MAX_REQUEST, Rejected


CONTENT_TYPE = "application/vnd.gmail-send-bridge.job+json"


def encode_queue_mime(wire):
    if not isinstance(wire, bytes) or len(wire) > MAX_REQUEST:
        raise Rejected("QUEUE_SIZE")
    msg = EmailMessage(policy=policy.SMTP)
    # Transport headers never authorize a job. Live adapters will use their own
    # verified queue identity; these reserved addresses are synthetic only.
    msg["From"] = "producer@example.invalid"
    msg["To"] = "queue@example.invalid"
    msg["Subject"] = "Send Bridge request v1"
    msg.set_content(wire, maintype="application", subtype="vnd.gmail-send-bridge.job+json", cte="base64")
    return msg.as_bytes()


def decode_queue_mime(raw):
    try:
        if not isinstance(raw, bytes) or len(raw) > MAX_REQUEST * 2:
            raise Rejected("QUEUE_SIZE")
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if msg.defects or msg.is_multipart() or msg.get_content_type() != CONTENT_TYPE:
            raise Rejected("QUEUE_MIME")
        if len(msg.get_all("Content-Type", [])) != 1 or len(msg.get_all("Content-Transfer-Encoding", [])) != 1:
            raise Rejected("QUEUE_MIME")
        wire = msg.get_payload(decode=True)
        if msg.defects or not isinstance(wire, bytes) or len(wire) > MAX_REQUEST:
            raise Rejected("QUEUE_SIZE")
        return wire
    except Rejected:
        raise
    except Exception:
        raise Rejected("QUEUE_MIME") from None
