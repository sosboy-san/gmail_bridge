"""Owner-selected resolution of delivery and history review."""
import sqlite3,time
from contextlib import closing,contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote,urlencode
from phase3.errors import check,ApiError
from phase3.inbox import Inbox,identifier
from phase3.closed_drafts import source_table,ClosedDraftClient,delivery_retry,handle_delivery_failure
from phase3.gmail_drafts import DraftReader
from phase2.gmail_transport import GmailBinding,GmailError
from phase2.state import HISTORY_UNCONFIRMED,HISTORY_WAIVED,waive_history

ENDED={'ENDED_KEEP','ENDED_DISCARDED'}
DELETE_WAIT={'ENDED_DELETE_INTENT','ENDED_DELETE_UNKNOWN','ENDED_DRAFT_CHANGED'}

class SendReview:
    def __init__(self,root,factory,control,google=None,*,google_factory=None):
        self.root,self.factory,self.control,self.google=Path(root),factory,control,google
        self.google_factory=google_factory
    @contextmanager
    def inbox(self):
        from phase3.fresh_send import send_keys
        with Inbox(self.root/'sending/inbox',send_keys(self.root)['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600) as inbox:
            source_table(inbox);yield inbox
    def worker_db_path(self):
        return self.root/'sending/worker/state.sqlite'
    def worker_row(self,job):
        path=self.worker_db_path()
        if not path.exists():return None
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row;r=db.execute('SELECT state,phase,smtp_attempts,error FROM jobs WHERE job_id=?',(job,)).fetchone()
            return dict(r) if r else None
    def outcome(self,row):
        if row['eml_result_error'] is not None:
            return {'state':row['worker_state'],'smtp_attempts':row['smtp_attempts'],'error':row['eml_result_error']}
        return self.worker_row(row['job_id'])
    @staticmethod
    def state(row,job):return job['state'] if job else row['state']
    def status(self, operation=None):
        items=[]
        with self.inbox() as inbox:
            if operation is not None:
                rows = inbox.db.execute('SELECT * FROM operations WHERE operation_id=?',(identifier(operation),)).fetchall()
            else:
                rows = inbox.db.execute('SELECT * FROM operations ORDER BY rowid DESC').fetchall()
            for row in rows:
                source=inbox.db.execute('SELECT * FROM closed_drafts WHERE operation_id=?',(row['operation_id'],)).fetchone()
                if not source or source['stage'] in ENDED or source['stage']=='RETRY_RELEASED':continue
                job=self.outcome(row);state=self.state(row,job)
                eml=row['job_id']==row['operation_id']
                intent=delivery_retry(inbox,row['operation_id'])
                if intent and intent['generation']>intent['observed']:continue
                cleanup_review=source['stage'] in ('CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN')
                waiting=state in ('PENDING','READY','LEASED','PREPARED') and (operation is not None or time.time()-row['updated']>=30)
                if source['stage'] not in DELETE_WAIT and not cleanup_review and state not in ('UNKNOWN','FAILED','HISTORY_PENDING') and not waiting:continue
                subject='（件名を取得できません）';to=[]
                try:
                    from phase2.request import read_message
                    payload,raw=read_message(inbox.wire(row));to=payload['to']
                    msg=BytesParser(policy=policy.default).parsebytes(raw,headersonly=True)
                    subject=str(msg.get('Subject',''))[:200] or '（件名なし）'
                except Exception:pass
                with closing(self.factory()) as store:
                    binding,snapshot=store.delivery_snapshot(row['operation_id']);data=snapshot.to_dict()
                address=data['mail_accounts'][binding.account_id]['address'];gmail=data['gmail_accounts'][binding.gmail_account_id]['mailbox']
                from phase3.send_diagnostics import job_issue
                issue=job_issue(job) if job else None
                gmail_url='https://mail.google.com/mail/?'+urlencode({'authuser':gmail})
                if state=='HISTORY_PENDING':
                    gmail_url+='#search/'+quote('in:sent rfc822msgid:'+row['job_id']+'@phase2.example.invalid',safe='')
                else:
                    gmail_url+='#drafts'
                items.append(dict(issue=issue or '',operation_id=row['operation_id'],state=state,source_state=source['stage'],subject=subject,to=to,
                    address=address,created_at=row['updated'],can_end=state not in ('SENDING','SMTP_ACCEPTED','HISTORY_PENDING') and
                    not (eml and state in ('READY','LEASED','PENDING')),can_discard=state!='SENDING' and source['stage'] not in DELETE_WAIT,
                    can_waive_history=bool(source['stage']=='BOUND' and job and state=='HISTORY_PENDING' and job['error']==HISTORY_UNCONFIRMED),
                    sent_copy_state=dict(source).get('sent_state',''),
                    eml=eml,
                    retry_generation=(intent['observed'] if intent else 0) if not eml and source['stage']=='BOUND' and state in ('UNKNOWN','FAILED') else None,
                    gmail_url=gmail_url))
        return dict(available=True,items=items[:20],total=len(items))
    def _client(self,operation):
        with closing(self.factory()) as store:
            binding,snapshot=store.delivery_snapshot(operation);g=snapshot.to_dict()['gmail_accounts'][binding.gmail_account_id]
        google=self.google_factory() if self.google_factory else self.google
        return ClosedDraftClient(GmailBinding(binding.gmail_account_id,'history',g['mailbox'],google.credentials.root/(g['authorization_ref']+'.json')),
            allow_network=True,allow_writes=True,reload_token=True,token_loader=lambda:google.load(g))
    def act(self,body,*,operation=None):
        check(isinstance(body,dict),'SEND_REVIEW_INVALID')
        fields={'operation_id','expected_state','action','confirmed'}
        check(set(body)==(fields|{'generation'} if body.get('action')=='retry' else fields),'SEND_REVIEW_INVALID')
        op=body['operation_id'];identifier(op);action=body['action']
        check(operation is None or operation==op,'SEND_REVIEW_INVALID')
        check(action in ('keep','discard','check','retry','waive_history') and body['confirmed'] is True,'SEND_REVIEW_INVALID')
        with self.inbox() as inbox:
            source=inbox.db.execute('SELECT * FROM closed_drafts WHERE operation_id=?',(op,)).fetchone()
            row=inbox.row(op);check(row is not None and source is not None,'SEND_REVIEW_NOT_FOUND',404)
            if action=='waive_history':
                check(body['expected_state']=='HISTORY_PENDING','SEND_REVIEW_CHANGED',409)
                job=self.outcome(row)
                check(job is not None,'SEND_REVIEW_CHANGED',409)
                if job['state']=='COMPLETED' and job['error']==HISTORY_WAIVED:
                    return self.status(operation=operation)
                check(source['stage']=='BOUND' and job['state']=='HISTORY_PENDING' and job['error']==HISTORY_UNCONFIRMED,
                      'SEND_REVIEW_CHANGED',409)
                if row['eml_result_error'] is not None:
                    changed=inbox.db.execute("""UPDATE operations SET worker_state='COMPLETED',eml_result_error=?,worker_updated=?
                        WHERE operation_id=? AND worker_state='HISTORY_PENDING' AND eml_result_error=?""",
                        (HISTORY_WAIVED,int(inbox.clock()),op,HISTORY_UNCONFIRMED)).rowcount
                else:
                    path=self.worker_db_path()
                    with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,isolation_level=None)) as db:
                        changed=waive_history(db,row['job_id'])
                if not changed:
                    latest=self.outcome(inbox.row(op))
                    check(latest and latest['state']=='COMPLETED' and latest['error']==HISTORY_WAIVED,
                          'SEND_REVIEW_CHANGED',409)
                return self.status(operation=operation)
            if action=='retry':
                check(row['job_id']!=op,'SEND_REVIEW_CHANGED',409)
                service=SimpleNamespace(inbox=inbox,send_control=self.control,factory=self.factory)
                handle_delivery_failure(service,op,dict(draft_id=source['draft_id'],gmail_account_id=source['gmail_account_id'],
                                                       generation=body['generation'],action='retry'))
                return self.status(operation=operation)
            if source['stage'] in ENDED:return self.status(operation=operation)
            if action=='check':
                if source['stage'] in ('ENDED_DELETE_INTENT','ENDED_DELETE_UNKNOWN'):self._delete(inbox,source,check_only=True)
                elif self.state(row,self.outcome(row))=='UNKNOWN':
                    from phase3.source_sent import ENABLED,table
                    if ENABLED():
                        table(inbox)
                        inbox.db.execute("""UPDATE closed_drafts SET sent_state='CHECK_REQUESTED',sent_issue=''
                            WHERE operation_id=? AND stage NOT LIKE 'ENDED_%'
                            AND sent_state NOT IN ('CHECK_REQUESTED','CHECKING','VERIFIED')""",(op,))
                return self.status(operation=operation)
            check(action!='discard' or source['stage'] not in DELETE_WAIT,'SEND_REVIEW_DELETE_UNCONFIRMED',409)
            # Share the permission lock with authorize(begin=True). No cancellation
            # may race a live SMTP claim; UNKNOWN is retained, never reclassified.
            with closing(self.control.connect()) as gate:
                gate.execute('BEGIN IMMEDIATE')
                try:
                    permission=gate.execute('SELECT phase FROM send_permission').fetchone()
                    check(permission['phase'] not in ('PROCESSING','RECOVERING') and not self.control.smtp_active(),
                          'SEND_REVIEW_BUSY',409)
                    intent=delivery_retry(inbox,op)
                    check(not intent or intent['generation']==intent['observed'],'SEND_REVIEW_BUSY',409)
                    job=self.outcome(inbox.row(op));state=self.state(row,job)
                    check(state==body['expected_state'],'SEND_REVIEW_CHANGED',409)
                    check(state!='SENDING','SEND_REVIEW_BUSY',409)
                    check(row['job_id']!=op or state not in ('READY','LEASED','PENDING'),'SEND_REVIEW_BUSY',409)
                    check(action!='keep' or state not in ('SMTP_ACCEPTED','HISTORY_PENDING'),'SEND_REVIEW_ALREADY_SENT',409)
                    gate.execute('INSERT INTO send_intents(operation,epoch) VALUES(?,-1) ON CONFLICT(operation) DO UPDATE SET epoch=-1',(op,))
                    gate.commit()  # Persist the SMTP hold before closing source tracking.
                    inbox.db.execute('BEGIN IMMEDIATE')
                    try:
                        current=inbox.db.execute('SELECT stage FROM closed_drafts WHERE operation_id=?',(op,)).fetchone()[0]
                        check(current not in ENDED,'SEND_REVIEW_CHANGED',409)
                        check(action!='discard' or current not in DELETE_WAIT,'SEND_REVIEW_DELETE_UNCONFIRMED',409)
                        check(current!='ENDED_DELETE_INTENT','SEND_REVIEW_BUSY',409)
                        inbox.db.execute('INSERT OR IGNORE INTO closed_retired VALUES(?)',(op,))
                        target='ENDED_KEEP' if action=='keep' else 'ENDED_DELETE_INTENT'
                        inbox.db.execute('UPDATE closed_drafts SET stage=? WHERE operation_id=?',(target,op))
                        inbox.db.execute('COMMIT')
                    except BaseException:inbox.db.execute('ROLLBACK');raise
                    gate.commit()
                except BaseException:gate.rollback();raise
            if action=='discard':self._delete(inbox,{**dict(source),'stage':'ENDED_DELETE_INTENT'})
        return self.status(operation=operation)
    def _delete(self,inbox,source,*,check_only=False):
        op=source['operation_id']
        try:
            client=self._client(op)
            draft=client.request('GET','drafts/'+source['draft_id'],params={'format':'minimal'})
        except GmailError as error:
            if error.status==404:inbox.db.execute("UPDATE closed_drafts SET stage='ENDED_DISCARDED' WHERE operation_id=?",(op,));return
            inbox.db.execute("UPDATE closed_drafts SET stage='ENDED_DELETE_UNKNOWN' WHERE operation_id=?",(op,));return
        if draft.get('message',{}).get('id')!=source['message_id']:
            inbox.db.execute("UPDATE closed_drafts SET stage='ENDED_DRAFT_CHANGED' WHERE operation_id=?",(op,));return
        if check_only:return
        try:client.request('DELETE','drafts/'+source['draft_id'])
        except GmailError:
            inbox.db.execute("UPDATE closed_drafts SET stage='ENDED_DELETE_UNKNOWN' WHERE operation_id=?",(op,));return
        inbox.db.execute("UPDATE closed_drafts SET stage='ENDED_DISCARDED' WHERE operation_id=?",(op,))
