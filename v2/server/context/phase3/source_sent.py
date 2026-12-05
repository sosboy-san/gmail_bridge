"""Source-account Sent copy and positive-only reconciliation; never sends SMTP.

All searches are exact Message-ID + Bridge job headers, readonly selection and
BODY.PEEK. Only an SMTP_ACCEPTED/HISTORY_PENDING/COMPLETED job may APPEND.
"""
import email.policy
from email.parser import BytesParser
from email.utils import getaddresses
import os,re,time
from contextlib import closing
from phase3.errors import ApiError
from phase3.mail_settings import secret_identity

ENABLED=lambda:os.environ.get('BRIDGE_SOURCE_SENT')=='1'

class SentFailure(Exception):pass

def table(inbox):
    from phase3.closed_drafts import source_table
    source_table(inbox)
    columns={r[1] for r in inbox.db.execute('PRAGMA table_info(closed_drafts)')}
    if 'sent_state' not in columns:inbox.db.execute("ALTER TABLE closed_drafts ADD COLUMN sent_state TEXT NOT NULL DEFAULT ''")
    if 'sent_issue' not in columns:inbox.db.execute("ALTER TABLE closed_drafts ADD COLUMN sent_issue TEXT NOT NULL DEFAULT ''")

def mark(inbox,operation,state,issue=''):
    inbox.db.execute('UPDATE closed_drafts SET sent_state=?,sent_issue=? WHERE operation_id=?',(state,issue,operation))

def sent_folder(client):
    status,lines=client.list()
    if status!='OK':raise SentFailure('SENT_FOLDER_UNAVAILABLE')
    entries=[]
    for line in lines or []:
        if not isinstance(line,bytes):continue
        match=re.fullmatch(rb'\(([^)]*)\) (?:NIL|"(?:[^"\\]|\\.)*") (.+)',line)
        if match:entries.append((match[1],match[2]))
    folders=[name for flags,name in entries if b'\\sent' in flags.lower().split()]
    if not folders:folders=[name for flags,name in entries if name.strip(b'"').lower() in (b'sent',b'sent messages',b'sent items')]
    if len(folders)!=1:raise SentFailure('SENT_FOLDER_UNAVAILABLE')
    return folders[0]

def found(client,job_id,address):
    message_id='<'+job_id+'@phase2.example.invalid>'
    status,items=client.uid('SEARCH',None,'HEADER','Message-ID','"'+message_id+'"')
    if status!='OK':raise SentFailure('SENT_CHECK_FAILED')
    uids=items[0].split() if items and items[0] else []
    if len(uids)>10:raise SentFailure('SENT_COPY_REVIEW')
    for uid in uids:
        if not re.fullmatch(rb'[0-9]+',uid):raise SentFailure('SENT_CHECK_FAILED')
        status,data=client.uid('FETCH',uid,'(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID X-SEND-BRIDGE-JOB FROM)])')
        if status!='OK':raise SentFailure('SENT_CHECK_FAILED')
        headers=[x[1] for x in data or [] if isinstance(x,tuple) and isinstance(x[1],bytes)]
        if len(headers)!=1 or len(headers[0])>16384:raise SentFailure('SENT_CHECK_FAILED')
        value=BytesParser(policy=email.policy.default).parsebytes(headers[0],headersonly=True)
        froms=[a.casefold() for _,a in getaddresses(value.get_all('From',[]))]
        if value.get('Message-ID')==message_id and value.get('X-Send-Bridge-Job')==job_id and froms==[address.casefold()]:return True
    if uids:raise SentFailure('SENT_COPY_REVIEW')
    return False

def connection(worker,account_id,account):
    from phase3.fresh_receive import public_imap_factory
    from phase3.mail_connections import tls_context
    server=(account.get('receive') or {}).get('imap')
    if not server:raise SentFailure('SENT_NOT_CONFIGURED')
    # Credential rotation is allowed only for the same frozen IMAP target.
    with closing(worker.boundary.factory()) as settings:
        current=settings.applied('send').to_dict()['mail_accounts'].get(account_id,{})
    newer=(current.get('receive') or {}).get('imap')
    if newer and current.get('address')==account['address'] and secret_identity(account_id,'imap',newer)==secret_identity(account_id,'imap',server):server=newer
    if not worker.allow_network:raise SentFailure('SENT_CONNECTION_FAILED')
    password=worker.boundary.vault.resolve_password(server['credential_ref'],secret_identity(account_id,'imap',server))
    client=public_imap_factory(server['tls']=='implicit')(server['host'],server['port'],timeout=15)
    try:
        if server['tls']=='starttls':client.starttls(ssl_context=tls_context())
        if client.login(server['username'],password)[0]!='OK':raise SentFailure('SENT_AUTH_FAILED')
        return client
    except Exception:
        try:client.shutdown()
        except Exception:pass
        raise SentFailure('SENT_AUTH_FAILED') from None

