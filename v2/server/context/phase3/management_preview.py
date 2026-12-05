"""Local UI preview, synthetic settings ONLY, no mail engines or real credentials.

    python -m phase3.management_preview

Loopback-only ephemeral database. Authentication is a synthetic server-side
fixture, NOT a deployment option or a Pocket ID login implementation.
"""
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server, WSGIRequestHandler
import argparse
import json
import secrets
from types import SimpleNamespace
from urllib.parse import urlencode, parse_qs
from html import escape

from phase3.api import Api
from phase3.errors import ApiError
from phase3.management import Management
from phase3.settings_store import SettingsStore
from phase3.gmail_registration import GmailRegistration, CredentialGenerations, CALLBACK


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass

    def get_stderr(self):
        return StringIO()


class PreviewAuth:
    required_scope = 'bridge.manage'

    def __init__(self):
        self.token = secrets.token_hex(32)

    def authenticate(self, token):
        if not secrets.compare_digest(token, self.token):
            raise ApiError(401, 'UNAUTHORIZED')
        return SimpleNamespace(session_tag='local-synthetic-manager')


class NoSending:
    def authenticate(self, token):
        raise ApiError(403, 'PREVIEW_NO_SENDING')


class DemoGoogle:
    """Synthetic provider: never imports or calls a network client."""
    demo = True

    def __init__(self):
        self.pending = {}

    def authorization_url(self, state, challenge, scopes, redirect):
        self.pending[state] = (challenge, scopes)
        return '/oauth/demo?' + urlencode({'state':state})

    def exchange(self, code, verifier, redirect):
        import base64, hashlib
        challenge, scopes = self.pending.pop(code)
        if base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=') != challenge:
            raise ApiError(400,'DEMO_PKCE_INVALID')
        return dict(access_token='SYNTHETIC-ACCESS',refresh_token='SYNTHETIC-REFRESH',
                    token_type='Bearer',scope=' '.join(scopes),expires_in=3600)

    def profile(self, token):
        return {'emailAddress':'demo@example.com'}


