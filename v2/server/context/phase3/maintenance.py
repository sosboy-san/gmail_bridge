"""Stopped-owner maintenance. Archive, never erase SMTP delivery evidence."""
from contextlib import closing
import copy,hashlib,json,os,secrets,shutil,sqlite3,time
import base64,io,zipfile
from pathlib import Path
from phase3.errors import check,ApiError
from phase3.product_config import ProductConfiguration,feature_enabled
from phase3.first_setup import private,write_new
from phase3.v1_receiver import file_lock

class Maintenance:
    def __init__(self,root,manager,installation,legacy=None,local_login=None,clock=time.time,*,caddy=None):
        self.root=Path(root).absolute();self.manager=manager;self.installation=installation
        self.legacy,self.local_login,self.clock=legacy,local_login,clock
        self.caddy=caddy
        self.extension_clients=None
        self.extension_sessions=None
        self.https_change=None
        self.directory=self.root/'maintenance';self.directory.mkdir(mode=0o700,exist_ok=True)
        self.path=self.directory/'actions.sqlite'
        if not self.path.exists():write_new(self.path,'')
        with closing(self.connect()) as db:
            db.executescript('CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,operation TEXT,argument TEXT,revision INTEGER,expires REAL,state TEXT,result TEXT);')
    def connect(self):return sqlite3.connect(self.path,timeout=10)
    def stopped(self):
        with closing(self.manager.store_factory()) as store:current=store.current()
        for a in (current['settings'] or {}).get('mail_accounts',{}).values():
            check(not any(feature_enabled(a,r) for r in ('send','receive')),'MAINTENANCE_STOP_REQUIRED',409)
        for control in (self.manager.send_control,self.manager.receive_control):
            if control:
                state=control.status();check(not state['enabled'] and state['phase'] in ('WAITING','STOPPED','ERROR'),'MAINTENANCE_PROCESSING',409)
        path=self.root/'sending/inbox/inbox.sqlite'
        from phase3.eml_slot import EmlSlot
        check(not EmlSlot.pending_path(path.parent).exists() and not (path.parent/'eml.pending').exists(),
              'MAINTENANCE_SEND_REVIEW_REQUIRED',409)
        if path.exists():
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                retired=bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_retired'").fetchone())
                query="SELECT 1 FROM operations o WHERE worker_state NOT IN ('COMPLETED','FAILED','CANCELLED','EXPIRED')"
                if retired:query+=' AND NOT EXISTS(SELECT 1 FROM closed_retired r WHERE r.operation_id=o.operation_id)'
                check(not db.execute(query+' LIMIT 1').fetchone(),'MAINTENANCE_SEND_REVIEW_REQUIRED',409)
        return current
    def backups(self):
        results=[]
        for folder in sorted(self.directory.glob('backup-*'),reverse=True):
            if folder.is_symlink():continue
            path=folder/'manifest.json'
            try:
                value=json.loads(private(path).read_bytes());results.append(dict(id=folder.name,created_at=value['created_at'],revision=value['revision']))
            except (OSError,ValueError,ApiError):continue
        return results
    def backup(self):
        current=self.stopped();name='backup-'+secrets.token_hex(12);folder=self.directory/name;folder.mkdir(mode=0o700)
        files={}
        with closing(self.manager.store_factory()) as store:
            target=folder/'data/settings/settings.sqlite';target.parent.mkdir(mode=0o700,parents=True)
            with closing(sqlite3.connect(target)) as destination:store.db.backup(destination)
            target.chmod(0o600);files['settings/settings.sqlite']=hashlib.sha256(target.read_bytes()).hexdigest()
        # Each SQLite database uses SQLite's backup API, including WAL pages.
        # Runtime permission/sessions are deliberately not restored from backup.
        sources=[self.root/'settings',self.root/'states',self.root/'mail',self.root/'google',self.root/'sending',self.root/'install']
        for source in sources:
            if not source.exists():continue
            for path in source.rglob('*'):
                if not path.is_file() or path.is_symlink() or path.name.endswith(('-wal','-shm','.lock')):continue
                relative=path.relative_to(self.root);target=folder/'data'/relative;target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                if path.suffix in ('.sqlite','.db'):
                    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target)) as dst:src.backup(dst)
                    target.chmod(0o600)
                else:
                    if path.stat().st_size>104857600:raise ApiError(409,'BACKUP_FILE_TOO_LARGE')
                    shutil.copyfile(path,target);target.chmod(0o600)
                files[relative.as_posix()]=hashlib.sha256(target.read_bytes()).hexdigest()
        manifest=dict(schema=1,installation=self.installation.snapshot()['installation_id'],created_at=self.clock(),revision=current['saved_revision'],files=files)
        write_new(folder/'manifest.json',json.dumps(manifest,sort_keys=True))
        return dict(id=name,created_at=manifest['created_at'],revision=current['saved_revision'])
    def checked_backup(self,name):
        check(isinstance(name,str) and len(name)==31 and name.startswith('backup-') and all(c in '0123456789abcdef' for c in name[7:]),'BACKUP_INVALID')
        folder=self.directory/name;manifest=json.loads(private(folder/'manifest.json').read_bytes())
        check(manifest['installation']==self.installation.snapshot()['installation_id'],'BACKUP_INSTALLATION_MISMATCH',409)
        for relative,digest in manifest['files'].items():
            path=folder/'data'/relative
            check(path.absolute().is_relative_to((folder/'data').absolute()),'BACKUP_INVALID')
            check(hashlib.sha256(private(path).read_bytes()).hexdigest()==digest,'BACKUP_DAMAGED',409)
        return folder,manifest
    def status(self):
        legacy = self.legacy.status() if self.legacy else dict(detected=False)
        if legacy.get('valid'):
            with closing(self.manager.store_factory()) as store:
                settings = store.current()['settings'] or {}
            legacy['account_registered'] = any(
                account['address'].casefold() == legacy['address'].casefold()
                for account in settings.get('mail_accounts', {}).values()
            )
        installation = self.installation.snapshot()
        https = installation.get('choices', {}).get('https', {})
        origin = https.get('origin', '') if 'pocket' in installation.get('verified', {}) else ''
        https_details = self.https_status(installation)
        if origin and https_details:
            origin = https_details['origin']
        base_networks=None
        if self.local_login is not None and installation['mode']=='normal':
            from phase3.local_extension_login import local_networks
            base_networks=[str(item) for item in self.local_login.base_networks(
                local_networks(os.environ.get('BRIDGE_LOCAL_LOGIN_NETWORKS','')))]
        return dict(available=True,backups=self.backups(),legacy=legacy,local_base_networks=base_networks,
            https=https_details,
            extension_clients=self.extension_clients.status() if self.extension_clients else None,
            extension_sessions=self.extension_sessions.status() if self.extension_sessions else None,
            local_login_management_url=origin.rstrip('/')+'/manage/#maintenance' if origin.startswith('https://') else None,
            access_settings=self.local_login.access_settings() if self.local_login is not None and installation['mode']=='normal' else None,
            local_password_available=self.local_login is not None,
            local_username=self.local_login.username if self.local_login is not None else None,
            local_login_enabled=self.local_login.enabled() if self.local_login is not None else False,
            local_subnets_available=self.local_login is not None and installation['mode']=='normal',
            local_subnets=self.local_login.additional_subnets() if self.local_login is not None else [])

    def https_status(self, installation):
        choice=installation.get('choices',{}).get('https',{})
        origin=choice.get('origin','')
        if installation['mode']!='normal' or not origin.startswith('https://'):
            return None
        managed=choice.get('mode')=='new' and self.caddy is not None and Path(self.caddy.socket).is_socket()
        certificate=choice.get('certificate') if managed else 'external'
        change=self.https_change.status(installation) if self.https_change else None
        if change and change['active']:
            origin=change['active']['origin']
            certificate=change['active']['certificate']
        if change and (change['certificate'] or {}).get('installed'):
            certificate='imported'
        elif change and change['managed'] and not change['active'] and not managed:
            certificate='managed_current'
        rotating=certificate=='public_duckdns'
        return {'origin':origin,'certificate':certificate,'can_rotate_duckdns':rotating,'change':change}

    def rotate_duckdns(self, body):
        check(isinstance(body,dict) and set(body)=={'token'} and isinstance(body['token'],str),'SETUP_DNS_TOKEN_INVALID')
        with file_lock(self.directory/'maintenance.lock'):
            https=self.https_status(self.installation.snapshot())
            check(https and https['can_rotate_duckdns'],'DUCKDNS_MAINTENANCE_UNAVAILABLE',409)
            change=https['change']
            if change and (change['active'] or change['pending']):
                from phase3.installer_ports import atomic_json
                from urllib.parse import urlsplit
                origin=https['origin']
                self.caddy.add_address(origin,'public_duckdns',body['token'])
                path=(self.https_change.dns_secret(origin) if change['active'] else self.caddy.dns_secret)
                atomic_json(path,{'domain':urlsplit(origin).hostname,'token':body['token']})
            else:
                self.caddy.configure(https['origin'],certificate='public_duckdns',duckdns_token=body['token'])
        return {'updated':True}
    def export(self,name):
        folder,manifest=self.checked_backup(name);buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json',json.dumps(manifest,sort_keys=True))
            for relative in manifest['files']:archive.write(folder/'data'/relative,'data/'+relative)
        check(buffer.tell()<=134217728,'BACKUP_FILE_TOO_LARGE',409)
        return dict(filename=name+'.zip',archive=base64.b64encode(buffer.getvalue()).decode())
    def prepare(self,body):
        check(isinstance(body,dict) and set(body)=={'operation','argument'},'MAINTENANCE_INVALID')
        operation,argument=body['operation'],body['argument'];current=self.stopped()
        check(operation in ('restore','reset'),'MAINTENANCE_INVALID')
        if operation=='restore':self.checked_backup(argument)
        else:check(argument in ('receive','settings','installation'),'MAINTENANCE_INVALID')
        identifier=secrets.token_hex(16)
        with closing(self.connect()) as db:
            db.execute('INSERT INTO actions VALUES(?,?,?,?,?,?,NULL)',(identifier,operation,argument,current['saved_revision'],self.clock()+300,'PREPARED'));db.commit()
        return dict(id=identifier,operation=operation,argument=argument,confirmation='実行する',
            impact='現在の設定をバックアップしてから実行します。送受信はOFFのままです。送信済み・結果不明の記録とGmail上のメールは削除しません。')
    def execute(self,body):
        check(isinstance(body,dict) and set(body)=={'id','confirmation'} and body['confirmation']=='実行する','MAINTENANCE_CONFIRMATION_REQUIRED')
        with file_lock(self.directory/'maintenance.lock'),closing(self.connect()) as db:
            row=db.execute('SELECT operation,argument,revision,expires,state,result FROM actions WHERE id=?',(body['id'],)).fetchone();check(row,'MAINTENANCE_NOT_FOUND',404)
            operation,argument,revision,expires,state,result=row
            if state=='COMPLETE':return json.loads(result)
            check(state=='PREPARED','MAINTENANCE_RESULT_UNCONFIRMED',409)
            check(expires>self.clock(),'MAINTENANCE_EXPIRED',409)
            current=self.stopped();check(current['saved_revision']==revision,'SETTINGS_REVISION_CONFLICT',409)
            db.execute("UPDATE actions SET state='RUNNING' WHERE id=?",(body['id'],));db.commit()
            backup=self.backup()
            if operation=='restore':
                folder,manifest=self.checked_backup(argument)
                with closing(sqlite3.connect((folder/'data/settings/settings.sqlite').as_uri()+'?mode=ro',uri=True)) as source:
                    value=json.loads(source.execute('SELECT snapshot FROM product_revisions WHERE revision=?',(manifest['revision'],)).fetchone()[0])
                # Restore configuration as a NEW revision. Current send and UID
                # ledgers stay monotonic; an old backup cannot resend old mail.
            else:
                value=copy.deepcopy(current['settings'])
                if argument in ('settings','installation'):
                    value['mail_accounts']={};value['reply_labels']={};value['receive_profiles']={}
                if argument=='installation':value['gmail_accounts']={};value.pop('integrated_gmail_account_id',None)
            with closing(self.manager.store_factory()) as store:
                if operation=='reset':
                    for table in ('product_receive_migrations','product_receive_init_requests'):
                        if store.db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(table,)).fetchone():
                            store.db.execute('UPDATE '+table+' SET account=?||account',('archived-'+str(revision+1)+'-',))
                    if store.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_migrations'").fetchone():store.db.execute("UPDATE product_receive_migrations SET state='ARCHIVED'")
                saved=store.maintenance_publish(value,revision)
            if operation=='reset' and argument=='installation':
                with self.installation.transaction() as (setup_db,state):
                    state['mode']='setup';state['completed_at']=None
                    for name in ('google','migration'):state['choices'].pop(name,None);state['verified'].pop(name,None)
                    if state['owner']=='local-owner' and state.get('setup_local_login'):
                        if self.local_login is not None:self.local_login.reset_for_setup()
                        self.installation.clear_lan_setup_progress(state)
                    setup_db.execute('DELETE FROM sessions')
                    state['revision']+=1
            result=dict(complete=True,backup_id=backup['id'],revision=saved['saved_revision'],needs_setup=operation=='reset' and argument=='installation',receiving_requires_initial_policy=operation=='reset')
            db.execute("UPDATE actions SET state='COMPLETE',result=? WHERE id=?",(json.dumps(result),body['id']));db.commit();return result
    def route(self,method,path,body):
        if method=='GET' and path in ('','/'):return self.status()
        check(method=='POST','METHOD_REJECTED',405)
        if path=='/backup':
            check(body=={},'MAINTENANCE_INVALID')
            with file_lock(self.directory/'maintenance.lock'):return {**self.backup(),'backups':self.backups()}
        if path=='/export':check(isinstance(body,dict) and set(body)=={'id'},'MAINTENANCE_INVALID');return self.export(body['id'])
        if path=='/prepare':return self.prepare(body)
        if path=='/execute':return self.execute(body)
        if path=='/legacy':self.stopped();check(self.legacy is not None,'LEGACY_CONFIG_INVALID');return self.legacy.apply()
        if path=='/password':
            check(self.local_login is not None and isinstance(body,dict) and set(body)=={'current','new'},'MAINTENANCE_INVALID')
            return self.local_login.change(body['current'],body['new'])
        if path=='/local-username':
            check(self.local_login is not None and self.installation.snapshot()['mode']=='normal'
                  and isinstance(body,dict) and set(body)=={'username'},'MAINTENANCE_INVALID')
            return self.local_login.change_username(body['username'])
        if path=='/local-login':
            check(self.local_login is not None and isinstance(body,dict) and set(body)=={'enabled'},'MAINTENANCE_INVALID')
            return self.local_login.set_enabled(body['enabled'])
        if path=='/local-subnets':
            check(self.local_login is not None and isinstance(body,dict) and set(body)=={'action','cidr'},'MAINTENANCE_INVALID')
            return self.local_login.update_subnet(body['action'],body['cidr'])
        if path=='/local-base-networks':
            check(self.local_login is not None and self.installation.snapshot()['mode']=='normal','LOCAL_SUBNET_SETUP_REQUIRED',409)
            return self.local_login.save_base_networks(body)
        if path=='/access-settings':
            check(self.local_login is not None and self.installation.snapshot()['mode']=='normal','ACCESS_SETTINGS_UNAVAILABLE',409)
            return self.local_login.save_access_settings(body)
        if path=='/duckdns-token':return self.rotate_duckdns(body)
        if path=='/extension-sessions':
            check(self.extension_sessions is not None and self.installation.snapshot()['mode']=='normal',
                  'EXTENSION_SESSION_UNAVAILABLE',409)
            return self.extension_sessions.update(body)
        if path=='/extension-client':
            check(self.extension_clients is not None and self.installation.snapshot()['mode']=='normal','EXTENSION_CLIENT_CHANGE_UNAVAILABLE',409)
            try:return self.extension_clients.update(body)
            except BlockingIOError:raise ApiError(409,'EXTENSION_CLIENT_CHANGE_BUSY') from None
        raise ApiError(404,'NOT_FOUND')
