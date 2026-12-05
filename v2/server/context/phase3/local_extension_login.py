"""Extension login for explicitly configured LAN and VPN networks."""
from contextlib import closing
import hashlib
import ipaddress
import json
import re
import secrets
from urllib.parse import parse_qs, urlsplit

from phase3.api import chromium_extension_origin, unique_json
from phase3.auth import Principal
from phase3.errors import ApiError, check
from phase3.oidc import device_tag


LOCAL_RANGES=tuple(map(ipaddress.ip_network, (
    '127.0.0.0/8','10.0.0.0/8','172.16.0.0/12','192.168.0.0/16',
    '100.64.0.0/10','198.18.0.0/15','::1/128','fc00::/7')))


def local_networks(spec):
    try:networks=tuple(ipaddress.ip_network(value.strip(),strict=True) for value in spec.split(',') if value.strip())
    except ValueError:raise ApiError(400,'LOCAL_LOGIN_NETWORKS_INVALID') from None
    check(all(any(network.version==private.version and network.subnet_of(private) for private in LOCAL_RANGES)
              for network in networks),'LOCAL_LOGIN_NETWORKS_INVALID')
    return networks


def same_http_network(env, networks, added=()):
    try:
        url=urlsplit('http://'+env.get('HTTP_HOST',''))
        address=ipaddress.ip_address('127.0.0.1' if url.hostname=='localhost' else url.hostname)
        peer=ipaddress.ip_address(env.get('REMOTE_ADDR',''))
    except ValueError:
        return False
    if isinstance(peer,ipaddress.IPv6Address) and peer.ipv4_mapped:peer=peer.ipv4_mapped
    if address.is_loopback or peer.is_loopback:return address.is_loopback and peer.is_loopback
    return (any(address in network and peer in network for network in networks) or
            any(address in network for network in networks) and any(peer in network for network in added))


def lan_session_tag(installation_id):
    return hashlib.sha256(('gmb-local-owner-v1:'+installation_id).encode()).hexdigest()


