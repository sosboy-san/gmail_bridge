"""Opt-in self-sent material -> existing signed SMTP queue. Never sends via Gmail API."""
import base64
from contextlib import closing
import hashlib
import json
import os
import re
import secrets
from urllib.request import Request
from urllib.error import HTTPError,URLError
from email.utils import getaddresses
from phase3.errors import ApiError, check
from phase3.gmail_drafts import DraftClient, DraftReader
from phase3.closed_drafts import snapshot_dto
from phase3.replies import message, header, ReplyContexts
from phase2.request import canonical
from phase2.send_limits import MIME_BYTES
from phase2.gmail_transport import GmailError

ENABLED=lambda:os.environ.get('BRIDGE_SENT_MATERIAL')=='1'
REPLY_HEADERS=['From','Reply-To','To','Cc','Message-ID']

def internal_recipient(address,mailbox):
    local,domain=mailbox.lower().split('@')
    return bool(re.fullmatch(re.escape(local)+r'\+gsb-[a-f0-9]{32}@'+re.escape(domain),address.lower()))

def reply_source(service,gid,mid):
    check(isinstance(mid,str) and re.fullmatch('[a-f0-9]{1,40}',mid),'REPLY_SOURCE_INVALID')
    read=service.gmail_reader(gid).client_factory()
    client=MaterialClient(read.binding,allow_network=read.allow_network,allow_writes=False,reload_token=True,token_loader=read.token_loader)
    raw=client.request('GET','messages/'+mid,params={'format':'metadata','metadataHeaders':REPLY_HEADERS})
    check(raw.get('id')==mid and isinstance(raw.get('payload',{}).get('headers'),list),'REPLY_SOURCE_INVALID')
    headers=raw['payload']['headers'];check(len(headers)<=30,'REPLY_SOURCE_INVALID')
    def addresses(name):
        values=[h.get('value') for h in headers if h.get('name','').lower()==name.lower()]
        check(len(values)<=1 and all(isinstance(v,str) and len(v)<=16000 and '\r' not in v and '\n' not in v for v in values),'REPLY_SOURCE_INVALID')
        result=[a for _,a in getaddresses(values)]
        check(len(result)<=100 and all(re.fullmatch(r'[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+',a) for a in result),'REPLY_SOURCE_INVALID')
        return result
    sender=addresses('From');check(len(sender)==1,'REPLY_SOURCE_INVALID')
    return dict(message_id=mid,sender=sender[0],reply_to=addresses('Reply-To'),to=addresses('To'),cc=addresses('Cc'))

class MaterialClient(DraftClient):
    @staticmethod
    def _validate_route(method,path,params):
        if method=='GET' and path=='messages' and set(params)=={'q','maxResults'} and params['maxResults']==10:return
        if method=='GET' and re.fullmatch(r'messages/[a-f0-9]{1,40}',path) and params=={'format':'raw'}:return
        if method=='GET' and re.fullmatch(r'messages/[a-f0-9]{1,40}',path) and params=={'format':'metadata','metadataHeaders':REPLY_HEADERS}:return
        if method=='POST' and path=='drafts' and not params:return
        if method=='POST' and re.fullmatch(r'messages/[a-f0-9]{1,40}/trash',path) and not params:return
        if method=='DELETE' and re.fullmatch(r'messages/[a-f0-9]{1,40}',path) and not params:return
        return DraftClient._validate_route(method,path,params)

    def request(self,method,path,**kwargs):
        if method=='DELETE' and not self.allow_writes:raise GmailError('GMAIL_WRITES_NOT_APPROVED')
        return super().request(method,path,**kwargs)

    def _http(self,method,path,params,body):
        if method!='DELETE':return super()._http(method,path,params,body)
        request=Request('https://gmail.googleapis.com/gmail/v1/users/me/'+path,method='DELETE',headers={'Authorization':'Bearer '+self._token})
        try:
            with self._opener.open(request,timeout=30) as response:
                check(response.status in (200,204),'MATERIAL_CLEANUP_REVIEW',503)
                check(len(response.read(4097))<=4096,'MATERIAL_CLEANUP_REVIEW',503)
            return {}
        except HTTPError as error:
            status=error.code;error.close();raise GmailError('GMAIL_DELETE_FAILED',status=status,uncertain=True) from None
        except (OSError,URLError):raise GmailError('GMAIL_DELETE_UNCONFIRMED',uncertain=True) from None

