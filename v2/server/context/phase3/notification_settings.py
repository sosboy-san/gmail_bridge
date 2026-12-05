"""Receive notifications in the independent settings ledger; never sends a test.

Each save requests application. Only the receiver acknowledges it at a cycle
boundary. Secret generations are immutable; API responses never include them.
"""
from contextlib import closing
import configparser
import copy
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from phase3.product_config import require, ProductConfigError
from phase3.receive_profiles import OPTIONS
from phase3.v1_receiver import ENGINE_LOCK, attributes, engine

DEFAULTS=dict(enabled='false',provider='ntfy',server_url='https://ntfy.sh',topic='',
    include_sender='false',include_subject='false',include_preview='false',
    sender_filter_mode='off',ttl_minutes='0',notify_mail='true',notify_errors='true')


class NotificationSettings:
    def __init__(self, factory, secrets):
        self.factory,self.secrets=factory,secrets

    def status(self):
        with closing(self.factory()) as store:
            current=store.current();data=current['settings'] or {};accounts=[]
            for key,a in data.get('mail_accounts',{}).items():
                r=a.get('receive') or {};p=data.get('receive_profiles',{}).get(r.get('profile_ref'))
                if not p:continue
                registered=False
                if p['notification_token_ref']:
                    try:
                        value=self.secrets.load(p['notification_token_ref'])
                        registered=value.get('kind')=='ntfy' and bool(value.get('value'))
                    except Exception:pass
                public={**DEFAULTS,**p['options'].get('notification',{})}
                for name in ('enabled','include_sender','include_subject','include_preview','notify_mail','notify_errors'):
                    value=configparser.ConfigParser.BOOLEAN_STATES.get(public[name].lower())
                    if value is not None:public[name]='true' if value else 'false'
                accounts.append(dict(id=key,address=a['address'],display_name=a['display_name'],
                    notification=public,
                    sender_filters=copy.deepcopy(p['sender_filters']),token_registered=registered))
            return dict(available=True,accounts=accounts,saved_revision=current['saved_revision'],
                requested_revision=current['requested_revision'],receive=current['consumers']['receive'])

    def save(self,body):
        require(isinstance(body,dict) and set(body)=={'expected_revision','account_id','notification','sender_filters','token_action','token'},
                'NOTIFICATION_SETTINGS_INVALID')
        values=body['notification'];filters=body['sender_filters'];action=body['token_action'];token=body['token']
        require(isinstance(values,dict) and set(values)<=OPTIONS['notification'] and
                OPTIONS['notification']-{'notify_mail','notify_errors'}<=set(values) and
                all(isinstance(v,str) and len(v)<=4096 for v in values.values()),'NOTIFICATION_SETTINGS_INVALID')
        require(action in ('keep','replace','clear') and isinstance(token,str) and
                (action=='replace' or not token),'NOTIFICATION_TOKEN_INVALID')
        require(len(token)<=4096 and token.isascii() and not any(ord(c)<32 or ord(c)==127 for c in token),
                'NOTIFICATION_TOKEN_INVALID')
        require(action!='replace' or bool(token),'NOTIFICATION_TOKEN_INVALID')
        # Product validation also bounds list sizes and rejects unknown keys.
        from phase3.receive_profiles import validate_profiles
        with closing(self.factory()) as store:
            current=store.current()
            require(current['saved_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT')
            data=copy.deepcopy(current['settings'])
            require(data and isinstance(body['account_id'],str),'NOTIFICATION_ACCOUNT_INVALID')
            account=data['mail_accounts'].get(body['account_id'])
            require(account and account.get('receive'),'NOTIFICATION_ACCOUNT_INVALID')
            p=data.get('receive_profiles',{}).get(account['receive'].get('profile_ref'))
            require(p is not None,'NOTIFICATION_PROFILE_REQUIRED')
            require(sum(1 for a in data['mail_accounts'].values() if (a.get('receive') or {}).get('profile_ref')==account['receive']['profile_ref'])==1,
                    'NOTIFICATION_SHARED_PROFILE_REQUIRES_REVIEW')
            old=p['options'].get('notification',{})
            values={**{k:old.get(k,'true') for k in ('notify_mail','notify_errors')},**values}
            if data.get('operation_controls')=='accounts' and old.get('enabled','false').lower() in ('true','yes','on','1'):
                defaults={**DEFAULTS,**old}
                require(all(defaults.get(k)==v for k,v in values.items() if k!='enabled')
                        and action=='keep' and filters==p['sender_filters'],'NOTIFICATION_STOP_REQUIRED')
            require(not(p['notification_token_ref'] and action=='keep' and
                old.get('server_url','https://ntfy.sh')!=values['server_url']),'NOTIFICATION_TOKEN_DESTINATION_CHANGED')
            p['options']['notification']=dict(values);p['sender_filters']=copy.deepcopy(filters)
            validate_profiles(data['receive_profiles'])
            require(values['provider']=='ntfy','NOTIFICATION_PROVIDER_UNSUPPORTED')
            # Keep transport validation independent of enabled: no credentials in URLs.
            try:
                u=urlsplit(values['server_url']);port=u.port
                require(u.scheme in ('https','http') and u.hostname and not u.username and not u.password
                    and not u.query and not u.fragment and (port is None or 1<=port<=65535)
                    and not any(c.isspace() or ord(c)<32 for c in values['server_url']), 'NOTIFICATION_SETTINGS_INVALID')
                # Tokens are never sent in clear text. Legacy HTTP without auth remains supported.
                require(u.scheme=='https' or (action!='replace' and not(action=='keep' and p['notification_token_ref'])),
                        'NOTIFICATION_TOKEN_REQUIRES_TLS')
                config=configparser.ConfigParser(interpolation=None)
                config.read_dict({'notification':values})
                with tempfile.TemporaryDirectory(prefix='gsb-notify-validation-') as folder:
                    path=Path(folder)/'senders.ini';lists=configparser.ConfigParser(interpolation=None);lists.read_dict(filters)
                    with path.open('x',encoding='utf-8') as stream:lists.write(stream)
                    path.chmod(0o600)
                    module=engine('config')
                    with ENGINE_LOCK,attributes(module,runtime_path=lambda _:path):module.validate_notifications(config)
                    # Validate disabled/off filters as well, before later enabling them.
                    for section in ('allowlist','blocklist'):
                        for option in ('addresses','domains'):module._sender_values(lists,section,option)
            except Exception as exc:
                if isinstance(exc,ProductConfigError):raise
                raise ProductConfigError('NOTIFICATION_SETTINGS_INVALID') from None
            if action=='replace':p['notification_token_ref']=self.secrets.publish({'kind':'ntfy','value':token})
            elif action=='clear':p['notification_token_ref']=None
            data['revision']=current['saved_revision']+1
            saved=store.save(data,current['saved_revision'])
            # Does not acknowledge, start a Worker, or change any mail-delivery binding.
            store.request_apply(saved['saved_revision'])
        return self.status()
