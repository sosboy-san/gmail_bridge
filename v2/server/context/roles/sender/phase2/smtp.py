"""A loopback capture-only SMTP server and its capability-bound client."""

from contextlib import nullcontext
from dataclasses import dataclass
import re
import smtplib
import socket
import socketserver
import threading

from phase2.request import ADDRESS


@dataclass(frozen=True)
class Capture:
    sender: str
    recipients: tuple[str, ...]
    raw: bytes


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        sink = self.server.sink
        self.connection.settimeout(3)
        if sink.fault == "connect_drop":
            return
        self.wfile.write(b"220 phase2.example.invalid capture-only\r\n")
        sender = None
        recipients = []
        try:
            while True:
                line = self.rfile.readline(4096)
                if not line:
                    return
                command = line.decode("ascii", errors="strict").rstrip("\r\n")
                verb = command.split(" ", 1)[0].upper()
                if verb in {"EHLO", "HELO"}:
                    self.wfile.write(b"250 phase2.example.invalid\r\n")
                elif verb == "MAIL":
                    sender, recipients = None, []
                    match = re.fullmatch(r"MAIL FROM:<([^<>]+)>", command, re.IGNORECASE)
                    if sink.fault == "reject_mail" or not match or not ADDRESS.fullmatch(match[1]):
                        self.wfile.write(b"550 sender rejected\r\n")
                    else:
                        sender = match[1]
                        self.wfile.write(b"250 sender ok\r\n")
                elif verb == "RCPT":
                    match = re.fullmatch(r"RCPT TO:<([^<>]+)>", command, re.IGNORECASE)
                    reject = sink.fault == "reject_rcpt" or (sink.fault == "partial_rcpt" and len(recipients) == 1)
                    if reject or not sender or not match or match[1] not in sink.allowed_recipients:
                        self.wfile.write(b"550 recipient rejected\r\n")
                    else:
                        recipients.append(match[1])
                        self.wfile.write(b"250 recipient ok\r\n")
                elif verb == "DATA":
                    if not sender or not recipients or sink.fault == "reject_data":
                        self.wfile.write(b"554 DATA rejected\r\n")
                        continue
                    if sink.fault == "drop_before_data":
                        return
                    self.wfile.write(b"354 send data\r\n")
                    parts = []
                    size = 0
                    while True:
                        data_line = self.rfile.readline(8192)
                        if not data_line:
                            return
                        if sink.fault == "drop_during_data":
                            return
                        if data_line == b".\r\n":
                            break
                        size += len(data_line)
                        if size > 2 * 1024 * 1024:
                            return
                        parts.append(data_line[1:] if data_line.startswith(b"..") else data_line)
                    if sink.fault in {"reject_final_450", "reject_final_550"}:
                        self.wfile.write(b"450 not accepted\r\n" if sink.fault.endswith("450") else b"550 not accepted\r\n")
                        continue
                    with sink.guard:
                        sink.captures.append(Capture(sender, tuple(recipients), b"".join(parts)))
                    if sink.fault == "lose_final_response":
                        return
                    self.wfile.write(b"250 accepted locally\r\n")
                elif verb == "RSET":
                    sender, recipients = None, []
                    self.wfile.write(b"250 reset\r\n")
                elif verb == "QUIT":
                    if sink.fault != "drop_quit":
                        self.wfile.write(b"221 bye\r\n")
                    return
                else:
                    self.wfile.write(b"502 command unavailable\r\n")
        except (OSError, UnicodeError):
            return


class MockSMTP:
    """No relay, auth, DNS, TLS, disk capture, or user-configurable bind address."""

    def __init__(self, allowed_recipients, fault=None):
        self.allowed_recipients = frozenset(allowed_recipients)
        if not self.allowed_recipients or any(not ADDRESS.fullmatch(x) for x in self.allowed_recipients):
            raise ValueError("Mock recipients must be explicit example.invalid addresses")
        self.fault = fault
        self.captures = []
        self.guard = threading.Lock()
        self.server = None
        self.thread = None

    def __enter__(self):
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.sink = self
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


@dataclass(frozen=True)
class SMTPResult:
    status: str
    code: str


class LocalSMTP:
    def __init__(self, sink):
        if not isinstance(sink, MockSMTP):
            raise ValueError("Only a locally created MockSMTP capability is supported")
        self.sink = sink
        self.calls = 0

    def deliver(self, sender, recipients, raw, before_data):
        if (not self.sink.thread or not self.sink.thread.is_alive()
                or not ADDRESS.fullmatch(sender) or not recipients
                or any(a not in self.sink.allowed_recipients for a in recipients)):
            return SMTPResult("FAILED", "LOCAL_POLICY")
        self.calls += 1
        smtp = smtplib.SMTP(timeout=2, local_hostname="phase2.example.invalid")
        return _deliver(smtp, "127.0.0.1", self.sink.server.server_address[1],
                        sender, recipients, raw, before_data)


