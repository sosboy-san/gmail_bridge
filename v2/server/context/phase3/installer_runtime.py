"""Fresh-install composition root, opt-in and separate from current NAS runtime.

Existing management, GmailRegistration, settings SQLite and mail settings are
reused. No implicit authorization, message delivery, host/Docker operation.
"""
import argparse
from contextlib import closing
from contextvars import ContextVar
from copy import copy
from http.cookies import SimpleCookie
import hashlib
import hmac
import ipaddress
import json
import os
import re
from pathlib import Path
import secrets
import signal
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit,urlencode

from phase3.api import Api,chromium_extension_origin
from phase3.auth import Principal
from phase3.errors import ApiError,check
from phase3.first_setup import SetupCoordinator,private,callbacks,write_new
from phase3.installation_bootstrap import open_product_installation
from phase3.first_setup_web import FirstSetupApplication
from phase3.first_setup_checks import OwnerEvidence,validate_google_client
from phase3.gmail_registration import GmailRegistration,CredentialGenerations,GoogleProvider
from phase3.installer_ports import (CaddyControl,PocketBackend,reply_cookie,provision_pocket,
                                    atomic_json,verify_gateway)
from phase3.management import Management
from phase3.management_login import ManagementLogin,PocketProvider
from phase3.management_runtime import RenewingKeys
from phase3.oidc import AccessAuthenticator,GatewayNotReady,KeyCache,extension_client_id,https_url
from phase3.settings_store import SettingsStore
from phase3.mail_settings import MailSettings,MailSecretStore
from phase3.receive_initialization import ReceiveInitialization
from phase3.local_extension_login import local_networks
from phase3.send_control import SendControl

CURRENT=ContextVar('bridge_setup_request')
LAN=('127.0.0.0/8','10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','::1/128','fc00::/7')


class NoSending:
    required_scope='bridge.manage'
    def authenticate(self,*args):raise ApiError(403,'SETUP_MAIL_DISABLED')


class InstallerManagementAuth(AccessAuthenticator):
    """Same policy; record only failed checks, never a JWT or claim values."""
    def authenticate(self,token):
        try:return super().authenticate(token)
        except ApiError:
            result={'status':'REJECTED','checked_at':time.time(),'failed_checks':['TOKEN_FORMAT_OR_SIGNATURE']}
            try:
                from phase3.oidc import jwt,strict_json
                import base64
                check(isinstance(token,str) and len(token)<=8192,'UNAUTHORIZED',401)
                header=strict_json(base64.urlsafe_b64decode(token.split('.')[0]+'='*(-len(token.split('.')[0])%4)))
                claims=jwt.decode(token,certs=self.cache.keys())
                audience=claims.get('aud');now=int(self.clock())
                iat,exp=claims.get('iat'),claims.get('exp')
                lifetime=exp-iat if type(iat) is int and type(exp) is int else None
                checks={'TOKEN_TYPE':header.get('typ','').lower() in ('at+jwt','application/at+jwt'),
                    'ISSUER':claims.get('iss')==self.issuer,'SUBJECT':claims.get('sub')==self.subject,
                    'CLIENT':claims.get('client_id') in self.clients,
                    'AUDIENCE':audience==self.audience or isinstance(audience,list) and self.audience in audience,
                    'LIFETIME':lifetime is not None and 0<lifetime<=self.max_lifetime_seconds and iat<=now<exp,
                    'SCOPE':isinstance(claims.get('scope'),str) and self.required_scope in claims['scope'].split(),
                    'TOKEN_ID':isinstance(claims.get('jti'),str) and 1<=len(claims['jti'])<=256}
                result.update(failed_checks=[k for k,v in checks.items() if not v],lifetime_seconds=lifetime)
            except Exception:pass
            try:atomic_json(self.diagnostic_file,result)
            except Exception:pass
            raise


class IdleManagement(Management):
    def route(self,method,path,body):
        if path=='/v1/manage/send-control/recover':raise ApiError(409,'SENDER_NOT_CONNECTED')
        if path=='/v1/manage/send-control' and method=='POST' and isinstance(body,dict) and body.get('enabled') is True:
            raise ApiError(409,'SENDER_NOT_CONNECTED')
        status,value=super().route(method,path,body)
        if path=='/v1/manage/send-control' and value.get('available'):
            value.update(sender_connected=False,can_enable=False,can_recover=False,ready=False,reason='SENDER_NOT_CONNECTED')
        return status,value


def google_binding_matches(path,client_id,account,redirect,client_fingerprint=None):
    try:
        from phase3.product_config import identifier
        path=Path(path);identifier(account['authorization_ref'])
        expected={'client_id':client_id,'authorization_ref':account['authorization_ref'],
                  'mailbox':account['mailbox'],'callback':redirect}
        if client_fingerprint is not None:expected['client_fingerprint']=client_fingerprint
        for candidate in (path.parent/'google-client-bindings'/(account['authorization_ref']+'.json'),path):
            if candidate.exists():
                private(candidate)
                if json.loads(candidate.read_text())==expected:return True
        return False
    except Exception:return False


def remember_google_binding(path):
    """Keep proof per immutable grant so a newly saved grant cannot revoke the
    requested snapshot before its owner explicitly asks to apply it.
    """
    from phase3.product_config import identifier
    path=Path(path)
    if not path.exists():return
    private(path);value=json.loads(path.read_bytes())
    check(set(value) in ({'client_id','authorization_ref','mailbox','callback'},
                        {'client_id','authorization_ref','mailbox','callback','client_fingerprint'}),'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED')
    identifier(value['authorization_ref'])
    folder=path.parent/'google-client-bindings';folder.mkdir(mode=0o700,exist_ok=True);private(folder,directory=True)
    target=folder/(value['authorization_ref']+'.json')
    from phase3.v1_receiver import file_lock
    with file_lock(folder/'bindings.lock'):
        if target.exists():
            private(target);check(json.loads(target.read_bytes())==value,'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED')
        else:write_new(target,json.dumps(value,sort_keys=True))


def registered_client_path(installation,binding_file,account):
    """Select the immutable client proved for this grant, not the newest client.

    A saved Gmail/client change does not reinterpret an older applied snapshot.
    Only retained clients matching the full private fingerprint and binding proof
    are eligible. No network access or active-pointer mutation takes place.
    """
    from phase3.product_config import require
    from phase3.first_setup import google_callback
    state=installation.snapshot();redirect=google_callback(state)
    current=state['choices'].get('google',{}).get('client_ref')
    paths=([installation.vault.root/(current+'.json')] if current else [])
    paths.extend(path for path in sorted(installation.vault.root.glob('*.json')) if path.stem!=current)
    for path in paths:
        try:
            installation.vault._check(path)
            if path.stat().st_size>65536:continue
            value=json.loads(path.read_bytes())
            if not isinstance(value,dict) or set(value) not in ({'web'},{'installed'},{'authorized_user'}):continue
            client=validate_google_client(value,redirect,allow_desktop=True)
            fingerprint=hashlib.sha256(json.dumps({key:client[key] for key in
                ('client_id','client_secret','auth_uri','token_uri')},sort_keys=True,separators=(',',':')).encode()).hexdigest()
            if google_binding_matches(binding_file,client['client_id'],account,redirect,fingerprint):return path
        except (ApiError,ValueError,KeyError,TypeError,OSError):continue
    require(False,'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED')


