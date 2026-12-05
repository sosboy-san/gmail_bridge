"""NAS host-only renewal. Inert without --run; never sends mail or retries an API write."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import stat
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, HTTPSHandler, build_opener

SCOPES = {'https://www.googleapis.com/auth/gmail.insert',
          'https://www.googleapis.com/auth/gmail.readonly'}
TOKEN_URL = 'https://oauth2.googleapis.com/token'
PROFILE_URL = 'https://gmail.googleapis.com/gmail/v1/users/me/profile'


class RenewalError(Exception):
    pass


def require(condition):
    if not condition:
        raise RenewalError('PROTECTED_STORAGE_INVALID')


class ProtectedFiles:
    """Existing owner-only directories; replace individual files, never their mounts."""
    def __init__(self, renewal, access, *, root_uid=0, root_gid=0, reader_uid=10001, reader_gid=10001):
        self.renewal, self.access = Path(renewal), Path(access)
        self.root = (root_uid, root_gid)
        self.reader = (reader_uid, reader_gid)

    def metadata(self, path, identity, mode, directory=False):
        require(not path.is_symlink())
        s = path.lstat()
        require((stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)))
        require((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (*identity, mode))
        # POSIX ACL extensions appear as additional xattr entries on Linux.
        if hasattr(os, 'listxattr'):
            require(not any(n in os.listxattr(path) for n in
                            ('system.posix_acl_access', 'system.posix_acl_default')))

    def preflight(self):
        self.metadata(self.renewal, self.root, 0o700, True)
        self.metadata(self.access, self.reader, 0o500, True)
        for path in (self.renewal, self.access):
            require(not any(p.is_symlink() for p in path.parents))

    def read(self, name, *, access=False, optional=False):
        path = (self.access if access else self.renewal) / name
        if optional and not path.exists() and not path.is_symlink():
            return None
        identity = self.reader if access else self.root
        self.metadata(path, identity, 0o400)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            raw = stream.read(32769)
        require(len(raw) <= 32768)
        return raw

    def write(self, name, raw, *, access=False):
        folder = self.access if access else self.renewal
        identity = self.reader if access else self.root
        old = folder / name
        if old.exists() or old.is_symlink():
            self.metadata(old, identity, 0o400)
        fd, temporary = tempfile.mkstemp(prefix='.renew-', dir=folder)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                os.fchown(stream.fileno(), *identity)
                os.fchmod(stream.fileno(), 0o400)
                stream.flush()
                os.fsync(stream.fileno())
            self.metadata(Path(temporary), identity, 0o400)
            os.replace(temporary, old)
            directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @contextlib.contextmanager
    def lock(self):
        import fcntl
        path = self.renewal / 'refresh.lock'
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            s = os.fstat(fd)
            require(stat.S_ISREG(s.st_mode) and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (*self.root, 0o600))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RenewalError('BUSY') from None
            yield
        finally:
            os.close(fd)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class GoogleRenewal:
    def __init__(self, ca):
        require(ca.is_file() and not ca.is_symlink())
        require(ca.stat().st_uid == 0 and ca.stat().st_mode & 0o022 == 0)
        context = ssl.create_default_context(cafile=str(ca))
        require(context.check_hostname and context.cert_store_stats()['x509_ca'] > 0)
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))

    def __call__(self, url, *, form=None, token=None):
        require((url == TOKEN_URL and form is not None and token is None)
                or (url == PROFILE_URL and form is None and token is not None))
        headers = {'Content-Type': 'application/x-www-form-urlencoded'} if form is not None else {'Authorization': 'Bearer ' + token}
        request = Request(url, data=None if form is None else urlencode(form).encode(),
                          headers=headers, method='GET' if form is None else 'POST')
        try:
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(65537)
            require(len(raw) <= 65536)
            value = json.loads(raw)
            require(isinstance(value, dict))
            return value
        except HTTPError as error:
            raw = error.read(65537)
            error.close()
            if url == TOKEN_URL and error.code == 400:
                try:
                    if json.loads(raw).get('error') in {'invalid_grant', 'invalid_client'}:
                        raise RenewalError('REAUTH_REQUIRED') from None
                except (ValueError, AttributeError):
                    pass
            raise RenewalError('NETWORK_OR_PROVIDER_FAILED') from None
        except RenewalError:
            raise
        except Exception:
            raise RenewalError('NETWORK_OR_PROVIDER_FAILED') from None


def renew(files, google, mailbox, *, now=None, check=False, force=False):
    """One refresh at most. Failures retain the previously published access token."""
    files.preflight()
    now = int(time.time()) if now is None else now
    credentials = json.loads(files.read('refresh-credentials.json'))
    require(credentials.get('version') == 1 and credentials.get('mailbox') == mailbox
            and set(credentials.get('scopes', [])) == SCOPES and credentials.get('token_uri') == TOKEN_URL)
    require(all(isinstance(credentials.get(k), str) and 0 < len(credentials[k]) <= 8192
                for k in ('client_id', 'client_secret', 'refresh_token')))
    token = files.read('access-token', access=True)
    metadata = json.loads(files.read('access-metadata.json'))
    require(type(metadata.get('expires_at')) is int and set(metadata.get('scopes', [])) == SCOPES)
    require(metadata['expires_at'] <= now + 7200)  # Clock jumps must not suppress renewal indefinitely.
    same = metadata.get('token_sha256') in (None, hashlib.sha256(token).hexdigest())
    if same and metadata['expires_at'] > now + 600 and not force:
        return 'TOKEN_CURRENT'
    if check:
        return 'TOKEN_RENEWAL_DUE'
    previous = files.read('refresh-status.json', optional=True)
    if previous:
        previous = json.loads(previous)
        if previous.get('reauthorization_required'):
            return 'REAUTH_REQUIRED'
        if previous.get('next_attempt_at', 0) > now:
            return 'BACKOFF'
    started = time.monotonic()
    try:
        response = google(TOKEN_URL, form={'grant_type': 'refresh_token',
            **{k: credentials[k] for k in ('client_id', 'client_secret', 'refresh_token')}})
        fresh = response.get('access_token')
        require(isinstance(fresh, str) and re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', fresh) is not None
                and len(fresh) <= 8192 and str(response.get('token_type', '')).lower() == 'bearer')
        require(type(response.get('expires_in')) is int and 1200 <= response['expires_in'] <= 7200)
        if 'scope' in response:
            require(isinstance(response['scope'], str) and set(response['scope'].split()) == SCOPES)
        if 'refresh_token' in response:
            replacement = response['refresh_token']
            require(isinstance(replacement, str) and 0 < len(replacement) <= 8192 and not any(c.isspace() for c in replacement))
            # Persist provider rotation before a later profile request could fail.
            credentials['refresh_token'] = replacement
            files.write('refresh-credentials.json', json.dumps(credentials).encode())
        profile = google(PROFILE_URL, token=fresh)
        require(profile.get('emailAddress', '').casefold() == mailbox.casefold())
        require(time.monotonic() - started < 45)
        files.write('access-token', fresh.encode(), access=True)
        files.write('access-metadata.json', json.dumps({'expires_at': now + response['expires_in'],
            'scopes': sorted(SCOPES), 'token_sha256': hashlib.sha256(fresh.encode()).hexdigest()}).encode())
        files.write('refresh-status.json', json.dumps({'next_attempt_at': 0, 'reauthorization_required': False}).encode())
        return 'TOKEN_REFRESHED_ACCOUNT_VERIFIED'
    except Exception as error:
        reauth = isinstance(error, RenewalError) and str(error) == 'REAUTH_REQUIRED'
        files.write('refresh-status.json', json.dumps({'next_attempt_at': now + 900,
            'reauthorization_required': reauth}).encode())
        raise RenewalError('REAUTH_REQUIRED' if reauth else 'REFRESH_FAILED') from None