def _send_data(smtp, data):
    connection = getattr(smtp, 'sock', None)
    if not isinstance(connection, socket.socket):
        smtp.send(data)
        return
    # A timed sendall() applies one deadline to the entire message. Each send
    # here starts a new socket timeout and advances only by the bytes written.
    remaining = memoryview(data)
    while remaining:
        written = connection.send(remaining[:16384])
        if not written:
            raise smtplib.SMTPServerDisconnected('SMTP socket closed during DATA')
        remaining = remaining[written:]


def _deliver(smtp, host, port, sender, recipients, raw, before_data, authenticate=None, *,
             timing=None, final_reply_timeout=None):
    in_data = False
    connected = False
    try:
        if timing is None:
            code, _ = smtp.connect(host, port)
        else:
            with timing('smtp_connect'):
                code, _ = smtp.connect(host, port)
        if code != 220:
            return SMTPResult("FAILED", "SMTP_CONNECT_REJECTED")
        connected = True
        code, _ = smtp.ehlo()
        if code != 250:
            return SMTPResult("FAILED", "SMTP_EHLO_REJECTED")
        if authenticate is not None:
            try:
                authenticate(smtp)
            except smtplib.SMTPException as error:
                if smtp_timeout(error):
                    raise
                return SMTPResult("FAILED", "SMTP_AUTH_FAILED")
        # SIZE counts the transmitted MIME and final CRLF, before dot stuffing.
        size = len(raw) + (0 if raw.endswith(b"\r\n") else 2)
        size_feature = getattr(smtp, 'esmtp_features', {}).get('size')
        if isinstance(size_feature, str) and re.fullmatch(r'[0-9]{1,20}', size_feature):
            maximum = int(size_feature)
            if maximum and size > maximum:
                return SMTPResult('FAILED', 'SMTP_MESSAGE_TOO_LARGE')
        if size_feature is None:
            code, detail = smtp.mail(sender)
        else:
            code, detail = smtp.mail(sender, options=[f'SIZE={size}'])
        if code != 250:
            return _rejection(code, detail, 'SMTP_MAIL_REJECTED')
        for recipient in recipients:
            code, detail = smtp.rcpt(recipient)
            if code not in {250, 251}:
                # No DATA has been sent, including to earlier accepted recipients.
                return _rejection(code, detail, 'SMTP_RCPT_REJECTED')
        code, detail = smtp.docmd("DATA")
        if code != 354:
            return _rejection(code, detail, 'SMTP_DATA_REJECTED')
        before_data()
        in_data = True
        data = re.sub(br"(?m)^\.", b"..", raw)
        if not data.endswith(b"\r\n"):
            data += b"\r\n"
        with (timing('smtp_data_write') if timing else nullcontext()):
            _send_data(smtp, data + b".\r\n")
        with (timing('smtp_final_reply') if timing else nullcontext()):
            if final_reply_timeout is not None:
                connection = getattr(smtp, 'sock', None)
                if connection is not None:
                    connection.settimeout(final_reply_timeout)
            code, detail = smtp.getreply()
        if code == 250:
            # The final DATA reply determines acceptance. This connection
            # belongs to one message and closes without another round trip.
            return SMTPResult("SMTP_ACCEPTED", "SMTP_250")
        if 400 <= code <= 599:
            return _rejection(code, detail, 'SMTP_FINAL_REJECTED')
        return SMTPResult("UNKNOWN", "SMTP_FINAL_UNEXPECTED")
    except (OSError, smtplib.SMTPException) as error:
        if smtp_timeout(error):
            if in_data:
                return SMTPResult("UNKNOWN", "SMTP_DATA_TIMEOUT")
            return SMTPResult("FAILED", "SMTP_SEND_TIMEOUT" if connected else "SMTP_CONNECT_TIMEOUT")
        return SMTPResult("UNKNOWN" if in_data else "FAILED",
                          "SMTP_DATA_UNCERTAIN" if in_data else "SMTP_PRE_DATA_DISCONNECT")
    finally:
        try:smtp.close()
        except (OSError,smtplib.SMTPException):pass


def smtp_timeout(error):
    return any(isinstance(cause, TimeoutError) for cause in (error, error.__cause__, error.__context__))


def _rejection(code, detail, fallback):
    if 500 <= code <= 599 and isinstance(detail, bytes):
        # Distinguish a size failure from e.g. 552 with a mailbox quota.
        if re.search(rb'\b5\.(?:2\.3|3\.4)\b', detail) or code == 552 and re.search(rb'\b(?:size|message too (?:big|large))\b', detail, re.I):
            return SMTPResult('FAILED', 'SMTP_MESSAGE_TOO_LARGE')
    return SMTPResult('FAILED', fallback)
