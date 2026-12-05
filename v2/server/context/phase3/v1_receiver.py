"""Reuse pinned v1 receiver on copied state and DB-owned configuration only.

Private files and runtime directories must be outside the project. Construction
and migration never contact IMAP/Google/ntfy/Drive. A deployment-owned gate and
explicit network approval are mandatory before real receiving can start.
"""
from contextlib import closing,contextmanager,redirect_stdout,ExitStack
import configparser
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import tempfile
from types import SimpleNamespace

from phase3.gmail_registration import CredentialGenerations
from phase3.mail_settings import secret_identity
from phase3.product_config import ProductConfigError,ProductConfiguration,require,identifier,mailbox
from phase3.receive_profiles import OPTIONS

ROOT=Path(__file__).resolve().parents[1]
VENDOR=ROOT/'vendor/gmail_bridge_v1'
ENGINE_LOCK=threading.RLock()


def make_imap_transport(config,tls):
    if tls=='starttls':return engine('main').make_imap(config)
    require(tls=='implicit','MAIL_SERVER_METHOD_UNSUPPORTED')
    from phase3.mail_connections import implicit_imap_adapter
    return implicit_imap_adapter(engine('imap_client').ImapClient,config)


def engine(name):
    # v1 uses the absolute 'app' namespace. The receiver owns a separate process.
    loaded=sys.modules.get('app')
    require(not loaded or Path(loaded.__file__).resolve()==VENDOR/'app/__init__.py','V1_NAMESPACE_CONFLICT')
    if str(VENDOR) not in sys.path:sys.path.insert(0,str(VENDOR))
    return importlib.import_module('app.'+name)


@contextmanager
def attributes(module,**changes):
    old={key:getattr(module,key) for key in changes}
    try:
        for key,value in changes.items():setattr(module,key,value)
        yield
    finally:
        for key,value in old.items():setattr(module,key,value)


class Quiet:
    def write(self,value):return len(value)
    def flush(self):pass


def private_directory(path):
    path=Path(path).absolute()
    require(not path.resolve().is_relative_to(ROOT),'RECEIVE_STORAGE_INSIDE_PROJECT')
    CredentialGenerations(path)  # Owner/mode/ACL/link checks reused.
    return path


def read_copy(root,name):
    root=Path(root).resolve(strict=True);path=root/name
    require(not path.is_symlink() and path.resolve(strict=True).is_relative_to(root),'V1_COPY_PATH_UNSAFE')
    require(path.is_file() and path.stat().st_size<=1048576,'V1_COPY_INVALID')
    return path.read_bytes()


def validate_ini(config,root):
    module=engine('config')
    def resolve(value):
        p=Path(value)
        if not p.is_absolute():p=Path(root)/p
        require(not p.is_symlink() and p.resolve().is_relative_to(Path(root).resolve()),'V1_COPY_PATH_UNSAFE')
        return p
    with ENGINE_LOCK,attributes(module,read_config=lambda *a,**k:config,runtime_path=resolve):
        return module.load_config()


def source_identity(receiver,gmail):
    return {'imap':{k:receiver['imap'][k] for k in ('host','port','tls','auth','username','mailbox')},
            'gmail':gmail['mailbox']}


def source_key(identity):
    """Ownership follows the IMAP mailbox, never a Gmail destination or password."""
    s=identity['imap']
    return (s['host'].casefold(),s['port'],s['username'],s['mailbox'])


def source_lock_names(identity):
    return {hashlib.sha256(json.dumps(identity['imap'],sort_keys=True).encode()).hexdigest()+'.lock',
            'source-'+hashlib.sha256(json.dumps(source_key(identity)).encode()).hexdigest()+'.lock'}


@contextmanager
def copied_database(root):
    state=engine('state');root=Path(root).resolve()
    def resolve(value):
        path=Path(value)
        path=(path if path.is_absolute() else root/path).resolve()
        require(path.is_relative_to(root),'RECEIVE_STATE_PATH_UNSAFE')
        return path
    with ENGINE_LOCK,attributes(state,DB_PATH=Path('data/state.db'),runtime_path=resolve):
        conn=state.connect()  # Never create/init; v1 migrations affect COPY only.
    try:yield conn
    finally:conn.close()


