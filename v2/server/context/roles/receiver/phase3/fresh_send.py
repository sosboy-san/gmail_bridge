"""Single-owner fresh installation wiring for the existing send engine.

No NAS paths, new SMTP engine, OAuth flow or initial receive setup. Network
capability is supplied explicitly by the composition root; send permission is
still controlled through SendControl and per-operation intents.
"""
from contextlib import contextmanager,closing
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import time

from phase2.state import Store
from phase3.api import Api, chromium_extension_origin
from phase3.configured_api import ConfiguredApiService
from phase3.configured_send import ConfiguredSendWorker,SendBoundary,policy_for
from phase3.errors import check
from phase3.first_setup import Installation,private,google_callback
from phase3.installation_bootstrap import open_product_installation
from phase3.first_setup_checks import validate_google_client
from phase3.gmail_registration import CredentialGenerations
from phase3.inbox import Inbox
from phase3.mail_settings import MailSecretStore,secret_identity
from phase3.product_config import require
from phase3.registered_google_refresh import RefreshingRegisteredGoogle
from phase3.send_control import SendControl
from phase3.settings_store import SettingsStore

EXTENSION_ORIGIN='chrome-extension://mefnfcpheoocafnpnflihdplmfclkhak'
RECIPIENTS=ContextVar('fresh_send_recipients',default=None)


def selected_recipients(value):
    from phase3.oidc import strict_json
    if isinstance(value,bytes):value=strict_json(value)['payload']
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
        if ENABLED() and DIRECT_ENABLED():self.capability_overrides['compose_direct_send']=True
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

    def recipients_for(self,operation):
        row=self.inbox.row(operation)
        if row:return selected_recipients(self.inbox.wire(row))
        require(RECIPIENTS.get() is not None,'RECIPIENT_NOT_ALLOWED')
        return RECIPIENTS.get()

    def prepare(self,operation,principal,data,*,_source_verified=False):
        context=RECIPIENTS.set(selected_recipients(data))
        try:return super().prepare(operation,principal,data,_source_verified=_source_verified)
        finally:RECIPIENTS.reset(context)


class PersonalWorker(ConfiguredSendWorker):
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
            def while_processing(call):
                def invoke(*args,**kwargs):
                    with self.send_control.keep_processing_alive(run,self.should_stop):
                        return call(*args,**kwargs)
                return invoke

            if worker.smtp is not None:
                worker.smtp.deliver=while_processing(worker.smtp.deliver)
            worker.history.insert=while_processing(worker.history.insert)
        from phase3.send_timing import TimedPort
        if os.environ.get('BRIDGE_SEND_TIMING')!='1':return
        root=self.boundary.google.root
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
        from phase3.closed_drafts import cleanup_worker,publish_diagnostics
        if getattr(self,'history_failed',None) is not None:
            if self.history_failed.is_set():raise RuntimeError('HISTORY_LANE_FAILED')
            result=super().cycle(smtp_only=True,**kwargs)
            publish_diagnostics(self)
            if result['processed']:self.history_wake.set()
            return result
        from phase3.source_sent import run as source_sent
        prioritize=os.environ.get('BRIDGE_SEND_PARALLEL')=='1' and not kwargs.get('history_only')
        if not prioritize:source_sent(self)
        result=super().cycle(prioritize_smtp=prioritize,before_history=lambda:source_sent(self),**kwargs)
        source_sent(self)
        publish_diagnostics(self);cleanup_worker(self)
        if os.environ.get('BRIDGE_SENT_MATERIAL')=='1':
            from phase3.send_diagnostics import job_issue
            if self.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='sent_material'").fetchone():
                for material in self.inbox.db.execute("SELECT operation_id FROM sent_material WHERE stage='SUBMITTED'").fetchall():
                    source=self.inbox.row(material['operation_id']);job=self.store.row(source['job_id']) if source else None
                    if job:self.inbox.db.execute('UPDATE sent_material SET issue=? WHERE operation_id=?',(job_issue(dict(job)) or '',material['operation_id']))
        return result

    def wait_for_work(self,stop,interval,*,monotonic=time.monotonic):
        if os.environ.get('BRIDGE_SEND_PARALLEL')!='1':
            stop.wait(interval);return
        # Other connections change data_version; this owner's own writes do
        # not. Poll only this cheap value, retaining the normal idle heartbeat.
        deadline=monotonic()+interval
        while not stop.is_set():
            if self.inbox.db.execute('PRAGMA data_version').fetchone()[0]!=self._wake_version:return
            remaining=deadline-monotonic()
            if remaining<=0:return
            stop.wait(min(.1,remaining))

    def delivery_hook(self,event,job_id):
        from phase3.closed_drafts import ENABLED,publish_diagnostics
        if ENABLED():
            # The observer treats FAILED as terminal. Publish the reason and
            # retry eligibility in the same commit as the delivery state.
            with self.inbox.transaction():
                self.inbox.publish(self.store)
                publish_diagnostics(self)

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
        # The encrypted inbox authenticates the envelope used for this finite
        # policy. Worker.ingest and Worker._load still verify the signed wire
        # before durable enqueue, SMTP claim, and history-only recovery.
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
            version=store.status()['requested_revision']
            if not version:return False
            data=store.snapshot(version).to_dict()
            self.endpoints=frozenset((a['smtp']['host'],a['smtp']['port'],a['smtp']['tls'],a['smtp']['auth'])
                for a in data['mail_accounts'].values() if a.get('smtp'))
            for host,port,tls,auth in self.endpoints:
                require(port in (465,587) and tls in ('implicit','starttls') and auth=='password','NETWORK_CONFIGURATION_REQUIRED')
        return super().apply()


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


