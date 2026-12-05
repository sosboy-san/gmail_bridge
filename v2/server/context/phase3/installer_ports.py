"""Explicit, bounded I/O for the new-installation API. No Docker/host access.

Caddy's control socket and Pocket's private backend are installer-owned pins;
neither URL can be supplied by a browser. Only generated templates are loaded.
"""
import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
from urllib.parse import urlsplit

from phase3.errors import ApiError, check
from phase3.first_setup import private, write_new, https_origin, callbacks
from phase3.oidc import GatewayNotReady, RETRYABLE_KEY_HTTP_STATUS


class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout);self.sock.connect(self.host)


class CaddyControl:
    def __init__(self, socket_path, origin_file, *, api='api:8080', https_port=9443, dns_secret=None):
        self.socket=socket_path;self.origin_file=Path(origin_file);self.api=api;self.port=https_port
        self.dns_secret=Path(dns_secret) if dns_secret else None

    def request(self,method,path,value=None):
        connection=UnixConnection(self.socket,timeout=20)
        try:
            raw=json.dumps(value).encode() if value is not None else None
            connection.request(method,path,body=raw,headers={'Content-Type':'application/json','Host':'localhost'})
            response=connection.getresponse();data=response.read(2*1024*1024+1)
            check(response.status==200 and len(data)<=2*1024*1024,'SETUP_GATEWAY_UPDATE_FAILED',503)
            return data
        except ApiError:raise
        except Exception:raise ApiError(503,'SETUP_GATEWAY_UNAVAILABLE') from None
        finally:connection.close()

    def configure(self, origin, *, certificate='private_ca', duckdns_token=None):
        https_origin(origin)
        hostname=urlsplit(origin).hostname
        check(certificate in ('private_ca','public_http','public_duckdns'),'SETUP_REQUEST_INVALID')
        if certificate!='private_ca':
            import ipaddress
            try:ipaddress.ip_address(hostname)
            except ValueError:pass
            else:raise ApiError(400,'SETUP_PUBLIC_DOMAIN_REQUIRED')
            check('.' in hostname and not hostname.endswith(('.test','.localhost','.local')),'SETUP_PUBLIC_DOMAIN_REQUIRED')
        config=gateway_config(self.api,self.socket,hostname,self.port,certificate=certificate)
        if certificate=='public_duckdns':
            check(re.fullmatch('[a-z0-9-]+\\.duckdns\\.org',hostname) is not None,'SETUP_DUCKDNS_DOMAIN_REQUIRED')
            check(self.dns_secret is not None,'SETUP_GATEWAY_UNAVAILABLE',503)
            if duckdns_token is None:
                check(self.dns_secret.exists(),'SETUP_DNS_CREDENTIAL_REQUIRED',409)
                private(self.dns_secret)
                secret=json.loads(self.dns_secret.read_bytes())
                check(secret.get('domain')==hostname and isinstance(secret.get('token'),str) and
                      re.fullmatch('[0-9a-fA-F-]{36}',secret['token']) is not None,'SETUP_DNS_CREDENTIAL_REQUIRED',409)
            else:
                from phase3.duckdns_setup import duckdns_label,update_ipv4
                check(isinstance(duckdns_token,str) and re.fullmatch('[0-9a-fA-F-]{36}',duckdns_token),
                      'SETUP_DNS_TOKEN_INVALID')
                try:
                    updated=update_ipv4(duckdns_label(hostname),duckdns_token)
                except (OSError,http.client.HTTPException):
                    raise ApiError(503,'SETUP_DNS_UNAVAILABLE') from None
                check(updated,'SETUP_DNS_UPDATE_FAILED',409)
                secret={'domain':hostname,'token':duckdns_token}
            config['apps']['tls']['automation']['policies'][0]['issuers'][0]['challenges']['dns']['provider']['api_token']=secret['token']
            # Provider errors may contain an update URL. Keep credential-bearing
            # ACME diagnostics out of container logs; expose fixed UI codes.
            config['logging']['logs']['default']['writer']={'output':'discard'}
        self.request('POST','/load',config)
        # Save only after Caddy has accepted the complete configuration.
        if certificate=='public_duckdns' and duckdns_token is not None:
            atomic_json(self.dns_secret,secret)
        atomic_json(self.origin_file,{'origin':origin,'certificate':certificate})

    def certificate(self):
        raw=self.request('GET','/pki/ca/local/certificates')
        check(raw.startswith(b'-----BEGIN CERTIFICATE-----'),'SETUP_CA_UNAVAILABLE',503)
        return raw

    def add_address(self, origin, certificate, token):
        hostname = urlsplit(https_origin(origin)).hostname
        check(re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', hostname) is not None,
              'SETUP_HTTPS_ADDRESS_INVALID')
        if certificate in ('public_http', 'public_duckdns'):
            check(not hostname.endswith(('.test', '.localhost', '.local')), 'SETUP_PUBLIC_DOMAIN_REQUIRED')
        candidate = gateway_config(self.api, self.socket, hostname, self.port, certificate=certificate)
        apps = candidate['apps']
        if certificate == 'public_duckdns':
            from phase3.duckdns_setup import duckdns_label, update_ipv4
            check(re.fullmatch(r'[a-z0-9-]+\.duckdns\.org', hostname), 'SETUP_DUCKDNS_DOMAIN_REQUIRED')
            check(re.fullmatch(r'[0-9a-fA-F-]{36}', token), 'SETUP_DNS_TOKEN_INVALID')
            try:
                updated = update_ipv4(duckdns_label(hostname), token)
            except (OSError, http.client.HTTPException):
                raise ApiError(503, 'SETUP_DNS_UNAVAILABLE') from None
            check(updated, 'SETUP_DNS_UPDATE_FAILED', 409)
            apps['tls']['automation']['policies'][0]['issuers'][0]['challenges']['dns']['provider']['api_token'] = token
        live = self._without_address(hostname)
        current = live['apps']
        self.https_server(live)['routes'].extend(apps['http']['servers']['setup_https']['routes'])
        current['tls'].setdefault('certificates', {}).setdefault('automate', []).append(hostname)
        current['tls'].setdefault('automation', {}).setdefault('policies', []).extend(apps['tls']['automation']['policies'])
        if 'pki' in apps:
            current.setdefault('pki', apps['pki'])
        if 'http_port' in apps['http']:
            current['http']['http_port'] = apps['http']['http_port']
        if certificate == 'public_duckdns':
            live['logging']['logs']['default']['writer'] = {'output': 'discard'}
        self.request('POST', '/load', live)

    def _without_address(self, hostname):
        config = json.loads(self.request('GET', '/config/'))
        apps = config['apps']
        server = self.https_server(config)
        server['routes'] = [route for route in server['routes'] if route.get('match') != [{'host': [hostname]}]]
        tls = apps['tls']
        certificates = tls.setdefault('certificates', {})
        certificates['automate'] = [name for name in certificates.get('automate', []) if name != hostname]
        automation = tls.setdefault('automation', {})
        automation['policies'] = [policy for policy in automation.get('policies', [])
                                        if policy.get('subjects') != [hostname]]
        return config

    def https_server(self, config):
        apps = config['apps']
        servers = [server for server in apps['http']['servers'].values()
                   if any(address.rsplit(':', 1)[-1] == str(self.port) for address in server.get('listen', []))]
        check(len(servers) == 1 and 'tls' in apps, 'HTTPS_CHANGE_GATEWAY_UNAVAILABLE', 409)
        return servers[0]

    def remove_address(self, origin):
        hostname = urlsplit(origin).hostname
        config = self._without_address(hostname)
        tag = 'gmb-import-' + hostname
        apps = config['apps']
        certificates = apps['tls']['certificates']
        if 'load_pem' in certificates:
            certificates['load_pem'] = [entry for entry in certificates['load_pem'] if tag not in entry.get('tags', [])]
        server = self.https_server(config)
        server['tls_connection_policies'] = [policy for policy in server.get('tls_connection_policies', [{}])
                                             if policy.get('certificate_selection', {}).get('any_tag') != [tag]]
        self.request('POST', '/load', config)


