"""Account feature controls. Service permission is a derived internal gate."""
from contextlib import closing
import copy
import sqlite3
from phase3.product_config import feature_enabled,require,ProductConfiguration


def sync_service(factory,control,role):
    if control is None:return
    with closing(factory()) as store:
        current=store.current();data=current['settings']
        if not data or data.get('operation_controls')!='accounts':return
        desired=bool(ProductConfiguration.from_dict(data).selected_accounts(role))
    status=control.status()
    if status['enabled']!=desired and (not desired or status.get('can_enable',False)):
        control.configure(desired,status['epoch'])


class AccountOperations:
    def __init__(self,mail,send=None,receive=None,initialization=None,*,send_available=True):
        self.mail,self.send,self.receive,self.initialization=mail,send,receive,initialization
        self.send_available=send_available
    def ensure(self,legacy_states=None):
        with closing(self.mail.factory()) as store:
            current=store.current();data=copy.deepcopy(current['settings'])
        if not data or data.get('operation_controls')=='accounts':return
        data['operation_controls']='accounts'
        for account in data['mail_accounts'].values():
            for role,control in (('send',self.send),('receive',self.receive)):
                was=(legacy_states or {}).get(role,control is not None and control.status()['enabled'])
                account[role+'_enabled']=bool(feature_enabled(account,role) and was)
            account['enabled']=account['send_enabled'] or account['receive_enabled']
        self.mail.save(dict(expected_revision=current['saved_revision'],settings=data,passwords={}))
    def sync(self):
        for role,control in (('send',self.send),('receive',self.receive)):
            if role!='send' or self.send_available:
                sync_service(self.mail.factory,control,role)
    def status(self):
        with closing(self.mail.factory()) as store:current=store.current()
        result={}
        for key,account in (current['settings'] or {}).get('mail_accounts',{}).items():
            result[key]={}
            for role,control in (('send',self.send),('receive',self.receive)):
                enabled=feature_enabled(account,role);state=control.status() if control else {}
                applied=current['consumers'][role]['applied_revision']==current['saved_revision']
                idle=state.get('phase') in ('WAITING','STOPPED','ERROR') and (state.get('supervisor_available',False) or not state.get('enabled',False))
                stopped=not enabled and (applied or idle)
                result[key][role]=dict(available=control is not None and (role!='send' or self.send_available),
                    configured=bool(account.get('smtp' if role=='send' else 'receive')),enabled=enabled,
                    editable=stopped,state='error' if enabled and state.get('error') else 'on' if enabled else 'off' if stopped else 'stopping',
                    error=state.get('error') if enabled else None,last_check=state.get('last_check') if role=='send' else None)
                if role=='receive' and getattr(control,'root',None):
                    path=control.root/'control/receive-schedule.sqlite'
                    if path.exists():
                        with closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro',uri=True)) as db:
                            row=db.execute('SELECT checked FROM checks WHERE account=?',(key,)).fetchone()
                        result[key][role]['last_check']=row[0] if row else None
        return dict(available=True,accounts=result)
    def toggle(self,body):
        require(isinstance(body,dict) and set(body)=={'account_id','role','enabled','expected_revision'},'MAIL_SETTINGS_INVALID')
        require(body['role'] in ('send','receive') and type(body['enabled']) is bool,'MAIL_SETTINGS_INVALID')
        with closing(self.mail.factory()) as store:
            current=store.current();data=copy.deepcopy(current['settings'])
        require(current['saved_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT')
        account=data['mail_accounts'].get(body['account_id']);require(account is not None,'MAIL_ACCOUNT_MISSING')
        role=body['role'];require(account.get('smtp' if role=='send' else 'receive') is not None,'MAIL_PROTOCOL_NOT_CONFIGURED')
        require(data.get('operation_controls')=='accounts','ACCOUNT_CONTROLS_UPGRADE_REQUIRED')
        if body['enabled']:
            require((self.send is not None and self.send_available) if role=='send' else self.receive is not None,
                    'MAIL_SERVICE_UNAVAILABLE')
        if body['enabled'] and role=='receive' and self.initialization:
            entry=next((a for a in self.initialization.status()['accounts'] if a['id']==body['account_id']),None)
            require(entry and entry['state'] in ('INITIALIZED','PLANNED','COMPLETED','QUEUED'),'RECEIVE_INIT_POLICY_REQUIRED')
        account[role+'_enabled']=body['enabled'];account['enabled']=any(feature_enabled(account,r) for r in ('receive','send'))
        result=self.mail.save(dict(expected_revision=current['saved_revision'],settings=data,passwords={}))
        if body['enabled'] and role=='receive' and self.initialization:self.initialization.prepare_start()
        self.sync();return {**result,'operations':self.status()}


def validate_feature_edits(old,candidate,editing):
    require(isinstance(editing,dict),'MAIL_SETTINGS_INVALID')
    for key,roles in editing.items():
        require(isinstance(roles,list) and roles and set(roles)<= {'send','receive','common'},'MAIL_SETTINGS_INVALID')
        before=old['mail_accounts'].get(key)
        if before:
            for role in ('send','receive'):
                if role in roles or 'common' in roles:
                    require(not feature_enabled(before,role),'MAIL_FEATURE_STOP_REQUIRED')
                    require(not feature_enabled(candidate['mail_accounts'][key],role),'MAIL_FEATURE_STOP_REQUIRED')


def validate_running_changes(old,candidate,passwords):
    if old.get('operation_controls')!='accounts':return
    for key,before in old['mail_accounts'].items():
        after=candidate.get('mail_accounts',{}).get(key)
        require(after is not None,'ACCOUNT_RETENTION_REQUIRED')
        if feature_enabled(before,'send'):
            require(all(before.get(k)==after.get(k) for k in ('address','smtp','history','sent_copy'))
                    and 'smtp' not in passwords.get(key,{}),'MAIL_FEATURE_STOP_REQUIRED')
        if feature_enabled(before,'receive'):
            require(before['address']==after['address'] and before['receive']==after.get('receive')
                    and before.get('receive_interval_seconds',60)==after.get('receive_interval_seconds',60)
                    and 'imap' not in passwords.get(key,{}),'MAIL_FEATURE_STOP_REQUIRED')
            ref=before['receive']['profile_ref']
            old_options=old.get('receive_profiles',{}).get(ref,{}).get('options',{})
            new_options=candidate.get('receive_profiles',{}).get(ref,{}).get('options',{})
            for section in set(old_options)|set(new_options):
                defaults={'delete_after_import':'false','delete_delay_days':'7'} if section=='imap' else {}
                if section!='notification':require({**defaults,**old_options.get(section,{})}=={**defaults,**new_options.get(section,{})},'MAIL_FEATURE_STOP_REQUIRED')