class FreshSendApplication:
    extension_origin=EXTENSION_ORIGIN
    extension_origin_for=staticmethod(chromium_extension_origin)
    def __init__(self,root,auth,manager,origin,local_extension=None,*,sending=True):
        self.root=Path(root);self.auth=auth;self.manager=manager;self.origin=origin
        self.keys=send_keys(root) if sending else None
        self.local_extension=local_extension

    def __call__(self,env,start):
        from urllib.parse import urlsplit
        extension_origin=self.extension_origin_for(env)
        public_origins=[self.origin,extension_origin] if extension_origin else [self.origin]
        auth=self.auth
        local=self.local_extension
        local_token=local and env.get('HTTP_AUTHORIZATION','').startswith('Bearer '+local.prefix)
        local_http=env.get('wsgi.url_scheme')=='http' and local and local.allows(env) and (
            local_token or env.get('REQUEST_METHOD')=='OPTIONS' and extension_origin is not None)
        host=env['HTTP_HOST'] if local_http else urlsplit(self.origin).netloc
        if local_token:
            from types import SimpleNamespace
            auth=SimpleNamespace(authenticate=lambda token:local.authenticate(env,token))
        path=env.get('PATH_INFO','')
        if path=='/v1/connection' or path=='/v1/capabilities' and self.keys is None:
            return Api(None,auth,host=host,origins=public_origins,management=self.manager,
                       trusted_local_http=bool(local_http),connection_only=True)(env,start)
        if path.startswith(('/v1/manage/','/manage/','/auth/manage/','/oauth/')):
            return Api(None,self.auth,host=urlsplit(self.origin).netloc,origins=[self.origin],management=self.manager)(env,start)
        check(self.keys is not None,'SETUP_MAIL_DISABLED',403)
        from phase3.send_timing import span
        import re
        match=re.fullmatch(r'/v1/operations/([a-f0-9]{32})(?:/(prepare-closed|commit|retry-closed))?',path)
        operation=match[1] if match else '0'*32
        stage=('api_prepare' if match and match[2]=='prepare-closed' else 'api_commit' if match and match[2]=='commit' else 'api_status' if match else 'api_version')
        with span(self.root,operation,stage):
            with Inbox(self.root/'sending/inbox',self.keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600) as inbox:
                service=PersonalApiService(inbox,lambda:SettingsStore(self.root/'settings/settings.sqlite'),self.keys['hmac'],
                    deployment=deployment(self.root),google=FreshGoogle(self.root,allow_network=True),accept_submissions=True)
                service.send_control=self.manager.send_control
                service.capability_overrides.update(send_enabled=service.can_submit(),commit_enabled=service.can_submit(),sending_state=service.sending_state())
                return Api(service,auth,host=host,origins=public_origins,management=self.manager,
                           trusted_local_http=bool(local_http))(env,start)



@contextmanager
def open_fresh_worker(root,stop):
    from contextlib import ExitStack
    from phase3.oidc import device_tag,extension_client_id
    root=Path(root);state=Installation(root/'install/installation').snapshot()
    require(state['mode']=='normal' and state['owner'] and 'google' in state['verified'],'SETUP_NOT_COMPLETE')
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
    keys=send_keys(root);factory=lambda:SettingsStore(root/'settings/settings.sqlite')
    google=FreshGoogle(root,allow_network=True);vault=MailSecretStore(root/'mail')
    with ExitStack() as stack:
        inbox=stack.enter_context(Inbox(root/'sending/inbox',keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600))
        store=stack.enter_context(Store(root/'sending/worker',keys['worker']))
        history=stack.enter_context(Store(root/'sending/history',keys['history']))
        boundary=FreshBoundary(factory,vault,google,[])
        options=dict(keys={'fresh-sender-v1':keys['hmac']},
            recipients=['unconfigured@example.invalid'],session_tags=[tag],allow_network=True,allow_writes=True,
            )
        sender=PersonalWorker(inbox,store,history,boundary,**options,
            should_stop=stop.is_set,send_control=SendControl(root/'control/send.sqlite'))
        if os.environ.get('BRIDGE_SEND_PARALLEL')!='1':
            yield sender
            return

        # Keep the exclusive process locks until both lanes have closed their
        # connections. Only the sender can recover or claim SMTP work.
        history_stop=threading.Event()
        sender.history_wake=threading.Event()
        sender.history_failed=threading.Event()

        def history_loop():
            try:
                with Inbox(root/'sending/inbox',keys['inbox'],clock=time.time,max_active_operations=100,max_bytes=104857600) as history_inbox, \
                     store.history_connection() as jobs, history.history_connection() as ledger:
                    history_boundary=FreshBoundary(factory,vault,FreshGoogle(root,allow_network=True),[])
                    worker=PersonalWorker(history_inbox,jobs,ledger,history_boundary,**options,
                                          should_stop=history_stop.is_set,history_lane=True)
                    while not history_stop.is_set():
                        sender.history_wake.clear()
                        worker.cycle(history_only=True)
                        sender.history_wake.wait(1)
            except Exception:
                sender.history_failed.set()

        thread=threading.Thread(target=history_loop,name='gmail-history')
        thread.start()
        try:
            yield sender
        finally:
            history_stop.set()
            sender.history_wake.set()
            thread.join()


def run_fresh_sender(root,stop):
    from phase3.send_runtime import supervise
    root=Path(root)
    while not stop.is_set():
        installation=open_product_installation(root/'install')
        if installation is not None and installation.snapshot()['mode']=='normal':break
        stop.wait(2)
    if not stop.is_set():supervise({'control_db':str(root/'control/send.sqlite'),'interval_seconds':1},stop,
                                 worker_factory=lambda:open_fresh_worker(root,stop))
