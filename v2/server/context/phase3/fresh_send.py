"""Single-owner fresh installation wiring for the existing send engine.

No NAS paths, new SMTP engine, OAuth flow or initial receive setup. Network
capability is supplied explicitly by the composition root; send permission is
still controlled through SendControl and per-operation intents.
"""
from contextlib import contextmanager,closing,nullcontext
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import time

from phase2.state import Store
from phase2.ports import QueueItem
from phase2.request import Rejected, read_envelope
from phase3.api import Api, chromium_extension_origin
from phase3.configured_api import ConfiguredApiService
from phase3.configured_send import ConfiguredSendWorker,SelectedQueue,SendBoundary,policy_for
from phase3.errors import ApiError,check
from phase3.first_setup import Installation,private,google_callback
from phase3.installation_bootstrap import open_product_installation
from phase3.first_setup_checks import validate_google_client
from phase3.gmail_registration import CredentialGenerations
from phase3.inbox import Inbox,sqlite_busy
from phase3.mail_settings import MailSecretStore,secret_identity
from phase3.product_config import require
from phase3.registered_google_refresh import RefreshingRegisteredGoogle
from phase3.send_control import SendControl
from phase3.settings_store import SettingsStore

EXTENSION_ORIGIN='chrome-extension://mefnfcpheoocafnpnflihdplmfclkhak'
RECIPIENTS=ContextVar('fresh_send_recipients',default=None)


def selected_recipients(value):
    if isinstance(value,bytes):value=read_envelope(value)[0]['payload']
    require(isinstance(value,dict),'REQUEST_INVALID')
    result=[]
    for name in ('to','cc','bcc'):
        items=value.get(name,[])
        require(isinstance(items,list) and len(items)<=20 and all(isinstance(a,str) for a in items),'RECIPIENT_NOT_ALLOWED')
        result.extend(items)
    result=tuple(dict.fromkeys(result))
    require(0<len(result)<=20,'RECIPIENT_NOT_ALLOWED')
    # Policy validates every address; MIME/envelope equality and signature are
    # verified by the existing Producer/Worker before anything is sent.
    return result


class PersonalApiService(ConfiguredApiService):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.capability_overrides.pop('recipients',None)
        self.capability_overrides['recipient_policy']='personal'
        from phase2.send_limits import public_limits
        self.capability_overrides['attachment_limits']=public_limits()
        from phase3.closed_drafts import ENABLED,DIRECT_ENABLED
        if ENABLED():self.capability_overrides['closed_draft_send']=True
        if ENABLED() and DIRECT_ENABLED():
            self.capability_overrides.update(compose_direct_send=True,eml_send=True)
            if os.environ.get('BRIDGE_EML_RAM_DIR'):
                self.capability_overrides['eml_ram']=True
        from phase3.source_sent import ENABLED as SOURCE_SENT
        if SOURCE_SENT():self.capability_overrides['source_sent_copy']=True
        from phase3.sent_material import ENABLED as MATERIAL
        if MATERIAL():self.capability_overrides['sent_material_send']=True
        from phase3.drive_send_trial import enabled as DRIVE_TRIAL
        if DRIVE_TRIAL():self.capability_overrides['drive_trial']=True

    def closed_prepare(self,operation,principal,body):
        from phase3.closed_drafts import ClosedDraftService,ENABLED
        require(ENABLED(),'CLOSED_SEND_UNAVAILABLE')
        return ClosedDraftService(self).prepare(operation,principal,body)

    def submit_eml(self,operation,principal,body):
        from phase3.eml_send import submit
        return submit(self,operation,principal,body)

    def commit(self,operation,principal,body):
        from phase3.drive_send_trial import SUBJECTS, enabled, envelope
        if enabled():
            row=self.inbox.row(operation)
            if row and row['state']=='PREPARED':
                _, mail=envelope(self,row)
                require(str(mail['Subject']) not in SUBJECTS,'DRIVE_CONFIRMATION_REQUIRED')
        from phase3.drive_confirmation import DriveConfirmation, enabled as confirm_drive
        if confirm_drive():
            from phase3.closed_drafts import source_row
            if source_row(self.inbox,operation):
                return DriveConfirmation(self).commit(operation,principal,body,self.commit_drive_prepared)
        return self.commit_drive_prepared(operation,principal,body)

    def commit_drive_prepared(self,operation,principal,body):
        from phase3.closed_drafts import ClosedDraftService,ENABLED
        from phase3.eml_slot import EmlSlot
        slot = EmlSlot(self.inbox)
        with slot.admission():
            check(slot.read() is None and not slot.outcome.exists(), 'SEND_BUSY', 409)
            if ENABLED():ClosedDraftService(self).before_commit(operation)
            return super().commit(operation,principal,body)

    def status(self,operation):
        result=super().status(operation)
        from phase3.closed_drafts import ClosedDraftService,ENABLED
        if ENABLED():result=ClosedDraftService(self).status(operation,result)
        if self.capability_overrides.get('drive_trial'):
            from phase3.drive_send_trial import DriveTrial
            sharing=DriveTrial(self).status(operation)
            if sharing:result['drive_sharing']=sharing
        from phase3.drive_confirmation import DriveConfirmation, enabled as confirm_drive
        if confirm_drive():
            decisions=DriveConfirmation(self).result(operation)
            if decisions:
                result['drive_shared']=sum(value=='verified' for value in decisions.values())
                result['drive_unconfirmed']=sum(value in ('unknown','failed') for value in decisions.values())
        return result

    def pending_eml_status(self, operation, principal):
        from phase3.eml_slot import EmlSlot
        slot = EmlSlot(self.inbox)
        outcome = slot.outcome_status(operation, principal.session_tag)
        if outcome is not None:
            return outcome
        if self.inbox.row(operation):
            return None
        pending = slot.read()
        if pending and pending['operation_id']==operation and pending['session_tag']==principal.session_tag:
            control = getattr(self,'send_control',None)
            return slot.receipt(pending,sending=bool(control and control.smtp_active()))
        return None

    def recipients_for(self,operation):
        row=self.inbox.row(operation)
        if row:return selected_recipients(self.inbox.wire(row))
        require(RECIPIENTS.get() is not None,'RECIPIENT_NOT_ALLOWED')
        return RECIPIENTS.get()

    def prepare(self,operation,principal,data,*,_source_verified=False,record_source=None):
        context=RECIPIENTS.set(selected_recipients(data))
        try:return super().prepare(operation,principal,data,_source_verified=_source_verified,record_source=record_source)
        finally:RECIPIENTS.reset(context)


