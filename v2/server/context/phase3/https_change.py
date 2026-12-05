"""Keep the installed HTTPS endpoint while testing a new management address."""
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from phase3.errors import ApiError, check
from phase3.first_setup import callbacks, https_origin, private
from phase3.https_certificate import CertificateSwap
from phase3.installer_ports import atomic_json, verify_gateway
from phase3.v1_receiver import file_lock


class HttpsChange:
    def __init__(self, runtime):
        self.runtime = runtime
        self.path = runtime.data / 'control/https-change.json'
        self.certificates = CertificateSwap(runtime)

    def state(self, installed):
        base = installed.get('choices', {}).get('https', {}).get('origin')
        if self.path.exists():
            state = json.loads(private(self.path).read_bytes())
            if state['installation'] == installed['installation_id'] and state['base'] == base:
                return state
        return {'installation': installed['installation_id'], 'base': base, 'active': None, 'pending': None}

    def status(self, installed):
        state = self.state(installed)
        managed = ((installed['choices'].get('https', {}).get('mode') == 'new'
                    or os.environ.get('BRIDGE_MANAGED_GATEWAY') == '1')
                   and Path(self.runtime.caddy.socket).is_socket())
        pending = state['pending']
        active = state['active']
        origin = active['origin'] if active else state['base']
        certificate = self.certificates.status(installed['installation_id'],origin) if managed and (
            not active or active['certificate']!='external') else None
        return {'active': state['active'], 'base': state['base'], 'managed': managed,
                'certificate': certificate,
                'pending': {**pending, 'callback': callbacks(pending['origin'])['management']} if pending else None}

    def serving(self, installed, host):
        if installed['mode'] == 'normal' and self.path.exists():
            state = self.state(installed)
            for key in ('active', 'pending'):
                value = state[key]
                if value and urlsplit(value['origin']).netloc == host:
                    return value, key == 'pending'
        return None, False

    def dns_secret(self, origin):
        return self.path.parent / ('duckdns-' + urlsplit(origin).hostname + '.json')

    def extra_duckdns(self):
        installed = self.runtime.installation.snapshot()
        if installed['mode'] != 'normal':
            return {}
        state = self.state(installed)
        return {urlsplit(value['origin']).hostname: self.dns_secret(value['origin'])
                for value in (state['active'], state['pending']) if value and value['certificate'] == 'public_duckdns'}

    def update(self, request_origin, body):
        check(isinstance(body, dict), 'HTTPS_CHANGE_INVALID')
        action = body.get('action')
        with file_lock(self.runtime.data / 'maintenance/maintenance.lock'):
            installed = self.runtime.installation.snapshot()
            check(installed['mode'] == 'normal' and self.runtime.login is not None, 'HTTPS_CHANGE_UNAVAILABLE', 409)
            state = self.state(installed)
            active = state['active']
            primary = active['origin'] if active else state['base']
            pending = state['pending']
            if action in ('certificate-stage','certificate-apply','certificate-cancel'):
                status = self.status(installed)
                check(request_origin==primary and status['certificate'] is not None and not pending,
                      'HTTPS_CERTIFICATE_UNAVAILABLE',409)
                return self.certificates.update(installed['installation_id'],primary,action,body)
            if action == 'stage':
                check(request_origin in (state['base'], primary) and pending is None
                      and set(body) == {'action', 'origin', 'certificate', 'token'}, 'HTTPS_CHANGE_INVALID', 409)
                check(not (self.status(installed)['certificate'] or {}).get('pending'),
                      'HTTPS_CERTIFICATE_CHANGE_IN_PROGRESS', 409)
                origin = https_origin(body['origin'])
                host = urlsplit(origin)
                check(all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                          for label in host.hostname.split('.')), 'SETUP_HTTPS_ADDRESS_INVALID')
                origin = 'https://' + host.hostname + (':' + str(host.port) if host.port not in (None, 443) else '')
                check(host.hostname not in {urlsplit(value).hostname for value in (state['base'], primary)},
                      'HTTPS_CHANGE_DISTINCT_DOMAIN', 409)
                method = body['certificate']
                check(method in ('external', 'private_ca', 'public_http', 'public_duckdns')
                      and isinstance(body['token'], str) and len(body['token']) <= 36, 'HTTPS_CHANGE_INVALID')
                pending = {'origin': origin, 'certificate': method, 'verified': False}
                if method != 'external':
                    check(self.status(installed)['managed'] and (host.port or 443) == self.runtime.https_port,
                          'HTTPS_CHANGE_GATEWAY_UNAVAILABLE', 409)
                    self.runtime.caddy.add_address(origin, method, body['token'])
                    if method == 'public_duckdns':
                        atomic_json(self.dns_secret(origin), {'domain': host.hostname, 'token': body['token']})
                state['pending'] = pending
            else:
                check(pending and set(body) == {'action', 'expected'} and body['expected'] == pending['origin'],
                      'HTTPS_CHANGE_INVALID', 409)
                if action == 'ca':
                    check(request_origin in (state['base'], primary) and pending['certificate'] == 'private_ca',
                          'HTTPS_CHANGE_USE_CURRENT_URL', 409)
                    return {'certificate': self.runtime.caddy.certificate().decode('ascii')}
                if action == 'verify':
                    check(request_origin == pending['origin'], 'HTTPS_CHANGE_USE_NEW_URL', 409)
                    if pending['certificate'] != 'external':
                        ca = self.runtime.caddy.certificate() if pending['certificate'] == 'private_ca' else None
                        verify_gateway(pending['origin'], ca, self.runtime.challenge,
                                       peer=(self.runtime.gateway_ip, self.runtime.https_port))
                    pending['verified'] = True
                elif action == 'apply':
                    check(request_origin == pending['origin'] and pending['verified'], 'HTTPS_CHANGE_NOT_VERIFIED', 409)
                    state.update(active={'origin': pending['origin'], 'certificate': pending['certificate']}, pending=None)
                elif action == 'cancel':
                    check(request_origin in (state['base'], primary), 'HTTPS_CHANGE_USE_CURRENT_URL', 409)
                    if pending['certificate'] != 'external':
                        self.runtime.caddy.remove_address(pending['origin'])
                    state['pending'] = None
                else:
                    check(False, 'HTTPS_CHANGE_INVALID')
            atomic_json(self.path, state)
            retired = pending if action == 'cancel' else active if action == 'apply' else None
            if retired:
                self.runtime.forget_https_application(retired['origin'])
                if retired['certificate'] == 'public_duckdns':
                    self.dns_secret(retired['origin']).unlink(missing_ok=True)
            if action == 'apply' and active and active['certificate'] != 'external':
                try:
                    self.runtime.caddy.remove_address(active['origin'])
                except ApiError:
                    # The old application route is already inactive. Its TLS
                    # entry can safely be replaced if this address is staged again.
                    pass
        return self.status(installed)