class SetupGmailRegistration(GmailRegistration):
    """Reuse authorization engine; bind its newly verified grant to its client."""
    def commit_verified(self,*args,**kwargs):
        remember_google_binding(self.binding_file)
        result=super().commit_verified(*args,**kwargs)
        with closing(self.store_factory()) as store:
            settings=store.current()['settings']
        check(len(settings['gmail_accounts'])==1,'SETUP_SINGLE_GMAIL_REQUIRED')
        account=next(iter(settings['gmail_accounts'].values()))
        atomic_json(self.binding_file,dict(client_id=self.setup_client_id,
            authorization_ref=account['authorization_ref'],mailbox=account['mailbox'],callback=self.redirect,
            client_fingerprint=self.setup_client_fingerprint))
        remember_google_binding(self.binding_file)
        activate = getattr(self, 'activate_client', None)
        if activate is not None:
            activate()
        return result
    def status(self):
        result=super().status()
        with closing(self.store_factory()) as store:settings=store.current()['settings'] or {}
        for key,public in result['accounts'].items():
            valid=google_binding_matches(self.binding_file,self.setup_client_id,settings['gmail_accounts'][key],self.redirect,self.setup_client_fingerprint)
            public['client_binding_verified']=valid
            if not valid:public['authorization_verified']=False
        return result


class IdleConfiguration:
    mode='validated-idle-only'
    request_only=True
    def __init__(self,factory,vault,*,roles=('send','receive')):
        check(bool(roles) and set(roles)<= {'send','receive'},'ROLE_INVALID')
        self.factory,self.vault,self.roles=factory,vault,tuple(roles)
    def validate(self,candidate):
        from phase3.mail_settings import secret_identity
        from phase3.product_config import require
        from phase3.gmail_registration import SCOPES
        data=candidate.to_dict()
        credentials=CredentialGenerations(self.vault.root.parent/'google')
        for role in self.roles:
            for key in candidate.selected_accounts(role):
                account=data['mail_accounts'][key]
                protocol='smtp' if role=='send' else 'imap'
                server=account.get('smtp') if role=='send' else (account.get('receive') or {}).get('imap')
                if server:self.vault.resolve_password(server['credential_ref'],secret_identity(key,protocol,server))
                route=account['history'] if role=='send' else account['receive']
                gmail=data['gmail_accounts'][route['gmail_account_id']]
                metadata=credentials.public(gmail['authorization_ref']) or {}
                scopes=set(metadata.get('scopes',[]))
                # Immutable registration expiry is not the expiry of a refreshed
                # SDK cache. This validates configuration only; never refresh here.
                require(metadata.get('mailbox')==gmail['mailbox'] and
                        (metadata.get('expires_at',0)>time.time() or metadata.get('refresh_available') is True)
                        and (bool({'https://www.googleapis.com/auth/gmail.modify','https://mail.google.com/'} & scopes) or
                             role=='send' and set(SCOPES['send_only'])<=scopes),'GMAIL_REAUTHORIZATION_REQUIRED')


class SetupMailSettings(MailSettings):
    def apply(self,version):
        result=super().apply(version)
        with closing(self.factory()) as store:
            try:store.apply_configuration(version,self.consumer.validate,components=('api',))
            except Exception as error:
                from phase3.product_config import ProductConfigError
                from phase3.mail_settings import REASONS
                result['application']['reason']=str(error) if isinstance(error,ProductConfigError) and str(error) in REASONS else 'APPLY_FAILED'
            result['configuration']=store.current()
        # Only API configuration was checked; paused Workers acknowledge their
        # own versions after handoff. Do not claim that receiving has started.
        return result


class BootstrapLogin:
    """Only for the authenticated owner during setup; never normal management."""
    def __init__(self,runtime):self.runtime=runtime
    def authenticate_request(self,env):
        self.runtime.require_session(env)
        s=self.runtime.installation.snapshot()
        check(s['mode']=='setup' and s['owner'] and 'pocket' in s['verified'],'SETUP_OWNER_AUTH_REQUIRED',403)
        jar=SimpleCookie();jar.load(env.get('HTTP_COOKIE',''))
        session=jar['__Host-gsb_setup'].value
        return Principal(hashlib.sha256((s['installation_id']+s['owner']+session).encode()).hexdigest())
    def same_origin(self,env):
        check(env.get('HTTP_ORIGIN')==self.runtime.origin(),'SETUP_ORIGIN_REJECTED',403)
    def status(self,env):
        self.authenticate_request(env)
        return dict(available=True,authenticated=True,demo=False,automatic_refresh=False,refresh_count=0)
    def logout(self,env):raise ApiError(403,'SETUP_USE_OWNER_LOGIN')
    def start(self,env):raise ApiError(403,'SETUP_USE_OWNER_LOGIN')


class InternalPocketProvider(PocketProvider):
    def __init__(self,backend,*args,**kwargs):
        super().__init__(*args,**kwargs);self.backend=backend
    def _post(self,fields):
        body=urlencode(dict(fields,client_id=self.client_id,client_secret=self._secret)).encode()
        status,_,raw=self.backend.raw('POST','/api/oidc/token',body,origin=self.issuer,
                                    content_type='application/x-www-form-urlencoded')
        check(status==200 and len(raw)<=65536,'MANAGEMENT_PROVIDER_FAILED',401)
        return json.loads(raw)