def atomic_json(path,value):
    path=Path(path)
    check(not path.is_symlink(),'SETUP_STORAGE_UNSAFE')
    temporary=path.parent/('.new-'+secrets.token_hex(12))
    try:
        write_new(temporary,json.dumps(value))
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def gateway_config(api='api:8080',control='/run/control/caddy.sock',hostname=None,https_port=9443,*,certificate='private_ca'):
    route={'handle':[{'handler':'reverse_proxy','upstreams':[{'dial':api}],
                     'headers':{'request':{'set':{'X-Bridge-Client':['{http.request.remote.host}'],
                         'X-Bridge-Scheme':['{http.request.scheme}']},
                         'delete':['X-API-Key']}}}]}
    servers={'setup_http':{'listen':[':8080'],'routes':[route]}}
    result={'admin':{'listen':'unix/'+control},'logging':{'logs':{'default':{'level':'ERROR'}}},
            'apps':{'http':{'servers':servers}}}
    if hostname:
        secure_route={**route,'match':[{'host':[hostname]}]}
        servers['setup_https']={'listen':[':'+str(https_port)],'routes':[secure_route],
                                'automatic_https':{'disable_redirects':True},'tls_connection_policies':[{}]}
        result['apps']['pki']={'certificate_authorities':{'local':{'install_trust':False}}}
        result['apps']['tls']={'certificates':{'automate':[hostname]},'automation':{'policies':[{'subjects':[hostname],
            'issuers':[{'module':'internal'}]}]}}
        if certificate in ('public_http','public_duckdns'):
            result['apps'].pop('pki')
            result['apps']['tls']['automation']['policies'][0]['issuers']=[{
                'module':'acme','ca':'https://acme-v02.api.letsencrypt.org/directory',
                'challenges':{'http':{'alternate_port':8080},'tls-alpn':{'disabled':True}}}]
            result['apps']['http']['http_port']=8080
            if certificate=='public_duckdns':
                result['apps']['tls']['automation']['policies'][0]['issuers'][0]['challenges']={
                    'http':{'disabled':True},'tls-alpn':{'disabled':True},
                    'dns':{'provider':{'name':'duckdns','override_domain':hostname}}}
    return result


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,origin,peer,ca_pem):
        self.origin=origin;self.peer=peer
        u=urlsplit(origin)
        context=ssl.create_default_context()
        if ca_pem:context.load_verify_locations(cadata=ca_pem.decode('ascii'))
        super().__init__(u.hostname,u.port or 443,timeout=15,context=context)

    def connect(self):
        raw=socket.create_connection(self.peer,timeout=self.timeout)
        try:self.sock=self._context.wrap_socket(raw,server_hostname=self.host)
        except Exception:raw.close();raise


