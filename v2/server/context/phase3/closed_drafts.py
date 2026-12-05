"""PC opt-in closed-compose sources: ID/version binding, no DOM comparisons."""
import base64
import json
import os
import re
import sqlite3
import time
from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from email.header import decode_header,make_header
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from urllib.request import Request
from urllib.error import HTTPError,URLError
from phase3.errors import ApiError,check
from phase3.gmail_drafts import DraftReader,DraftClient
from phase2.gmail_transport import GmailBinding,GmailError

ENABLED=lambda:os.environ.get('BRIDGE_CLOSED_SEND')=='1'
DIRECT_ENABLED=lambda:os.environ.get('BRIDGE_COMPOSE_DIRECT')=='1'
ID=re.compile(r'[\w-]{1,160}\Z')
DIRECT_DRAFT_RECHECK_INTERVAL = 1
DIRECT_DRAFT_LOOKUP_TIMEOUT = 10
_view_receipts=OrderedDict()
_notice_subjects=OrderedDict()

def notice_subject(inbox,operation):
    metadata=inbox.db.execute('SELECT request_digest,length(ciphertext),disposition FROM operations WHERE operation_id=?',(operation,)).fetchone()
    if metadata is None or not (metadata[1] or metadata[2]=='eml_file'):return None
    key=(inbox.folder,operation,metadata[0])
    if key in _notice_subjects:return _notice_subjects[key]
    try:
        from phase2.request import read_envelope
        wire, raw = read_envelope(inbox.wire(inbox.row(operation)))
        headers = bytes(raw[:196608]) if raw is not None else base64.b64decode(wire['payload']['mime_b64'][:262144])
        message=BytesParser(policy=policy.default).parsebytes(headers,headersonly=True)
        subject=str(message.get('Subject',''))[:200]
    except (ApiError,ValueError,TypeError,KeyError):
        return None
    _notice_subjects[key]=subject
    if len(_notice_subjects)>100:_notice_subjects.popitem(last=False)
    return subject

def source_table(inbox):
    inbox.db.execute('''CREATE TABLE IF NOT EXISTS closed_drafts (
      operation_id TEXT PRIMARY KEY,draft_id TEXT NOT NULL,gmail_account_id TEXT NOT NULL,
      message_id TEXT NOT NULL,raw_sha256 TEXT NOT NULL,stage TEXT NOT NULL)''')
    columns={r[1] for r in inbox.db.execute('PRAGMA table_info(closed_drafts)')}
    if 'issue' not in columns:inbox.db.execute("ALTER TABLE closed_drafts ADD COLUMN issue TEXT NOT NULL DEFAULT ''")
    if 'retry_safe' not in columns:inbox.db.execute('ALTER TABLE closed_drafts ADD COLUMN retry_safe INTEGER NOT NULL DEFAULT 0')
    inbox.db.execute('CREATE TABLE IF NOT EXISTS closed_retired (operation_id TEXT PRIMARY KEY)')
    inbox.db.execute('DROP INDEX IF EXISTS closed_draft_once')
    definition=inbox.db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='closed_draft_once_v2'").fetchone()
    if definition is None or "'ENDED_KEEP'" not in definition[0] or "'ENDED_DISCARDED'" not in definition[0]:
        # IF NOT EXISTS does not upgrade an existing partial-index predicate.
        # Keep replacement atomic, including when called inside a transaction.
        inbox.db.execute('SAVEPOINT closed_draft_index_upgrade')
        try:
            inbox.db.execute('DROP INDEX IF EXISTS closed_draft_once_v2')
            inbox.db.execute("CREATE UNIQUE INDEX closed_draft_once_v2 ON closed_drafts(gmail_account_id,draft_id) WHERE stage NOT IN ('NOT_PREPARED','RETRY_RELEASED','ENDED_KEEP','ENDED_DISCARDED')")
            inbox.db.execute('RELEASE closed_draft_index_upgrade')
        except BaseException:
            inbox.db.execute('ROLLBACK TO closed_draft_index_upgrade');inbox.db.execute('RELEASE closed_draft_index_upgrade');raise

def source_row(inbox,operation):
    source_table(inbox)
    return inbox.db.execute('SELECT * FROM closed_drafts WHERE operation_id=?',(operation,)).fetchone()

def stage(inbox,operation,value):
    inbox.db.execute("UPDATE closed_drafts SET stage=? WHERE operation_id=? AND stage!='RETRY_RELEASED'",(value,operation))

def selected_version(reader,draft_id):
    check(isinstance(draft_id,str) and ID.fullmatch(draft_id),'DRAFT_ID_INVALID')
    try:
        draft=reader.client_factory().request('GET','drafts/'+draft_id,params={'format':'minimal'})
    except GmailError as error:
        raise ApiError(404 if error.status==404 else 503,'SOURCE_MISSING' if error.status==404 else 'SOURCE_CHECK_UNAVAILABLE') from None
    check(draft.get('id')==draft_id and 'DRAFT' in draft.get('message',{}).get('labelIds',[]),'SOURCE_CHECK_UNAVAILABLE',503)
    message=draft['message'].get('id');check(isinstance(message,str) and ID.fullmatch(message),'SOURCE_CHECK_UNAVAILABLE',503)
    return {'draft_id':draft_id,'message_id':message}

