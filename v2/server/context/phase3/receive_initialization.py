"""Management requests are durable; only the receiver may perform IMAP init.

No sockets, credentials, DB reset, or automatic retry in an HTTP request.
An interrupted/uncertain request always requires review, never re-enrollment.
"""
from contextlib import closing
from pathlib import Path
import re
import json

from phase3.product_config import require,identifier
from phase3.receive_policy import encode_policy,decode_policy


def create_requests(store):
    store.db.execute('''CREATE TABLE IF NOT EXISTS product_receive_init_requests(
        id TEXT PRIMARY KEY,account TEXT UNIQUE NOT NULL,revision INTEGER NOT NULL,
        policy TEXT NOT NULL,state TEXT NOT NULL,result_id TEXT,error TEXT)''')


def requests_exist(store):
    return store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product_receive_init_requests'").fetchone() is not None


def save_plans(store, snapshot, policies):
    """Part of the settings CAS transaction. No IMAP or worker acknowledgement."""
    import uuid
    require(isinstance(policies,dict),'RECEIVE_INIT_POLICY_REQUIRED')
    encoded={key:encode_policy(value) for key,value in policies.items()}
    data=snapshot.to_dict()
    require(all(key in data['mail_accounts'] and (data['mail_accounts'][key].get('receive') or {}).get('imap')
                for key in encoded),'RECEIVE_NOT_ENABLED')
    if not requests_exist(store):
        create_requests(store)
    records=ReceiveInitialization._records(store)
    for key,policy in encoded.items():
        require(key not in records,'RECEIVE_ACCOUNT_ALREADY_INITIALIZED')
        previous=store.db.execute('SELECT * FROM product_receive_init_requests WHERE account=?',(key,)).fetchone()
        require(not previous or previous['state']=='PLANNED','RECEIVE_INIT_REVIEW_REQUIRED')
        store.db.execute('''INSERT INTO product_receive_init_requests VALUES(?,?,?,?,?,NULL,NULL)
            ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,policy=excluded.policy''',
            (uuid.uuid4().hex,key,snapshot.to_dict()['revision'],policy,'PLANNED'))