class InboxJobStore(Store):
    """Use the durable inbox as the sole copy of pending mail."""
    def __init__(self, folder, key, inbox, *, wal=False):
        super().__init__(folder,key,wal=wal)
        self.inbox=inbox
        self.active_eml = {}

    def enqueue(self, verified, wire):
        row=self.inbox.by_job(verified.job_id)
        if row is None or row['request_digest']!=verified.request_digest or self.inbox.wire(row)!=wire:
            raise Rejected('SPOOL_DIGEST')
        return self.enqueue_reference(verified)

    def load(self, job_id):
        row=self.inbox.by_job(job_id)
        if row and (row['ciphertext'] or row['disposition']=='eml_file'):
            try:return self.inbox.wire(row)
            except ApiError:raise Rejected('SPOOL_INVALID') from None
        return super().load(job_id)

    def history_connection(self, inbox):
        store = super().history_connection()
        store.inbox = inbox
        return store

    _eml_jobs = """SELECT job_id, request_digest, worker_state AS state, smtp_attempts,
                          eml_result_error AS error, 0 AS retry_generation
                   FROM operations WHERE eml_result_error IS NOT NULL"""

    def eml_row(self, job_id):
        row = self.inbox.db.execute(self._eml_jobs+' AND job_id=?', (job_id,)).fetchone()
        return None if row is None else dict(row)

    def row(self, job_id):
        return super().row(job_id) or self.eml_row(job_id)

    def rows(self, states):
        return super().rows(states) + [dict(row) for row in self.inbox.db.execute(self._eml_jobs+' ORDER BY rowid')
                                      if row['state'] in states]

    def eml_archive_pending(self, job_id):
        from phase3.eml_slot import EmlSlot
        pending = EmlSlot(self.inbox).read()
        return bool(pending and pending['job_id'] == job_id)

    def transition(self, job_id, previous, state, *, phase='', error=''):
        if self.eml_row(job_id) is None:
            return super().transition(job_id, previous, state, phase=phase, error=error)
        count = self.inbox.db.execute("""UPDATE operations SET worker_state=?, eml_result_error=?, worker_updated=?
            WHERE job_id=? AND worker_state=?""", (state,error,int(self.inbox.clock()),job_id,previous)).rowcount
        if count != 1:
            raise RuntimeError('State transition conflict')

    def history_attempt(self, job_id):
        row = self.eml_row(job_id)
        if row is None:
            return super().history_attempt(job_id)
        if self.eml_archive_pending(job_id):
            return False
        if row['state']=='HISTORY_PENDING':
            return row['error']!='HISTORY_SPOOL_INVALID'
        return row['state']=='SMTP_ACCEPTED'

    def complete_history(self, job_id):
        if self.eml_row(job_id) is None:
            return super().complete_history(job_id)
        self.inbox.db.execute("""UPDATE operations SET worker_state='COMPLETED', eml_result_error='', worker_updated=?
            WHERE job_id=? AND worker_state IN ('SMTP_ACCEPTED','HISTORY_PENDING')""",
            (int(self.inbox.clock()),job_id))

    def history_error(self, job_id, code):
        if self.eml_row(job_id) is None:
            return super().history_error(job_id, code)
        self.inbox.db.execute("""UPDATE operations SET worker_state='HISTORY_PENDING', eml_result_error=?, worker_updated=?
            WHERE job_id=? AND worker_state IN ('SMTP_ACCEPTED','HISTORY_PENDING')
            AND (worker_state!='HISTORY_PENDING' OR eml_result_error!=?)""",
            (code,int(self.inbox.clock()),job_id,code))

    def recover(self):
        super().recover()
        # The SMTP lane runs one item at a time. Entries left here by
        # an exception belong to an ended attempt and must never be resent.
        for job_id, digest in tuple(self.active_eml.items()):
            if self.row(job_id) is None:
                self.finish_reference(job_id,digest,'UNKNOWN','RECOVERED_SENDING')
            self.active_eml.pop(job_id,None)
        # A first attempt claimed in the inbox can outlive its worker. The
        # persisted claim never permits another SMTP attempt automatically.
        for row in self.inbox.db.execute("""SELECT job_id,request_digest FROM operations
                WHERE state='INGESTED' AND disposition='direct_claim' AND worker_state='SENDING'""").fetchall():
            if self.row(row['job_id']) is None:
                self.finish_reference(row['job_id'],row['request_digest'],'UNKNOWN','RECOVERED_SENDING')

    def finish_reference(self, job_id, digest, state, error):
        result = super().finish_reference(job_id,digest,state,error)
        self.active_eml.pop(job_id,None)
        return result


