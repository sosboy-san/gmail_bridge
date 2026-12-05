"""Compare message content across Gmail-added transport headers and MIME encodings."""

from email import policy
from email.parser import BytesParser

from phase2.request import canonical, digest


HEADERS = ("From", "To", "Cc", "Subject", "Date", "Message-ID", "Reply-To", "In-Reply-To",
           "References", "X-Send-Bridge-Job")


def content_fingerprint(raw, *, allow_bcc=False):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    if any(name.lower() in ({"sender"} if allow_bcc else {"bcc", "sender"}) or name.lower().startswith("resent-") for name in msg.keys()):
        raise ValueError("Unexpected delivery header")
    bcc = msg.get_all('Bcc', [])
    if bcc and (len(bcc) != 1 or bcc[0].defects or not bcc[0].addresses
                or any(not a.username or not a.domain for a in bcc[0].addresses)):
        raise ValueError('Invalid history recipient header')

    def part_value(part):
        if part.defects:
            raise ValueError("Invalid MIME")
        result = {"type": part.get_content_type(), "filename": part.get_filename(),
                  "disposition": part.get_content_disposition(), "cid": part.get("Content-ID"),
                  "params": sorted((str(k).lower(), str(v)) for k, v in (part.get_params() or [])[1:] if k.lower() != "boundary")}
        if part.is_multipart():
            result["parts"] = [part_value(p) for p in part.iter_parts()]
        else:
            data = part.get_payload(decode=True)
            if data is None:
                raise ValueError("Invalid payload")
            if part.get_content_maintype() == "text":
                data = data.replace(b"\r\n", b"\n")
            result["data"] = digest(data)
        return result

    headers = {name: [str(value) for value in msg.get_all(name, [])] for name in HEADERS}
    if bcc:
        headers['Bcc'] = [str(bcc[0])]
    return digest(canonical({"headers": headers, "mime": part_value(msg)}))


def same_history_message(existing, expected):
    try:
        actual = (existing.content_digest if existing.bcc_history == expected.bcc_history
                  else content_fingerprint(existing.raw, allow_bcc=expected.bcc_history))
        return (actual == expected.content_digest
                and existing.thread_id == expected.thread_id
                and (expected.labels[0] if expected.labels else "Send Bridge/Sent") in existing.labels)
    except (ValueError, TypeError):
        return False