class SentMaterial:
    def __init__(self,service):
        self.s=service;self.db=service.inbox.db
        self.db.execute('''CREATE TABLE IF NOT EXISTS sent_material (
          operation_id TEXT PRIMARY KEY,gmail_id TEXT NOT NULL,mailbox TEXT NOT NULL,
          alias TEXT NOT NULL UNIQUE,metadata BLOB NOT NULL,stage TEXT NOT NULL,
          message_id TEXT,raw_hash TEXT,issue TEXT NOT NULL DEFAULT '',created INTEGER NOT NULL,
          UNIQUE(gmail_id,message_id))''')
        columns={r[1] for r in self.db.execute('PRAGMA table_info(sent_material)')}
        if 'edit_draft' not in columns:self.db.execute('ALTER TABLE sent_material ADD COLUMN edit_draft TEXT')
        if 'cleanup_mode' not in columns:self.db.execute("ALTER TABLE sent_material ADD COLUMN cleanup_mode TEXT NOT NULL DEFAULT 'trash'")

    def row(self,op):
        from phase3.inbox import identifier
        identifier(op)
        row=self.db.execute('SELECT * FROM sent_material WHERE operation_id=?',(op,)).fetchone()
        check(row is not None,'NOT_FOUND',404);return row

    def metadata(self,row):
        value=row['metadata'];return json.loads(self.s.inbox.aes.decrypt(value[:12],value[12:],('sent-material-v1:'+row['operation_id']).encode()))

    def begin(self,op,principal,body):
        from phase3.inbox import identifier
        from phase3.fresh_send import selected_recipients,RECIPIENTS
        identifier(op);check(self.s.can_submit(),'SEND_DISABLED_BY_MODE',409)
        check(isinstance(body,dict) and set(body)=={'sender_id','gmail_id','compose_kind','recipients'},'REQUEST_INVALID')
        check(body['compose_kind'] in ('new','reply','reply-all','forward'),'REQUEST_INVALID')
        check(isinstance(body['recipients'],dict) and set(body['recipients'])=={'to','cc','bcc'},'REQUEST_INVALID')
        recipients=selected_recipients(body['recipients'])
        binding=next((b for b in self.s.capability_overrides.get('sender_bindings',[]) if b['id']==body['sender_id'] and b['history_account_id']==body['gmail_id']),None)
        check(binding is not None,'SENDER_NOT_ALLOWED')
        mailbox=binding['gmail_mailbox'].lower();local,domain=mailbox.split('@')
        check(not any(internal_recipient(a,mailbox) for name in ('to','cc','bcc') for a in body['recipients'][name]),'MATERIAL_INTERNAL_RECIPIENT',409)
        check(domain in ('gmail.com','googlemail.com') and '+' not in local,'MATERIAL_ALIAS_UNSUPPORTED')
        alias=local+'+gsb-'+op+'@'+domain
        check(len(alias.split('@')[0])<=64,'MATERIAL_ALIAS_UNSUPPORTED')
        old=self.db.execute('SELECT * FROM sent_material WHERE operation_id=?',(op,)).fetchone()
        if old:
            check(self.metadata(old)==body,'OPERATION_CONFLICT',409);return self.status(op)
        check(self.s.inbox.row(op) is None,'QUERY_EXISTING_OPERATION',409)
        # Validate and freeze the chosen sender/config before Gmail native dispatch.
        context=RECIPIENTS.set(recipients)
        try:
            producer=self.s._service(op,body['sender_id'])
            producer.normalize(dict(sender_account_id=body['sender_id'],history_account_id=body['gmail_id'],subject='',text='',html=None,attachments=[],**body['recipients']))
        finally:RECIPIENTS.reset(context)
        if getattr(self.s,'send_control',None):self.s.send_control.pin(op,self.s.applied.to_dict()['revision'])
        check(self.db.execute("SELECT count(*) FROM sent_material WHERE stage NOT IN ('COMPLETED','CANCELLED')").fetchone()[0]<100,'INBOX_CAPACITY',503)
        nonce=secrets.token_bytes(12);encrypted=nonce+self.s.inbox.aes.encrypt(nonce,canonical(body),('sent-material-v1:'+op).encode())
        self.db.execute("INSERT INTO sent_material(operation_id,gmail_id,mailbox,alias,metadata,stage,created) VALUES(?,?,?,?,?,'WAITING',?)",(op,body['gmail_id'],mailbox,alias,encrypted,int(self.s.inbox.clock())))
        return self.status(op)

    def status(self,op):
        r=self.row(op);job=self.s.inbox.row(op)
        state=self.s.status(op)['state'] if job else r['stage']
        if r['stage']=='CANCELLED':state='CANCELLED'
        issue=r['issue']
        control=getattr(self.s,'send_control',None)
        if control and job and job['state'] in ('READY','LEASED') and not job['worker_state']:
            with closing(control.connect()) as db:
                intent=db.execute('SELECT epoch FROM send_intents WHERE operation=?',(op,)).fetchone()
                epoch=db.execute('SELECT epoch FROM send_permission').fetchone()[0]
            if intent is None or intent[0]!=epoch:state='REVIEW';issue='REQUEST_HELD'
        # A persisted SMTP commit intent is observed only, never automatically replayed.
        if r['stage'] in ('PREPARING','COMMIT_INTENT') and (not job or state=='PREPARED'):state='REVIEW'
        return dict(operation_id=op,state=state,material_stage=r['stage'],self_address=r['alias'],
                    message_id=r['message_id'],issue=issue,edit_draft=r['edit_draft'],cleanup_mode=r['cleanup_mode'])

    def client(self,row):
        reader=self.s.gmail_reader(row['gmail_id']);read=reader.client_factory()
        check(read.binding.mailbox.lower()==row['mailbox'],'PROFILE_CHANGED',409)
        return MaterialClient(read.binding,allow_network=read.allow_network,allow_writes=False,reload_token=True,token_loader=read.token_loader)

    def discover(self,r):
        client=self.client(r)
        found=client.request('GET','messages',params={'q':'in:sent to:'+r['alias'],'maxResults':10})
        candidates=found.get('messages',[])
        check(isinstance(candidates,list) and len(candidates)<=10 and not found.get('nextPageToken'),'MATERIAL_AMBIGUOUS',409)
        valid=[]
        for item in candidates:
            mid=item.get('id');check(isinstance(mid,str) and re.fullmatch('[a-f0-9]{1,40}',mid),'MATERIAL_INVALID')
            raw=client.request('GET','messages/'+mid,params={'format':'raw'})
            check(raw.get('id')==mid and isinstance(raw.get('raw'),str) and len(raw['raw'])<=(MIME_BYTES+2)//3*4,'MATERIAL_INVALID')
            if 'SENT' not in raw.get('labelIds',[]) or 'DRAFT' in raw.get('labelIds',[]):continue
            msg=message(raw['raw'])
            addresses=lambda k:[a.lower() for _,a in getaddresses(msg.get_all(k,[]))]
            if addresses('To')!=[r['alias']]:continue
            check(addresses('From')==[r['mailbox']] and not addresses('Cc') and not addresses('Bcc'),'MATERIAL_RECIPIENT_MISMATCH',409)
            check(int(raw.get('internalDate','0'))>=r['created']*1000-60000,'MATERIAL_INVALID')
            valid.append(raw)
        if not valid:return None,client
        check(len(valid)==1,'MATERIAL_AMBIGUOUS',409)
        return valid[0],client

    def advance(self,op,principal):
        r=self.row(op)
        if r['stage']!='WAITING':return self.status(op)
        check(self.s.can_submit(),'SEND_DISABLED_BY_MODE',409)
        # Frozen routing must still be current; an account switch cannot adopt old material.
        with closing(self.s.factory()) as store:store.validate_delivery(op,component='api')
        raw,client=self.discover(r)
        if raw is None:return self.status(op)
        body=self.metadata(r);kind=body['compose_kind']
        check(not any(internal_recipient(a,r['mailbox']) for name in ('to','cc','bcc') for a in body['recipients'][name]),'MATERIAL_INTERNAL_RECIPIENT',409)
        bundle={'raw':{'id':raw['id'],'message':raw},'full':DraftReader._full_from_raw({'id':raw['id'],'message':raw}),'attachmentBodies':{}}
        if kind in ('reply','reply-all'):
            reader=self.s.gmail_reader(r['gmail_id']);bundle['replyContext']=ReplyContexts(reader.config).issue(bundle,client)
        dto=snapshot_dto(bundle,body['sender_id'],r['gmail_id'],'reply' if kind=='reply-all' else kind)
        dto.update(body['recipients'])
        digest=hashlib.sha256(base64.urlsafe_b64decode(raw['raw']+'='*(-len(raw['raw'])%4))).hexdigest()
        # Claim once after readonly discovery. A crash from here leaves REVIEW,
        # rather than creating a second queue entry or repeating SMTP.
        claimed=self.db.execute("UPDATE sent_material SET stage='PREPARING',message_id=?,raw_hash=? WHERE operation_id=? AND stage='WAITING'",(raw['id'],digest,op)).rowcount
        if not claimed:return self.status(op)
        try:
            receipt=self.s.prepare(op,principal,dto,_source_verified=True)
            self.db.execute("UPDATE sent_material SET stage='COMMIT_INTENT' WHERE operation_id=?",(op,))
            self.s.commit(op,principal,{'revision':receipt['revision'],'digest':receipt['digest']})
            self.db.execute("UPDATE sent_material SET stage='SUBMITTED' WHERE operation_id=?",(op,))
        except Exception:
            self.db.execute("UPDATE sent_material SET issue='MATERIAL_DISPATCH_REVIEW' WHERE operation_id=?",(op,));raise
        return self.status(op)

    def cancel(self,op,principal):
        r=self.row(op);job=self.s.inbox.row(op)
        if job:
            self.s.inbox.cancel(op,principal.session_tag)
        else:check(r['stage']=='WAITING','TOO_LATE_TO_CANCEL',409)
        self.db.execute("UPDATE sent_material SET stage='CANCELLED' WHERE operation_id=?",(op,))
        return self.status(op)

    def reedit(self,op,principal):
        r=self.row(op)
        if r['edit_draft']:return self.status(op)
        state=self.status(op)['state']
        check(state in ('FAILED','CANCELLED'),'MATERIAL_REEDIT_UNSAFE',409)
        check(r['stage']!='EDIT_INTENT','MATERIAL_EDIT_REVIEW',409)
        with closing(self.s.factory()) as store:store.validate_delivery(op,component='api')
        if not r['message_id']:
            raw,_=self.discover(r)
            check(raw is not None,'MATERIAL_NOT_FOUND',409)
            encoded=raw['raw'];digest=hashlib.sha256(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4))).hexdigest()
            self.db.execute('UPDATE sent_material SET message_id=?,raw_hash=? WHERE operation_id=?',(raw['id'],digest,op))
            r=self.row(op)
        read=self.client(r);raw=read.request('GET','messages/'+r['message_id'],params={'format':'raw'})
        encoded=raw.get('raw','');data=base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4))
        check(hashlib.sha256(data).hexdigest()==r['raw_hash'],'MATERIAL_CHANGED',409)
        msg=message(encoded);body=self.metadata(r)
        # Keep MIME and reply structure. Remove source delivery/identity headers.
        keep={'mime-version','content-type','content-transfer-encoding','content-disposition','subject','in-reply-to','references'}
        for name in list(msg.keys()):
            if name.lower() not in keep:
                while name in msg:del msg[name]
        msg['From']=r['mailbox']
        for k in ('to','cc','bcc'):
            if body['recipients'][k]:msg[k.title()]=', '.join(body['recipients'][k])
        self.db.execute("UPDATE sent_material SET stage='EDIT_INTENT' WHERE operation_id=?",(op,))
        client=MaterialClient(read.binding,allow_network=read.allow_network,allow_writes=True,reload_token=True,token_loader=read.token_loader)
        material={'raw':base64.urlsafe_b64encode(msg.as_bytes()).decode()}
        if body['compose_kind'] in ('reply','reply-all'):material['threadId']=raw['threadId']
        result=client.request('POST','drafts',body={'message':material})
        draft=result.get('id');check(isinstance(draft,str) and re.fullmatch(r'[\w-]{1,160}',draft),'MATERIAL_EDIT_REVIEW',503)
        self.db.execute("UPDATE sent_material SET stage='CANCELLED',edit_draft=? WHERE operation_id=?",(draft,op))
        return self.status(op)

    def finish(self,op):
        r=self.row(op)
        check(self.status(op)['state']=='COMPLETED','MATERIAL_NOT_COMPLETE',409)
        if r['stage'] in ('COMPLETED','CLEANUP_INTENT','CLEANUP_UNKNOWN'):return self.status(op)
        read=self.client(r);raw=read.request('GET','messages/'+r['message_id'],params={'format':'raw'})
        encoded=raw.get('raw','');data=base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4))
        check(raw.get('id')==r['message_id'] and hashlib.sha256(data).hexdigest()==r['raw_hash'],'MATERIAL_CHANGED',409)
        grant=self.s.google.public(self.s.applied.to_dict()['gmail_accounts'][r['gmail_id']])
        permanent=isinstance(grant,dict) and 'https://mail.google.com/' in grant.get('scopes',[])
        self.db.execute("UPDATE sent_material SET stage='CLEANUP_INTENT',cleanup_mode=? WHERE operation_id=?",('permanent' if permanent else 'trash',op))
        try:
            client=MaterialClient(read.binding,allow_network=read.allow_network,allow_writes=True,reload_token=True,token_loader=read.token_loader)
            if permanent:client.request('DELETE','messages/'+r['message_id'])
            else:
                result=client.request('POST','messages/'+r['message_id']+'/trash',body={})
                check(result.get('id')==r['message_id'] and 'TRASH' in result.get('labelIds',[]),'MATERIAL_CLEANUP_REVIEW',503)
            self.db.execute("UPDATE sent_material SET stage='COMPLETED' WHERE operation_id=?",(op,))
        except Exception:
            self.db.execute("UPDATE sent_material SET stage='CLEANUP_UNKNOWN' WHERE operation_id=?",(op,));raise
        return self.status(op)
