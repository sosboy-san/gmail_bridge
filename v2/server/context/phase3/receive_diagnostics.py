"""Allowlisted receiver failures. Never retain exception text, URLs or credentials."""
import errno
import http.client
import imaplib
import socket
import ssl
from urllib.error import HTTPError, URLError

SERVICES = {'IMAP', 'GOOGLE', 'GMAIL', 'DRIVE', 'NTFY', 'LOCAL'}
STAGES = {'AUTHENTICATE', 'PROFILE', 'CONNECT_TLS_LOGIN', 'SELECT', 'SEARCH',
          'FETCH', 'FLAGS', 'CLOSE', 'IMPORT', 'LABEL', 'UPLOAD', 'NOTIFY', 'PROCESS'}
CATEGORIES = {'TIMEOUT', 'DNS', 'DISCONNECTED', 'TEMPORARY_SERVER', 'CERTIFICATE',
              'AUTHENTICATION', 'PROTOCOL', 'LOCAL_ERROR', 'UNKNOWN', 'RESULT_UNKNOWN'}


def classify(error):
    # Certificate verification and authentication failures must never become retries.
    if isinstance(error, ssl.SSLCertVerificationError): return 'CERTIFICATE', False
    status = getattr(getattr(error, 'resp', None), 'status', None)
    if isinstance(error, HTTPError): status = error.code
    if status in (401, 403): return 'AUTHENTICATION', False
    if status in (429, 500, 502, 503, 504): return 'TEMPORARY_SERVER', True
    if isinstance(error, (TimeoutError, socket.timeout)): return 'TIMEOUT', True
    if isinstance(error, socket.gaierror): return 'DNS', True
    if isinstance(error, (ConnectionError, http.client.RemoteDisconnected,
                          imaplib.IMAP4.abort, ssl.SSLEOFError)): return 'DISCONNECTED', True
    if isinstance(error, imaplib.IMAP4.error): return 'PROTOCOL', False
    if isinstance(error, URLError) and isinstance(error.reason, Exception): return classify(error.reason)
    if isinstance(error, OSError) and error.errno in {
        errno.ECONNRESET, errno.ECONNREFUSED, errno.ECONNABORTED, errno.ETIMEDOUT,
        errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EPIPE}:
        return 'DISCONNECTED', True
    # Google requests/httplib2 adapters use these typed transport errors.
    kind = (type(error).__module__, type(error).__name__)
    if kind == ('requests.exceptions', 'SSLError'): return 'CERTIFICATE', False
    if kind == ('requests.exceptions', 'ConnectionError'): return 'DISCONNECTED', True
    if kind == ('google.auth.exceptions', 'RefreshError'): return 'AUTHENTICATION', False
    if kind in {('requests.exceptions', 'ConnectTimeout'), ('requests.exceptions', 'ReadTimeout'),
                ('requests.exceptions', 'Timeout'), ('httplib2.error', 'ServerNotFoundError'),
                ('httplib2', 'ServerNotFoundError')}:
        return 'TIMEOUT' if 'Timeout' in kind[1] else 'DNS', True
    if kind == ('google.auth.exceptions', 'TransportError') and error.__cause__:
        return classify(error.__cause__)
    return 'UNKNOWN', False


def public_diagnostic(value):
    if not isinstance(value, dict): return None
    from phase3.product_config import identifier
    try: identifier(value.get('account_id'))
    except Exception: return None
    if (value.get('service') not in SERVICES or value.get('stage') not in STAGES or
        value.get('category') not in CATEGORIES or type(value.get('retryable')) is not bool): return None
    return {k: value[k] for k in ('account_id', 'service', 'stage', 'category', 'retryable')}


class Diagnostic:
    def __init__(self, account_id):
        self.account_id = account_id
        self.failure = None

    def call(self, service, stage, function, *args, uncertain=False, **kwargs):
        if uncertain and self.failure and self.failure['category']=='RESULT_UNKNOWN':
            raise RuntimeError('RECEIVE_RESULT_UNKNOWN')
        try:
            result = function(*args, **kwargs)
            if self.failure and self.failure['retryable'] and self.failure['service'] == service and self.failure['stage'] == stage:
                self.failure = None
            return result
        except Exception as error:
            # The pinned engine deliberately handles this definitive Gmail rejection
            # by using its existing Drive fallback; it is not an ambiguous import.
            if uncertain and type(error).__name__ == 'InvalidAttachmentError' and type(error).__module__ == 'app.gmail_client':
                raise
            category, retryable = classify(error)
            if uncertain: category, retryable = 'RESULT_UNKNOWN', False
            if not self.failure or self.failure['retryable']:
                self.failure = dict(account_id=self.account_id, service=service, stage=stage,
                                    category=category, retryable=retryable)
            raise

    def proxy(self, port, service, methods):
        diagnostic = self
        class Port:
            def __getattr__(self, name):
                value = getattr(port, name)
                if name not in methods or not callable(value): return value
                stage, uncertain = methods[name]
                def invoke(*args, **kwargs):
                    return diagnostic.call(service, stage, value, *args, uncertain=uncertain, **kwargs)
                return invoke
        return Port()