class SingleSenderQueue(SelectedQueue):
    """The process-wide Store lock already reserves this queue for one sender."""
    direct_source = None
    before_claim = None
    memory_claim = False

    def use_direct_source(self, source):
        if not isinstance(self.worker_store, InboxJobStore) or source['state'] != 'READY':
            return False
        self.direct_source=source
        return True

    def same_direct_source(self, row):
        original=self.direct_source
        return bool(row and row['state']=='READY' and not row['worker_state']
                    and row['ciphertext']==original['ciphertext']
                    and self.inbox.aad(row)==self.inbox.aad(original))

    def authorize(self, verified):
        if self.direct_source is None:
            return super().authorize(verified)
        row=self.inbox.row(self.operation)
        return (self.same_direct_source(row)
                and row['job_id']==verified.job_id and row['request_digest']==verified.request_digest
                and not self.inbox.revoked(row['session_tag'])
                and not self.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(self.operation,)).fetchone())

    def claim_new(self, verified):
        if self.memory_claim:
            if (not self.authorize(verified) or self.worker_store.row(verified.job_id) is not None
                    or verified.job_id in self.worker_store.active_eml or not self.before_claim()):
                return False
            self.worker_store.active_eml[verified.job_id] = verified.request_digest
            return True
        # The queue receipt and first attempt share one durable write.
        with self.inbox.transaction():
            if not self.authorize(verified) or self.worker_store.row(verified.job_id) is not None:
                return False
            if self.before_claim is not None and not self.before_claim():
                return False
            self.inbox.fault('ack_before_commit')
            now=int(self.inbox.clock())
            self.inbox.db.execute("""UPDATE operations
                SET state='INGESTED',disposition='direct_claim',worker_state='SENDING',
                    smtp_attempts=1,worker_updated=?,updated=?
                WHERE operation_id=?""",(now,now,self.operation))
        self.inbox.fault('ack_after_commit')
        return True

    def reject_new(self):
        with self.inbox.transaction():
            row=self.inbox.row(self.operation)
            if self.same_direct_source(row):
                self.write_receipt(row,'rejected')

    def available(self, row):
        return row and (row['state']=='READY' or
                        (row['state']=='LEASED' and row['lease_until']<=int(self.inbox.clock())))

    def poll(self):
        row=self.inbox.row(self.operation)
        if not self.available(row):
            return []
        try:
            wire=self.inbox.wire(row)
        except ApiError:
            wire=b""
        return [QueueItem(self.operation,wire)]

    def acknowledge(self, source_id, disposition):
        check(source_id==self.operation and disposition in {'accepted','duplicate','rejected'},"RECEIPT_INVALID")
        with self.inbox.transaction():
            row=self.inbox.row(self.operation)
            check(self.available(row),"STALE_LEASE",409)
            self.record_receipt(row,disposition)
        self.inbox.fault("ack_after_commit")


