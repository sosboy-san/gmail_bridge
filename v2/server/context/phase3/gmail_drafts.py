"""Read-only selected draft snapshot. OAuth credentials stay on the NAS."""
import json
import base64
import hashlib
import re
from phase2.gmail_transport import GmailBinding, GmailClient, GmailError
from phase3.config import private_file
from phase3.errors import ApiError, check
from phase2.send_limits import EXTENDED, MIME_BYTES, PART_BYTES, PART_TOTAL_BYTES, SNAPSHOT_BYTES, public_limits


class DraftClient(GmailClient):
    @staticmethod
    def _validate_route(method, path, params):
        from phase3.replies import THREAD_HEADERS
        if method == 'GET' and re.fullmatch(r'threads/[A-Za-z0-9_-]{1,128}',path) and params == {'format':'metadata','metadataHeaders':THREAD_HEADERS}:
            return
        if method == 'GET' and re.fullmatch(r'messages/[a-f0-9]{1,40}',path) and params == {'format':'metadata','metadataHeaders':THREAD_HEADERS}:
            return
        if method == 'GET' and path == 'profile' and not params:
            return
        if method == 'GET' and re.fullmatch(r'drafts/[\w-]{1,160}',path) and params in ({'format':'raw'},{'format':'full'},{'format':'minimal'}):
            return
        if method == 'GET' and re.fullmatch(r'messages/[\w-]{1,160}/attachments/[\w-]{1,500}',path) and not params:
            return
        raise GmailError('DRAFT_READ_ONLY')


