"""Ports keep the queue producer, worker and future Gmail adapters separate."""

from dataclasses import dataclass
from functools import cached_property
from typing import Protocol

from phase2.request import Rejected, digest
from phase2.queue_mime import decode_queue_mime, encode_queue_mime


@dataclass(frozen=True)
class QueueItem:
    source_id: str
    wire: bytes


class QueuePort(Protocol):
    account_id: str

    def poll(self) -> list[QueueItem]: ...
    def acknowledge(self, source_id: str, disposition: str) -> None: ...


class HistoryFailure(Exception):
    """Remote retry / uncertain response; no raw response or content."""


class HistoryConflict(HistoryFailure):
    pass


class SentUnsupported(HistoryFailure):
    """Only for a definite rejection known not to have saved the message."""


@dataclass(frozen=True)
class HistoryRecord:
    job_id: str
    raw: bytes
    thread_id: str | None
    labels: tuple[str, ...]
    bcc_history: bool = False  # Explicit sender-only history profile; never SMTP data.

    @cached_property
    def content_digest(self):
        from phase2.history_content import content_fingerprint
        return content_fingerprint(self.raw, allow_bcc=self.bcc_history)


class HistoryPort(Protocol):
    account_id: str

    def validate_target(self, verified) -> bool: ...
    def find(self, job_id: str) -> HistoryRecord | None: ...
    def insert(self, record: HistoryRecord) -> None: ...


class MemoryQueue:
    def __init__(self, account_id="queue-test"):
        self.account_id = account_id
        self.items = []
        self.receipts = {}

    def put(self, wire):
        return self.put_mime(encode_queue_mime(wire))

    def put_mime(self, raw):
        source_id = "q-" + str(len(self.items))
        self.items.append(QueueItem(source_id, raw))
        return source_id

    def poll(self):
        result = []
        for item in self.items:
            if item.source_id in self.receipts:
                continue
            try:
                wire = decode_queue_mime(item.wire)
            except Rejected:
                wire = b""  # Worker rejects and acknowledges the malformed source.
            result.append(QueueItem(item.source_id, wire))
        return result

    def acknowledge(self, source_id, disposition):
        self.receipts[source_id] = disposition


class MemoryHistory:
    def __init__(self, account_id="history-test", *, failure=None, sent_supported=True):
        self.account_id = account_id
        self.failure = failure
        self.sent_supported = sent_supported
        self.records = {}
        self.targets = {}  # thread -> (expected subject, parent Message-ID)
        self.insert_calls = 0

    def validate_target(self, verified):
        from email import policy
        from email.parser import BytesParser
        thread_id = verified.payload["thread_id"]
        if thread_id is None:
            return True
        msg = BytesParser(policy=policy.default).parsebytes(verified.mime)
        return self.targets.get(thread_id) == (str(msg["Subject"]), str(msg["In-Reply-To"]))

    def find(self, job_id):
        if self.failure == "lookup":
            raise HistoryFailure("HISTORY_LOOKUP_FAILED")
        return self.records.get(job_id)

    def insert(self, record):
        self.insert_calls += 1
        if "SENT" in record.labels and not self.sent_supported:
            raise SentUnsupported("SENT_UNSUPPORTED")
        if self.failure == "before_save":
            raise HistoryFailure("HISTORY_SAVE_FAILED")
        existing = self.records.get(record.job_id)
        if existing and (digest(existing.raw), existing.thread_id) != (digest(record.raw), record.thread_id):
            raise HistoryConflict("HISTORY_CONFLICT")
        self.records[record.job_id] = record
        if self.failure == "after_save":
            raise HistoryFailure("HISTORY_RESPONSE_LOST")
