"""Pure versioned configuration contract shared by API and workers.

One integrated Gmail is explicit for new installations. Legacy snapshots remain
readable without inferring or rewriting their historical account bindings.
"""
from dataclasses import dataclass
import copy
import json
import re


class ProductConfigError(ValueError):
    """Only a fixed code is exposed; input values never enter diagnostics."""


def require(value, code):
    if not value:
        raise ProductConfigError(code)


def fields(value, expected, code):
    require(isinstance(value, dict) and set(value) == set(expected), code)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', value), 'REFERENCE_INVALID')


def text(value, limit=128):
    require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value), 'TEXT_INVALID')


def mailbox(value):
    require(isinstance(value, str) and len(value) <= 254
            and re.fullmatch(r'[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+', value), 'MAILBOX_INVALID')


def revision(value):
    require(type(value) is int and 1 <= value <= 2147483647, 'REVISION_INVALID')


def feature_enabled(account, role):
    """Legacy enabled is a fallback, never a second switch for new settings."""
    require(role in ('receive','send'),'ROLE_INVALID')
    configured=account.get('receive' if role=='receive' else 'smtp') is not None
    return configured and account.get(role+'_enabled',account['enabled'])


def mail_server(value, protocol):
    fields(value, {'host','port','tls','auth','username','credential_ref'} |
           ({'mailbox'} if protocol=='imap' else set()), 'MAIL_SERVER_INVALID')
    host=value['host']
    require(isinstance(host,str) and len(host)<=253 and all(
        re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',part)
        for part in host.split('.')), 'MAIL_SERVER_HOST_INVALID')
    require(type(value['port']) is int and 1<=value['port']<=65535,'MAIL_SERVER_PORT_INVALID')
    require(value['tls'] in ('starttls','implicit')
            and value['auth']=='password','MAIL_SERVER_METHOD_UNSUPPORTED')
    text(value['username'],254);identifier(value['credential_ref'])
    require(value['username'].isascii(),'MAIL_SERVER_USERNAME_ENCODING_UNSUPPORTED')
    if protocol=='imap':text(value['mailbox'],128)


def delivery_settings(data, account):
    """Include the referenced Gmail binding so a mailbox change cannot pass unnoticed."""
    history = account['history']
    return dict(address=account['address'], smtp=account['smtp'], history=history,sent_copy=account.get('sent_copy','gmail_only'),
                gmail=data['gmail_accounts'][history['gmail_account_id']] if history else None)


@dataclass(frozen=True)
class DeliveryBinding:
    account_id: str
    delivery_revision: int
    settings_revision: int
    gmail_account_id: str