def snapshot_dto(snapshot,sender,gmail,compose_kind):
    payload=snapshot['full']['message']['payload']
    def header(part,name):
        values=[h['value'] for h in part.get('headers',[]) if h['name'].lower()==name.lower()]
        check(len(values)<=1,'MIME_DUPLICATE_HEADER');return values[0] if values else ''
    decoded=lambda v:str(make_header(decode_header(v)))
    dto={'sender_account_id':sender,'history_account_id':gmail,'subject':decoded(header(payload,'Subject')),
         'to':[],'cc':[],'bcc':[],'text':'','html':None,'attachments':[]}
    for k in ('to','cc','bcc'):
        value=header(payload,k);dto[k]=[address for _,address in getaddresses([value])] if value else []
        check(all(dto[k]),'RECIPIENT_NOT_ALLOWED')
    text_seen=set();pending=[]
    def walk(part,depth=0):
        check(depth<=12,'MIME_COMPLEXITY')
        if part.get('parts'):
            check(part.get('mimeType') in ('multipart/mixed','multipart/alternative','multipart/related'),'MIME_STRUCTURE_UNSUPPORTED')
            for child in part['parts']:walk(child,depth+1)
            return
        body=part.get('body',{});aid=body.get('attachmentId');data=snapshot.get('attachmentBodies',{}).get(aid,{}).get('data') if aid else body.get('data','')
        check(isinstance(data,str),'MIME_ENCODING_INVALID')
        try:raw=base64.b64decode(data+'='*(-len(data)%4),altchars=b'-_',validate=True)
        except (ValueError,TypeError):raise ApiError(400,'MIME_ENCODING_INVALID') from None
        check(body.get('size',len(raw))==len(raw),'MIME_PART_SIZE_MISMATCH')
        typ=part.get('mimeType','');disp=header(part,'Content-Disposition').split(';')[0].strip().lower();cid=header(part,'Content-ID').strip().removeprefix('<').removesuffix('>')
        name=part.get('filename')
        if name or disp=='attachment' or typ not in ('text/plain','text/html'):
            pending.append((raw,typ,disp,cid,name))
        else:
            key='html' if typ=='text/html' else 'text';check(key not in text_seen,'MIME_MULTIPLE_TEXT_PARTS');text_seen.add(key)
            charset=re.search(r'charset\s*=\s*"?([^;"\s]+)',header(part,'Content-Type'),re.I)
            try:dto[key]=raw.decode(charset[1] if charset else 'utf-8')
            except (UnicodeError,LookupError):raise ApiError(400,'MIME_ENCODING_INVALID') from None
    walk(payload)
    for raw,typ,disp,cid,name in pending:
        inline=bool(cid and re.search(r'\bcid:'+re.escape(cid)+r"(?=[\s\"'<>)]|$)",dto.get('html') or '',re.I))
        check(bool(name) or (inline and typ.startswith('image/')),'MIME_UNNAMED_PART_UNSUPPORTED')
        item={'name':decoded(name or 'inline-image'),'data_b64':base64.b64encode(raw).decode()}
        if typ!='application/octet-stream':item['mime_type']=typ
        # Gmail also assigns Content-ID to ordinary file attachments. Only a
        # real HTML cid: reference makes a part inline; an unused identifier
        # or inline hint must not reject an otherwise named attachment.
        if inline:item['content_id']=cid
        dto['attachments'].append(item)
    if compose_kind=='reply':
        context=snapshot.get('replyContext');check(context is not None,'REPLY_CONTEXT_UNSUPPORTED')
        dto['reply_context_alias']=context['alias']
    elif compose_kind=='new':
        check(not header(payload,'In-Reply-To') and not header(payload,'References'),'REPLY_CONTEXT_UNSUPPORTED')
    return dto

class ClosedDraftClient(DraftClient):
    @staticmethod
    def _validate_route(method,path,params):
        if method=='DELETE' and re.fullmatch(r'drafts/[\w-]{1,160}',path) and not params:return
        return DraftClient._validate_route(method,path,params)
    def request(self,method,path,**kwargs):
        if method=='DELETE' and not self.allow_writes:raise GmailError('GMAIL_WRITES_NOT_APPROVED')
        return super().request(method,path,**kwargs)
    def _http(self,method,path,params,body):
        if method!='DELETE':return super()._http(method,path,params,body)
        request=Request('https://gmail.googleapis.com/gmail/v1/users/me/'+path,method='DELETE',headers={'Authorization':'Bearer '+self._token})
        try:
            with self._opener.open(request,timeout=30) as response:
                check(response.status in (200,204),'CLEANUP_UNCONFIRMED',503)
                response.read(4097)
            return {}
        except HTTPError as error:
            status=error.code;error.close();raise GmailError('GMAIL_DELETE_FAILED',status=status,uncertain=True) from None
        except (OSError,URLError):raise GmailError('GMAIL_DELETE_UNCONFIRMED',uncertain=True) from None


class DisplayClient(DraftClient):
    """Identifiers only, after verified delivery; no raw MIME or mailbox search."""
    @staticmethod
    def _validate_route(method,path,params):
        if method=='GET' and re.fullmatch(r'messages/[\w-]{1,160}',path) and params=={'format':'minimal','fields':'id,threadId'}:return
        if method=='GET' and re.fullmatch(r'threads/[\w-]{1,160}',path) and params=={'format':'minimal','fields':'id,messages(id,labelIds)'}:return
        if method=='GET' and path=='profile' and not params:return
        if method=='GET' and path=='labels/DRAFT' and params=={'fields':'id,messagesTotal,threadsTotal'}:return
        raise GmailError('DISPLAY_READ_ONLY')

