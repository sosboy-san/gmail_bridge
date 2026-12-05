"""Drive decisions for the exact signed message prepared by normal Bridge send."""
from contextlib import closing
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from phase3.drive_send import DriveSend, FILE_ID, LEVELS
from phase3.errors import ApiError, check
from phase3.gmail_registration import DRIVE_SHARING_SCOPE
from phase3.v1_receiver import file_lock

CHOICES = LEVELS | {'keep'} | {'recipients:' + level for level in LEVELS}


def enabled():
    return os.environ.get('BRIDGE_DRIVE_CONFIRMATION') == '1'


class DriveLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.files = {}
        self.feed(html or '')

    def handle_starttag(self, tag, attributes):
        if tag != 'a':
            return
        href = dict(attributes).get('href')
        if not href:
            return
        try:
            url = urlsplit(href)
        except ValueError:
            return
        if url.scheme != 'https':
            return
        query = parse_qs(url.query)
        part = None
        if url.netloc == 'drive.google.com':
            match = re.match(r'^/file/d/([^/]+)(?:/|$)', url.path)
            part = match[1] if match else query.get('id', [None])[0] if url.path == '/open' else None
        elif url.netloc == 'docs.google.com':
            match = re.match(r'^/(?:document|spreadsheets|presentation|forms)/d/([^/]+)(?:/|$)', url.path)
            part = match[1] if match else None
        if not part or not FILE_ID.fullmatch(part):
            return
        keys = query.get('resourcekey', [])
        key = keys[0] if len(keys) == 1 and FILE_ID.fullmatch(keys[0]) else None
        if part in self.files and self.files[part] != key:
            self.files[part] = None
        else:
            self.files[part] = key


def message_scope(inbox, row):
    from phase2.request import read_message
    payload, raw = read_message(inbox.wire(row))
    message = BytesParser(policy=policy.default).parsebytes(raw)
    body = message.get_body(preferencelist=('html',))
    files = DriveLinks(body.get_content() if body else None).files
    check(len(files) <= 10, 'DRIVE_FILE_LIMIT', 409)
    recipients = {address.casefold() for field in ('to', 'cc', 'bcc') for address in payload.get(field, [])}
    return files, recipients


