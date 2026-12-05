"""Explicit management composition; never called by existing NAS factories.

The caller opts into network separately. JSON configuration cannot enable it.
No Docker, Inbox, sending, migration or activation operations are performed.
"""
import json
from pathlib import Path
import threading
import time

from phase3.errors import ApiError, check
from phase3.oidc import AccessAuthenticator, KeyCache, strict_json
from phase3.management import Management
from phase3.management_login import ManagementLogin, PocketProvider, CALLBACK as POCKET_CALLBACK
from phase3.gmail_registration import GmailRegistration, GoogleProvider, CredentialGenerations, CALLBACK


def protected_json(path):
    path=Path(path).absolute()
    guard=CredentialGenerations(path.parent)
    guard._check(path)
    with path.open('rb') as stream:raw=stream.read(65537)
    check(len(raw)<=65536,'MANAGEMENT_SECRET_FILE_INVALID')
    try:
        value=strict_json(raw)
        check(isinstance(value,dict),'MANAGEMENT_SECRET_FILE_INVALID')
        return value
    except Exception:
        raise ApiError(400,'MANAGEMENT_SECRET_FILE_INVALID') from None


class SetupSendDenied:
    def authenticate(self, token):
        raise ApiError(403, 'SETUP_NO_SENDING')


def setup_application(server, management, factory, *, allow_network=False):
    """Same management API, without loading legacy sending config or an Inbox.

    Used during a fresh installation's account/connection setup. Delivery and
    receiving are deliberately unavailable, including with a valid send token.
    """
    import ipaddress
    from urllib.parse import urlsplit
    from phase3.api import Api
    check(isinstance(server,dict) and set(server)=={'mode','host','bind_host','port','trusted_proxy'}
          and server['mode']=='setup-only','SETUP_CONFIGURATION')
    host=server['host']
    check(isinstance(host,str) and management['origin']=='https://'+host
          and urlsplit(management['origin']).netloc==host
          and type(server['port']) is int and 1024<=server['port']<=65535,'SETUP_CONFIGURATION')
    for key in ('bind_host','trusted_proxy'):
        check(ipaddress.ip_address(server[key]).version==4,'SETUP_CONFIGURATION')
    check(not ipaddress.ip_address(server['trusted_proxy']).is_unspecified,'SETUP_CONFIGURATION')
    check(not set(management)&{'settings_sender','receive_initialization','receive_watchdog'},'SETUP_MAIL_DISABLED')
    api=Api(None,SetupSendDenied(),host=host,origins=['https://'+host])
    attach_management(api,management,factory,allow_network=allow_network)
    return api


class RenewingKeys:
    """Reuse existing pinned discovery/JWKS validation, with bounded recovery."""
    def __init__(self, cache, allow_network, clock=time.time):
        self.cache,self.allowed,self.clock=cache,allow_network,clock
        self.lock=threading.Lock();self.retry_after=0

    def keys(self):
        try:return self.cache.keys()
        except ApiError:pass
        with self.lock:
            try:return self.cache.keys()
            except ApiError:pass
            check(self.allowed and self.clock()>=self.retry_after,'AUTH_KEYS_UNAVAILABLE',503)
            self.retry_after=self.clock()+60
            self.cache.refresh(allow_network=True)
            return self.cache.keys()