def worker_reader(worker,gid,gmail):
    readers=getattr(worker,'_cycle_readers',None) if os.environ.get('BRIDGE_SEND_PARALLEL')=='1' else None
    key=(gid,gmail['mailbox'],gmail['authorization_ref'])
    if isinstance(readers,dict) and key in readers:return readers[key]
    cached=None
    def client():
        nonlocal cached
        if cached is None:
            cached=DraftClient(GmailBinding(gid,'history',gmail['mailbox'],worker.boundary.google.credentials.root/(gmail['authorization_ref']+'.json')),
                allow_network=worker.allow_network,allow_writes=False,reload_token=True,token_loader=lambda:worker.boundary.google.load(gmail))
        return cached
    reader=DraftReader({'gmail':{'mailbox':gmail['mailbox']}},client_factory=client)
    if isinstance(readers,dict):readers[key]=reader
    return reader


def parallel_authorize_worker(worker,operation,gid,gmail,preflight):
    """Only network reads run in threads; source/queue state stays on owner thread."""
    from concurrent.futures import ThreadPoolExecutor
    from phase3.send_timing import span
    source=source_row(worker.inbox,operation)
    if source is None:preflight();return True
    if source['stage']!='BOUND' or worker.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone():return False
    if not source['message_id']:
        preflight()
        return True
    draft_id,expected=source['draft_id'],source['message_id']
    reader=worker_reader(worker,gid,gmail)
    def read():
        with span(getattr(worker.boundary.google,'root','/data'),operation,'source_check'):
            return selected_version(reader,draft_id)
    current=None;failure=None
    with ThreadPoolExecutor(max_workers=2,thread_name_prefix='bridge-check') as pool:
        source_future=pool.submit(read);history_future=pool.submit(preflight)
        try:current=source_future.result()
        except ApiError as error:failure=error.code
        history_future.result()
    if failure:
        if failure=='SOURCE_MISSING':stage(worker.inbox,operation,'MISSING');return False
        return None
    if current['message_id']!=expected:stage(worker.inbox,operation,'CHANGED');return False
    latest=source_row(worker.inbox,operation)
    return bool(latest and latest['stage']=='BOUND' and not worker.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone())

def validate_source(inbox,operation,reader):
    source=source_row(inbox,operation)
    if source is None:return True
    check(source['stage']=='BOUND','SOURCE_CHANGED',409)
    if not source['message_id']:return True
    try:current=selected_version(reader,source['draft_id'])
    except ApiError as error:
        if error.code=='SOURCE_MISSING':stage(inbox,operation,'MISSING')
        raise
    if current['message_id']!=source['message_id']:
        stage(inbox,operation,'CHANGED');raise ApiError(409,'SOURCE_CHANGED')
    return True

