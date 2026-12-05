"""TLS transports and opt-in authentication-only probes. No mail commands."""
import imaplib
import smtplib
import ssl

from phase3.product_config import require


def tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def smtp_starttls(client, context):
    if client.starttls(context=context)[0] != 220:
        raise smtplib.SMTPException('TLS_UPGRADE_FAILED')
    if client.ehlo()[0] != 250:
        raise smtplib.SMTPException('TLS_EHLO_FAILED')


def implicit_imap_adapter(base, config):
    """Reuse v1 UID/mail/cleanup behavior; replace only connection establishment."""
    class ImplicitImap(base):
        def connect(self):
            self.close()
            try:
                self.imap = imaplib.IMAP4_SSL(self.host, self.port, timeout=self.timeout,
                                             ssl_context=tls_context())
                self.imap.login(self.user, self.password)
            except Exception:
                self._discard()
                raise
    return ImplicitImap(config['imap']['host'], config.getint('imap', 'port'),
                        config['imap']['user'], config['imap']['password'])


class MailConnectionProbe:
    """Only explicitly deployed endpoints; never accepts a host from the request."""
    def __init__(self, endpoints, *, imap_ssl=None, imap_plain=None, smtp_ssl=None, smtp_plain=None):
        self.endpoints = frozenset(tuple(e) for e in endpoints)
        self.imap_ssl, self.imap_plain = imap_ssl, imap_plain
        self.smtp_ssl, self.smtp_plain = smtp_ssl, smtp_plain

    def validate(self, protocol, server):
        require(protocol in ('smtp','imap'),'MAIL_CONNECTION_TEST_INVALID')
        require(server['tls'] in ('implicit', 'starttls') and server['auth']=='password',
                'MAIL_SERVER_METHOD_UNSUPPORTED')
        require((protocol, server['host'], server['port'], server['tls'], server['auth']) in self.endpoints,
                'NETWORK_CONFIGURATION_REQUIRED')

    def check(self, protocol, server, password):
        self.validate(protocol, server)
        client = None
        stage = 'CONNECT'
        try:
            context = tls_context()
            host, port = server['host'], server['port']
            implicit = server['tls']=='implicit'
            if protocol=='imap':
                factory = (self.imap_ssl or imaplib.IMAP4_SSL) if implicit else (self.imap_plain or imaplib.IMAP4)
                client = factory(host, port, timeout=10, **({'ssl_context':context} if implicit else {}))
                if not implicit:
                    stage = 'TLS'
                    if client.starttls(ssl_context=context)[0] != 'OK':
                        raise imaplib.IMAP4.error('TLS_UPGRADE_FAILED')
                stage = 'AUTHENTICATE'
                if client.login(server['username'], password)[0] != 'OK':
                    raise imaplib.IMAP4.error('AUTH_FAILED')
                client.logout()
                client = None
            else:
                factory = (self.smtp_ssl or smtplib.SMTP_SSL) if implicit else (self.smtp_plain or smtplib.SMTP)
                client = factory(timeout=10, **({'context':context} if implicit else {}))
                client._host = host
                if client.connect(host, port)[0] != 220 or client.ehlo()[0] != 250:
                    raise smtplib.SMTPException('GREETING_FAILED')
                if not implicit:
                    stage = 'TLS'
                    smtp_starttls(client, context)
                stage = 'AUTHENTICATE'
                client.login(server['username'], password)
                client.quit()
            return dict(protocol=protocol, status='VERIFIED', stage='AUTHENTICATE',
                        receiving_started=False, message_sent=False)
        except Exception as error:
            # No exception text, server response, password, mailbox or raw headers.
            if isinstance(error, ssl.SSLError):
                stage = 'TLS'
            return dict(protocol=protocol, status='FAILED', stage=stage,
                        error='MAIL_CONNECTION_TEST_FAILED', receiving_started=False, message_sent=False)
        finally:
            if client is not None:
                try:
                    client.shutdown() if protocol=='imap' else client.close()
                except Exception:
                    pass
