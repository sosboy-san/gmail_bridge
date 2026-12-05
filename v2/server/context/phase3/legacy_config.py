"""Import mounted V1 settings and optionally preserve the final receive state."""
from contextlib import closing
import configparser,copy,hashlib,json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from phase3.product_config import ProductConfigError,require,mailbox
from phase3.receive_profiles import OPTIONS,default_profile

class LegacyConfig:
    def __init__(self,directory,mail):self.directory=Path(directory);self.mail=mail
    def path(self,name):
        require(isinstance(name,str) and bool(name),'LEGACY_FILE_INVALID')
        path=(self.directory/name).absolute();base=self.directory.absolute()
        require(path.is_relative_to(base) and not any(p.is_symlink() for p in (path,*path.parents)),'LEGACY_FILE_INVALID')
        require(path.is_file() and path.stat().st_size<=1048576,'LEGACY_FILE_INVALID')
        return path
    def read(self):
        path=self.path('config.ini');parser=configparser.ConfigParser(interpolation=None)
        try:parser.read_string(path.read_text(encoding='utf-8-sig'))
        except (UnicodeError,configparser.Error):raise ValueError('LEGACY_CONFIG_INVALID') from None
        require(all(parser.get('imap',k,fallback='').strip() for k in ('host','user','password')),'LEGACY_CONFIG_INVALID')
        return parser
    def status(self):
        if not (self.directory/'config.ini').exists():return dict(detected=False)
        try:
            p=self.read();address=self.address(p)
            return dict(detected=True,valid=True,address=address,label=p.get('imap','label',fallback='').strip() or address,
                notification=p.getboolean('notification','enabled',fallback=False),interval_seconds=self.interval(p),
                token_available=(self.directory/p.get('gmail','token_file',fallback='token.json')).is_file(),database_imported=False,
                needs_initial_policy=False)
        except Exception:return dict(detected=True,valid=False,reason='LEGACY_CONFIG_INVALID',database_imported=False)
    @staticmethod
    def address(p):
        value=p.get('imap','address',fallback=p.get('imap','user')).strip()
        mailbox(value)
        return value
    @staticmethod
    def interval(p):
        raw=p.get('general','interval_seconds',fallback=p.get('general','poll_interval',fallback='60'))
        require(raw.isdecimal() and 10<=int(raw)<=3600,'LEGACY_INTERVAL_INVALID');return int(raw)
    def token(self):
        p=self.read();return json.loads(self.path(p.get('gmail','token_file',fallback='token.json')).read_text(encoding='utf-8-sig'))
    def apply(self,*,receive_start='from_now'):
        require(receive_start in ('from_now','v1_continue'),'V1_RECEIVE_START_REQUIRED')
        p=self.read();digest=hashlib.sha256(self.path('config.ini').read_bytes()).hexdigest()
        with closing(self.mail.factory()) as store:
            store.db.execute('CREATE TABLE IF NOT EXISTS legacy_settings_import(digest TEXT PRIMARY KEY,revision INTEGER NOT NULL)')
            done=store.db.execute('SELECT revision FROM legacy_settings_import WHERE digest=?',(digest,)).fetchone()
            current=store.current();data=copy.deepcopy(current['settings'])
            if done and 'mail-v1-'+digest[:10] in (data or {}).get('mail_accounts',{}):
                has_plans=store.db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_init_requests'").fetchone()
                plan=store.db.execute('SELECT policy FROM product_receive_init_requests WHERE account=?',
                                      ('mail-v1-'+digest[:10],)).fetchone() if has_plans else None
                require(not plan or plan['policy']==receive_start,'V1_RECEIVE_START_ALREADY_SAVED')
                return dict(imported=True,already_imported=True,revision=current['saved_revision'])
        require(data and len(data['gmail_accounts'])==1,'GMAIL_REGISTRATION_REQUIRED')
        address=self.address(p);username=p.get('imap','user').strip()
        require(not any(a['address'].casefold()==address.casefold() for a in data['mail_accounts'].values()),'LEGACY_ACCOUNT_EXISTS')
        gid=next(iter(data['gmail_accounts']));key='mail-v1-'+digest[:10];ref='receiver-'+key
        port=p.getint('imap','port',fallback=143);tls=p.get('imap','tls',fallback='implicit' if port==993 else 'starttls')
        data['mail_accounts'][key]=dict(address=address,display_name=address,enabled=False,send_enabled=False,receive_enabled=False,
            receive_interval_seconds=self.interval(p),delivery_revision=1,smtp=None,history=None,gmail_account_id=gid,
            receive=dict(authority='managed',profile_ref=ref,gmail_account_id=gid,label_name=p.get('imap','label',fallback='').strip() or address,
                imap=dict(host=p.get('imap','host').strip(),port=port,tls=tls,auth='password',username=username,
                    mailbox=p.get('imap','mailbox',fallback='INBOX'),credential_ref='mail-pending')))
        profile=default_profile(data['gmail_accounts'][gid]['authorization_ref'])
        for section,keys in OPTIONS.items():
            values={k:p.get(section,k) for k in keys if p.has_option(section,k)}
            if values:profile['options'].setdefault(section,{}).update(values)
        for name in ('enabled','include_sender','include_subject','include_preview','notify_mail','notify_errors'):
            n=profile['options'].get('notification',{})
            if p.has_option('notification',name):n[name]=str(p.getboolean('notification',name)).lower()
        token=p.get('notification','token',fallback='')
        if token:
            from phase3.v1_receiver import ReceiverSecrets
            profile['notification_token_ref']=ReceiverSecrets(self.mail.vault.root).publish(dict(kind='ntfy',value=token))
        filter_name=p.get('notification','sender_filter_file',fallback='notification_senders.ini')
        if (self.directory/filter_name).exists():
            filters=configparser.ConfigParser(interpolation=None);filters.read_string(self.path(filter_name).read_text(encoding='utf-8-sig'))
            profile['sender_filters']={group:{k:filters.get(group,k) for k in ('addresses','domains') if filters.has_option(group,k)} for group in ('allowlist','blocklist') if filters.has_section(group)}
        data.setdefault('receive_profiles',{})[ref]=profile
        data['operation_controls']='accounts'
        from phase3.product_config import feature_enabled
        for a in data['mail_accounts'].values():
            for role in ('send','receive'):a.setdefault(role+'_enabled',feature_enabled(a,role))
        configured=list(data['mail_accounts'].values());data['operating_mode']='both' if any(a['smtp'] for a in configured) else 'receive_only'
        if receive_start=='v1_continue':
            from phase3.v1_receiver import source_identity
            self.save_checkpoint(key,source_identity(data['mail_accounts'][key]['receive'],data['gmail_accounts'][gid]))
        result=self.mail.save(dict(expected_revision=current['saved_revision'],settings=data,passwords={key:{'imap':p.get('imap','password')}},deletion_confirmed=True,
            initial_policies={key:receive_start}))
        with closing(self.mail.factory()) as store:
            store.db.execute('INSERT INTO legacy_settings_import VALUES(?,?) ON CONFLICT(digest) DO UPDATE SET revision=excluded.revision',(digest,result['configuration']['saved_revision']))
        return dict(imported=True,already_imported=False,revision=result['configuration']['saved_revision'],account_id=key,
                    database_imported=False,checkpoint_saved=receive_start=='v1_continue',needs_initial_policy=False)

    def save_checkpoint(self,key,identity):
        from phase3.v1_receiver import copy_legacy_state,file_lock
        from phase3.first_setup import private
        from phase3.installer_ports import atomic_json
        states=private(self.mail.vault.root.parent/'states',directory=True)
        folder=states/('legacy-'+key)
        folder.mkdir(mode=0o700,exist_ok=True);private(folder,directory=True)
        source=(self.directory/'data'/'state.db').absolute()
        try:
            with file_lock(folder/'copy.lock'),TemporaryDirectory(dir=folder) as staging:
                root=Path(staging);(root/'data').mkdir(mode=0o700)
                copy_legacy_state(source,root,identity['imap']['mailbox'])
                atomic_json(folder/'identity.json',identity)
                os.replace(root/'data/state.db',folder/'state.db')
        except ProductConfigError:raise
        except Exception:raise ProductConfigError('V1_STATE_COPY_INVALID') from None
