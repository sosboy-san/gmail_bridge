"""External-account settings with protected immutable secrets.

The local consumer compiles settings for the existing SMTP/v1 IMAP interfaces.
It does not start an engine. Production must supply its real boundary consumer;
without one, saving is allowed but application is explicitly pending.
Save/apply never connects. Only an explicit, deployment-allowed connection
probe may authenticate; it never retrieves or sends mail.
"""
from contextlib import closing
import configparser
import copy
import json
import secrets
import threading

from phase3.gmail_registration import CredentialGenerations, SCOPES
from phase3.product_config import (ProductConfiguration, ProductConfigError, require,
                                  identifier, delivery_settings)


REASONS={'CONSUMER_NOT_CONNECTED','NETWORK_CONFIGURATION_REQUIRED','RECEIVER_STATE_REBIND_REQUIRED',
         'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED',
         'GMAIL_REAUTHORIZATION_REQUIRED','REFERENCE_UNAVAILABLE','APPLY_FAILED'}


def secret_identity(account_id,protocol,server):
    return dict(account_id=account_id,protocol=protocol,
                server={k:server[k] for k in ('host','port','tls','auth','username')})


class MailSecretStore(CredentialGenerations):
    def publish_password(self,identity,password):
        require(isinstance(password,str) and 0<len(password.encode('utf-8'))<=4096
                and not any(ord(c)<32 or ord(c)==127 for c in password),'MAIL_PASSWORD_INVALID')
        # Current smtplib/imaplib password-login adapters use ASCII credentials.
        # Reject unsupported characters without rewriting the user's password.
        require(password.isascii(),identity['protocol'].upper()+'_PASSWORD_ENCODING_UNSUPPORTED')
        ref='mail-'+secrets.token_hex(16)
        path=self.root/(ref+'.json')
        import os
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(dict(identity=identity,password=password),f,ensure_ascii=True)
            f.flush();os.fsync(f.fileno())
        return ref

    def resolve_password(self,ref,identity):
        identifier(ref);path=self.root/(ref+'.json')
        try:
            self._check(path);value=json.loads(path.read_bytes())
            require(set(value)=={'identity','password'} and value['identity']==identity,'REFERENCE_UNAVAILABLE')
            require(isinstance(value['password'],str) and bool(value['password']),'REFERENCE_UNAVAILABLE')
            return value['password']
        except Exception:raise ProductConfigError('REFERENCE_UNAVAILABLE') from None


class ProtocolMailSecrets:
    """Separate IMAP credentials from SMTP mounts; preserve old deployments."""
    def __init__(self,smtp_directory,imap_directory):
        self.stores={'smtp':MailSecretStore(smtp_directory),'imap':MailSecretStore(imap_directory)}
    def publish_password(self,identity,password):
        return self.stores[identity['protocol']].publish_password(identity,password)
    def resolve_password(self,ref,identity):
        return self.stores[identity['protocol']].resolve_password(ref,identity)