class PersonalWorker(ConfiguredSendWorker):
    record_smtp_data = False
    queue_type = SingleSenderQueue
    refresh_before_ingest = False
    smtp_lane = False
    def consume_eml_slot(self, operation):
        from phase3.eml_send import deliver_pending
        return deliver_pending(self,operation)

    def send_eml_before_maintenance(self):
        from phase3.eml_slot import EmlSlot
        if self.smtp_lane and not self.should_stop():
            slot = EmlSlot(self.inbox)
            if slot.path.exists() or slot.outcome.exists():
                with self.guard:
                    return self.consume_eml_slot(None)
        return 0

    def timing(self,operation,stage):
        from phase3.send_timing import span
        return span(getattr(self.boundary.google,'root','/data'),operation,stage)

    def instrument_worker(self,worker,operation):
        from phase3.drive_send_trial import FAIL_SUBJECT, RECIPIENT, SENDER, enabled, envelope
        if enabled() and worker.smtp is not None:
            _, mail=envelope(self,self.inbox.row(operation))
            if str(mail['Subject'])==FAIL_SUBJECT:
                import socket
                from phase3.smtp_trial import BetaSMTP

                class RefusedSMTP:
                    def deliver(self,sender,recipients,raw,before_data):
                        with socket.socket() as reserved:
                            reserved.bind(('127.0.0.1',0))
                            port=BetaSMTP({'host':'127.0.0.1','port':reserved.getsockname()[1],
                                           'tls':'starttls','username':SENDER},SENDER,[RECIPIENT],
                                          password_loader=lambda:'synthetic-pc-test')
                            return port.deliver(sender,recipients,raw,before_data)

                worker.smtp=RefusedSMTP()
        run=getattr(self,'send_run',None)
        if run and self.send_control:
            def while_processing(call,*,refresh_now=True,allow_waiting=False):
                def invoke(*args,**kwargs):
                    with self.send_control.keep_processing_alive(run,self.should_stop,refresh_now=refresh_now,
                                                                 allow_waiting=allow_waiting):
                        return call(*args,**kwargs)
                return invoke

            if worker.smtp is not None:
                worker.smtp.deliver=while_processing(worker.smtp.deliver,refresh_now=False,allow_waiting=True)
            worker.history.insert=while_processing(worker.history.insert)
        from phase3.send_timing import TimedPort
        if not any(os.environ.get(name)=='1' for name in ('BRIDGE_SEND_TIMING','BRIDGE_SEND_TIMING_STDOUT')):return
        root=self.boundary.google.root
        smtp=getattr(worker.smtp,'smtp',worker.smtp)
        if hasattr(smtp,'timing'):smtp.timing=lambda stage:self.timing(operation,stage)
        if worker.smtp is not None:worker.smtp=TimedPort(worker.smtp,root,operation,{'deliver':'smtp'})
        history=TimedPort(worker.history,root,operation,{'preflight':'history_preflight','validate_target':'history_validate','find':'history_find','insert':'history_insert'})
        for name in history.methods:setattr(worker.history,name,getattr(history,name))

    def source_authorize(self,operation,gid,gmail):
        from phase3.closed_drafts import authorize_worker
        return authorize_worker(self,operation,gid,gmail)

    def parallel_authorize(self,operation,gid,gmail,preflight):
        from phase3.closed_drafts import parallel_authorize_worker
        return parallel_authorize_worker(self,operation,gid,gmail,preflight)

    def cycle(self,**kwargs):
        self._wake_version=self.inbox.db.execute('PRAGMA data_version').fetchone()[0]
        self._cycle_readers={}
        if self.smtp_lane:
            return super().cycle(**{**kwargs,'smtp_only':True})
        from phase3.eml_send import project_handoffs
        project_handoffs(self.inbox)
        from phase3.closed_drafts import cleanup_worker
        from phase3.source_sent import run as source_sent
        source_sent(self)
        result=super().cycle(**kwargs)
        source_sent(self)
        self.publish_delivery_diagnostics();cleanup_worker(self)
        if os.environ.get('BRIDGE_SENT_MATERIAL')=='1':
            from phase3.send_diagnostics import job_issue
            if self.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='sent_material'").fetchone():
                for material in self.inbox.db.execute("SELECT operation_id FROM sent_material WHERE stage='SUBMITTED'").fetchall():
                    source=self.inbox.row(material['operation_id']);job=self.store.row(source['job_id']) if source else None
                    if job:self.inbox.db.execute('UPDATE sent_material SET issue=? WHERE operation_id=?',(job_issue(dict(job)) or '',material['operation_id']))
        return result

    def publish_delivery_diagnostics(self):
        from phase3.closed_drafts import publish_diagnostics
        try:
            publish_diagnostics(self)
        except Exception as error:
            if not sqlite_busy(error):raise

    def wait_for_work(self,stop,interval,*,monotonic=time.monotonic):
        if not (self.smtp_lane or self.history_lane) and os.environ.get('BRIDGE_SEND_PARALLEL')!='1':
            stop.wait(interval);return
        # Other connections change data_version; this owner's own writes do
        # not. Poll only this cheap value, retaining the normal idle heartbeat.
        deadline=monotonic()+interval
        while not stop.is_set():
            from phase3.eml_slot import EmlSlot
            if self.smtp_lane and EmlSlot.pending_path(self.inbox.folder).exists():return
            if self.history_lane and self._archive_history:
                operation=self._archive_history[0][0]
                if not self.store.eml_archive_pending(operation):return
            if self.inbox.db.execute('PRAGMA data_version').fetchone()[0]!=self._wake_version:return
            remaining=deadline-monotonic()
            if remaining<=0:return
            stop.wait(min(.1,remaining))

    def delivery_hook(self,event,job_id):
        from phase3.closed_drafts import ENABLED,publish_diagnostics
        if event not in ('after_smtp_record','after_history_save') or not ENABLED():return
        try:
            # The SMTP job is authoritative. Publish the outcome and its
            # diagnosis together if the inbox can be written without waiting.
            with self.inbox.transaction(wait=False):
                self.inbox.publish(self.store)
                publish_diagnostics(self)
        except Exception as error:
            if not sqlite_busy(error):raise

    def smtp_port(self,account,account_id,policy):
        if self.smtp_factory:return super().smtp_port(account,account_id,policy)
        from phase3.smtp_trial import BetaSMTP
        from phase3.fresh_receive import public_smtp_factory
        require(self.allow_network,'NETWORK_NOT_APPROVED')
        server=account['smtp']
        return BetaSMTP(server,account['address'],policy.recipients,
            smtp_factory=public_smtp_factory(server['tls']=='implicit'),
            password_loader=lambda:self.boundary.vault.resolve_password(
                server['credential_ref'],secret_identity(account_id,'smtp',server)))

    def job_policy(self,snapshot,binding,source):
        wire=self.inbox.wire(source)
        # The policy uses the recipients from this authenticated envelope.
        # Direct SMTP verifies the same bytes without reopening the payload.
        source['authenticated_wire']=wire
        return policy_for(snapshot,binding.account_id,selected_recipients(wire))

    def defer_history_preparation(self,operation,gmail_account_id):
        from phase3.closed_drafts import ENABLED,source_row
        if not ENABLED():return False
        # The API admits direct sends. The worker uses the durable source
        # record, including for requests accepted before an API flag change.
        source=source_row(self.inbox,operation)
        return bool(source and source['stage']=='BOUND' and source['message_id']==''
                    and source['raw_sha256']=='' and source['gmail_account_id']==gmail_account_id)