class ClosedDraftService:
    def __init__(self,service):self.service=service;source_table(service.inbox)
    def view_receipt(self,operation):
        """Bind UI reconciliation to this operation's verified Gmail copy."""
        from pathlib import Path
        row=self.service.inbox.row(operation);source=source_row(self.service.inbox,operation)
        check(row is not None and source is not None,'NOT_FOUND',404)
        check(row['worker_state']=='COMPLETED' and source['stage'] in ('DELETED','DIRECT_DONE'),'DISPLAY_PENDING',409)
        path=Path(self.service.google.root)/'sending/history/state.sqlite'
        check(path.is_file() and not path.is_symlink(),'DISPLAY_PENDING',409)
        from phase3.configured_send import history_namespace
        with closing(self.service.factory()) as settings:
            binding,snapshot=settings.delivery_snapshot(operation)
        check(source['gmail_account_id']==binding.gmail_account_id,'DISPLAY_PENDING',409)
        mailbox=snapshot.to_dict()['gmail_accounts'][binding.gmail_account_id]['mailbox']
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            namespace=history_namespace(db,binding.gmail_account_id,mailbox)
            entry=db.execute("SELECT remote_id FROM gmail_operations WHERE account_id=? AND kind='history' AND job_id=? AND state='VERIFIED'",(namespace,row['job_id'])).fetchone()
            observed=db.execute('SELECT thread_id FROM d3_observation WHERE job_id=?',(row['job_id'],)).fetchone() if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='d3_observation'").fetchone() else None
        check(entry and isinstance(entry[0],str) and ID.fullmatch(entry[0]),'DISPLAY_PENDING',409)
        reader=self.service.gmail_reader(source['gmail_account_id']);read=reader.client_factory()
        check(isinstance(read.binding.mailbox,str) and read.binding.mailbox.casefold()==mailbox.casefold(),'DISPLAY_PENDING',409)
        # The completion broadcast reaches every open Gmail tab. Reuse only a
        # recent read-only observation of this verified copy and account.
        cache_key=(path,namespace,mailbox,operation,entry[0],observed)
        cached=_view_receipts.get(cache_key) if read.allow_network else None
        if cached and cached[0]>time.monotonic():return deepcopy(cached[1])
        client=DisplayClient(read.binding,allow_network=read.allow_network,allow_writes=False,reload_token=True,token_loader=read.token_loader)
        def read_thread(thread_id):
            return client.request('GET','threads/'+thread_id,params={'format':'minimal','fields':'id,messages(id,labelIds)'})

        tid=observed[0] if observed else None
        thread=None
        if isinstance(tid,str) and ID.fullmatch(tid):
            try:
                candidate=read_thread(tid)
                items=candidate.get('messages')
                if candidate.get('id')==tid and isinstance(items,list) and any(
                        item.get('id')==entry[0] for item in items if isinstance(item,dict)):
                    thread=candidate
            except GmailError as error:
                if error.status!=404:raise
        if thread is None:
            # Older jobs may lack an observation. Re-resolve if Gmail has
            # moved the copy since the worker verified it.
            message=client.request('GET','messages/'+entry[0],params={'format':'minimal','fields':'id,threadId'})
            tid=message.get('threadId');check(message.get('id')==entry[0] and isinstance(tid,str) and ID.fullmatch(tid),'DISPLAY_PENDING',409)
            thread=read_thread(tid)
        items=thread.get('messages');check(thread.get('id')==tid and isinstance(items,list) and 0<len(items)<=1000,'DISPLAY_PENDING',409)
        ids=[]
        for item in items:
            mid=item.get('id');check(isinstance(mid,str) and ID.fullmatch(mid),'DISPLAY_PENDING',409)
            if 'DRAFT' not in item.get('labelIds',[]):ids.append(mid)
        check(entry[0] in ids and len(ids)==len(set(ids)),'DISPLAY_PENDING',409)
        draft=client.request('GET','labels/DRAFT',params={'fields':'id,messagesTotal,threadsTotal'})
        counts={k:draft.get(k) for k in ('messagesTotal','threadsTotal')}
        check(draft.get('id')=='DRAFT' and all(type(v) is int and v>=0 for v in counts.values()),'DISPLAY_PENDING',409)
        result={'operation_id':operation,'history_message_id':entry[0],'thread_id':tid,'message_ids':ids,
                'draft_counts':counts}
        if read.allow_network:
            _view_receipts[cache_key]=(time.monotonic()+8,deepcopy(result))
            _view_receipts.move_to_end(cache_key)
            if len(_view_receipts)>64:_view_receipts.popitem(last=False)
        return result
    def prepare(self,operation,principal,body):
        from phase3.send_timing import span
        from phase3.inbox import identifier
        identifier(operation)
        check(self.service.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone() is None,'QUERY_EXISTING_OPERATION',409)
        check(isinstance(body,dict),'REQUEST_INVALID')
        fields={'draft_id','gmail_account_id','sender_account_id','compose_kind'}
        reply_context={'reply_context'} if body.get('compose_kind')=='reply' else set()
        direct=set(body)==fields|{'snapshot'}|reply_context
        check(direct or set(body)==fields|{'message_id'},'REQUEST_INVALID')
        check(not direct or DIRECT_ENABLED(),'REQUEST_INVALID')
        check(self.service.inbox.row(operation) is None and source_row(self.service.inbox,operation) is None,'QUERY_EXISTING_OPERATION',409)
        check(all(isinstance(body[k],str) and ID.fullmatch(body[k]) for k in (fields if direct else fields|{'message_id'})),'REQUEST_INVALID')
        check(body['compose_kind'] in ('new','reply','forward'),'REQUEST_INVALID')
        sender=body['sender_account_id'];gid=body['gmail_account_id']
        binding=next((b for b in self.service.capability_overrides.get('sender_bindings',[]) if b['id']==sender and b['history_account_id']==gid),None)
        check(binding is not None,'SENDER_NOT_ALLOWED')
        if direct:
            snapshot=body['snapshot']
            check(isinstance(snapshot,dict) and set(snapshot)=={'to','cc','bcc','subject','text','html','attachments'},'REQUEST_INVALID')
            dto={**snapshot,'sender_account_id':sender,'history_account_id':gid}
            if reply_context:
                alias=body['reply_context']
                check(isinstance(alias,str) and alias.startswith('reply-compose-v1.') and len(alias)<=16000,'REPLY_CONTEXT_INVALID')
                dto['reply_context_alias']=alias
            return self._prepare(operation,principal,body,dto,'','')
        reader=self.service.gmail_reader(gid)
        try:
            with span(getattr(self.service.google,'root','/data'),operation,'bridge_read'):
                snapshot=(reader.read_closed(body['draft_id'],forward=body['compose_kind']=='forward') if hasattr(reader,'read_closed') else
                          reader.read_forward(body['draft_id']) if body['compose_kind']=='forward' else reader.read(body['draft_id']))
        except ApiError as error:
            if error.code=='DRAFT_NOT_FOUND':raise ApiError(404,'SOURCE_MISSING') from None
            raise
        message=snapshot['full']['message']['id'];check(message==body['message_id'],'SOURCE_CHANGED',409)
        dto=snapshot_dto(snapshot,sender,gid,body['compose_kind'])
        raw_hash=snapshot['raw']['message'].get('raw_sha256');
        if raw_hash is None:
            import hashlib
            raw_hash=hashlib.sha256(base64.urlsafe_b64decode(snapshot['raw']['message']['raw']+'='*(-len(snapshot['raw']['message']['raw'])%4))).hexdigest()
        check(isinstance(raw_hash,str) and re.fullmatch('[a-f0-9]{64}',raw_hash),'SOURCE_CHECK_UNAVAILABLE',503)
        return self._prepare(operation,principal,body,dto,message,raw_hash)

    def _prepare(self,operation,principal,body,dto,message,raw_hash):
        from phase3.send_timing import span
        from phase3.source_sent import ENABLED as SENT,table,mark
        sender,gid=body['sender_account_id'],body['gmail_account_id']
        inbox=self.service.inbox
        sent_state=None
        if SENT():
            table(inbox)
            policy=self.service.applied.to_dict()['mail_accounts'][sender].get('sent_copy','gmail_only')
            sent_state='PENDING' if policy=='source_and_gmail' else 'NOT_REQUIRED'

        def record_source():
            check(inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone() is None,
                  'QUERY_EXISTING_OPERATION',409)
            cancelled=inbox.db.execute("""
                SELECT o.operation_id FROM closed_drafts AS c JOIN operations AS o USING(operation_id)
                WHERE c.gmail_account_id=? AND c.draft_id=? AND c.stage='BOUND'
                  AND o.session_tag=? AND o.state='CANCELLED' AND o.job_id<>o.operation_id
                  AND o.worker_state IS NULL AND o.lease_id IS NULL AND COALESCE(o.smtp_attempts,0)=0
                """,(gid,body['draft_id'],principal.session_tag)).fetchone()
            if cancelled:
                previous=cancelled['operation_id']
                inbox.db.execute('INSERT OR IGNORE INTO closed_retired VALUES (?)',(previous,))
                stage(inbox,previous,'RETRY_RELEASED')
                inbox.db.execute("UPDATE operations SET ciphertext=X'' WHERE operation_id=?",(previous,))
            try:
                inbox.db.execute("""INSERT INTO closed_drafts
                    (operation_id,draft_id,gmail_account_id,message_id,raw_sha256,stage)
                    VALUES (?,?,?,?,?,'BOUND')""",(operation,body['draft_id'],gid,message,raw_hash))
            except sqlite3.IntegrityError:
                raise ApiError(409,'QUERY_EXISTING_OPERATION') from None
            if sent_state is not None:
                mark(inbox,operation,sent_state)

        with span(getattr(self.service.google,'root','/data'),operation,'bridge_prepare'):
            result=self.service.prepare(operation,principal,dto,_source_verified=True,record_source=record_source)
        from phase3.drive_confirmation import DriveLinks, enabled as confirm_drive
        if confirm_drive() and DriveLinks(dto.get('html')).files:
            result['drive_confirmation_required']=True
        return result
    def before_commit(self,operation):
        check(self.service.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone() is None,'QUERY_EXISTING_OPERATION',409)
        source=source_row(self.service.inbox,operation)
        if source is not None:
            if os.environ.get('BRIDGE_SEND_PARALLEL')=='1':
                # Final remote version validation happens immediately before SMTP.
                check(source['stage']=='BOUND','SOURCE_CHANGED',409)
            else:validate_source(self.service.inbox,operation,self.service.gmail_reader(source['gmail_account_id']))
    def status(self,operation,result):
        if result['job_id']==operation and result['state']=='UNKNOWN':
            row = self.service.inbox.row(operation)
            if row['eml_result_error'] is None:
                result={**result,'state':'FAILED'}
        source=source_row(self.service.inbox,operation)
        if source is not None:
            result={**result,'source_state':source['stage'],'delivery_issue':source['issue'],'retry_safe':bool(source['retry_safe'])}
            if result['job_id']==operation and self.service.inbox.row(operation)['disposition']=='eml_interrupted':
                result['delivery_issue']='REQUEST_INTERRUPTED'
            if result['job_id']==operation and result['delivery_issue']=='REQUEST_DISCARDED':
                result.update(state='CANCELLED',delivery_issue='',retry_safe=False)
            if source['stage'] in ('ENDED_KEEP','ENDED_DISCARDED'):result.update(state='CANCELLED',delivery_issue='',retry_safe=False)
            intent=delivery_retry(self.service.inbox,operation)
            if source['stage']=='BOUND' or intent:
                result['retry_generation']=intent['observed'] if intent else 0
                if source['stage']=='BOUND' and intent and intent['generation']>intent['observed']:
                    result.update(state='PENDING',delivery_issue='',retry_safe=False)
            from phase3.source_sent import ENABLED as SENT,table
            if SENT():
                table(self.service.inbox);source=source_row(self.service.inbox,operation)
                result.update(sent_copy_state=source['sent_state'],sent_copy_issue=source['sent_issue'])
            if (result['state'] in ('UNKNOWN','FAILED') or result['delivery_issue']=='HISTORY_REVIEW'
                or source['stage'] in ('ENDED_KEEP','CLEANUP_SCOPE','CLEANUP_HOLD','CLEANUP_UNKNOWN')
                or result.get('sent_copy_state') in ('FAILED','UNKNOWN','CHECK_FAILED','NOT_FOUND')):
                subject=notice_subject(self.service.inbox,operation)
                if subject is not None:result['display_subject']=subject
        return result

