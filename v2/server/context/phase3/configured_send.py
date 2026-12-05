"""Settings-backed composition of the proven producer, SMTP and history Worker.

No network on construction/import. Deployment owns queues/keys, permitted
endpoints/recipients and session identities; settings SQLite owns mail routing.
Legacy beta/D3 entry points are deliberately unchanged.
"""
from contextlib import closing,ExitStack,nullcontext
from dataclasses import replace
import json
import time
import threading

from phase2.request import Policy, verify, Rejected
from phase2.ports import HistoryRecord,HistoryFailure
from phase2.worker import Worker
from phase2.gmail_transport import GmailBinding,GmailError
from phase3.beta_runtime import BetaHistory, BetaHistoryClient, sender_history_mime
from phase3.gmail_registration import SCOPES
from phase3.inbox import SqliteInboxQueuePort,identifier as operation_identifier,sqlite_busy
from phase3.mail_settings import secret_identity
from phase3.product_config import ProductConfigError, require, identifier
from phase3.service import ProducerService
from phase3.smtp_trial import BetaSMTP


def policy_for(configuration, account_id, recipients):
    data=configuration.to_dict();account=data['mail_accounts'][account_id]
    return Policy({account_id:account['address']},frozenset(recipients),
                  account['history']['gmail_account_id'],max_lifetime=600,
                  queue_account_id='nas-queue',smtp_beta=True)


class RegisteredGoogle:
    """Private adapter for Web registration generations; never a management GET."""
    def __init__(self,credentials,*,clock=time.time):
        self.credentials,self.clock=credentials,clock

    def load(self,gmail):
        identifier(gmail['authorization_ref'])
        path=self.credentials.root/(gmail['authorization_ref']+'.json')
        try:
            self.credentials._check(path)
            require(path.stat().st_size<=65536,'REFERENCE_UNAVAILABLE')
            value=self.credentials.read_file(path)
            require(value['mailbox']==gmail['mailbox'] and value['expires_at']>self.clock(),
                    'GMAIL_REAUTHORIZATION_REQUIRED')
            require(set(SCOPES['send_only'])<=set(value['scopes']) or
                    bool({'https://www.googleapis.com/auth/gmail.modify','https://mail.google.com/'} & set(value['scopes'])),
                    'GMAIL_REAUTHORIZATION_REQUIRED')
            token=value['access_token']
            require(isinstance(token,str) and 0<len(token)<=16384 and all(32<ord(c)<127 for c in token),
                    'REFERENCE_UNAVAILABLE')
            return token
        except ProductConfigError:raise
        except Exception:raise ProductConfigError('REFERENCE_UNAVAILABLE') from None

    def client(self,account_id,gmail,*,allow_network=False,allow_writes=False):
        path=self.credentials.root/(gmail['authorization_ref']+'.json')
        return BetaHistoryClient(GmailBinding(account_id,'history',gmail['mailbox'],path),
            allow_network=allow_network,allow_writes=allow_writes,reload_token=True,
            token_loader=lambda:self.load(gmail))


class SendBoundary:
    """Atomically publish API+send snapshots at a processing boundary, not per HTTP save."""
    def __init__(self,store_factory,vault,google,endpoints):
        self.factory,self.vault,self.google=store_factory,vault,google
        self.endpoints=frozenset(tuple(x) for x in endpoints)

    def apply(self):
        with closing(self.factory()) as store:
            version=store.status()['requested_revision']
            if not version:return False
            def validate(configuration):
                data=configuration.to_dict()
                for key in configuration.selected_accounts('send'):
                    a=data['mail_accounts'][key];s=a['smtp']
                    require((s['host'],s['port'],s['tls'],s['auth']) in self.endpoints,
                            'NETWORK_CONFIGURATION_REQUIRED')
                    self.vault.resolve_password(s['credential_ref'],secret_identity(key,'smtp',s))
                    self.google.load(data['gmail_accounts'][a['history']['gmail_account_id']])
            store.apply_configuration(version,validate,components=('api','send'))
        return True


