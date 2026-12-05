"""Initial Web application and mandatory Pocket ID fence, within the API service.

Never mount the underlying Pocket backend on another public route/port. The
fence covers ALL Pocket traffic before owner enrollment, including direct API
requests. Existing external identity services are not proxied or changed.
"""
import ipaddress
import json
import logging
import sqlite3
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import unquote, urlsplit

from phase3.errors import ApiError, check
from phase3.api import unique_json
from phase3.first_setup_checks import runtime_permit

ASSETS=Path(__file__).with_name('first_setup_web')
LOG=logging.getLogger(__name__)
SETUP_WEB_HOSTS=tuple(map(ipaddress.ip_network,('127.0.0.1/32','10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))


class FirstSetupApplication:
    def __init__(self, coordinator, *, lan_host, https_host=None, lan_networks=(),
                 normal=None, permit=lambda:False, pocket=None, owner_auth=None, settings_app=None,local_login=None,lan_setup=None,
                 local_login_networks=(), owner_login=None, public_normal_https=False):
        self.coordinator=coordinator; self.installation=coordinator.installation
        self.lan_host=lan_host; self.https_host=https_host
        self.networks=[ipaddress.ip_network(v) for v in lan_networks]
        check(self.networks and all(n.is_private or n.is_loopback for n in self.networks), 'SETUP_LAN_CONFIGURATION')
        self.normal=normal; self.permit=permit; self.pocket=pocket; self.owner_auth=owner_auth
        self.settings_app=settings_app
        self.local_login=local_login
        self.lan_setup=lan_setup
        self.local_login_networks=local_login_networks
        self.owner_login=owner_login
        self.public_normal_https=public_normal_https

    def uses_local_setup_login(self, env, state, secure):
        if not state.get('setup_local_login') or self.local_login is None:
            return False
        if not secure:
            return True
        peer=ipaddress.ip_address(env['REMOTE_ADDR'])
        networks=self.local_login_networks or (
            ipaddress.ip_network('127.0.0.0/8'), ipaddress.ip_network('::1/128'))
        return (state.get('setup_access')=='https' and 'https' in state['verified'] and
                state['owner'] is None and state.get('owner_attempt') is None and
                any(peer in network for network in networks) and not self.local_login.requires_initial_change())

    def context(self, env):
        # A reverse proxy must use the existing trusted-proxy server wrapper.
        # Never trust X-Forwarded-* headers in this application.
        secure=env.get('wsgi.url_scheme')=='https'
        host=env.get('HTTP_HOST')
        check(host==(self.https_host if secure else self.lan_host), 'SETUP_HOST_REJECTED',403)
        address=ipaddress.ip_address(env.get('REMOTE_ADDR',''))
        normal=self.installation.snapshot()['mode']=='normal'
        path=env.get('PATH_INFO','')
        setup_path=path.startswith(('/setup','/v1/setup','/api/signup/setup','/signup/setup'))
        check((self.public_normal_https and secure and normal and not setup_path) or any(address in n for n in self.networks),
              'SETUP_LAN_ONLY',403)
        origin=('https://' if secure else 'http://')+host
        extension_origin_for=getattr(self.normal,'extension_origin_for',None)
        allowed_extension=extension_origin_for(env) if extension_origin_for else getattr(self.normal,'extension_origin',None)
        extension=(secure and normal and path.startswith('/v1/')
                   and not path.startswith(('/v1/manage/','/v1/setup/','/v1/local/')) and
                   allowed_extension is not None and env.get('HTTP_ORIGIN')==allowed_extension)
        check(env.get('HTTP_ORIGIN') in (None,origin) or extension,'SETUP_ORIGIN_REJECTED',403)
        raw=env.get('RAW_URI',env.get('REQUEST_URI',path)).split('?',1)[0]
        check(path.startswith('/') and unquote(raw)==raw and unquote(path)==path
              and '\\' not in path and '//' not in path and all(x not in ('.','..') for x in path.split('/')),
              'SETUP_PATH_REJECTED',403)
        return secure,origin,path

    def session(self,env,secure):
        cookies=SimpleCookie();cookies.load(env.get('HTTP_COOKIE',''))
        name='__Host-gsb_setup' if secure else 'gsb_setup_lan'
        token=cookies[name].value if name in cookies else ''
        self.installation.authenticate(token,secure=secure)

    @staticmethod
    def cookie(token,secure):
        return ('__Host-gsb_setup' if secure else 'gsb_setup_lan')+'='+token+'; Path=/; HttpOnly; SameSite='+('Lax' if secure else 'Strict')+'; Max-Age=28800'+('; Secure' if secure else '')

    def __call__(self,env,start_response):
        headers=[('Cache-Control','no-store'),('Content-Type','application/json; charset=utf-8'),
                 ('Referrer-Policy','no-referrer'),('X-Content-Type-Options','nosniff'),('X-Frame-Options','DENY'),
                 ('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")]
        try:
            secure,origin,path=self.context(env)
            state=self.installation.snapshot();method=env.get('REQUEST_METHOD')
            # A completed installation never reopens setup when normal auth or
            # the host fence fails. Missing state is an error, not a reset.
            if state['mode']=='normal':
                check(not path.startswith(('/setup','/v1/setup')), 'SETUP_CLOSED',403)
                check(path.rstrip('/') not in ('/api/signup/setup','/signup/setup'),
                      'SETUP_OWNER_ALREADY_REGISTERED',403)
                check(runtime_permit(self.installation,self.permit) and self.normal is not None,
                      'SETUP_NORMAL_START_NOT_READY',503)
                return self.normal(env,start_response)
            if method=='GET' and (path=='/setup' or not secure and path=='/'):
                start_response('303 See Other',headers+[('Location','/setup/'),('Content-Length','0')])
                return [b'']
            if method=='GET' and path in ('/setup/','/setup/app.js','/setup/style.css'):
                name,mime={'/setup/':('index.html','text/html; charset=utf-8'),
                    '/setup/app.js':('app.js','application/javascript; charset=utf-8'),
                    '/setup/style.css':('style.css','text/css; charset=utf-8')}[path]
                raw=(ASSETS/name).read_bytes()
                headers=[(k,v) for k,v in headers if k!='Content-Type']+[('Content-Type',mime)]
                start_response('200 OK',headers+[('Content-Length',str(len(raw)))]);return [raw]
            if self.settings_app is not None and (path.startswith(('/manage/','/v1/manage/')) or path=='/oauth/google/callback'):
                check(secure and state['owner'] and 'pocket' in state['verified'],'SETUP_IDENTITY_REQUIRED',403)
                self.session(env,secure)
                check(path!='/v1/manage/send-control' or method=='GET','SETUP_MAIL_DISABLED',403)
                return self.settings_app(env,start_response)
            if not path.startswith('/v1/setup/'):
                # All non-Bridge Pocket paths go through this same guard.
                # Sending and management APIs are never forwarded to Pocket.
                check(not path.startswith(('/v1/','/oauth/','/auth/')), 'SETUP_MAIL_DISABLED',403)
                check(secure and 'https' in state['verified'],'SETUP_HTTPS_NOT_VERIFIED',403)
                check(state['choices'].get('pocket',{}).get('mode')=='new' and self.pocket,
                      'SETUP_POCKET_NOT_CONNECTED',503)
                if path.rstrip('/') in ('/api/signup/setup','/signup/setup','/setup'):
                    check(state['owner'] is None,'SETUP_OWNER_ALREADY_REGISTERED',403)
                if state['owner'] is None:
                    self.session(env,secure)
                # After enrollment, Pocket's own login/passkey session can
                # authenticate the same owner for setup resumption. Requiring
                # an expired bootstrap session here would create a deadlock.
                if method not in ('GET','HEAD'):
                    check(env.get('HTTP_ORIGIN')==origin,'SETUP_ORIGIN_REJECTED',403)
                if path.rstrip('/')=='/api/signup/setup' and method=='POST':
                    self.coordinator.begin_owner_registration()
                    reply={}
                    def capture(status, upstream_headers, exc_info=None):
                        reply.update(status=status,headers=upstream_headers)
                    iterator=self.pocket(env,capture)
                    try: response=b''.join(iterator)
                    finally:
                        if hasattr(iterator,'close'):iterator.close()
                    # Do not replay an uncertain POST, even after restart.
                    check(reply.get('status','').startswith('2'),'SETUP_OWNER_REGISTRATION_REVIEW_REQUIRED',409)
                    self.coordinator.confirm_initial_owner(env,dict(reply,body=response))
                    start_response(reply['status'],reply['headers']);return [response]
                return self.pocket(env,start_response)
            check(not env.get('QUERY_STRING'),'SETUP_QUERY_REJECTED')
            body=None
            if method=='POST':
                check(env.get('HTTP_ORIGIN')==origin,'SETUP_ORIGIN_REJECTED',403)
                check(env.get('CONTENT_TYPE')=='application/json' and not env.get('HTTP_TRANSFER_ENCODING')
                      and not env.get('HTTP_CONTENT_ENCODING'),'SETUP_JSON_REQUIRED',415)
                length=env.get('CONTENT_LENGTH','')
                check(length.isdecimal() and 0<int(length)<=65536,'SETUP_BODY_INVALID')
                raw=env['wsgi.input'].read(int(length));check(len(raw)==int(length),'SETUP_BODY_INVALID')
                body=json.loads(raw,object_pairs_hook=unique_json,
                                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            local_setup=self.uses_local_setup_login(env,state,secure)
            if path=='/v1/setup/login-method' and method=='GET':
                result={'local':bool(local_setup)}
                if local_setup:
                    result.update(username=self.local_login.username,initial=self.local_login.requires_initial_change())
                elif secure and state['owner'] and self.owner_auth:
                    result['pocket']=True
            elif path=='/v1/setup/login' and method=='POST':
                if local_setup:
                    from phase3.local_management import local_request
                    check(secure or local_request(env),'LOCAL_LAN_ONLY',403)
                    check(state['owner'] is None and state.get('owner_attempt') is None,
                          'SETUP_INITIAL_LOGIN_CLOSED',403)
                    check(isinstance(body,dict) and set(body) in (
                        {'username','password'},{'username','password','new_password'}),'SETUP_REQUEST_INVALID')
                    login=self.local_login.login(body['password'],username=body['username'],
                        expected_username=self.local_login.default_username,new_password=body.get('new_password'))
                    if isinstance(login,dict):token=None;result=login
                    else:token=self.installation.resume_local(secure=secure);result={'authenticated':True}
                else:
                    check(isinstance(body,dict) and set(body)=={'password'},'SETUP_REQUEST_INVALID')
                    token=self.installation.login(body['password'],secure=secure)
                    result={'authenticated':True}
                if token:headers.append(('Set-Cookie',self.cookie(token,secure)))
            elif path=='/v1/setup/resume' and method=='POST':
                check(secure and body=={} and self.owner_auth,'SETUP_OWNER_AUTH_REQUIRED',403)
                try:
                    principal=self.owner_auth(env)
                except ApiError as error:
                    bundled=state['owner'] and state['choices'].get('pocket',{}).get('mode')=='new'
                    if not bundled or error.code!='SETUP_OWNER_AUTH_REQUIRED':raise
                    if self.owner_login and 'pocket' in state['verified']:
                        result,login_headers=self.owner_login(env)
                        headers.extend(login_headers)
                    else:result={'login_required':True}
                else:
                    token=self.installation.resume_owner(principal.subject)
                    headers.append(('Set-Cookie',self.cookie(token,True)));result={'authenticated':True}
            elif path=='/v1/setup/resume-url' and method=='GET':
                verified=state['verified'].get('https')
                result={'url':state['choices']['https']['origin']+'/setup/' if state['owner'] and verified else None}
            else:
                self.session(env,secure)
                if path=='/v1/setup/password' and method=='POST':
                    check(self.local_login is not None and isinstance(body,dict) and set(body)=={'current','new'},'SETUP_REQUEST_INVALID')
                    result=self.local_login.change(body['current'],body['new'])
                    raw=json.dumps(result).encode();start_response('200 OK',headers+[('Content-Length',str(len(raw)))]);return [raw]
                if path=='/v1/setup/status' and method=='GET': result=self.installation.public()
                elif path=='/v1/setup/flow' and method=='POST':
                    result=self.lan_setup.select_flow(body,self.coordinator) if self.lan_setup else self.coordinator.select_flow(body)
                elif path.startswith('/v1/setup/lan/') and self.lan_setup:
                    from phase3.local_management import local_request
                    check(not secure and local_request(env),'LOCAL_LAN_ONLY',403)
                    operation=path.removeprefix('/v1/setup/lan/')
                    if operation.startswith('web-'):
                        host=ipaddress.ip_address(urlsplit(origin).hostname)
                        check(any(host in network for network in SETUP_WEB_HOSTS),'LOCAL_LAN_ONLY',403)
                    if operation=='access' and method=='POST':result=self.lan_setup.select_access(body)
                    elif operation=='v1-token' and method=='POST':result=self.lan_setup.load_v1_token(body,env)
                    elif operation=='start' and method=='POST':
                        result,cookie=self.lan_setup.start(body,env)
                        headers.append(('Set-Cookie',cookie))
                    elif operation=='pending' and method=='GET':result=self.lan_setup.pending(env)
                    elif operation=='callback' and method=='POST':result=self.lan_setup.callback(body,env)
                    elif operation=='confirm' and method=='POST':result=self.lan_setup.confirm(body,env)
                    elif operation=='web-client' and method=='POST':result=self.lan_setup.save_web_client(body)
                    elif operation=='web-start' and method=='POST':
                        result,cookie=self.lan_setup.start_web(body,env)
                        headers.append(('Set-Cookie',cookie))
                    elif operation=='web-callback' and method=='POST':result=self.lan_setup.callback_web(body,env)
                    elif operation=='finish' and method=='POST':result=self.lan_setup.finish(body)
                    else:raise ApiError(404,'NOT_FOUND')
                elif path=='/v1/setup/choice' and method=='POST':
                    check(isinstance(body,dict),'SETUP_REQUEST_INVALID')
                    check(secure or body.get('section')=='https','SETUP_HTTPS_REQUIRED',403)
                    if 'duckdns_token' in body:
                        from phase3.local_management import local_request
                        check(secure or local_request(env),'LOCAL_LAN_ONLY',403)
                        check(body.get('section')=='https' and body.get('mode')=='new' and
                              isinstance(body.get('value'),dict) and body['value'].get('certificate')=='public_duckdns' and
                              isinstance(body['duckdns_token'],str),'SETUP_REQUEST_INVALID')
                        token=body.pop('duckdns_token')
                        result=self.coordinator.choose(body,duckdns_token=token)
                    else:
                        result=self.coordinator.choose(body)
                elif path=='/v1/setup/verify' and method=='POST':
                    check(isinstance(body,dict) and set(body)=={'section','revision'},'SETUP_REQUEST_INVALID')
                    check(secure or body['section']=='https','SETUP_HTTPS_REQUIRED',403)
                    result=self.coordinator.verify(body['section'],body['revision'])
                elif path=='/v1/setup/google-client' and method=='POST':
                    check(secure,'SETUP_HTTPS_REQUIRED',403);result=self.coordinator.google_client(body)
                elif path=='/v1/setup/v1-token' and method=='GET':
                    check(secure,'SETUP_HTTPS_REQUIRED',403);result=self.coordinator.v1_token_pending(env)
                elif path in ('/v1/setup/v1-token','/v1/setup/v1-token/confirm') and method=='POST':
                    check(secure,'SETUP_HTTPS_REQUIRED',403)
                    result=self.coordinator.v1_token(body,env,confirm=path.endswith('/confirm'))
                elif path=='/v1/setup/finish' and method=='POST':
                    check(secure and isinstance(body,dict) and set(body)=={'revision'},'SETUP_REQUEST_INVALID')
                    result=self.coordinator.finish(body['revision'])
                else: raise ApiError(404,'NOT_FOUND')
            if self.lan_setup and 'setup_access' in result:
                from phase3.first_setup import extension_google_callback
                result.update(lan_extension_id=self.lan_setup.extension_id,
                              lan_web_callback=extension_google_callback(self.lan_setup.extension_id))
            raw=json.dumps(result,ensure_ascii=True).encode();status='200 OK'
        except ApiError as exc:
            status=str(exc.status)+' Error';raw=json.dumps({'error':exc.code}).encode()
        except sqlite3.Error as exc:
            LOG.warning('GMB_SETUP_STATE_UNAVAILABLE %s', getattr(exc,'sqlite_errorname',type(exc).__name__))
            status='503 Service Unavailable';raw=b'{"error":"SETUP_STATE_UNAVAILABLE"}'
        except Exception as exc:
            LOG.warning('GMB_SETUP_REQUEST_FAILED %s', type(exc).__name__)
            status='400 Error';raw=b'{"error":"SETUP_REQUEST_INVALID"}'
        start_response(status,headers+[('Content-Length',str(len(raw)))]);return [raw]