class FreshGoogle(RefreshingRegisteredGoogle):
    def __init__(self,root,*,allow_network=False):
        from deploy.beta_gmail_refresh import GoogleRenewal
        self.root=Path(root);cache=self.root/'sender-oauth'
        cache.mkdir(mode=0o700,exist_ok=True);private(cache,directory=True)
        super().__init__(CredentialGenerations(self.root/'google'),cache,self.client_path(),
                         GoogleRenewal(Path('/etc/ssl/certs/ca-certificates.crt')),allow_network=allow_network)

    def client_path(self):
        installation=Installation(self.root/'install/installation')
        ref=installation.snapshot()['choices'].get('google',{}).get('client_ref')
        require(ref,'GOOGLE_WEB_CLIENT_REQUIRED')
        path=installation.vault.root/(ref+'.json');installation.vault._check(path)
        return path

    def load(self,gmail):
        from phase3.installer_runtime import google_binding_matches,registered_client_path
        installation=Installation(self.root/'install/installation');state=installation.snapshot()
        self.client_file=registered_client_path(installation,self.root/'control/google-client-binding.json',gmail)
        redirect=google_callback(state)
        web=validate_google_client(json.loads(self.client_file.read_bytes()),redirect,allow_desktop=True)
        fingerprint=hashlib.sha256(json.dumps({k:web[k] for k in ('client_id','client_secret','auth_uri','token_uri')},
                                  sort_keys=True,separators=(',',':')).encode()).hexdigest()
        require(google_binding_matches(self.root/'control/google-client-binding.json',web['client_id'],gmail,
                                       redirect,fingerprint),'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED')
        return super().load(gmail)


