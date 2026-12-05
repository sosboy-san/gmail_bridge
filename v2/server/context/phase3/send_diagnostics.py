"""Content-free delivery-stage projection. Never mutates jobs or retries mail."""
from contextlib import closing
from phase2.state import HISTORY_UNCONFIRMED

CODES=frozenset({'REQUEST_REJECTED','REQUEST_HELD','REQUEST_INTERRUPTED','HISTORY_PREPARATION_FAILED','SMTP_CONNECT_FAILED','SMTP_AUTH_FAILED',
                 'SMTP_CONNECT_TIMEOUT','SMTP_SEND_TIMEOUT','SMTP_DATA_TIMEOUT',
                 'SMTP_RECIPIENT_REJECTED','SMTP_REJECTED','SMTP_MESSAGE_TOO_LARGE','SMTP_RESULT_UNKNOWN',
                 'HISTORY_PENDING','HISTORY_REVIEW'})


def public_counts(value):
    if not isinstance(value,dict):return {}
    return {k:n for k,n in value.items() if k in CODES and type(n) is int and 0<n<=10**9}


def job_issue(row):
    state=row['state'];error=row.get('error','')
    if state=='UNKNOWN':return 'SMTP_DATA_TIMEOUT' if error=='SMTP_DATA_TIMEOUT' else 'SMTP_RESULT_UNKNOWN'
    if state in ('SMTP_ACCEPTED','HISTORY_PENDING'):
        return 'HISTORY_REVIEW' if error in ('HISTORY_CONFLICT','HISTORY_SPOOL_INVALID',HISTORY_UNCONFIRMED) else 'HISTORY_PENDING'
    if state=='FAILED':
        if error=='EML_SEND_INTERRUPTED':return 'REQUEST_INTERRUPTED'
        if error=='EML_SEND_DISCARDED':return 'REQUEST_DISCARDED'
        if error in ('SMTP_CONNECT_TIMEOUT','SMTP_SEND_TIMEOUT'):return error
        if error=='HISTORY_PREPARATION_FAILED':return error
        if error in ('SMTP_PRE_DATA_DISCONNECT','SMTP_CONNECT_REJECTED','SMTP_EHLO_REJECTED'):return 'SMTP_CONNECT_FAILED'
        if error=='SMTP_AUTH_FAILED':return 'SMTP_AUTH_FAILED'
        if error=='SMTP_MESSAGE_TOO_LARGE':return error
        if error=='SMTP_RCPT_REJECTED':return 'SMTP_RECIPIENT_REJECTED'
        if error in ('SMTP_MAIL_REJECTED','SMTP_DATA_REJECTED','SMTP_FINAL_REJECTED','SMTP_TRIAL_POLICY','SMTP_BETA_POLICY','LOCAL_POLICY'):
            return 'SMTP_REJECTED'
        return 'SMTP_RESULT_UNKNOWN' if row.get('smtp_attempts',0)>0 else 'REQUEST_REJECTED'
    return None


def attention_counts(worker):
    """One classification per accepted operation, using metadata only."""
    counts={}
    with closing(worker.send_control.connect()) as db:
        epoch=db.execute('SELECT epoch FROM send_permission').fetchone()[0]
        intents={r[0]:r[1] for r in db.execute('SELECT operation,epoch FROM send_intents')}
    for source in worker.inbox.db.execute('SELECT operation_id,job_id,state FROM operations').fetchall():
        if worker.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_retired'").fetchone() and worker.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(source['operation_id'],)).fetchone():continue
        row=worker.store.row(source['job_id']);issue=job_issue(dict(row)) if row else None
        if not issue and (not row or row['state']=='PENDING'):
            if source['state']=='REJECTED':issue='REQUEST_REJECTED'
            elif source['state'] in ('READY','LEASED','INGESTED'):
                operation=source['operation_id']
                if operation in intents:
                    bound_epoch=intents[operation]
                else:
                    with closing(worker.boundary.factory()) as settings:
                        bound_epoch=settings.delivery_epoch(operation)
                if bound_epoch!=epoch:issue='REQUEST_HELD'
        if issue in CODES:counts[issue]=counts.get(issue,0)+1
    return counts


def publish_attention(worker):
    groups=attention_counts(worker)
    worker.send_control.attention(sum(groups.values()),'SMTP_RESULT_UNKNOWN' if groups.get('SMTP_RESULT_UNKNOWN') or groups.get('SMTP_DATA_TIMEOUT') else
                                  'HISTORY_PENDING' if groups.get('HISTORY_PENDING') or groups.get('HISTORY_REVIEW') else
                                  'DELIVERY_HELD' if groups else None,breakdown=groups)
