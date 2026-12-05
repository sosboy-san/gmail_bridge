"""One-operation SMTP/Gmail trial. Inert until an explicit --run command."""
import argparse
import base64
from contextlib import ExitStack
import smtplib
import threading
import time
from dataclasses import replace

from phase2.gmail_journal import GmailJournal
from phase2.gmail_ports import GmailHistory, HISTORY_LABEL, _history_fingerprint
from phase2.gmail_transport import GmailBinding, GmailClient, GmailError
from phase2.history_content import same_history_message
from phase2.ports import HistoryRecord, HistoryFailure, HistoryConflict
from phase2.request import canonical, verify
from phase2.state import Store
from phase2.worker import Worker
from phase3.admin import AdminSettings
from phase3.config import Configuration, private_file
from phase3.errors import ApiError
from phase3.inbox import Inbox, SqliteInboxQueuePort
from phase3.modes import engine_selection
from phase3.oidc import device_tag
from phase3.runtime import CaptureWorker
from phase3.smtp_trial import TrialSMTP


class PinnedTLS(smtplib.SMTP_SSL):
    def __init__(self, *, expected_peer, **kwargs):
        self.expected_peer = expected_peer
        super().__init__(**kwargs)

    def connect(self, host, port, source_address=None):
        result = super().connect(host, port, source_address)
        if self.sock.getpeername()[0] != self.expected_peer:
            self.close()
            raise OSError('SMTP_PEER_REJECTED')
        return result


class ExistingHistory(GmailHistory):
    def _label_id(self, name, *, create=False):
        result = super()._label_id(name, create=False)
        if name != self.history_label or result is None:
            raise HistoryFailure('EXISTING_LABEL_REQUIRED')
        return result


class HistoryGate:
    single_operation = True
    allow_reply = False
    def __init__(self, client, store, journal, expected, *, can_insert):
        self.client, self.store, self.journal, self.expected = client, store, journal, expected
        self.account_id, self.mailbox, self.role = client.account_id, client.mailbox, 'history'
        self.can_insert, self.label_id, self.observed = can_insert, None, None
        row = journal.get(self.account_id, 'history', expected.job_id)
        self.ids = {row['remote_id']} if row and row['remote_id'] else set()
        store.db.execute('CREATE TABLE IF NOT EXISTS d3_post_budget(job_id TEXT PRIMARY KEY)')

    def begin_post(self, job, body):
        expected = self.expected
        fields = {'raw', 'labelIds', 'threadId'} if self.allow_reply and expected.thread_id else {'raw', 'labelIds'}
        if not self.can_insert or job != expected.job_id or not isinstance(body, dict) or set(body) != fields:
            raise GmailError('D3_WRITE_BLOCKED')
        labels = [self.label_id]+(['SENT'] if 'SENT' in expected.labels and self.label_id!='SENT' else [])
        if (('threadId' in fields and body['threadId'] != expected.thread_id) or not self.label_id
                or body['labelIds'] != labels or base64.urlsafe_b64decode(body['raw']+'===') != expected.raw):
            raise GmailError('D3_WRITE_BLOCKED')
        payload = {**body, 'labelIds': labels}
        with self.store.transaction():
            row = self.journal.get(self.account_id, 'history', job)
            if not row or row['state'] != 'PREPARED':
                raise GmailError('D3_WRITE_BLOCKED')
            used = (self.store.db.execute('SELECT 1 FROM d3_post_budget').fetchone() if self.single_operation
                    else self.store.db.execute('SELECT 1 FROM d3_post_budget WHERE job_id=?', (job,)).fetchone())
            if used:
                raise GmailError('D3_INSERT_BUDGET_EXHAUSTED')
            self.journal.mark(self.account_id, 'history', job, 'POSTING')
            self.store.db.execute('INSERT INTO d3_post_budget VALUES(?)', (job,))
        used_once = False
        def send():
            nonlocal used_once
            if used_once:
                raise GmailError('D3_INSERT_BUDGET_EXHAUSTED')
            used_once = True
            result = self.client.request('POST', 'messages', body=payload)
            if isinstance(result.get('id'), str):
                self.ids.add(result['id'])
            return result
        return send

    def request(self, method, path, *, params=None, body=None):
        params = params or {}
        allowed = method == 'GET' and path in {'profile','labels'} and not params
        if self.allow_reply and self.expected.thread_id and method == 'GET':
            from phase3.replies import THREAD_HEADERS
            if path == 'threads/' + self.expected.thread_id and params == {'format':'metadata','metadataHeaders':THREAD_HEADERS}:
                allowed = True
        if method == 'GET' and path == 'messages':
            allowed = (params.get('q') == 'rfc822msgid:<' + self.expected.job_id + '@phase2.example.invalid>'
                       and set(params) <= {'q','includeSpamTrash','maxResults','pageToken'})
        if method == 'GET' and path.startswith('messages/'):
            allowed = path[9:] in self.ids and params == {'format':'raw'}
        if not allowed:
            raise GmailError('D3_ROUTE_BLOCKED')
        result = self.client.request(method,path,params=params,body=body)
        if path == 'profile' and result.get('emailAddress','').casefold() != self.mailbox:
            raise GmailError('D3_ACCOUNT_MISMATCH')
        if method == 'GET' and path == 'labels':
            ids = [x['id'] for x in result.get('labels',[]) if x.get('name') == self.expected.labels[0]]
            if len(ids) != 1:
                raise HistoryFailure('D3_EXISTING_LABEL_REQUIRED')
            self.label_id = ids[0]
        if path == 'messages':
            self.ids.update(x['id'] for x in result.get('messages',[]))
        if method == 'GET' and path.startswith('messages/'):
            self.observed = result
        return result