class SettingsProducer:
    """Existing prepare/commit/status with durable, immutable settings bindings."""
    def __init__(self,inbox,settings_factory,key,*,key_id,recipients,**producer_options):
        self.inbox,self.factory,self.key=inbox,settings_factory,key
        self.key_id,self.recipients,self.options=key_id,recipients,producer_options

    def _service(self,operation,account_id=None,*,send_epoch=None):
        with closing(self.factory()) as store:
            if account_id is not None:
                # Never attach a new binding to a pre-existing legacy operation.
                if self.inbox.row(operation):store.delivery_snapshot(operation)
                with getattr(self,'timing',nullcontext)('api_settings_pin'):
                    store.pin_delivery(operation,account_id,send_epoch=send_epoch)
            binding,config=store.delivery_snapshot(operation)
        return ProducerService(self.inbox,policy_for(config,binding.account_id,self.recipients_for(operation)),
                               self.key,key_id=self.key_id,**self.options)

    def recipients_for(self,operation):return self.recipients

    def prepare(self,operation,principal,data,*,_source_verified=False,record_source=None,send_epoch=None):
        require(isinstance(data,dict),'REQUEST_INVALID')
        service=self._service(operation,data.get('sender_account_id'),send_epoch=send_epoch)
        with getattr(self,'timing',nullcontext)('api_queue_prepare'):
            return service.prepare(operation,principal,data,_source_verified=_source_verified,record_source=record_source)

    def commit(self,operation,principal,body):
        row=self.inbox.row(operation)
        if row and row['state']=='PREPARED':
            with closing(self.factory()) as store:store.validate_delivery(operation,component='api')
        service=self._service(operation)
        with getattr(self,'timing',nullcontext)('api_queue_commit'):
            return service.commit(operation,principal,body)

    def status(self,operation):
        # Status remains readable for legacy retained jobs without adding a binding.
        operation_identifier(operation)
        row=self.inbox.row(operation)
        require(row is not None,'SETTINGS_NOT_FOUND')
        return ProducerService.summary(row)

    def sender_configuration(self):
        with closing(self.factory()) as store:
            config=store.applied('api');data=config.to_dict()
        enabled=set(config.selected_accounts('send'))
        return {'senders':list(config.public_senders()),
                'reply_labels':{label:account for label,account in data['reply_labels'].items() if account in enabled}}


class SelectedQueue(SqliteInboxQueuePort):
    def __init__(self,*args,operation,**kwargs):
        super().__init__(*args,**kwargs);self.operation=operation
    def poll(self):return super().poll(operation=self.operation)


class CycleHistoryPort(BetaHistory.port_type):
    """Reuse one fresh negative search only for the immediate first insert."""
    def find(self,job):
        self._absence=None
        self._prefetch_used_at=None
        result=super().find(job)
        row=self.journal.get(self.account_id,self.kind,job)
        if result is None and self._unused(row,job):
            self._absence=(job,dict(row),self._prefetch_used_at if self._prefetch_used_at is not None else time.monotonic())
        return result

    def _unused(self,row,job):
        return bool(row and row['state']=='PREPARED' and not row['remote_id'] and
            not self.client.store.db.execute('SELECT 1 FROM d3_post_budget WHERE job_id=?',(job,)).fetchone())

    def _candidate(self,job,message_id):
        prefetched=getattr(self,'_prefetched_absence',None);self._prefetched_absence=None
        if not getattr(self,'_inserting',False) and prefetched and prefetched[0]==job:
            row=self.journal.get(self.account_id,self.kind,job)
            if row==prefetched[1] and self._unused(row,job) and time.monotonic()-prefetched[2]<=2:
                self._prefetch_used_at=prefetched[2]
                return None
        cached=getattr(self,'_absence',None);self._absence=None
        if getattr(self,'_inserting',False) and cached and cached[0]==job:
            row=self.journal.get(self.account_id,self.kind,job)
            if row==cached[1] and self._unused(row,job) and time.monotonic()-cached[2]<=2:
                return None
        return super()._candidate(job,message_id)

    def insert(self,record):
        self._inserting=True
        self.verified_insert=None
        try:return super().insert(record)
        finally:self._inserting=False;self._absence=None

    def _record(self,job,candidate):
        record=super()._record(job,candidate)
        if getattr(self,'_inserting',False):
            self.verified_insert=record
        return record


