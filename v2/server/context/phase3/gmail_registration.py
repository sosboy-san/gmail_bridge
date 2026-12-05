"""Opt-in server-side Gmail registration. No network at import/construction.

Attempts are short-lived and process-local: restart loses them safely. Deploy
with one coordinator process until a shared attempt store is provided.
Credentials are immutable generations outside the project, never in settings.
"""
from contextlib import closing
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import threading
import time
from urllib.parse import urlencode, parse_qs, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from phase3.errors import ApiError, check
from phase3.product_config import identifier, mailbox

PREFIX = 'https://www.googleapis.com/auth/'
DRIVE_SHARING_SCOPE = PREFIX + 'drive'
GMAIL_FULL_SCOPE = 'https://mail.google.com/'
SCOPES = {'send_only': (PREFIX+'gmail.insert', PREFIX+'gmail.readonly'),
          'receive_only': (PREFIX+'gmail.modify',), 'both': (PREFIX+'gmail.modify',)}
REGISTRATION_SCOPES = (PREFIX+'gmail.readonly',)
CALLBACK = '/oauth/google/callback'


def gmail_use(settings, account_id):
    """Usage belongs to external accounts, never to a Gmail mode preference."""
    receiving = sending = False
    for account in (settings or {}).get('mail_accounts', {}).values():
        if not account.get('enabled'):continue
        receiving |= bool(account.get('receive') and account['receive'].get('gmail_account_id') == account_id)
        sending |= bool(account.get('smtp') and account.get('history') and account['history']['gmail_account_id'] == account_id)
    return 'both' if receiving and sending else 'receive_only' if receiving else 'send_only' if sending else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GoogleProvider:
    """Fixed endpoints and verified TLS; secret client configuration stays server-side.

    Caller loads the web application's client credentials from protected storage.
    Installed-app credentials cannot be substituted for this web callback flow.
    """
    demo = False

    def __init__(self, client_id, client_secret, *, allow_network=False):
        self.client_id, self._secret, self.enabled = client_id, client_secret, allow_network

    def authorization_url(self, state, challenge, scopes, redirect):
        check(getattr(self,'client_type','web')=='web','GOOGLE_DESKTOP_HELPER_REQUIRED',409)
        check(self.enabled, 'GOOGLE_OAUTH_NOT_CONFIGURED', 503)
        return 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(dict(
            client_id=self.client_id, redirect_uri=redirect, response_type='code', state=state,
            scope=' '.join(scopes), access_type='offline', prompt='consent select_account',
            include_granted_scopes='false', code_challenge=challenge, code_challenge_method='S256'))

    def _request(self, request):
        check(self.enabled, 'GOOGLE_OAUTH_NOT_CONFIGURED', 503)
        try:
            with build_opener(NoRedirect()).open(request, timeout=20) as response:
                raw = response.read(65537)
            check(len(raw) <= 65536, 'GOOGLE_RESPONSE_INVALID')
            result = json.loads(raw)
            check(isinstance(result, dict), 'GOOGLE_RESPONSE_INVALID')
            return result
        except Exception:
            # Never expose provider bodies, code, token, URL or exceptions.
            raise ApiError(400, 'GOOGLE_REQUEST_FAILED') from None

    def exchange(self, code, verifier, redirect):
        return self._request(Request('https://oauth2.googleapis.com/token', data=urlencode(dict(
            client_id=self.client_id, client_secret=self._secret, code=code,
            code_verifier=verifier, redirect_uri=redirect, grant_type='authorization_code')).encode(),
            headers={'Content-Type':'application/x-www-form-urlencoded'}))

    def profile(self, token):
        return self._request(Request('https://gmail.googleapis.com/gmail/v1/users/me/profile',
            headers={'Authorization':'Bearer '+token}))

    def refresh(self, refresh_token):
        return self._request(Request('https://oauth2.googleapis.com/token',data=urlencode(dict(
            client_id=self.client_id,client_secret=self._secret,refresh_token=refresh_token,
            grant_type='refresh_token')).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'}))


class CredentialGenerations:
    """Protected immutable files. Installation supplies OS ACLs on Windows/QNAP.

    Owner-only POSIX modes are checked; deployment must additionally reject
    inherited/extended ACLs using the existing NAS preparation helpers.
    """
    def __init__(self, directory, *, encrypt=False):
        self.root = Path(directory).absolute()
        self.encrypt=encrypt
        project = Path(__file__).resolve().parents[1]
        check(not self.root.is_relative_to(project), 'OAUTH_STORAGE_INSIDE_PROJECT')
        self._check(self.root, directory=True)
        check(all(not p.is_symlink() for p in self.root.parents), 'OAUTH_STORAGE_UNSAFE')

    def _check(self, path, directory=False):
        info = path.lstat()
        check(not path.is_symlink() and (stat.S_ISDIR(info.st_mode) if directory else
              stat.S_ISREG(info.st_mode) and info.st_nlink == 1), 'OAUTH_STORAGE_UNSAFE')
        if os.name == 'posix':
            check(info.st_uid == os.getuid() and not info.st_mode & 0o077, 'OAUTH_STORAGE_UNSAFE')
            if hasattr(os, 'listxattr'):
                check(not {'system.posix_acl_access','system.posix_acl_default'} & set(os.listxattr(path)), 'OAUTH_STORAGE_UNSAFE')

    def cipher(self, *, create=False):
        from cryptography.fernet import Fernet
        key=self.root/'.google-data-key'
        if create and not key.exists():
            fd,name=tempfile.mkstemp(prefix='.google-key-',dir=self.root)
            try:
                with os.fdopen(fd,'wb') as out:
                    out.write(Fernet.generate_key());out.flush();os.fsync(out.fileno())
                try:os.link(name,key)
                except FileExistsError:pass
            finally:Path(name).unlink(missing_ok=True)
        self._check(key)
        return Fernet(key.read_bytes())

    def encode(self,value,*,encrypt=None):
        protected=self.encrypt if encrypt is None else encrypt
        if protected:
            data=json.dumps(value,ensure_ascii=True).encode()
            return {'google_encrypted_v1':self.cipher(create=True).encrypt(data).decode('ascii')}
        return value

    def decode(self,value):
        if isinstance(value,dict) and set(value)=={'google_encrypted_v1'}:
            return json.loads(self.cipher().decrypt(value['google_encrypted_v1'].encode('ascii')))
        return value

    def read_file(self,path):
        self._check(path)
        return self.decode(json.loads(path.read_bytes()))

    def publish(self, value):
        ref = 'google-' + secrets.token_hex(16)
        path = self.root / (ref + '.json')
        # New generation only; no existing active token is ever overwritten.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(self.encode(value), stream, ensure_ascii=True)
            stream.flush(); os.fsync(stream.fileno())
        if os.name == 'posix':
            directory = os.open(self.root, os.O_RDONLY)
            try: os.fsync(directory)
            finally: os.close(directory)
        return ref

    def public(self, ref):
        identifier(ref)
        path = self.root / (ref + '.json')
        if not path.exists(): return None
        self._check(path)
        value = self.read_file(path)
        # A one-time v1 import has not proved Gmail identity by API yet.
        if not {'mailbox','scopes','verified_at','expires_at','refresh_available'}<=set(value):return None
        return {key:value[key] for key in ('mailbox', 'scopes', 'verified_at', 'expires_at', 'refresh_available')}


class GmailRegistration:
    def __init__(self, store_factory, credentials, provider, redirect_uri, *, clock=time.time, receive_drive=False, desktop_setup=False):
        url = urlsplit(redirect_uri)
        local = provider.demo and url.hostname == '127.0.0.1' and url.scheme == 'http'
        desktop = desktop_setup and url.scheme=='http' and url.hostname=='127.0.0.1' and url.port==18747
        check((url.scheme == 'https' or local or desktop) and url.path == CALLBACK and
              not url.query and not url.fragment and not url.username and not url.password,
              'GOOGLE_CALLBACK_CONFIGURATION')
        self.store_factory, self.credentials, self.provider = store_factory, credentials, provider
        self.receive_drive=receive_drive
        self.redirect, self.clock = redirect_uri, clock
        self.cookie_name = 'gsb_oauth_lan_setup' if desktop else 'gsb_oauth_demo' if local else '__Host-gsb_oauth'
        self.lock, self.attempts = threading.Lock(), {}
        self.pending={}

    def status(self):
        with closing(self.store_factory()) as store:
            current=store.current();settings=current['settings']
            applied=store.snapshot(current['requested_revision']).to_dict() if current['requested_revision'] else {}
        accounts = {}
        for key, value in (settings or {}).get('gmail_accounts', {}).items():
            public = self.credentials.public(value['authorization_ref'])
            if public and public['mailbox'] == value['mailbox']:
                accounts[key] = {**public, 'authorization_verified':True,
                    'access_expired':public['expires_at'] <= self.clock()}
        change_pending=any(key in applied.get('gmail_accounts',{}) and
            applied['gmail_accounts'][key]['mailbox'].casefold()!=value['mailbox'].casefold()
            for key,value in (settings or {}).get('gmail_accounts',{}).items())
        return {'available':bool(getattr(self.provider, 'enabled', True)), 'demo':self.provider.demo, 'accounts':accounts,
                'account_change_pending':change_pending,
                'drive_sharing_available':getattr(self.provider, 'client_type', 'web')=='web',
                'scope_options':{key:list(value) for key,value in SCOPES.items()}}

    def start(self, body, principal):
        check(isinstance(body, dict) and set(body)-{'confirm_account_change','select_account','drive_sharing'} == {'account_id','mode','expected_mailbox','expected_revision'}, 'GOOGLE_START_INVALID')
        check(type(body.get('confirm_account_change',False)) is bool, 'GOOGLE_START_INVALID')
        drive_sharing=body.get('drive_sharing',False)
        check(type(drive_sharing) is bool,'GOOGLE_START_INVALID')
        identifier(body['account_id']); selecting=body.get('select_account',False)
        check(type(selecting) is bool,'GOOGLE_START_INVALID')
        if not selecting:mailbox(body['expected_mailbox'])
        else:check(body['expected_mailbox']=='','GOOGLE_START_INVALID')
        check(all(ord(c) >= 33 and ord(c) != 127 for c in body['expected_mailbox']), 'GOOGLE_MAILBOX_INVALID')
        check(body['mode'] in (*SCOPES, 'auto') and type(body['expected_revision']) is int, 'GOOGLE_START_INVALID')
        check(bool(getattr(principal, 'session_tag', None)), 'MANAGEMENT_IDENTITY_REQUIRED', 403)
        with closing(self.store_factory()) as store:
            current = store.current()
        check(current['saved_revision'] == body['expected_revision'], 'SETTINGS_REVISION_CONFLICT', 409)
        old = (current['settings'] or {}).get('gmail_accounts', {}).get(body['account_id'])
        check(old is not None or not (current['settings'] or {}).get('gmail_accounts'),
              'INTEGRATED_GMAIL_CHANGE_REQUIRES_MIGRATION')
        changing=bool(old and (selecting or old['mailbox'].casefold()!=body['expected_mailbox'].casefold()))
        check(not changing or body.get('confirm_account_change') is True, 'GOOGLE_ACCOUNT_CHANGE_CONFIRMATION_REQUIRED')
        if changing:
            guard=getattr(self,'switch_guard',None)
            check(callable(guard),'GMAIL_SWITCH_GUARD_REQUIRED',409)
            guard()
        state, browser, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        usage = gmail_use(current['settings'], body['account_id'])
        scopes = SCOPES.get(usage, REGISTRATION_SCOPES) if body['mode']=='auto' else SCOPES[body['mode']]
        if self.receive_drive and (usage in ('receive_only','both') if body['mode']=='auto' else body['mode'] in ('receive_only','both')):
            scopes=tuple(sorted(set(scopes)|{PREFIX+'drive.file'}))
        # Keep already granted permissions on explicit reconnect; never downgrade another active use.
        previous = self.credentials.public(old['authorization_ref']) if old else None
        if not changing and body['mode']=='auto' and previous and previous['mailbox']==old['mailbox']:
            allowed=set(REGISTRATION_SCOPES).union(*map(set,SCOPES.values()))|{
                GMAIL_FULL_SCOPE, DRIVE_SHARING_SCOPE, PREFIX+'drive.file'}
            preserved=set(previous['scopes'])
            requested=set() if GMAIL_FULL_SCOPE in preserved else set(scopes)
            if self.receive_drive and PREFIX+'drive.file' in scopes:
                requested.add(PREFIX+'drive.file')
            scopes=tuple(sorted(requested|preserved))
            check(set(scopes)<=allowed,'GOOGLE_SCOPE_MISMATCH')
        if drive_sharing:
            scopes=tuple(sorted(set(scopes)|{DRIVE_SHARING_SCOPE}))
        # The dedicated Drive action binds the callback to the registered Gmail.
        # Its broader grant is staged until the administrator confirms it.
        same_mailbox_drive=bool(drive_sharing and old and not changing)
        if same_mailbox_drive:
            check(body['mode']=='auto','GOOGLE_START_INVALID')
        # Google consent leaves the current credential generation active. The
        # existing reauthorization guard runs when confirmation will replace it.
        lifetime=1200 if same_mailbox_drive else 600
        url = self.provider.authorization_url(state, challenge, scopes, self.redirect)
        with self.lock:
            self.attempts = {s:a for s,a in self.attempts.items() if a['deadline'] > self.clock()}
            check(len(self.attempts) < 64, 'GOOGLE_ATTEMPT_LIMIT', 429)
            self.attempts[state] = dict(body, scopes=scopes, browser=browser, verifier=verifier,
                                       same_mailbox_drive=same_mailbox_drive,
                                       previous_authorization_ref=old['authorization_ref'] if same_mailbox_drive else None,
                                       owner=principal.session_tag, deadline=self.clock()+lifetime)
        secure = '; Secure' if self.cookie_name.startswith('__Host-') else ''
        return {'authorization_url':url, 'demo':self.provider.demo}, (
            self.cookie_name+'='+browser+'; Path=/; HttpOnly; SameSite=Lax; Max-Age='+str(lifetime)+secure)

    def finish(self, query, cookie, principal=None):
        check(len(query) <= 16384, 'GOOGLE_CALLBACK_INVALID')
        try:
            params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
        except ValueError:
            raise ApiError(400, 'GOOGLE_CALLBACK_INVALID') from None
        check(all(len(v) == 1 for v in params.values()) and set(params) <=
              {'state','code','error','scope','authuser','prompt','iss'} and 'state' in params,
              'GOOGLE_CALLBACK_INVALID')
        check('iss' not in params or params['iss']==['https://accounts.google.com'],
              'GOOGLE_CALLBACK_ISSUER_INVALID')
        with self.lock:
            attempt = self.attempts.get(params['state'][0])
            check(attempt is not None, 'GOOGLE_ATTEMPT_INVALID')
            check(attempt['deadline'] > self.clock(), 'GOOGLE_ATTEMPT_EXPIRED')
            if principal is not None:
                check(principal.session_tag == attempt['owner'], 'GOOGLE_MANAGER_MISMATCH',403)
            from http.cookies import SimpleCookie
            jar = SimpleCookie(); jar.load(cookie)
            supplied = jar.get(self.cookie_name)
            check(supplied is not None and secrets.compare_digest(supplied.value, attempt['browser']), 'GOOGLE_BROWSER_MISMATCH', 403)
            del self.attempts[params['state'][0]]  # One attempt, even if the provider fails.
        check('error' not in params and bool(params.get('code', [''])[0]), 'GOOGLE_CONSENT_NOT_COMPLETED')
        tokens = self.provider.exchange(params['code'][0], attempt['verifier'], self.redirect)
        scopes = attempt['scopes']
        check(tokens.get('token_type','').lower() == 'bearer' and
              set(tokens.get('scope','').split()) == set(scopes), 'GOOGLE_SCOPE_MISMATCH')
        for key in ('access_token','refresh_token'):
            check(isinstance(tokens.get(key), str) and 0 < len(tokens[key]) <= 16384 and
                  all(32 < ord(c) < 127 for c in tokens[key]), 'GOOGLE_TOKEN_INVALID')
        expires = tokens.get('expires_in')
        check(type(expires) is int and 60 <= expires <= 86400, 'GOOGLE_TOKEN_EXPIRY_INVALID')
        actual = self.provider.profile(tokens['access_token']).get('emailAddress')
        mailbox(actual)
        check(all(ord(c) >= 33 and ord(c) != 127 for c in actual), 'GOOGLE_MAILBOX_INVALID')
        check(attempt.get('select_account') or actual.casefold() == attempt['expected_mailbox'].casefold(), 'GOOGLE_ACCOUNT_MISMATCH')
        if attempt.get('select_account') or attempt.get('same_mailbox_drive'):
            return self.stage_verified(attempt,tokens,actual)
        return self.commit_verified(attempt,tokens,actual)

    def commit_verified(self,attempt,tokens,actual):
        scopes=attempt['scopes'];expires=tokens['expires_in']
        expires_at=tokens.get('_verified_expires_at',int(self.clock())+expires)
        check(expires_at>self.clock(),'GOOGLE_CONFIRMATION_EXPIRED',409)
        before=getattr(self,'before_commit',None)
        if before is not None:before()
        with closing(self.store_factory()) as store:
            current = store.current()
            if attempt.get('same_mailbox_drive'):
                account = (current['settings'] or {}).get('gmail_accounts', {}).get(attempt['account_id'], {})
                check(account.get('authorization_ref') == attempt['previous_authorization_ref'] and
                      account.get('mailbox','').casefold() == actual.casefold(),
                      'SETTINGS_REVISION_CONFLICT',409)
                # The stop switches create a new revision during confirmation.
                # Keep the latest settings, and ensure any newly configured use
                # is covered before replacing the same account's grant.
                required = SCOPES.get(gmail_use(current['settings'],attempt['account_id']),REGISTRATION_SCOPES)
                check(GMAIL_FULL_SCOPE in scopes or set(required)<=set(scopes) or PREFIX+'gmail.modify' in scopes,
                      'GOOGLE_SCOPE_MISMATCH')
            else:
                check(current['saved_revision'] == attempt['expected_revision'], 'SETTINGS_REVISION_CONFLICT', 409)
            settings = current['settings'] or dict(schema_version=1, revision=0, operating_mode=('receive_only' if attempt['mode']=='auto' else attempt['mode']),
                                                  mail_accounts={}, gmail_accounts={}, reply_labels={},operation_controls='accounts')
            if not settings['gmail_accounts']:
                settings['integrated_gmail_account_id'] = attempt['account_id']
            previous_ref = settings['gmail_accounts'].get(attempt['account_id'], {}).get('authorization_ref')
            previous_mailbox = settings['gmail_accounts'].get(attempt['account_id'], {}).get('mailbox')
            changing=bool(previous_mailbox and previous_mailbox.casefold()!=actual.casefold())
            check(not changing or attempt.get('confirm_account_change') is True, 'GOOGLE_ACCOUNT_CHANGE_CONFIRMATION_REQUIRED')
            if changing:
                guard=getattr(self,'switch_guard',None)
                check(callable(guard),'GMAIL_SWITCH_GUARD_REQUIRED',409)
                guard()
            ref = self.credentials.publish(dict(mailbox=actual, scopes=list(scopes),
                verified_at=tokens.get('_verified_at',int(self.clock())), expires_at=expires_at,
                refresh_available=True, access_token=tokens['access_token'], refresh_token=tokens['refresh_token']))
            settings['revision'] = current['saved_revision']+1
            settings['gmail_accounts'][attempt['account_id']] = dict(mailbox=actual, authorization_ref=ref)
            if changing:
                # Gmail label IDs belong to the old mailbox. Resolve afresh later.
                settings['reply_labels']={label:account for label,account in settings.get('reply_labels',{}).items()
                    if (settings['mail_accounts'][account].get('history') or {}).get('gmail_account_id')!=attempt['account_id']}
            if settings.get('integrated_gmail_account_id') == attempt['account_id']:
                for profile in settings.get('receive_profiles', {}).values():
                    if profile['oauth_ref'] == previous_ref:
                        profile['oauth_ref'] = ref
            for account in settings['mail_accounts'].values():
                if account['history'] and account['history']['gmail_account_id'] == attempt['account_id']:
                    account['delivery_revision'] += 1
            # CAS is the commit point. Unreferenced generation on failure is inert.
            store.save(settings, current['saved_revision'], gmail_switch=changing)
        return {'authorization_verified':True, 'activation_requested':False}

    def stage_verified(self,attempt,tokens,actual):
        with closing(self.store_factory()) as store:
            current=store.current()
        check(current['saved_revision']==attempt['expected_revision'],'SETTINGS_REVISION_CONFLICT',409)
        previous=(current['settings'] or {}).get('gmail_accounts',{}).get(attempt['account_id'],{}).get('mailbox')
        identity=secrets.token_urlsafe(32)
        with self.lock:
            self.pending={key:value for key,value in self.pending.items() if value['deadline']>self.clock()}
            check(len(self.pending)<64,'GOOGLE_ATTEMPT_LIMIT',429)
            tokens={**tokens,'_verified_at':int(self.clock()),'_verified_expires_at':int(self.clock())+tokens['expires_in']}
            self.pending[identity]=dict(attempt=attempt,tokens=tokens,mailbox=actual,previous_mailbox=previous,
                owner=attempt['owner'],deadline=self.clock()+600)
        return dict(confirmation_required=True,**self.pending_status_by_id(identity))

    def pending_status_by_id(self,identity):
        value=self.pending[identity]
        result=dict(confirmation_id=identity,mailbox=value['mailbox'],previous_mailbox=value['previous_mailbox'],
            account_change=bool(value['previous_mailbox'] and value['previous_mailbox'].casefold()!=value['mailbox'].casefold()),
            scopes=list(value['attempt']['scopes']))
        if value['attempt'].get('same_mailbox_drive'):result['drive_sharing_update']=True
        return result

    def pending_status(self,principal):
        owner=getattr(principal,'session_tag',None)
        with self.lock:
            for identity,value in reversed(list(self.pending.items())):
                if owner and value['owner']==owner and value['deadline']>self.clock():return self.pending_status_by_id(identity)
        return None

    def confirm_verified(self,body,principal,*,commit=None):
        check(isinstance(body,dict) and set(body)=={'confirmation_id','confirmed'} and body['confirmed'] is True,
              'GOOGLE_CONFIRMATION_INVALID')
        with self.lock:
            value=self.pending.get(body['confirmation_id'])
            check(value is not None,'GOOGLE_CONFIRMATION_EXPIRED',409)
            check(getattr(principal,'session_tag',None)==value['owner'],'GOOGLE_MANAGER_MISMATCH',403)
            del self.pending[body['confirmation_id']]
        check(value['deadline']>self.clock(),'GOOGLE_CONFIRMATION_EXPIRED',409)
        if value['previous_mailbox']:
            same=value['previous_mailbox'].casefold()==value['mailbox'].casefold()
            guard=getattr(self,'reauthorization_guard',None) if same else None
            guard=guard or getattr(self,'switch_guard',None)
            check(callable(guard),'GMAIL_SWITCH_GUARD_REQUIRED',409)
            guard()
        attempt={**value['attempt'],'confirm_account_change':True}
        return (commit or self.commit_verified)(attempt,value['tokens'],value['mailbox'])

    def discard_verified(self,body,principal):
        check(isinstance(body,dict) and set(body)=={'confirmation_id'},'GOOGLE_CONFIRMATION_INVALID')
        with self.lock:
            value=self.pending.get(body['confirmation_id'])
            if value:
                check(getattr(principal,'session_tag',None)==value['owner'],'GOOGLE_MANAGER_MISMATCH',403)
                del self.pending[body['confirmation_id']]
        return {'discarded':True}