class D3History:
    account_id = 'd3-history-test'
    history_label = HISTORY_LABEL
    single_operation = True
    gate_type = HistoryGate
    port_type = ExistingHistory

    def __init__(self, config, store, expected, *, client_factory=None, can_insert=True):
        self.config, self.store, self.expected, self.can_insert = config, store, expected, can_insert
        self.mailbox = config['gmail']['mailbox']
        self.journal = GmailJournal(store)
        self.client_factory = client_factory or self._client
        self.ports = {}

    def _client(self):
        private_file(self.config['gmail']['token_file'],size=8192)
        return GmailClient(GmailBinding(self.account_id,'history',self.mailbox,self.config['gmail']['token_file']),
                           allow_network=True,allow_writes=self.can_insert)

    def preflight(self):
        client = self.client_factory()
        profile = client.request('GET','profile')
        labels = client.request('GET','labels').get('labels',[])
        if (client.account_id != self.account_id or client.mailbox != self.mailbox
                or profile.get('emailAddress','').casefold() != self.mailbox
                or len([x for x in labels if x.get('name') == self.history_label]) != 1):
            raise HistoryFailure('D3_HISTORY_PREFLIGHT_FAILED')

    def validate_target(self, verified):
        return verified.payload['thread_id'] is None and not verified.payload.get('in_reply_to')

    def _port(self, job):
        if job not in self.ports:
            if self.ports and self.single_operation:
                raise HistoryConflict('D3_ONE_JOB_ONLY')
            if not self.single_operation:
                self.ports.clear()  # Keep the live port cache bounded; durable journals keep per-job identity.
            expected = self.expected(job)
            labels=sorted(expected.labels)
            self.journal.reserve(self.account_id,'history',job,_history_fingerprint(expected,labels),canonical(labels).decode())
            gate = self.gate_type(self.client_factory(),self.store,self.journal,expected,can_insert=self.can_insert)
            gate.request('GET','profile')
            gate.request('GET','labels')
            port=self.port_type(gate,self.journal)
            port.history_label=self.history_label
            self.ports[job] = (port,gate)
        return self.ports[job]

    def find(self, job):
        try:
            port,gate = self._port(job)
            result = port.find(job)
        except GmailError:
            raise HistoryFailure('D3_HISTORY_UNAVAILABLE') from None
        if result is not None:
            if not same_history_message(result,self.expected(job)) or not gate.observed:
                raise HistoryConflict('D3_HISTORY_MISMATCH')
            self.store.db.execute('CREATE TABLE IF NOT EXISTS d3_observation(job_id TEXT PRIMARY KEY,thread_id TEXT NOT NULL)')
            self.store.db.execute('INSERT OR REPLACE INTO d3_observation VALUES(?,?)',(job,gate.observed['threadId']))
        return result

    def insert(self, record):
        if not self.can_insert:
            raise HistoryFailure('D3_RECONCILE_READ_ONLY')
        if not same_history_message(record,self.expected(record.job_id)):
            raise HistoryConflict('D3_MIME_MISMATCH')
        try:
            self._port(record.job_id)[0].insert(record)
        except GmailError:
            raise HistoryFailure('D3_HISTORY_UNAVAILABLE') from None