def history_namespace(db,account_id,mailbox):
    """The immutable mailbox binding chooses the journal namespace."""
    import hashlib
    legacy=db.execute('SELECT mailbox_hash FROM gmail_bindings WHERE account_id=?',(account_id,)).fetchone()
    mailbox_hash=hashlib.sha256(mailbox.casefold().encode('ascii')).hexdigest()
    if legacy and legacy[0]!=mailbox_hash:
        return 'history-'+hashlib.sha256((account_id+'\0'+mailbox.casefold()).encode('ascii')).hexdigest()[:40]
    return account_id


class ConfiguredHistory(BetaHistory):
    prepare_after_smtp = False

    def validate_target(self, verified):
        # Closed direct requests are signed after the parent is authenticated.
        # History I/O belongs to the post-SMTP pass for these requests.
        return self.prepare_after_smtp or super().validate_target(verified)

    def preflight(self):
        client=self.client_factory();profile=client.request('GET','profile')
        if (client.account_id!=self.account_id or client.mailbox!=self.mailbox
                or profile.get('emailAddress','').casefold()!=self.mailbox.casefold()):
            raise HistoryFailure('D3_HISTORY_PREFLIGHT_FAILED')
        labels=client.request('GET','labels').get('labels',[])
        preferred=self.config['history_label']
        matches=[x for x in labels if preferred and x.get('name')==preferred]
        # Additional labels are optional. Never create one just to send mail.
        self.history_label=preferred if len(matches)==1 else 'SENT'
        if len([x for x in labels if x.get('name')==self.history_label])!=1:
            raise HistoryFailure('HISTORY_PREPARATION_FAILED')
        if 'SENT' in self.record_labels() and len([x for x in labels if x.get('id')=='SENT' and x.get('name')=='SENT'])!=1:
            raise HistoryFailure('HISTORY_PREPARATION_FAILED')

    def record_labels(self):
        required=getattr(self,'_frozen_labels',None)
        return (self.history_label,)+(('SENT',) if self.history_label!='SENT' and (required is None or 'SENT' in required) else ())

    def restore_label(self,job):
        row=self.journal.get(self.account_id,'history',job)
        if row:
            labels=json.loads(row['required_labels'])
            if not (isinstance(labels,list) and 1<=len(labels)<=2 and len(set(labels))==len(labels) and set(labels)<=set((self.config['history_label'],'SENT'))):
                raise HistoryFailure('HISTORY_PREPARATION_FAILED')
            self._frozen_labels=frozenset(labels)
            self.history_label=next((label for label in labels if label!='SENT'),'SENT')

    def _port(self,job):
        self.restore_label(job)
        if self.prepare_after_smtp and job not in self.ports and not getattr(self,'_frozen_labels',None):
            # On recovery, a journal entry keeps the original label choice.
            # A new history operation resolves its label before reserving it.
            self.preflight()
        return super()._port(job)

    def prepare_job(self,job):
        # Binding and durable history preparation must finish before SMTP claim.
        return self._port(job)

    def __init__(self,config,*args,fast=False,request_timing=None,**kwargs):
        self.account_id=config['history_account_id'];self.history_label=config['history_label'] or 'SENT'
        super().__init__(config,*args,**kwargs)
        # Preserve the legacy ledger for its mailbox; a different Gmail gets
        # a separate namespace, including when the logical account ID is reused.
        namespace=history_namespace(self.journal.db,self.account_id,self.mailbox)
        if namespace!=self.account_id:
            self.journal=MailboxHistoryJournal(self.journal,self.account_id,namespace)
        import os
        self.fast=fast or os.environ.get('BRIDGE_HISTORY_FAST')=='1'
        self.just_verified={}
        self._prefetch=None
        if self.fast:
            self.port_type=CycleHistoryPort
            factory=self.client_factory;client=None
            def shared_client():
                nonlocal client
                if client is None:
                    current=factory()
                    client=current if isinstance(current,HistoryMetadataClient) else HistoryMetadataClient(current,timing=request_timing)
                return client
            self.client_factory=shared_client

    def start_prefetch(self,job,span=lambda:nullcontext()):
        if not self.fast or self._prefetch is not None:return
        from concurrent.futures import ThreadPoolExecutor
        try:port,gate=self._port(job)
        except (GmailError,HistoryFailure):return
        row=self.journal.get(self.account_id,'history',job)
        if not port._unused(row,job):return
        # The thread only lists remote IDs. Journal/budget checks, candidate
        # verification and all writes remain on the owning worker thread.
        def search():
            with span():
                ids=port._list_ids(query=f'rfc822msgid:<{job}@phase2.example.invalid>')
            return ids,time.monotonic()
        pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='bridge-history-read')
        self._prefetch=(job,dict(row),port,pool,pool.submit(search))

    def close_prefetch(self):
        pending=self._prefetch;self._prefetch=None
        if pending:pending[3].shutdown(wait=True,cancel_futures=True)

    def insert(self,record):
        super().insert(record)
        if not self.fast:return
        # insert already did remote readback and strict payload/label checks.
        # Reuse that observation for the caller's immediate verification only.
        port,gate=self.ports[record.job_id]
        if gate.observed and port.verified_insert is not None:
            self.just_verified[record.job_id]=port.verified_insert

    def find(self,job):
        if self.fast and job in self.just_verified:
            actual=self.just_verified.pop(job)
            row=self.journal.get(self.account_id,'history',job);gate=self.ports[job][1]
            if row and row['state']=='VERIFIED' and gate.observed and row['remote_id']==gate.observed['id']:
                self.store.db.execute('CREATE TABLE IF NOT EXISTS d3_observation(job_id TEXT PRIMARY KEY,thread_id TEXT NOT NULL)')
                self.store.db.execute('INSERT OR REPLACE INTO d3_observation VALUES(?,?)',(job,gate.observed['threadId']))
                return actual
        pending=self._prefetch
        if pending and pending[0]==job:
            try:
                ids,finished=pending[4].result()
                if not ids:pending[2]._prefetched_absence=(job,pending[1],finished)
            except Exception:raise HistoryFailure('D3_HISTORY_UNAVAILABLE') from None
            finally:self.close_prefetch()
        return super().find(job)