def application(path, host, oauth_directory=None, login_demo=False, mail_directory=None,notification_directory=None):
    auth = PreviewAuth()
    management = Management(lambda: SettingsStore(path), auth)
    if notification_directory is not None:
        from phase3.notification_settings import NotificationSettings
        from phase3.v1_receiver import ReceiverSecrets
        management.notifications=NotificationSettings(lambda:SettingsStore(path),ReceiverSecrets(notification_directory))
    if login_demo:
        from phase3.management_login_demo import demo_login
        management.web_login=demo_login('http://'+host)
        management.auth=management.web_login.auth
    if oauth_directory is not None:
        management.gmail_registration = GmailRegistration(lambda:SettingsStore(path),
            CredentialGenerations(oauth_directory), DemoGoogle(), 'http://'+host+CALLBACK)
    if mail_directory is not None:
        from phase3.mail_settings import MailSettings,MailSecretStore,LocalConfigurationConsumer
        factory=lambda:SettingsStore(path)
        vault=MailSecretStore(mail_directory)
        consumer=LocalConfigurationConsumer(factory,vault,[
            ('smtp','smtp.example.com',465,'implicit','password'),
            ('imap','imap.example.com',143,'starttls','password')])
        management.mail_settings=MailSettings(factory,vault,
            lambda:management.gmail_registration.status() if management.gmail_registration else {'accounts':{}},consumer)
    api = Api(None, NoSending(), host=host, origins=['http://' + host],
              allow_local_http=True, management=management)

    def preview(env, start_response):
        origin = env.get('HTTP_ORIGIN')
        public_shell = env.get('REQUEST_METHOD') == 'GET' and env.get('PATH_INFO') in (
            '/manage/', '/manage/app.js', '/manage/style.css')
        if (env.get('REMOTE_ADDR') not in ('127.0.0.1', '::1') or env.get('HTTP_HOST') != host
                or origin not in (None, 'http://' + host)
                or (not public_shell and env.get('HTTP_SEC_FETCH_SITE') not in (None, 'none', 'same-origin'))
                or (env.get('REQUEST_METHOD') == 'POST' and origin != 'http://' + host)):
            raw = b'{"error":"PREVIEW_ORIGIN_REJECTED"}'
            start_response('403 Forbidden', [('Content-Type', 'application/json'), ('Content-Length', str(len(raw)))])
            return [raw]
        env = dict(env)
        if login_demo and env.get('PATH_INFO')=='/auth/manage/demo' and env.get('REQUEST_METHOD')=='GET':
            params=parse_qs(env.get('QUERY_STRING',''));state=params.get('state',[''])[0]
            target='/auth/manage/callback?'+urlencode({'state':state,'code':state})
            raw=('<!doctype html><meta charset="utf-8"><h1>Pocket ID管理者ログインの模擬確認</h1>'
                 '<p>外部通信なし。権限：openid offline_access bridge.manage。署名付き合成tokenをサーバー内で検証します。</p>'
                 '<a href="'+escape(target,quote=True)+'">模擬管理者でログイン</a>').encode()
            start_response('200 OK',[('Content-Type','text/html; charset=utf-8'),('Content-Length',str(len(raw))),
                ('Cache-Control','no-store'),('Referrer-Policy','no-referrer'),
                ('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'; base-uri 'none'")])
            return [raw]
        if oauth_directory is not None and env.get('PATH_INFO') == '/oauth/demo' and env.get('REQUEST_METHOD') == 'GET':
            params = parse_qs(env.get('QUERY_STRING',''))
            state = params.get('state',[''])[0]
            scopes = management.gmail_registration.provider.pending.get(state,('',()))[1]
            target = CALLBACK+'?'+urlencode({'state':state,'code':state})
            raw = ('<!doctype html><meta charset="utf-8"><title>ローカル模擬認可</title><h1>Google接続の模擬確認</h1>'
                   '<p>Googleへの通信はありません。確認アカウント：demo@example.com</p>'
                   '<p>権限：'+escape(' '.join(scopes))+'</p>'
                   '<a href="'+escape(target,quote=True)+'">模擬認可してアカウントを確認する</a>').encode()
            start_response('200 OK',[('Content-Type','text/html; charset=utf-8'),('Content-Length',str(len(raw))),
                ('Cache-Control','no-store'),('Referrer-Policy','no-referrer'),('X-Frame-Options','DENY'),
                ('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'; base-uri 'none'")])
            return [raw]
        # Only management routes get the fixture grant. No grant leaves server.
        if not login_demo and env.get('PATH_INFO', '').startswith('/v1/manage/'):
            env['HTTP_AUTHORIZATION'] = 'Bearer ' + auth.token
        return api(env, start_response)
    return preview


def main():
    parser = argparse.ArgumentParser(description='Local synthetic management UI; no real credentials or mail')
    parser.add_argument('--empty', action='store_true', help='Start with no registered settings for first-use UI checks')
    parser.add_argument('--oauth-demo', action='store_true', help='Synthetic OAuth only; never connects to Google')
    parser.add_argument('--login-demo', action='store_true', help='Signed synthetic Pocket ID login; no external network')
    parser.add_argument('--mail-settings-demo',action='store_true',help='Protected synthetic account settings and local configuration consumer; no mail')
    parser.add_argument('--receive-settings-demo',action='store_true',help='Synthetic receive notification settings; no receiver or external network')
    args = parser.parse_args()
    with TemporaryDirectory(prefix='gsb-settings-preview-') as folder:
        path = Path(folder) / 'settings.sqlite'
        example = json.loads((Path(__file__).resolve().parents[1] / 'deploy/product-settings.example.json').read_text())
        # Neutral synthetic UI sample. Never changes a user's persisted names.
        account = example['mail_accounts']['external-main']
        account.update(address='user@example.com', display_name='user@example.com')
        account['smtp'].update(host='smtp.example.com', username='user@example.com')
        example['gmail_accounts']['gmail-main']['mailbox'] = 'history@example.com'
        if args.receive_settings_demo:
            from phase3.notification_settings import DEFAULTS
            example['operating_mode']='both'
            account['receive']=dict(authority='managed',profile_ref='receiver-example',
                imap=dict(host='imap.example.com',port=143,tls='starttls',auth='password',username='user@example.com',
                          mailbox='INBOX',credential_ref='synthetic-imap'),gmail_account_id='gmail-main',label_name='External')
            example['receive_profiles']={'receiver-example':dict(engine='gmail_bridge_v1_1_1',options={'notification':dict(DEFAULTS)},
                oauth_ref='synthetic-oauth',notification_token_ref=None,sender_filters={})}
        with closing(SettingsStore(path)) as store:
            if not args.empty:
                store.save(example, 0)
        server = make_server('127.0.0.1', 0, lambda env, response: [], handler_class=QuietHandler)
        host = '127.0.0.1:' + str(server.server_port)
        private = Path(folder) / 'private'
        if args.oauth_demo: private.mkdir(mode=0o700)
        mail_private=Path(folder)/'mail-private'
        if args.mail_settings_demo:mail_private.mkdir(mode=0o700)
        notification_private=Path(folder)/'ntfy-private'
        if args.receive_settings_demo:notification_private.mkdir(mode=0o700)
        server.set_app(application(path, host, private if args.oauth_demo else None,args.login_demo,
                                   mail_private if args.mail_settings_demo else None,
                                   notification_private if args.receive_settings_demo else None))
        print('LOCAL_SYNTHETIC_PREVIEW http://' + host + '/manage/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == '__main__':
    main()