class LocalExtensionLogin:
    page = '/auth/bridge'
    begin = '/v1/local/extension/begin'
    prefix = 'gsb-local-'

    def __init__(self, login, origin, identity, networks, username):
        self.login, self.origin, self.username = login, origin, username
        self.networks = local_networks(networks)
        check(bool(re.fullmatch(r'[A-Za-z0-9_.@-]{1,64}', username)), 'LOCAL_LOGIN_USERNAME_INVALID')
        self.tag = (device_tag(identity['issuer'], identity['subject'], identity['clients']['extension']['id'])
                    if identity else lan_session_tag(login.installation.snapshot()['installation_id']))
        with closing(login.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS extension_grants (
                id TEXT PRIMARY KEY, challenge TEXT UNIQUE NOT NULL, origin TEXT NOT NULL, authority TEXT NOT NULL,
                expires REAL NOT NULL, approved INTEGER NOT NULL DEFAULT 0)''')

    def allows(self, env):
        scheme, host = env.get('wsgi.url_scheme'), env.get('HTTP_HOST','')
        try:
            peer = ipaddress.ip_address(env.get('REMOTE_ADDR',''))
            if scheme == 'https':
                if not self.origin or 'https://' + host != self.origin:
                    return False
            elif scheme == 'http':
                url = urlsplit('http://' + host)
                address = ipaddress.ip_address(url.hostname)
                canonical = f'[{address}]' if address.version == 6 else str(address)
                if url.port is not None and url.port != 80:
                    canonical += f':{url.port}'
                return host==canonical and self.login.http_access(env,self.networks)
            else:
                return False
        except ValueError:
            return False
        if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
            peer = peer.ipv4_mapped
        return any(peer in network for network in self.login.base_networks(self.networks))

    def authority(self, env):
        if env['wsgi.url_scheme']=='http':
            return self.tag+'|http://'+env['HTTP_HOST']
        return self.tag

    def authenticate(self, env, token):
        check(self.allows(env) and token.startswith(self.prefix), 'UNAUTHORIZED', 401)
        verifier = token.removeprefix(self.prefix)
        check(bool(re.fullmatch(r'[a-f0-9]{64}',verifier)), 'UNAUTHORIZED', 401)
        digest = hashlib.sha256(verifier.encode()).hexdigest()
        with closing(self.login.connect()) as db:
            row = db.execute('SELECT origin FROM extension_grants, password WHERE challenge=? AND authority=? AND approved=1 AND expires>? AND enabled=1 AND must_change=0',
                             (digest,self.authority(env),self.login.clock())).fetchone()
        check(row and env.get('HTTP_ORIGIN') in (None,row[0]), 'UNAUTHORIZED', 401)
        return Principal(self.tag)

    def revoke(self, env):
        token = env.get('HTTP_AUTHORIZATION','').removeprefix('Bearer ')
        self.authenticate(env, token)
        digest = hashlib.sha256(token.removeprefix(self.prefix).encode()).hexdigest()
        with closing(self.login.connect()) as db, db:
            db.execute('DELETE FROM extension_grants WHERE challenge=?',(digest,))

    def new_grant(self, challenge, extension, authority):
        check(isinstance(challenge,str) and re.fullmatch(r'[a-f0-9]{64}',challenge), 'LOCAL_LOGIN_INVALID')
        now = self.login.clock()
        selector = secrets.token_hex(16)
        with closing(self.login.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            check(db.execute('SELECT enabled FROM password').fetchone()[0],'LOCAL_LOGIN_DISABLED',403)
            db.execute('DELETE FROM extension_grants WHERE expires<=?', (now,))
            check(db.execute('SELECT count(*) FROM extension_grants WHERE approved=0').fetchone()[0]<64,
                  'LOCAL_LOGIN_BUSY', 429)
            check(not db.execute('SELECT 1 FROM extension_grants WHERE challenge=?',(challenge,)).fetchone(),
                  'LOCAL_LOGIN_INVALID')
            db.execute('INSERT INTO extension_grants(id,challenge,origin,authority,expires) VALUES(?,?,?,?,?)',
                       (selector,challenge,extension,authority,now+300))
        return selector

    def __call__(self, env, start):
        path, method = env['PATH_INFO'], env['REQUEST_METHOD']
        values={}
        headers = [('Cache-Control','no-store'),('Referrer-Policy','same-origin' if path==self.page else 'no-referrer'),
                   ('X-Content-Type-Options','nosniff'),('X-Frame-Options','DENY'),
                   ('Content-Security-Policy',"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")]
        def reply(status, raw, mime='application/json'):
            data = raw.encode()
            start(status,headers+[('Content-Type',mime+'; charset=utf-8'),('Content-Length',str(len(data)))])
            return [data]
        try:
            check(self.allows(env),'LOCAL_LOGIN_NETWORK',403)
            check(self.login.enabled(),'LOCAL_LOGIN_DISABLED',403)
            authority=self.authority(env)
            if path != self.page:
                check(path in (self.begin,self.begin+'/revoke') and not env.get('QUERY_STRING'),'NOT_FOUND',404)
                extension = chromium_extension_origin(env)
                check(extension,'LOCAL_LOGIN_ORIGIN',403)
                headers.extend([('Access-Control-Allow-Origin',extension),('Vary','Origin'),
                                ('Access-Control-Allow-Headers','Content-Type, Authorization'),
                                ('Access-Control-Allow-Methods','POST')])
                if method=='OPTIONS':return reply('204 No Content','')
                check(method=='POST','METHOD_REJECTED',405)
                if path.endswith('/revoke'):
                    self.revoke(env)
                    return reply('200 OK','{}')
                check(env.get('CONTENT_TYPE')=='application/json','LOCAL_LOGIN_INVALID')
                data=json.loads(self.body(env),object_pairs_hook=unique_json)
                check(isinstance(data,dict) and set(data)=={'challenge'},'LOCAL_LOGIN_INVALID')
                selector=self.new_grant(data['challenge'],extension,authority)
                return reply('200 OK',json.dumps({'id':selector}))
            query=parse_qs(env.get('QUERY_STRING',''),max_num_fields=2)
            selectors=query.get('request',[])
            check(len(selectors)==1 and re.fullmatch(r'[a-f0-9]{32}',selectors[0]),'LOCAL_LOGIN_INVALID')
            selector=selectors[0]
            if method=='POST':
                self.login.same_origin(env)
                check(env.get('CONTENT_TYPE')=='application/x-www-form-urlencoded','LOCAL_LOGIN_INVALID')
                values=parse_qs(self.body(env).decode(),max_num_fields=3,keep_blank_values=True)
                check(set(values) in ({'username','password'},{'username','password','new_password'})
                      and all(len(items)==1 for items in values.values()),'LOCAL_LOGIN_INVALID',401)
                def approve(db):
                    now=self.login.clock()
                    check(db.execute('UPDATE extension_grants SET approved=1,expires=? WHERE id=? AND authority=? AND approved=0 AND expires>?',
                                     (now+30*86400,selector,authority,now)).rowcount==1,'LOCAL_LOGIN_EXPIRED',404)
                result=self.login.login(values['password'][0],username=values['username'][0],
                                        expected_username=self.username,approve=approve,
                                        new_password=values.get('new_password',[None])[0])
                if result:
                    return reply('200 OK',self.form(selector,'パスワードを変更しました。新しいパスワードでログインしてください。'),'text/html')
                return reply('200 OK','<!doctype html><html lang="ja"><meta charset="utf-8"><title>GMBに接続済み</title><h1>GMBに接続済み</h1><p>拡張機能の設定タブに戻ってください。</p></html>','text/html')
            check(method=='GET','METHOD_REJECTED',405)
            with closing(self.login.connect()) as db:
                row=db.execute('SELECT 1 FROM extension_grants WHERE id=? AND authority=? AND approved=0 AND expires>?',
                               (selector,authority,self.login.clock())).fetchone()
            check(row,'LOCAL_LOGIN_EXPIRED',404)
            return reply('200 OK',self.form(selector),'text/html')
        except (ValueError,UnicodeError):
            return reply('400 Bad Request','{"error":"LOCAL_LOGIN_INVALID"}')
        except ApiError as error:
            status={400:'400 Bad Request',401:'401 Unauthorized',403:'403 Forbidden',
                    404:'404 Not Found',405:'405 Method Not Allowed',409:'409 Conflict',429:'429 Too Many Requests'}[error.status]
            if path==self.page:
                if error.code in ('LOCAL_PASSWORD_CHANGE_REQUIRED','LOCAL_PASSWORD_TOO_SHORT'):
                    return reply(status,self.form(selector,'初回は新しいパスワードを設定してください（12文字以上）。',True),'text/html')
                if method=='POST' and error.status in (401,429):
                    return reply(status,self.form(selector,'ユーザー名とパスワードを確認し、少し待ってからもう一度お試しください。',
                                                  'new_password' in values),'text/html')
                return reply(status,'ログインを開始できません。拡張機能の設定タブで接続し直してください。','text/plain')
            return reply(status,json.dumps({'error':error.code}))

    @staticmethod
    def body(env):
        length=env.get('CONTENT_LENGTH','')
        check(length.isdecimal() and 0<int(length)<=2048 and not env.get('HTTP_TRANSFER_ENCODING')
              and not env.get('HTTP_CONTENT_ENCODING'),'LOCAL_LOGIN_INVALID')
        raw=env['wsgi.input'].read(int(length))
        check(len(raw)==int(length),'LOCAL_LOGIN_INVALID')
        return raw

    def form(self, selector, message='',change=False):
        new_field=('<p><label>新しいパスワード <input type="password" name="new_password" '
                   'autocomplete="new-password" required minlength="12" maxlength="256"></label></p>') if change else ''
        return f'''<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>GMBにログイン</title>
<p>Gmail Bridge 2.0</p><h1>GMBにログイン</h1><p role="status">{message}</p>
<form method="post" action="{self.page}?request={selector}">
<p><label>ユーザー名 <input name="username" autocomplete="username" required maxlength="64"></label></p>
<p><label>パスワード <input type="password" name="password" autocomplete="current-password" required maxlength="256"></label></p>
{new_field}<button type="submit">{'変更する' if change else 'ログイン'}</button></form></html>'''
