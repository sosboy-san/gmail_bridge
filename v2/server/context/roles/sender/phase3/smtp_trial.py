"""D1 transport. SMTP credentials are loaded only by the worker."""

from email import policy
from email.parser import BytesParser
import smtplib
import ssl

from phase2.smtp import SMTPResult, _deliver, smtp_timeout
from phase3.config import private_file


class TrialSMTP:
    def __init__(self, settings, sender, recipient, *, smtp_factory=None, password_loader=None):
        self.smtp_factory = smtp_factory
        self.timing = None
        self.settings = settings
        self.sender = sender
        self.recipient = recipient
        self.password = (password_loader() if password_loader else
                        private_file(settings["password_file"], size=4096).decode("ascii").rstrip("\r\n"))
        if not self.password or any(ord(c) < 32 for c in self.password):
            raise ValueError("SMTP_CREDENTIAL_INVALID")
        self.context = ssl.create_default_context()
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2

    def deliver(self, sender, recipients, raw, before_data):
        if sender != self.sender or tuple(recipients) != (self.recipient,):
            return SMTPResult("FAILED", "SMTP_TRIAL_POLICY")
        headers = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        for name, address in (("From", self.sender), ("To", self.recipient)):
            values = headers.get_all(name, [])
            if (len(values) != 1 or values[0].defects or
                    tuple(a.addr_spec for a in values[0].addresses) != (address,)):
                return SMTPResult("FAILED", "SMTP_TRIAL_POLICY")
        if "Cc" in headers or "Bcc" in headers:
            return SMTPResult("FAILED", "SMTP_TRIAL_POLICY")
        return self._send(sender, recipients, raw, before_data)

    def _send(self, sender, recipients, raw, before_data):
        host = self.settings["host"]
        # smtplib uses _host for SNI when wrapping a separately connected socket.
        mode=self.settings.get('tls','implicit')
        if mode not in ('implicit','starttls'):raise ValueError('SMTP_METHOD_UNSUPPORTED')
        factory=self.smtp_factory or (smtplib.SMTP_SSL if mode=='implicit' else smtplib.SMTP)
        try:
            smtp = factory(timeout=10, **({'context':self.context} if mode=='implicit' else {}))
        except (OSError, smtplib.SMTPException) as error:
            # No client exists yet, so DATA cannot have been sent.
            return SMTPResult('FAILED', 'SMTP_CONNECT_TIMEOUT' if smtp_timeout(error) else 'SMTP_PRE_DATA_DISCONNECT')
        smtp._host = host
        if self.timing is not None and hasattr(smtp,'bridge_timing'):
            smtp.bridge_timing = self.timing
        return _deliver(smtp, host, self.settings["port"], sender, recipients, raw, before_data,
                        lambda client: self._authenticate(client), timing=self.timing,
                        final_reply_timeout=30)

    def _authenticate(self,client):
        if self.settings.get('tls','implicit')=='starttls':
            from phase3.mail_connections import smtp_starttls
            smtp_starttls(client,self.context)
        client.login(self.settings['username'],self.password)


class BetaSMTP(TrialSMTP):
    """Single From, explicitly configured recipient allowlist, including envelope-only Bcc."""
    def __init__(self, settings, sender, recipients, **options):
        self.allowed = frozenset(recipients)
        if not 1 <= len(self.allowed) <= 20:
            raise ValueError('SMTP_BETA_POLICY')
        super().__init__(settings, sender, next(iter(self.allowed)), **options)

    def deliver(self, sender, recipients, raw, before_data):
        if (sender != self.sender or not 1 <= len(recipients) <= 20
                or len(set(recipients)) != len(recipients) or not set(recipients) <= self.allowed):
            return SMTPResult('FAILED','SMTP_BETA_POLICY')
        msg = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        if msg.get_all('Bcc') or len(msg.get_all('From', [])) != 1 or msg['From'].defects:
            return SMTPResult('FAILED','SMTP_BETA_POLICY')
        if tuple(a.addr_spec for a in msg['From'].addresses) != (sender,):
            return SMTPResult('FAILED','SMTP_BETA_POLICY')
        visible = []
        for name in ('To','Cc'):
            values = msg.get_all(name, [])
            if len(values) > 1 or any(v.defects for v in values):
                return SMTPResult('FAILED','SMTP_BETA_POLICY')
            visible.extend(a.addr_spec for v in values for a in v.addresses)
        if not set(visible) <= set(recipients):
            return SMTPResult('FAILED','SMTP_BETA_POLICY')
        return self._send(sender, recipients, raw, before_data)
