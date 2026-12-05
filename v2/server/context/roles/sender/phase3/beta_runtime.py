"""Single-owner multi-job profile; D3 delivery and history engines remain shared."""
import argparse
import re
import signal
import threading
import time

from phase3.config import Configuration
from phase3.d3_runtime import D3History, D3Worker, HistoryGate, PinnedTLS, ExistingHistory
from phase3.errors import ApiError
from phase3.config import private_file
from phase2.gmail_transport import GmailBinding, GmailClient
from phase2.ports import HistoryRecord, HistoryFailure
from phase2.gmail_ports import HISTORY_LABEL
from phase3.replies import parent_in_thread
from email import policy
from email.parser import BytesParser
from email.message import EmailMessage


class BetaHistoryClient(GmailClient):
    """Existing history operations plus the exact, read-only reply parent lookup."""
    @staticmethod
    def _validate_route(method, path, params):
        from phase3.replies import THREAD_HEADERS
        if (method == 'GET' and re.fullmatch(r'threads/[A-Za-z0-9_-]{1,128}', path)
                and params == {'format': 'metadata', 'metadataHeaders': THREAD_HEADERS}):
            return
        return GmailClient._validate_route(method, path, params)


class SenderHistory(ExistingHistory):
    allow_bcc = True


def sender_history_mime(item, *, headers_verified=False):
    """Add signed envelope Bcc to the private history copy without reserializing MIME."""
    if not headers_verified:
        from phase2.history_content import content_fingerprint
        content_fingerprint(item.mime)  # Reject any existing delivery-only/hidden recipient header.
    if not item.payload['bcc']:
        return item.mime
    header = EmailMessage(policy=policy.SMTP)
    header['Bcc'] = ', '.join(item.payload['bcc'])
    prefix = header.as_bytes().split(b'\r\n\r\n', 1)[0] + b'\r\n'
    return prefix + item.mime


class PerJobHistoryGate(HistoryGate):
    single_operation = False
    allow_reply = True


class BetaHistory(D3History):
    single_operation = False
    gate_type = PerJobHistoryGate
    port_type = SenderHistory

    def validate_target(self, verified):
        if verified.payload['thread_id'] is None:
            return super().validate_target(verified)
        if not self.config.values.get('reply', {}).get('enabled'):
            return False
        msg = BytesParser(policy=policy.default).parsebytes(verified.mime)
        try:
            parent_in_thread(self.client_factory(), verified.payload['thread_id'],
                             str(msg['In-Reply-To']), str(msg['Subject']))
            return True
        except Exception:
            # Lookup outages are not a definitive rejection and must not consume SMTP.
            raise HistoryFailure('REPLY_TARGET_UNAVAILABLE') from None

    def _client(self):
        private_file(self.config['gmail']['token_file'], size=8192)
        return BetaHistoryClient(GmailBinding(self.account_id, 'history', self.mailbox,
                           self.config['gmail']['token_file']), allow_network=True,
                           allow_writes=self.can_insert, reload_token=True)