def authorize_worker(worker,operation,gid,gmail):
    if not ENABLED():return True
    source=source_row(worker.inbox,operation)
    if source is None:return True
    if worker.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone():return False
    try:
        from phase3.send_timing import span
        with span(getattr(worker.boundary.google,'root','/data'),operation,'source_check'):
            return validate_source(worker.inbox,operation,worker_reader(worker,gid,gmail))
    except ApiError as error:return False if error.code in ('SOURCE_MISSING','SOURCE_CHANGED') else None

def _cleanup_worker(worker):
    if not ENABLED():return
    source_table(worker.inbox)
    sources = worker.inbox.db.execute("SELECT * FROM closed_drafts WHERE stage='BOUND'").fetchall()
    previous_checks = getattr(worker, '_direct_draft_absence', {})
    worker._direct_draft_absence = missing_checks = {
        source['operation_id']: previous_checks[source['operation_id']]
        for source in sources if source['operation_id'] in previous_checks
    }
    for source in sources:
        operation=source['operation_id'];row=worker.inbox.row(operation)
        if row is None or row['worker_state']!='COMPLETED':continue
        pending = missing_checks.get(operation)
        if pending is not None and worker.inbox.clock() < pending[1]:
            continue
        from phase3.source_sent import ENABLED as SENT,table
        if SENT():
            table(worker.inbox);source=source_row(worker.inbox,operation)
            if source['sent_state'] not in ('VERIFIED','NOT_REQUIRED'):continue
        with closing(worker.boundary.factory()) as settings:
            binding,config=settings.delivery_snapshot(operation)
        gmail=config.to_dict()['gmail_accounts'][binding.gmail_account_id]
        if source['gmail_account_id']!=binding.gmail_account_id:stage(worker.inbox,operation,'CLEANUP_HOLD');continue
        reader=worker_reader(worker,binding.gmail_account_id,gmail)
        try:
            from phase3.send_timing import span
            with span(getattr(worker.boundary.google,'root','/data'),operation,'cleanup_check'):
                if source['message_id']:
                    validate_source(worker.inbox,operation,reader)
                else:
                    # The captured compose snapshot is authoritative for a
                    # direct send. Only the saved Gmail draft ID must match.
                    selected_version(reader,source['draft_id'])
        except ApiError as error:
            if not source['message_id'] and (error.code=='SOURCE_MISSING' or pending is not None):
                # A direct draft may still be saving. Absence never proves
                # that this cleanup deleted it.
                now = worker.inbox.clock()
                deadline = pending[0] if pending else now + DIRECT_DRAFT_LOOKUP_TIMEOUT
                if now >= deadline:
                    missing_checks.pop(operation, None)
                    stage(worker.inbox,operation,'CLEANUP_UNKNOWN')
                else:
                    missing_checks[operation] = deadline, min(deadline, now + DIRECT_DRAFT_RECHECK_INTERVAL)
            elif error.code=='SOURCE_MISSING':stage(worker.inbox,operation,'DELETED')
            elif error.code=='SOURCE_CHANGED':stage(worker.inbox,operation,'CLEANUP_HOLD')
            continue
        missing_checks.pop(operation, None)
        grant=worker.boundary.google.credentials.public(gmail['authorization_ref'])
        if not grant or not set(grant['scopes'])&{'https://mail.google.com/','https://www.googleapis.com/auth/gmail.modify','https://www.googleapis.com/auth/gmail.compose'}:
            stage(worker.inbox,operation,'CLEANUP_SCOPE');continue
        # Persist once before DELETE. An ambiguous result is never auto-retried.
        stage(worker.inbox,operation,'DELETE_INTENT')
        try:
            read=reader.client_factory()
            client=ClosedDraftClient(read.binding,allow_network=worker.allow_network,allow_writes=worker.allow_writes,reload_token=True,token_loader=read.token_loader)
            # Same token/account was just verified by the metadata read. A token
            # rotation still invalidates this proof inside GmailClient.request.
            if os.environ.get('BRIDGE_SEND_PARALLEL')=='1':
                client._token=getattr(read,'_token',None);client._verified=getattr(read,'_verified',False)
            with span(getattr(worker.boundary.google,'root','/data'),operation,'cleanup_delete'):
                client.request('DELETE','drafts/'+source['draft_id'])
            stage(worker.inbox,operation,'DELETED')
        except GmailError as error:
            stage(worker.inbox,operation,'DELETED' if error.status==404 and source['message_id'] else 'CLEANUP_UNKNOWN')
        except Exception:stage(worker.inbox,operation,'CLEANUP_UNKNOWN')


