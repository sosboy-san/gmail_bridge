"""NAS-owned reply context. No arbitrary client-supplied thread or parent headers."""
import base64
import hashlib
import hmac
import re
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from email.header import decode_header, make_header

from phase2.request import MID, canonical
from phase3.errors import check

THREAD_HEADERS = ['Message-ID', 'References', 'Subject']


def message(raw):
    return BytesParser(policy=policy.default).parsebytes(
        base64.b64decode(raw + '=' * (-len(raw) % 4), altchars=b'-_', validate=True))


def header(msg, name):
    values = msg.get_all(name, [])
    check(len(values) <= 1, 'REPLY_HEADER_INVALID')
    return str(values[0]) if values else ''


def references(value, parent):
    values = value.split()
    check(len(values) <= 64 and all(MID.fullmatch(v) for v in values), 'REPLY_HEADER_INVALID')
    return list(dict.fromkeys(v for v in values if v != parent))


def subject_key(value):
    value = str(make_header(decode_header(value)))
    return re.sub(r'^(?:\s*re\s*:\s*)+', '', value, flags=re.I).strip()


def parent_in_thread(client, thread, parent, subject):
    check(bool(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', thread)) and bool(MID.fullmatch(parent)), 'REPLY_TARGET_INVALID')
    result = client.request('GET', 'threads/' + thread,
                            params={'format':'metadata', 'metadataHeaders':THREAD_HEADERS})
    check(result.get('id') == thread and len(result.get('messages', [])) <= 500, 'REPLY_TARGET_INVALID')
    found = []
    for item in result.get('messages', []):
        headers = item.get('payload', {}).get('headers', [])
        def values(name):
            return [h.get('value', '') for h in headers if h.get('name', '').casefold() == name.casefold()]
        if values('Message-ID') == [parent]:
            check(len(values('Subject')) == 1 and len(values('References')) <= 1, 'REPLY_TARGET_INVALID')
            check(subject_key(values('Subject')[0]) == subject_key(subject), 'REPLY_SUBJECT_MISMATCH')
            found.append((item, values('References')[0] if values('References') else ''))
    check(len(found) == 1, 'REPLY_PARENT_NOT_UNIQUE')
    return found[0]


def same_draft_content(msg, dto):
    def text(value):
        return (value or '').replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
    for name in ('to', 'cc', 'bcc'):
        got = [a.casefold() for _,a in getaddresses(msg.get_all(name, []))]
        check(got == [a.casefold() for a in dto.get(name, [])], 'REPLY_DRAFT_CHANGED')
    check(header(msg, 'Subject') == dto['subject'], 'REPLY_DRAFT_CHANGED')
    for kind, key in [('plain','text'), ('html','html')]:
        part = msg.get_body(preferencelist=(kind,))
        check(text(part.get_content() if part else '') == text(dto.get(key)), 'REPLY_DRAFT_CHANGED')
    actual = [(p.get_filename(), p.get_payload(decode=True), str(p['Content-Type'])) for p in msg.iter_attachments()]
    expected = [(p['name'], base64.b64decode(p['data_b64'], validate=True),
                 p.get('mime_type','application/octet-stream')) for p in dto.get('attachments', [])]
    check(actual == expected, 'REPLY_DRAFT_CHANGED')


class ReplyContexts:
    def __init__(self, config, reader=None):
        self.config, self.reader = config, reader

    def mac(self, raw):
        binding = ('gsb-reply-v1\0' + self.config['subject'] + '\0' + self.config['gmail']['mailbox']).encode()
        return hmac.new(self.config.key('hmac'), binding + b'\0' + raw, hashlib.sha256).hexdigest()

    def issue_compose(self, client, target):
        check(re.fullmatch(r'[a-f0-9]{1,40}', target), 'REPLY_TARGET_INVALID')
        item = client.request('GET', 'messages/' + target,
                              params={'format':'metadata', 'metadataHeaders':THREAD_HEADERS})
        thread = item.get('threadId', '')
        check(item.get('id') == target and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', thread)
              and 'DRAFT' not in item.get('labelIds', []), 'REPLY_TARGET_INVALID')
        headers = item.get('payload', {}).get('headers', [])

        def value(name, required=False):
            values = [entry['value'] for entry in headers if entry.get('name', '').lower() == name.lower()]
            check(len(values) <= 1 and (not required or values), 'REPLY_TARGET_INVALID')
            return values[0] if values else ''

        parent = value('Message-ID', required=True)
        check(MID.fullmatch(parent), 'REPLY_TARGET_INVALID')
        data = dict(target=target, thread_id=thread, parent_id=parent,
                    references=references(value('References'), parent), subject=value('Subject'))
        raw = canonical(data)
        encoded = base64.urlsafe_b64encode(raw).decode().rstrip('=')
        return 'reply-compose-v1.' + encoded + '.' + self.mac(b'compose\0' + raw)

    def issue(self, bundle, client):
        msg = message(bundle['raw']['message']['raw'])
        parent = header(msg, 'In-Reply-To')
        if not parent:
            check(not header(msg, 'References'), 'REPLY_HEADER_INVALID')
            return None
        subject = header(msg, 'Subject')
        thread = bundle['raw']['message']['threadId']
        item, parent_refs = parent_in_thread(client, thread, parent, subject)
        refs = references(parent_refs, parent)
        draft_refs = references(header(msg, 'References'), parent)
        check(draft_refs == refs and header(msg, 'References').split()[-1:] == [parent], 'REPLY_REFERENCES_MISMATCH')
        data = dict(draft_id=bundle['raw']['id'],
                    thread_id=thread, parent_id=parent, references=refs, subject=subject)
        # Bind the exact API raw snapshot, rather than its reserialized form.
        data['raw_hash'] = hashlib.sha256(bundle['raw']['message']['raw'].encode()).hexdigest()
        raw = canonical(data)
        alias = 'reply-v1.' + base64.urlsafe_b64encode(raw).decode().rstrip('=') + '.' + self.mac(raw)
        mapping = self.config.values.get('reply', {}).get('label_senders', {})
        suggestions = sorted({mapping[l] for l in item.get('labelIds', []) if l in mapping})
        return dict(alias=alias, draftId=data['draft_id'], threadId=thread, parentId=parent,
                    references=[*refs,parent], subject=subject, suggestedSenderIds=suggestions)

    def resolve(self, alias, dto, *, existing=False):
        check(isinstance(alias, str) and len(alias) <= 16000, 'REPLY_CONTEXT_INVALID')
        prefix, encoded, signature = alias.split('.')
        compose = prefix == 'reply-compose-v1'
        check(compose or prefix == 'reply-v1', 'REPLY_CONTEXT_INVALID')
        raw = base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True)
        check(hmac.compare_digest(self.mac(b'compose\0' + raw if compose else raw), signature), 'REPLY_CONTEXT_INVALID')
        from phase3.oidc import strict_json
        data = strict_json(raw)
        if compose:
            check(set(data) == {'target','thread_id','parent_id','references','subject'}, 'REPLY_CONTEXT_INVALID')
            check(subject_key(data['subject']) == subject_key(dto['subject']), 'REPLY_SUBJECT_MISMATCH')
            return {**{k:data[k] for k in ('thread_id','parent_id','references')}, 'subject':dto['subject']}
        check(set(data) == {'draft_id','raw_hash','thread_id','parent_id','references','subject'}, 'REPLY_CONTEXT_INVALID')
        if not existing:
            # Public extended snapshots deliberately omit raw MIME. Keep this
            # server-side proof private and use one raw download + metadata.
            read=getattr(type(self.reader),'read_reply_source',None)
            bundle = self.reader.read_reply_source(data['draft_id']) if callable(read) else self.reader.read(data['draft_id'])
            check(bundle.get('replyContext', {}).get('alias') == alias, 'REPLY_DRAFT_CHANGED')
            same_draft_content(message(bundle['raw']['message']['raw']), dto)
        return {k:data[k] for k in ('thread_id','parent_id','references','subject')}
