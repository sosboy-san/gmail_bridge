"""Opt-in installation coordinator. No network, mail engines or Docker access.

Installation progress is not product configuration. SettingsStore remains the
only account configuration authority. Checks are server-owned adapters, never
values supplied by the browser. Construction cannot initialize/reset a system.
"""
from contextlib import contextmanager
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
from urllib.parse import urlsplit

from phase3.errors import ApiError, check
from phase3.gmail_registration import CredentialGenerations

SECTIONS = ('https', 'pocket', 'google', 'migration')
DESKTOP_CALLBACK = 'http://127.0.0.1:18747/oauth/google/callback'
SETUP_EXTENSION_ID = 'mefnfcpheoocafnpnflihdplmfclkhak'

def flow_change_available(state):
    return (state['mode']=='setup' and state.get('setup_access') in (None,'lan') and
            not state['owner'] and not state.get('owner_attempt') and not state['choices'] and not state['verified'])


def private(path, directory=False):
    path = Path(path).absolute()
    check(not any(p.is_symlink() for p in (path, *path.parents)), 'SETUP_STORAGE_UNSAFE')
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) if directory else
          stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'SETUP_STORAGE_UNSAFE')
    if os.name == 'posix':
        check(info.st_uid == os.getuid() and not info.st_mode & 0o077, 'SETUP_STORAGE_UNSAFE')
        check(not {'system.posix_acl_access', 'system.posix_acl_default'} & set(os.listxattr(path)),
              'SETUP_STORAGE_UNSAFE')
    return path