@dataclass(frozen=True, repr=False)
class ProductConfiguration:
    # Canonical immutable snapshot: callers never receive the internal mutable dict.
    _snapshot: bytes

    @classmethod
    def from_dict(cls, value):
        data = copy.deepcopy(value)
        fields(data, {'schema_version', 'revision', 'operating_mode', 'mail_accounts',
                      'gmail_accounts', 'reply_labels'} | ({'receive_profiles'} if 'receive_profiles' in data else set())
               | ({'integrated_gmail_account_id'} if 'integrated_gmail_account_id' in data else set())
               | ({'operation_controls'} if 'operation_controls' in data else set()), 'PRODUCT_CONFIGURATION_INVALID')
        require(data.get('operation_controls','legacy') in ('legacy','accounts'),'CONTROL_MODE_INVALID')
        if 'receive_profiles' in data:
            from phase3.receive_profiles import validate_profiles
            validate_profiles(data['receive_profiles'])
        require(type(data['schema_version']) is int and data['schema_version'] == 1, 'SCHEMA_UNSUPPORTED')
        revision(data['revision'])
        require(data['operating_mode'] in ('receive_only', 'send_only', 'both'), 'MODE_INVALID')
        for group in ('mail_accounts', 'gmail_accounts', 'reply_labels'):
            require(isinstance(data[group], dict) and len(data[group]) <= 64, 'ACCOUNT_CONFIGURATION_INVALID')
        for key, gmail in data['gmail_accounts'].items():
            identifier(key)
            fields(gmail, {'mailbox', 'authorization_ref'}, 'GMAIL_CONFIGURATION_INVALID')
            mailbox(gmail['mailbox'])
            identifier(gmail['authorization_ref'])
        addresses = set()
        for key, account in data['mail_accounts'].items():
            identifier(key)
            fields(account, {'display_name', 'address', 'enabled', 'delivery_revision',
                             'receive', 'smtp', 'history'} | ({'sent_copy'} if 'sent_copy' in account else set()) | ({'gmail_account_id'} if 'gmail_account_id' in account else set())
                   | {k for k in ('receive_enabled','send_enabled','receive_interval_seconds') if k in account}, 'MAIL_ACCOUNT_INVALID')
            require(type(account.get('receive_interval_seconds',60)) is int and 10<=account.get('receive_interval_seconds',60)<=3600,'RECEIVE_INTERVAL_INVALID')
            for role in ('receive','send'):
                if role+'_enabled' in account:require(type(account[role+'_enabled']) is bool,'ACCOUNT_ENABLED_INVALID')
            if data.get('operation_controls')=='accounts':
                require(all(role+'_enabled' in account for role in ('receive','send')),'ACCOUNT_FEATURE_STATE_REQUIRED')
                require(account['enabled']==any(feature_enabled(account,r) for r in ('receive','send')),'ACCOUNT_ENABLED_INVALID')
            require(account.get('sent_copy','gmail_only') in ('gmail_only','source_and_gmail'),'SENT_COPY_POLICY_INVALID')
            require(account.get('sent_copy','gmail_only')!='source_and_gmail' or bool((account.get('receive') or {}).get('imap')),'SENT_COPY_IMAP_REQUIRED')
            if 'gmail_account_id' in account:
                require(account['gmail_account_id'] in data['gmail_accounts'],'GMAIL_REFERENCE_MISSING')
            text(account['display_name'], 80)
            mailbox(account['address'])
            require(account['address'].casefold() not in addresses, 'DUPLICATE_ADDRESS')
            addresses.add(account['address'].casefold())
            require(type(account['enabled']) is bool, 'ACCOUNT_ENABLED_INVALID')
            revision(account['delivery_revision'])
            if account['receive'] is not None:
                receiver = account['receive']
                managed={'imap','gmail_account_id','label_name'} if isinstance(receiver,dict) and 'imap' in receiver else set()
                fields(receiver, {'authority', 'profile_ref'}|managed, 'RECEIVE_CONFIGURATION_INVALID')
                require(receiver['authority'] in ('v1_ini', 'managed'), 'RECEIVE_AUTHORITY_INVALID')
                identifier(receiver['profile_ref'])
                if managed:
                    require(receiver['authority']=='managed','RECEIVE_AUTHORITY_INVALID')
                    mail_server(receiver['imap'],'imap')
                    require(receiver['gmail_account_id'] in data['gmail_accounts'],'GMAIL_REFERENCE_MISSING')
                    text(receiver['label_name'],128)
            smtp = account['smtp']
            require((smtp is None) == (account['history'] is None), 'SEND_CONFIGURATION_INCOMPLETE')
            if smtp is not None:
                fields(smtp, {'host', 'port', 'tls', 'auth', 'username', 'credential_ref'}, 'SMTP_CONFIGURATION_INVALID')
                host = smtp['host']
                require(isinstance(host, str) and len(host) <= 253
                        and re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host)
                        and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                                for label in host.split('.')), 'SMTP_HOST_INVALID')
                require(type(smtp['port']) is int and 1 <= smtp['port'] <= 65535, 'SMTP_PORT_INVALID')
                # Model only advertises the TLS/auth implemented by the proven sender.
                require(smtp['tls'] in ('implicit','starttls') and smtp['auth'] == 'password', 'SMTP_METHOD_UNSUPPORTED')
                text(smtp['username'], 254)
                identifier(smtp['credential_ref'])
                history = account['history']
                fields(history, {'gmail_account_id', 'label_name'}, 'HISTORY_CONFIGURATION_INVALID')
                identifier(history['gmail_account_id'])
                require(history['gmail_account_id'] in data['gmail_accounts'], 'GMAIL_REFERENCE_MISSING')
                require(isinstance(history['label_name'],str),'TEXT_INVALID')
                if history['label_name']:text(history['label_name'],128)
            if 'gmail_account_id' in account:
                gid=account['gmail_account_id']
                require(not account['history'] or account['history']['gmail_account_id']==gid,'ACCOUNT_GMAIL_MISMATCH')
                require(not account['receive'] or 'gmail_account_id' not in account['receive'] or
                        account['receive']['gmail_account_id']==gid,'ACCOUNT_GMAIL_MISMATCH')
        for label, account in data['reply_labels'].items():
            require(isinstance(label, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', label), 'LABEL_ID_INVALID')
            identifier(account)
            require(account in data['mail_accounts'] and data['mail_accounts'][account]['smtp'] is not None,
                    'SENDER_REFERENCE_MISSING')
        if 'integrated_gmail_account_id' in data:
            gid = data['integrated_gmail_account_id']
            identifier(gid)
            require(set(data['gmail_accounts']) == {gid}, 'INTEGRATED_GMAIL_SINGLE_REQUIRED')
            for account in data['mail_accounts'].values():
                require(account.get('gmail_account_id', gid) == gid, 'INTEGRATED_GMAIL_MISMATCH')
                for route in (account['receive'], account['history']):
                    if route:
                        require(route.get('gmail_account_id') == gid, 'INTEGRATED_GMAIL_MISMATCH')
                receiver = account['receive']
                if receiver and receiver['profile_ref'] in data.get('receive_profiles', {}):
                    profile = data['receive_profiles'][receiver['profile_ref']]
                    require(profile['oauth_ref'] == data['gmail_accounts'][gid]['authorization_ref'],
                            'INTEGRATED_GMAIL_AUTHORIZATION_MISMATCH')
        snapshot = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        require(len(snapshot) <= 65536, 'PRODUCT_CONFIGURATION_TOO_LARGE')
        return cls(snapshot)

    def to_dict(self):
        return json.loads(self._snapshot)

    def selected_accounts(self, role):
        require(role in ('receive', 'send'), 'ROLE_INVALID')
        data = self.to_dict()
        if data.get('operation_controls')!='accounts' and data['operating_mode'] not in (('receive_only', 'both') if role == 'receive' else ('send_only', 'both')):
            return ()
        field = 'receive' if role == 'receive' else 'smtp'
        return tuple(sorted(key for key, account in data['mail_accounts'].items()
                            if feature_enabled(account,role)))

    def bind_delivery(self, account_id):
        data = self.to_dict()
        require(account_id in self.selected_accounts('send'), 'SEND_NOT_ENABLED')
        account = data['mail_accounts'][account_id]
        return DeliveryBinding(account_id, account['delivery_revision'], data['revision'],
                               account['history']['gmail_account_id'])

    def public_senders(self):
        """Client projection: no server host, login name, secret/profile refs or OAuth data."""
        data = self.to_dict()
        return tuple(dict(id=key, address=data['mail_accounts'][key]['address'],
                          display_name=data['mail_accounts'][key]['display_name'],
                          delivery_revision=data['mail_accounts'][key]['delivery_revision'],
                          history_account_id=data['mail_accounts'][key]['history']['gmail_account_id'])
                     for key in self.selected_accounts('send'))

    def assert_binding(self, binding, *, prepared_settings):
        # Always compare with the immutable prepare-time snapshot. Current settings
        # alone cannot prove that a revision was assigned correctly.
        require(isinstance(binding, DeliveryBinding) and isinstance(prepared_settings, ProductConfiguration),
                'DELIVERY_BINDING_INVALID')
        require(prepared_settings.bind_delivery(binding.account_id) == binding, 'DELIVERY_BINDING_INVALID')
        current = self.bind_delivery(binding.account_id)
        require(current.delivery_revision == binding.delivery_revision
                and current.gmail_account_id == binding.gmail_account_id, 'DELIVERY_SETTINGS_CHANGED')
        old, new = prepared_settings.to_dict(), self.to_dict()
        require(new['revision'] >= binding.settings_revision, 'DELIVERY_SETTINGS_CHANGED')
        require(delivery_settings(old, old['mail_accounts'][binding.account_id])
                == delivery_settings(new, new['mail_accounts'][binding.account_id]), 'DELIVERY_SETTINGS_CHANGED')


def validate_successor(previous, candidate):
    """Pure staging check; not persistence or an engine reload operation."""
    old, new = previous.to_dict(), candidate.to_dict()
    require(new['revision'] == old['revision'] + 1, 'SETTINGS_REVISION_CONFLICT')
    if 'integrated_gmail_account_id' in old:
        require(new.get('integrated_gmail_account_id') == old['integrated_gmail_account_id'],
                'INTEGRATED_GMAIL_CHANGE_REQUIRES_MIGRATION')
    # Disable old identities rather than erasing their job/config references.
    require(set(old['mail_accounts']) <= set(new['mail_accounts']), 'ACCOUNT_RETENTION_REQUIRED')
    require(set(old['gmail_accounts']) <= set(new['gmail_accounts']), 'GMAIL_RETENTION_REQUIRED')
    for key, account in old['mail_accounts'].items():
        current = new['mail_accounts'][key]
        changed = delivery_settings(old, account) != delivery_settings(new, current)
        require(current['delivery_revision'] == account['delivery_revision'] + int(changed),
                'DELIVERY_REVISION_CONFLICT')
        # Receiver profile revisions/identity are handled by the v1 adapter later.
        # A different opaque profile cannot silently inherit an existing receiver DB.
        if account['receive'] and current['receive']:
            require(account['receive']['profile_ref'] == current['receive']['profile_ref'], 'RECEIVER_IDENTITY_CHANGED')
    return candidate