def cleanup_worker(worker):
    if not ENABLED():return
    try:
        _cleanup_worker(worker)
        # The delivery and Gmail history are confirmed and the source draft
        # is gone. Keep the receipt for status and deduplication.
        completed = worker.inbox.db.execute("""SELECT operations.operation_id,operations.job_id,operations.disposition FROM closed_drafts
            JOIN operations USING(operation_id) WHERE closed_drafts.stage IN ('DELETED','DIRECT_DONE')
            AND operations.state='INGESTED' AND operations.worker_state='COMPLETED'
            AND (LENGTH(operations.ciphertext)>0 OR operations.disposition='eml_file')""").fetchall()
        for operation,job_id,disposition in completed:
            if worker.store.discard_completed_payload(job_id):
                if disposition=='eml_file':
                    from phase3.eml_slot import EmlSlot
                    EmlSlot(worker.inbox).history_path(operation).unlink(missing_ok=True)
                worker.inbox.db.execute("""UPDATE operations SET ciphertext=X'',
                    disposition=CASE WHEN disposition='eml_file' THEN NULL ELSE disposition END WHERE operation_id=?""", (operation,))
    except Exception:
        # Read failures leave the source untouched and can be checked next cycle.
        # DELETE_INTENT/UNKNOWN rows are never selected for another DELETE.
        return


RETRY_ISSUES=frozenset({'SMTP_CONNECT_FAILED','SMTP_CONNECT_TIMEOUT','SMTP_SEND_TIMEOUT','SMTP_AUTH_FAILED',
                        'SMTP_RECIPIENT_REJECTED','SMTP_REJECTED','SMTP_MESSAGE_TOO_LARGE','REQUEST_REJECTED'})

def publish_diagnostics(worker):
    if not ENABLED():return
    from phase3.send_diagnostics import job_issue
    from phase2.state import HISTORY_WAIVED
    source_table(worker.inbox)
    rows=worker.inbox.db.execute("""SELECT operation_id, job_id, state, issue, retry_safe FROM closed_drafts
        JOIN operations USING(operation_id) WHERE stage!='RETRY_RELEASED'""").fetchall()
    for row in rows:
        job=worker.store.row(row['job_id']);issue=job_issue(job) if job else ''
        if job and job['state']=='COMPLETED' and job['error']==HISTORY_WAIVED:issue=HISTORY_WAIVED
        safe=bool(job and job['state']=='FAILED' and (job['smtp_attempts']==0 or issue in RETRY_ISSUES))
        if row['state']=='CANCELLED' and not job:safe=True
        if row['issue']==(issue or '') and row['retry_safe']==int(safe):continue
        worker.inbox.db.execute('''UPDATE closed_drafts SET issue=?,retry_safe=? WHERE operation_id=?
            AND (issue!=? OR retry_safe!=?)''',(issue or '',int(safe),row['operation_id'],issue or '',int(safe)))

def delivery_retry(inbox,operation):
    return inbox.db.execute('SELECT * FROM delivery_retries WHERE operation_id=?',(operation,)).fetchone()