def write_new(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        out.write(value); out.flush(); os.fsync(out.fileno())


def open_installation_volume(volume, *, local_setup_login=False):
    """First entrypoint on an explicitly dedicated, empty installation volume.

    An independent marker prevents deleting just the journal from reopening
    setup. Damaged, partial or replaced state requires owner-side recovery.
    Deleting the ENTIRE volume is a deliberate reinstall outside the Web UI.
    """
    volume=private(volume,True)
    marker=volume/'installation-id.json'
    if not marker.exists():
        check(not any(volume.iterdir()),'SETUP_VOLUME_NOT_EMPTY',409)
        identity=secrets.token_hex(16)
        write_new(marker,json.dumps({'schema':1,'id':identity}))
        installation=Installation.initialize(volume/'installation')
        with installation.transaction() as (_,s):
            s['installation_id']=identity
            if local_setup_login:s['setup_local_login']=True
        return installation
    private(marker)
    value=json.loads(marker.read_text(encoding='utf-8'))
    check(set(value)=={'schema','id'} and value['schema']==1,'SETUP_STATE_INVALID')
    installation=Installation(volume/'installation')
    check(installation.snapshot()['installation_id']==value['id'],'SETUP_VOLUME_IDENTITY_MISMATCH')
    return installation


def https_origin(value):
    check(isinstance(value, str) and len(value) <= 300, 'SETUP_HTTPS_ADDRESS_INVALID')
    u = urlsplit(value)
    check(u.scheme == 'https' and u.hostname and '.' in u.hostname and not u.username
          and not u.password and u.path == '' and not u.query and not u.fragment
          and u.netloc.isascii() and value == 'https://' + u.netloc
          and not any(c.isspace() for c in value), 'SETUP_HTTPS_ADDRESS_INVALID')
    try:
        ipaddress.ip_address(u.hostname)
    except ValueError:
        pass
    else:
        raise ApiError(400, 'SETUP_DOMAIN_REQUIRED')
    try: port = u.port
    except ValueError: raise ApiError(400, 'SETUP_HTTPS_ADDRESS_INVALID') from None
    check(port is None or 1 <= port <= 65535, 'SETUP_HTTPS_ADDRESS_INVALID')
    return value


class Installation:
    """A private, durable journal. Missing/corrupt state never means fresh setup."""
    @classmethod
    def initialize(cls, root):
        root = Path(root).absolute()
        check(not root.is_relative_to(Path(__file__).resolve().parents[1]), 'OAUTH_STORAGE_INSIDE_PROJECT')
        check(not root.exists(), 'SETUP_ALREADY_INITIALIZED', 409)
        check(not any(p.is_symlink() for p in root.parents), 'SETUP_STORAGE_UNSAFE')
        root.mkdir(mode=0o700)
        # If initialization is interrupted, the existing directory prevents a
        # second claim. Recovery is an explicit installer action, never HTTP.
        password = secrets.token_urlsafe(24)
        salt = secrets.token_hex(16)
        password_hash = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
        write_new(root / 'initial-password.txt', password + '\n')
        write_new(root / 'installation.sqlite', '')
        (root / 'secrets').mkdir(mode=0o700)
        db = sqlite3.connect(root / 'installation.sqlite')
        try:
            db.executescript('''
                CREATE TABLE installation (singleton INTEGER PRIMARY KEY CHECK(singleton=1), value TEXT NOT NULL);
                CREATE TABLE sessions (digest TEXT PRIMARY KEY, expires REAL NOT NULL, secure INTEGER NOT NULL);
            ''')
            value = dict(schema=1, installation_id=secrets.token_hex(16), revision=0, mode='setup',
                         password_salt=salt, password_hash=password_hash, failures=0, retry_at=0,
                         owner=None, owner_attempt=None, choices={}, verified={}, completed_at=None)
            db.execute('INSERT INTO installation VALUES(1,?)', (json.dumps(value),)); db.commit()
        finally: db.close()
        return cls(root)

    def __init__(self, root, *, clock=time.time):
        self.root = private(root, True)
        self.path = private(self.root / 'installation.sqlite')
        self.clock = clock
        self.vault = CredentialGenerations(private(self.root / 'secrets', True))
        with self.transaction() as (db, s):
            check(s.get('schema') == 1 and s.get('mode') in ('setup', 'normal'), 'SETUP_STATE_INVALID')
            # Older installation resets left the LAN-only owner marker behind.
            if (s['mode']=='setup' and s['owner']=='local-owner' and s.get('setup_local_login')
                    and not s.get('owner_attempt') and not s['choices'] and not s['verified']):
                self.clear_lan_setup_progress(s)
                db.execute('DELETE FROM sessions')
                s['revision']+=1

    @staticmethod
    def clear_lan_setup_progress(state):
        state['owner']=None
        for key in ('setup_flow','setup_access','lan_draft','lan_web_client_ref'):
            state.pop(key,None)

    @contextmanager
    def transaction(self):
        private(self.path)
        db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        try:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM installation WHERE singleton=1').fetchone()
            check(row is not None, 'SETUP_STATE_INVALID')
            value = json.loads(row[0])
            yield db, value
            db.execute('UPDATE installation SET value=? WHERE singleton=1', (json.dumps(value),))
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    def snapshot(self):
        private(self.path)
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            row = db.execute('SELECT value FROM installation WHERE singleton=1').fetchone()
            check(row is not None, 'SETUP_STATE_INVALID')
            return json.loads(row[0])
        finally:
            db.close()

    def login(self, password, *, secure):
        failure = None; token = None
        with self.transaction() as (db, s):
            check(s['mode'] == 'setup' and s['owner'] is None and s.get('owner_attempt') is None
                  and s['password_hash'], 'SETUP_INITIAL_LOGIN_CLOSED', 403)
            check(self.clock() >= s['retry_at'], 'SETUP_LOGIN_THROTTLED', 429)
            check(isinstance(password, str) and len(password) <= 256, 'SETUP_LOGIN_INVALID', 401)
            candidate = hashlib.scrypt(password.encode(), salt=s['password_salt'].encode(), n=16384, r=8, p=1).hex()
            if not hmac.compare_digest(candidate, s['password_hash']):
                s['failures'] += 1
                s['retry_at'] = self.clock() + min(300, 2 ** min(s['failures'], 8))
                failure = ApiError(401, 'SETUP_LOGIN_INVALID')
            else:
                s.update(failures=0, retry_at=0)
                token = secrets.token_urlsafe(32)
                db.execute('DELETE FROM sessions WHERE expires<=?', (self.clock(),))
                db.execute('INSERT INTO sessions VALUES(?,?,?)',
                           (hashlib.sha256(token.encode()).hexdigest(), self.clock()+28800, int(secure)))
        if failure: raise failure
        return token

    def authenticate(self, token, *, secure):
        check(isinstance(token, str) and 1 <= len(token) <= 128, 'SETUP_LOGIN_REQUIRED', 401)
        with self.transaction() as (db, s):
            check(s['mode'] == 'setup', 'SETUP_CLOSED', 403)
            row = db.execute('SELECT expires,secure FROM sessions WHERE digest=?',
                             (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
            check(row and row[0] > self.clock() and bool(row[1]) == bool(secure), 'SETUP_LOGIN_REQUIRED', 401)

    def resume_owner(self, subject):
        """Only called with a principal verified by the normal OIDC authenticator."""
        with self.transaction() as (db, s):
            check(s['mode']=='setup' and subject and s['owner']==subject, 'SETUP_OWNER_MISMATCH', 403)
            token=secrets.token_urlsafe(32)
            db.execute('INSERT INTO sessions VALUES(?,?,1)',
                       (hashlib.sha256(token.encode()).hexdigest(), self.clock()+28800))
            return token

    def resume_local(self,secure):
        """Called only after the LAN password adapter authenticated the owner."""
        with self.transaction() as (db,s):
            check(s['mode']=='setup' and s['owner'] is None and s.get('owner_attempt') is None,
                  'SETUP_INITIAL_LOGIN_CLOSED',403)
            token=secrets.token_urlsafe(32)
            db.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),self.clock()+28800,int(secure)))
            return token

    def public(self):
        s = self.snapshot()
        result=dict(mode=s['mode'], revision=s['revision'], owner_registered=s['owner'] is not None,
                    setup_flow=s.get('setup_flow'),
                    setup_flow_change_available=flow_change_available(s),
                    lan_candidate_mailbox=(s.get('lan_draft') or {}).get('mailbox'),
                    setup_access=s.get('setup_access'),
                    setup_local_login=bool(s.get('setup_local_login')),
                    lan_web_client_saved=bool(s.get('lan_web_client_ref')),
                    owner_registration_result=s.get('owner_attempt'),
                    choices={k:{a:b for a,b in v.items() if a not in ('client_ref',)} for k,v in s['choices'].items()},
                    verified={k:{a:b for a,b in v.items() if a in ('checked_at','mailbox','scopes','refresh_available')}
                              for k,v in s['verified'].items()},
                    callbacks=callbacks(s['choices']['https']['origin']) if 'https' in s['choices'] else {},
                    secrets_registered='google' in s['choices'] and bool(s['choices']['google'].get('client_ref')),
                    mail_processing_enabled=False)
        if hasattr(self,'setup_connections'):result['connections']=dict(self.setup_connections)
        return result