class FreshBoundary(SendBoundary):
    def apply(self):
        with closing(self.factory()) as store:
            status=store.status()
            version=status['requested_revision']
            if not version:return False
            if version==getattr(self,'validated_revision',None) and all(
                status['consumers'][name]['applied_revision']==version and not status['consumers'][name]['error']
                for name in ('api','send')
            ):return True
            data=store.snapshot(version).to_dict()
            self.endpoints=frozenset((a['smtp']['host'],a['smtp']['port'],a['smtp']['tls'],a['smtp']['auth'])
                for a in data['mail_accounts'].values() if a.get('smtp'))
            for host,port,tls,auth in self.endpoints:
                require(port in (465,587) and tls in ('implicit','starttls') and auth=='password','NETWORK_CONFIGURATION_REQUIRED')
        applied=super().apply()
        if applied:self.validated_revision=version
        return applied


def send_keys(root):
    folder=Path(root)/'sending';folder.mkdir(mode=0o700,exist_ok=True);private(folder,directory=True)
    from phase3.v1_receiver import file_lock
    # The API and the sender can start together. Only this short key-file
    # transaction waits for its peer; worker lifetime locks stay fail-fast.
    deadline=time.monotonic()+10
    while True:
        try:
            with file_lock(folder/'keys.lock'):return _send_keys(folder)
        except BlockingIOError:
            if time.monotonic()>=deadline:raise
            time.sleep(0.05)


def _send_keys(folder):
    keys={}
    for name in ('hmac','inbox','worker','history'):
        path=folder/(name+'.key')
        try:fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:pass
        else:
            with os.fdopen(fd,'wb') as stream:stream.write(secrets.token_bytes(32));stream.flush();os.fsync(stream.fileno())
        private(path);keys[name]=path.read_bytes();require(len(keys[name])==32,'KEY_CONFIGURATION')
    require(len(set(keys.values()))==4,'DISTINCT_KEYS_REQUIRED')
    return keys


class Deployment(dict):
    def policy(self):
        from phase2.request import Policy
        return Policy({'unconfigured':'unconfigured@example.invalid'},frozenset(self['recipients']),
                      'unconfigured',queue_account_id='nas-queue',smtp_beta=True)


def deployment(root):
    state=Installation(Path(root)/'install/installation').snapshot()
    return Deployment(key_id='fresh-sender-v1',subject=state['owner'],recipients=['unconfigured@example.invalid'],
                      limits=dict(max_active_operations=100,max_retained_bytes=104857600))


class ReadRate:
    """One shared authenticated read quota per API process, without disk writes."""
    def __init__(self, clock=time.monotonic, *, limit=120):
        self.clock = clock
        self.limit = limit
        self.bucket = None
        self.counts = {}
        self.lock = threading.Lock()

    def __call__(self, tag):
        from phase3.errors import check
        with self.lock:
            bucket = int(self.clock()) // 60
            if bucket != self.bucket:
                self.bucket = bucket
                self.counts.clear()
            count = self.counts.get(tag, 0)
            check(count < self.limit and (count > 0 or len(self.counts) < 4096), 'RATE_LIMITED', 429)
            self.counts[tag] = count + 1


