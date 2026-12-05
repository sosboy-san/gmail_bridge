"""Server-side Pocket ID code/PKCE login; tokens never enter browser APIs.

Opt-in, single-process sessions/attempts. Network is explicitly enabled by the
composition root, never by an HTTP request or by importing this module.
"""
import base64
import hashlib
from http.cookies import SimpleCookie
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request, build_opener, ProxyHandler

from google.auth import jwt
from phase3.errors import ApiError, check
from phase3.oidc import https_url, strict_json
from phase3.gmail_registration import NoRedirect

CALLBACK = '/auth/manage/callback'
SCOPES = 'openid offline_access bridge.manage'


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def claims(token):
    check(isinstance(token,str) and 0 < len(token) <= 16384, 'MANAGEMENT_TOKEN_INVALID', 401)
    pieces=token.split('.')
    check(len(pieces)==3, 'MANAGEMENT_TOKEN_INVALID', 401)
    return [strict_json(base64.urlsafe_b64decode(p+'='*(-len(p)%4))) for p in pieces[:2]]


class PocketProvider:
    demo = False
    def __init__(self, issuer, client_id, client_secret, *, allow_network=False):
        self.issuer=https_url(issuer).rstrip('/')
        check(isinstance(client_id,str) and 0<len(client_id)<=256 and isinstance(client_secret,str)
              and 0<len(client_secret)<=4096, 'MANAGEMENT_CLIENT_CONFIGURATION')
        self.client_id,self._secret,self.enabled=client_id,client_secret,allow_network

    def authorization_url(self, state, challenge, nonce, redirect, audience):
        check(self.enabled, 'MANAGEMENT_LOGIN_NOT_CONFIGURED',503)
        return self.issuer+'/authorize?'+urlencode(dict(response_type='code',client_id=self.client_id,
            redirect_uri=redirect,scope=SCOPES,state=state,nonce=nonce,resource=audience,
            code_challenge=challenge,code_challenge_method='S256'))

    def _post(self, fields):
        check(self.enabled, 'MANAGEMENT_LOGIN_NOT_CONFIGURED',503)
        try:
            data=urlencode(dict(fields,client_id=self.client_id,client_secret=self._secret)).encode()
            request=Request(self.issuer+'/api/oidc/token',data=data,
                            headers={'Content-Type':'application/x-www-form-urlencoded'})
            with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=15) as response:
                check(response.status==200, 'MANAGEMENT_PROVIDER_FAILED',401)
                raw=response.read(65537)
            check(len(raw)<=65536,'MANAGEMENT_PROVIDER_FAILED',401)
            result=strict_json(raw)
            check(isinstance(result,dict),'MANAGEMENT_PROVIDER_FAILED',401)
            return result
        except Exception:
            raise ApiError(401,'MANAGEMENT_PROVIDER_FAILED') from None

    def exchange(self,code,verifier,redirect):
        return self._post(dict(grant_type='authorization_code',code=code,code_verifier=verifier,redirect_uri=redirect))

    def refresh(self,token):
        return self._post(dict(grant_type='refresh_token',refresh_token=token))


