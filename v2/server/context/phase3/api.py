"""Small WSGI API; offline callable by default, no server or OAuth flow here."""

import json
import re
import sqlite3
from contextlib import nullcontext

from phase3.errors import ApiError, check
from phase3.product_config import ProductConfigError

from phase2.send_limits import REQUEST_BYTES as MAX_BODY


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, "JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def chromium_extension_origin(env):
    """Extension requests can use bearer tokens, never web session cookies."""
    origin = env.get('HTTP_ORIGIN', '')
    if not env.get('HTTP_COOKIE') and isinstance(origin, str) and re.fullmatch(r'chrome-extension://[a-p]{32}', origin):
        return origin
    return None


class Api:
    def __init__(self, service, authenticator, *, host, origins, allow_local_http=False, trusted_local_http=False, admin=None, management=None, connection_only=False, read_rate=None, write_rate=None, eml_attempt_rate=None, timing=nullcontext):
        self.service, self.auth = service, authenticator
        self.host, self.origins, self.local_http = host, frozenset(origins), allow_local_http
        self.admin = admin
        self.trusted_local_http = trusted_local_http
        self.connection_only = connection_only
        self.management = management
        self.read_rate = read_rate
        self.write_rate = write_rate
        self.eml_attempt_rate = eml_attempt_rate
        self.timing = timing
        check(bool(host) and bool(origins) and "*" not in origins, "API_CONFIGURATION")

    def __call__(self, env, start_response):
        headers = [("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store"),
                   ("X-Content-Type-Options", "nosniff"), ("Vary", "Origin"), ('Referrer-Policy','no-referrer')]
        try:
            check(env.get("HTTP_HOST") == self.host, "HOST_REJECTED", 403)
            secure = env.get("wsgi.url_scheme") == "https"
            loopback = self.local_http and env.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
            check(secure or loopback or self.trusted_local_http and env.get('wsgi.url_scheme')=='http', "HTTPS_REQUIRED", 403)
            origin = env.get("HTTP_ORIGIN")
            check(origin is None or origin in self.origins, "ORIGIN_REJECTED", 403)
            if origin:
                headers.append(("Access-Control-Allow-Origin", origin))
            method = env.get("REQUEST_METHOD")
            path = env.get('PATH_INFO', '')
            if self.connection_only:
                check(path in ('/v1/connection','/v1/capabilities'), 'NOT_FOUND',404)
                check(method in ('GET','OPTIONS'), 'METHOD_REJECTED',405)
            registration = getattr(self.management, 'gmail_registration', None)
            login = getattr(self.management, 'web_login', None)
            if login is not None and path == '/auth/manage/callback' and method == 'GET':
                cookies = login.finish(env)
                target='/manage/#maintenance' if env.get('gmb.https_candidate') else '/manage/'
                start_response('303 See Other', headers+cookies+[('Location',target),('Referrer-Policy','no-referrer'),('Content-Length','0')])
                return [b'']
            if path == '/oauth/google/callback' and method == 'GET' and self.management is not None:
                owner = login.authenticate_request(env) if login is not None else None
                registration = self.management.get_registration(for_callback=True)
                check(registration is not None,'GOOGLE_OAUTH_NOT_CONFIGURED',503)
                outcome=registration.finish(env.get('QUERY_STRING',''), env.get('HTTP_COOKIE',''), owner)
                if not outcome.get('confirmation_required'):self.management.connect_registration = None
                if not outcome.get('confirmation_required') and self.management.registration_factory is not None:
                    self.management.gmail_registration = None
                headers.extend([('Location','/manage/#gmail'), ('Referrer-Policy','no-referrer'),
                    ('Set-Cookie',registration.cookie_name+'=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0'+('' if registration.provider.demo else '; Secure')),
                    ('Content-Length','0')])
                start_response('303 See Other', headers)
                return [b'']
            check(not env.get("QUERY_STRING"), "QUERY_NOT_ALLOWED")
            if path in {'/v1/manage/session','/v1/manage/session/login','/v1/manage/session/logout'}:
                check(self.management is not None, 'NOT_FOUND',404)
                if path == '/v1/manage/session' and method == 'GET':
                    result = login.status(env) if login is not None else {'available':False,'authenticated':False}
                else:
                    check(login is not None, 'MANAGEMENT_LOGIN_NOT_CONFIGURED',503)
                    check(method=='POST' and path.endswith(('/login','/logout')),'METHOD_REJECTED',405)
                    login.same_origin(env)
                    check(env.get('CONTENT_TYPE')=='application/json' and env.get('CONTENT_LENGTH')=='2'
                          and not env.get('HTTP_TRANSFER_ENCODING') and not env.get('HTTP_CONTENT_ENCODING')
                          and env['wsgi.input'].read(2)==b'{}','MANAGEMENT_LOGIN_REQUEST_INVALID')
                    result,cookies = login.start(env) if path.endswith('/login') else login.logout(env)
                    headers.extend(cookies)
                raw=json.dumps(result,separators=(',',':')).encode()
                start_response('200 OK',headers+[('Content-Length',str(len(raw)))])
                return [raw]
            if self.management is not None and method == 'GET':
                asset = self.management.asset(path)
                if asset is not None:
                    raw, mime = asset
                    headers = [(k, v) for k, v in headers if k != 'Content-Type']
                    headers.extend([('Content-Type', mime), ('Content-Length', str(len(raw))),
                        ('Referrer-Policy', 'no-referrer'), ('X-Frame-Options', 'DENY'),
                        ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")])
                    start_response('200 OK', headers)
                    return [raw]
            if method == "OPTIONS":
                check(origin in self.origins, "ORIGIN_REJECTED", 403)
                methods = ("GET",) if self.connection_only else ("GET", "POST")
                check(env.get("HTTP_ACCESS_CONTROL_REQUEST_METHOD") in methods, "METHOD_REJECTED", 405)
                requested = {x.strip().lower() for x in env.get("HTTP_ACCESS_CONTROL_REQUEST_HEADERS", "").split(",") if x.strip()}
                check(requested <= {"authorization", "content-type"}, "HEADERS_REJECTED", 403)
                headers.extend([("Access-Control-Allow-Methods", ", ".join((*methods, "OPTIONS"))),
                                ("Access-Control-Allow-Headers", "Authorization, Content-Type")])
                status, result = 204, None
            else:
                authorization = env.get("HTTP_AUTHORIZATION", "")
                managing = self.management is not None and path.startswith('/v1/manage/')
                connection_metadata=path=='/v1/connection' or self.connection_only
                use_cookie = managing and login is not None and not authorization
                check(use_cookie or bool(re.fullmatch(r"Bearer [A-Za-z0-9._~-]{1,8192}", authorization)), "UNAUTHORIZED", 401)
                # No send-token fallback and no Inbox access for management.
                if managing:
                    principal = login.authenticate_request(env) if use_cookie else self.management.authenticate(authorization[7:])
                else:
                    with self.timing('api_auth'):
                        principal = self.auth.authenticate(authorization[7:])
                    maintenance=getattr(self.management,'maintenance',None)
                    clients=getattr(maintenance,'extension_clients',None)
                    if clients and not env.get('gmb.local_extension'):
                        check(clients.request_allowed(principal.session_tag,connection_only=path=='/v1/connection'),
                              'EXTENSION_CLIENT_TEST_ONLY',403)
                    if not connection_metadata:self.service.inbox.require_session(principal.session_tag)
                check(method in {"GET", "POST"}, "METHOD_REJECTED", 405)
                if connection_metadata:check(method=='GET','METHOD_REJECTED',405)
                eml = method == 'POST' and not managing and re.fullmatch(r'/v1/operations/[0-9a-f]{32}/send-eml',path)
                if not managing and not connection_metadata:
                    with self.timing('api_quota'):
                        if eml:
                            if self.eml_attempt_rate is not None:self.eml_attempt_rate(principal.session_tag)
                        elif method == 'GET' and self.read_rate is not None:
                            self.read_rate(principal.session_tag)
                        elif method == 'POST' and self.write_rate is not None:
                            self.write_rate(self.service.inbox, principal.session_tag)
                        else:
                            self.service.inbox.rate(principal.session_tag, "read" if method == "GET" else "write", 120 if method == "GET" else 30)
                request_limit = MAX_BODY if managing else min(MAX_BODY, env.get('gmb.request_limit', MAX_BODY))
                body = None
                if method == "POST":
                    content_type = env.get('CONTENT_TYPE','').lower()
                    check(content_type == 'application/octet-stream' if eml else content_type in
                          {'application/json','application/json; charset=utf-8'}, 'CONTENT_TYPE_REJECTED' if eml else 'JSON_REQUIRED', 415)
                    length = env.get("CONTENT_LENGTH", "")
                    check(bool(re.fullmatch(r"[0-9]{1,9}", length)), "LENGTH_REQUIRED", 411)
                    check(int(length) <= request_limit, "REQUEST_TOO_LARGE", 413)
                    check(not env.get("HTTP_TRANSFER_ENCODING") and not env.get("HTTP_CONTENT_ENCODING"), "ENCODING_REJECTED")
                    with (self.timing('api_eml_body') if eml else nullcontext()):
                        raw = env["wsgi.input"].read(int(length))
                    check(len(raw) == int(length), "TRUNCATED_BODY")
                    if eml:
                        body = raw
                    else:
                        try:
                            body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json,
                                parse_constant=lambda value: (_ for _ in ()).throw(ApiError(400, "JSON_INVALID")))
                        except (ValueError, UnicodeError):
                            raise ApiError(400, "JSON_INVALID") from None
                if managing:
                    check(not origin or origin == 'https://' + self.host or loopback,
                          'MANAGEMENT_ORIGIN_REJECTED', 403)
                    if path=='/v1/manage/maintenance/local-login':
                        from phase3.local_management import LocalLogin
                        check(secure and use_cookie and not isinstance(login,LocalLogin),
                              'LOCAL_LOGIN_REQUIRES_HTTPS_ADMIN',403)
                        login.same_origin(env)
                    if path=='/v1/manage/maintenance/extension-sessions' and method=='POST':
                        check(secure and use_cookie, 'EXTENSION_SESSION_ORIGIN',403)
                        login.same_origin(env)
                    if path=='/v1/manage/maintenance/access-settings' and method=='POST':
                        if isinstance(body, dict) and body.get('outside_https') is False:
                            check(env.get('gmb.lan_peer') is True,'ACCESS_SETTINGS_USE_LAN',409)
                    if path=='/v1/manage/maintenance/local-base-networks' and method=='POST':
                        from phase3.local_extension_login import local_networks, same_http_network
                        local=getattr(self.management.maintenance,'local_login',None)
                        check(local is not None and 'gmb.actual_peer' in env,'LOCAL_BASE_NETWORKS_UNAVAILABLE',409)
                        networks=local.parse_base_networks(body)
                        peer=env['gmb.actual_peer']
                        if not secure:
                            added=local_networks(','.join(local.additional_subnets()))
                            check(same_http_network({**env,'REMOTE_ADDR':peer},networks,added),
                                  'LOCAL_BASE_NETWORKS_DISCONNECT',409)
                        elif not local.access_settings()['outside_https']:
                            check(local.lan_peer(peer,networks),'LOCAL_BASE_NETWORKS_DISCONNECT',409)
                    if path == '/v1/manage/maintenance/https-change' and method == 'POST':
                        change = getattr(self.management.maintenance, 'https_change', None)
                        check(secure and use_cookie and change is not None, 'HTTPS_CHANGE_UNAVAILABLE', 409)
                        login.same_origin(env)
                        try:
                            status, result = 200, change.update(login.origin, body)
                        except BlockingIOError:
                            raise ApiError(409, 'HTTPS_CHANGE_BUSY') from None
                    elif path == '/v1/manage/google' and method == 'GET':
                        pending=self.management.connect_registration
                        verification=pending.pending_status(principal) if pending else None
                        registration = pending if verification else self.management.get_registration()
                        status, result = 200, registration.status() if registration else {'available':False,'accounts':{}}
                        result['verification']=verification
                    elif path == '/v1/manage/google/token-import' and method == 'POST':
                        check(self.management.google_clients is not None,'GOOGLE_CLIENT_NOT_CONFIGURED',503)
                        from phase3.google_token_import import import_token
                        registration,result=import_token(self.management.google_clients,body,principal,
                            self.management.require_gmail_switch_stopped,self.management.require_gmail_reauthorization_stopped)
                        self.management.connect_registration=registration
                        status=200
                    elif path in ('/v1/manage/google/confirm','/v1/manage/google/discard') and method == 'POST':
                        registration=self.management.connect_registration
                        check(registration is not None,'GOOGLE_CONFIRMATION_EXPIRED',409)
                        result=(registration.confirm_verified(body,principal) if path.endswith('/confirm')
                                else registration.discard_verified(body,principal))
                        self.management.connect_registration=None
                        if path.endswith('/confirm') and self.management.registration_factory is not None:
                            self.management.gmail_registration=None
                        status=200
                    elif path == '/v1/manage/google/helper' and method == 'GET':
                        check(self.management.google_clients is not None,'GOOGLE_CLIENT_NOT_CONFIGURED',503)
                        from phase3.google_desktop_helper import helper_download
                        status,result=200,helper_download(self.management.google_clients)
                    elif path == '/v1/manage/google/start' and method == 'POST':
                        registration = self.management.get_registration(for_connect=True)
                        check(registration is not None, 'GOOGLE_OAUTH_NOT_CONFIGURED', 503)
                        registration.switch_guard=self.management.require_gmail_switch_stopped
                        registration.reauthorization_guard=self.management.require_gmail_reauthorization_stopped
                        result, cookie = registration.start(body, principal)
                        headers.append(('Set-Cookie',cookie))
                        status = 200
                    else:
                        status, result = self.management.route(method, path, body)
                        if path=='/v1/manage/maintenance/execute' and status==200 and use_cookie and result.get('needs_setup'):
                            _, logout_headers = login.logout(env)
                            headers.extend(logout_headers)
                        if path in ('/v1/manage/maintenance/password','/v1/manage/maintenance/local-username') and status==200 and use_cookie and result.get('changed'):
                            from phase3.local_management import LocalLogin
                            if isinstance(login,LocalLogin):
                                headers.append(('Set-Cookie',login.cookie('',0)))
                else:
                    check(not (self.management is not None and path.startswith('/v1/admin/')),
                          'LEGACY_ADMIN_DISABLED', 403)
                    status, result = self.route(method, path, principal, body)
                    if path=='/v1/connection' and clients and result.get('applied') and not env.get('gmb.local_extension'):
                        clients.observe(principal.session_tag)
                    if path=='/v1/capabilities' and 'max_request_bytes' in result:
                        result={**result,'max_request_bytes':min(result['max_request_bytes'],request_limit)}
                        if self.management is not None:result['receiving_state']=self.receiving_state()
        except ApiError as exc:
            if env.get('PATH_INFO') == '/oauth/google/callback' and exc.code == 'GOOGLE_ACCOUNT_MISMATCH':
                raw = ('<!doctype html><html lang="ja"><meta charset="utf-8"><title>Gmailアカウントの確認</title>'
                       '<h1>選択したGmailアカウントが一致しません</h1>'
                       '<p>登録内容は変更していません。Gmail設定へ戻り、登録するアカウントを選び直してください。</p>'
                       '<a href="/manage/#gmail">Gmail設定へ戻る</a></html>').encode('utf-8')
                response_headers=[h for h in headers if h[0].lower()!='content-type']
                response_headers.extend([('Content-Type','text/html; charset=utf-8'),('Content-Length',str(len(raw))),
                    ('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")])
                start_response('400 Bad Request',response_headers)
                return [raw]
            status, result = exc.status, {"error": exc.code}
        except ProductConfigError as exc:
            code = str(exc)
            status, result = (409 if code.endswith('CONFLICT') else 400), {'error':code}
        except sqlite3.Error:
            status, result = 503, {"error": "SETTINGS_UNAVAILABLE" if self.management is not None and env.get('PATH_INFO', '').startswith('/v1/manage/') else "INBOX_UNAVAILABLE"}
        except Exception:
            status, result = 503, {"error": "REQUEST_RESULT_UNCONFIRMED"}
        phrases = {200: "OK", 202: "Accepted", 204: "No Content", 400: "Bad Request", 401: "Unauthorized",
                   403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
                   411: "Length Required", 413: "Content Too Large", 415: "Unsupported Media Type",
                   429: "Too Many Requests", 503: "Service Unavailable"}
        raw = b"" if result is None else json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if status == 401:
            headers.append(("WWW-Authenticate", "Bearer"))
        if status == 429:
            headers.append(("Retry-After", "60"))
        headers.append(("Content-Length", str(len(raw))))
        start_response(f"{status} {phrases[status]}", headers)
        return [raw]

    def receiving_state(self):
        watchdog = getattr(self.management, 'receive_watchdog', None)
        control = getattr(self.management, 'receive_control', None)
        if watchdog is None:
            return 'unknown'
        try:
            health = watchdog.status().get('code')
            gate = control.status() if control is not None else {}
        except Exception:
            return 'unknown'
        if gate.get('phase') == 'ERROR' or gate.get('recovery_blocked'):
            return 'error'
        if health == 'DISABLED':
            return 'disabled'
        if gate.get('recovery_pending') or health in (
                'HELD', 'STOPPED', 'STALE', 'CYCLE_OVERRUN', 'BOOT_CHANGED', 'RETRY_WAIT',
                'PENDING', 'RETRY_PENDING', 'WAITING_INITIALIZATION'):
            return 'error'
        if health in ('OK', 'RUNNING', 'WARMING_UP', 'STARTING', 'WAITING_INTERVAL'):
            return 'error' if gate.get('enabled') is False else 'ready'
        return 'unknown'

    def route(self, method, path, principal, body):
        if method=='GET' and path=='/v1/connection':
            from contextlib import closing
            check(self.management is not None,'CONNECTION_METADATA_UNAVAILABLE',503)
            with closing(self.management.store_factory()) as store:
                current=store.current();settings=current['settings'] or {}
                accounts=settings.get('gmail_accounts',{});gid=settings.get('integrated_gmail_account_id')
                if gid is None and len(accounts)==1:gid=next(iter(accounts))
                check(not accounts or gid in accounts,'CONNECTION_METADATA_UNAVAILABLE',503)
                selected=accounts.get(gid);applied_revision=current['consumers'].get('api',{}).get('applied_revision',0)
                effective=store.snapshot(applied_revision).to_dict() if applied_revision else {}
                active=effective.get('gmail_accounts',{}).get(gid,{})
                applied=bool(selected and active.get('mailbox','').casefold()==selected['mailbox'].casefold()
                             and active.get('authorization_ref')==selected.get('authorization_ref'))
                return 200,dict(version=1,revision=current['saved_revision'],applied=applied,
                    gmail=dict(account_id=gid,mailbox=selected['mailbox']) if selected else None)
        if self.admin is not None:
            if method == "GET" and path == "/v1/admin/overview":
                return 200, self.admin.overview()
            if path == "/v1/admin/settings":
                if method == "GET":
                    return 200, self.admin.current()
                check(method == "POST", "METHOD_REJECTED", 405)
                return 200, self.admin.save(body)
        if method == "GET" and path == "/v1/capabilities":
            if self.connection_only:
                return 200, dict(mode='smtp_gmail_beta', namespace='phase-e-beta-v1', revision=1,
                    queue='nas-queue', send_enabled=False, commit_enabled=False, sending_state='disabled',
                    attachment_content_types=True, senders=[], max_request_bytes=2*1024*1024,
                    max_active_operations=1, max_retained_bytes=2*1024*1024,
                    capacity=dict(active=0, retained=0, retained_bytes=0, limit=1, available=True))
            return 200, {"mode": "smtp_trial" if self.service.config.smtp_trial else "synthetic_only",
                         "queue": "nas-queue", "revision": 1,
                         "send_enabled": self.service.can_submit() is True,
                         "senders": sorted(self.service.config.senders), "max_request_bytes": MAX_BODY,
                         **getattr(self.service, 'capability_overrides', {})}
        drive_commit = re.fullmatch(r'/v1/operations/([a-f0-9]{32})/commit-drive', path)
        drive_confirm = re.fullmatch(r'/v1/operations/([a-f0-9]{32})/(drive-check|drive-confirm)', path)
        if drive_confirm:
            from phase3.drive_confirmation import DriveConfirmation, enabled
            check(enabled(),'NOT_FOUND',404)
            confirmation=DriveConfirmation(self.service)
            if method=='GET' and drive_confirm[2]=='drive-check':
                return 200, confirmation.inspect(drive_confirm[1],principal)
            if method=='POST' and drive_confirm[2]=='drive-confirm':
                return 200, confirmation.decide(drive_confirm[1],principal,body)
            raise ApiError(405,'METHOD_REJECTED')
        if method == 'POST' and (path == '/v1/drive/trial-check' or drive_commit):
            check(getattr(self.service, 'capability_overrides', {}).get('drive_trial') is True, 'NOT_FOUND', 404)
            from phase3.drive_send_trial import DriveTrial
            drive = DriveTrial(self.service)
            if drive_commit:
                return 200, drive.commit(drive_commit[1], principal, body)
            return 200, drive.inspect(principal, body)
        reply_meta=re.fullmatch(r'/v1/gmail/accounts/([a-z][a-z0-9_-]{0,63})/reply-source/([a-f0-9]{1,40})',path)
        reply_compose=re.fullmatch(r'/v1/gmail/accounts/([a-z][a-z0-9_-]{0,63})/compose-reply/([a-f0-9]{1,40})',path)
        if reply_compose and method=='GET' and self.service.capability_overrides.get('compose_direct_send'):
            from phase3.replies import ReplyContexts
            gid,target=reply_compose.groups()
            reader=self.service.gmail_reader(gid)
            return 200,{'target':target,'context':ReplyContexts(reader.config).issue_compose(reader.client_factory(),target)}
        if reply_meta and method=='GET' and getattr(self.service,'capability_overrides',{}).get('sent_material_send'):
            from phase3.sent_material import reply_source
            return 200,reply_source(self.service,*reply_meta.groups())
        material=re.fullmatch(r'/v1/material/([0-9a-f]{32})(?:/(begin|advance|cancel|reedit|finish))?',path)
        if material and getattr(self.service,'capability_overrides',{}).get('sent_material_send'):
            from phase3.sent_material import SentMaterial
            handler=SentMaterial(self.service);op,action=material.groups()
            if action is None:
                check(method=='GET','METHOD_REJECTED',405);return 200,handler.status(op)
            check(method=='POST','METHOD_REJECTED',405)
            if action=='begin':return 200,handler.begin(op,principal,body)
            check(body=={},'INVALID_REQUEST')
            if action=='reedit':return 200,handler.reedit(op,principal)
            if action=='finish':return 200,handler.finish(op)
            return 200,handler.advance(op,principal) if action=='advance' else handler.cancel(op,principal)
        display=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/view-receipt',path)
        if display and method=='GET' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            from phase3.closed_drafts import ClosedDraftService
            return 200,ClosedDraftService(self.service).view_receipt(display[1])
        retry=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/retry-closed',path)
        if retry and method=='POST' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            from phase3.closed_drafts import retry_source
            return 200,retry_source(self.service,retry[1],principal,body)
        cleanup=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/retry-cleanup',path)
        if cleanup and method=='POST' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            from phase3.closed_drafts import request_cleanup_retry
            return 200,request_cleanup_retry(self.service,cleanup[1],principal,body)
        failure=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/delivery-action',path)
        if failure and method=='POST' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            from phase3.closed_drafts import handle_delivery_failure
            return 200,handle_delivery_failure(self.service,failure[1],body)
        closed=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/prepare-closed',path)
        if closed and method=='POST' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            return 200,self.service.closed_prepare(closed[1],principal,body)
        eml=re.fullmatch(r'/v1/operations/([0-9a-f]{32})/send-eml',path)
        if eml and method=='POST' and getattr(self.service,'capability_overrides',{}).get('eml_send'):
            return 202,self.service.submit_eml(eml[1],principal,body)
        version=re.fullmatch(r'/v1/gmail/accounts/([a-z][a-z0-9_-]{0,63})/draft-versions/([\w-]{1,160})',path)
        if version and method=='GET' and getattr(self.service,'capability_overrides',{}).get('closed_draft_send'):
            from phase3.closed_drafts import selected_version
            return 200,selected_version(self.service.gmail_reader(version[1]),version[2])
        scoped = re.fullmatch(r'/v1/gmail/accounts/([a-z][a-z0-9_-]{0,63})/(drafts|forward-drafts)/([\w-]{1,160})',path)
        if scoped and method=='GET' and hasattr(self.service,'gmail_reader'):
            reader=self.service.gmail_reader(scoped[1])
            return 200,reader.read_forward(scoped[3]) if scoped[2]=='forward-drafts' else reader.read(scoped[3])
        draft = re.fullmatch(r'/v1/gmail/drafts/([\w-]{1,160})',path)
        if draft and method == 'GET' and getattr(self.service,'draft_reader',None) is not None:
            return 200,self.service.draft_reader.read(draft[1])
        forward = re.fullmatch(r'/v1/gmail/forward-drafts/([\w-]{1,160})',path)
        if forward and method == 'GET' and getattr(self.service,'draft_reader',None) is not None:
            return 200,self.service.draft_reader.read_forward(forward[1])
        match = re.fullmatch(r"/v1/operations/([0-9a-f]{32})(?:/(prepare|commit|cancel))?", path)
        check(match is not None, "NOT_FOUND", 404)
        operation, action = match.groups()
        if method == "GET" and action is None:
            pending = getattr(self.service,'pending_eml_status',None)
            if pending:
                result = pending(operation,principal)
                if result is not None:
                    return 200,result
            return 200, self.service.status(operation)
        check(method == "POST" and action is not None, "METHOD_REJECTED", 405)
        if action == "prepare":
            return 200, self.service.prepare(operation, principal, body)
        if action == "commit":
            return 202, self.service.commit(operation, principal, body)
        check(body == {}, "INVALID_REQUEST")
        pending = getattr(self.service,'pending_eml_status',None)
        if pending:
            check(not pending(operation,principal),'TOO_LATE_TO_CANCEL',409)
        return 200, self.service.summary(self.service.inbox.cancel(operation, principal.session_tag))