class DriveConfirmation:
    def __init__(self, service):
        self.service = service
        self.inbox = service.inbox
        self.inbox.db.execute("""CREATE TABLE IF NOT EXISTS drive_confirmations (
            operation_id TEXT PRIMARY KEY, choices TEXT NOT NULL, results TEXT NOT NULL, stage TEXT NOT NULL)""")

    def _prepared(self, operation, principal, digest=None):
        row = self.inbox.row(operation)
        check(row and row['state'] == 'PREPARED' and row['session_tag'] == principal.session_tag
              and (digest is None or digest == row['request_digest']), 'DRIVE_SOURCE_CHANGED', 409)
        self.inbox.require_session(principal.session_tag)
        return row

    def _client(self, operation):
        with closing(self.service.factory()) as store:
            store.validate_delivery(operation, component='api')
            binding, snapshot = store.delivery_snapshot(operation)
        account = snapshot.to_dict()['gmail_accounts'][binding.gmail_account_id]
        google = self.service.google
        grant = google.credentials.public(account['authorization_ref']) or {}
        whole_drive = (grant.get('mailbox') == account['mailbox'] and
                       DRIVE_SHARING_SCOPE in grant.get('scopes', ()))
        return DriveSend(lambda: google.load(account), whole_drive=whole_drive)

    def inspect(self, operation, principal):
        files, recipients = message_scope(self.inbox, self._prepared(operation, principal))
        if not files:
            return {'files': [], 'recipients': []}
        drive = self._client(operation)
        results = []
        for file, key in files.items():
            try:
                status = drive.inspect(file, recipients, resource_key=key)
            except ApiError:
                status = {'file_id': file, 'state': 'sharing_unverified', 'can_share': False}
            results.append({'file_id': file, 'name': status.get('name') or 'Driveファイル',
                            'state': status['state'], 'can_share': status['can_share'] and status.get('link_opens') is True,
                            'can_share_recipients': status['can_share']})
        return {'files': results, 'recipients': sorted(recipients)}

    def decide(self, operation, principal, body):
        check(isinstance(body, dict) and set(body) == {'digest', 'choices'} and isinstance(body['choices'], dict),
              'DRIVE_DECISION_INVALID')
        with file_lock(self.service.google.root / 'control/drive-confirmation.lock'):
            files, _ = message_scope(self.inbox, self._prepared(operation, principal, body['digest']))
            choices = body['choices']
            check(files and set(choices) == set(files) and all(
                isinstance(choice, str) and choice in CHOICES for choice in choices.values()), 'DRIVE_DECISION_INVALID')
            value = json.dumps(choices, sort_keys=True)
            self.inbox.db.execute(
                "INSERT OR IGNORE INTO drive_confirmations VALUES(?,?,'{}','CONFIRMED')", (operation, value))
            saved = self.inbox.db.execute('SELECT choices,stage FROM drive_confirmations WHERE operation_id=?',
                                          (operation,)).fetchone()
            check(tuple(saved) == (value, 'CONFIRMED'), 'DRIVE_DECISION_CHANGED', 409)
        return {'confirmed': True}

    def result(self, operation):
        row = self.inbox.db.execute('SELECT results FROM drive_confirmations WHERE operation_id=?', (operation,)).fetchone()
        return json.loads(row[0]) if row else {}

    def commit(self, operation, principal, body, submit):
        with file_lock(self.service.google.root / 'control/drive-confirmation.lock'):
            row = self.inbox.row(operation)
            if row is None or row['state'] != 'PREPARED':
                return submit(operation, principal, body)
            files, recipients = message_scope(self.inbox, row)
            if not files:
                return submit(operation, principal, body)
            self._prepared(operation, principal, body.get('digest'))
            check(body.get('revision') == 1 and row['expires'] > self.inbox.clock() + 15
                  and self.service.can_submit(), 'DRIVE_SOURCE_CHANGED', 409)
            record = self.inbox.db.execute(
                'SELECT choices,stage FROM drive_confirmations WHERE operation_id=?', (operation,)).fetchone()
            check(record and record[1] == 'CONFIRMED', 'DRIVE_CONFIRMATION_REQUIRED', 409)
            # Validate the closed source before making a Drive change.
            from phase3.closed_drafts import source_row, validate_source
            source = source_row(self.inbox, operation)
            check(source and validate_source(self.inbox, operation, self.service.gmail_reader(source['gmail_account_id'])),
                  'DRIVE_SOURCE_CHANGED', 409)
            drive = self._client(operation)
            choices = json.loads(record[0])
            results = {}
            self.inbox.db.execute("UPDATE drive_confirmations SET stage='RUNNING' WHERE operation_id=?", (operation,))
            for file, choice in choices.items():
                results[file] = 'unchanged'
                if choice != 'keep':
                    results[file] = 'unknown'
                    self._save(operation, 'RUNNING', results)
                    try:
                        if choice.startswith('recipients:'):
                            drive.share_with_recipients(file, choice.removeprefix('recipients:'), recipients,
                                                        resource_key=files[file])
                        else:
                            drive.share_by_link(file, choice, recipients, resource_key=files[file])
                        results[file] = 'verified'
                    except ApiError as error:
                        results[file] = 'unknown' if error.code == 'DRIVE_RESULT_UNCONFIRMED' else 'failed'
                        self._save(operation, 'FAILED', results)
                        self.inbox.cancel(operation, principal.session_tag)
                        return self.service.status(operation)
                self._save(operation, 'RUNNING', results)
            self._save(operation, 'VERIFIED', results)
            return submit(operation, principal, body)

    def _save(self, operation, stage, results):
        self.inbox.db.execute('UPDATE drive_confirmations SET stage=?,results=? WHERE operation_id=?',
                              (stage, json.dumps(results), operation))