def copy_legacy_state(source, target, mailbox):
    """Copy an SQLite snapshot without opening the source for writes."""
    source,target=Path(source),Path(target)
    require(source.is_file() and not any(p.is_symlink() for p in (source,*source.parents)),
            'V1_STATE_COPY_REQUIRED')
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as old, \
            closing(sqlite3.connect(target/'data/state.db')) as new:
        old.backup(new)
    (target/'data/state.db').chmod(0o600)
    with copied_database(target) as db:
        require(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','V1_STATE_COPY_INVALID')
        row=engine('state').get_mailbox_state(db,mailbox)
        require(row is not None and row[0].isdigit() and int(row[0])>0,'V1_STATE_COPY_INVALID')
        uncertain=db.execute("""SELECT 1 FROM messages WHERE mailbox=? AND uidvalidity=? AND (
            status NOT IN ('imported','drive_fallback','ignored','gmail_imported_pending','fallback_gmail_imported_pending')
            OR (status IN ('gmail_imported_pending','fallback_gmail_imported_pending') AND
                COALESCE(gmail_message_id,'')='')) LIMIT 1""",(mailbox,row[0])).fetchone()
        require(uncertain is None,'V1_STATE_RECORD_REVIEW_REQUIRED')
        return row[0]


class ReceiverSecrets(CredentialGenerations):
    def load(self,ref):
        identifier(ref);path=self.root/(ref+'.json');self._check(path)
        require(path.stat().st_size<=65536,'RECEIVE_SECRET_INVALID')
        return json.loads(path.read_bytes())
    def token_path(self,ref):
        token=self.load(ref)
        require(all(isinstance(token.get(k),str) and bool(token[k]) for k in ('client_id','client_secret','refresh_token')),
                'RECEIVE_OAUTH_INVALID')
        return self.root/(ref+'.json')

    def client(self,kind,ref,gmail_mailbox,*,diagnostic=None):
        """Let v1 refresh a scratch copy; publish only after successful validation.

        v1 SDK writes token_file in-place. Never let it truncate the active copy.
        Same-ref OAuth/Drive refresh is serialized across receiver processes.
        """
        require(kind in ('gmail','drive'),'RECEIVE_CLIENT_INVALID')
        path=self.token_path(ref)
        with file_lock(self.root/('oauth-'+ref+'.lock')):
            before=path.read_bytes();old=json.loads(before)
            fd,name=tempfile.mkstemp(prefix='.oauth-stage-',suffix='.json',dir=self.root)
            stage=Path(name)
            try:
                with os.fdopen(fd,'wb') as f:f.write(before);f.flush();os.fsync(f.fileno())
                module=engine('gmail_client' if kind=='gmail' else 'drive_client')
                port=module.GmailClient(stage) if kind=='gmail' else module.DriveClient(stage)
                # New Web grants use gmail.modify + drive.file, not v1's broad
                # mail.google.com scope. Refresh only the actually granted set.
                scopes=old.get('scopes',module.SCOPES)
                require(isinstance(scopes,list) and scopes and all(isinstance(s,str) for s in scopes),'RECEIVE_OAUTH_INVALID')
                with ENGINE_LOCK,attributes(module,SCOPES=scopes):
                    if diagnostic:diagnostic.call('GOOGLE','AUTHENTICATE',port.connect)
                    else:port.connect()
                if kind=='gmail':
                    request=port.service.users().getProfile(userId='me')
                    actual=(diagnostic.call('GMAIL','PROFILE',request.execute) if diagnostic else request.execute())['emailAddress']
                    require(actual.casefold()==gmail_mailbox.casefold(),'RECEIVE_GMAIL_IDENTITY_MISMATCH')
                raw=stage.read_bytes();new=json.loads(raw)
                require(all(new.get(k)==old.get(k) for k in ('client_id','client_secret')) and
                        isinstance(new.get('refresh_token'),str) and bool(new['refresh_token']),'RECEIVE_OAUTH_INVALID')
                self._check(path);require(path.read_bytes()==before,'RECEIVE_OAUTH_CONCURRENT_CHANGE')
                if raw!=before:
                    with stage.open('r+b') as f:f.flush();os.fsync(f.fileno())
                    self._check(stage);os.replace(stage,path)
                    if os.name=='posix':
                        directory=os.open(self.root,os.O_RDONLY)
                        try:os.fsync(directory)
                        finally:os.close(directory)
                port.token_file=path
                return port
            finally:stage.unlink(missing_ok=True)


@contextmanager
def file_lock(path):
    require(not path.is_symlink(),'RECEIVE_LOCK_UNSAFE')
    fd=os.open(path,os.O_CREAT|os.O_RDWR,0o600);stream=os.fdopen(fd,'r+b')
    try:
        if path.stat().st_size==0:stream.write(b'0');stream.flush()
        stream.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:stream.close()


class ReceiverMigration:
    def __init__(self,settings_factory,vault,secrets,state_root,*,notification_secrets=None):
        self.factory,self.vault,self.secrets=settings_factory,vault,secrets
        self.notification_secrets=notification_secrets
        self.root=private_directory(state_root)

    def status(self,migration_id):
        identifier(migration_id)
        with closing(self.factory()) as store:
            store.db.execute('''CREATE TABLE IF NOT EXISTS product_receive_migrations(
                id TEXT PRIMARY KEY,account TEXT UNIQUE NOT NULL,state TEXT NOT NULL,
                settings_revision INTEGER,state_ref TEXT,identity TEXT,error TEXT)''')
            row=store.db.execute('SELECT * FROM product_receive_migrations WHERE id=?',(migration_id,)).fetchone()
            return dict(row) if row else None

    def import_once(self,migration_id,source_root,*,account_id,gmail_id,gmail_mailbox):
        identifier(account_id);identifier(gmail_id);mailbox(gmail_mailbox)
        previous=self.status(migration_id)  # Check BEFORE touching the old files.
        if previous:
            require(previous['state']=='IMPORTED','V1_IMPORT_REVIEW_REQUIRED')
            require(previous['account']==account_id and json.loads(previous['identity'])['gmail']==gmail_mailbox,'V1_IMPORT_CONFLICT')
            return previous
        with closing(self.factory()) as store,store.transaction():
            require(not store.db.execute('SELECT 1 FROM product_receive_migrations WHERE account=?',(account_id,)).fetchone(),
                    'V1_IMPORT_ALREADY_RECORDED')
            store.db.execute('INSERT INTO product_receive_migrations(id,account,state) VALUES(?,?,?)',
                             (migration_id,account_id,'COPYING'))
        try:
            root=Path(source_root).resolve(strict=True)
            raw=read_copy(root,'config.ini');parser=configparser.ConfigParser(interpolation=None)
            parser.read_string(raw.decode('utf-8-sig'));require(not parser.defaults(),'V1_DEFAULTS_REQUIRE_REVIEW')
            allowed={s:set(keys) for s,keys in OPTIONS.items()}
            allowed['imap']|={'host','port','user','password','mailbox','label'}
            allowed['gmail']|={'token_file'};allowed['notification']|={'token','sender_filter_file'}
            require(set(parser.sections())<=set(allowed) and all(set(parser[s])<=allowed[s] for s in parser.sections()),
                    'V1_OPTIONS_REQUIRE_REVIEW')
            validate_ini(parser,root)
            token_raw=read_copy(root,parser.get('gmail','token_file',fallback='token.json'))
            token=json.loads(token_raw)
            require(all(isinstance(token.get(k),str) and token[k] for k in ('client_id','client_secret','refresh_token')),
                    'RECEIVE_OAUTH_INVALID')
            imap={'host':parser['imap']['host'],'port':parser.getint('imap','port',fallback=143),'tls':'starttls',
                  'auth':'password','username':parser['imap']['user'],'mailbox':parser.get('imap','mailbox',fallback='INBOX'),
                  'credential_ref':'pending'}
            options={s:{k:v for k,v in parser[s].items() if k in OPTIONS[s]} for s in parser.sections()}
            filters={}
            if parser.getboolean('notification','enabled',fallback=False) and parser.get('notification','sender_filter_mode',fallback='off')!='off':
                f=configparser.ConfigParser(interpolation=None)
                f.read_string(read_copy(root,parser.get('notification','sender_filter_file',fallback='notification_senders.ini')).decode('utf-8-sig'))
                filters={s:dict(f[s]) for s in f.sections()}
            profile_ref='receiver-'+account_id
            with closing(self.factory()) as store:
                current=store.current();data=copy.deepcopy(current['settings']) or dict(schema_version=1,revision=0,operating_mode='receive_only',
                    mail_accounts={},gmail_accounts={},reply_labels={})
                require(account_id not in data['mail_accounts'],'V1_ACCOUNT_EXISTS')
                existing=data['gmail_accounts'].get(gmail_id)
                require(not existing or existing['mailbox']==gmail_mailbox,'V1_GMAIL_CONFLICT')
                # Copied authorized-user token remains private, never claims fresh API verification.
                oauth_ref=self.secrets.publish(token)
                ntfy=parser.get('notification','token',fallback='')
                ntfy_ref=(self.notification_secrets or self.secrets).publish({'kind':'ntfy','value':ntfy}) if ntfy else None
                imap['credential_ref']=self.vault.publish_password(secret_identity(account_id,'imap',imap),parser['imap']['password'])
                data['gmail_accounts'].setdefault(gmail_id,{'mailbox':gmail_mailbox,'authorization_ref':oauth_ref})
                receiver=dict(authority='managed',profile_ref=profile_ref,imap=imap,gmail_account_id=gmail_id,
                              label_name=parser.get('imap','label',fallback='').strip() or parser['imap']['user'])
                data.setdefault('receive_profiles',{})[profile_ref]=dict(engine='gmail_bridge_v1_1_1',options=options,
                    oauth_ref=oauth_ref,notification_token_ref=ntfy_ref,sender_filters=filters)
                data['mail_accounts'][account_id]=dict(display_name=imap['username'],address=imap['username'],enabled=True,
                    delivery_revision=1,receive=receiver,smtp=None,history=None)
                data['revision']=current['saved_revision']+1
                data['operating_mode']='both' if any(a['enabled'] and a['smtp'] for a in data['mail_accounts'].values()) else 'receive_only'
                ProductConfiguration.from_dict(data)
                state_ref='state-'+os.urandom(12).hex();target=self.root/state_ref
                target.mkdir(mode=0o700);(target/'data').mkdir(mode=0o700)
                source=Path(root/'data/state.db')
                require(source.is_file() and not source.is_symlink() and source.resolve().is_relative_to(root),'V1_STATE_COPY_INVALID')
                with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target/'data/state.db')) as dst:
                    src.backup(dst)
                (target/'data/state.db').chmod(0o600)
                with copied_database(target) as db:
                    engine('state').require_initialized(db,imap['mailbox'])
                    require(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','V1_STATE_COPY_INVALID')
                # Persist snapshot AND import-complete marker in one settings transaction.
                candidate=ProductConfiguration.from_dict(data)
                from phase3.product_config import validate_successor
                with store.transaction():
                    require(store.status()['saved_revision']==current['saved_revision'],'SETTINGS_REVISION_CONFLICT')
                    if current['settings']:validate_successor(ProductConfiguration.from_dict(current['settings']),candidate)
                    store.db.execute('INSERT INTO product_revisions VALUES(?,?)',(data['revision'],candidate._snapshot))
                    if current['saved_revision']:store.db.execute('UPDATE product_head SET saved=?',(data['revision'],))
                    else:store.db.execute('INSERT INTO product_head VALUES(1,?,0)',(data['revision'],))
                    store.db.execute('UPDATE product_receive_migrations SET state=?,settings_revision=?,state_ref=?,identity=?,error=NULL WHERE id=?',
                        ('IMPORTED',data['revision'],state_ref,json.dumps(source_identity(receiver,data['gmail_accounts'][gmail_id]),sort_keys=True),migration_id))
            return self.status(migration_id)
        except Exception:
            with closing(self.factory()) as store:
                store.db.execute("UPDATE product_receive_migrations SET state='FAILED',error='V1_IMPORT_FAILED' WHERE id=?",(migration_id,))
            raise ValueError('V1_IMPORT_FAILED') from None


class OwnershipGate:
    """Deployment verifier must prove v1 stopped AND prevented from auto-restarting.

    A copied DB or a lock in a different folder cannot prove that old v1 stopped.
    No browser-controlled boolean is accepted as this verifier.
    """
    def __init__(self,lock_root,legacy_stopped):
        self.root=private_directory(lock_root);self.verify=legacy_stopped
    @contextmanager
    def acquire(self,identity):
        require(callable(self.verify) and self.verify(identity) is True,'LEGACY_RECEIVER_STILL_ACTIVE')
        # Same IMAP source must share a lock even if the proposed Gmail differs.
        # Preserve the existing recovery/backup lock as well as a normalized
        # cross-account lock. Old backup tools must still exclude this Worker.
        names=source_lock_names(identity)
        with ExitStack() as locks:
            for name in sorted(names):locks.enter_context(file_lock(self.root/name))
            require(self.verify(identity) is True,'LEGACY_RECEIVER_STILL_ACTIVE')
            yield


class ReceiveWorker:
    def __init__(self,migration,vault,secrets,ownership,*,ports_factory=None,allow_network=False,notification_secrets=None):
        self.migration,self.vault,self.secrets,self.gate=migration,vault,secrets,ownership
        self.ports_factory,self.allow_network=ports_factory,allow_network
        self.notification_secrets=notification_secrets or secrets
        self.initialization_gate=ownership

    def initialize_account(self,account_id,*,existing_mail,expected_revision=None):
        """Explicit first init only. IMAP discovery; never imports into Gmail.

        existing_mail='all' imports existing UIDs on subsequent cycles;
        'from_now' marks the discovered UIDs ignored, as the v1 init did.
        A failed or existing record is never retried/reinitialized implicitly.
        """
        from phase3.receive_policy import validate_policy,ignored_initial_uids
        identifier(account_id);policy=validate_policy(existing_mail)
        with closing(self.migration.factory()) as store:
            version=store.status()['requested_revision'];require(version>0,'SETTINGS_NOT_REQUESTED')
            require(expected_revision is None or version==expected_revision,'SETTINGS_REVISION_CONFLICT')
            snapshot=store.snapshot(version);require(account_id in snapshot.selected_accounts('receive'),'RECEIVE_NOT_ENABLED')
        data=snapshot.to_dict();r=data['mail_accounts'][account_id]['receive'];gmail=data['gmail_accounts'][r['gmail_account_id']]
        identity=source_identity(r,gmail)
        # A different Gmail target receives a new checkpoint DB; archived state
        # remains intact even when switching back to a previously used mailbox.
        mid='new-'+account_id if len(account_id)<=60 else 'new-'+hashlib.sha256(account_id.encode()).hexdigest()[:48]
        previous=self.migration.status(mid)  # Create metadata table, without connecting.
        if previous and previous['state']=='ARCHIVED':
            mid='new-'+hashlib.sha256((account_id+json.dumps(identity,sort_keys=True)+str(version)).encode()).hexdigest()[:48]
        with self.initialization_gate.acquire(identity),ENGINE_LOCK:
            with closing(self.migration.factory()) as store,store.transaction():
                require(store.status()['requested_revision']==version and
                        (expected_revision is None or store.status()['saved_revision']==version),'SETTINGS_REVISION_CONFLICT')
                require(not store.db.execute('SELECT 1 FROM product_receive_migrations WHERE account=? OR id=?',(account_id,mid)).fetchone(),'RECEIVE_ACCOUNT_ALREADY_INITIALIZED')
                for record in store.db.execute("SELECT identity FROM product_receive_migrations WHERE identity IS NOT NULL AND state!='ARCHIVED'"):
                    require(source_key(json.loads(record['identity']))!=source_key(identity),'RECEIVE_SOURCE_DUPLICATE')
                store.db.execute('INSERT INTO product_receive_migrations(id,account,state,identity) VALUES(?,?,?,?)',
                                 (mid,account_id,'INITIALIZING',json.dumps(identity,sort_keys=True)))
            imap=None
            try:
                root=self.migration.root/('state-'+os.urandom(12).hex());root.mkdir(mode=0o700);(root/'data').mkdir(mode=0o700)
                c=self.render(snapshot,account_id,root)
                require(self.ports_factory is not None or self.allow_network,'RECEIVE_NETWORK_NOT_APPROVED')
                imap=self.ports_factory(c,gmail['mailbox']).imap if self.ports_factory else make_imap_transport(c,r['imap']['tls'])
                imap.connect();validity=imap.select_mailbox(r['imap']['mailbox'],readonly=True)
                require(str(validity).isdigit() and int(validity)>0,'RECEIVE_UIDVALIDITY_INVALID')
                if policy['mode']=='v1_continue':
                    from phase3.first_setup import private
                    layout=self.migration.root/('legacy-'+account_id)
                    identity_file=layout/'identity.json'
                    require(identity_file.is_file(),'V1_STATE_COPY_REQUIRED')
                    require(json.loads(private(identity_file).read_bytes())==identity,'V1_STATE_SOURCE_MISMATCH')
                    source=layout/'state.db'
                    saved_validity=copy_legacy_state(source,root,r['imap']['mailbox'])
                    require(str(validity)==saved_validity,'V1_STATE_UIDVALIDITY_MISMATCH')
                else:
                    uids=ignored_initial_uids(imap,policy)
                    require(all(type(uid) is int and uid>0 for uid in uids),'RECEIVE_UID_INVALID')
                    state=engine('state')
                    with attributes(state,DB_PATH=root/'data/state.db',runtime_path=lambda p:Path(p)),closing(state.connect(create=True)) as db:
                        with db:
                            for uid in uids:
                                state.ensure_message(db,r['imap']['mailbox'],str(validity),uid,commit=False)
                                state.mark_ignored(db,r['imap']['mailbox'],str(validity),uid)
                            state.save_mailbox_state(db,r['imap']['mailbox'],str(validity))
                (root/'data/state.db').chmod(0o600)
                with closing(self.migration.factory()) as store,store.transaction():
                    require(store.status()['requested_revision']==version,'SETTINGS_REVISION_CONFLICT')
                    store.db.execute("UPDATE product_receive_migrations SET state='IMPORTED',settings_revision=?,state_ref=? WHERE id=?",(version,root.name,mid))
                return self.migration.status(mid)
            except Exception as error:
                reason=str(error) if isinstance(error,ProductConfigError) and str(error) in (
                    'V1_STATE_UIDVALIDITY_MISMATCH','V1_STATE_COPY_REQUIRED','V1_STATE_COPY_INVALID',
                    'V1_STATE_RECORD_REVIEW_REQUIRED','V1_STATE_SOURCE_MISMATCH') else 'RECEIVE_INIT_FAILED'
                with closing(self.migration.factory()) as store:
                    store.db.execute("UPDATE product_receive_migrations SET state='FAILED',error=? WHERE id=?",(reason,mid))
                raise ValueError(reason) from None
            finally:
                if imap is not None:imap.close()

    def render(self,snapshot,account_id,workdir):
        data=snapshot.to_dict();account=data['mail_accounts'][account_id];r=account['receive'];s=r['imap']
        p=data.get('receive_profiles',{}).get(r['profile_ref']);require(p,'RECEIVE_PROFILE_MISSING')
        c=configparser.ConfigParser(interpolation=None);c.read_dict(copy.deepcopy(p['options']))
        for section in ('imap','gmail','notification','drive'):
            if not c.has_section(section):c.add_section(section)
        c['imap'].update(host=s['host'],port=str(s['port']),user=s['username'],mailbox=s['mailbox'],label=r['label_name'],
            password=self.vault.resolve_password(s['credential_ref'],secret_identity(account_id,'imap',s)))
        # Paths resolve from v2-owned immutable refs, never from the old INI.
        c['gmail']['token_file']=str(self.secrets.token_path(p['oauth_ref']))
        c['notification']['token']=self.notification_secrets.load(p['notification_token_ref'])['value'] if p['notification_token_ref'] else ''
        filters=configparser.ConfigParser(interpolation=None);filters.read_dict(p['sender_filters'])
        filter_path=Path(workdir)/('notification_senders-'+str(data['revision'])+'.ini')
        if not filter_path.exists():
            with filter_path.open('x',encoding='utf-8') as f:filters.write(f)
            filter_path.chmod(0o600)
        c['notification']['sender_filter_file']=str(filter_path)
        # load_config's local path check must permit our protected token directory.
        module=engine('config')
        allowed={Path(c['gmail']['token_file']).resolve(),filter_path.resolve()}
        def resolve(value):
            path=Path(value).resolve();require(path in allowed,'RECEIVE_PATH_UNSAFE');return path
        with ENGINE_LOCK,attributes(module,read_config=lambda *a,**k:c,runtime_path=resolve):return module.load_config()

    def cycle_all(self,migration_ids,*,due_accounts=None):
        """One frozen settings boundary, independent DBs, no implicit enrollment.

        A missing/failed enrollment or duplicate source holds the batch before
        any ports are constructed. No first account can acknowledge the others.
        """
        results={};version=0
        try:
            require(isinstance(migration_ids,(list,tuple)) and 0<len(migration_ids)<=64 and
                    len(set(migration_ids))==len(migration_ids),'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
            with closing(self.migration.factory()) as store:
                version=store.status()['requested_revision'];require(version>0,'SETTINGS_NOT_REQUESTED')
                snapshot=store.snapshot(version)
            selected=set(snapshot.selected_accounts('receive'));records={};sources=set();roots=set();profiles=set()
            due=selected if due_accounts is None else set(due_accounts)
            require(due<=selected,'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
            for mid in migration_ids:
                record=self.migration.status(mid)
                require(record and record['state']=='IMPORTED','V1_IMPORT_INCOMPLETE')
                key=record['account'];require(key not in records,'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
                records[key]=(mid,record)
            require(selected<=set(records),'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
            data=snapshot.to_dict()
            # Validate every enabled account locally before receiving any mail.
            for key in sorted(selected):
                _,record=records[key];identity=json.loads(record['identity'])
                receiver=data['mail_accounts'][key]['receive'];gmail=data['gmail_accounts'][receiver['gmail_account_id']]
                require(receiver['profile_ref'] not in profiles,'RECEIVE_PROFILE_SHARED');profiles.add(receiver['profile_ref'])
                require(source_identity(receiver,gmail)==identity,'RECEIVER_STATE_REBIND_REQUIRED')
                require(source_key(identity) not in sources,'RECEIVE_SOURCE_DUPLICATE');sources.add(source_key(identity))
                root=self._state_root(record);require(root not in roots,'RECEIVE_STATE_DUPLICATE');roots.add(root)
                with copied_database(root) as db:engine('state').require_initialized(db,receiver['imap']['mailbox'])
                require(self.gate.verify(identity) is True,'LEGACY_RECEIVER_STILL_ACTIVE')
                with ENGINE_LOCK:self.render(snapshot,key,root)
            for key in sorted(due):
                result=self._cycle(records[key][0],snapshot=snapshot,acknowledge=False)
                results[key]=result
                if result['state'] in ('HELD','RETRY_WAIT'):
                    batch=self._batch_result(result['state'],results,result['reason'])
                    if result.get('diagnostic'):batch['diagnostic']=result['diagnostic']
                    return batch
            with closing(self.migration.factory()) as store:
                store.apply_configuration(version,lambda _:None,components=('receive',))
            state='DISABLED' if not selected else ('RETRY_PENDING' if any(r['state']=='RETRY_PENDING' for r in results.values()) else 'COMPLETE')
            return self._batch_result(state,results,None)
        except Exception as error:
            from phase3.product_config import ProductConfigError
            if isinstance(error,ProductConfigError) and str(error)=='SETTINGS_REVISION_CONFLICT':
                return self._batch_result('RETRY_WAIT',results,'SETTINGS_CHANGED')
            reason=str(error) if isinstance(error,ProductConfigError) and str(error) in {
                'SETTINGS_NOT_REQUESTED','V1_IMPORT_INCOMPLETE','LEGACY_RECEIVER_STILL_ACTIVE',
                'RECEIVER_STATE_REBIND_REQUIRED','RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW',
                'RECEIVE_SOURCE_DUPLICATE','RECEIVE_STATE_DUPLICATE','RECEIVE_PROFILE_SHARED'} else 'RECEIVE_REVIEW_REQUIRED'
            with closing(self.migration.factory()) as store:
                if version and store.status()['requested_revision']==version:
                    store.db.execute("UPDATE product_consumers SET attempted=?,error='APPLY_FAILED' WHERE component='receive'",(version,))
            return self._batch_result('HELD',results,reason)

    @staticmethod
    def _batch_result(state,results,reason):
        return dict(state=state,reason=reason,accounts=results,
                    pending_messages=sum(r.get('pending_messages',0) for r in results.values()),
                    pending_notifications=sum(r.get('pending_notifications',0) for r in results.values()))

    def _state_root(self,record):
        identifier(record['state_ref']);root=self.migration.root/record['state_ref']
        require(not root.is_symlink() and not (root/'data').is_symlink() and
                not (root/'data/state.db').is_symlink() and (root/'data/state.db').is_file(), 'RECEIVE_STATE_MISSING')
        CredentialGenerations(root);directory=CredentialGenerations(root/'data');directory._check(root/'data/state.db')
        return root

    def cycle(self,migration_id):
        # Legacy deployment keeps its explicit one-account guard.
        return self._cycle(migration_id)

    def _cycle(self,migration_id,*,snapshot=None,acknowledge=True):
        result={'state':'HELD','reason':None}
        from phase3.receive_diagnostics import Diagnostic
        diagnostic=None
        try:
            record=self.migration.status(migration_id);require(record and record['state']=='IMPORTED','V1_IMPORT_INCOMPLETE')
            root=self._state_root(record);identity=json.loads(record['identity']);key=record['account']
            diagnostic=Diagnostic(key)
            uncertain=root/'receive-result-unknown.json'
            require(not uncertain.exists() and not uncertain.is_symlink(),'RECEIVE_RESULT_UNKNOWN')
            with closing(self.migration.factory()) as store:
                requested=store.status()['requested_revision']
                require(requested>0,'SETTINGS_NOT_REQUESTED')
                if snapshot is not None:require(requested==snapshot.to_dict()['revision'],'SETTINGS_REVISION_CONFLICT')
                if key not in store.snapshot(requested).selected_accounts('receive'):
                    require(not store.snapshot(requested).selected_accounts('receive'),'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
                    store.apply_configuration(requested,lambda _:None,components=('receive',))
                    return {'state':'DISABLED','reason':None}
                if snapshot is None:
                    require(set(store.snapshot(requested).selected_accounts('receive'))=={key},'RECEIVE_ACCOUNT_SET_REQUIRES_REVIEW')
            with self.gate.acquire(identity),ENGINE_LOCK:
                with closing(self.migration.factory()) as store:
                    version=snapshot.to_dict()['revision'] if snapshot is not None else store.status()['requested_revision']
                    require(version>0 and store.status()['requested_revision']==version,'SETTINGS_REVISION_CONFLICT')
                    snapshot=snapshot or store.snapshot(version)
                    if key not in snapshot.selected_accounts('receive'):return {'state':'DISABLED','reason':None}
                    data=snapshot.to_dict();receiver=data['mail_accounts'][key]['receive'];gmail=data['gmail_accounts'][receiver['gmail_account_id']]
                    require(source_identity(receiver,gmail)==identity,'RECEIVER_STATE_REBIND_REQUIRED')
                    c=self.render(snapshot,key,root)
                require(self.ports_factory is not None or self.allow_network,'RECEIVE_NETWORK_NOT_APPROVED')
                main=engine('main');notification=engine('notification_service');state=engine('state')
                if self.ports_factory:ports=self.ports_factory(c,gmail['mailbox'])
                else:
                    profile=data['receive_profiles'][receiver['profile_ref']]
                    g=self.secrets.client('gmail',profile['oauth_ref'],gmail['mailbox'],diagnostic=diagnostic)
                    ports=SimpleNamespace(imap=make_imap_transport(c,receiver['imap']['tls']),gmail=g,drive=None,
                        ntfy=notification.make_ntfy_client(c) if c.notification_settings.enabled else None)
                require(getattr(ports.gmail,'mailbox',gmail['mailbox'])==gmail['mailbox'],'RECEIVE_GMAIL_IDENTITY_MISMATCH')
                ports.imap=diagnostic.proxy(ports.imap,'IMAP',{
                    'connect':('CONNECT_TLS_LOGIN',False),'select_mailbox':('SELECT',False),
                    'search_all_uids':('SEARCH',False),'fetch_raw':('FETCH',False),'is_seen':('FLAGS',False)})
                ports.gmail=diagnostic.proxy(ports.gmail,'GMAIL',{
                    'import_message':('IMPORT',True),'apply_source_label':('LABEL',False),
                    'get_or_create_label':('LABEL',False),
                    'mark_unread':('FLAGS',False)})
                box=receiver['imap']['mailbox'];worker=self
                class GuardedImap:
                    checked=False
                    def __getattr__(self,key):return getattr(ports.imap,key)
                    def select_mailbox(self,mailbox,readonly=True):
                        validity=ports.imap.select_mailbox(mailbox,readonly=readonly)
                        with copied_database(root) as db:
                            state.require_initialized(db,mailbox)
                            require(str(state.get_mailbox_state(db,mailbox)[0])==str(validity),'RECEIVE_UIDVALIDITY_CHANGED')
                        if acknowledge:
                            with closing(worker.migration.factory()) as store:
                                store.apply_configuration(version,lambda _:None,components=('receive',))
                        self.checked=True
                        return validity
                guarded=GuardedImap()
                def resolve(value):
                    path=Path(value)
                    path=(path if path.is_absolute() else root/path).resolve()
                    require(path.is_relative_to(root) or path==Path(c['gmail']['token_file']).resolve(),'RECEIVE_PATH_UNSAFE')
                    return path
                def drive(_):
                    value=ports.drive
                    if value is None:
                        require(self.ports_factory is None and self.allow_network,'RECEIVE_DRIVE_UNAVAILABLE')
                        profile=data['receive_profiles'][receiver['profile_ref']]
                        value=self.secrets.client('drive',profile['oauth_ref'],gmail['mailbox'],diagnostic=diagnostic)
                    return diagnostic.proxy(value,'DRIVE',{'get_or_create_folder':('UPLOAD',True),'upload_file':('UPLOAD',True)})
                notify_mail=c.get('notification','notify_mail',fallback='true')=='true'
                notify_errors=c.get('notification','notify_errors',fallback='true')=='true'
                original_queue=main.queue_notification
                original_system=main.send_system_notification
                # Keep the original command_run, retries, backups, UID filtering,
                # import/finalization, pending notifications and Drive fallback.
                # Preserve v1's 10s/30s IMAP retries but make their waits stoppable.
                original_imap_failure=main.handle_imap_connection_failure
                def retry_imap(imap,attempts=3):
                    last=None
                    for attempt in range(attempts):
                        try:imap.connect();return
                        except Exception as error:
                            last=error
                            try:imap.close()
                            except Exception:pass
                            if not diagnostic.failure or not diagnostic.failure['retryable']:raise
                            if attempt+1<attempts:
                                if getattr(worker,'retry_wait',threading.Event().wait)(10 if attempt==0 else 30):raise
                    raise last
                with redirect_stdout(Quiet()),attributes(state,DB_PATH=Path('data/state.db'),runtime_path=resolve),\
                     attributes(main,load_config=lambda:c,state_connect=state.connect,
                        connect_imap_with_retry=retry_imap,
                        # The common watchdog owns connection outage/recovery
                        # notifications; do not send a second v1 notification.
                        handle_imap_connection_failure=lambda *args:None if getattr(worker,'watchdog_notifications',False) else original_imap_failure(*args),
                        acquire_run_lock=lambda:SimpleNamespace(close=lambda:None),
                        make_imap=lambda _:guarded,make_gmail=lambda _:ports.gmail,
                        make_drive=drive,make_ntfy=lambda _:ports.ntfy,runtime_path=resolve,
                        queue_notification=lambda *a,**kw:original_queue(*a,**kw) if notify_mail else None,
                        send_system_notification=lambda *a,**kw:original_system(*a,**kw) if notify_errors else False,
                        send_pending_notifications=lambda db,*a,**kw:
                            notification.send_pending_notifications(db,c,config_loader=lambda:c) if notify_mail else {'sent':0,'failed':0}),\
                     attributes(notification,make_ntfy_client=lambda _:ports.ntfy):
                    main.command_run(SimpleNamespace(uid=None,dry_run=False),c)
                    if diagnostic.failure:
                        if diagnostic.failure['category']=='RESULT_UNKNOWN':
                            fd,name=tempfile.mkstemp(prefix='.receive-unknown-',dir=root)
                            try:
                                with os.fdopen(fd,'w',encoding='utf-8') as stream:
                                    json.dump(diagnostic.failure,stream);stream.flush();os.fsync(stream.fileno())
                                os.replace(name,root/'receive-result-unknown.json')
                            finally:Path(name).unlink(missing_ok=True)
                        result.update(state='RETRY_WAIT' if diagnostic.failure['retryable'] else 'HELD',
                            reason='RECEIVE_CONNECTION_RETRY' if diagnostic.failure['retryable'] else 'RECEIVE_REVIEW_REQUIRED',
                            diagnostic=diagnostic.failure)
                        return result
                    require(guarded.checked,'RECEIVE_CONNECT_FAILED')
                    # Original daily cleanup implementation, under the SAME owner lock.
                    from datetime import date
                    marker=root/'data/last_cleanup_date';today=date.today().isoformat()
                    if not marker.exists() or marker.read_text().strip()!=today:
                        main.command_cleanup.__wrapped__(SimpleNamespace(dry_run=False),c)
                        marker.write_text(today+'\n');marker.chmod(0o600)
                with copied_database(root) as db:
                    pending=db.execute("SELECT COUNT(*) FROM messages WHERE status NOT IN ('imported','drive_fallback','ignored')").fetchone()[0]
                    notification_pending=db.execute("SELECT COUNT(*) FROM notifications WHERE status IN ('pending','failed')").fetchone()[0]
                result={'state':'RETRY_PENDING' if pending else 'COMPLETE','reason':None,
                        'pending_messages':pending,'pending_notifications':notification_pending}
        except Exception as error:
            from phase3.product_config import ProductConfigError
            if isinstance(error,ProductConfigError) and str(error)=='SETTINGS_REVISION_CONFLICT' and not (diagnostic and diagnostic.failure):
                return dict(state='RETRY_WAIT',reason='SETTINGS_CHANGED',pending_messages=0,pending_notifications=0)
            reasons={'LEGACY_RECEIVER_STILL_ACTIVE','V1_IMPORT_INCOMPLETE','RECEIVER_STATE_REBIND_REQUIRED',
                     'RECEIVE_UIDVALIDITY_CHANGED','RECEIVE_NETWORK_NOT_APPROVED','SETTINGS_NOT_REQUESTED','RECEIVE_RESULT_UNKNOWN'}
            result['reason']=str(error) if isinstance(error,ProductConfigError) and str(error) in reasons else 'RECEIVE_REVIEW_REQUIRED'
            if diagnostic and diagnostic.failure:
                result.update(state='RETRY_WAIT' if diagnostic.failure['retryable'] else 'HELD',
                    reason='RECEIVE_CONNECTION_RETRY' if diagnostic.failure['retryable'] else result['reason'],
                    diagnostic=diagnostic.failure)
            with closing(self.migration.factory()) as store:
                requested=store.status()['requested_revision']
                if result['state']=='HELD' and requested and store.status()['consumers']['receive']['applied_revision']!=requested:
                    store.db.execute("UPDATE product_consumers SET attempted=?,error=? WHERE component='receive'",
                        (requested,'RECEIVER_STATE_REBIND_REQUIRED' if result['reason']=='RECEIVER_STATE_REBIND_REQUIRED' else 'APPLY_FAILED'))
        return result
