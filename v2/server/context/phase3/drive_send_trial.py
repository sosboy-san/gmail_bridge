"""Explicitly enabled PC integration test for one synthetic Drive file."""
from contextlib import closing
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import os

from phase3.drive_send import DriveSend, LEVELS
from phase3.errors import ApiError, check
from phase3.v1_receiver import file_lock


SHARE_SUBJECT = 'GSB-PC-DRIVE-SHARE-20261118'
KEEP_SUBJECT = 'GSB-PC-DRIVE-KEEP-20261118'
FAIL_SUBJECT = 'GSB-PC-DRIVE-FAIL-20261118'
SUBJECTS = frozenset((SHARE_SUBJECT, KEEP_SUBJECT, FAIL_SUBJECT))
FILE_ID = '1h7cYwjzar1i7RJwHRfGmmSxriZM6maG5'
MAILBOX = 'sosboy.apps@gmail.com'
RECIPIENT = 'sosboy.mail@gmail.com'
SENDER = 'sosboy_ybb@yahoo.co.jp'
LINK = 'https://drive.google.com/file/d/' + FILE_ID + '/view'


def enabled():
    return os.environ.get('BRIDGE_DRIVE_TRIAL') == '1'


def envelope(service, row):
    from phase2.request import read_message
    payload, raw = read_message(service.inbox.wire(row))
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    return payload, mail


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.urls = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.urls.extend(value for key, value in attrs if key == 'href')


class DriveTrial:
    def __init__(self, service, drive=None):
        self.service = service
        self.inbox = service.inbox
        self.drive = drive

    def client(self, applied):
        if self.drive is not None:
            return self.drive
        data = applied.to_dict()
        gmail = next((account for account in data['gmail_accounts'].values() if account['mailbox'] == MAILBOX), None)
        check(gmail is not None, 'DRIVE_TRIAL_UNAVAILABLE', 409)
        return DriveSend(lambda: self.service.google.load(gmail))

    def inspect(self, principal, body):
        check(isinstance(body, dict) and set(body) == {'file_id', 'subject'}
              and body['file_id'] == FILE_ID and body['subject'] in SUBJECTS, 'DRIVE_TRIAL_SCOPE')
        self.inbox.rate(principal.session_tag, 'drive-trial', 12)
        return self.client(self.service.applied).inspect(FILE_ID, {RECIPIENT})

    def status(self, operation):
        if not self.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='drive_trial'").fetchone():
            return None
        row = self.inbox.db.execute('SELECT sharing FROM drive_trial WHERE operation_id=?', (operation,)).fetchone()
        return row[0] if row else None

    def commit(self, operation, principal, body):
        check(isinstance(body, dict) and set(body) == {'revision', 'digest', 'choice'}
              and type(body['revision']) is int and body['revision'] == 1
              and isinstance(body['choice'], str) and (body['choice'] == 'keep' or body['choice'] in LEVELS),
              'DRIVE_TRIAL_SCOPE')
        with file_lock(self.service.google.root / 'control/drive-trial.lock'):
            row = self.inbox.row(operation)
            check(row and row['request_digest'] == body['digest'] and row['session_tag'] == principal.session_tag,
                  'DRIVE_TRIAL_SCOPE', 409)
            self.inbox.require_session(principal.session_tag)
            check(row['state'] not in ('CANCELLED', 'REJECTED'), 'OPERATION_CLOSED', 409)
            payload, mail = envelope(self.service, row)
            html = mail.get_body(preferencelist=('html',))
            check(str(mail['Subject']) in SUBJECTS and payload['to'] == [RECIPIENT]
                  and not (payload.get('cc') or payload.get('bcc'))
                  and str(mail['From'].addresses[0].addr_spec) == SENDER
                  and html and Links(html.get_content()).urls == [LINK], 'DRIVE_TRIAL_SCOPE', 409)
            if row['state'] != 'PREPARED':
                return self.service.status(operation)
            check(row['expires'] > self.inbox.clock() + 15 and self.service.can_submit(),
                  'DRIVE_TRIAL_UNAVAILABLE', 409)
            with closing(self.service.factory()) as store:
                store.validate_delivery(operation, component='api')
                _, applied = store.delivery_snapshot(operation)
            self.inbox.db.execute("""CREATE TABLE IF NOT EXISTS drive_trial
                (operation_id TEXT PRIMARY KEY, choice TEXT NOT NULL, sharing TEXT NOT NULL)""")
            inserted = self.inbox.db.execute('INSERT OR IGNORE INTO drive_trial VALUES(?,?,?)',
                                             (operation, body['choice'], 'checking'))
            check(inserted.rowcount == 1, 'DRIVE_TRIAL_ALREADY_ATTEMPTED', 409)
            state = 'unchanged'
            try:
                if body['choice'] != 'keep':
                    drive = self.client(applied)
                    previous = drive.inspect(FILE_ID, {RECIPIENT})
                    if previous['state'] != 'verified':
                        drive.share_by_link(FILE_ID, body['choice'], {RECIPIENT})
                        state = 'updated'
                self.inbox.db.execute('UPDATE drive_trial SET sharing=? WHERE operation_id=?', (state, operation))
            except ApiError as error:
                sharing = 'unknown' if error.code == 'DRIVE_RESULT_UNCONFIRMED' else 'rejected'
                self.inbox.db.execute('UPDATE drive_trial SET sharing=? WHERE operation_id=?', (sharing, operation))
                self.inbox.cancel(operation, principal.session_tag)
                raise
            self.service.commit_drive_prepared(operation, principal, {'revision': 1, 'digest': body['digest']})
            return self.service.status(operation)
