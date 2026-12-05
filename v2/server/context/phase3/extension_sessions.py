"""Revocable HTTPS extension sessions issued after Pocket ID authentication."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from phase3.api import chromium_extension_origin, unique_json
from phase3.auth import Principal
from phase3.errors import ApiError, check


SESSION_PATH = '/v1/extension/session'
SESSION_ROUTES = (SESSION_PATH, SESSION_PATH + '/revoke')
SESSION_PREFIX = 'gsb-ext-'
POLICIES = {'15m': 900, '1d': 86400, 'until_revoked': None}


class ExtensionSessions:
    def __init__(self, directory, installation, clock=time.time):
        self.path = Path(directory) / 'extension-sessions.sqlite'
        self.path.touch(mode=0o600, exist_ok=True)
        self.installation, self.clock = installation, clock
        with closing(self.connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS extension_login_policy (
                    installation TEXT PRIMARY KEY, retention TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS extension_sessions (
                    id TEXT PRIMARY KEY, secret_hash TEXT NOT NULL UNIQUE,
                    installation TEXT NOT NULL, server_origin TEXT NOT NULL,
                    browser_origin TEXT NOT NULL, session_tag TEXT NOT NULL,
                    created INTEGER NOT NULL, expires INTEGER
                );
            ''')

    def connect(self):
        return sqlite3.connect(self.path, timeout=3)

    def installation_id(self):
        return self.installation.snapshot()['installation_id']

    @staticmethod
    def policy(db, installation):
        row = db.execute('SELECT retention FROM extension_login_policy WHERE installation=?',
                         (installation,)).fetchone()
        return row[0] if row else 'until_revoked'

    def status(self):
        installation = self.installation_id()
        with closing(self.connect()) as db:
            rows = db.execute('''SELECT id,created,expires FROM extension_sessions
                WHERE installation=? AND (expires IS NULL OR expires>?) ORDER BY created DESC, id''',
                              (installation, int(self.clock()))).fetchall()
            return {'retention': self.policy(db, installation),
                    'sessions': [{'id': row[0], 'created': row[1], 'expires': row[2]} for row in rows]}

    def update(self, body):
        check(isinstance(body, dict), 'EXTENSION_SESSION_INVALID')
        installation = self.installation_id()
        with closing(self.connect()) as db, db:
            if set(body) == {'retention'}:
                retention = body['retention']
                check(isinstance(retention, str) and retention in POLICIES, 'EXTENSION_SESSION_INVALID')
                db.execute('INSERT OR REPLACE INTO extension_login_policy VALUES(?,?)',
                           (installation, retention))
            else:
                session_id = body.get('revoke')
                check(set(body) == {'revoke'} and isinstance(session_id, str)
                      and re.fullmatch(r'[a-f0-9]{24}', session_id), 'EXTENSION_SESSION_INVALID')
                db.execute('DELETE FROM extension_sessions WHERE installation=? AND id=?',
                           (installation, session_id))
        return self.status()

    def issue(self, principal, server_origin, browser_origin, challenge):
        installation = self.installation_id()
        now = int(self.clock())
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM extension_sessions WHERE installation<>? OR expires<=?', (installation, now))
            existing = db.execute('''SELECT server_origin,browser_origin,session_tag FROM extension_sessions
                WHERE secret_hash=?''', (challenge,)).fetchone()
            if existing:
                check(existing == (server_origin, browser_origin, principal.session_tag),
                      'EXTENSION_SESSION_INVALID', 409)
                return
            check(db.execute('SELECT count(*) FROM extension_sessions').fetchone()[0] < 128,
                  'EXTENSION_SESSION_LIMIT', 409)
            duration = POLICIES[self.policy(db, installation)]
            db.execute('INSERT INTO extension_sessions VALUES(?,?,?,?,?,?,?,?)',
                       (secrets.token_hex(12), challenge, installation, server_origin, browser_origin,
                        principal.session_tag, now, None if duration is None else now + duration))

    def authenticate(self, env, token, server_origin):
        check(env.get('wsgi.url_scheme') == 'https' and
              env.get('HTTP_HOST') == urlsplit(server_origin).netloc and
              not env.get('HTTP_COOKIE') and re.fullmatch(r'gsb-ext-[a-f0-9]{64}', token),
              'UNAUTHORIZED', 401)
        challenge = sha256(token.removeprefix(SESSION_PREFIX).encode('ascii')).hexdigest()
        with closing(self.connect()) as db:
            row = db.execute('''SELECT browser_origin,session_tag FROM extension_sessions
                WHERE secret_hash=? AND installation=? AND server_origin=?
                AND (expires IS NULL OR expires>?)''',
                             (challenge, self.installation_id(), server_origin, int(self.clock()))).fetchone()
        check(row and env.get('HTTP_ORIGIN') in (None, row[0]), 'UNAUTHORIZED', 401)
        return Principal(row[1])

    def dispatch(self, env, start, oidc, server_origin):
        browser_origin = chromium_extension_origin(env)
        headers = [('Content-Type', 'application/json'), ('Cache-Control', 'no-store'), ('Vary', 'Origin')]
        if browser_origin:
            headers.append(('Access-Control-Allow-Origin', browser_origin))
        try:
            check(env.get('wsgi.url_scheme') == 'https' and env.get('HTTP_HOST') == urlsplit(server_origin).netloc
                  and browser_origin and not env.get('QUERY_STRING'), 'EXTENSION_SESSION_ORIGIN', 403)
            method = env['REQUEST_METHOD']
            if method == 'OPTIONS':
                check(env.get('HTTP_ACCESS_CONTROL_REQUEST_METHOD') == 'POST', 'METHOD_REJECTED', 405)
                start('204 No Content', headers + [('Access-Control-Allow-Methods', 'POST, OPTIONS'),
                                                   ('Access-Control-Allow-Headers', 'Authorization, Content-Type')])
                return [b'']
            check(method == 'POST', 'METHOD_REJECTED', 405)
            authorization = env.get('HTTP_AUTHORIZATION', '')
            check(authorization.startswith('Bearer '), 'UNAUTHORIZED', 401)
            token = authorization[7:]
            if env['PATH_INFO'] == SESSION_PATH:
                principal = oidc.authenticate(token)
                length = env.get('CONTENT_LENGTH', '')
                check(env.get('CONTENT_TYPE') == 'application/json' and length.isdecimal()
                      and 0 < int(length) <= 128 and not env.get('HTTP_CONTENT_ENCODING')
                      and not env.get('HTTP_TRANSFER_ENCODING'), 'EXTENSION_SESSION_INVALID')
                body = json.loads(env['wsgi.input'].read(int(length)), object_pairs_hook=unique_json)
                check(isinstance(body, dict) and set(body) == {'challenge'} and isinstance(body['challenge'], str)
                      and re.fullmatch(r'[a-f0-9]{64}', body['challenge']), 'EXTENSION_SESSION_INVALID')
                self.issue(principal, server_origin, browser_origin, body['challenge'])
            else:
                self.authenticate(env, token, server_origin)
                challenge = sha256(token.removeprefix(SESSION_PREFIX).encode('ascii')).hexdigest()
                with closing(self.connect()) as db, db:
                    db.execute('DELETE FROM extension_sessions WHERE secret_hash=?', (challenge,))
            status, result = '200 OK', {'ok': True}
        except ApiError as error:
            status = {400: '400 Bad Request', 401: '401 Unauthorized', 403: '403 Forbidden',
                      405: '405 Method Not Allowed', 409: '409 Conflict', 503: '503 Service Unavailable'}[error.status]
            result = {'error': error.code}
        except (ValueError, UnicodeError):
            status, result = '400 Bad Request', {'error': 'EXTENSION_SESSION_INVALID'}
        except sqlite3.Error:
            status, result = '503 Service Unavailable', {'error': 'EXTENSION_SESSION_UNAVAILABLE'}
        raw = json.dumps(result).encode()
        start(status, headers + [('Content-Length', str(len(raw)))])
        return [raw]