def verify_gateway(origin,ca_pem,challenge,*,peer=('gateway',9443)):
    connection=PinnedHTTPS(origin,peer,ca_pem)
    try:
        connection.request('GET','/v1/setup/tls-probe',headers={'Host':urlsplit(origin).netloc,
                           'X-Bridge-Probe':challenge})
        response=connection.getresponse();raw=response.read(4097)
        check(response.status==200 and raw==challenge.encode(),'SETUP_TLS_ROUTE_NOT_VERIFIED',409)
        return {'verified':True}
    except ApiError:raise
    except Exception:raise ApiError(409,'SETUP_TLS_NOT_VERIFIED') from None
    finally:connection.close()


class PocketBackend:
    def __init__(self,host='pocket-id',port=1411):self.host,self.port=host,port

    def raw(self,method,path,body=None,*,cookie='',origin='',content_type='application/json'):
        connection=http.client.HTTPConnection(self.host,self.port,timeout=20)
        try:
            headers={'Host':urlsplit(origin).netloc,'X-Forwarded-Proto':'https','Origin':origin}
            if cookie:headers['Cookie']=cookie
            if body is not None:headers['Content-Type']=content_type
            connection.request(method,path,body=body,headers=headers)
            response=connection.getresponse();raw=response.read(8*1024*1024+1)
            check(len(raw)<=8*1024*1024,'SETUP_POCKET_RESPONSE_INVALID',502)
            return response.status,response.getheaders(),raw
        except ApiError:raise
        except Exception:raise ApiError(503,'SETUP_POCKET_UNAVAILABLE') from None
        finally:connection.close()

    def json(self,method,path,value=None,*,cookie,origin):
        key_request = method == 'GET' and path in ('/.well-known/openid-configuration', '/.well-known/jwks.json')
        try:
            status,headers,raw=self.raw(method,path,json.dumps(value).encode() if value is not None else None,
                                        cookie=cookie,origin=origin)
        except ApiError as error:
            if key_request and error.code == 'SETUP_POCKET_UNAVAILABLE':
                raise GatewayNotReady() from None
            raise
        if key_request and status in RETRYABLE_KEY_HTTP_STATUS:
            raise GatewayNotReady()
        if path=='/api/users/me' and status in (401,403):
            raise ApiError(status,'SETUP_OWNER_AUTH_REQUIRED')
        check(200<=status<300,'SETUP_POCKET_REQUEST_FAILED',409)
        try:return json.loads(raw)
        except Exception:raise ApiError(502,'SETUP_POCKET_RESPONSE_INVALID') from None

    def owner(self,cookie,origin):
        user=self.json('GET','/api/users/me',cookie=cookie,origin=origin)
        check(isinstance(user,dict) and isinstance(user.get('id'),str) and user.get('isAdmin') is True,
              'SETUP_OWNER_AUTH_REQUIRED',403)
        return user['id']

    def proxy(self,env,start_response):
        check(not env.get('HTTP_X_API_KEY'),'SETUP_BROWSER_API_KEY_REJECTED',403)
        method=env['REQUEST_METHOD'];length=env.get('CONTENT_LENGTH') or '0'
        check(length.isdecimal() and int(length)<=2*1024*1024,'SETUP_BODY_INVALID')
        body=env['wsgi.input'].read(int(length)) if int(length) else None
        query=env.get('QUERY_STRING','')
        check(len(query)<=8192,'SETUP_QUERY_REJECTED')
        path=env['PATH_INFO']+('?'+query if query else '')
        origin='https://'+env['HTTP_HOST']
        status,headers,raw=self.raw(method,path,body,cookie=env.get('HTTP_COOKIE',''),origin=origin,
                                    content_type=env.get('CONTENT_TYPE') or 'application/json')
        remove={'connection','transfer-encoding','content-length','server','access-control-allow-origin'}
        headers=[(k,v) for k,v in headers if k.lower() not in remove]
        start_response(str(status)+' Response',headers+[('Content-Length',str(len(raw))),('Cache-Control','no-store')])
        return [raw]