class WriteRate:
    """Reserve small quota batches durably and spend them in this API process."""
    def __init__(self):
        self.bucket = None
        self.remaining = {}
        self.lock = threading.Lock()

    def __call__(self, inbox, tag):
        with self.lock:
            bucket = int(inbox.clock()) // 60
            if bucket != self.bucket:
                self.bucket = bucket
                self.remaining.clear()
            available = self.remaining.get(tag, 0)
            if not available:
                available = inbox.rate(tag, 'write', 30, reserve=4, bucket=bucket)
            if available > 1 and (tag in self.remaining or len(self.remaining) < 4096):
                self.remaining[tag] = available - 1
            else:
                self.remaining.pop(tag, None)


class FreshSendApplication:
    extension_origin=EXTENSION_ORIGIN
    extension_origin_for=staticmethod(chromium_extension_origin)
    def __init__(self,root,auth,manager,origin,local_extension=None,*,sending=True):
        self.root=Path(root);self.auth=auth;self.manager=manager;self.origin=origin
        self.keys=send_keys(root) if sending else None
        self.local_extension=local_extension
        self.read_rate=ReadRate()
        self.eml_attempt_rate=ReadRate(limit=30)
        self.write_rate=WriteRate()

    def __call__(self,env,start):
        from urllib.parse import urlsplit
        from phase3.extension_sessions import SESSION_PREFIX, SESSION_ROUTES
        extension_origin=self.extension_origin_for(env)
        public_origins=[self.origin,extension_origin] if extension_origin else [self.origin]
        auth=self.auth
        path=env.get('PATH_INFO','')
        sessions=getattr(getattr(self.manager,'maintenance',None),'extension_sessions',None)
        if sessions and path in SESSION_ROUTES:
            return sessions.dispatch(env,start,auth,self.origin)
        local=self.local_extension
        local_token=local and env.get('HTTP_AUTHORIZATION','').startswith('Bearer '+local.prefix)
        local_http=env.get('wsgi.url_scheme')=='http' and local and local.allows(env) and (
            local_token or env.get('REQUEST_METHOD')=='OPTIONS' and extension_origin is not None)
        host=env['HTTP_HOST'] if local_http else urlsplit(self.origin).netloc
        if local_token:
            from types import SimpleNamespace
            auth=SimpleNamespace(authenticate=lambda token:local.authenticate(env,token))
            env={**env,'gmb.local_extension':True}
        elif sessions and env.get('HTTP_AUTHORIZATION','').startswith('Bearer '+SESSION_PREFIX):
            from types import SimpleNamespace
            auth=SimpleNamespace(authenticate=lambda token:sessions.authenticate(env,token,self.origin))
        if path=='/v1/connection' or path=='/v1/capabilities' and self.keys is None:
            return Api(None,auth,host=host,origins=public_origins,management=self.manager,
                       trusted_local_http=bool(local_http),connection_only=True)(env,start)
        if path.startswith(('/v1/manage/','/manage/','/auth/manage/','/oauth/')):
            return Api(None,self.auth,host=urlsplit(self.origin).netloc,origins=[self.origin],management=self.manager)(env,start)
        check(self.keys is not None,'SETUP_MAIL_DISABLED',403)
        from phase3.send_timing import span
        import re
        match=re.fullmatch(r'/v1/operations/([a-f0-9]{32})(?:/(prepare-closed|commit|retry-closed|send-eml))?',path)
        method=env.get('REQUEST_METHOD')
        stage=None
        if method=='POST' and match and match[2] in ('prepare-closed','commit','send-eml'):
            stage={'prepare-closed':'api_prepare','commit':'api_commit','send-eml':'api_eml'}[match[2]]
        elif method=='GET' and match and not match[2]:
            stage='api_status'
        elif method=='GET' and path=='/v1/capabilities':
            stage='api_capabilities'
        operation=match[1] if match else '0'*32
        def timing(name):
            return span(self.root,operation,name) if stage else nullcontext()

        with timing(stage):
            with Inbox(self.root/'sending/inbox',self.keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600) as inbox:
                with timing('api_setup'):
                    service=PersonalApiService(inbox,lambda:SettingsStore(
                        self.root/'settings/settings.sqlite', eml_inbox=self.root/'sending/inbox/inbox.sqlite'),self.keys['hmac'],
                        deployment=deployment(self.root),google=FreshGoogle(self.root,allow_network=True),accept_submissions=True)
                    service.send_control=self.manager.send_control
                    service.timing=timing
                    if stage!='api_eml':
                        state=service.sending_state()
                        service.capability_overrides.update(send_enabled=state=='ready',commit_enabled=state=='ready',sending_state=state)
                return Api(service,auth,host=host,origins=public_origins,management=self.manager,
                           trusted_local_http=bool(local_http),read_rate=self.read_rate,write_rate=self.write_rate,
                           eml_attempt_rate=self.eml_attempt_rate,timing=timing)(env,start)



