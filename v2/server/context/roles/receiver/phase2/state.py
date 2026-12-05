"""Single-worker SQLite metadata and external encrypted request spool."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from phase2.request import Rejected


ROOT = Path(__file__).resolve().parents[1]
STATES = {"PENDING", "SENDING", "SMTP_ACCEPTED", "HISTORY_PENDING", "COMPLETED", "UNKNOWN", "FAILED"}
HISTORY_UNCONFIRMED = "HISTORY_SAVE_UNCONFIRMED"
HISTORY_WAIVED = "HISTORY_WAIVED"


def waive_history(db, job_id):
    """Record the owner's decision only after a missing, ambiguous Gmail write."""
    return db.execute("""UPDATE jobs SET state='COMPLETED',phase='',error=?
        WHERE job_id=? AND state='HISTORY_PENDING' AND error=?""",
        (HISTORY_WAIVED, job_id, HISTORY_UNCONFIRMED)).rowcount == 1


def external_directory(path):
    folder = Path(path).resolve()
    if folder.is_relative_to(ROOT):
        raise ValueError("Runtime data must be outside the project")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class Store:
    def __init__(self, folder, encryption_key):
        self.folder = external_directory(folder)
        if len(encryption_key) != 32:
            raise ValueError("AES-GCM requires a 32-byte key")
        self.aes = AESGCM(encryption_key)
        self.lock = None
        self.db = None
        try:
            self.lock = self._safe_file("worker.lock").open("a+b")
            self.lock.seek(0, 2)
            if self.lock.tell() == 0:
                self.lock.write(b"0")
                self.lock.flush()
            self.lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(self._safe_file("state.sqlite"), isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED','UNKNOWN','FAILED')),
                phase TEXT NOT NULL DEFAULT '', smtp_attempts INTEGER NOT NULL DEFAULT 0,
                history_attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '')""")
            if 'retry_generation' not in {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}:
                self.db.execute('ALTER TABLE jobs ADD COLUMN retry_generation INTEGER NOT NULL DEFAULT 0')
        except Exception:
            if self.db is not None:
                self.db.close()
            if self.lock is not None:
                self.lock.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.lock is not None:
            # Closing the descriptor releases the process lock, including on crash.
            self.lock.close()
            self.lock = None

    def __enter__(self):
        return self

    def history_connection(self):
        """A separate SQLite connection under this sender's held process lock."""
        if self.lock is None or self.db is None:
            raise RuntimeError('Owner store must remain open')
        store = Store.__new__(Store)
        store.folder, store.aes, store.lock = self.folder, self.aes, None
        store.db = sqlite3.connect(self._safe_file('state.sqlite'), isolation_level=None)
        store.db.row_factory = sqlite3.Row
        return store

    def __exit__(self, *exc):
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

    def row(self, job_id):
        result = self.db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return None if result is None else dict(result)

    def rows(self, states):
        return [dict(x) for x in self.db.execute("SELECT * FROM jobs ORDER BY rowid") if x["state"] in states]

    def _safe_file(self, name):
        path = self.folder / name
        if path.is_symlink() or path.is_junction() or path.resolve().parent != self.folder:
            raise ValueError("Runtime file must not redirect outside its directory")
        return path

    def _path(self, job_id):
        if uuid.UUID(job_id).hex != job_id:
            raise Rejected("JOB_ID")
        return self._safe_file(job_id + ".sealed")

    def enqueue(self, verified, wire):
        existing = self.row(verified.job_id)
        if existing:
            if existing["request_digest"] != verified.request_digest:
                raise Rejected("JOB_ID_COLLISION")
            return False
        path = self._path(verified.job_id)
        nonce = os.urandom(12)
        blob = nonce + self.aes.encrypt(nonce, wire, verified.job_id.encode("ascii"))
        # A crash before SQLite commit can leave an orphan. Identical authenticated
        # contents may be reused; a conflicting orphan is never overwritten.
        if path.exists():
            if self.load(verified.job_id) != wire:
                raise Rejected("ORPHAN_COLLISION")
        else:
            with path.open("xb") as output:
                output.write(blob)
                output.flush()
                os.fsync(output.fileno())
        with self.transaction():
            self.db.execute("INSERT INTO jobs(job_id,request_digest,state) VALUES(?,?,'PENDING')",
                            (verified.job_id, verified.request_digest))
        return True

    def load(self, job_id):
        try:
            blob = self._path(job_id).read_bytes()
            return self.aes.decrypt(blob[:12], blob[12:], job_id.encode("ascii"))
        except Exception:
            raise Rejected("SPOOL_INVALID") from None

    def transition(self, job_id, previous, state, *, phase="", error=""):
        if state not in STATES:
            raise ValueError("Unknown state")
        changed = self.db.execute("UPDATE jobs SET state=?,phase=?,error=? WHERE job_id=? AND state=?",
                                  (state, phase, error, job_id, previous)).rowcount
        if changed != 1:
            raise RuntimeError("State transition conflict")

    def claim(self, job_id):
        with self.transaction():
            self.transition(job_id, "PENDING", "SENDING", phase="PRE_DATA")
            self.db.execute("UPDATE jobs SET smtp_attempts=smtp_attempts+1 WHERE job_id=?", (job_id,))

    def mark_data(self, job_id):
        self.transition(job_id, "SENDING", "SENDING", phase="DATA_STARTED")

    def apply_retry(self, job_id, generation):
        # The generation and reset are one write. A restart cannot reapply
        # this intent after its SMTP attempt has already reached a terminal state.
        return self.db.execute("""UPDATE jobs SET state='PENDING',phase='',error='',retry_generation=?
            WHERE job_id=? AND retry_generation=? AND state IN ('FAILED','UNKNOWN')""",
            (generation,job_id,generation-1)).rowcount == 1

    def recover(self):
        # Never decide a stale sender was safe to retransmit based on its last phase.
        self.db.execute("UPDATE jobs SET state='UNKNOWN',error='RECOVERED_SENDING' WHERE state='SENDING'")

    def history_attempt(self, job_id):
        return self.db.execute("UPDATE jobs SET history_attempts=history_attempts+1 WHERE job_id=? AND state='HISTORY_PENDING'", (job_id,)).rowcount == 1

    def complete_history(self, job_id):
        # A readback already in flight can finish while the owner waives history.
        self.db.execute("UPDATE jobs SET state='COMPLETED',phase='',error='' WHERE job_id=? AND state='HISTORY_PENDING'", (job_id,))

    def history_error(self, job_id, code):
        self.db.execute("UPDATE jobs SET error=? WHERE job_id=? AND state='HISTORY_PENDING'", (code, job_id))
