"""New-install receiver wiring; reuse v1 import/Drive/UID engines.

No connection at construction. An explicit, durable initialization request is
the owner's permission to access that account. Setup permits IMAP discovery
only; actual Gmail imports require the completed installation. This adapter
never opens a legacy NAS directory or reinitializes an existing account.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import socket
import ssl

from phase3.first_setup import Installation, private
from phase3.installation_bootstrap import open_product_installation
from phase3.gmail_registration import CredentialGenerations
from phase3.installer_ports import atomic_json
from phase3.mail_settings import MailSecretStore
from phase3.product_config import require
from phase3.receive_initialization import ReceiveInitialization
from phase3.settings_store import SettingsStore
from phase3.v1_receiver import (ReceiverSecrets, ReceiverMigration, ReceiveWorker,
    OwnershipGate, source_identity, source_key, engine, file_lock)


class FreshInitialization(ReceiveInitialization):
    def __init__(self,root,*,enabled):
        self.root=Path(root)
        super().__init__(lambda:SettingsStore(self.root/'settings/settings.sqlite'),worker_connected=enabled)

    def request(self,body):
        state=Installation(self.root/'install/installation').snapshot()
        require(state['owner'] and 'google' in state['verified'],'SETUP_GMAIL_NOT_REGISTERED')
        require(state['choices'].get('migration',{}).get('mode')=='new' and 'migration' in state['verified'],
                'SETUP_NEW_INSTALLATION_NOT_CONFIRMED')
        from phase3.installer_runtime import IdleConfiguration
        with closing(self.factory()) as s:
            snapshot=s.snapshot(s.current()['saved_revision'])
            IdleConfiguration(self.factory,MailSecretStore(self.root/'mail'),roles=('receive',)).validate(snapshot)
            data=snapshot.to_dict();a=data['mail_accounts'].get(body.get('account_id'),{})
            r=a.get('receive') or {};g=data['gmail_accounts'].get(r.get('gmail_account_id'),{})
            metadata=CredentialGenerations(self.root/'google').public(g.get('authorization_ref','missing')) or {}
            require('https://www.googleapis.com/auth/drive.file' in metadata.get('scopes',[]),
                    'GMAIL_DRIVE_AUTHORIZATION_REQUIRED')
        return super().request(body)


class RegisteredReceiverSecrets(ReceiverSecrets):
    """Derived SDK cache; original verified Web grant remains immutable."""
    def __init__(self, root, grants, installation):
        super().__init__(root)
        self.grants=grants;self.installation=installation

    def token_path(self, ref):
        from phase3.first_setup_checks import validate_google_client
        from phase3.first_setup import google_callback
        state=self.installation.snapshot()
        choice=state['choices'].get('google',{})
        client_ref=choice.get('client_ref');require(client_ref,'GOOGLE_WEB_CLIENT_REQUIRED')
        source=self.grants.root/(ref+'.json');self.grants._check(source)
        envelope=json.loads(source.read_bytes())
        grant=self.grants.decode(envelope)
        protected='google_encrypted_v1' in envelope
        from phase3.installer_runtime import registered_client_path
        binding=self.installation.root.parents[1]/'control/google-client-binding.json'
        config=registered_client_path(self.installation,binding,{'authorization_ref':ref,'mailbox':grant['mailbox']})
        callback=google_callback(state)
        web=validate_google_client(json.loads(config.read_bytes()),callback,allow_desktop=True)
        from phase3.installer_runtime import google_binding_matches
        fingerprint=hashlib.sha256(json.dumps({k:web[k] for k in ('client_id','client_secret','auth_uri','token_uri')},
            sort_keys=True,separators=(',',':')).encode()).hexdigest()
        require(google_binding_matches(binding,web['client_id'],
            {'authorization_ref':ref,'mailbox':grant['mailbox']},callback,fingerprint),
            'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED')
        require(bool({'https://www.googleapis.com/auth/gmail.modify','https://mail.google.com/'} & set(grant['scopes'])) and
                bool(grant.get('refresh_token')),'GMAIL_REAUTHORIZATION_REQUIRED')
        target=self.root/(ref+'.json')
        with file_lock(self.root/('prepare-'+ref+'.lock')):
            if not target.exists():
                value=dict(type='authorized_user',client_id=web['client_id'],client_secret=web['client_secret'],
                    token_uri=web['token_uri'],token=grant['access_token'],refresh_token=grant['refresh_token'],
                    scopes=grant['scopes'],expiry=datetime.fromtimestamp(grant['expires_at'],timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
                atomic_json(target,self.encode(value,encrypt=protected))
            self._check(target)
            cached=self.read_file(target)
            require(cached['client_id']==web['client_id'] and cached['client_secret']==web['client_secret'] and
                    set(cached['scopes'])==set(grant['scopes']),'RECEIVE_OAUTH_INVALID')
        return target

    def client(self,kind,ref,gmail_mailbox,*,diagnostic=None):
        path=self.token_path(ref)
        if 'google_encrypted_v1' not in json.loads(path.read_bytes()):
            return super().client(kind,ref,gmail_mailbox,diagnostic=diagnostic)
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        require(kind in ('gmail','drive'),'RECEIVE_CLIENT_INVALID')
        with file_lock(self.root/('oauth-'+ref+'.lock')):
            saved=self.read_file(path)
            creds=Credentials.from_authorized_user_info(saved,scopes=saved['scopes'])
            if creds.expired:
                if diagnostic:diagnostic.call('GOOGLE','AUTHENTICATE',lambda:creds.refresh(Request()))
                else:creds.refresh(Request())
                atomic_json(path,self.encode({**saved,**json.loads(creds.to_json())},encrypt=True))
            require(creds.valid,'RECEIVE_OAUTH_INVALID')
            module=engine('gmail_client' if kind=='gmail' else 'drive_client')
            port=module.GmailClient(path) if kind=='gmail' else module.DriveClient(path)
            port.service=build(kind,'v1' if kind=='gmail' else 'v3',credentials=creds,cache_discovery=False)
            if kind=='gmail':
                request=port.service.users().getProfile(userId='me')
                profile=diagnostic.call('GMAIL','PROFILE',request.execute) if diagnostic else request.execute()
                require(profile.get('emailAddress','').casefold()==gmail_mailbox.casefold(),
                        'RECEIVE_GMAIL_IDENTITY_MISMATCH')
            return port


def public_addresses(host,port):
    """Reject local/private/metadata targets; pin the inspected DNS answer."""
    values=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
    require(values and all(ipaddress.ip_address(v[4][0]).is_global for v in values),'MAIL_SERVER_PUBLIC_ADDRESS_REQUIRED')
    return values


def public_imap_factory(implicit):
    import imaplib
    from phase3.mail_connections import tls_context
    class PublicImap(imaplib.IMAP4):
        def _create_socket(self,timeout):
            for family,kind,proto,_,address in public_addresses(self.host,self.port):
                connection=socket.socket(family,kind,proto)
                try:
                    connection.settimeout(timeout);connection.connect(address)
                    return tls_context().wrap_socket(connection,server_hostname=self.host) if implicit else connection
                except Exception:connection.close();raise
        def __init__(self,host,port,*,timeout,ssl_context=None):
            super().__init__(host,port,timeout=timeout)
    return PublicImap


def public_smtp_factory(implicit):
    from contextlib import contextmanager, nullcontext
    import smtplib
    import sys
    from phase3.mail_connections import tls_context
    class PublicSmtp(smtplib.SMTP):
        bridge_timing = staticmethod(nullcontext)
        reading_greeting = False

        def __init__(self,*,timeout,context=None):super().__init__(timeout=timeout)

        @contextmanager
        def connection_stage(self, stage):
            with self.bridge_timing(stage):
                try:
                    yield
                except (OSError,smtplib.SMTPException) as error:
                    underlying = error.__cause__ or error.__context__
                    kind = ('timeout' if isinstance(error,TimeoutError) or isinstance(underlying,TimeoutError) else
                            'dns_error' if isinstance(error,socket.gaierror) else
                            'tls_error' if isinstance(error,ssl.SSLError) else
                            'connection_error')
                    print(f'GMB_SMTP_CONNECT_FAILED stage={stage} category={kind}',file=sys.stderr,flush=True)
                    raise

        def connect(self, *args, **kwargs):
            self.reading_greeting = True
            try:
                return super().connect(*args,**kwargs)
            finally:
                self.reading_greeting = False

        def getreply(self):
            with (self.connection_stage('smtp_greeting') if self.reading_greeting else nullcontext()):
                return super().getreply()

        def _get_socket(self,host,port,timeout):
            from phase3.product_config import ProductConfigError
            with self.connection_stage('smtp_dns'):
                try:family,kind,proto,_,address=public_addresses(host,port)[0]
                except ProductConfigError as error:
                    raise OSError('SMTP_ADDRESS_REJECTED') from error
            connection = socket.socket(family,kind,proto)
            try:
                with self.connection_stage('smtp_tcp'):
                    connection.settimeout(timeout)
                    connection.connect(address)
                if implicit:
                    with self.connection_stage('smtp_tls'):
                        return tls_context().wrap_socket(connection,server_hostname=host)
                return connection
            except Exception:connection.close();raise
    return PublicSmtp


def configured_connection_probe():
    from phase3.mail_connections import MailConnectionProbe
    class PublicProbe(MailConnectionProbe):
        def validate(self,protocol,server):
            require(protocol in ('imap','smtp') and server['tls'] in ('implicit','starttls') and
                    server['auth']=='password','MAIL_SERVER_METHOD_UNSUPPORTED')
            require(server['port'] in ({993,143} if protocol=='imap' else {465,587}),
                    'NETWORK_CONFIGURATION_REQUIRED')
    return PublicProbe([],imap_ssl=public_imap_factory(True),imap_plain=public_imap_factory(False),
        smtp_ssl=public_smtp_factory(True),smtp_plain=public_smtp_factory(False))


def pinned_imap(config,tls):
    """Keep v1 UID methods; connect only to checked IPs with original TLS SNI."""
    from phase3.mail_connections import tls_context
    class Transport(engine('imap_client').ImapClient):
        def connect(self):
            self.close()
            try:
                self.imap=public_imap_factory(tls=='implicit')(self.host,self.port,timeout=self.timeout)
                if tls=='starttls':self.imap.starttls(ssl_context=tls_context())
                require(self.imap.login(self.user,self.password)[0]=='OK','MAIL_AUTHENTICATION_FAILED')
            except Exception:self._discard();raise
    require(tls in ('implicit','starttls'),'MAIL_SERVER_METHOD_UNSUPPORTED')
    return Transport(config['imap']['host'],config.getint('imap','port'),config['imap']['user'],config['imap']['password'])


class FreshReceive:
    def __init__(self,root,*,enabled=False,ports_factory=None,installation=None):
        self.root=Path(root);self.enabled=enabled
        self.installation=installation or Installation(self.root/'install/installation')
        self.factory=lambda:SettingsStore(self.root/'settings/settings.sqlite')
        self.requests=FreshInitialization(root,enabled=enabled)
        if not enabled:return
        cache=self.root/'receiver-oauth';cache.mkdir(mode=0o700,exist_ok=True);private(cache,directory=True)
        self.vault=MailSecretStore(self.root/'mail')
        self.secrets=RegisteredReceiverSecrets(cache,CredentialGenerations(self.root/'google'),self.installation)
        self.migration=ReceiverMigration(self.factory,self.vault,self.secrets,self.root/'states',
                                        notification_secrets=ReceiverSecrets(self.root/'mail'))
        self.gate=OwnershipGate(self.root/'locks',self.authorized)
        self.worker=ReceiveWorker(self.migration,self.vault,self.secrets,self.gate,allow_network=True,
            ports_factory=ports_factory,notification_secrets=ReceiverSecrets(self.root/'mail'))

    def authorized(self,identity):
        if not self.enabled:return False
        state=self.installation.snapshot()
        if not (state['owner'] and 'google' in state['verified'] and
                state['choices'].get('migration',{}).get('mode') in ('new','existing')):return False
        with closing(self.factory()) as s:
            current=s.status()
            if not current['requested_revision']:return False
            data=s.snapshot(current['requested_revision']).to_dict()
            for row in s.db.execute('SELECT * FROM product_receive_init_requests'):
                if row['state'] not in ('RUNNING','COMPLETED'):continue
                # Bind to the accepted snapshot, never reinterpret an old UID
                # record for a new host/login/mailbox/Gmail target.
                accepted=s.snapshot(row['revision']).to_dict()
                a=accepted['mail_accounts'].get(row['account'])
                now=data.get('mail_accounts',{}).get(row['account'])
                from phase3.product_config import feature_enabled
                if not a or not now or not feature_enabled(now,'receive'):continue
                old=source_identity(a['receive'],accepted['gmail_accounts'][a['receive']['gmail_account_id']])
                live=source_identity(now['receive'],data['gmail_accounts'][now['receive']['gmail_account_id']])
                if old==live==identity:return True
        return False

    def tick(self):
        if not self.enabled:return {'state':'WAITING_NETWORK_AUTHORIZATION'}
        if getattr(self,'control',None) is not None and not self.control.status()['enabled']:
            return {'state':'DISABLED'}
        state=self.installation.snapshot()
        if not (state['owner'] and 'google' in state['verified']):return {'state':'SETUP_WAITING'}
        # No mail ports before explicit per-account request. Initializing does
        # IMAP discovery only, never imports to Gmail.
        if self.worker.ports_factory is None:
            from phase3.v1_receiver import attributes
            import phase3.v1_receiver as receiver
            with attributes(receiver,make_imap_transport=pinned_imap):
                return self._tick(state)
        return self._tick(state)

    def _tick(self,state):
        result=self.requests.process_next(self.worker)
        if result and result['state']=='UNKNOWN':return {'state':'ERROR','reason':'RECEIVE_INIT_REVIEW_REQUIRED'}
        if state['mode']!='normal':return {'state':'SETUP_WAITING','initialization':result}
        with closing(self.factory()) as s:
            version=s.status()['requested_revision']
            if version and not s.snapshot(version).selected_accounts('receive'):
                s.consume('receive',lambda snapshot:require(not snapshot.selected_accounts('receive'),'RECEIVE_NOT_ENABLED'))
                return {'state':'DISABLED'}
        with closing(self.factory()) as s:
            exists=s.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_migrations'").fetchone()
            records=[dict(r) for r in s.db.execute("SELECT * FROM product_receive_migrations WHERE state='IMPORTED'")] if exists else []
        if not records:return {'state':'WAITING_INITIALIZATION'}
        ids=[r['id'] for r in records if self.authorized(json.loads(r['identity']))]
        if not ids:return {'state':'HELD','reason':'RECEIVE_PERMISSION_REQUIRED'}
        with closing(self.factory()) as s:data=s.current()['settings']
        if data.get('operation_controls')!='accounts':return self.worker.cycle_all(tuple(ids))
        from phase3.receive_schedule import ReceiveSchedule
        schedule=ReceiveSchedule(self.root/'control/receive-schedule.sqlite')
        selected=[r for r in records if r['id'] in ids and schedule.due(r['account'],data['mail_accounts'][r['account']].get('receive_interval_seconds',60))]
        if not selected:return {'state':'WAITING_INTERVAL'}
        result=self.worker.cycle_all(tuple(ids),due_accounts=tuple(r['account'] for r in selected))
        if result['state'] not in ('HELD','ERROR') and result.get('reason')!='SETTINGS_CHANGED':schedule.mark([r['account'] for r in selected])
        return result


def run_receiver(root,stop,*,receiver_factory=None):
    import time
    import uuid
    from phase3.receive_control import ReceiveControl
    root=Path(root);control=ReceiveControl(root);control.status()
    if receiver_factory is None:
        def receiver_factory():
            installation=open_product_installation(root/'install')
            if installation is None:
                return None
            return FreshReceive(root,enabled=True,installation=installation)
    run=uuid.uuid4().hex;last_success=None;receiver=None;failed=False;last_result={}
    def publish(result):
        nonlocal last_result
        last_result=result
        atomic_json(root/'control/worker-receiver.json',dict(phase=result['state'],checked_at=time.time(),
            last_success_at=last_success,role='receiver',result=result))
    with file_lock(root/'control/receiver-supervisor.lock'):
        previous=None
        if control.status().get('recovery_blocked'):
            try:previous=json.loads((root/'control/worker-receiver.json').read_bytes()).get('result')
            except Exception:pass
            previous=previous or {'reason':'RECEIVE_RESULT_UNKNOWN'}
        control.supervise(run);control.start(run)
        if previous:
            publish({**previous,'state':'HELD'});control.failed(run);failed=True
        try:
            while not stop.is_set():
                control.supervisor_beat(run)
                from phase3.account_operations import sync_service
                settings_path=root/'settings/settings.sqlite'
                if settings_path.exists():sync_service(lambda:SettingsStore(settings_path),control,'receive')
                if failed:
                    if not control.take_recovery(run):stop.wait(1);continue
                    receiver=None;failed=False;control.start(run)
                if not control.status()['enabled']:
                    publish({'state':'DISABLED'});control.heartbeat(run,None,'WAITING');stop.wait(1);continue
                try:
                    if receiver is None:
                        receiver=receiver_factory()
                        if receiver is None:
                            publish({'state':'SETUP_WAITING'})
                            control.heartbeat(run,None,'WAITING')
                            stop.wait(1)
                            continue
                        receiver.control=control;receiver.worker.retry_wait=stop.wait
                    control.heartbeat(run,None,'PROCESSING')
                    result=receiver.tick()
                except Exception:result={'state':'ERROR','reason':'RECEIVE_REVIEW_REQUIRED'}
                if result['state']=='COMPLETE':
                    last_success=time.time()
                    print('RECEIVE_CYCLE_COMPLETE',flush=True)
                publish(result)
                if result['state'] in ('HELD','ERROR'):
                    control.failed(run);failed=True;continue
                control.heartbeat(run,None,'WAITING')
                account_controls=False
                if settings_path.exists():
                    with closing(SettingsStore(settings_path)) as settings:account_controls=(settings.current()['settings'] or {}).get('operation_controls')=='accounts'
                delay=2 if account_controls else 60 if result['state'] in ('COMPLETE','RETRY_PENDING','RETRY_WAIT') else 2
                for _ in range(delay):
                    if stop.is_set() or not control.status()['enabled']:break
                    control.supervisor_beat(run);stop.wait(1)
        finally:
            publish({**last_result,'state':'STOPPED'});control.supervisor_stop(run)


class FreshReceiveStatus:
    def __init__(self,root):self.path=Path(root)/'control/worker-receiver.json'
    def status(self):
        import time
        from phase3.receive_diagnostics import public_diagnostic
        try:
            private(self.path);value=json.loads(self.path.read_bytes())
            phase=value['phase'];checked=value['checked_at']
            code={'COMPLETE':'OK','ERROR':'HELD','SETUP_WAITING':'SETUP_WAITING',
                  'WAITING_INITIALIZATION':'WAITING_INITIALIZATION'}.get(phase,phase)
            if time.time()-checked>180:code='STALE'
            from phase3.receive_monitor import REASONS
            reason=value.get('result',{}).get('reason')
            allowed=REASONS|{'RECEIVE_INIT_REVIEW_REQUIRED','RECEIVE_PERMISSION_REQUIRED','RECEIVE_REVIEW_REQUIRED'}
            reason=reason if reason in allowed else ('RECEIVE_REVIEW_REQUIRED' if reason else None)
            return dict(available=True,code=code,last_success_at=value.get('last_success_at'),
                interval_seconds=60,reason=reason,notification_enabled=False,
                sending_enabled=False,notification_result='NOT_SENT',
                diagnostic=public_diagnostic(value.get('result',{}).get('diagnostic')))
        except Exception:return dict(available=True,code='STATUS_UNAVAILABLE')
