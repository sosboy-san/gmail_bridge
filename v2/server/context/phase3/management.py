"""Opt-in management module for the existing WSGI API; no Docker/SMTP I/O.

Only an independently scoped, verified bearer can read or save settings.
The public HTML shell contains no settings, secrets or authentication material.
Google registration is separately injected and disabled in existing factories.
"""
from contextlib import closing
from pathlib import Path
import threading

from phase3.errors import check, ApiError
from phase3.product_config import ProductConfigError

ASSETS = Path(__file__).with_name('management_web')


class Management:
    def __init__(self, store_factory, authenticator, gmail_registration=None, web_login=None, registration_factory=None, mail_settings=None, notifications=None, receive_watchdog=None, receive_initialization=None):
        check(getattr(authenticator, 'required_scope', None) == 'bridge.manage', 'MANAGEMENT_AUTH_CONFIGURATION')
        check(callable(store_factory), 'MANAGEMENT_STORE_CONFIGURATION')
        self.store_factory, self.auth = store_factory, authenticator
        self.gmail_registration = gmail_registration
        self.web_login = web_login
        self.registration_factory = registration_factory
        self.registration_lock = threading.Lock()
        self.mail_settings=mail_settings
        self.notifications=notifications
        self.receive_watchdog=receive_watchdog
        self.receive_initialization=receive_initialization
        self.send_control=None
        self.send_accept=False
        self.receive_control=None
        self.send_review=None
        self.account_operations=None
        self.maintenance=None
        self.google_clients=None
        self.connect_registration=None

    def require_gmail_reauthorization_stopped(self):
        """Same-mailbox credential refresh does not resolve or resend old jobs."""
        with closing(self.store_factory()) as store:
            accounts=(store.current()['settings'] or {}).get('mail_accounts',{})
        if not accounts:return
        for control in (self.send_control,self.receive_control):
            check(control is not None,'GMAIL_SWITCH_GUARD_REQUIRED',409)
            state=control.status()
            check(not state['enabled'] and state['phase'] in ('WAITING','STOPPED')
                  and not state.get('error') and not state.get('recovery_pending')
                  and not state.get('recovery_blocked'),'GMAIL_SWITCH_STOP_REQUIRED',409)

    def require_gmail_switch_stopped(self):
        """Changing the installation's mailbox is a maintenance operation."""
        with closing(self.store_factory()) as store:
            accounts=(store.current()['settings'] or {}).get('mail_accounts',{})
        if not accounts:return
        for control in (self.send_control,self.receive_control):
            check(control is not None,'GMAIL_SWITCH_GUARD_REQUIRED',409)
            state=control.status()
            check(not state['enabled'] and state['phase'] in ('WAITING','STOPPED')
                  and not state.get('error') and not state.get('recovery_pending')
                  and not state.get('recovery_blocked') and not state.get('attention',{}).get('count'),
                  'GMAIL_SWITCH_STOP_REQUIRED',409)
        guard=getattr(self,'gmail_switch_jobs',None)
        check(callable(guard),'GMAIL_SWITCH_GUARD_REQUIRED',409)
        guard()

    def gmail_change_pending(self):
        with closing(self.store_factory()) as store:
            current=store.current()
            if not current['requested_revision']:return False
            before=store.snapshot(current['requested_revision']).to_dict().get('gmail_accounts',{})
            return any(key in before and before[key]['mailbox'].casefold()!=value['mailbox'].casefold()
                       for key,value in (current['settings'] or {}).get('gmail_accounts',{}).items())

    def get_registration(self, *, for_connect=False, for_callback=False):
        # Pocket ID can be verified before the new Google client is registered.
        # Only authenticated Google routes call this; existing credentials stay untouched.
        with self.registration_lock:
            if for_callback and self.connect_registration is not None:
                return self.connect_registration
            if for_connect and self.google_clients is not None:
                self.connect_registration = self.google_clients.registration()
                return self.connect_registration
            if self.gmail_registration is None and self.registration_factory is not None:
                try:self.gmail_registration = self.registration_factory()
                except FileNotFoundError:return None
            if for_connect:
                self.connect_registration=self.gmail_registration
            return self.gmail_registration

    def authenticate(self, token):
        return self.auth.authenticate(token)

    def route(self, method, path, body):
        if method=='POST' and self.maintenance is not None and not path.startswith('/v1/manage/maintenance'):
            from phase3.v1_receiver import file_lock
            with file_lock(self.maintenance.directory/'maintenance.lock'):
                return self._route(method,path,body)
        return self._route(method,path,body)

    def _route(self, method, path, body):
        if method=='POST' and path in ('/v1/manage/send-control','/v1/manage/receive-control','/v1/manage/mail-settings/account-state'):
            with closing(self.store_factory()) as store:settings=store.current()['settings'] or {}
            check(settings.get('operation_controls')!='accounts','ACCOUNT_SWITCH_USE_FEATURE',409)
        if path.startswith('/v1/manage/maintenance'):
            check(self.maintenance is not None,'MAINTENANCE_NOT_CONFIGURED',503)
            return 200,self.maintenance.route(method,path.removeprefix('/v1/manage/maintenance'),body)
        if path=='/v1/manage/account-operations':
            check(method in ('GET','POST'),'METHOD_REJECTED',405)
            check(self.account_operations is not None,'ACCOUNT_CONTROLS_NOT_CONFIGURED',503)
            if method=='POST':
                check(not self.gmail_change_pending(),'GMAIL_SWITCH_APPLY_REQUIRED',409)
                return 200,self.account_operations.toggle(body)
            return 200,self.account_operations.status()
        try:
            if path.startswith('/v1/manage/send-review/'):
                check(method in ('GET','POST'),'METHOD_REJECTED',405)
                if self.send_review is None:return 200,{'available':False,'items':[]}
                operation=path.removeprefix('/v1/manage/send-review/')
                return 200,self.send_review.status(operation=operation) if method=='GET' else self.send_review.act(body,operation=operation)
            if path=='/v1/manage/send-review':
                check(method in ('GET','POST'),'METHOD_REJECTED',405)
                if self.send_review is None:return 200,{'available':False,'items':[]}
                return 200,self.send_review.status() if method=='GET' else self.send_review.act(body)
            if path in ('/v1/manage/google-client', '/v1/manage/google-client/discard'):
                check(method in ('GET', 'POST') and (method != 'GET' or path.endswith('google-client')),
                      'METHOD_REJECTED', 405)
                if method == 'GET':
                    return 200, self.google_clients.status() if self.google_clients else {'available': False}
                check(self.google_clients is not None, 'GOOGLE_CLIENT_NOT_CONFIGURED', 503)
                if not path.endswith('/discard'):self.require_gmail_switch_stopped()
                pending = getattr(self.connect_registration, 'attempts', {})
                check(not any(a['deadline'] > self.connect_registration.clock() for a in pending.values()),
                      'GOOGLE_CLIENT_OAUTH_PENDING', 409)
                confirmations=getattr(self.connect_registration,'pending',{})
                check(not any(a['deadline']>self.connect_registration.clock() for a in confirmations.values()),
                      'GOOGLE_CONFIRMATION_PENDING',409)
                return 200, (self.google_clients.discard(body) if path.endswith('/discard') else self.google_clients.save(body))
            if path in ('/v1/manage/receive-control','/v1/manage/receive-control/recover'):
                check(method in ('GET','POST'),'METHOD_REJECTED',405)
                if self.receive_control is None:return 200,{'available':False}
                if path.endswith('/recover'):
                    check(method=='POST' and isinstance(body,dict) and set(body)=={'expected_epoch'},'SETTINGS_INVALID')
                    self.receive_control.request_recovery(body['expected_epoch'])
                elif method=='POST':
                    check(isinstance(body,dict) and set(body)=={'enabled','expected_epoch'},'SETTINGS_INVALID')
                    check(type(body['enabled']) is bool and type(body['expected_epoch']) is int,'SEND_CONTROL_INVALID')
                    check(not body['enabled'] or not self.gmail_change_pending(),'GMAIL_SWITCH_APPLY_REQUIRED',409)
                    if body['enabled'] and self.receive_initialization is not None:
                        check(self.receive_control.status()['epoch']==body['expected_epoch'],'SEND_CONTROL_CONFLICT',409)
                        self.receive_initialization.prepare_start()
                    self.receive_control.configure(body['enabled'],body['expected_epoch'])
                status=self.receive_control.status()
                if not status['enabled'] and self.receive_initialization is not None:
                    try:self.receive_initialization.prepare_start(queue=False)
                    except ProductConfigError as error:
                        status.update(setup_required=True,setup_reason=str(error),can_enable=False)
                return 200,status
            if path=='/v1/manage/send-control/recover':
                check(method=='POST','METHOD_REJECTED',405)
                check(self.send_control is not None and self.send_accept,'SEND_RECOVERY_UNAVAILABLE',409)
                check(isinstance(body,dict) and set(body)=={'expected_epoch'},'SETTINGS_INVALID')
                self.send_control.request_recovery(body['expected_epoch'])
                return self.route('GET','/v1/manage/send-control',None)
            if path=='/v1/manage/receive-initialization':
                check(method in ('GET','POST'),'METHOD_REJECTED',405)
                if method=='GET':return 200,self.receive_initialization.status() if self.receive_initialization else {'available':False}
                check(self.receive_initialization is not None,'RECEIVE_INIT_NOT_CONNECTED',503)
                return 200,self.receive_initialization.request(body)
            if path=='/v1/manage/send-control':
                check(method in ('GET','POST'),'METHOD_REJECTED',405)
                if self.send_control is None:return 200,{'available':False}
                if method=='POST':
                    check(isinstance(body,dict) and set(body)=={'enabled','expected_epoch'},'SETTINGS_INVALID')
                    check(not body['enabled'] or not self.gmail_change_pending(),'GMAIL_SWITCH_APPLY_REQUIRED',409)
                    self.send_control.configure(body['enabled'],body['expected_epoch'])
                with closing(self.store_factory()) as store:
                    revision=store.status()['consumers']['api']['applied_revision']
                status=self.send_control.status(revision)
                if not self.send_accept:status.update(ready=False,reason='API_ACCEPT_DISABLED',can_recover=False)
                return 200,status
            if path=='/v1/manage/receiver-status':
                check(method=='GET','METHOD_REJECTED',405)
                return 200,self.receive_watchdog.status() if self.receive_watchdog else {'available':False}
            if path=='/v1/manage/notifications':
                if method=='GET':return 200,self.notifications.status() if self.notifications else {'available':False}
                check(method=='POST','METHOD_REJECTED',405)
                check(self.notifications is not None,'NOTIFICATIONS_NOT_CONFIGURED',503)
                return 200,self.notifications.save(body)
            if path=='/v1/manage/mail-settings/test' and method=='POST':
                check(self.mail_settings is not None,'MAIL_SETTINGS_NOT_CONFIGURED',503)
                return 200,self.mail_settings.test_connection(body)
            if path=='/v1/manage/mail-settings/account-state' and method=='POST':
                check(self.mail_settings is not None,'MAIL_SETTINGS_NOT_CONFIGURED',503)
                receiving=False
                if isinstance(body,dict) and body.get('enabled') is True and self.receive_initialization is not None:
                    state=self.receive_initialization.status()
                    account=next((a for a in state['accounts'] if a['id']==body.get('account_id')),None)
                    receiving=account is not None
                    check(account is None or account['state'] in ('INITIALIZED','PLANNED','COMPLETED','QUEUED'),
                          'RECEIVE_INIT_POLICY_REQUIRED',409)
                result=self.mail_settings.set_account_enabled(body)
                if body['enabled'] and receiving and self.receive_initialization is not None and self.receive_control is not None and self.receive_control.status()['enabled']:
                    self.receive_initialization.prepare_start()
                return 200,result
            if path=='/v1/manage/mail-settings':
                if method=='GET':return 200,self.mail_settings.status() if self.mail_settings else {'available':False}
                check(method=='POST','METHOD_REJECTED',405)
                check(self.mail_settings is not None,'MAIL_SETTINGS_NOT_CONFIGURED',503)
                if self.gmail_change_pending():self.require_gmail_switch_stopped()
                if isinstance(body,dict) and 'editing_accounts' in body:
                    with closing(self.store_factory()) as store:current=store.current()
                    for key in body['editing_accounts']:
                        account=(current['settings'] or {}).get('mail_accounts',{}).get(key)
                        if not account:continue
                        check(not account['enabled'],'MAIL_ACCOUNT_STOP_REQUIRED',409)
                        for role,control in (('send',self.send_control),('receive',self.receive_control)):
                            if not account.get('smtp' if role=='send' else 'receive') or control is None:continue
                            status=control.status()
                            check((not status['enabled'] and status['phase'] in ('WAITING','STOPPED','ERROR')) or
                                  current['consumers'][role]['applied_revision']==current['saved_revision'],
                                  'MAIL_ACCOUNT_STOP_PENDING',409)
                if isinstance(body,dict) and 'editing_features' in body and self.account_operations:
                    states=self.account_operations.status()['accounts']
                    for key,roles in body['editing_features'].items():
                        for role in ('send','receive'):
                            if key in states and (role in roles or 'common' in roles):
                                check(states[key][role]['editable'],'MAIL_ACCOUNT_STOP_PENDING',409)
                return 200,self.mail_settings.save(body)
            if path=='/v1/manage/mail-settings/apply' and method=='POST':
                check(self.mail_settings is not None,'MAIL_SETTINGS_NOT_CONFIGURED',503)
                check(isinstance(body,dict) and set(body)=={'revision'},'SETTINGS_INVALID')
                if self.gmail_change_pending():self.require_gmail_switch_stopped()
                return 200,self.mail_settings.apply(body['revision'])
            with closing(self.store_factory()) as store:
                return self.store_route(store, method, path, body)
        except ProductConfigError as exc:
            # Product validators expose fixed codes only, never input values.
            code = str(exc)
            raise ApiError(409 if code.endswith('CONFLICT') else 400, code) from None

    def store_route(self, store, method, path, body):
        if path == '/v1/manage/settings' and method == 'GET':
            return 200, store.current()
        if path == '/v1/manage/settings' and method == 'POST':
            check(isinstance(body, dict) and set(body) == {'expected_revision', 'settings'}, 'SETTINGS_INVALID')
            from phase3.product_config import ProductConfiguration
            from phase3.receive_profiles import deletion_activations
            candidate=ProductConfiguration.from_dict(body['settings']).to_dict()
            previous=store.current()['settings']
            if previous:
                from phase3.account_operations import validate_running_changes
                validate_running_changes(previous,candidate,{})
            check(not previous or candidate['gmail_accounts']==previous['gmail_accounts'], 'GOOGLE_REGISTRATION_REQUIRED')
            check(not deletion_activations(store.current()['settings'] or {},candidate),
                  'RECEIVE_DELETION_CONFIRMATION_REQUIRED')
            return 200, store.save(body['settings'], body['expected_revision'])
        if path == '/v1/manage/apply-request' and method == 'POST':
            check(isinstance(body, dict) and set(body) == {'revision'}, 'SETTINGS_INVALID')
            if self.gmail_change_pending():self.require_gmail_switch_stopped()
            return 200, store.request_apply(body['revision'])
        raise ApiError(404, 'NOT_FOUND')

    def asset(self, path):
        names = {'/manage/': ('index.html', 'text/html; charset=utf-8'),
                 '/manage/app.js': ('app.js', 'application/javascript; charset=utf-8'),
                 '/manage/maintenance.js': ('maintenance.js', 'application/javascript; charset=utf-8'),
                 '/manage/style.css': ('style.css', 'text/css; charset=utf-8')}
        if path not in names:
            return None
        name, mime = names[path]
        return (ASSETS / name).read_bytes(), mime


def mount_management(api, store_factory, authenticator):
    """Explicit local/deployment composition point. Existing factories unchanged.

    A request-scoped SettingsStore is required for threaded production servers.
    Do not share sqlite connections between WSGI threads.
    """
    api.management = Management(store_factory, authenticator)
    return api