def reply_cookie(reply):
    jar=SimpleCookie()
    for name,value in reply['headers']:
        if name.lower()=='set-cookie':jar.load(value)
    return '; '.join(k+'='+v.value for k,v in jar.items())


def provision_pocket(backend,origin,cookie,installation_id,secret_store):
    """Fresh bundled identity only. Uses the owner's native session, no API key.

    The result receipt is written BEFORE a mutation. Uncertain mutation results
    require review rather than creating another client or secret on retry.
    Existing external identity is configured separately; never altered here.
    """
    receipt=Path(secret_store)/'pocket-provision.json'
    if receipt.exists():
        private(receipt);value=json.loads(receipt.read_text(encoding='utf-8'))
        check(value.get('state')=='COMPLETE','SETUP_POCKET_PROVISION_REVIEW_REQUIRED',409)
        return value
    user=backend.owner(cookie,origin)
    write_new(receipt,json.dumps({'state':'RESULT_UNCONFIRMED'}))
    audience=origin+'/api'
    common=dict(cookie=cookie,origin=origin)
    resource=backend.json('POST','/api/apis',{'name':'Gmail Bridge','resource':audience},**common)
    resource=backend.json('PUT','/api/apis/'+resource['id']+'/permissions',{'permissions':[
        {'key':'bridge','name':'メール送信'},{'key':'bridge.manage','name':'管理設定'}]},**common)
    permissions={p['key']:p['id'] for p in resource['permissions']}
    result={'state':'COMPLETE','subject':user,'issuer':origin,'audience':audience,'clients':{}}
    for role,confidential,callback,scope in [('management',True,callbacks(origin)['management'],'bridge.manage'),
                                          ('extension',False,callbacks(origin)['extension'],'bridge')]:
        client_id='bridge-'+role+'-'+installation_id[:12]
        created=backend.json('POST','/api/oidc/clients',{'id':client_id,'name':'Gmail Bridge '+role,
            'isPublic':not confidential,'pkceEnabled':True,'callbackURLs':[callback],
            'accessTokenDurationMinutes':15},**common)
        check(created.get('accessTokenDurationMinutes')==15,'SETUP_POCKET_TOKEN_LIFETIME_MISMATCH',409)
        backend.json('PUT','/api/apis/'+resource['id']+'/clients/'+client_id,
            {'userDelegatedAccess':True,'clientAccess':False,'userDelegatedPermissionIds':[permissions[scope]],
             'clientPermissionIds':[]},**common)
        item={'id':client_id,'callback':callback}
        if confidential:
            secret=created.get('createdSecret',{}).get('secret')
            check(isinstance(secret,str) and secret,'SETUP_POCKET_SECRET_NOT_RETURNED',409)
            item['secret']=secret
        result['clients'][role]=item
    atomic_json(receipt,result)
    return result