def run(worker):
    if not ENABLED():return
    from phase3.closed_drafts import source_row
    from phase2.request import verify
    from phase3.beta_runtime import sender_history_mime
    table(worker.inbox)
    for entry in worker.inbox.db.execute("SELECT operation_id FROM closed_drafts WHERE stage!='RETRY_RELEASED' AND operation_id NOT IN (SELECT operation_id FROM closed_retired)").fetchall():
        operation=entry['operation_id'];source=source_row(worker.inbox,operation);row=worker.inbox.row(operation)
        if row is None or source['sent_state'] in ('VERIFIED','NOT_REQUIRED'):continue
        job=worker.store.row(row['job_id'])
        if not job:continue
        checking=job['state']=='UNKNOWN' and source['sent_state']=='CHECK_REQUESTED'
        accepted=job['state'] in ('SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED')
        if not checking and (not accepted or source['sent_state'] in ('FAILED','UNKNOWN','APPEND_INTENT','CHECK_FAILED','NOT_FOUND')):continue
        if accepted and getattr(worker.store,'eml_row',lambda _:None)(row['job_id']) is not None:
            from phase3.eml_slot import EmlSlot
            if (worker.store.eml_archive_pending(row['job_id'])
                    or not EmlSlot(worker.inbox).history_path(operation).exists()):
                continue
        client=None;appending=False
        try:
            with closing(worker.boundary.factory()) as settings:binding,config=settings.delivery_snapshot(operation)
            account=config.to_dict()['mail_accounts'][binding.account_id]
            if not checking and account.get('sent_copy','gmail_only')!='source_and_gmail':
                mark(worker.inbox,operation,'NOT_REQUIRED');continue
            mark(worker.inbox,operation,'CHECKING' if checking else 'SAVING')
            client=connection(worker,binding.account_id,account);folder=sent_folder(client)
            if client.select(folder,readonly=True)[0]!='OK':raise SentFailure('SENT_FOLDER_UNAVAILABLE')
            present=found(client,row['job_id'],account['address'])
            if checking:
                if present:
                    worker.store.transition(row['job_id'],'UNKNOWN','SMTP_ACCEPTED',error='SMTP_CONFIRMED_IN_SENT')
                    mark(worker.inbox,operation,'VERIFIED');worker.inbox.publish(worker.store)
                else:mark(worker.inbox,operation,'NOT_FOUND','SMTP_RESULT_UNKNOWN')
                continue
            if not present:
                if not worker.allow_writes:raise SentFailure('SENT_WRITE_NOT_APPROVED')
                item=verify(worker.store.load(row['job_id']),worker.keys,worker.job_policy(config,binding,row),worker.clock(),check_expiry=False)
                raw=sender_history_mime(item)
                mark(worker.inbox,operation,'APPEND_INTENT');appending=True
                status,_=client.append(folder,'(\\Seen)',None,raw)
                if status!='OK':appending=False;raise SentFailure('SENT_SAVE_REJECTED')
                if not found(client,row['job_id'],account['address']):raise SentFailure('SENT_SAVE_UNKNOWN')
            mark(worker.inbox,operation,'VERIFIED')
        except SentFailure as error:mark(worker.inbox,operation,'UNKNOWN' if appending else 'CHECK_FAILED' if checking else 'FAILED',str(error))
        except Exception:mark(worker.inbox,operation,'UNKNOWN' if appending else 'CHECK_FAILED' if checking else 'FAILED','SENT_SAVE_UNKNOWN' if appending else 'SENT_CONNECTION_FAILED')
        finally:
            if client:
                try:client.logout()
                except Exception:pass