def attach_management(api, config, store_factory, *, allow_network=False):
    """Only synthetic files are loaded in local tests. Runtime retains own guard.

    Store factory must provide the independent settings SQLite, not an Inbox.
    HTTPS uses the exact existing Api host; proxy trust stays in its server.
    """
    check(set(config)-{'external_mail','notifications','receive_watchdog','settings_sender','receive_initialization'}=={'origin','pocket_id','google','session_seconds'},'MANAGEMENT_RUNTIME_CONFIGURATION')
    origin=config['origin']
    check(origin=='https://'+api.host,'MANAGEMENT_RUNTIME_ORIGIN')
    pocket=config['pocket_id']; google=config['google']
    check(set(pocket)=={'issuer','audience','subject','client_id','client_secret_file','jwks_cache','jwks_uri'}
          and set(google)=={'web_client_file','credential_directory'},'MANAGEMENT_RUNTIME_CONFIGURATION')
    secret=protected_json(pocket['client_secret_file'])
    check(set(secret)=={'client_secret'},'MANAGEMENT_SECRET_FILE_INVALID')
    provider=PocketProvider(pocket['issuer'],pocket['client_id'],secret['client_secret'],allow_network=allow_network)
    keys=RenewingKeys(KeyCache(pocket['jwks_cache'],pocket['issuer'],pocket['jwks_uri']),allow_network)
    auth=AccessAuthenticator(issuer=pocket['issuer'],audience=pocket['audience'],subject=pocket['subject'],
        clients=[pocket['client_id']],cache=keys,required_scope='bridge.manage')
    login=ManagementLogin(provider,auth,origin+POCKET_CALLBACK,session_seconds=config['session_seconds'])
    def registration():
        web=protected_json(google['web_client_file'])
        check(set(web)=={'web'} and isinstance(web['web'],dict),'GOOGLE_WEB_CLIENT_REQUIRED')
        web=web['web']
        check(isinstance(web.get('client_id'),str) and 0<len(web['client_id'])<=512 and
              isinstance(web.get('client_secret'),str) and 0<len(web['client_secret'])<=4096 and
              web.get('auth_uri')=='https://accounts.google.com/o/oauth2/auth' and
              web.get('token_uri')=='https://oauth2.googleapis.com/token' and
              isinstance(web.get('redirect_uris'),list) and origin+CALLBACK in web['redirect_uris'],
              'GOOGLE_WEB_CLIENT_CONFIGURATION')
        google_provider=GoogleProvider(web['client_id'],web['client_secret'],allow_network=allow_network)
        return GmailRegistration(store_factory,CredentialGenerations(google['credential_directory']),
                                 google_provider,origin+CALLBACK)
    api.management=Management(store_factory,auth,web_login=login,registration_factory=registration)
    if 'receive_initialization' in config:
        check(type(config['receive_initialization']) is bool,'MANAGEMENT_RUNTIME_CONFIGURATION')
        from phase3.receive_initialization import ReceiveInitialization
        api.management.receive_initialization=ReceiveInitialization(store_factory,worker_connected=config['receive_initialization'])
    if 'external_mail' in config:
        from phase3.mail_settings import MailSettings,MailSecretStore,ProtocolMailSecrets
        option=config['external_mail']
        check(isinstance(option,dict) and set(option)-{'imap_secret_directory','prepared_smtp','connection_test_endpoints'}=={'secret_directory'},'MANAGEMENT_RUNTIME_CONFIGURATION')
        def status():
            current=api.management.get_registration()
            return current.status() if current else {'accounts':{}}
        # No acknowledgement on behalf of the hardcoded legacy mail Workers.
        vault=(ProtocolMailSecrets(option['secret_directory'],option['imap_secret_directory']) if 'imap_secret_directory' in option
               else MailSecretStore(option['secret_directory']))
        probe=None
        if 'connection_test_endpoints' in option:
            from phase3.mail_connections import MailConnectionProbe
            endpoints=option['connection_test_endpoints']
            check(isinstance(endpoints,list) and all(isinstance(e,list) and len(e)==5
                and e[0] in ('smtp','imap') and isinstance(e[1],str) and type(e[2]) is int
                and 1<=e[2]<=65535 and e[3] in ('implicit','starttls') and e[4]=='password'
                for e in endpoints),'MANAGEMENT_RUNTIME_CONFIGURATION')
            probe=MailConnectionProbe(endpoints)
        api.management.mail_settings=MailSettings(store_factory,vault,status,
            prepared_smtp=option.get('prepared_smtp'),connection_probe=probe)
    if 'notifications' in config:
        from phase3.notification_settings import NotificationSettings
        from phase3.v1_receiver import ReceiverSecrets
        option=config['notifications']
        check(isinstance(option,dict) and set(option)=={'secret_directory'},'MANAGEMENT_RUNTIME_CONFIGURATION')
        api.management.notifications=NotificationSettings(store_factory,ReceiverSecrets(option['secret_directory']))
    if 'receive_watchdog' in config:
        check('notifications' in config,'MONITOR_NOTIFICATIONS_NOT_CONFIGURED')
        from phase3.receive_watchdog import ReceiveWatchdog,NtfySender
        from phase3.v1_receiver import ReceiverSecrets
        api.management.receive_watchdog=ReceiveWatchdog(store_factory,config['receive_watchdog'],
            NtfySender(ReceiverSecrets(config['notifications']['secret_directory']),allow_network=allow_network))
    return api


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description='Opt-in existing API plus web management; never starts a Worker')
    parser.add_argument('--config',required=True)
    parser.add_argument('--management-config',required=True)
    parser.add_argument('--settings-db',required=True)
    parser.add_argument('--setup-only',action='store_true')
    parser.add_argument('--run',action='store_true')
    args=parser.parse_args(argv)
    if not args.run:
        print('MANAGEMENT_OFFLINE_NO_NETWORK')
        return 0
    # Actual invocation is a deployment step, not part of local offline tests.
    import signal
    from phase3.config import Configuration
    from phase3.runtime import Application,server_options,run_server,cache_for
    from phase3.key_refresh import KeyRefresher
    from phase3.settings_store import SettingsStore
    from phase3.api import Api
    from waitress import create_server
    stop=threading.Event()
    key_refresher=None
    watchdog_thread=None
    previous={s:signal.signal(s,lambda *_:stop.set()) for s in (signal.SIGINT,signal.SIGTERM)}
    try:
        if args.setup_only:
            current=protected_json(args.config)
            config=protected_json(args.management_config)
            api=setup_application(current,config,lambda:SettingsStore(Path(args.settings_db).absolute()),allow_network=True)
            server=create_server(api,**server_options(current))
            print('MANAGEMENT_SETUP_ONLY_NO_RECEIVER_OR_SENDER',flush=True)
            run_server(server,stop)
            return 0
        current=Configuration.load(args.config)
        key_refresher=KeyRefresher(cache_for(current),allow_network=True,stop=stop,
            on_status=lambda marker:print(marker,flush=True))
        key_refresher.start()  # Preserve the existing sending API's JWKS renewal.
        app=Application(current)
        settings=Path(args.settings_db).absolute()
        # Keep the new settings ledger physically separate from every sending DB.
        inbox=Path(current['inbox']).absolute()
        check(not settings.is_relative_to(inbox) and not inbox.is_relative_to(settings),'MANAGEMENT_STORE_NOT_DEDICATED')
        config=strict_json(Path(args.management_config).read_bytes())
        api=Api(None,app.auth,host=current['host'],origins=['https://'+current['host']])
        attach_management(api,config,lambda:SettingsStore(settings),allow_network=True)
        app.management=api.management
        if 'settings_sender' in config:
            from phase3.configured_api import connect_settings_sender
            connect_settings_sender(app,config,lambda:SettingsStore(settings),allow_network=True)
        if api.management.receive_watchdog is not None:
            watchdog_thread=api.management.receive_watchdog.start(stop)
        server=create_server(app,**server_options(current))
        run_server(server,stop)
        return 0
    except Exception:
        print('MANAGEMENT_START_FAILED_NO_RETRY')
        return 1
    finally:
        stop.set()
        if key_refresher is not None:key_refresher.close()
        if watchdog_thread is not None:watchdog_thread.join(timeout=12)
        for sig,handler in previous.items():signal.signal(sig,handler)


if __name__=='__main__':
    raise SystemExit(main())
