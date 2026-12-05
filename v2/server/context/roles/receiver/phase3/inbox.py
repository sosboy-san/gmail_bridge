"""SQLite atomic encrypted inbox, separate from Phase 2's single-worker Store."""

from contextlib import contextmanager,nullcontext
import json
import secrets
import sqlite3
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from phase2.ports import QueueItem
from phase2.request import canonical
from phase2.state import external_directory
from phase3.errors import ApiError, check


def identifier(value):
    try:
        check(isinstance(value, str) and uuid.UUID(value).hex == value)
    except (ValueError, TypeError, AttributeError):
        raise ApiError(400, "INVALID_IDENTIFIER") from None
    return value


class Inbox:
    def __init__(self, folder, encryption_key, *, clock, fault=None, max_operations=10000, max_bytes=64 * 1024 * 1024,
                 max_active_operations=None):
        check(len(encryption_key) == 32, "KEY_CONFIGURATION")
        check(max_operations > 0 and max_bytes > 0, "INBOX_LIMIT_CONFIGURATION")
        self.max_operations, self.max_bytes = max_operations, max_bytes
        check(max_active_operations is None or (type(max_active_operations) is int and max_active_operations > 0),
              "INBOX_LIMIT_CONFIGURATION")
        self.max_active_operations = max_active_operations
        self.folder = external_directory(folder)
        for name in ("inbox.sqlite", "inbox.sqlite-wal", "inbox.sqlite-shm"):
            path = self.folder / name
            check(not path.is_symlink() and not path.is_junction() and path.resolve().parent == self.folder, "UNSAFE_INBOX_PATH")
        self.clock, self.aes = clock, AESGCM(encryption_key)
        self.fault = fault or (lambda stage: None)
        self.db = sqlite3.connect(self.folder / "inbox.sqlite", isolation_level=None, timeout=2)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA busy_timeout=2000")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS operations (
                    operation_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE,
                    input_digest TEXT NOT NULL, request_digest TEXT NOT NULL,
                    session_tag TEXT NOT NULL, expires INTEGER NOT NULL,
                    ciphertext BLOB NOT NULL, state TEXT NOT NULL
                    CHECK(state IN ('PREPARED','READY','LEASED','INGESTED','REJECTED','CANCELLED')),
                    lease_id TEXT, lease_until INTEGER, disposition TEXT,
                    worker_state TEXT, smtp_attempts INTEGER, worker_updated INTEGER,
                    updated INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS revoked_sessions (session_tag TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS delivery_retries (
                    operation_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                    observed INTEGER NOT NULL DEFAULT 0, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_settings (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    revision INTEGER NOT NULL, ciphertext BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS rate_limits (
                    session_tag TEXT NOT NULL, action TEXT NOT NULL, bucket INTEGER NOT NULL,
                    count INTEGER NOT NULL, PRIMARY KEY(session_tag,action,bucket));
            """)
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def row(self, operation):
        row = self.db.execute("SELECT * FROM operations WHERE operation_id=?", (identifier(operation),)).fetchone()
        return None if row is None else dict(row)

    def by_job(self, job):
        row = self.db.execute("SELECT * FROM operations WHERE job_id=?", (job,)).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def aad(row):
        return canonical({k: row[k] for k in ("operation_id", "job_id", "input_digest", "request_digest", "session_tag", "expires")})

    def wire(self, row):
        try:
            blob = row["ciphertext"]
            return self.aes.decrypt(blob[:12], blob[12:], self.aad(row))
        except Exception:
            raise ApiError(409, "REQUEST_UNAVAILABLE") from None

    def revoked(self, tag):
        return self.db.execute("SELECT 1 FROM revoked_sessions WHERE session_tag=?", (tag,)).fetchone() is not None

    def require_session(self, tag):
        check(not self.revoked(tag), "SESSION_REVOKED", 401)

    def revoke(self, tag):
        # Local trusted administration only; not exposed as a public API endpoint.
        self.db.execute("INSERT OR IGNORE INTO revoked_sessions VALUES(?)", (tag,))

    def rate(self, tag, action, limit):
        bucket = int(self.clock()) // 60
        with self.transaction():
            self.db.execute("DELETE FROM rate_limits WHERE bucket<?", (bucket - 2,))
            self.db.execute("INSERT OR IGNORE INTO rate_limits VALUES(?,?,?,0)", (tag, action, bucket))
            row = self.db.execute("SELECT count FROM rate_limits WHERE session_tag=? AND action=? AND bucket=?", (tag, action, bucket)).fetchone()
            check(row[0] < limit, "RATE_LIMITED", 429)
            self.db.execute("UPDATE rate_limits SET count=count+1 WHERE session_tag=? AND action=? AND bucket=?", (tag, action, bucket))

    def prepare(self, operation, input_digest, tag, build):
        self.require_session(tag)
        existing = self.row(operation)
        if existing:
            check(existing["input_digest"] == input_digest, "OPERATION_CONFLICT", 409)
            return existing
        if self.max_active_operations is not None:
            self._expire_prepared()
        check(self.capacity()['available'], "INBOX_CAPACITY", 503)
        # MIME construction, signing and encryption can take seconds for large
        # attachments. Keep the writer lock for the admission checks and insert.
        verified, wire = build()
        row = {"operation_id": operation, "job_id": verified.job_id, "input_digest": input_digest,
               "request_digest": verified.request_digest, "session_tag": tag,
               "expires": verified.payload["expires_at"]}
        nonce = secrets.token_bytes(12)
        encrypted = nonce + self.aes.encrypt(nonce, wire, self.aad(row))
        with self.transaction():
            self.require_session(tag)
            existing = self.row(operation)
            if existing:
                check(existing["input_digest"] == input_digest, "OPERATION_CONFLICT", 409)
                return existing
            if self.max_active_operations is not None:
                self._expire_prepared()
            capacity = self.capacity()
            size = capacity['retained_bytes']
            check(capacity['available'], "INBOX_CAPACITY", 503)
            check(size + len(encrypted) <= self.max_bytes, "INBOX_CAPACITY", 503)
            self.db.execute("""INSERT INTO operations(operation_id,job_id,input_digest,request_digest,session_tag,
                expires,ciphertext,state,updated) VALUES(?,?,?,?,?,?,?,'PREPARED',?)""",
                (*[row[k] for k in ("operation_id", "job_id", "input_digest", "request_digest", "session_tag", "expires")],
                 encrypted, int(self.clock())))
            self.fault("prepare_before_commit")
        self.fault("prepare_after_commit")
        return self.row(operation)

    def _expire_prepared(self):
        # Keep terminal receipts for deduplication. Only abandoned requests
        # that never reached the worker can release their retained payload here.
        now = int(self.clock())
        self.db.execute("""UPDATE operations SET state='CANCELLED',disposition='expired',updated=?,ciphertext=X''
            WHERE (state='PREPARED' AND expires<=?)
               OR (state='CANCELLED' AND disposition='expired' AND LENGTH(ciphertext)>0)""", (now, now))

    def capacity(self):
        total, size = self.db.execute("SELECT COUNT(*),COALESCE(SUM(LENGTH(ciphertext)),0) FROM operations").fetchone()
        # Unknown/missing projections remain active. Only explicit terminal states free a slot.
        active = self.db.execute("""SELECT COUNT(*) FROM operations WHERE state NOT IN ('CANCELLED','REJECTED')
            AND NOT (state='INGESTED' AND COALESCE(worker_state,'') IN ('COMPLETED','FAILED'))
            AND NOT (state='PREPARED' AND expires<=?)""", (int(self.clock()),)).fetchone()[0]
        used = total if self.max_active_operations is None else active
        limit = self.max_operations if self.max_active_operations is None else self.max_active_operations
        return dict(active=active, retained=total, retained_bytes=size, limit=limit,
                    available=used < limit and size < self.max_bytes)

    def commit(self, operation, tag, request_digest, validate):
        with self.transaction():
            self.require_session(tag)
            row = self.row(operation)
            check(row is not None, "NOT_FOUND", 404)
            check(row["request_digest"] == request_digest, "DIGEST_CONFLICT", 409)
            # A different valid session may inspect/retry its owner's operation,
            # but cannot adopt a revoked originating session for transmission.
            self.require_session(row["session_tag"])
            check(row["state"] not in {"CANCELLED", "REJECTED"}, "OPERATION_CLOSED", 409)
            if row["state"] == "PREPARED":
                validate(self.wire(row))
                self.db.execute("UPDATE operations SET state='READY',updated=? WHERE operation_id=?", (int(self.clock()), operation))
                self.fault("commit_before_commit")
        self.fault("commit_after_commit")
        return self.row(operation)

    def cancel(self, operation, tag):
        with self.transaction():
            self.require_session(tag)
            row = self.row(operation)
            check(row is not None, "NOT_FOUND", 404)
            check(row["state"] in {"PREPARED", "READY", "CANCELLED"}, "TOO_LATE_TO_CANCEL", 409)
            self.db.execute("UPDATE operations SET state='CANCELLED',updated=? WHERE operation_id=?", (int(self.clock()), operation))
        return self.row(operation)

    def publish(self, store):
        # Delivery state is only a projection. Failure here never re-runs SMTP.
        with (nullcontext() if self.db.in_transaction else self.transaction()):
            for row in self.db.execute("SELECT job_id,operation_id FROM operations").fetchall():
                job = store.row(row[0])
                if job:
                    state,attempts=job['state'],job['smtp_attempts']
                    self.db.execute("""UPDATE operations SET worker_state=?,smtp_attempts=?,worker_updated=? WHERE job_id=?
                                    AND (worker_state IS NOT ? OR smtp_attempts IS NOT ?)""",
                                    (state,attempts,int(self.clock()),row[0],state,attempts))
                    if job["retry_generation"]:
                        self.db.execute("UPDATE delivery_retries SET observed=? WHERE operation_id=? AND observed<?",
                                        (job['retry_generation'],row[1],job['retry_generation']))


class SqliteInboxQueuePort:
    def __init__(self, inbox, worker_store, *, account_id="nas-queue", lease_seconds=30):
        check(inbox.folder != worker_store.folder, "SEPARATE_STORES_REQUIRED")
        check(1 <= lease_seconds <= 300, "LEASE_CONFIGURATION")
        self.inbox, self.worker_store = inbox, worker_store
        self.account_id, self.lease_seconds = account_id, lease_seconds

    def poll(self, *, operation=None):
        items = []
        with self.inbox.transaction():
            now = int(self.inbox.clock())
            rows = self.inbox.db.execute("""SELECT * FROM operations WHERE (state='READY'
                OR (state='LEASED' AND lease_until<=?)) AND (? IS NULL OR operation_id=?)
                ORDER BY rowid LIMIT 100""", (now,operation,operation)).fetchall()
            for item in rows:
                row, lease = dict(item), uuid.uuid4().hex
                self.inbox.db.execute("UPDATE operations SET state='LEASED',lease_id=?,lease_until=? WHERE operation_id=?",
                                      (lease, now + self.lease_seconds, row["operation_id"]))
                try:
                    wire = self.inbox.wire(row)
                except ApiError:
                    wire = b""  # Phase 2 rejects and acknowledges invalid data.
                items.append(QueueItem(row["operation_id"] + ":" + lease, wire))
        return items

    def acknowledge(self, source_id, disposition):
        check(disposition in {"accepted", "duplicate", "rejected"}, "RECEIPT_INVALID")
        try:
            operation, lease = source_id.split(":")
            identifier(operation)
            identifier(lease)
        except (ValueError, TypeError):
            raise ApiError(400, "RECEIPT_INVALID") from None
        with self.inbox.transaction():
            row = self.inbox.row(operation)
            check(row and row["state"] == "LEASED" and row["lease_id"] == lease, "STALE_LEASE", 409)
            if disposition != "rejected":
                job = self.worker_store.row(row["job_id"])
                check(job is not None and job["request_digest"] == row["request_digest"], "ENQUEUE_REQUIRED", 409)
                check(self.worker_store.load(row["job_id"]) == self.inbox.wire(row), "ENQUEUE_REQUIRED", 409)
            self.inbox.fault("ack_before_commit")
            self.inbox.db.execute("UPDATE operations SET state=?,disposition=?,lease_id=NULL,lease_until=NULL,updated=? WHERE operation_id=?",
                ("REJECTED" if disposition == "rejected" else "INGESTED", disposition, int(self.inbox.clock()), operation))
        self.inbox.fault("ack_after_commit")

    def authorize(self, verified):
        try:
            row = self.inbox.by_job(verified.job_id)
            if row is None or row["request_digest"] != verified.request_digest:
                return False
            if row["state"] == "LEASED":
                return None  # Durable enqueue exists, but acknowledgement is not confirmed yet.
            if row["state"] != "INGESTED":
                return False
            if self.inbox.db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_retired'").fetchone() and self.inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(row['operation_id'],)).fetchone():
                return False
            self.inbox.wire(row)  # Authenticate immutable session/job/digest association.
            return not self.inbox.revoked(row["session_tag"])
        except sqlite3.Error:
            return None  # Cannot check: pause before claiming, never send.
        except ApiError:
            return False