def handle_delivery_failure(service,operation,body):
    """Apply an explicit, generation-bound action to a failed send."""
    check(isinstance(body,dict) and set(body)=={'draft_id','gmail_account_id','generation','action'},'REQUEST_INVALID')
    check(body['action'] in ('retry','keep') and type(body['generation']) is int and body['generation']>=0,'REQUEST_INVALID')
    inbox=service.inbox
    source_table(inbox)
    control=getattr(service,'send_control',None)
    check(control is not None,'DELIVERY_ACTION_UNAVAILABLE',503)
    with closing(control.connect()) as gate:
        gate.execute('BEGIN IMMEDIATE')
        with inbox.transaction():
            source=source_row(inbox,operation)
            row=inbox.row(operation)
            check(row and source,'SOURCE_MISSING',404)
            check(row['eml_result_error'] is None or row['worker_state'] != 'UNKNOWN',
                  'DELIVERY_ACTION_UNAVAILABLE',409)
            check(body['action']=='keep' or row['job_id']!=operation,'DELIVERY_ACTION_UNAVAILABLE',409)
            check(source['draft_id']==body['draft_id'] and source['gmail_account_id']==body['gmail_account_id'],'SOURCE_CHANGED',409)
            inbox.require_session(row['session_tag'])
            if source['stage']=='ENDED_KEEP' and body['action']=='keep':return {'accepted':True}
            intent=delivery_retry(inbox,operation)
            generation=body['generation']
            if body['action']=='retry' and intent and intent['generation']>generation:
                return {'accepted':True}  # An identical request cannot queue another attempt.
            check(intent is None and generation==0 or intent and intent['observed']==intent['generation']==generation,
                  'DELIVERY_ACTION_CHANGED',409)
            check(row['worker_state'] in ('UNKNOWN','FAILED'),'DELIVERY_ACTION_CHANGED',409)
            permission=gate.execute('SELECT * FROM send_permission').fetchone()
            check(permission['phase'] not in ('PROCESSING','RECOVERING') and not control.smtp_active(),
                  'DELIVERY_ACTION_BUSY',409)
            check(not inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone(),'DELIVERY_ACTION_CHANGED',409)
            if body['action']=='keep':
                inbox.db.execute('INSERT INTO closed_retired VALUES(?)',(operation,))
                stage(inbox,operation,'ENDED_KEEP')
                return {'accepted':True}
            check(source['stage']=='BOUND' and row['state']=='INGESTED' and row['ciphertext'],'DELIVERY_ACTION_UNAVAILABLE',409)
            sent_state=dict(source).get('sent_state','')
            check(sent_state not in ('CHECK_REQUESTED','CHECKING','VERIFIED'),'DELIVERY_ACTION_BUSY',409)
            from phase3.product_config import ProductConfigError
            try:
                with closing(service.factory()) as settings:
                    settings.validate_delivery(operation,component='api')
                    settings.validate_delivery(operation)
                    revision=settings.status()['consumers']['send']['applied_revision']
                control._permit(permission,revision)
            except ProductConfigError:
                raise ApiError(409,'DELIVERY_ACTION_UNAVAILABLE') from None
            # The user's new click authorizes this exact frozen message under
            # the current epoch, after verifying its original delivery binding.
            gate.execute('INSERT INTO send_intents VALUES(?,?) ON CONFLICT(operation) DO UPDATE SET epoch=excluded.epoch',
                         (operation,permission['epoch']))
            if sent_state in ('NOT_FOUND','CHECK_FAILED'):
                inbox.db.execute("UPDATE closed_drafts SET sent_state='',sent_issue='' WHERE operation_id=?",(operation,))
            inbox.db.execute("""INSERT INTO delivery_retries(operation_id,generation,expires) VALUES(?,?,?)
                ON CONFLICT(operation_id) DO UPDATE SET generation=excluded.generation,expires=excluded.expires""",
                (operation,generation+1,int(inbox.clock())+600))
        gate.commit()
    return {'accepted':True}

def request_cleanup_retry(service, operation, principal, body):
    """Resume only the cleanup of an authenticated, completed operation."""
    fields = {'draft_id', 'gmail_account_id'}
    check(isinstance(body, dict) and set(body) == fields and
          all(isinstance(body[k], str) and ID.fullmatch(body[k]) for k in fields), 'REQUEST_INVALID')
    inbox = service.inbox
    source_table(inbox)
    with inbox.transaction():
        row = inbox.row(operation)
        source = source_row(inbox, operation)
        check(row and source and row['session_tag'] == principal.session_tag, 'SOURCE_MISSING', 404)
        inbox.require_session(row['session_tag'])
        check(all(source[k] == body[k] for k in fields), 'SOURCE_CHANGED', 409)
        check(row['state'] == 'INGESTED' and row['worker_state'] == 'COMPLETED' and
              source['stage'] in ('CLEANUP_UNKNOWN', 'BOUND', 'DELETE_INTENT', 'DELETED'),
              'CLEANUP_RETRY_UNAVAILABLE', 409)
        if source['stage'] == 'CLEANUP_UNKNOWN':
            stage(inbox, operation, 'BOUND')
    return {'accepted': True}