def callbacks(origin):
    return dict(management=origin+'/auth/manage/callback', google=origin+'/oauth/google/callback',
                extension='https://mefnfcpheoocafnpnflihdplmfclkhak.chromiumapp.org/oidc')


def google_callback(state):
    if state.get('setup_access')=='lan':
        return state['choices'].get('google',{}).get('callback',DESKTOP_CALLBACK)
    return callbacks(state['choices'].get('https',{}).get('origin',''))['google']


def extension_google_callback(extension_id=SETUP_EXTENSION_ID):
    return 'https://' + extension_id + '.chromiumapp.org/oauth/google/callback'


class SetupCoordinator:
    def __init__(self, installation, checks=None):
        self.installation, self.checks = installation, checks

    def _check(self, name, *args):
        fn = getattr(self.checks, name, None)
        check(callable(fn), 'SETUP_CHECK_NOT_CONNECTED', 503)
        try: result = fn(*args)
        except ApiError: raise
        except Exception: raise ApiError(409, 'SETUP_VERIFICATION_FAILED') from None
        check(isinstance(result, dict) and result.get('verified') is True, 'SETUP_VERIFICATION_FAILED', 409)
        return result

    def begin_owner_registration(self):
        check(callable(getattr(self.checks,'initial_owner',None)), 'SETUP_OWNER_CHECK_NOT_CONNECTED',503)
        with self.installation.transaction() as (_,s):
            check(s['owner'] is None and s.get('owner_attempt') is None,'SETUP_OWNER_REGISTRATION_REVIEW_REQUIRED',409)
            s['owner_attempt']='RESULT_UNCONFIRMED';s['revision']+=1

    def select_flow(self, body):
        check(isinstance(body,dict) and set(body) in ({'flow','revision'},{'flow','revision','restart'}) and
              body.get('restart',True) is True and
              body['flow'] in ('new','v1'),'SETUP_REQUEST_INVALID')
        draft=None
        with self.installation.transaction() as (_,state):
            check(state['mode']=='setup' and type(body['revision']) is int and
                  state['revision']==body['revision'],'SETUP_REVISION_CONFLICT',409)
            previous=state.get('setup_flow')
            changing=previous is not None and (previous!=body['flow'] or body.get('restart',False))
            check((not changing or flow_change_available(state)) and (
                'migration' not in state['verified'] or state['choices']['migration']['mode']==(
                    'existing' if body['flow']=='v1' else 'new')),'SETUP_FLOW_ALREADY_SELECTED',409)
            if previous is None or changing:
                draft=state.pop('lan_draft',None)
                state['setup_flow']=body['flow']
                state['revision']+=1
        if draft:
            (self.installation.vault.root/(draft['ref']+'.json')).unlink(missing_ok=True)
        return self.installation.public()

    def confirm_initial_owner(self, env, response):
        result=self._check('initial_owner',env,response)
        subject=result.get('subject')
        check(isinstance(subject,str) and 0<len(subject)<=256,'SETUP_OWNER_MISMATCH')
        with self.installation.transaction() as (db,s):
            check(s['owner'] in (None,subject) and s.get('owner_attempt')=='RESULT_UNCONFIRMED',
                  'SETUP_OWNER_MISMATCH',409)
            s.update(owner=subject,owner_attempt='CONFIRMED',password_hash=None,password_salt=None,
                     revision=s['revision']+1)
            db.execute('DELETE FROM sessions WHERE secure=0')
        (self.installation.root/'initial-password.txt').unlink(missing_ok=True)

    def choose(self, body, *, before_save=None):
        check(isinstance(body,dict) and set(body)=={'section','mode','value','revision'}, 'SETUP_REQUEST_INVALID')
        section, mode, value = body['section'], body['mode'], body['value']
        check(section in SECTIONS and mode in ('existing','new') and isinstance(value,dict), 'SETUP_REQUEST_INVALID')
        if section=='https':
            check(set(value) in ({'origin'},{'origin','certificate'}),'SETUP_REQUEST_INVALID'); https_origin(value['origin'])
            check(value.get('certificate','private_ca') in ('private_ca','public_http','public_duckdns'),'SETUP_REQUEST_INVALID')
            check(mode=='new' or 'certificate' not in value,'SETUP_REQUEST_INVALID')
        elif section=='pocket':
            check(set(value)=={'issuer'},'SETUP_REQUEST_INVALID'); https_origin(value['issuer'])
        elif section=='google':
            check(not value,'SETUP_REQUEST_INVALID')
        else:
            check(not value or (mode=='existing' and set(value)=={'legacy_receive','legacy_stopped'} and
                  value['legacy_receive'] in ('from_now','v1_continue') and value['legacy_stopped'] is True),
                  'SETUP_REQUEST_INVALID')
        with self.installation.transaction() as (_, s):
            check(s['mode']=='setup' and type(body['revision']) is int and s['revision']==body['revision'], 'SETUP_REVISION_CONFLICT',409)
            check(s['owner'] is None or section in ('google','migration'), 'SETUP_IDENTITY_ALREADY_BOUND',409)
            if section=='migration' and s.get('setup_flow')=='v1':
                check(mode=='existing' and bool(value),'V1_RECEIVE_START_REQUIRED',409)
            if section!='https': check('https' in s['verified'], 'SETUP_HTTPS_NOT_VERIFIED',409)
            if before_save is not None: before_save()
            s['choices'][section] = dict(mode=mode, **value)
            for dependent in SECTIONS[SECTIONS.index(section):]: s['verified'].pop(dependent,None)
            s['revision'] += 1
        return self.installation.public()

    def verify(self, section, revision):
        check(section in SECTIONS, 'SETUP_REQUEST_INVALID')
        s = self.installation.snapshot()
        check(s['mode']=='setup' and type(revision) is int and s['revision']==revision, 'SETUP_REVISION_CONFLICT',409)
        check(section in s['choices'], 'SETUP_CHOICE_REQUIRED',409)
        if section!='https': check('https' in s['verified'], 'SETUP_HTTPS_NOT_VERIFIED',409)
        if section in ('google','migration'): check('pocket' in s['verified'] and s['owner'], 'SETUP_IDENTITY_REQUIRED',409)
        result=self._check(section,s['choices'][section],callbacks(s['choices']['https']['origin']))
        evidence={'checked_at':self.installation.clock()}
        if section=='pocket':
            check(isinstance(result.get('subject'),str) and 0<len(result['subject'])<=256, 'SETUP_OWNER_MISMATCH')
        if section=='google':
            from phase3.product_config import mailbox
            mailbox(result.get('mailbox'))
            check(isinstance(result.get('scopes'),list) and all(isinstance(x,str) for x in result['scopes']), 'SETUP_GOOGLE_SCOPES_INVALID')
            evidence.update(mailbox=result['mailbox'], scopes=result['scopes'],refresh_available=result.get('refresh_available') is True)
        with self.installation.transaction() as (db, current):
            check(current['revision']==revision and current['mode']=='setup','SETUP_REVISION_CONFLICT',409)
            if section=='pocket':
                check(current['owner'] in (None,result['subject']),'SETUP_OWNER_MISMATCH',403)
                current.update(owner=result['subject'],password_hash=None,password_salt=None)
                # HTTP bootstrap sessions may never resume after owner registration.
                db.execute('DELETE FROM sessions WHERE secure=0')
            current['verified'][section]=evidence; current['revision']+=1
        if section=='pocket': (self.installation.root/'initial-password.txt').unlink(missing_ok=True)
        return self.installation.public()

    def google_client(self, body):
        from phase3.first_setup_checks import validate_google_client
        check(isinstance(body,dict) and set(body)=={'client','revision'}, 'SETUP_REQUEST_INVALID')
        s=self.installation.snapshot()
        check(s['mode']=='setup' and s['owner'] and 'pocket' in s['verified'] and 'google' in s['choices'], 'SETUP_IDENTITY_REQUIRED',409)
        check(type(body['revision']) is int and body['revision']==s['revision'], 'SETUP_REVISION_CONFLICT',409)
        validate_google_client(body['client'],callbacks(s['choices']['https']['origin'])['google'])
        ref=self.installation.vault.publish(body['client'])
        with self.installation.transaction() as (_, current):
            check(current['revision']==s['revision'],'SETUP_REVISION_CONFLICT',409)
            current['choices']['google']['client_ref']=ref
            current['verified'].pop('google',None); current['revision']+=1
        return self.installation.public()

    def finish(self, revision):
        s=self.installation.snapshot()
        check(s['mode']=='setup' and type(revision) is int and s['revision']==revision, 'SETUP_REVISION_CONFLICT',409)
        check(s['owner'] and all(k in s['verified'] for k in SECTIONS), 'SETUP_STEPS_INCOMPLETE',409)
        # This adapter must check the original host permit, applied settings,
        # legacy retirement and disabled sending. It cannot mint a permit.
        self._check('normal_ready',s)
        with self.installation.transaction() as (db,current):
            check(current['revision']==revision,'SETUP_REVISION_CONFLICT',409)
            current.update(mode='normal',completed_at=self.installation.clock(),revision=revision+1)
            db.execute('DELETE FROM sessions')
        return self.installation.public()