class ManagementLogin:
    def __init__(self, provider, authenticator, redirect_uri, *, clock=time.time, session_seconds=86400):
        check(authenticator.required_scope=='bridge.manage' and
              authenticator.issuer==provider.issuer and authenticator.clients==frozenset([provider.client_id]),
              'MANAGEMENT_AUTH_CONFIGURATION')
        parts=urlsplit(redirect_uri)
        local=provider.demo and parts.scheme=='http' and parts.hostname=='127.0.0.1'
        check((local or parts.scheme=='https') and parts.path==CALLBACK and bool(parts.netloc)
              and not parts.username and not parts.password and not parts.query and not parts.fragment,
              'MANAGEMENT_CALLBACK_CONFIGURATION')
        check(type(session_seconds) is int and 300<=session_seconds<=2592000,'MANAGEMENT_SESSION_CONFIGURATION')
        self.provider,self.auth,self.redirect,self.clock=provider,authenticator,redirect_uri,clock
        self.origin=parts.scheme+'://'+parts.netloc
        self.session_seconds=session_seconds
        self.prefix='gsb_demo_' if local else '__Host-gsb_'
        self.attempts,self.sessions={},{}
        self.lock=threading.RLock()

    def cookie(self,name,value,age):
        return self.prefix+name+'='+value+'; Path=/; HttpOnly; SameSite=Lax; Max-Age='+str(age)+('' if self.provider.demo else '; Secure')

    def cookie_value(self,env,name):
        jar=SimpleCookie();jar.load(env.get('HTTP_COOKIE',''))
        value=jar.get(self.prefix+name)
        return value.value if value else ''

    def same_origin(self,env):
        check(env.get('HTTP_ORIGIN')==self.origin and env.get('HTTP_SEC_FETCH_SITE') not in ('cross-site','same-site'),
              'MANAGEMENT_CSRF_REJECTED',403)

    def start(self,env):
        self.same_origin(env)
        state,browser,verifier,nonce=(secrets.token_urlsafe(32) for _ in range(4))
        target=self.provider.authorization_url(state,b64(hashlib.sha256(verifier.encode()).digest()),nonce,self.redirect,self.auth.audience)
        with self.lock:
            self.attempts={s:a for s,a in self.attempts.items() if a['deadline']>self.clock()}
            check(len(self.attempts)<64,'MANAGEMENT_LOGIN_LIMIT',429)
            self.attempts[state]=dict(browser=browser,verifier=verifier,nonce=nonce,deadline=self.clock()+600)
        return {'authorization_url':target,'demo':self.provider.demo},[('Set-Cookie',self.cookie('login',browser,600))]

    def verify_id(self,token,nonce=None,access=None):
        try:
            header,_=claims(token)
            check(header.get('alg')=='RS256' and header.get('typ','JWT')=='JWT'
                  and not set(header)&{'jku','x5u','crit','jwk'},'MANAGEMENT_ID_INVALID',401)
            keys=self.auth.cache.keys()
            check(header.get('kid') in keys,'MANAGEMENT_ID_INVALID',401)
            data=jwt.decode(token,certs=keys)
            aud=data.get('aud')
            check(aud==self.provider.client_id or aud==[self.provider.client_id]
                  or (isinstance(aud,list) and 1<len(aud)<=16
                      and all(isinstance(a,str) and 0<len(a)<=512 for a in aud)
                      and self.provider.client_id in aud and data.get('azp')==self.provider.client_id),
                  'MANAGEMENT_ID_AUDIENCE_INVALID',401)
            if 'azp' in data:check(data['azp']==self.provider.client_id,'MANAGEMENT_ID_INVALID',401)
            now=int(self.clock())
            check(data.get('iss')==self.auth.issuer and data.get('sub')==self.auth.subject and
                  type(data.get('iat')) is int and type(data.get('exp')) is int and
                  data['iat']<=now<data['exp'] and 0<data['exp']-data['iat']<=3600,
                  'MANAGEMENT_ID_INVALID',401)
            if nonce is not None:check(data.get('nonce')==nonce,'MANAGEMENT_ID_INVALID',401)
            if 'at_hash' in data:check(access is not None and secrets.compare_digest(data['at_hash'],b64(hashlib.sha256(access.encode()).digest()[:16])), 'MANAGEMENT_ID_INVALID',401)
        except Exception:
            raise ApiError(401,'MANAGEMENT_ID_INVALID') from None

    def validate(self,tokens,nonce=None,old_refresh=None):
        check(isinstance(tokens,dict) and tokens.get('token_type','').lower()=='bearer', 'MANAGEMENT_TOKEN_INVALID',401)
        access=tokens.get('access_token')
        principal=self.auth.authenticate(access)  # Existing verified issuer/aud/sub/client/scope/time policy.
        _,data=claims(access)
        if nonce is not None or 'id_token' in tokens:self.verify_id(tokens.get('id_token'),nonce,access)
        refresh=tokens.get('refresh_token',old_refresh)
        check(isinstance(refresh,str) and 0<len(refresh)<=16384 and all(32<ord(c)<127 for c in refresh),
              'MANAGEMENT_REFRESH_REQUIRED',401)
        return dict(access=access,refresh=refresh,expires=data['exp'],principal=principal)

    def finish(self,env):
        query=env.get('QUERY_STRING','')
        check(len(query)<=16384,'MANAGEMENT_CALLBACK_INVALID')
        try: params=parse_qs(query,keep_blank_values=True,strict_parsing=True,max_num_fields=5)
        except ValueError: raise ApiError(400,'MANAGEMENT_CALLBACK_INVALID') from None
        check(set(params)<={'state','code','error','iss','scope'} and 'state' in params and
              all(len(v)==1 for v in params.values()),'MANAGEMENT_CALLBACK_INVALID')
        # Pocket ID also returns granted scope in its authorization response.
        # This is informational only: signed access-token claims remain authoritative.
        check('scope' not in params or len(params['scope'][0])<=2048,
              'MANAGEMENT_CALLBACK_INVALID')
        with self.lock:
            attempt=self.attempts.get(params['state'][0])
            check(attempt and secrets.compare_digest(attempt['browser'],self.cookie_value(env,'login')),
                  'MANAGEMENT_LOGIN_MISMATCH',401)
            del self.attempts[params['state'][0]]
        check(attempt['deadline']>self.clock(),'MANAGEMENT_LOGIN_EXPIRED',401)
        check('error' not in params and 0<len(params.get('code',[''])[0])<=8192 and
              params.get('iss',[self.auth.issuer])[0]==self.auth.issuer,'MANAGEMENT_LOGIN_NOT_COMPLETED',401)
        candidate=self.validate(self.provider.exchange(params['code'][0],attempt['verifier'],self.redirect),attempt['nonce'])
        with self.lock:
            now=self.clock()
            self.sessions={k:s for k,s in self.sessions.items() if s['deadline']>now}
            check(len(self.sessions)<128,'MANAGEMENT_SESSION_LIMIT',429)
            old=self.cookie_value(env,'session')
            self.sessions.pop(old,None)
            sid=secrets.token_urlsafe(32)
            self.sessions[sid]=dict(candidate,deadline=now+self.session_seconds,refreshes=0,refresh_failed=False)
        return [('Set-Cookie',self.cookie('session',sid,self.session_seconds)),('Set-Cookie',self.cookie('login','',0))]

    def authenticate_request(self,env):
        if env.get('REQUEST_METHOD')=='POST':self.same_origin(env)
        with self.lock:
            sid=self.cookie_value(env,'session');session=self.sessions.get(sid)
            check(session is not None and session['deadline']>self.clock(),'MANAGEMENT_LOGIN_REQUIRED',401)
            if session['expires']<=self.clock()+30:
                check(not session['refresh_failed'],'MANAGEMENT_RELOGIN_REQUIRED',401)
                try:
                    updated=self.validate(self.provider.refresh(session['refresh']),old_refresh=session['refresh'])
                    check(updated['principal']==session['principal'],'MANAGEMENT_REFRESH_IDENTITY_CHANGED',401)
                    check(updated['expires']>self.clock()+30,'MANAGEMENT_TOKEN_INVALID',401)
                except Exception:
                    session['refresh_failed']=True  # Preserve old values; no uncertain refresh replay.
                    raise ApiError(401,'MANAGEMENT_RELOGIN_REQUIRED') from None
                session.update(updated);session['refreshes']+=1
            return self.auth.authenticate(session['access'])

    def status(self,env):
        try:self.authenticate_request(env)
        except ApiError as error:
            if error.status!=401:raise
            return {'available':bool(getattr(self.provider,'enabled',True)),'authenticated':False,'demo':self.provider.demo}
        with self.lock:
            session=self.sessions[self.cookie_value(env,'session')]
            return {'available':True,'authenticated':True,'demo':self.provider.demo,'automatic_refresh':True,'refresh_count':session['refreshes']}

    def logout(self,env):
        self.same_origin(env)
        with self.lock:self.sessions.pop(self.cookie_value(env,'session'),None)
        return {'authenticated':False},[('Set-Cookie',self.cookie('session','',0))]