class HistorySearchSMTP:
    def __init__(self,smtp,history,job,span):self.smtp,self.history,self.job,self.span=smtp,history,job,span
    def __getattr__(self,name):return getattr(self.smtp,name)
    def deliver(self,*args,**kwargs):
        self.history.start_prefetch(self.job,self.span)
        return self.smtp.deliver(*args,**kwargs)


class MailboxHistoryJournal:
    """Namespace only durable metadata; signed logical account IDs stay intact."""
    def __init__(self,journal,account_id,namespace):
        self.inner,self.account_id,self.namespace=journal,account_id,namespace
        self.store,self.db=journal.store,journal.db
    def _account(self,account):
        if account!=self.account_id:raise HistoryFailure('HISTORY_PREPARATION_FAILED')
        return self.namespace
    def bind(self,account,mailbox):return self.inner.bind(self._account(account),mailbox)
    def get(self,account,*args):return self.inner.get(self._account(account),*args)
    def reserve(self,account,*args):return self.inner.reserve(self._account(account),*args)
    def mark(self,account,*args):return self.inner.mark(self._account(account),*args)
    def acknowledged(self,account,*args):return self.inner.acknowledged(self._account(account),*args)
    def acknowledge(self,account,*args):return self.inner.acknowledge(self._account(account),*args)


class HistoryMetadataClient:
    """One worker item/cycle only; cache profile/labels, never mail or writes."""
    def __init__(self,client,*,timing=None):self.client,self.metadata,self.timing=client,{},timing
    def __getattr__(self,name):return getattr(self.client,name)
    def request(self,method,path,*,params=None,body=None):
        from copy import deepcopy
        cacheable=method=='GET' and path in ('profile','labels') and not params and body is None
        if cacheable and path in self.metadata:return deepcopy(self.metadata[path])
        if method=='POST' and path=='labels':self.metadata.pop('labels',None)
        stage={
            ('GET','profile'):'history_google_profile',
            ('GET','labels'):'history_google_labels',
            ('GET','messages'):'history_google_search',
            ('GET','messages/'):'history_google_readback',
            ('POST','messages'):'history_google_insert',
        }.get((method,'messages/' if path.startswith('messages/') else path))
        with (self.timing(stage) if stage and self.timing else nullcontext()):
            result=self.client.request(method,path,params=params,body=body)
        if cacheable:self.metadata[path]=deepcopy(result)
        return result


class HistoryConfiguration(dict):
    # BetaHistory uses .values.get for its existing reply feature switch.
    @property
    def values(self):return self