def retry_source(service,operation,principal,body):
    """Explicit new-send intent only. Retire/cancel a provably unsent predecessor.

    A tombstone also blocks a delayed old prepare/commit and worker authorization.
    SENDING/UNKNOWN/accepted delivery can only be queried/reconciled, never resent.
    """
    from phase3.inbox import identifier
    identifier(operation)
    fields = {'draft_id','gmail_account_id'}
    check(isinstance(body,dict) and set(body) in (fields, fields | {'require_result'}),'REQUEST_INVALID')
    check(all(isinstance(body[k],str) and ID.fullmatch(body[k]) for k in fields) and
          isinstance(body.get('require_result', False),bool),'REQUEST_INVALID')
    from phase3.eml_slot import EmlSlot
    slot = EmlSlot(service.inbox)
    pending = slot.read()
    if pending:
        if pending['operation_id']==operation:
            return {'retry':False}
        if (pending['draft_id'],pending['gmail_account_id'])==(body['draft_id'],body['gmail_account_id']):
            return ({'retry':False,'existing_operation_id':pending['operation_id']}
                    if pending['session_tag']==principal.session_tag else {'retry':False})
    failed = slot.read_outcome(slot.failed_outcome_path(operation))
    if failed:
        metadata = failed['message']
        check(metadata['operation_id'] == operation and metadata['session_tag'] == principal.session_tag
              and metadata['draft_id'] == body['draft_id']
              and metadata['gmail_account_id'] == body['gmail_account_id'], 'SOURCE_CHANGED', 409)
        return {'retry': True}
    if slot.outcome_status(operation, principal.session_tag) is not None:
        return {'retry': False}
    source_table(service.inbox)
    initial=source_row(service.inbox,operation);initial_row=service.inbox.row(operation)
    if initial is not None and initial['stage']=='ENDED_KEEP':
        check(initial['draft_id']==body['draft_id'] and initial['gmail_account_id']==body['gmail_account_id'],'SOURCE_CHANGED',409)
        check(service.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone() is not None,'QUERY_EXISTING_OPERATION',409)
        service.inbox.require_session(initial_row['session_tag'])
        return {'retry':True}
    from phase3.source_sent import ENABLED as SENT,table
    if initial_row and initial_row['job_id']==operation and initial_row['worker_state']=='UNKNOWN':return {'retry':False}
    if SENT() and initial is not None and initial_row is not None:
        table(service.inbox);initial=source_row(service.inbox,operation)
        if initial_row['worker_state']=='UNKNOWN':
            service.inbox.db.execute("UPDATE closed_drafts SET sent_state='CHECK_REQUESTED',sent_issue='' WHERE operation_id=?",(operation,));return {'retry':False}
        if initial_row['worker_state'] in ('SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED') and initial['sent_state'] in ('FAILED','UNKNOWN','APPEND_INTENT','CHECK_FAILED','NOT_FOUND'):
            service.inbox.db.execute("UPDATE closed_drafts SET sent_state='PENDING',sent_issue='' WHERE operation_id=?",(operation,));return {'retry':False}

    if initial is not None and initial_row is not None and initial_row['worker_state']=='COMPLETED' and initial['stage'] in ('CLEANUP_SCOPE','CLEANUP_UNKNOWN','DELETE_INTENT'):
        check(initial['draft_id']==body['draft_id'] and initial['gmail_account_id']==body['gmail_account_id'],'SOURCE_CHANGED',409)
        try:
            current=selected_version(service.gmail_reader(initial['gmail_account_id']),initial['draft_id'])
            target='BOUND' if not initial['message_id'] or current['message_id']==initial['message_id'] else 'CLEANUP_HOLD'
        except ApiError as error:
            target='DELETED' if error.code=='SOURCE_MISSING' and initial['message_id'] else None
        if target is not None:
            service.inbox.db.execute("UPDATE closed_drafts SET stage=? WHERE operation_id=? AND stage IN ('CLEANUP_SCOPE','CLEANUP_UNKNOWN','DELETE_INTENT')",(target,operation))
        return {'retry':False}
    with service.inbox.transaction():
        source=source_row(service.inbox,operation);row=service.inbox.row(operation)
        if source is not None:check(source['draft_id']==body['draft_id'] and source['gmail_account_id']==body['gmail_account_id'],'SOURCE_CHANGED',409)
        if row is None and source is None:
            existing=service.inbox.db.execute("SELECT operation_id FROM closed_drafts WHERE draft_id=? AND gmail_account_id=? AND stage NOT IN ('NOT_PREPARED','RETRY_RELEASED','ENDED_KEEP','ENDED_DISCARDED')",(body['draft_id'],body['gmail_account_id'])).fetchone()
            if existing is not None:return {'retry':False,'existing_operation_id':existing['operation_id']}
            if body.get('require_result') or (EmlSlot(service.inbox).in_memory and 'require_result' not in body):
                return {'retry':False}
        if row is not None:
            check(source is not None,'QUERY_EXISTING_OPERATION',409)
            service.inbox.require_session(row['session_tag'])
            pending_states=('PREPARED','CANCELLED','REJECTED') if row['job_id']==operation else ('PREPARED','READY','CANCELLED','REJECTED')
            safe=(row['state'] in pending_states and row['worker_state'] is None) or (row['worker_state']=='FAILED' and bool(source['retry_safe']))
            if not safe:return {'retry':False}
            if row['state'] in ('PREPARED','READY'):service.inbox.db.execute("UPDATE operations SET state='CANCELLED',updated=? WHERE operation_id=?",(int(service.inbox.clock()),operation))
            # A retired, never-enqueued request cannot be delivered. Retain its
            # identifiers for deduplication, and release the old frozen payload
            # so an equally large replacement can be accepted.
            if row['worker_state'] is None:
                service.inbox.db.execute("UPDATE operations SET ciphertext=X'' WHERE operation_id=?",(operation,))
        service.inbox.db.execute('INSERT OR IGNORE INTO closed_retired VALUES (?)',(operation,))
        if source is not None:stage(service.inbox,operation,'RETRY_RELEASED')
        return {'retry':True}