class LocalConfigurationConsumer:
    """Real local configuration publication, explicitly NOT a running mail engine.

    endpoints is a deployment-owned allowlist. HTTP can never expand it. This
    exercises the same protected references and immutable applied snapshots that
    a production processing-boundary adapter will use.
    """
    mode='local-config-only'
    def __init__(self,store_factory,vault,endpoints):
        self.store_factory,self.vault=store_factory,vault
        self.endpoints=frozenset(tuple(e) for e in endpoints)

    def validate(self,candidate):
        data=candidate.to_dict()
        with closing(self.store_factory()) as store:
            try:previous=store.applied('receive').to_dict()
            except ProductConfigError:previous={'mail_accounts':{}}
        for role in ('send','receive'):
            for key in candidate.selected_accounts(role):
                account=data['mail_accounts'][key]
                protocol='smtp' if role=='send' else 'imap'
                if protocol=='imap':
                    receiver=account['receive']
                    require('imap' in receiver,'CONSUMER_NOT_CONNECTED')
                    old=previous['mail_accounts'].get(key,{}).get('receive')
                    if old and old.get('imap'):
                        identity=lambda r:({k:r['imap'][k] for k in ('host','port','tls','auth','username','mailbox')},r['gmail_account_id'])
                        require(identity(old)==identity(receiver),'RECEIVER_STATE_REBIND_REQUIRED')
                    server=receiver['imap']
                else:server=account['smtp']
                require((protocol,server['host'],server['port'],server['tls'],server['auth']) in self.endpoints,
                        'NETWORK_CONFIGURATION_REQUIRED')
                self.vault.resolve_password(server['credential_ref'],secret_identity(key,protocol,server))

    def current(self,role):
        with closing(self.store_factory()) as store:
            config=store.applied(role);data=config.to_dict()
        return config,data

    def smtp_settings(self,account_id):
        config,data=self.current('send')
        require(account_id in config.selected_accounts('send'),'SEND_NOT_ENABLED')
        return copy.deepcopy(data['mail_accounts'][account_id]['smtp'])

    def v1_imap_config(self,account_id):
        config,data=self.current('receive')
        require(account_id in config.selected_accounts('receive'),'RECEIVE_NOT_ENABLED')
        receiver=data['mail_accounts'][account_id]['receive'];server=receiver['imap']
        options=data.get('receive_profiles',{}).get(receiver['profile_ref'],{}).get('options',{}).get('imap',{})
        # The v2 transport adapter selects TLS; legacy profiles default to STARTTLS.
        result=configparser.ConfigParser(interpolation=None)
        result['imap']={'host':server['host'],'port':str(server['port']),'user':server['username'],
                        'password':self.vault.resolve_password(server['credential_ref'],secret_identity(account_id,'imap',server)),
                        'mailbox':server['mailbox'],'label':receiver['label_name'],'tls':server['tls'],
                        'delete_after_import':options.get('delete_after_import','false'),
                        'delete_delay_days':options.get('delete_delay_days','7')}
        return result