class D3Worker(CaptureWorker):
    mode_name = 'd3-trial'
    history_type = D3History
    single_operation = True
    def __init__(self, config, *, clock=time.time, client_factory=None, smtp=None, history_only=False, can_insert=True):
        if config['mode'] != self.mode_name:
            raise ApiError(400,'D3_MODE_REQUIRED')
        self.stack, self.mode, self.sink = ExitStack(), config['mode'], None
        self.history_only = history_only
        try:
            config.validate_keys(worker=True)
            options = (dict(max_active_operations=config['limits']['max_active_operations'],
                            max_bytes=config['limits']['max_retained_bytes']) if not self.single_operation else {})
            self.inbox = self.stack.enter_context(Inbox(config['inbox'],config.key('inbox'),clock=clock,max_operations=1,**options))
            self.store = self.stack.enter_context(Store(config['worker'],config.key('worker')))
            ledger = self.stack.enter_context(Store(config['history'],config.key('history')))
            self.queue = SqliteInboxQueuePort(self.inbox,self.store)
            def expected(job):
                item = verify(self.store.load(job),{config['key_id']:config.key('hmac')},config.policy(),clock(),check_expiry=False)
                return self.history_record(item)
            self.history = self.history_type(config,ledger,expected,client_factory=client_factory,can_insert=can_insert)
            if history_only:
                self.smtp = None  # No SMTP credentials/socket constructor on history-only paths.
            else:
                self.history.preflight()
                self.smtp = smtp or self.smtp_transport(config)
            allowed = {device_tag(config['issuer'],config['subject'],c) for c in config['clients']}
            def authorize(item):
                settings = AdminSettings(self.inbox,config.policy()).current()
                if settings['send_paused'] or not engine_selection(settings['operating_mode'])['send']:
                    return None
                row = self.inbox.by_job(item.job_id)
                if not row or row['session_tag'] not in allowed:
                    return False
                decision = self.queue.authorize(item)
                if decision is not True:
                    return decision
                count = self.store.db.execute('SELECT COUNT(*),COALESCE(SUM(smtp_attempts),0) FROM jobs').fetchone()
                if self.single_operation and (count[0] != 1 or count[1] != 0):
                    return False
                try:
                    self.history.preflight()
                except Exception:
                    return None
                return True
            self.worker = Worker(self.store,self.queue,self.smtp,self.history,config.policy(),
                {config['key_id']:config.key('hmac')},clock,authorize=authorize,
                history_record=lambda item, labels: replace(self.history_record(item), labels=labels))
        except BaseException:
            self.stack.close()
            raise

    def history_record(self, item):
        return HistoryRecord(item.job_id,item.mime,None,(HISTORY_LABEL,))

    def smtp_transport(self, config):
        return TrialSMTP(config['smtp'],next(iter(config['senders'].values())),config['recipients'][0],
            smtp_factory=lambda **kw:PinnedTLS(expected_peer=config['smtp']['peer'],**kw))

    def run(self, stop, *, interval=1):
        deadline = time.monotonic()+900
        while not stop.is_set() and time.monotonic() < deadline:
            if self.history_only:
                self.worker.save_history()
                self.inbox.publish(self.store)
            else:
                self.cycle()
            rows = self.store.rows({'PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED','UNKNOWN','FAILED'})
            if rows and rows[0]['state'] in {'COMPLETED','HISTORY_PENDING','UNKNOWN','FAILED'}:
                print('D3_STATE='+rows[0]['state'],flush=True)
                print('D3_SMTP_ATTEMPTS='+str(rows[0]['smtp_attempts']),flush=True)
                if rows[0]['state'] != 'COMPLETED':
                    raise ApiError(503,'D3_REVIEW_REQUIRED')
                return
            if self.history_only:
                raise ApiError(503,'D3_NO_HISTORY_PENDING')
            stop.wait(interval)
        raise ApiError(503,'D3_TRIAL_STOPPED')


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--reconcile-only',action='store_true')
    args = parser.parse_args(argv)
    if not args.run:
        print('D3_OFFLINE_NO_NETWORK')
        return 0
    try:
        with D3Worker(Configuration.load(args.config),history_only=True,can_insert=not args.reconcile_only) as worker:
            worker.run(threading.Event())
        return 0
    except Exception:
        print('D3_HISTORY_REVIEW_REQUIRED')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
