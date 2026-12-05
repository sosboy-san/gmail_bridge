"""Register a DuckDNS token from the Docker host's terminal."""
from getpass import getpass
from http.client import HTTPSConnection
from pathlib import Path
import json
import re
import sys
from urllib.parse import urlencode, urlsplit

from phase3.first_setup import Installation
from phase3.installer_ports import atomic_json, private


def duckdns_label(hostname):
    match = re.fullmatch(r'([a-z0-9-]+)\.duckdns\.org', hostname or '')
    return match[1] if match else None


def configured_domain(installation):
    choice = installation.snapshot()['choices'].get('https', {})
    if choice.get('mode') == 'new' and choice.get('certificate') == 'public_duckdns':
        return urlsplit(choice['origin']).hostname
    return None


def update_ipv4(label, token, connect=HTTPSConnection):
    connection = connect('www.duckdns.org', timeout=10)
    try:
        path = '/update?' + urlencode({'domains': label, 'token': token})
        connection.request('GET', path)
        response = connection.getresponse()
        return response.status == 200 and response.read(32).strip() == b'OK'
    finally:
        connection.close()


def maintain_ipv4(installation, secret_path, stop, *, extra=lambda: {}):
    status = {}
    while not stop.is_set():
        delay = 5
        try:
            domain = configured_domain(installation)
            sources = {**({domain: secret_path} if domain else {}), **extra()}
        except Exception:
            sources = {}
        for domain, source in sources.items():
            label = duckdns_label(domain)
            if not label or not source.is_file():
                continue
            delay = 300
            try:
                secret = json.loads(private(source).read_bytes())
                updated = bool(secret.get('domain') == domain and re.fullmatch(r'[0-9a-fA-F-]{36}', secret.get('token', ''))
                               and update_ipv4(label, secret['token']))
            except Exception:
                updated = False
            if updated != status.get(domain):
                print('DUCKDNS_IPV4_OK' if updated else 'DUCKDNS_IPV4_UPDATE_FAILED', flush=True)
            status[domain] = updated
        status = {domain: value for domain, value in status.items() if domain in sources}
        stop.wait(delay)


def main():
    data = Path('/data')
    installation = Installation(data / 'install/installation')
    state = installation.snapshot()
    if state['mode'] != 'setup':
        raise SystemExit('初期設定でDuckDNSを選び、接続先を保存してください。')
    hostname = configured_domain(installation)
    if not duckdns_label(hostname):
        raise SystemExit('保存したDuckDNSの名前を確認してください。')
    if not sys.stdin.isatty():
        raise SystemExit('Dockerホストの対話端末から実行してください。')
    token = getpass('DuckDNS token: ').strip()
    if not re.fullmatch(r'[0-9a-fA-F-]{36}', token):
        raise SystemExit('DuckDNSのトークンの形式を確認してください。')
    atomic_json(data / 'control/duckdns.json', {'domain': hostname, 'token': token})
    print('保存しました。初期設定で「接続先を保存」をもう一度押してください。')


if __name__ == '__main__':
    main()