class MailSettings:
    def __init__(self,store_factory,vault,google_status,consumer=None,prepared_smtp=None,connection_probe=None):
        self.factory,self.vault,self.google_status,self.consumer=store_factory,vault,google_status,consumer
        self.prepared_smtp=dict(prepared_smtp or {})
        self.connection_probe=connection_probe
        self.lock=threading.RLock()

    def status(self):
        with closing(self.factory()) as store:data=store.current()['settings'] or {'mail_accounts':{}}
        states={}
        for key,account in data['mail_accounts'].items():
            states[key]={}
            for protocol,server in [('smtp',account['smtp']),('imap',(account['receive'] or {}).get('imap'))]:
                if server:
                    try:self.vault.resolve_password(server['credential_ref'],secret_identity(key,protocol,server));present=True
                    except ProductConfigError:present=False
                    states[key][protocol]={'registered':present}
        return {'available':True,'application_mode':self.consumer.mode if self.consumer else 'not-connected',
                'connection_test_available':self.connection_probe is not None,
                'methods':{'smtp':{'tls':['implicit','starttls'],'auth':['password']},'imap':{'tls':['implicit','starttls'],'auth':['password']}},
                'credentials':states}

    def test_connection(self,body):
        require(self.connection_probe is not None,'MAIL_CONNECTION_TEST_NOT_CONFIGURED')
        require(isinstance(body,dict) and set(body)-{'server','password'}=={'account_id','protocol','expected_revision'},'MAIL_CONNECTION_TEST_INVALID')
        require(body['protocol'] in ('imap','smtp') and isinstance(body['account_id'],str)
                and type(body['expected_revision']) is int,'MAIL_CONNECTION_TEST_INVALID')
        with self.lock,closing(self.factory()) as store:
            current=store.current()
            require(current['saved_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT')
            account=(current['settings'] or {}).get('mail_accounts',{}).get(body['account_id'])
            previous=(account['smtp'] if body['protocol']=='smtp' else (account['receive'] or {}).get('imap')) if account else None
            server=body.get('server',previous)
            require(server is not None,'MAIL_PROTOCOL_NOT_CONFIGURED')
            server=copy.deepcopy(server)
            from phase3.product_config import mail_server
            mail_server(server,body['protocol'])
            # Check deployment-owned network policy before even reading a password.
            self.connection_probe.validate(body['protocol'],server)
            if 'password' in body:
                password=body['password']
                require(isinstance(password,str) and bool(password) and password.isascii()
                        and len(password)<=4096 and all(32<=ord(c)<127 for c in password),'MAIL_PASSWORD_INVALID')
            else:
                require(previous is not None and server==previous,'MAIL_PASSWORD_REQUIRED')
                password=self.vault.resolve_password(server['credential_ref'],secret_identity(body['account_id'],body['protocol'],server))
            return self.connection_probe.check(body['protocol'],server,password)

    def save(self,body):
        require(isinstance(body,dict) and set(body)-{'deletion_confirmed','initial_policies','editing_accounts','editing_features'}=={'expected_revision','settings','passwords'},'MAIL_SETTINGS_INVALID')
        require(type(body.get('deletion_confirmed',False)) is bool,'MAIL_SETTINGS_INVALID')
        require(isinstance(body['passwords'],dict),'MAIL_SETTINGS_INVALID')
        with self.lock,closing(self.factory()) as store:
            current=store.current()
            require(type(body['expected_revision']) is int and current['saved_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT')
            old=current['settings'];candidate=copy.deepcopy(body['settings'])
            from phase3.account_operations import validate_running_changes
            if old:validate_running_changes(old,candidate,body['passwords'])
            if 'editing_features' in body:
                from phase3.account_operations import validate_feature_edits
                validate_feature_edits(old,candidate,body['editing_features'])
            if 'editing_accounts' in body:
                editing=body['editing_accounts']
                require(isinstance(editing,list) and all(isinstance(k,str) for k in editing)
                        and len(editing)==len(set(editing)),'MAIL_SETTINGS_INVALID')
                for key in editing:
                    prior=old['mail_accounts'].get(key)
                    require(not prior or prior['enabled'] is False,'MAIL_ACCOUNT_STOP_REQUIRED')
                    require(candidate.get('mail_accounts',{}).get(key,{}).get('enabled') is False,'MAIL_ACCOUNT_STOP_REQUIRED')
            require(old and old['gmail_accounts'],'GMAIL_REGISTRATION_REQUIRED')
            require(candidate.get('gmail_accounts')==old['gmail_accounts'],'GOOGLE_REGISTRATION_REQUIRED')
            require(candidate.get('integrated_gmail_account_id') == old.get('integrated_gmail_account_id'),
                    'INTEGRATED_GMAIL_CHANGE_REQUIRES_MIGRATION')
            proof=self.google_status().get('accounts',{})
            required_gmail=set()
            for key,account in candidate.get('mail_accounts',{}).items():
                if account.get('smtp') and account.get('history'):
                    required_gmail.add(account['history']['gmail_account_id'])
                receiver=account.get('receive');previous=old['mail_accounts'].get(key,{}).get('receive')
                # Preserve an unchanged imported receiver without forcing new Web OAuth.
                if receiver and receiver!=previous:required_gmail.add(receiver['gmail_account_id'])
            for gmail_id in required_gmail:
                require(proof.get(gmail_id,{}).get('authorization_verified') is True
                        and proof[gmail_id].get('mailbox')==candidate['gmail_accounts'][gmail_id]['mailbox'],
                        'GMAIL_REGISTRATION_REQUIRED')
            candidate['revision']=current['saved_revision']+1
            require(set(body['passwords'])<=set(candidate.get('mail_accounts',{})),'MAIL_SETTINGS_INVALID')
            pending=[]
            for key,account in candidate.get('mail_accounts',{}).items():
                identifier(key);prior=old['mail_accounts'].get(key)
                passwords=body['passwords'].get(key,{})
                require(isinstance(passwords,dict) and set(passwords)<={'smtp','imap'},'MAIL_SETTINGS_INVALID')
                for protocol,server in [('smtp',account.get('smtp')),('imap',(account.get('receive') or {}).get('imap'))]:
                    if server is None:
                        require(protocol not in passwords,'MAIL_SETTINGS_INVALID');continue
                    if protocol in passwords:
                        server['credential_ref']='mail-pending'
                        pending.append((key,protocol,server,passwords[protocol]))
                    else:
                        previous=prior and (prior['smtp'] if protocol=='smtp' else (prior['receive'] or {}).get('imap'))
                        if protocol=='imap' and prior and account.get('receive')==prior.get('receive'):
                            # A live imported receiver owns a separate credential vault.
                            # Sending-only edits must not require mounting it into this API.
                            try:
                                applied=store.applied('receive').to_dict()
                                receiver=account['receive'];ref=receiver['profile_ref']
                                preserved=(applied['mail_accounts'].get(key,{}).get('receive')==receiver
                                    and ref in old.get('receive_profiles',{})
                                    and candidate.get('receive_profiles',{}).get(ref)==old['receive_profiles'][ref]
                                    and old['receive_profiles'][ref]==applied.get('receive_profiles',{}).get(ref))
                            except ProductConfigError:preserved=False
                            if preserved:continue
                        if protocol=='smtp' and previous is None and key in self.prepared_smtp:
                            server['credential_ref']=self.prepared_smtp[key]
                            self.vault.resolve_password(server['credential_ref'],secret_identity(key,protocol,server))
                            continue
                        require(previous and previous['credential_ref']==server.get('credential_ref'),'MAIL_PASSWORD_REQUIRED')
                        self.vault.resolve_password(server['credential_ref'],secret_identity(key,protocol,server))
                account['delivery_revision']=(prior['delivery_revision'] if prior else 1)
            # New IMAP accounts get independent options, never another account's
            # deletion policy, notification token, or imported legacy profile.
            from phase3.receive_profiles import default_profile
            for account in candidate['mail_accounts'].values():
                r=account.get('receive')
                if r and r.get('imap'):
                    profiles=candidate.setdefault('receive_profiles',{})
                    profiles.setdefault(r['profile_ref'],default_profile(candidate['gmail_accounts'][r['gmail_account_id']]['authorization_ref']))
            for key,account in candidate['mail_accounts'].items():
                receiver=account.get('receive') or {};ref=receiver.get('profile_ref')
                if ref not in candidate.get('receive_profiles',{}):continue
                options=candidate['receive_profiles'][ref]['options'].get('imap',{})
                previous_ref=(old['mail_accounts'].get(key,{}).get('receive') or {}).get('profile_ref')
                previous=old.get('receive_profiles',{}).get(previous_ref,{}).get('options',{}).get('imap',{})
                if options!=previous:
                    import configparser
                    require(isinstance(options,dict) and all(isinstance(v,str) for v in options.values()),'RECEIVE_PROFILE_INVALID')
                    require(options.get('delete_after_import','false').lower() in configparser.ConfigParser.BOOLEAN_STATES,'RECEIVE_PROFILE_INVALID')
                    days=options.get('delete_delay_days','7')
                    require(days.isascii() and days.isdigit() and 1<=int(days)<=36500,'RECEIVE_PROFILE_INVALID')
                    require(sum((a.get('receive') or {}).get('profile_ref')==ref for a in candidate['mail_accounts'].values())==1,
                            'RECEIVE_SHARED_PROFILE_REQUIRES_REVIEW')
                if options.get('delete_after_import','false').lower() in ('true','yes','on','1') and previous.get('delete_after_import','false').lower() not in ('true','yes','on','1'):
                    require(body.get('deletion_confirmed') is True,'RECEIVE_DELETION_CONFIRMATION_REQUIRED')
            ProductConfiguration.from_dict(candidate)  # Validate everything before writing any secret.
            for _,_,_,password in pending:
                require(isinstance(password,str) and bool(password) and len(password.encode('utf-8'))<=4096
                        and not any(ord(c)<32 or ord(c)==127 for c in password),'MAIL_PASSWORD_INVALID')
            for key,protocol,server,password in pending:
                require(password.isascii(),protocol.upper()+'_PASSWORD_ENCODING_UNSUPPORTED')
            for key,protocol,server,password in pending:
                server['credential_ref']=self.vault.publish_password(secret_identity(key,protocol,server),password)
            for key,account in candidate['mail_accounts'].items():
                prior=old['mail_accounts'].get(key)
                if prior:account['delivery_revision']=prior['delivery_revision']+int(delivery_settings(old,prior)!=delivery_settings(candidate,account))
            saved=store.save(candidate,current['saved_revision'],initial_policies=body.get('initial_policies'))
        return self.apply(saved['saved_revision'])

    def set_account_enabled(self,body):
        require(isinstance(body,dict) and set(body)=={'account_id','enabled','expected_revision'}
                and type(body['enabled']) is bool,'MAIL_SETTINGS_INVALID')
        with closing(self.factory()) as store:
            current=store.current();identifier(body['account_id'])
            require(body['account_id'] in (current['settings'] or {}).get('mail_accounts',{}),'MAIL_ACCOUNT_MISSING')
            require(body['expected_revision']==current['saved_revision'],'SETTINGS_REVISION_CONFLICT')
            candidate=copy.deepcopy(current['settings'])
        candidate['mail_accounts'][body['account_id']]['enabled']=body['enabled']
        active=[a for a in candidate['mail_accounts'].values() if a['enabled']]
        receiving=any(a.get('receive') for a in active);sending=any(a.get('smtp') for a in active)
        if receiving or sending:candidate['operating_mode']='both' if receiving and sending else 'receive_only' if receiving else 'send_only'
        return self.save(dict(expected_revision=body['expected_revision'],settings=candidate,passwords={}))

    def apply(self,version):
        with self.lock,closing(self.factory()) as store:
            store.request_apply(version)
            if getattr(self.consumer,'request_only',False):
                return {'configuration':store.current(),'application':{
                    'mode':self.consumer.mode,'complete':False,'reason':'APPLY_PENDING'}}
            reason=None
            try:
                def validate(candidate):
                    require(self.consumer is not None,'CONSUMER_NOT_CONNECTED')
                    data=candidate.to_dict();proof=self.google_status().get('accounts',{})
                    for role in ('send','receive'):
                        for key in candidate.selected_accounts(role):
                            account=data['mail_accounts'][key]
                            gmail_id=account['history']['gmail_account_id'] if role=='send' else account['receive'].get('gmail_account_id')
                            auth=proof.get(gmail_id,{})
                            require(auth.get('authorization_verified') is True and auth.get('mailbox')==data['gmail_accounts'].get(gmail_id,{}).get('mailbox')
                                    and not auth.get('access_expired') and (
                                        'https://www.googleapis.com/auth/gmail.modify' in auth.get('scopes',[])
                                        or role=='send' and set(SCOPES['send_only'])<=set(auth.get('scopes',[]))),
                                    'GMAIL_REAUTHORIZATION_REQUIRED')
                    self.consumer.validate(candidate)
                store.apply_configuration(version,validate)
            except ProductConfigError as error:
                reason=str(error) if str(error) in REASONS else 'APPLY_FAILED'
            result=store.current()
        return {'configuration':result,'application':{'mode':self.consumer.mode if self.consumer else 'not-connected',
                'complete':reason is None,'reason':reason}}
