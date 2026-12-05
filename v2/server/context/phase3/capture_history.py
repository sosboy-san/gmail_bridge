"""Durable encrypted local history for capture-only deployment tests; no network."""

import base64
import secrets
import sqlite3

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from phase2.ports import MemoryHistory, HistoryRecord, HistoryFailure, HistoryConflict
from phase2.history_content import same_history_message
from phase2.request import canonical
from phase2.state import external_directory
from phase3.inbox import identifier
from phase3.oidc import strict_json


class CaptureHistory(MemoryHistory):
    def __init__(self, folder, key, account_id):
        super().__init__(account_id)
        path = external_directory(folder) / "history.sqlite"
        if path.is_symlink() or path.is_junction():
            raise ValueError("Unsafe history path")
        self.aes = AESGCM(key)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS history(job_id TEXT PRIMARY KEY, ciphertext BLOB NOT NULL)")

    def find(self, job_id):
        try:
            identifier(job_id)
            row = self.db.execute("SELECT ciphertext FROM history WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                return None
            value = strict_json(self.aes.decrypt(row[0][:12], row[0][12:], ("capture-history-v1:" + job_id).encode()))
            return HistoryRecord(job_id, base64.b64decode(value["raw"], validate=True), value["thread_id"], tuple(value["labels"]))
        except Exception:
            raise HistoryFailure("CAPTURE_HISTORY_UNAVAILABLE") from None

    def insert(self, record):
        try:
            identifier(record.job_id)
            previous = self.find(record.job_id)
            if previous is not None:
                if not same_history_message(previous, record):
                    raise HistoryConflict("CAPTURE_HISTORY_CONFLICT")
                return
            nonce = secrets.token_bytes(12)
            data = canonical({"raw": base64.b64encode(record.raw).decode(),
                              "thread_id": record.thread_id, "labels": record.labels})
            blob = nonce + self.aes.encrypt(nonce, data, ("capture-history-v1:" + record.job_id).encode())
            self.db.execute("INSERT INTO history VALUES(?,?)", (record.job_id, blob))
        except HistoryConflict:
            raise
        except Exception:
            raise HistoryFailure("CAPTURE_HISTORY_UNAVAILABLE") from None

    def close(self):
        self.db.close()
