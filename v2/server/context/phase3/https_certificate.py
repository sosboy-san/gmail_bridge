"""Verify a replacement TLS chain before loading it on the live listener."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from cryptography import x509

from phase3.errors import ApiError, check
from phase3.first_setup import private, write_new
from phase3.installer_ports import PinnedHTTPS, atomic_json


def inspect_pem(origin, certificate, key, trust):
    hostname = urlsplit(origin).hostname
    try:
        leaf = x509.load_pem_x509_certificates(certificate.encode('ascii'))[0]
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        dns_names = names.get_values_for_type(x509.DNSName)
        with TemporaryDirectory(prefix='gmb-certificate-') as directory:
            files = Path(directory)
            write_new(files/'cert.pem', certificate)
            write_new(files/'key.pem', key)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(files/'cert.pem', files/'key.pem', password=lambda: '')
        client = ssl.create_default_context()
        if trust:
            client.load_verify_locations(cadata=trust)
        client.hostname_checks_common_name = False
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(3)

            def serve():
                try:
                    conn, _ = listener.accept()
                    with conn:
                        conn.settimeout(3)
                        with server.wrap_socket(conn, server_side=True):
                            pass
                except (OSError, ssl.SSLError):
                    pass

            worker = Thread(target=serve, daemon=True)
            worker.start()
            try:
                with socket.create_connection(listener.getsockname(), timeout=3) as peer:
                    with client.wrap_socket(peer, server_hostname=hostname) as tls:
                        sha256 = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
            finally:
                worker.join(3)
        return {'sha256': sha256, 'expires': leaf.not_valid_after_utc.isoformat(), 'dns_names': dns_names}
    except (OSError, ValueError, IndexError, x509.ExtensionNotFound):
        raise ApiError(409, 'HTTPS_CERTIFICATE_INVALID') from None


def replacement_config(caddy, original, origin, pending):
    hostname = urlsplit(origin).hostname
    config = deepcopy(original)
    apps = config['apps']
    server = caddy.https_server(config)
    hosts = {host for route in server['routes'] for item in route.get('match', []) for host in item.get('host', [])}
    check(hostname in hosts, 'HTTPS_CHANGE_GATEWAY_UNAVAILABLE', 409)
    # Caddy shares its TLS cache between sites. Keep the other active GMB
    # domains on their existing certificate and its renewal configuration.
    for name in pending['dns_names']:
        lower = name.lower()
        check(not any(host != hostname and (host == lower or
                  lower.startswith('*.') and host.partition('.')[2] == lower[2:]) for host in hosts),
              'HTTPS_CERTIFICATE_OVERLAP', 409)
    tls = apps['tls']
    certificates = tls.setdefault('certificates', {})
    certificates['automate'] = [host for host in certificates.get('automate', []) if host != hostname]
    automation = tls.setdefault('automation', {})
    automation['policies'] = [policy for policy in automation.get('policies', []) if policy.get('subjects') != [hostname]]
    tag = 'gmb-import-' + hostname
    imported = [entry for entry in certificates.get('load_pem', []) if tag not in entry.get('tags', [])]
    certificates['load_pem'] = imported + [{'certificate': pending['certificate'], 'key': pending['key'], 'tags': [tag]}]
    policies = [policy for policy in server.get('tls_connection_policies', [{}])
                if policy.get('certificate_selection', {}).get('any_tag') != [tag]]
    server['tls_connection_policies'] = [{'match': {'sni': [hostname]},
                                          'certificate_selection': {'any_tag': [tag]}}] + policies
    return config


class CertificateSwap:
    def __init__(self, runtime):
        self.runtime = runtime
        self.path = runtime.data/'control/https-certificate.json'

    def read(self, installation):
        if self.path.exists():
            state = json.loads(private(self.path).read_bytes())
            if state['installation'] == installation:
                return state
        return {'installation': installation, 'pending': None, 'installed': {}}

    def status(self, installation, origin):
        state = self.read(installation)
        pending = state['pending']
        public = ('origin','sha256','expires')
        return {'pending': {key: pending[key] for key in public} if pending else None,
                'installed': state['installed'].get(origin)}

    def update(self, installation, origin, action, body):
        state = self.read(installation)
        pending = state['pending']
        caddy = self.runtime.caddy
        if action == 'certificate-stage':
            check(set(body)=={'action','certificate','key','ca'} and all(
                isinstance(body[name],str) and len(body[name])<=limit
                for name,limit in (('certificate',65536),('key',24576),('ca',32768))),
                'HTTPS_CERTIFICATE_INVALID')
            verified = inspect_pem(origin, body['certificate'], body['key'], body['ca'])
            pending = {'origin':origin,'certificate':body['certificate'],'key':body['key'],'ca':body['ca'],**verified}
            original = json.loads(caddy.request('GET','/config/'))
            replacement_config(caddy, original, origin, pending)
            state['pending'] = pending
        else:
            check(pending and pending['origin']==origin and set(body)=={'action','expected'}
                  and body['expected']==pending['sha256'],'HTTPS_CERTIFICATE_CHANGED',409)
            if action == 'certificate-apply':
                inspected = inspect_pem(origin, pending['certificate'], pending['key'], pending['ca'])
                check(inspected['sha256']==pending['sha256'],'HTTPS_CERTIFICATE_CHANGED',409)
                original = json.loads(caddy.request('GET','/config/'))
                candidate = replacement_config(caddy, original, origin, pending)
                connection = PinnedHTTPS(origin, (self.runtime.gateway_ip,self.runtime.https_port), pending['ca'].encode('ascii'))
                try:
                    caddy.request('POST','/load',candidate)
                    connection.connect()
                    sha256 = hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest()
                    check(sha256==pending['sha256'],'HTTPS_CERTIFICATE_NOT_ACTIVE',409)
                    state['installed'][origin] = {name:pending[name] for name in ('sha256','expires')}
                    state['pending'] = None
                    atomic_json(self.path,state)
                except Exception:
                    try:
                        caddy.request('POST','/load',original)
                    except ApiError:
                        raise ApiError(503,'HTTPS_CERTIFICATE_RESULT_UNCONFIRMED') from None
                    raise ApiError(409,'HTTPS_CERTIFICATE_ROLLED_BACK') from None
                finally:
                    connection.close()
                return self.status(installation,origin)
            check(action=='certificate-cancel','HTTPS_CERTIFICATE_INVALID')
            state['pending'] = None
        atomic_json(self.path,state)
        return self.status(installation,origin)
