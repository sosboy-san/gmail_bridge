"""LAN/IP-only persistent password access. Public origin remains OIDC-only."""
from contextlib import closing
import copy,hashlib,hmac,ipaddress,json,os,re,secrets,sqlite3,time
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from phase3.errors import check,ApiError
from phase3.first_setup import private,write_new

class LocalLogin:
    initial_password='admin'
    def __init__(self,root,installation,clock=time.time):
        self.root=Path(root);self.installation=installation;self.clock=clock
        self.default_username=os.environ.get('BRIDGE_LOCAL_LOGIN_USERNAME','GMB')
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.path=self.root/'local-login.sqlite'
        if not self.path.exists():write_new(self.path,'')
        private(self.path)
        with closing(self.connect()) as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS password(singleton INTEGER PRIMARY KEY,salt TEXT,hash TEXT,failures INTEGER,retry REAL);
                CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY,expires REAL);
                CREATE TABLE IF NOT EXISTS allowed_subnets(cidr TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS access_settings(singleton INTEGER PRIMARY KEY,
                    outside_https INTEGER NOT NULL, request_mib INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS local_username(singleton INTEGER PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS base_networks(singleton INTEGER PRIMARY KEY, value TEXT NOT NULL);''')
            db.execute('BEGIN IMMEDIATE')
            columns={column[1] for column in db.execute('PRAGMA table_info(password)')}
            for name,default in (('must_change',0),('enabled',1)):
                if name not in columns:db.execute(f'ALTER TABLE password ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}')
            if not db.execute('SELECT 1 FROM password').fetchone():
                salt=secrets.token_hex(16);digest=self.hash(self.initial_password,salt)
                db.execute('INSERT INTO password VALUES(1,?,?,0,0,1,1)',(salt,digest))
            db.commit()
    def connect(self):return sqlite3.connect(self.path,timeout=10)
    @staticmethod
    def hash(password,salt):return hashlib.scrypt(password.encode(),salt=salt.encode(),n=16384,r=8,p=1).hex()
    @staticmethod
    def same_origin(env):check(env.get('HTTP_ORIGIN')==env['wsgi.url_scheme']+'://'+env['HTTP_HOST'],'LOCAL_ORIGIN_REJECTED',403)
    @staticmethod
    def cookie(value,seconds):return 'gsb_local='+value+'; Path=/; HttpOnly; SameSite=Strict; Max-Age='+str(seconds)
    def enabled(self):
        with closing(self.connect()) as db:return bool(db.execute('SELECT enabled FROM password').fetchone()[0])
    def requires_initial_change(self):
        with closing(self.connect()) as db:
            return bool(db.execute('SELECT must_change FROM password').fetchone()[0])
    def additional_subnets(self):
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute('SELECT cidr FROM allowed_subnets ORDER BY cidr')]

    def base_networks(self, default):
        from phase3.local_extension_login import local_networks
        with closing(self.connect()) as db:
            row = db.execute('SELECT value FROM base_networks WHERE singleton=1').fetchone()
        return local_networks(row[0]) if row else default

    @staticmethod
    def parse_base_networks(body):
        from phase3.local_extension_login import local_networks
        check(isinstance(body,dict) and set(body)=={'networks'} and type(body['networks']) is str
              and len(body['networks'])<=512,'LOCAL_LOGIN_NETWORKS_INVALID')
        networks = tuple(dict.fromkeys(local_networks(body['networks'])))
        check(1<=len(networks)<=8 and not any(network.network_address.is_loopback for network in networks),
              'LOCAL_LOGIN_NETWORKS_INVALID')
        return networks

    def save_base_networks(self, body):
        networks = [str(item) for item in self.parse_base_networks(body)]
        with closing(self.connect()) as db,db:
            db.execute('INSERT INTO base_networks VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET value=excluded.value',
                       (','.join(networks),))
        return {'networks':networks}

    def username_for(self, default):
        with closing(self.connect()) as db:
            row = db.execute('SELECT value FROM local_username WHERE singleton=1').fetchone()
        return row[0] if row else default

    @property
    def username(self):
        return self.username_for(self.default_username)

    def change_username(self, value):
        check(isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.@-]{1,64}',value) is not None,
              'LOCAL_LOGIN_USERNAME_INVALID')
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT value FROM local_username WHERE singleton=1').fetchone()
            changed = value != (current[0] if current else self.default_username)
            if changed:
                db.execute('INSERT INTO local_username VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET value=excluded.value',(value,))
                self.revoke(db)
        return {'username':value,'changed':changed}
    def access_settings(self):
        from phase2.send_limits import REQUEST_BYTES
        maximum = REQUEST_BYTES // 1048576
        with closing(self.connect()) as db:
            row = db.execute('SELECT outside_https,request_mib FROM access_settings WHERE singleton=1').fetchone()
        return {'outside_https':bool(row[0]) if row else True,
                'request_mib':min(row[1],maximum) if row else maximum,'max_request_mib':maximum}

    def save_access_settings(self, value):
        from phase2.send_limits import REQUEST_BYTES
        maximum = REQUEST_BYTES // 1048576
        check(isinstance(value, dict) and value and value.keys() <= {'outside_https', 'request_mib'}
              and ('outside_https' not in value or type(value['outside_https']) is bool)
              and ('request_mib' not in value or
                   type(value['request_mib']) is int and 2 <= value['request_mib'] <= maximum),
              'ACCESS_SETTINGS_INVALID')
        outside_https = value.get('outside_https')
        request_mib = value.get('request_mib')
        with closing(self.connect()) as db, db:
            db.execute(
                'INSERT INTO access_settings VALUES(1, COALESCE(?, 1), COALESCE(?, ?)) '
                'ON CONFLICT(singleton) DO UPDATE SET '
                'outside_https=COALESCE(?, access_settings.outside_https), '
                'request_mib=COALESCE(?, access_settings.request_mib)',
                (outside_https, request_mib, maximum, outside_https, request_mib))
        return self.access_settings()

    def lan_peer(self, address, networks):
        from phase3.local_extension_login import local_networks
        try:
            peer=ipaddress.ip_address(address)
        except ValueError:
            return False
        if isinstance(peer,ipaddress.IPv6Address) and peer.ipv4_mapped:peer=peer.ipv4_mapped
        return (peer.is_loopback or any(peer in network for network in networks)
                or any(peer in network for network in local_networks(','.join(self.additional_subnets()))))
    def update_subnet(self,action,cidr):
        from phase3.local_extension_login import local_networks
        check(self.installation.snapshot()['mode']=='normal','LOCAL_SUBNET_SETUP_REQUIRED',409)
        check(action in ('add','remove') and isinstance(cidr,str) and 0<len(cidr)<=48 and '/' in cidr,
              'LOCAL_LOGIN_NETWORKS_INVALID')
        networks=local_networks(cidr)
        check(len(networks)==1 and ',' not in cidr and not networks[0].network_address.is_loopback,
              'LOCAL_LOGIN_NETWORKS_INVALID')
        value=str(networks[0])
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if action=='add':
                existing=db.execute('SELECT COUNT(*) FROM allowed_subnets').fetchone()[0]
                check(existing<32 or db.execute('SELECT 1 FROM allowed_subnets WHERE cidr=?',(value,)).fetchone(),
                      'LOCAL_SUBNET_LIMIT',409)
                db.execute('INSERT OR IGNORE INTO allowed_subnets VALUES(?)',(value,))
            else:db.execute('DELETE FROM allowed_subnets WHERE cidr=?',(value,))
            return {'subnets':[row[0] for row in db.execute('SELECT cidr FROM allowed_subnets ORDER BY cidr')]}
    def http_access(self,env,networks):
        from phase3.local_extension_login import same_http_network,local_networks
        networks=self.base_networks(networks)
        if same_http_network(env,networks):return True
        added=self.additional_subnets() if networks else []
        if not added or self.installation.snapshot()['mode']!='normal':return False
        return same_http_network(env,networks,local_networks(','.join(added)))
    @staticmethod
    def revoke(db,*,keep_pending=False):
        db.execute('DELETE FROM sessions')
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='extension_grants'").fetchone():
            db.execute('DELETE FROM extension_grants WHERE approved=1' if keep_pending else 'DELETE FROM extension_grants')
    def set_enabled(self,enabled):
        check(type(enabled) is bool,'LOCAL_REQUEST_INVALID')
        with closing(self.connect()) as db,db:
            db.execute('UPDATE password SET enabled=?',(int(enabled),))
            if not enabled:self.revoke(db)
        return {'enabled':enabled}
    def rotate(self,db,new,*,keep_pending=False):
        check(isinstance(new,str) and 12<=len(new)<=256,'LOCAL_PASSWORD_TOO_SHORT')
        salt=secrets.token_hex(16)
        db.execute('UPDATE password SET salt=?,hash=?,failures=0,retry=0,must_change=0',(salt,self.hash(new,salt)))
        self.revoke(db,keep_pending=keep_pending)
    def enroll(self,new):
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.rotate(db,new)
            db.execute('UPDATE password SET enabled=1')
    def reset_for_setup(self):
        salt=secrets.token_hex(16)
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE password SET salt=?,hash=?,failures=0,retry=0,must_change=1,enabled=1',
                       (salt,self.hash(self.initial_password,salt)))
            db.execute('DELETE FROM access_settings')
            db.execute('DELETE FROM local_username')
            self.revoke(db)
    def login(self,password,*,username=None,expected_username=None,approve=None,new_password=None):
        check(isinstance(password,str) and 1<=len(password)<=256,'LOCAL_LOGIN_INVALID',401)
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            salt,digest,failures,retry,must_change,enabled=db.execute(
                'SELECT salt,hash,failures,retry,must_change,enabled FROM password').fetchone()
            check(enabled,'LOCAL_LOGIN_DISABLED',403)
            check(self.clock()>=retry,'LOCAL_LOGIN_THROTTLED',429)
            valid=hmac.compare_digest(self.hash(password,salt),digest)
            if expected_username is not None:
                current = db.execute('SELECT value FROM local_username WHERE singleton=1').fetchone()
                if current:expected_username=current[0]
                valid=valid and isinstance(username,str) and hmac.compare_digest(username.encode(),expected_username.encode())
            if not valid:
                failures+=1;db.execute('UPDATE password SET failures=?,retry=?',(failures,self.clock()+min(300,2**min(failures,8))));db.commit()
                raise ApiError(401,'LOCAL_LOGIN_INVALID')
            db.execute('UPDATE password SET failures=0,retry=0')
            if must_change:
                check(new_password is not None,'LOCAL_PASSWORD_CHANGE_REQUIRED',409)
                self.rotate(db,new_password,keep_pending=True);db.commit()
                return {'login_required':True}
            check(new_password is None,'LOCAL_REQUEST_INVALID')
            if approve is not None:
                approve(db);db.commit();return None
            token=secrets.token_urlsafe(32)
            db.execute('DELETE FROM sessions WHERE expires<=?',(self.clock(),));db.execute('INSERT INTO sessions VALUES(?,?)',(hashlib.sha256(token.encode()).hexdigest(),self.clock()+86400));db.commit()
        return token
    def authenticate_request(self,env):
        if env.get('REQUEST_METHOD')=='POST':self.same_origin(env)
        cookie=SimpleCookie();cookie.load(env.get('HTTP_COOKIE',''));value=cookie.get('gsb_local');digest=hashlib.sha256((value.value if value else '').encode()).hexdigest()
        with closing(self.connect()) as db:
            row=db.execute('SELECT expires FROM sessions, password WHERE digest=? AND enabled=1 AND must_change=0',(digest,)).fetchone()
        check(row and row[0]>self.clock(),'LOCAL_LOGIN_REQUIRED',401)
        return SimpleNamespace(subject=self.installation.snapshot()['owner'] or 'local-owner',session_tag=digest)
    def status(self,env):
        try:self.authenticate_request(env);authenticated=True
        except ApiError:authenticated=False
        return dict(available=True,authenticated=authenticated,local=True,demo=False,local_enabled=self.enabled())
    def logout(self,env):
        self.same_origin(env)
        cookie=SimpleCookie();cookie.load(env.get('HTTP_COOKIE',''));value=cookie.get('gsb_local')
        if value:
            with closing(self.connect()) as db:db.execute('DELETE FROM sessions WHERE digest=?',(hashlib.sha256(value.value.encode()).hexdigest(),));db.commit()
        return {'authenticated':False},[('Set-Cookie',self.cookie('',0))]
    def change(self,current,new):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            salt,digest=db.execute('SELECT salt,hash FROM password').fetchone()
            check(isinstance(current,str) and 1<=len(current)<=256 and hmac.compare_digest(self.hash(current,salt),digest),'LOCAL_LOGIN_INVALID',401)
            self.rotate(db,new)
            db.commit()
        (self.root/'local-login-password.txt').unlink(missing_ok=True)
        return {'changed':True,'login_required':True}

def local_request(env):
    if env.get('gmb.local_http_allowed') is True:return True
    try:
        target=urlsplit(env['wsgi.url_scheme']+'://'+env['HTTP_HOST']);host=ipaddress.ip_address(target.hostname)
        peer=ipaddress.ip_address(env['REMOTE_ADDR'])
        allowed=lambda a:(a.is_private or a.is_loopback) and not a.is_unspecified and not a.is_multicast
        return allowed(host) and allowed(peer)
    except (KeyError,ValueError):return False

class LocalManagementApplication:
    def __init__(self,manager,login):self.manager,self.login=manager,login
    def __call__(self,env,start):
        from phase3.api import Api,unique_json
        try:
            check(local_request(env),'LOCAL_LAN_ONLY',403)
            path=env.get('PATH_INFO','');check(path.startswith(('/manage/','/v1/manage/','/v1/local/')) or path=='/','NOT_FOUND',404)
            if path=='/v1/local/login':
                check(env.get('REQUEST_METHOD')=='POST','METHOD_REJECTED',405);self.login.same_origin(env)
                check(env.get('CONTENT_TYPE')=='application/json' and not env.get('HTTP_TRANSFER_ENCODING') and not env.get('HTTP_CONTENT_ENCODING'),'LOCAL_REQUEST_INVALID')
                length=env.get('CONTENT_LENGTH','');check(length.isdecimal() and 0<int(length)<=2048,'LOCAL_REQUEST_INVALID')
                try:body=json.loads(env['wsgi.input'].read(int(length)),object_pairs_hook=unique_json)
                except (ValueError,UnicodeError):raise ApiError(400,'LOCAL_REQUEST_INVALID') from None
                check(isinstance(body,dict) and set(body) in ({'username','password'},{'username','password','new_password'}),'LOCAL_REQUEST_INVALID')
                token=self.login.login(body['password'],username=body['username'],expected_username=self.login.default_username,
                                       new_password=body.get('new_password'))
                if isinstance(token,dict):
                    start('200 OK',[('Content-Type','application/json'),('Cache-Control','no-store'),
                                    ('Set-Cookie',self.login.cookie('',0))]);return [b'{"authenticated":false,"login_required":true}']
                raw=b'{"authenticated":true}'
                start('200 OK',[('Content-Type','application/json'),('Cache-Control','no-store'),('Set-Cookie',self.login.cookie(token,86400))]);return [raw]
            manager=copy.copy(self.manager);manager.web_login=self.login
            local=dict(env);local['REMOTE_ADDR']='127.0.0.1'
            if path=='/':local['PATH_INFO']='/manage/'
            origin=env['wsgi.url_scheme']+'://'+env['HTTP_HOST']
            return Api(None,manager.auth,host=env['HTTP_HOST'],origins=[origin],allow_local_http=True,management=manager)(local,start)
        except ApiError as error:
            raw=json.dumps({'error':error.code}).encode();start(str(error.status)+' '+{400:'Bad Request',401:'Unauthorized',403:'Forbidden',404:'Not Found',405:'Method Not Allowed',409:'Conflict',429:'Too Many Requests'}.get(error.status,'Error'),[('Content-Type','application/json'),('Cache-Control','no-store')]);return [raw]
