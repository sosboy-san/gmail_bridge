"""LAN Gmail setup with Chrome's callback or the existing desktop helper."""
from contextlib import closing
from functools import partial
import hashlib
from http.cookies import SimpleCookie
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from urllib.parse import urlencode

from phase3.errors import ApiError,check
from phase3.first_setup import DESKTOP_CALLBACK, SETUP_EXTENSION_ID, extension_google_callback, flow_change_available
from phase3.first_setup_checks import validate_google_client
from phase3.gmail_registration import CredentialGenerations
from phase3.product_config import ProductConfigError


class LanSetup:
    def __init__(self, runtime):
        self.runtime = runtime
        self.flow_lock = RLock()

    @property
    def installation(self):
        return self.runtime.installation

    def select_flow(self,body,coordinator):
        with self.flow_lock:
            previous=self.installation.snapshot()
            result=coordinator.select_flow(body)
            if result['revision']!=previous['revision']:
                self.runtime.lan_registration=None
            return result

    def select_access(self, body):
        check(isinstance(body, dict) and set(body)=={'access','revision'} and
              body['access'] in ('lan','https'),'SETUP_REQUEST_INVALID')
        draft=None
        with self.flow_lock:
            with self.installation.transaction() as (_, state):
                check(state['mode']=='setup' and type(body['revision']) is int and
                      state['revision']==body['revision'],'SETUP_REVISION_CONFLICT',409)
                previous=state.get('setup_access')
                check(state.get('setup_flow') in ('new','v1') and
                      (previous==body['access'] or flow_change_available(state)),
                      'SETUP_ACCESS_ALREADY_SELECTED',409)
                if previous!=body['access']:
                    draft=state.pop('lan_draft',None)
                    state['setup_access']=body['access']
                    state['revision']+=1
                    self.runtime.lan_registration=None
            if draft:
                (self.installation.vault.root/(draft['ref']+'.json')).unlink(missing_ok=True)
        return self.installation.public()

    def state(self):
        state=self.installation.snapshot()
        check(state['mode']=='setup' and state.get('setup_access')=='lan' and
              state.get('setup_flow') in ('new','v1'),'SETUP_LAN_MODE_REQUIRED',409)
        return state

    def load_v1_token(self,body,env):
        from phase3.google_client_settings import GoogleClientSettings
        from phase3.google_token_import import import_token
        state=self.state()
        check(state['setup_flow']=='v1','SETUP_LAN_MODE_REQUIRED',409)
        check(isinstance(body,dict) and set(body)=={'revision'} and type(body['revision']) is int and
              body['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
        principal=self.principal(env)
        if self.runtime.lan_registration:
            pending=self.runtime.lan_registration.pending_status(principal)
            if pending:return pending
        with closing(self.runtime.factory()) as store:current=store.current()
        check(not (current['settings'] or {}).get('gmail_accounts'),'SETUP_GMAIL_ALREADY_REGISTERED',409)
        try:token=self.runtime.legacy.token()
        except (OSError,ValueError):raise ApiError(409,'SETUP_LEGACY_TOKEN_UNAVAILABLE') from None
        controller=GoogleClientSettings(self.installation,lambda:DESKTOP_CALLBACK,
            partial(self.runtime.client_registration,redirect=DESKTOP_CALLBACK,protected=True))
        registration,result=import_token(controller,dict(route='token',token=token,
            client_revision=state['revision'],expected_revision=current['saved_revision'],account_id='gmail-main'),
            principal,self.runtime.management.require_gmail_switch_stopped)
        self.runtime.lan_registration=registration
        return result

    @staticmethod
    def principal(env):
        jar=SimpleCookie();jar.load(env.get('HTTP_COOKIE',''))
        return SimpleNamespace(session_tag=hashlib.sha256(jar['gsb_setup_lan'].value.encode()).hexdigest())

    @property
    def extension_id(self):
        return getattr(self.runtime,'setup_extension_id',SETUP_EXTENSION_ID)

    def save_web_client(self,body):
        state=self.state()
        check(state['setup_flow']=='new','SETUP_LAN_MODE_REQUIRED',409)
        check(isinstance(body,dict) and set(body)=={'client','revision'} and
              type(body['revision']) is int and body['revision']==state['revision'],
              'SETUP_REVISION_CONFLICT',409)
        check(not state['choices'].get('google'),'SETUP_GMAIL_ALREADY_REGISTERED',409)
        validate_google_client(body['client'],extension_google_callback(self.extension_id))
        ref=self.installation.vault.publish(body['client'])
        with self.installation.transaction() as (_,current):
            check(current['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
            current['lan_web_client_ref']=ref
            current['revision']+=1
        return self.installation.public()

    def start_web(self,body,env):
        state=self.state()
        check(isinstance(body,dict) and set(body)=={'revision'} and type(body['revision']) is int and
              body['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
        ref=state.get('lan_web_client_ref')
        check(ref,'GOOGLE_WEB_CLIENT_REQUIRED',409)
        result,cookie=self.start_registration(
            state,ref,env,redirect=extension_google_callback(self.extension_id))
        return {'authorization_url':result['authorization_url']},cookie

    def callback_web(self,body,env):
        self.state()
        check(isinstance(body,dict) and set(body)=={'query'} and isinstance(body['query'],str) and
              0<len(body['query'])<=16384,'GOOGLE_CALLBACK_INVALID')
        registration=self.runtime.lan_registration
        check(registration is not None and registration.redirect==extension_google_callback(self.extension_id),
              'GOOGLE_ATTEMPT_INVALID',409)
        return registration.finish(body['query'],env.get('HTTP_COOKIE',''),self.principal(env))

    def start(self,body,env):
        state=self.state()
        check(state['setup_flow']=='new','SETUP_LAN_MODE_REQUIRED',409)
        check(isinstance(body,dict) and set(body)=={'client','revision'} and
              type(body['revision']) is int and body['revision']==state['revision'],
              'SETUP_REVISION_CONFLICT',409)
        client=body['client']
        check(isinstance(client,dict) and set(client)=={'installed'},'SETUP_GOOGLE_DESKTOP_CLIENT_REQUIRED')
        validate_google_client(client,DESKTOP_CALLBACK,allow_desktop=True)
        ref=self.installation.vault.publish(client)
        result,cookie=self.start_registration(state,ref,env)
        helper=(Path(__file__).with_name('first_setup_web')/'desktop_callback.py').read_text(encoding='utf-8')
        origin='http://'+env['HTTP_HOST']
        helper=helper.replace('SETUP = None','SETUP = '+repr((origin,result['authorization_url'])),1)
        return {'helper_source':helper},cookie

    def start_registration(self,state,ref,env,*,redirect=None):
        check(state['setup_flow']=='new','SETUP_LAN_MODE_REQUIRED',409)
        with closing(self.runtime.factory()) as store:
            settings=store.current()
        check(not (settings['settings'] or {}).get('gmail_accounts'),'SETUP_GMAIL_ALREADY_REGISTERED',409)
        def before_commit():
            current=self.state()
            check(current['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
        def activate():
            with self.installation.transaction() as (_, current):
                check(current['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
                current['choices']['google']={'mode':'new','client_ref':ref}
                if redirect:current['choices']['google']['callback']=redirect
                current.pop('lan_web_client_ref',None)
                current['revision']+=1
        registration=(self.runtime.client_registration(ref,activate,redirect=redirect,protected=True)
                      if redirect else self.runtime.client_registration(ref,activate))
        if redirect:registration.cookie_name='gsb_oauth_lan_web'
        registration.before_commit=before_commit
        principal=self.principal(env)
        result,cookie=registration.start(dict(account_id='gmail-main',mode='both',expected_mailbox='',
            select_account=True,expected_revision=settings['saved_revision']),principal)
        self.runtime.lan_registration=registration
        return result,cookie

    def callback(self,body,env):
        self.state()
        check(isinstance(body,dict) and set(body) in ({'state','code'},{'state','error'}) and
              all(isinstance(v,str) and 0<len(v)<=4096 for v in body.values()),'GOOGLE_CALLBACK_INVALID')
        registration=self.runtime.lan_registration
        check(registration is not None and registration.redirect==DESKTOP_CALLBACK,'GOOGLE_ATTEMPT_INVALID',409)
        return registration.finish(urlencode(body),env.get('HTTP_COOKIE',''),self.principal(env))

    def pending(self,env):
        self.state()
        registration=self.runtime.lan_registration
        return (registration.pending_status(self.principal(env)) if registration else None) or {}

    def confirm(self,body,env):
        with self.flow_lock:
            state=self.state()
            registration=self.runtime.lan_registration
            check(registration is not None,'GOOGLE_CONFIRMATION_EXPIRED',409)
            def stage(attempt,tokens,mailbox):
                registration.before_commit()
                vault=CredentialGenerations(self.installation.vault.root,encrypt=True)
                with self.installation.transaction() as (_,current):
                    check(current['revision']==state['revision'] and not current.get('lan_draft'),
                          'SETUP_REVISION_CONFLICT',409)
                    ref=vault.publish({'attempt':attempt,'tokens':tokens,'mailbox':mailbox,
                        'client_ref':registration.setup_client_ref,'callback':registration.redirect})
                    current['lan_draft']={'ref':ref,'mailbox':mailbox}
                    current['revision']+=1
            registration.confirm_verified(body,self.principal(env),commit=stage)
            self.runtime.lan_registration=None
            return self.installation.public()

    def finish(self,body):
        with self.flow_lock:
            return self._finish(body)

    def _finish(self,body):
        state=self.state()
        local_setup=state.get('setup_local_login')
        required={'revision'} if local_setup else {'password','revision'}
        v1=state['setup_flow']=='v1'
        if v1:required|={'legacy_receive','legacy_stopped'}
        check(isinstance(body,dict) and set(body)==required and
              type(body['revision']) is int and body['revision']==state['revision'],
              'SETUP_REVISION_CONFLICT',409)
        if not local_setup:
            check(isinstance(body['password'],str) and 12<=len(body['password'])<=256,'LOCAL_PASSWORD_TOO_SHORT')
        if v1:
            check(body['legacy_stopped'] is True,'SETUP_LEGACY_STOP_REQUIRED',409)
            check(body['legacy_receive'] in ('from_now','v1_continue'),'V1_RECEIVE_START_REQUIRED')
        google=state['choices'].get('google')
        prepared=state.get('lan_draft')
        if not google and prepared:
            path=self.installation.vault.root/(prepared['ref']+'.json')
            draft=self.installation.vault.read_file(path)
            def activate():
                with self.installation.transaction() as (_,current):
                    check(current['revision']==state['revision'],'SETUP_REVISION_CONFLICT',409)
                    current['choices']['google']={'mode':'new','client_ref':draft['client_ref'],'callback':draft['callback']}
                    current.pop('lan_web_client_ref',None)
                    current['revision']+=1
            registration=self.runtime.client_registration(draft['client_ref'],activate,
                redirect=draft['callback'],protected=True)
            tokens=draft['tokens']
            if tokens['_verified_expires_at']<=self.installation.clock():
                renewed=registration.provider.refresh(tokens['refresh_token'])
                access=renewed.get('access_token')
                expires=renewed.get('expires_in')
                check(isinstance(access,str) and bool(access) and type(expires) is int and expires>0,
                      'GOOGLE_CONFIRMATION_EXPIRED',409)
                scopes=renewed.get('scope')
                check(not scopes or set(draft['attempt']['scopes'])<=set(scopes.split()),
                      'GOOGLE_SCOPE_MISMATCH',409)
                check(registration.provider.profile(access).get('emailAddress')==draft['mailbox'],
                      'SETUP_GOOGLE_ACCOUNT_MISMATCH',409)
                tokens={**tokens,'access_token':access,'expires_in':expires,
                    'refresh_token':renewed.get('refresh_token') or tokens['refresh_token'],
                    '_verified_expires_at':int(self.installation.clock())+expires}
            registration.commit_verified(draft['attempt'],tokens,draft['mailbox'])
            state=self.state()
            google=state['choices'].get('google')
        check(google and google.get('client_ref'),'SETUP_GMAIL_NOT_REGISTERED',409)
        if v1:
            try:self.runtime.legacy.apply(receive_start=body['legacy_receive'])
            except ProductConfigError as error:raise ApiError(409,str(error)) from None
        verified=self.runtime.coordinator.checks.google(google,{})
        if not v1:self.runtime.coordinator.checks.migration({'mode':'new'},{})
        self.runtime.coordinator.checks.normal_ready(state)
        with self.installation.transaction() as (db, current):
            check(current['revision']==state['revision'] and current['mode']=='setup','SETUP_REVISION_CONFLICT',409)
            if not local_setup:self.runtime.local_login.enroll(body['password'])
            now=self.installation.clock()
            current['verified']['google']={**{k:v for k,v in verified.items() if k!='verified'},'checked_at':now}
            current['verified']['migration']={'checked_at':now}
            current['choices']['migration']={'mode':'existing' if v1 else 'new'}
            current.pop('lan_draft',None)
            current.update(mode='normal',owner='local-owner',completed_at=now,revision=state['revision']+1,
                           password_hash=None,password_salt=None)
            db.execute('DELETE FROM sessions')
        if prepared:
            (self.installation.vault.root/(prepared['ref']+'.json')).unlink(missing_ok=True)
        (self.installation.root/'initial-password.txt').unlink(missing_ok=True)
        return self.installation.public()