class SetupConnections:
    def __init__(self,runtime):self.runtime=runtime
    def https(self,choice,cbs):
        r=self.runtime
        if choice['mode']=='new' and choice.get('certificate','private_ca')=='private_ca':
            ca=r.caddy.certificate();write_path=r.data/'public/ca.pem'
            atomic_json(r.data/'control/ca-status.json',{'present':True})
            write_path.write_bytes(ca);os.chmod(write_path,0o600)
            # The API retains system CAs in addition to the local bootstrap CA.
            bundle=Path('/etc/ssl/certs/ca-certificates.crt').read_bytes()+b'\n'+ca
            path=r.data/'public/ca-bundle.pem';path.write_bytes(bundle);os.chmod(path,0o600)
            os.environ['SSL_CERT_FILE']=str(path)
            return verify_gateway(choice['origin'],ca,r.challenge,peer=('gateway',r.https_port))
        if choice['mode']=='new':
            return verify_gateway(choice['origin'],None,r.challenge,peer=('gateway',r.https_port))
        return verify_gateway(choice['origin'],None,r.challenge,
                              peer=(urlsplit(choice['origin']).hostname,urlsplit(choice['origin']).port or 443))
    def initial_owner(self,env,reply):
        r=self.runtime;cookie=reply_cookie(reply)
        subject=r.pocket.owner(cookie,r.origin())
        return dict(verified=True,subject=subject)
    def pocket(self,choice,cbs):
        r=self.runtime
        if choice['mode']=='existing':
            check(r.identity and r.identity.get('existing') is True and r.identity['issuer']==choice['issuer'],
                  'SETUP_EXISTING_IDENTITY_CLIENT_REQUIRED',409)
            r.login.authenticate_request(CURRENT.get())
            return dict(verified=True,subject=r.identity['subject'])
        check(choice['issuer']==r.origin(),'SETUP_POCKET_SAME_ORIGIN_REQUIRED',409)
        subject=r.pocket.owner(CURRENT.get().get('HTTP_COOKIE',''),r.origin())
        check(subject==r.installation.snapshot()['owner'],'SETUP_OWNER_MISMATCH',403)
        r.identity=provision_pocket(r.pocket,r.origin(),CURRENT.get().get('HTTP_COOKIE',''),
                                   r.installation.snapshot()['installation_id'],r.data/'control')
        r.prepare_management()
        return {'verified':True,'subject':subject}
    def google(self,choice,cbs):
        r=self.runtime;registration=r.registration()
        with closing(r.factory()) as store:settings=store.current()['settings'] or {}
        accounts=settings.get('gmail_accounts',{})
        check(len(accounts)==1 and settings.get('integrated_gmail_account_id') in accounts,
              'SETUP_GMAIL_NOT_REGISTERED',409)
        account=next(iter(accounts.values()))
        check(google_binding_matches(registration.binding_file,registration.setup_client_id,account,registration.redirect,registration.setup_client_fingerprint),
              'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED',409)
        path=r.credentials.root/(account['authorization_ref']+'.json');r.credentials._check(path)
        grant=r.credentials.read_file(path)
        token=grant['access_token'] if grant['expires_at']>time.time()+60 else registration.provider.refresh(
            grant['refresh_token']).get('access_token')
        check(isinstance(token,str) and bool(token),'SETUP_GMAIL_TOKEN_EXPIRED',409)
        actual=registration.provider.profile(token).get('emailAddress')
        check(actual==account['mailbox']==grant['mailbox'],'SETUP_GOOGLE_ACCOUNT_MISMATCH',409)
        with closing(r.factory()) as store:
            revision=store.current()['saved_revision'];store.request_apply(revision)
            store.apply_configuration(revision,IdleConfiguration(r.factory,r.vault).validate,components=('api',))
        return dict(verified=True,mailbox=actual,scopes=grant['scopes'],refresh_available=bool(grant.get('refresh_token')))
    def migration(self,choice,cbs):
        detected=self.runtime.legacy.status()
        flow=self.runtime.installation.snapshot().get('setup_flow')
        if not flow:
            check(choice['mode']==('existing' if detected['detected'] else 'new'),'SETUP_MIGRATION_DETECTION_CHANGED',409)
        if choice['mode']=='existing':
            check(detected.get('detected'),'SETUP_LEGACY_NOT_FOUND',409)
            check(detected.get('valid'),'LEGACY_CONFIG_INVALID',409)
            if flow=='v1':
                check(choice.get('legacy_stopped') is True and choice.get('legacy_receive') in ('from_now','v1_continue'),
                      'V1_RECEIVE_START_REQUIRED',409)
            self.runtime.legacy.apply(receive_start=choice.get('legacy_receive','from_now'))
            return {'verified':True}
        with closing(self.runtime.factory()) as store:
            exists=store.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_migrations'").fetchone()
            check(not exists or store.db.execute('SELECT count(*) FROM product_receive_migrations').fetchone()[0]==0,
                  'SETUP_EXISTING_INSTALLATION_REQUIRES_MIGRATION',409)
        return {'verified':True}
    def normal_ready(self,state):
        r=self.runtime
        with closing(r.factory()) as store:
            s=store.current();settings=s['settings']
            check(settings and len(settings['gmail_accounts'])==1,'SETUP_GMAIL_NOT_REGISTERED',409)
            check(s['requested_revision']>0 and s['consumers']['api']['applied_revision']==s['requested_revision'],
                  'SETUP_SETTINGS_NOT_APPLIED',409)
        check(r.send_control.status()['enabled'] is False,'SETUP_SEND_MUST_BE_DISABLED',409)
        if state.get('setup_access')=='lan':
            check(getattr(r,'local_app',None) is not None,'SETUP_NORMAL_START_NOT_READY',409)
        else:
            check(r.identity and r.normal_app is not None,'SETUP_IDENTITY_REQUIRED',409)
        if getattr(r,'receive_enabled',False):
            initialization=r.initializations.status()
            with closing(r.factory()) as store:selected=set(store.snapshot(s['requested_revision']).selected_accounts('receive'))
            check(all(a['state']=='INITIALIZED' for a in initialization['accounts'] if a['id'] in selected),
                  'SETUP_RECEIVE_INITIALIZATION_REQUIRED',409)
        # This bundle is isolated: it grants idle/configuration readiness only.
        # Actual IMAP/SMTP activation additionally requires network/ownership
        # authorization; never treat an uninitialized account as imported.
        atomic_json(r.data/'control/fresh-ready.json',{'installation':state['installation_id'],
            'revision':s['requested_revision'],'mode':'RECEIVE_READY' if r.receive_enabled else 'IDLE_ONLY',
            'mail_network_authorized':r.receive_enabled})
        r.installation.setup_connections['mail_network_authorized']=r.receive_enabled
        return {'verified':True}


class ConnectedCoordinator(SetupCoordinator):
    def __init__(self,runtime):super().__init__(runtime.installation,SetupConnections(runtime));self.runtime=runtime
    def choose(self,body,*,duckdns_token=None):
        check(self.installation.snapshot().get('setup_access')!='lan','SETUP_LAN_MODE_REQUIRED',409)
        if body.get('section')=='migration':
            flow=self.installation.snapshot().get('setup_flow')
            if flow=='v1':
                check(self.runtime.legacy.status().get('valid'),'SETUP_LEGACY_NOT_FOUND',409)
            mode=('existing' if flow=='v1' else 'new') if flow else (
                'existing' if self.runtime.legacy.status()['detected'] else 'new')
            body={**body,'mode':mode}
        before_save=None
        if body['section']=='https' and body['mode']=='new':
            def before_save():
                options={'certificate':body['value'].get('certificate','private_ca')}
                if duckdns_token is not None:options['duckdns_token']=duckdns_token
                self.runtime.caddy.configure(body['value']['origin'],**options)
        result=super().choose(body,before_save=before_save)
        if body['section']=='pocket' and body['mode']=='new':
            check(body['value']['issuer']==self.runtime.origin(),'SETUP_POCKET_SAME_ORIGIN_REQUIRED')
            path=self.runtime.identity_control/'pocket-origin'
            if path.exists():check(path.read_text()==self.runtime.origin(),'SETUP_IDENTITY_ORIGIN_ALREADY_BOUND',409)
            else:write_new(path,self.runtime.origin())
        elif body['section']=='pocket' and body['mode']=='existing':
            path=os.environ.get('BRIDGE_EXISTING_POCKET_BINDING')
            if path:self.runtime.prepare_existing_pocket(Path(path),body['value']['issuer'])
        return result
    def google_client(self,body):
        result=super().google_client(body)
        self.runtime._registration=None
        self.runtime.management.gmail_registration=None
        if self.runtime.normal_app:self.runtime.normal_app.management.gmail_registration=None
        return result

    def v1_token(self,body,env,*,confirm=False):
        from phase3.google_client_settings import GoogleClientSettings
        from phase3.google_token_import import import_token
        from phase3.product_config import ProductConfigError
        r=self.runtime
        state=self.installation.snapshot()
        check(state['mode']=='setup' and state.get('setup_flow')=='v1' and state['owner'] and
              'pocket' in state['verified'],'SETUP_IDENTITY_REQUIRED',409)
        principal=r.setup_login.authenticate_request(env)
        if confirm:
            registration=r.legacy_registration
            check(registration is not None,'GOOGLE_CONFIRMATION_EXPIRED',409)
            registration.confirm_verified(body,principal)
            r.legacy_registration=None
            r._registration=None
            r.management.gmail_registration=None
            return self.installation.public()
        check(isinstance(body,dict) and set(body)=={'revision'} and type(body['revision']) is int and
              state['revision']==body['revision'],'SETUP_REVISION_CONFLICT',409)
        if r.legacy_registration:
            pending=r.legacy_registration.pending_status(principal)
            if pending:return pending
        if 'google' not in state['choices']:
            self.choose(dict(section='google',mode='existing',value={},revision=body['revision']))
            state=self.installation.snapshot()
        with closing(r.factory()) as store:
            current=store.current()
        data=current['settings'] or {}
        accounts=data.get('gmail_accounts',{})
        check(not accounts,'SETUP_GMAIL_ALREADY_REGISTERED',409)
        try:token=r.legacy.token()
        except (OSError,ValueError,ProductConfigError):raise ApiError(409,'SETUP_LEGACY_TOKEN_UNAVAILABLE') from None
        controller=GoogleClientSettings(self.installation,lambda:callbacks(r.origin())['google'],r.client_registration)
        r.legacy_registration,result=import_token(controller,
            dict(route='token',token=token,client_revision=state['revision'],
                 expected_revision=current['saved_revision'],account_id='gmail-main'),
            principal,r.management.require_gmail_switch_stopped)
        return result

    def v1_token_pending(self,env):
        registration=self.runtime.legacy_registration
        if registration is None:return {}
        principal=self.runtime.setup_login.authenticate_request(env)
        return registration.pending_status(principal) or {}