@contextmanager
def open_fresh_worker(root,stop):
    from contextlib import ExitStack
    from phase3.oidc import device_tag,extension_client_id
    root=Path(root);state=Installation(root/'install/installation').snapshot()
    require(state['mode']=='normal' and state['owner'] and 'google' in state['verified'],'SETUP_NOT_COMPLETE')
    session_tags=None
    if state.get('setup_access')=='lan':
        from phase3.local_extension_login import lan_session_tag
        require(state['owner']=='local-owner','SETUP_OWNER_MISMATCH')
        tag=lan_session_tag(state['installation_id'])
    else:
        private(root/'control/pocket-provision.json');identity=json.loads((root/'control/pocket-provision.json').read_bytes())
        require(identity['subject']==state['owner'],'SETUP_OWNER_MISMATCH')
        client=extension_client_id(identity,os.environ.get('BRIDGE_EXISTING_POCKET_EXTENSION_CLIENT_ID'))
        require(client is not None,'SETUP_EXTENSION_CLIENT_REQUIRED')
        tag=device_tag(identity['issuer'],identity['subject'],client)
        if identity.get('existing'):
            from phase3.extension_client_settings import ExtensionClientSettings
            session_tags=ExtensionClientSettings(root/'control',identity,client).delivery_tags
    keys=send_keys(root);factory=lambda:SettingsStore(
        root/'settings/settings.sqlite', eml_inbox=root/'sending/inbox/inbox.sqlite')
    google=FreshGoogle(root,allow_network=True);vault=MailSecretStore(root/'mail')
    with ExitStack() as stack:
        inbox=stack.enter_context(Inbox(root/'sending/inbox',keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600))
        store=stack.enter_context(InboxJobStore(root/'sending/worker',keys['worker'],inbox,wal=True))
        history=stack.enter_context(Store(root/'sending/history',keys['history'],wal=True))
        boundary=FreshBoundary(factory,vault,google,[])
        options=dict(keys={'fresh-sender-v1':keys['hmac']},
            recipients=['unconfigured@example.invalid'],session_tags=session_tags or [tag],allow_network=True,allow_writes=True,
            )
        control=SendControl(root/'control/send.sqlite')
        # Keep the WAL open without a read transaction. Short permission
        # calls still use independent connections and durable commits, but
        # closing each one no longer checkpoints the database on the NAS.
        stack.enter_context(closing(control.connect()))
        sender=PersonalWorker(inbox,store,history,boundary,**options,should_stop=stop.is_set,send_control=control)
        sender.smtp_lane=True
        history_stop=threading.Event()

        def run_history():
            from phase3.send_runtime import log_sender_fault
            while not history_stop.is_set() and not stop.is_set():
                try:
                    with Inbox(root/'sending/inbox',keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600) as pending, \
                         store.history_connection(pending) as jobs, history.history_connection() as ledger:
                        worker=PersonalWorker(pending,jobs,ledger,boundary,**options,
                            should_stop=lambda:history_stop.is_set() or stop.is_set(),history_lane=True)
                        while not worker.should_stop():
                            worker.cycle(history_only=True)
                            worker.wait_for_work(history_stop,1)
                except Exception as error:
                    log_sender_fault('gmail_history',error)
                    history_stop.wait(1)

        lane=threading.Thread(target=run_history,name='gmail-history')
        lane.start()
        try:
            yield sender
        finally:
            history_stop.set()
            lane.join()


def run_fresh_sender(root,stop):
    from phase3.send_runtime import supervise
    root=Path(root)
    while not stop.is_set():
        installation=open_product_installation(root/'install')
        if installation is not None and installation.snapshot()['mode']=='normal':break
        stop.wait(2)
    if not stop.is_set():supervise({'control_db':str(root/'control/send.sqlite'),'interval_seconds':1},stop,
                                 worker_factory=lambda:open_fresh_worker(root,stop))