class ConfiguredSendWorker:
    queue_type = SelectedQueue
    refresh_before_ingest = True
    """One owner, shared durable stores; re-read settings between jobs/cycles.

    Settings faults hold unsent jobs without claiming them. History recovery
    always uses the prepare-time snapshot, never today's Gmail/SMTP settings.
    Resource lifetime and the existing Store exclusive lock belong to caller.
    """
    record_smtp_data = True
    def __init__(self,inbox,store,history_store,boundary,*,keys,recipients,session_tags,
                 clock=time.time,smtp_factory=None,client_factory=None,
                 allow_network=False,allow_writes=False,should_stop=lambda:False,send_control=None,history_lane=False):
        require(len({inbox.folder,store.folder,history_store.folder})==3,'SEPARATE_STORES_REQUIRED')
        self.inbox,self.store,self.ledger,self.boundary=inbox,store,history_store,boundary
        self.keys,self.recipients=keys,tuple(recipients)
        self.tags=session_tags if callable(session_tags) else frozenset(session_tags)
        self.clock,self.smtp_factory,self.client_factory=clock,smtp_factory,client_factory
        self.allow_network,self.allow_writes=allow_network,allow_writes
        self.should_stop=should_stop
        self.send_control=send_control
        self.history_lane=history_lane
        self._archive_history=None
        self.guard=threading.Lock()
        if not history_lane:self.store.recover()

    def cycle(self,*,history_only=False,operation=None,prioritize_smtp=False,before_history=None,smtp_only=False):
        if operation is not None:operation_identifier(operation)
        require(not self.history_lane or history_only,'HISTORY_LANE_CANNOT_SEND')
        with self.guard:
            if smtp_only or not prioritize_smtp or history_only:
                return self._cycle(history_only=history_only,selected_operation=operation,smtp_only=smtp_only)
            sent=self._cycle(history_only=False,selected_operation=operation,smtp_only=True)
            if before_history is not None:before_history()
            history=self._cycle(history_only=True,selected_operation=operation)
            return {**sent,'held':sent['held']+history['held']}

    def job_policy(self,snapshot,binding,source):
        return policy_for(snapshot,binding.account_id,self.recipients)

    def defer_history_preparation(self,operation,gmail_account_id):
        return False

    def history_client(self, account_id, gmail):
        if self.client_factory:
            return self.client_factory(account_id,gmail)
        return self.boundary.google.client(account_id,gmail,allow_network=self.allow_network,
                                           allow_writes=self.allow_writes)

    def prepare_archive_history(self, operation, account_id, gmail, timing):
        # This runs on the history lane, while the SMTP lane syncs the EML.
        # Never reserve a job, upload a message, or touch a draft here.
        key=(operation,account_id,gmail)
        if self._archive_history and self._archive_history[0]==key:
            return
        self._archive_history=(key,None,None)
        client=HistoryMetadataClient(self.history_client(account_id,gmail),timing=timing)
        with timing('eml_history_prepare_overlap'):
            client.request('GET','profile')
            client.request('GET','labels')
        self._archive_history=(key,time.monotonic(),client)

    def archive_history_client(self, operation, account_id, gmail):
        cached=self._archive_history
        if cached and cached[0][0]==operation:
            self._archive_history=None
            key,prepared,client=cached
            if key==(operation,account_id,gmail) and client is not None and time.monotonic()-prepared<=5:
                return client
        return self.history_client(account_id,gmail)

    def smtp_port(self,account,account_id,policy):
        if self.smtp_factory:return self.smtp_factory(account,self.boundary.vault)
        require(self.allow_network,'NETWORK_NOT_APPROVED')
        return BetaSMTP(account['smtp'],account['address'],policy.recipients,
            password_loader=lambda:self.boundary.vault.resolve_password(
                account['smtp']['credential_ref'],secret_identity(account_id,'smtp',account['smtp'])))

    def run(self,stop,*,interval=1,history_only=False):
        require(isinstance(interval,(int,float)) and 0<interval<=60,'INTERVAL_CONFIGURATION')
        while not stop.is_set():
            self.cycle(history_only=history_only)
            stop.wait(interval)

    def _cycle(self,*,history_only=False,selected_operation=None,smtp_only=False):
        if not self.history_lane:self.store.recover()
        result={'processed':0,'held':0,'apply_error':None}
        if not history_only:
            try:self.boundary.apply()
            except Exception:result['apply_error']='SETTINGS_APPLY_FAILED'
            consume = getattr(self,'consume_eml_slot',None)
            if consume and not result['apply_error'] and not self.should_stop():
                result['processed'] += consume(selected_operation)
        for row in self.inbox.db.execute("""SELECT operation_id,job_id,state FROM operations
                WHERE worker_state IS NULL OR worker_state NOT IN ('COMPLETED','FAILED','UNKNOWN')
                OR EXISTS (SELECT 1 FROM delivery_retries
                           WHERE delivery_retries.operation_id=operations.operation_id AND observed<generation)
                ORDER BY rowid""").fetchall():
            if self.should_stop():break
            if selected_operation is not None and row['operation_id']!=selected_operation:continue
            if self.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_retired'").fetchone() and self.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(row['operation_id'],)).fetchone():continue
            existing=self.store.row(row['job_id'])
            retry=self.inbox.db.execute('SELECT generation,observed,expires FROM delivery_retries WHERE operation_id=?',
                                        (row['operation_id'],)).fetchone()
            if retry and existing and retry['observed'] < retry['generation']:
                try:
                    if (not history_only and existing['state'] in ('FAILED','UNKNOWN')
                            and existing['retry_generation'] == retry['generation'] - 1
                            and self.store.apply_retry(row['job_id'],retry['generation'])):
                        existing=self.store.row(row['job_id'])
                    if existing['state'] in ('SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED'):
                        # A durable acceptance can predate the retry. Record it
                        # once, even when both sender lanes read the same intent.
                        self.inbox.db.execute('''UPDATE delivery_retries SET observed=?
                            WHERE operation_id=? AND generation=? AND observed<?''',
                            (retry['generation'],row['operation_id'],retry['generation'],retry['generation']))
                except Exception as error:
                    if not sqlite_busy(error):raise
                    # Try this bookkeeping again on the next cycle. Nothing
                    # here authorizes a new SMTP attempt after a failed write.
                    continue
            if not existing and row['state'] not in {'READY','LEASED'}:continue
            if existing and existing['state'] in {'COMPLETED','UNKNOWN','FAILED'}:continue
            if history_only and (not existing or existing['state'] not in {'SMTP_ACCEPTED','HISTORY_PENDING'}):continue
            operation,job=row['operation_id'],row['job_id']
            recovery=bool(existing and existing['state'] in {'SMTP_ACCEPTED','HISTORY_PENDING'})
            if smtp_only and recovery:continue
            archive_pending=False
            if recovery and getattr(self.store,'eml_row',lambda _:None)(job) is not None:
                from phase3.eml_slot import EmlSlot
                archive_pending=self.store.eml_archive_pending(job)
                if archive_pending and not self.history_lane:continue
                if not archive_pending and not EmlSlot(self.inbox).history_path(operation).exists():
                    if self._archive_history and self._archive_history[0][0]==operation:
                        self._archive_history=None
                    self.store.history_error(job,'HISTORY_SPOOL_INVALID')
                    continue
            if self.send_control and result['apply_error'] and not recovery:
                self.send_control.hold(operation);result['held']+=1;continue
            def timing(stage):
                return self.timing(operation,stage) if hasattr(self,'timing') else nullcontext()

            try:
                with timing('worker_dispatch'):pass
                source=self.inbox.row(operation)
                pending_eml = job == operation and existing is None and row['state'] == 'READY'
                memory_eml = bool(pending_eml and source['eml_binding'] and getattr(self,'send_run',None)
                                  and self.send_control)
                with timing('delivery_lookup'),closing(self.boundary.factory()) as settings:
                    binding,snapshot=settings.delivery_snapshot(operation)
                    if pending_eml and settings.eml_sender_stopped(binding):
                        self.inbox.discard_waiting_eml(operation)
                        result['processed'] += 1
                        continue
                    control_revision=settings.status()['consumers']['send']['applied_revision']
                    bound_epoch=settings.delivery_epoch(operation) if self.send_control and not recovery else None
                    if self.send_control and not recovery:
                        try:
                            self.send_control.authorize(operation,control_revision,bound_epoch=bound_epoch,
                                                        discard_waiting=pending_eml,fail_after_restart=memory_eml)
                        except ProductConfigError as error:
                            if str(error) == 'EML_SEND_DISCARDED':
                                self.inbox.discard_waiting_eml(operation)
                            elif str(error) == 'EML_SEND_INTERRUPTED':
                                self.inbox.fail_interrupted_eml(operation)
                            else:
                                raise
                            result['processed'] += 1
                            continue
                    if not recovery and not pending_eml:settings.validate_delivery(operation)
                data=snapshot.to_dict();a=data['mail_accounts'][binding.account_id]
                gmail=data['gmail_accounts'][binding.gmail_account_id]
                if archive_pending:
                    self.prepare_archive_history(operation,binding.gmail_account_id,gmail,timing)
                    continue
                with timing('smtp_policy'):
                    policy=self.job_policy(snapshot,binding,source)
                defer_history=self.defer_history_preparation(operation,binding.gmail_account_id)
                config=HistoryConfiguration(history_account_id=binding.gmail_account_id,
                    gmail={'mailbox':gmail['mailbox']},history_label=a['history']['label_name'],reply={'enabled':True})
                archived_eml=bool(recovery and source['disposition']=='eml_file')
                history_record=None
                def record(item,labels=None):
                    nonlocal history_record
                    value=HistoryRecord(item.job_id,sender_history_mime(item,headers_verified=archived_eml),
                                        item.payload['thread_id'],history.record_labels(),bcc_history=True)
                    if archived_eml:
                        history_record=value
                    return value
                def expected(job_id):
                    if history_record is not None and history_record.job_id==job_id:
                        labels=history.record_labels()
                        return history_record if history_record.labels==labels else replace(history_record,labels=labels)
                    return record(verify(self.store.load(job_id),self.keys,policy,self.clock(),check_expiry=False))
                def client():
                    if archived_eml:
                        return self.archive_history_client(operation,binding.gmail_account_id,gmail)
                    return self.history_client(binding.gmail_account_id,gmail)
                history=ConfiguredHistory(config,self.ledger,expected,client_factory=client,can_insert=self.allow_writes,
                                          fast=archived_eml,request_timing=timing if archived_eml else None)
                history.prepare_after_smtp=defer_history
                history.restore_label(job)
                queue=self.queue_type(self.inbox,self.store,operation=operation)
                direct_new=(defer_history and not existing and not retry and not history_only
                            and hasattr(queue,'use_direct_source') and queue.use_direct_source(source))
                live_eml=bool(memory_eml and direct_new and bound_epoch is not None)

                def validate_eml_start():
                    with closing(self.boundary.factory()) as settings:
                        if settings.eml_sender_stopped(binding):
                            self.inbox.discard_waiting_eml(operation)
                            return False
                        settings.validate_delivery(operation)
                    if self.send_control:
                        try:
                            self.send_control.authorize(operation,control_revision,bound_epoch=bound_epoch,
                                                        discard_waiting=True)
                        except ProductConfigError as error:
                            if str(error) == 'EML_SEND_DISCARDED':
                                self.inbox.discard_waiting_eml(operation)
                            return False
                    return True

                if pending_eml and direct_new:
                    queue.before_claim = validate_eml_start
                    queue.memory_claim = live_eml

                def authorize(item):
                    try:
                        if not pending_eml:
                            with closing(self.boundary.factory()) as settings:settings.validate_delivery(operation)
                        source=self.inbox.by_job(item.job_id)
                        tags=self.tags() if callable(self.tags) else self.tags
                        if source['session_tag'] not in tags:return False
                        decision=queue.authorize(item)
                        if decision is not True:return decision
                        import os
                        if defer_history:
                            # This source is a frozen compose snapshot. Only the
                            # local source and send authorization gate SMTP.
                            source_decision=self.source_authorize(operation,binding.gmail_account_id,gmail)
                            if source_decision is not True:return source_decision
                        elif os.environ.get('BRIDGE_SEND_PARALLEL')=='1' and hasattr(self,'parallel_authorize'):
                            source_decision=self.parallel_authorize(operation,binding.gmail_account_id,gmail,history.preflight)
                            if source_decision is not True:return source_decision
                        elif hasattr(self,'source_authorize'):
                            source_decision=self.source_authorize(operation,binding.gmail_account_id,gmail)
                            if source_decision is not True:return source_decision
                            history.preflight()
                        else:history.preflight()
                        if not defer_history:
                            with timing('history_prepare'):
                                history.prepare_job(item.job_id)
                        # Network reads may take time. Recheck local permission,
                        # request expiry/revocation and settings before SMTP.
                        preparing.close()
                        if self.should_stop():return None
                        if pending_eml:
                            if not direct_new and not validate_eml_start():return None
                        else:
                            with closing(self.boundary.factory()) as settings:settings.validate_delivery(operation)
                        decision=queue.authorize(item)
                        if decision is not True:return decision
                        # send_pending already authenticated these exact bytes
                        # and checked their digest against the durable job.
                        # The final network check can race expiry or revocation,
                        # but cannot change this signed, in-memory request.
                        now=self.clock()
                        if now>=(retry['expires'] if retry else item.payload['expires_at']):raise Rejected('EXPIRED')
                        if item.payload['created_at']>now+30:raise Rejected('TIME_INVALID')
                        if self.send_control and not live_eml:
                            with timing('smtp_permission_commit'):
                                self.send_control.authorize(operation,control_revision,begin=True,bound_epoch=bound_epoch)
                        return True
                    except Rejected:raise
                    except HistoryFailure as error:
                        if str(error)=='HISTORY_PREPARATION_FAILED':raise Rejected('HISTORY_PREPARATION_FAILED') from None
                        with timing('smtp_defer_history'):pass
                        return None
                    except ProductConfigError as error:
                        with timing('smtp_defer_permission' if str(error)=='SEND_NOT_READY' else 'smtp_defer_validation'):pass
                        return None
                    except Exception:
                        with timing('smtp_defer_validation'):pass
                        return None
                smtp=None
                if not history_only and not recovery:
                    smtp=self.smtp_port(a,binding.account_id,policy)
                    import os
                    if not defer_history and os.environ.get('BRIDGE_SEND_PARALLEL')=='1' and history.fast:
                        smtp=HistorySearchSMTP(smtp,history,job,
                            lambda:self.timing(operation,'history_prefetch') if hasattr(self,'timing') else nullcontext())
                worker=Worker(self.store,queue,smtp,history,policy,self.keys,self.clock,
                              authorize=authorize,history_record=record,job_filter=lambda candidate:candidate==job,
                              hook=getattr(self,'delivery_hook',None),retry_deadline=retry['expires'] if retry else None,
                              recover_smtp=False,record_smtp_data=self.record_smtp_data,timing=timing)
                if hasattr(self,'instrument_worker'):
                    with timing('worker_setup'):
                        self.instrument_worker(worker,operation)
                # Durable ingest and Gmail preflight run before the SMTP
                # claim and can outlast the idle heartbeat.
                run=getattr(self,'send_run',None)
                try:
                    with ExitStack() as preparing,timing('worker_cycle'):
                        if run and self.send_control and not recovery and not history_only:
                            preparing.enter_context(self.send_control.keep_processing_alive(
                                run,self.should_stop,allow_waiting=True,refresh_now=self.refresh_before_ingest))
                        if not history_only and not recovery:
                            try:
                                if direct_new:
                                    with (self.send_control.smtp_activity() if live_eml else nullcontext(True)) as available:
                                        if available:
                                            worker.send_new_reference(source['authenticated_wire'])
                                else:
                                    with timing('smtp_ingest'):
                                        worker.ingest()
                                    worker.send_pending()
                            except Exception as error:
                                from phase3.send_runtime import log_sender_fault
                                log_sender_fault('smtp_attempt',error)
                                raise
                        if not smtp_only:
                            worker.save_history(loaded_wire=source.get('authenticated_wire') if archived_eml else None)
                finally:history.close_prefetch()
                result['processed']+=1
            except Exception:
                # No payload, exception or credential in results/logs. Never replay
                # terminal SMTP states; recover() converts a crashed SENDING to UNKNOWN.
                result['held']+=1
                if self.send_control and not recovery:self.send_control.hold(operation)
        try:
            self.inbox.publish(self.store)
        except Exception as error:
            if not sqlite_busy(error):raise
            # The authoritative SMTP and history states are already durable.
            # Rebuild the inbox projection on the next cycle, without
            # resubmitting a job or stopping the sender.
        return result