class Runtime:
    def __init__(self,data='/data',*,google_factory=None,startup_stop=None):
        self.data=Path(data);self.google_factory=google_factory or (lambda web:GoogleProvider(web['client_id'],web['client_secret'],allow_network=True))
        self.local_http_networks=local_networks(os.environ.get('BRIDGE_LOCAL_LOGIN_NETWORKS',''))
        self.installation=open_product_installation(self.data/'install',initialize=True,stop=startup_stop)
        from phase3.local_management import LocalLogin
        self.local_login=LocalLogin(self.data/'control',self.installation)
        self.installation.setup_connections=dict(gateway=True,pocket=True,google=True,accounts=True,
                                                 mail_network_authorized=False)
        from phase3.first_setup import SETUP_EXTENSION_ID
        self.setup_extension_id=os.environ.get('BRIDGE_SETUP_EXTENSION_ID',SETUP_EXTENSION_ID)
        check(len(self.setup_extension_id)==32 and all('a'<=c<='p' for c in self.setup_extension_id),
              'SETUP_EXTENSION_ID_INVALID')
        initial=self.installation.snapshot()
        if initial['owner'] is None and initial.get('owner_attempt') is None and initial['password_hash']:
            # Explicit owner delivery through Docker/Container Station's admin
            # log viewer. Re-show the SAME password after an interrupted setup,
            # never regenerate it, and never show it after owner enrollment.
            path=private(self.installation.root/'initial-password.txt')
            password=path.read_text().strip()
            print('BRIDGE_INITIAL_PASSWORD='+password,flush=True)
            print('BRIDGE_SETUP_OPEN_HTTP_PORT='+os.environ.get('BRIDGE_SETUP_HTTP_PORT','18080'),flush=True)
        self.factory=lambda:SettingsStore(
            self.data/'settings/settings.sqlite', eml_inbox=self.data/'sending/inbox/inbox.sqlite')
        remember_google_binding(self.data/'control/google-client-binding.json')
        self.receive_enabled=os.environ.get('BRIDGE_FRESH_RECEIVE')=='1'
        self.send_enabled=os.environ.get('BRIDGE_FRESH_SEND')=='1'
        self.installation.setup_connections['mail_network_authorized']=self.receive_enabled and initial['mode']=='normal'
        from phase3.fresh_receive import FreshInitialization
        self.initializations=FreshInitialization(self.data,enabled=self.receive_enabled)
        self.installation.setup_connections['receive_initialization']=self.receive_enabled
        self.credentials=CredentialGenerations(self.data/'google')
        self.vault=MailSecretStore(self.data/'mail')
        self.send_control=SendControl(self.data/'control/send.sqlite')
        state=self.send_control.status()
        self.legacy_send_enabled=state['enabled']
        if state['enabled'] and (initial['mode']!='normal' or not self.send_enabled):
            self.send_control.configure(False,state['epoch'])
        self.https_port=int(os.environ.get('BRIDGE_SETUP_HTTPS_PORT','19443'))
        self.gateway_ip=str(ipaddress.IPv4Address(os.environ.get('BRIDGE_INSTALLER_GATEWAY_IP','172.30.250.2')))
        api_ip=ipaddress.IPv4Address(os.environ.get('BRIDGE_INSTALLER_API_IP','172.30.250.3'))
        self.caddy=CaddyControl('/run/control/caddy.sock',self.data/'control/https-origin.json',https_port=self.https_port,
                                dns_secret=self.data/'control/duckdns.json',api=f'{api_ip}:8080')
        from phase3.https_change import HttpsChange
        self.https_change=HttpsChange(self)
        self.https_applications={}
        self.https_applications_lock=threading.Lock()
        self.identity_control=Path('/run/setup');self.pocket=PocketBackend()
        self.challenge=secrets.token_urlsafe(32);self.identity=None;self.normal_app=None;self.login=None;self._registration=None
        self.legacy_registration=None;self.lan_registration=None
        path=self.data/'control/pocket-provision.json'
        if path.exists():
            private(path);value=json.loads(path.read_text())
            if value.get('state')=='COMPLETE':self.identity=value;self.prepare_management(startup_stop=startup_stop)
        self.coordinator=ConnectedCoordinator(self)
        self.setup_login=BootstrapLogin(self)
        self.management=IdleManagement(self.factory,NoSending(),registration_factory=self.registration,web_login=self.setup_login,
            receive_initialization=self.initializations)
        self.management.mail_settings=SetupMailSettings(self.factory,self.vault,lambda:self.registration().status(),IdleConfiguration(self.factory,self.vault))
        self.wire_notifications(self.management)
        from phase3.legacy_config import LegacyConfig
        self.legacy=LegacyConfig(os.environ.get('BRIDGE_LEGACY_CONFIG_DIR','/config'),self.management.mail_settings)
        self.installation.setup_connections['legacy']=self.legacy.status()
        if self.receive_enabled:
            from phase3.fresh_receive import configured_connection_probe,FreshReceiveStatus
            self.management.mail_settings.connection_probe=configured_connection_probe()
            self.management.receive_watchdog=FreshReceiveStatus(self.data)
            from phase3.receive_control import ReceiveControl
            self.management.receive_control=ReceiveControl(self.data)
        self.setup_api=Api(None,NoSending(),host='not-configured',origins=['https://not-configured'],management=self.management)
        from phase3.lan_setup import LanSetup
        self.lan_setup=LanSetup(self)
        self.prepare_lan_management()

    def prepare_lan_management(self):
        from phase3.account_operations import AccountOperations
        from phase3.google_client_settings import GoogleClientSettings
        from phase3.local_management import LocalManagementApplication
        from phase3.maintenance import Maintenance
        from phase3.first_setup import google_callback
        manager=self.management
        if self.identity is None and self.send_enabled:
            manager=Management(self.factory,NoSending(),registration_factory=self.registration,
                mail_settings=manager.mail_settings,notifications=manager.notifications,
                receive_watchdog=manager.receive_watchdog,receive_initialization=self.initializations)
            manager.receive_control=self.management.receive_control
        manager.google_clients=GoogleClientSettings(self.installation,
            lambda:google_callback(self.installation.snapshot()),self.client_registration)
        manager.send_control=self.send_control
        manager.account_operations=AccountOperations(manager.mail_settings,manager.send_control,
            manager.receive_control,self.initializations,send_available=self.send_enabled)
        manager.maintenance=Maintenance(self.data,manager,self.installation,self.legacy,self.local_login,caddy=self.caddy)
        if self.identity is None:
            self.local_app=LocalManagementApplication(manager,self.local_login)
            from phase3.local_extension_login import LocalExtensionLogin
            from phase3.fresh_send import FreshSendApplication
            self.lan_extension=LocalExtensionLogin(self.local_login,'',None,
                os.environ.get('BRIDGE_LOCAL_LOGIN_NETWORKS',''),self.local_login.default_username)
            self.lan_mail_app=FreshSendApplication(self.data,NoSending(),manager,'',self.lan_extension,sending=self.send_enabled)
            if self.send_enabled:
                from phase3.send_review import SendReview
                from phase3.fresh_send import FreshGoogle
                manager.send_review=SendReview(self.data,self.factory,self.send_control,
                    google_factory=lambda:FreshGoogle(self.data,allow_network=True))
                manager.send_accept=True
                manager.gmail_switch_jobs=self.gmail_switch_jobs

    def origin(self):return self.installation.snapshot()['choices'].get('https',{}).get('origin','')
    def require_session(self,env):
        helper=FirstSetupApplication(self.coordinator,lan_host='',https_host=urlsplit(self.origin()).netloc,lan_networks=LAN)
        check(env.get('wsgi.url_scheme')=='https','SETUP_HTTPS_REQUIRED',403)
        helper.session(env,True)
    def registration(self):
        choice=self.installation.snapshot()['choices'].get('google',{})
        ref=choice.get('client_ref');check(ref,'GOOGLE_WEB_CLIENT_REQUIRED',409)
        if self._registration and getattr(self._registration,'setup_client_ref',None)==ref:return self._registration
        self._registration=self.client_registration(ref)
        return self._registration
    def client_registration(self, ref, activate=None, *, redirect=None, protected=False):
        from phase3.first_setup import google_callback
        state=self.installation.snapshot()
        redirect=redirect or google_callback(state)
        path=self.installation.vault.root/(ref+'.json');self.installation.vault._check(path)
        client=json.loads(path.read_bytes());web=validate_google_client(client,redirect,allow_desktop=True)
        provider=self.google_factory(web)
        provider.client_type=next(iter(client))
        credentials=CredentialGenerations(self.credentials.root, encrypt=True) if protected else self.credentials
        registration=SetupGmailRegistration(self.factory,credentials,provider,redirect,
            receive_drive=self.receive_enabled,desktop_setup=redirect.startswith('http://127.0.0.1:'))
        registration.binding_file=self.data/'control/google-client-binding.json'
        registration.setup_client_id=web['client_id']
        registration.setup_client_fingerprint=hashlib.sha256(json.dumps({k:web[k] for k in
            ('client_id','client_secret','auth_uri','token_uri')},sort_keys=True,separators=(',',':')).encode()).hexdigest()
        registration.setup_client_ref=ref
        registration.activate_client=activate
        return registration
    def wire_notifications(self,manager):
        from phase3.notification_settings import NotificationSettings
        from phase3.v1_receiver import ReceiverSecrets
        manager.notifications=NotificationSettings(self.factory,ReceiverSecrets(self.data/'mail'))

    def prepare_existing_pocket(self,path,issuer):
        """Reuse an operator-provided client without passing its secret through the browser."""
        binding=json.loads(private(path).read_bytes())
        check(isinstance(binding,dict) and set(binding)=={'state','existing','issuer','audience','subject','clients'} and
              binding['state']=='COMPLETE' and binding['existing'] is True and binding['issuer']==issuer and
              isinstance(binding['subject'],str) and bool(binding['subject']) and
              isinstance(binding['clients'],dict) and set(binding['clients'])=={'management'},
              'SETUP_EXISTING_IDENTITY_CLIENT_REQUIRED',409)
        https_url(binding['audience'])
        client=binding['clients']['management']
        check(isinstance(client,dict) and set(client)=={'id','secret'} and
              all(isinstance(value,str) and bool(value) for value in client.values()),
              'SETUP_EXISTING_IDENTITY_CLIENT_REQUIRED',409)
        previous=self.identity
        self.identity=binding
        try:
            self.prepare_management()
            atomic_json(self.data/'control/pocket-provision.json',binding)
        except Exception:
            self.identity=previous
            raise

    def prepare_management(self, *, startup_stop=None):
        identity=self.identity;issuer=identity['issuer'];origin=self.origin();client=identity['clients']['management']
        cache=KeyCache(self.data/'public/jwks.json',issuer,issuer+'/.well-known/jwks.json')
        def fetch(url):
            check(url.startswith(issuer+'/'),'SETUP_ISSUER_MISMATCH')
            return self.pocket.json('GET',url.removeprefix(issuer),cookie='',origin=issuer)
        fetch_keys = None if identity.get('existing') else fetch
        delay = 1
        waiting = False
        while True:
            try:
                cache.refresh(allow_network=True,fetch=fetch_keys)
                break
            except GatewayNotReady:
                if startup_stop is None:
                    raise
                if not waiting:
                    print('GMB_API_WAITING_FOR_AUTH_KEYS',flush=True)
                    waiting = True
                if startup_stop.wait(delay):
                    raise InterruptedError('GMB_API_STARTUP_STOPPED') from None
                delay = min(delay * 2, 15)
        if waiting:
            print('GMB_API_AUTH_KEYS_READY',flush=True)
        pinned_keys=SimpleNamespace(keys=cache.keys,refresh=lambda **options:
            cache.refresh(fetch=None if identity.get('existing') else fetch,**options))
        auth=InstallerManagementAuth(issuer=issuer,audience=identity['audience'],subject=identity['subject'],
            clients=[client['id']],cache=RenewingKeys(pinned_keys,True),required_scope='bridge.manage',lifetime_rounding_seconds=1)
        auth.diagnostic_file=self.data/'control/management-auth-check.json'
        provider=(PocketProvider(issuer,client['id'],client['secret'],allow_network=True) if identity.get('existing') else
                  InternalPocketProvider(self.pocket,issuer,client['id'],client['secret'],allow_network=True))
        self.login=ManagementLogin(provider,auth,callbacks(origin)['management'])
        manager=(Management if getattr(self,'send_enabled',False) else IdleManagement)(self.factory,auth,web_login=self.login,registration_factory=self.registration,
            receive_initialization=self.initializations)
        from phase3.google_client_settings import GoogleClientSettings
        manager.google_clients=GoogleClientSettings(self.installation,lambda:callbacks(self.origin())['google'],self.client_registration)
        manager.mail_settings=SetupMailSettings(self.factory,self.vault,lambda:self.registration().status(),IdleConfiguration(self.factory,self.vault))
        self.wire_notifications(manager)
        if self.receive_enabled:
            from phase3.fresh_receive import configured_connection_probe,FreshReceiveStatus
            manager.mail_settings.connection_probe=configured_connection_probe()
            manager.receive_watchdog=FreshReceiveStatus(self.data)
            from phase3.receive_control import ReceiveControl
            manager.receive_control=ReceiveControl(self.data)
        manager.send_control=self.send_control
        from phase3.account_operations import AccountOperations
        manager.account_operations=AccountOperations(manager.mail_settings,manager.send_control,manager.receive_control,
            self.initializations,send_available=self.send_enabled)
        manager.account_operations.ensure({'send':self.legacy_send_enabled})
        from phase3.maintenance import Maintenance
        from phase3.legacy_config import LegacyConfig
        manager.maintenance=Maintenance(self.data,manager,self.installation,
            LegacyConfig(os.environ.get('BRIDGE_LEGACY_CONFIG_DIR','/config'),manager.mail_settings),self.local_login,caddy=self.caddy)
        manager.maintenance.https_change=self.https_change
        from phase3.local_management import LocalManagementApplication
        self.local_app=LocalManagementApplication(manager,self.local_login)
        self.local_extension=None
        manager.gmail_switch_jobs=self.gmail_switch_jobs
        sending=getattr(self,'send_enabled',False)
        extension_client=extension_client_id(identity,os.environ.get('BRIDGE_EXISTING_POCKET_EXTENSION_CLIENT_ID'))
        if sending or extension_client:
            from phase3.fresh_send import FreshSendApplication
            check(extension_client is not None,'SETUP_EXTENSION_CLIENT_REQUIRED')
            clients=None
            if identity.get('existing'):
                from phase3.extension_client_settings import ExtensionClientSettings
                clients=ExtensionClientSettings(self.data/'control',identity,extension_client)
                manager.maintenance.extension_clients=clients
            extension_auth=AccessAuthenticator(issuer=issuer,audience=identity['audience'],subject=identity['subject'],
                clients=[extension_client],cache=RenewingKeys(pinned_keys,True),required_scope='bridge',lifetime_rounding_seconds=1,
                client_allowed=clients.allows if clients else None)
            from phase3.extension_sessions import ExtensionSessions
            manager.maintenance.extension_sessions=ExtensionSessions(manager.maintenance.directory,self.installation)
            if sending:
                from phase3.send_review import SendReview
                from phase3.fresh_send import FreshGoogle
                manager.send_review=SendReview(self.data,self.factory,self.send_control,
                    google_factory=lambda:FreshGoogle(self.data,allow_network=True))
                manager.send_accept=True
            allowed=os.environ.get('BRIDGE_LOCAL_LOGIN_NETWORKS','')
            if allowed:
                from phase3.local_extension_login import LocalExtensionLogin
                extension_identity={**identity,'clients':{**identity['clients'],'extension':{'id':extension_client}}}
                self.local_extension=LocalExtensionLogin(self.local_login,origin,extension_identity,allowed,self.local_login.default_username)
            self.normal_app=FreshSendApplication(self.data,extension_auth,manager,origin,self.local_extension,sending=sending)
        else:self.normal_app=Api(None,NoSending(),host=urlsplit(origin).netloc,origins=[origin],management=manager)
        with self.https_applications_lock:
            self.https_applications.clear()

    def https_application(self, origin):
        with self.https_applications_lock:
            if origin not in self.https_applications:
                app=copy(self.normal_app)
                manager=copy(app.management if isinstance(app,Api) else app.manager)
                manager.web_login=ManagementLogin(self.login.provider,self.login.auth,callbacks(origin)['management'])
                if isinstance(app,Api):
                    app.host=urlsplit(origin).netloc
                    app.origins=frozenset([origin])
                    app.management=manager
                else:
                    app.origin=origin
                    app.manager=manager
                self.https_applications[origin]=app
            return self.https_applications[origin]

    def forget_https_application(self, origin):
        with self.https_applications_lock:
            self.https_applications.pop(origin,None)

    def gmail_switch_jobs(self):
        import sqlite3
        path=self.data/'sending/inbox/inbox.sqlite'
        if path.exists():
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                retired=bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_retired'").fetchone())
                query="SELECT 1 FROM operations o WHERE worker_state NOT IN ('COMPLETED','FAILED','CANCELLED','EXPIRED')"
                if retired:query+=" AND NOT EXISTS(SELECT 1 FROM closed_retired r WHERE r.operation_id=o.operation_id)"
                check(not db.execute(query+' LIMIT 1').fetchone(),'GMAIL_SWITCH_SEND_PENDING',409)
    def permit(self):
        try:
            p=self.data/'control/fresh-ready.json';private(p)
            value=json.loads(p.read_text())
            return (value['installation']==self.installation.snapshot()['installation_id']
                    and ((value['mode']=='IDLE_ONLY' and value['mail_network_authorized'] is False) or
                         self.receive_enabled and value['mode']=='RECEIVE_READY' and value['mail_network_authorized'] is True))
        except Exception:return False
    def resume_owner(self,env):
        if self.identity and self.identity.get('existing'):
            self.login.authenticate_request(env);subject=self.identity['subject']
        else:subject=self.pocket.owner(env.get('HTTP_COOKIE',''),self.origin())
        check(subject==self.installation.snapshot()['owner'],'SETUP_OWNER_MISMATCH',403)
        return OwnerEvidence(subject)

    def __call__(self,env,start):
        try:
            check(env.get('REMOTE_ADDR')==self.gateway_ip,'SETUP_GATEWAY_REQUIRED',403)
            env=dict(env)
            env['REMOTE_ADDR']=env.get('HTTP_X_BRIDGE_CLIENT','')
            env['wsgi.url_scheme']=env.get('HTTP_X_BRIDGE_SCHEME','')
            path=env.get('PATH_INFO','')
            if env['wsgi.url_scheme']=='http':
                check(self.local_login.http_access(env,self.local_http_networks),'LOCAL_LAN_ONLY',403)
                env['gmb.local_http_allowed']=True
            state=self.installation.snapshot()
            if state['mode']=='normal':
                access=self.local_login.access_settings()
                env['gmb.request_limit']=access['request_mib']*1048576
                env['gmb.actual_peer']=env['REMOTE_ADDR']
                if path=='/v1/manage/maintenance/access-settings' or (env['wsgi.url_scheme']=='https' and not access['outside_https']):
                    lan_peer=self.local_login.lan_peer(env['REMOTE_ADDR'],self.local_login.base_networks(self.local_http_networks))
                    env['gmb.lan_peer']=lan_peer
                    if env['wsgi.url_scheme']=='https' and not access['outside_https']:
                        check(lan_peer,'HTTPS_LOCAL_NETWORK_ONLY',403)
            beta=path.startswith('/beta')
            if beta:
                # Compatibility with the released extension, limited to mail API.
                check(self.installation.snapshot()['mode']=='normal','SETUP_CLOSED',403)
                target=path.removeprefix('/beta')
                allowed=(target in ('/v1/capabilities','/v1/connection','/v1/extension/session','/v1/extension/session/revoke') or
                    re.fullmatch(r'/v1/operations/[a-f0-9]{32}(?:/(?:prepare|commit|cancel))?',target) or
                    re.fullmatch(r'/v1/gmail/(?:accounts/[a-z][a-z0-9_-]{0,63}/)?(?:drafts|forward-drafts)/[\w-]{1,160}',target))
                if os.environ.get('BRIDGE_CLOSED_SEND')=='1':
                    allowed=allowed or re.fullmatch(r'/v1/operations/[a-f0-9]{32}/(?:prepare-closed|retry-closed|send-eml)',target) or re.fullmatch(r'/v1/gmail/accounts/[a-z][a-z0-9_-]{0,63}/draft-versions/[\w-]{1,160}',target)
                    allowed=allowed or (env.get('REQUEST_METHOD') in ('POST','OPTIONS') and
                                       re.fullmatch(r'/v1/operations/[a-f0-9]{32}/(?:delivery-action|retry-cleanup)',target))
                    allowed=allowed or env.get('REQUEST_METHOD')=='GET' and re.fullmatch(r'/v1/operations/[a-f0-9]{32}/view-receipt',target)
                    if os.environ.get('BRIDGE_COMPOSE_DIRECT')=='1':
                        allowed=allowed or env.get('REQUEST_METHOD')=='GET' and re.fullmatch(r'/v1/gmail/accounts/[a-z][a-z0-9_-]{0,63}/compose-reply/[a-f0-9]{1,40}',target)
                if os.environ.get('BRIDGE_SENT_MATERIAL')=='1':
                    allowed=allowed or re.fullmatch(r'/v1/material/[a-f0-9]{32}(?:/(?:begin|advance|cancel|reedit|finish))?',target)
                    allowed=allowed or env.get('REQUEST_METHOD')=='GET' and re.fullmatch(r'/v1/gmail/accounts/[a-z][a-z0-9_-]{0,63}/reply-source/[a-f0-9]{1,40}',target)
                if os.environ.get('BRIDGE_DRIVE_TRIAL')=='1' and env.get('REQUEST_METHOD') in ('POST','OPTIONS'):
                    allowed=allowed or target=='/v1/drive/trial-check' or re.fullmatch(r'/v1/operations/[a-f0-9]{32}/commit-drive',target)
                if os.environ.get('BRIDGE_DRIVE_CONFIRMATION')=='1':
                    allowed=allowed or re.fullmatch(r'/v1/operations/[a-f0-9]{32}/(?:drive-check|drive-confirm)',target)
                check(bool(allowed),'SETUP_PATH_REJECTED',403)
                path=target;env['PATH_INFO']=target
            if path=='/v1/setup/tls-probe':
                check(env['wsgi.url_scheme']=='https' and hmac.compare_digest(env.get('HTTP_X_BRIDGE_PROBE',''),self.challenge),
                      'SETUP_PROBE_REJECTED',403)
                raw=self.challenge.encode();start('200 OK',[('Content-Type','text/plain'),('Cache-Control','no-store')]);return [raw]
            host=env.get('HTTP_HOST','')
            networks=LAN
            if state['mode']=='normal':
                from phase3.local_management import local_request
                lan=state.get('setup_access')=='lan'
                local=getattr(self,'lan_extension' if lan else 'local_extension',None)
                if local and path in (local.page,local.begin,local.begin+'/revoke'):
                    check(self.permit(),'SETUP_NORMAL_START_NOT_READY',503)
                    return local(env,start)
                if beta and env['wsgi.url_scheme']=='http':
                    check(local and local.allows(env),'LOCAL_LOGIN_NETWORK',403)
                    check(self.permit(),'SETUP_NORMAL_START_NOT_READY',503)
                    return (self.lan_mail_app if lan else self.normal_app)(env,start)
                if local_request(env) and (path=='/' or path.startswith(('/manage/','/v1/manage/','/v1/local/'))):
                    if lan:
                        check(self.permit(),'SETUP_NORMAL_START_NOT_READY',503)
                    return self.local_app(env,start)
                if local and local.allows(env):
                    networks=LAN+tuple(str(network) for network in self.local_login.base_networks(local.networks))
            if env['wsgi.url_scheme']=='http':
                u=urlsplit('http://'+host)
                check(u.hostname=='localhost' or ipaddress.ip_address(u.hostname).is_private,'SETUP_HOST_REJECTED',403)
                check(u.port is not None and 1<=u.port<=65535,'SETUP_HOST_REJECTED',403)
            self.setup_api.host=urlsplit(self.origin()).netloc or 'not-configured'
            self.setup_api.origins=frozenset([self.origin()])
            token=CURRENT.set(env)
            try:
                address,pending=self.https_change.serving(state,host) if env['wsgi.url_scheme']=='https' else (None,False)
                origin=address['origin'] if address else self.origin()
                normal=self.https_application(origin) if address else self.normal_app
                if address:
                    if pending:
                        env['gmb.https_candidate']=True
                        reading=env.get('REQUEST_METHOD') in ('GET','HEAD')
                        check((reading and (path=='/' or path=='/auth/manage/callback' or
                                            path.startswith(('/manage/','/v1/manage/')))) or
                              path in ('/v1/manage/session/login','/v1/manage/session/logout','/v1/manage/maintenance/https-change'),
                              'HTTPS_CHANGE_PENDING',403)
                    check(not path.startswith('/oauth/') and path!='/v1/manage/google/start',
                          'HTTPS_CHANGE_USE_GOOGLE_ADDRESS',409)
                app=FirstSetupApplication(self.coordinator,lan_host=host,https_host=urlsplit(origin).netloc,
                    lan_networks=networks,normal=normal,permit=self.permit,pocket=self.pocket.proxy,
                    owner_auth=self.resume_owner,settings_app=self.setup_api,local_login=self.local_login,
                    lan_setup=self.lan_setup,local_login_networks=self.local_login.base_networks(self.local_http_networks),
                    owner_login=self.login.start if self.login else None,public_normal_https=True)
                if path=='/v1/extension/oidc':
                    app.context(env)
                    check(state['mode']=='normal' and not pending and self.permit() and
                          env['wsgi.url_scheme']=='https' and env['REQUEST_METHOD']=='GET' and self.identity,
                          'SETUP_POCKET_NOT_CONNECTED',403)
                    check(not env.get('HTTP_COOKIE') and not env.get('QUERY_STRING'),'SETUP_ORIGIN_REJECTED',403)
                    extension_origin=chromium_extension_origin(env)
                    check(extension_origin is not None or env.get('HTTP_ORIGIN') is None,'SETUP_ORIGIN_REJECTED',403)
                    raw=json.dumps({key:self.identity[key] for key in ('issuer','audience')}).encode()
                    headers=[('Content-Type','application/json'),('Cache-Control','no-store'),('Vary','Origin')]
                    if extension_origin:headers.append(('Access-Control-Allow-Origin',extension_origin))
                    maintenance=getattr(getattr(normal,'manager',None),'maintenance',None)
                    if getattr(maintenance,'extension_sessions',None):
                        headers.extend([('X-GMB-Extension-Session','1'),
                                        ('Access-Control-Expose-Headers','X-GMB-Extension-Session')])
                    start('200 OK',headers)
                    return [raw]
                if self.installation.snapshot()['mode']=='normal' and not path.startswith(
                        ('/v1/','/manage/','/auth/','/oauth/','/setup')) and path!='/':
                    check(not address,'SETUP_POCKET_NOT_CONNECTED',403)
                    extension_origin_for=getattr(self.normal_app,'extension_origin_for',None)
                    extension_origin=extension_origin_for(env) if extension_origin_for else getattr(self.normal_app,'extension_origin',None)
                    oidc_methods={'/.well-known/openid-configuration':'GET','/.well-known/jwks.json':'GET',
                                  '/api/oidc/token':'POST','/api/oidc/device/authorize':'POST'}
                    extension_oidc=(extension_origin is not None and env.get('HTTP_ORIGIN')==extension_origin and path in oidc_methods)
                    context_env=dict(env)
                    if extension_oidc:context_env.pop('HTTP_ORIGIN',None)
                    app.context(context_env)
                    check(self.permit(),'SETUP_NORMAL_START_NOT_READY',503)
                    check(path.rstrip('/') not in ('/api/signup/setup','/signup/setup'),
                          'SETUP_OWNER_ALREADY_REGISTERED',403)
                    check(env['wsgi.url_scheme']=='https' and
                          self.installation.snapshot()['choices'].get('pocket',{}).get('mode')=='new',
                          'SETUP_POCKET_NOT_CONNECTED',403)
                    if extension_oidc:
                        check(not env.get('HTTP_COOKIE'),'SETUP_ORIGIN_REJECTED',403)
                        expected=oidc_methods[path];method=env['REQUEST_METHOD']
                        cors=[('Access-Control-Allow-Origin',extension_origin),('Vary','Origin')]
                        if method=='OPTIONS':
                            check(env.get('HTTP_ACCESS_CONTROL_REQUEST_METHOD')==expected,'SETUP_ORIGIN_REJECTED',403)
                            requested={v.strip().lower() for v in env.get('HTTP_ACCESS_CONTROL_REQUEST_HEADERS','').split(',') if v.strip()}
                            check(requested<={'content-type','accept'},'SETUP_ORIGIN_REJECTED',403)
                            start('204 No Content',cors+[('Access-Control-Allow-Methods',expected),('Access-Control-Allow-Headers','Content-Type, Accept'),('Cache-Control','no-store')]);return [b'']
                        check(method==expected,'SETUP_ORIGIN_REJECTED',403)
                        def oidc_start(status,headers):
                            return start(status,[(k,v) for k,v in headers if not k.lower().startswith('access-control-')]+cors)
                        return self.pocket.proxy(env,oidc_start)
                    if env['REQUEST_METHOD'] not in ('GET','HEAD'):
                        check(env.get('HTTP_ORIGIN')==self.origin(),'SETUP_ORIGIN_REJECTED',403)
                    return self.pocket.proxy(env,start)
                if path in ('/v1/setup/identity-client','/v1/setup/identity/login'):
                    app.context(env)
                    check(env['wsgi.url_scheme']=='https' and env['REQUEST_METHOD']=='POST'
                          and env.get('HTTP_ORIGIN')==self.origin(),'SETUP_ORIGIN_REJECTED',403)
                    if self.installation.snapshot()['owner'] is None:app.session(env,True)
                    if path.endswith('/login'):
                        check(self.login is not None,'SETUP_IDENTITY_REQUIRED',409)
                        value,cookie_headers=self.login.start(env)
                        raw=json.dumps(value).encode();start('200 OK',cookie_headers+[('Content-Type','application/json'),('Cache-Control','no-store')]);return [raw]
                    app.session(env,True)
                    check('https' in self.installation.snapshot()['verified'],'SETUP_HTTPS_NOT_VERIFIED',403)
                    length=env.get('CONTENT_LENGTH','')
                    check(env.get('CONTENT_TYPE')=='application/json' and length.isdecimal() and int(length)<=16384,
                          'SETUP_REQUEST_INVALID')
                    body=json.loads(env['wsgi.input'].read(int(length)))
                    check(set(body)=={'client_id','client_secret','subject','audience'}
                          and all(isinstance(v,str) and 0<len(v)<=4096 for v in body.values()),'SETUP_REQUEST_INVALID')
                    check(self.installation.snapshot()['owner'] in (None,body['subject']),
                          'SETUP_OWNER_MISMATCH',403)
                    choice=self.installation.snapshot()['choices'].get('pocket',{})
                    check(choice.get('mode')=='existing','SETUP_REQUEST_INVALID')
                    https_url(body['audience'])
                    candidate={'state':'COMPLETE','existing':True,'subject':body['subject'],'issuer':choice['issuer'],
                        'audience':body['audience'],'clients':{'management':{'id':body['client_id'],'secret':body['client_secret']}}}
                    previous=self.identity
                    self.identity=candidate
                    try:self.prepare_management()
                    except Exception:self.identity=previous;raise
                    atomic_json(self.data/'control/pocket-provision.json',candidate)
                    with self.installation.transaction() as (_,s):
                        for stage in ('pocket','google','migration'):s['verified'].pop(stage,None)
                        s['revision']+=1
                    start('200 OK',[('Content-Type','application/json'),('Cache-Control','no-store')]);return [b'{"registered":true,"verified":false}']
                if path=='/auth/manage/callback' and self.installation.snapshot()['mode']=='setup':
                    secure,_,_=app.context(env)
                    s=self.installation.snapshot()
                    check(secure and env['REQUEST_METHOD']=='GET' and self.identity and self.login,
                          'SETUP_IDENTITY_REQUIRED',409)
                    existing=self.identity.get('existing')
                    if existing:app.session(env,True)
                    else:
                        check(s['owner']==self.identity['subject'] and 'pocket' in s['verified']
                              and s['choices'].get('pocket',{}).get('mode')=='new','SETUP_IDENTITY_REQUIRED',409)
                    cookie_headers=self.login.finish(env)
                    if not existing:
                        setup_token=self.installation.resume_owner(self.identity['subject'])
                        cookie_headers.append(('Set-Cookie',app.cookie(setup_token,True)))
                    start('303 See Other',cookie_headers+[('Location','/setup/'),('Cache-Control','no-store')]);return [b'']
                if path=='/v1/setup/certificate':
                    app.context(env);app.session(env,env['wsgi.url_scheme']=='https')
                    raw=self.caddy.certificate();start('200 OK',[('Content-Type','application/x-pem-file'),
                        ('Content-Disposition','attachment; filename="gmail-bridge-local-ca.crt"'),('Cache-Control','no-store')]);return [raw]
                if path in ('/','/setup'):
                    start('303 See Other',[('Location','/manage/' if self.installation.snapshot()['mode']=='normal' else '/setup/')]);return [b'']
                return app(env,start)
            finally:CURRENT.reset(token)
        except ApiError as error:
            start(str(error.status)+' Error',[('Content-Type','application/json'),('Cache-Control','no-store')])
            return [json.dumps({'error':error.code}).encode()]
        except Exception:
            start('503 Unavailable',[('Content-Type','application/json'),('Cache-Control','no-store')])
            return [b'{"error":"SETUP_CONNECTION_UNAVAILABLE"}']


