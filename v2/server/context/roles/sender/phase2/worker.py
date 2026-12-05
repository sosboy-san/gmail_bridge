"""One SMTP attempt per authorized send intent, with independent history recovery."""

from dataclasses import replace
from contextlib import nullcontext
from phase2.history_content import same_history_message
from phase2.ports import HistoryConflict, HistoryFailure, HistoryRecord, SentUnsupported
from phase2.request import Rejected, verify
from phase2.state import HISTORY_UNCONFIRMED


class Worker:
    def __init__(self, store, queue, smtp, history, config, keys, clock, *, sent_option=False, hook=None, authorize=None, history_record=None, job_filter=None, retry_deadline=None, recover_smtp=True, record_smtp_data=True, timing=None):
        if (queue.account_id != config.queue_account_id or queue.account_id == history.account_id
                or history.account_id != config.history_account_id):
            raise ValueError("Queue and history must be separately bound accounts")
        if (getattr(queue, "mailbox", None) and getattr(queue, "mailbox", None) == getattr(history, "mailbox", None)):
            raise ValueError("Queue and history must use different Gmail mailboxes")
        self.store, self.queue, self.smtp, self.history = store, queue, smtp, history
        self.config, self.keys, self.clock = config, keys, clock
        self.sent_option = sent_option
        self.job_filter = job_filter or (lambda job: True)
        self.hook = hook or (lambda stage, job_id: None)
        self.authorize = authorize or (lambda verified: True)
        self.retry_deadline = retry_deadline
        self.record_smtp_data = record_smtp_data
        self.timing = timing or nullcontext
        self.history_record = history_record or (lambda item, labels:
            HistoryRecord(item.job_id, item.mime, item.payload['thread_id'], labels))
        if recover_smtp:
            self.store.recover()

    def ingest(self):
        counts = {"accepted": 0, "duplicate": 0, "rejected": 0}
        for item in self.queue.poll():
            try:
                verified = verify(item.wire, self.keys, self.config, self.clock())
                if not self.history.validate_target(verified):
                    raise Rejected("THREAD_CONTEXT")
                new = self.store.enqueue(verified, item.wire)
                outcome = "accepted" if new else "duplicate"
                self.hook("after_enqueue", verified.job_id)
            except Rejected as exc:
                # Reasons are a closed set of codes, never raw payload or exceptions.
                outcome = "rejected"
            counts[outcome] += 1
            self.queue.acknowledge(item.source_id, outcome)
        return counts

    def _load(self, row, *, check_expiry, wire=None):
        verified = verify(self.store.load(row["job_id"]) if wire is None else wire, self.keys, self.config, self.clock(),
                          check_expiry=check_expiry)
        if verified.request_digest != row["request_digest"]:
            raise Rejected("SPOOL_DIGEST")
        return verified

    def send_pending(self):
        for row in self.store.rows({"PENDING"}):
            job_id = row["job_id"]
            if not self.job_filter(job_id):
                continue
            try:
                retry = row['retry_generation'] > 0
                if retry and (self.retry_deadline is None or self.clock() >= self.retry_deadline):
                    raise Rejected('EXPIRED')
                verified = self._load(row, check_expiry=not retry)
                if not self.history.validate_target(verified):
                    raise Rejected("THREAD_CONTEXT")
                with self.timing("smtp_authorize"):
                    decision = self.authorize(verified)
                if decision is None:
                    continue  # Authorization store unavailable: stay PENDING.
                if decision is not True:
                    raise Rejected("AUTHORIZATION_REJECTED")
            except Rejected as exc:
                self.store.transition(job_id, "PENDING", "FAILED", error=str(exc))
                continue
            with self.timing("smtp_claim"):
                self.store.claim(job_id, record_data=self.record_smtp_data)
            self.deliver_claimed(verified)

    def send_new_reference(self, wire):
        """Send a single authenticated inbox payload without creating a pending copy."""
        try:
            with self.timing('smtp_verify'):
                verified = verify(wire, self.keys, self.config, self.clock())
                if not self.history.validate_target(verified):
                    raise Rejected("THREAD_CONTEXT")
            with self.timing('smtp_authorize'):
                decision = self.authorize(verified)
            if decision is None:
                return
            if not decision:
                raise Rejected("AUTHORIZATION_REJECTED")
        except Rejected:
            self.queue.reject_new()
            return
        with self.timing('smtp_claim'):
            if not self.queue.claim_new(verified):
                return
        self.deliver_claimed(verified, inbox_claim=True)

    def deliver_claimed(self, verified, *, inbox_claim=False):
        job_id=verified.job_id
        self.hook("after_claim", job_id)

        def before_data():
            if self.record_smtp_data:
                self.store.mark_data(job_id)
            self.hook("data_started", job_id)

        result = self.smtp.deliver(self.config.senders[verified.payload["sender_account_id"]],
                                   verified.recipients, verified.mime, before_data)
        if result.status == "SMTP_ACCEPTED":
            self.hook("after_smtp_accept", job_id)
        if inbox_claim:
            if not self.store.finish_reference(job_id,verified.request_digest,result.status,result.code):
                raise RuntimeError("SMTP result already recorded")
        else:
            self.store.transition(job_id, "SENDING", result.status, error=result.code)
        self.hook("after_smtp_record", job_id)

    def save_history(self, *, loaded_wire=None):
        for row in self.store.rows({"SMTP_ACCEPTED", "HISTORY_PENDING"}):
            job_id = row["job_id"]
            if not self.job_filter(job_id):
                continue
            if not self.store.history_attempt(job_id):
                continue
            try:
                # Already accepted by SMTP: expiry must never send it back to SMTP.
                verified = self._load(row, check_expiry=False, wire=loaded_wire)
                labels = ("Send Bridge/Sent", "SENT") if self.sent_option else ("Send Bridge/Sent",)
                expected = self.history_record(verified, labels)
                existing = self.history.find(job_id)
                if existing:
                    if not same_history_message(existing, expected):
                        raise HistoryConflict("HISTORY_CONFLICT")
                else:
                    try:
                        self.history.insert(expected)
                    except SentUnsupported:
                        # Only a definite, non-saving rejection can fall back immediately.
                        self.history.insert(replace(expected, labels=("Send Bridge/Sent",)))
                    self.hook("after_history_save", job_id)
                    existing = self.history.find(job_id)
                    if existing is None or not same_history_message(existing, expected):
                        raise HistoryConflict("HISTORY_VERIFY_FAILED")
                self.store.complete_history(job_id)
            except Rejected:
                self.store.history_error(job_id, "HISTORY_SPOOL_INVALID")
            except HistoryConflict:
                self.store.history_error(job_id, "HISTORY_CONFLICT")
            except HistoryFailure as error:
                self.store.history_error(job_id, HISTORY_UNCONFIRMED
                                         if str(error)=="REMOTE_SAVE_UNCONFIRMED_HOLD" or row['error']==HISTORY_UNCONFIRMED
                                         else "HISTORY_RETRY_REQUIRED")

    def cycle(self):
        stats = self.ingest()
        self.send_pending()
        self.save_history()
        return stats