class DraftReader:
    def __init__(self, config, *, client_factory=None):
        self.config = config
        self.client_factory = client_factory or self.client

    def client(self):
        private_file(self.config['gmail']['token_file'],size=8192)
        return DraftClient(GmailBinding(self.config['history_account_id'],'history',self.config['gmail']['mailbox'],
                           self.config['gmail']['token_file']),allow_network=True,allow_writes=False)

    def read(self, draft_id):
        return self._read(draft_id, forward=False)

    def read_forward(self, draft_id):
        return self._read(draft_id, forward=True)

    def read_closed(self, draft_id, *, forward=False):
        """One MIME download; validate the saved version with metadata only."""
        return self._read(draft_id, forward=forward, closed=True)

    def read_reply_source(self, draft_id):
        """Internal authorization only; never returned through a public route."""
        return self._read(draft_id, forward=False, closed=True, preserve_raw=True)

    @staticmethod
    def _full_from_raw(raw):
        from email import policy
        from email.parser import BytesParser
        encoded=raw['message']['raw']
        data=base64.b64decode(encoded+'='*(-len(encoded)%4),altchars=b'-_',validate=True)
        check(len(data)<=MIME_BYTES,'DRAFT_CAPACITY_EXCEEDED',413)
        msg=BytesParser(policy=policy.default).parsebytes(data);count=0
        def part(item,depth=0):
            nonlocal count
            count+=1
            check(count<=80 and depth<=12,'MIME_COMPLEXITY')
            value={'mimeType':item.get_content_type(),'filename':item.get_filename() or '',
                   'headers':[{'name':k,'value':str(v)} for k,v in item.items()]}
            if item.is_multipart():
                check(item.get_content_maintype()=='multipart','MIME_STRUCTURE_UNSUPPORTED')
                value.update(body={'size':0},parts=[part(p,depth+1) for p in item.iter_parts()])
            else:
                body=item.get_payload(decode=True)
                check(isinstance(body,bytes),'MIME_ENCODING_INVALID')
                value['body']={'size':len(body),'data':base64.urlsafe_b64encode(body).decode()}
            return value
        return {**raw,'message':{k:v for k,v in raw['message'].items() if k!='raw'}|{'payload':part(msg)}}

    def _read(self, draft_id, *, forward, closed=False, preserve_raw=False):
        try:
            check(bool(re.fullmatch(r'[\w-]{1,160}',draft_id)),'DRAFT_READ_FAILED')
            client = self.client_factory()
            profile = client.request('GET','profile')
            check(profile.get('emailAddress','').casefold()==self.config['gmail']['mailbox'].casefold(),'DRAFT_READ_FAILED')
            path = 'drafts/'+draft_id
            raw = client.request('GET',path,params={'format':'raw'})
            raw_text=raw.get('message',{}).get('raw','')
            check(len(raw_text)<=((MIME_BYTES+2)//3)*4,'DRAFT_CAPACITY_EXCEEDED' if EXTENDED else 'DRAFT_READ_FAILED',413 if EXTENDED else 503)
            full = self._full_from_raw(raw) if closed else client.request('GET',path,params={'format':'full'})
            for item in (raw,full):
                check(item['id']==draft_id and 'DRAFT' in item['message']['labelIds'],'DRAFT_READ_FAILED')
            message = full['message']['id']
            check(bool(re.fullmatch(r'[\w-]{1,160}',message)) and raw['message']['id']==message,'DRAFT_VERSION_CHANGED' if EXTENDED else 'DRAFT_READ_FAILED',409 if EXTENDED else 503)
            check(raw['message'].get('threadId') == full['message'].get('threadId'),'DRAFT_VERSION_CHANGED' if EXTENDED else 'DRAFT_READ_FAILED',409 if EXTENDED else 503)
            bodies = {}; count = 0; total = 0
            def walk(part,depth=0):
                nonlocal count,total
                count+=1
                check(count<=80 and depth<=12,'DRAFT_READ_FAILED')
                body = part.get('body',{}); size = 0 if part.get('parts') else body.get('size',0)
                check(type(size) is int and size>=0,'DRAFT_READ_FAILED')
                check(size<=PART_BYTES,'DRAFT_CAPACITY_EXCEEDED' if EXTENDED else 'DRAFT_READ_FAILED',413 if EXTENDED else 503)
                total+=size
                check(total<=PART_TOTAL_BYTES,'DRAFT_CAPACITY_EXCEEDED' if EXTENDED else 'DRAFT_READ_FAILED',413 if EXTENDED else 503)
                aid = body.get('attachmentId')
                if aid:
                    check(bool(re.fullmatch(r'[\w-]{1,500}',aid)),'DRAFT_READ_FAILED')
                    bodies[aid]=client.request('GET',f'messages/{message}/attachments/{aid}')
                for child in part.get('parts',[]):walk(child,depth+1)
            walk(full['message']['payload'])
            result = dict(profile={'emailAddress':profile['emailAddress']},raw=raw,full=full,attachmentBodies=bodies)
            settings = getattr(self.config, 'values', None)
            if forward:
                from phase3.replies import message as parse_message, header
                source = parse_message(raw['message']['raw'])
                # Gmail can retain reply headers in a forward. Keep them in the snapshot;
                # the explicit forward route selects new-message delivery, never a reply alias.
                result['forwardContext'] = dict(draftId=draft_id, threadId=raw['message'].get('threadId'),
                    inReplyTo=header(source, 'In-Reply-To'), references=header(source, 'References'),
                    delivery='new-message')
            elif isinstance(settings, dict) and settings.get('reply', {}).get('enabled'):
                from phase3.replies import ReplyContexts
                context = ReplyContexts(self.config).issue(result, client)
                if context is not None: result['replyContext'] = context
            last = client.request('GET',path,params={'format':'minimal' if closed else 'raw'})
            check(last.get('id')==draft_id and last['message']['id']==message
                  and last['message'].get('threadId')==raw['message'].get('threadId')
                  and (closed or last['message']['raw']==raw['message']['raw']) and 'DRAFT' in last['message']['labelIds'],
                  'DRAFT_VERSION_CHANGED' if EXTENDED else 'DRAFT_READ_FAILED',409 if EXTENDED else 503)
            if EXTENDED or closed:
                decoded=base64.b64decode(raw_text+'='*(-len(raw_text)%4),altchars=b'-_',validate=True)
                check(len(decoded)<=MIME_BYTES,'DRAFT_CAPACITY_EXCEEDED',413)
                metadata={k:v for k,v in raw['message'].items() if k!='raw'}
                metadata.update(raw_sha256=hashlib.sha256(decoded).hexdigest(),raw_size=len(decoded))
                if preserve_raw:metadata['raw']=raw_text
                result['raw']={**raw,'message':metadata}
                result['snapshot_version']=2;result['attachment_limits']=public_limits()
            check(len(json.dumps(result).encode())<=SNAPSHOT_BYTES,
                  'DRAFT_CAPACITY_EXCEEDED' if EXTENDED else 'DRAFT_READ_FAILED',413 if EXTENDED else 503)
            return result
        except ApiError:
            if EXTENDED:raise
            raise ApiError(503,'DRAFT_READ_FAILED') from None
        except GmailError as error:
            if EXTENDED:
                code={401:'DRAFT_GOOGLE_AUTH_REQUIRED',403:'DRAFT_GOOGLE_ACCESS_DENIED',404:'DRAFT_NOT_FOUND',429:'DRAFT_RATE_LIMITED'}.get(error.status,'DRAFT_PROVIDER_UNAVAILABLE')
                raise ApiError(503,code) from None
            raise ApiError(503,'DRAFT_READ_FAILED') from None
        except Exception:
            raise ApiError(503,'DRAFT_READ_FAILED') from None