def idle_worker(data,role,stop):
    """No mail engine is constructed by the isolated fresh-setup bundle."""
    root=Path(data);first=True
    while not stop.is_set():
        try:
            from phase3.first_setup import Installation
            installation=Installation(root/'install/installation');state=installation.snapshot()
            phase='SETUP_WAITING' if state['mode']=='setup' else 'WAITING_NETWORK_AUTHORIZATION'
            if state['mode']=='normal':
                factory=lambda:SettingsStore(root/'settings/settings.sqlite')
                with closing(factory()) as settings:
                    revision=settings.status()['requested_revision']
                    if revision:
                        settings.apply_configuration(revision,IdleConfiguration(factory,MailSecretStore(root/'mail'),
                                                     roles=('send' if role=='sender' else 'receive',)).validate,
                                                     components=('send' if role=='sender' else 'receive',))
            atomic_json(root/'control'/('worker-'+role+'.json'),{'phase':phase,'checked_at':time.time(),
                'mail_connections':0,'role':role})
            if first:print('FRESH_'+role.upper()+'_'+phase,flush=True);first=False
        except Exception:pass
        stop.wait(2)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--role',choices=['api','sender','receiver'],required=True)
    args=parser.parse_args(argv);stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    if args.role=='sender' and os.environ.get('BRIDGE_FRESH_SEND')=='1':
        from phase3.fresh_send import run_fresh_sender
        run_fresh_sender('/data',stop);return 0
    if args.role=='receiver' and os.environ.get('BRIDGE_FRESH_RECEIVE')=='1':
        from phase3.fresh_receive import run_receiver
        run_receiver('/data',stop);return 0
    if args.role!='api':idle_worker('/data',args.role,stop);return 0
    from waitress import create_server
    from phase3.runtime import run_server
    try:
        application=Runtime(startup_stop=stop)
    except InterruptedError:
        if not stop.is_set():
            raise
        return 0
    if stop.is_set():
        return 0
    if os.environ.get('BRIDGE_DUCKDNS_AUTO_UPDATE')=='1':
        from phase3.duckdns_setup import maintain_ipv4
        threading.Thread(target=maintain_ipv4,args=(application.installation,
                         application.data/'control/duckdns.json',stop),
                         kwargs={'extra':application.https_change.extra_duckdns},daemon=True).start()
    from phase2.send_limits import REQUEST_BYTES
    server=create_server(application,host='0.0.0.0',port=8080,threads=2,
        inbuf_overflow=REQUEST_BYTES+1,outbuf_overflow=REQUEST_BYTES+1,
        clear_untrusted_proxy_headers=True,max_request_body_size=REQUEST_BYTES,ident='Gmail Bridge')
    run_server(server,stop);return 0


if __name__=='__main__':raise SystemExit(main())