class ReceiveInitialization:
    def __init__(self,factory,*,worker_connected=False):
        require(type(worker_connected) is bool,'RECEIVE_INIT_INVALID')
        self.factory=factory;self.connected=worker_connected
        if not worker_connected:return  # Display existing records without a schema change.
        with closing(factory()) as s:
            if not requests_exist(s):
                with s.transaction():
                    if not requests_exist(s):
                        create_requests(s)

    def prepare_start(self, *, queue=True):
        """Validate every selected account before queuing any first discovery.

        A plan is only permission after an explicit receive ON. Old completed,
        running and unknown records are never reset or queued again.
        """
        require(self.connected,'RECEIVE_INIT_NOT_CONNECTED')
        from phase3.v1_receiver import source_identity
        with closing(self.factory()) as s,s.transaction():
            current=s.current();version=current['saved_revision']
            require(version and version==current['requested_revision'],'SETTINGS_REVISION_CONFLICT')
            snapshot=s.snapshot(version);data=snapshot.to_dict();records=self._records(s)
            selected=snapshot.selected_accounts('receive')
            require(bool(selected),'RECEIVE_NOT_ENABLED')
            queued=[]
            for key in selected:
                record=records.get(key)
                if record:
                    require(record['state']=='IMPORTED','RECEIVE_INIT_REVIEW_REQUIRED')
                    require(json.loads(record['identity'])==source_identity(
                        data['mail_accounts'][key]['receive'],data['gmail_accounts'][data['mail_accounts'][key]['receive']['gmail_account_id']]),
                        'RECEIVER_STATE_REBIND_REQUIRED')
                    continue
                row=s.db.execute('SELECT * FROM product_receive_init_requests WHERE account=?',(key,)).fetchone()
                require(row is not None,'RECEIVE_INIT_POLICY_REQUIRED')
                require(row['state'] in ('PLANNED','QUEUED'),'RECEIVE_INIT_REVIEW_REQUIRED')
                accepted=s.snapshot(row['revision']).to_dict();before=accepted['mail_accounts'][key]['receive'];now=data['mail_accounts'][key]['receive']
                require(source_identity(before,accepted['gmail_accounts'][before['gmail_account_id']])==
                        source_identity(now,data['gmail_accounts'][now['gmail_account_id']]),'RECEIVER_STATE_REBIND_REQUIRED')
                queued.append(row['id'])
            for request_id in queued if queue else ():
                s.db.execute("UPDATE product_receive_init_requests SET state='QUEUED',revision=? WHERE id=?",(version,request_id))

    @staticmethod
    def _records(store):
        if not store.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_migrations'").fetchone():return {}
        return {r['account']:dict(r) for r in store.db.execute('SELECT * FROM product_receive_migrations')}

    def status(self):
        with closing(self.factory()) as s:
            current=s.current();records=self._records(s);accounts=[]
            legacy_accounts=set()
            if s.db.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_settings_import'").fetchone():
                legacy_accounts={'mail-v1-'+row['digest'][:10] for row in s.db.execute('SELECT digest FROM legacy_settings_import')}
            requests=({r['account']:dict(r) for r in s.db.execute('SELECT * FROM product_receive_init_requests')}
                      if s.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_init_requests'").fetchone() else {})
            for key,a in (current['settings'] or {}).get('mail_accounts',{}).items():
                if not a.get('receive'):continue
                record=records.get(key);request=requests.get(key)
                state=(request['state'] if request and request['state'] in ('UNKNOWN','RUNNING') else
                       'INITIALIZED' if record and record['state']=='IMPORTED' else
                       'REVIEW_REQUIRED' if record else request['state'] if request else 'NOT_INITIALIZED')
                # RUNNING is not evidence that a Worker is still alive.
                if state=='RUNNING':state='RESULT_UNCONFIRMED'
                accounts.append(dict(id=key,address=a['address'],state=state,
                    request_id=request['id'] if request else None,
                    error=request['error'] if request else None,
                    initial_policy=decode_policy(request['policy']) if request else None,
                    initial_policy_fixed=key in legacy_accounts,
                    can_initialize=bool(self.connected and a['receive'].get('imap') and
                        a['receive'].get('gmail_account_id') in current['settings']['gmail_accounts'] and
                        a['enabled'] and not record and (not request or request['state']=='PLANNED') and
                        current['saved_revision']==current['requested_revision'] and
                        current['settings']['operating_mode']!='send_only')))
            return dict(available=True,worker_connected=self.connected,saved_revision=current['saved_revision'],accounts=accounts)

    def request(self,body):
        require(self.connected,'RECEIVE_INIT_NOT_CONNECTED')
        require(isinstance(body,dict) and set(body)=={'request_id','account_id','expected_revision','existing_mail','confirmed'},'RECEIVE_INIT_INVALID')
        require(isinstance(body['request_id'],str) and re.fullmatch('[0-9a-f]{32}',body['request_id']) is not None,'RECEIVE_INIT_INVALID')
        identifier(body['account_id'])
        require(type(body['expected_revision']) is int and body['expected_revision']>0 and body['confirmed'] is True,'RECEIVE_INIT_INVALID')
        policy=encode_policy(body['existing_mail'])
        with closing(self.factory()) as s,s.transaction():
            previous=s.db.execute('SELECT * FROM product_receive_init_requests WHERE id=?',(body['request_id'],)).fetchone()
            if previous:
                require((previous['account'],previous['revision'],previous['policy'])==
                        (body['account_id'],body['expected_revision'],policy),'RECEIVE_INIT_REQUEST_CONFLICT')
            else:
                current=s.current();require(current['saved_revision']==current['requested_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT')
                snapshot=s.snapshot(body['expected_revision']);require(body['account_id'] in snapshot.selected_accounts('receive'),'RECEIVE_NOT_ENABLED')
                r=snapshot.to_dict()['mail_accounts'][body['account_id']]['receive']
                require(r.get('imap') and r.get('gmail_account_id') in snapshot.to_dict()['gmail_accounts'],'RECEIVE_INIT_INVALID')
                require(body['account_id'] not in self._records(s),'RECEIVE_ACCOUNT_ALREADY_INITIALIZED')
                require(not s.db.execute('SELECT 1 FROM product_receive_init_requests WHERE account=?',(body['account_id'],)).fetchone(),'RECEIVE_INIT_REVIEW_REQUIRED')
                s.db.execute('INSERT INTO product_receive_init_requests VALUES(?,?,?,?,?,?,?)',
                    (body['request_id'],body['account_id'],body['expected_revision'],policy,'QUEUED',None,None))
        return self.status()

    def process_next(self,worker):
        """Call at a trusted receiver boundary, never from the management API.

        A RUNNING row is deliberately not claimed again after a crash. Even a
        failure after successful IMAP init cannot cause a second initialization.
        """
        require(self.connected,'RECEIVE_INIT_NOT_CONNECTED')
        with closing(self.factory()) as s,closing(worker.migration.factory()) as other:
            require(Path(s.db.execute('PRAGMA database_list').fetchone()[2]).resolve()==
                    Path(other.db.execute('PRAGMA database_list').fetchone()[2]).resolve(),'RECEIVE_INIT_STORE_MISMATCH')
        with closing(self.factory()) as s,s.transaction():
            row=s.db.execute("SELECT * FROM product_receive_init_requests WHERE state='QUEUED' ORDER BY rowid LIMIT 1").fetchone()
            if not row:return None
            row=dict(row)
            if s.status()['requested_revision']!=row['revision'] or s.status()['saved_revision']!=row['revision']:
                s.db.execute("UPDATE product_receive_init_requests SET state='REJECTED',error='SETTINGS_REVISION_CONFLICT' WHERE id=?",(row['id'],))
                return {'state':'REJECTED'}
            s.db.execute("UPDATE product_receive_init_requests SET state='RUNNING' WHERE id=?",(row['id'],))
        try:
            record=worker.initialize_account(row['account'],existing_mail=decode_policy(row['policy']),expected_revision=row['revision'])
            require(record['account']==row['account'] and record['state']=='IMPORTED','RECEIVE_INIT_RESULT_INVALID')
            with closing(self.factory()) as s:
                s.db.execute("UPDATE product_receive_init_requests SET state='COMPLETED',result_id=? WHERE id=?",(record['id'],row['id']))
            return {'state':'COMPLETED','migration_id':record['id']}
        except Exception as error:
            reason=str(error) if isinstance(error,ValueError) and str(error) in (
                'V1_STATE_UIDVALIDITY_MISMATCH','V1_STATE_COPY_REQUIRED','V1_STATE_COPY_INVALID',
                'V1_STATE_RECORD_REVIEW_REQUIRED','V1_STATE_SOURCE_MISMATCH') else 'RECEIVE_INIT_REVIEW_REQUIRED'
            with closing(self.factory()) as s:
                s.db.execute("UPDATE product_receive_init_requests SET state='UNKNOWN',error=? WHERE id=?",(reason,row['id']))
            return {'state':'UNKNOWN'}