class BetaWorker(D3Worker):
    mode_name = 'beta'
    history_type = BetaHistory
    single_operation = False

    def history_record(self, item):
        return HistoryRecord(item.job_id, sender_history_mime(item), item.payload['thread_id'],
                             (HISTORY_LABEL,), bcc_history=True)

    def smtp_transport(self, config):
        from phase3.smtp_trial import BetaSMTP
        return BetaSMTP(config['smtp'], next(iter(config['senders'].values())), config['recipients'],
            smtp_factory=lambda **kw: PinnedTLS(expected_peer=config['smtp']['peer'], **kw))

    def run(self, stop, *, interval=1, one_message_trial=False, trial_operation=None):
        if not 0 < interval <= 60:
            raise ApiError(400, 'INTERVAL_CONFIGURATION')
        if trial_operation is not None:
            if one_message_trial or self.history_only:
                raise ApiError(400, 'BETA_TRIAL_CONFIGURATION')
            return self.run_selected_trial(stop, trial_operation, interval=interval)
        deadline = time.monotonic() + 900 if one_message_trial else None
        while not stop.is_set():
            if one_message_trial:
                # Bounded first integration trial: no prior or extra operations may be consumed.
                rows = self.inbox.db.execute('SELECT state FROM operations').fetchall()
                attempts = self.store.db.execute('SELECT COALESCE(SUM(smtp_attempts),0) FROM jobs').fetchone()[0]
                if len(rows) != 1 or (attempts and not self.history_only):
                    raise ApiError(409, 'BETA_TRIAL_REVIEW_REQUIRED')
            if self.history_only:
                self.worker.save_history()
                self.inbox.publish(self.store)
            else:
                self.cycle()
            if self.store.rows({'UNKNOWN', 'HISTORY_PENDING'}):
                # Hold unresolved outcomes; restarting never takes these through SMTP again.
                raise ApiError(503, 'BETA_REVIEW_REQUIRED')
            if one_message_trial:
                rows = self.store.rows({'COMPLETED', 'FAILED'})
                if rows:
                    print('BETA_STATE=' + rows[0]['state'], flush=True)
                    print('BETA_SMTP_ATTEMPTS=' + str(rows[0]['smtp_attempts']), flush=True)
                    if rows[0]['state'] != 'COMPLETED':
                        raise ApiError(503, 'BETA_REVIEW_REQUIRED')
                    return
                if time.monotonic() >= deadline:
                    raise ApiError(503, 'BETA_TRIAL_STOPPED')
            stop.wait(interval)

    def run_selected_trial(self, stop, operation, *, interval):
        """One explicitly selected new operation; retained completed jobs stay untouched."""
        if not isinstance(operation, str) or not re.fullmatch(r'[a-f0-9]{32}', operation):
            raise ApiError(400, 'BETA_TRIAL_CONFIGURATION')
        row = self.inbox.db.execute('SELECT job_id,state FROM operations WHERE operation_id=?', (operation,)).fetchone()
        if (not row or row['state'] != 'READY' or self.inbox.capacity()['active'] != 1
                or self.store.rows({'PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING','UNKNOWN'})):
            raise ApiError(409, 'BETA_TRIAL_REVIEW_REQUIRED')
        job = row['job_id']
        authorize = self.worker.authorize
        self.worker.authorize = lambda item: authorize(item) if item.job_id == job else None
        deadline = time.monotonic() + 900
        try:
            while not stop.is_set() and time.monotonic() < deadline:
                self.cycle()
                selected = self.store.db.execute('SELECT state,smtp_attempts FROM jobs WHERE job_id=?', (job,)).fetchone()
                if selected and selected['state'] in {'COMPLETED','UNKNOWN','HISTORY_PENDING','FAILED'}:
                    print('BETA_STATE=' + selected['state'], flush=True)
                    print('BETA_SMTP_ATTEMPTS=' + str(selected['smtp_attempts']), flush=True)
                    if selected['state'] != 'COMPLETED':
                        raise ApiError(503, 'BETA_REVIEW_REQUIRED')
                    return
                stop.wait(interval)
            raise ApiError(503, 'BETA_TRIAL_STOPPED')
        finally:
            self.worker.authorize = authorize


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--one-message-trial', action='store_true')
    parser.add_argument('--trial-operation')
    parser.add_argument('--history-only', action='store_true')
    parser.add_argument('--reconcile-only', action='store_true')
    args = parser.parse_args(argv)
    if not args.run:
        print('BETA_OFFLINE_NO_NETWORK')
        return 0
    stop=threading.Event()
    previous={sig:signal.signal(sig,lambda *_:stop.set()) for sig in (signal.SIGINT,signal.SIGTERM)}
    try:
        with BetaWorker(Configuration.load(args.config), history_only=args.history_only,
                        can_insert=not args.reconcile_only) as worker:
            worker.run(stop, one_message_trial=args.one_message_trial, trial_operation=args.trial_operation)
        return 0
    except Exception:
        print('BETA_REVIEW_REQUIRED')
        return 1
    finally:
        for sig,handler in previous.items():signal.signal(sig,handler)


if __name__ == '__main__':
    raise SystemExit(main())
