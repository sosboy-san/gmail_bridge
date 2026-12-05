"""Durable write intent: once a POST may have started, never repeat on absence."""

from phase2.ports import HistoryConflict
from phase2.request import digest


class GmailJournal:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS gmail_bindings (
                account_id TEXT PRIMARY KEY, mailbox_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS gmail_operations (
                account_id TEXT NOT NULL, kind TEXT NOT NULL, job_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL, required_labels TEXT NOT NULL,
                state TEXT NOT NULL, remote_id TEXT,
                PRIMARY KEY(account_id,kind,job_id));
            CREATE TABLE IF NOT EXISTS gmail_queue_receipts (
                account_id TEXT NOT NULL, source_id TEXT NOT NULL, disposition TEXT NOT NULL,
                PRIMARY KEY(account_id,source_id));
        """)

    def bind(self, account_id, mailbox):
        value = digest(mailbox.casefold().encode("ascii"))
        row = self.db.execute("SELECT mailbox_hash FROM gmail_bindings WHERE account_id=?", (account_id,)).fetchone()
        if row is not None and row[0] != value:
            raise ValueError("Persistent Gmail account binding cannot be changed")
        self.db.execute("INSERT OR IGNORE INTO gmail_bindings VALUES(?,?)", (account_id, value))

    def get(self, account, kind, job):
        row = self.db.execute("SELECT * FROM gmail_operations WHERE account_id=? AND kind=? AND job_id=?",
                              (account, kind, job)).fetchone()
        return None if row is None else dict(row)

    def reserve(self, account, kind, job, fingerprint, labels):
        self.db.execute("INSERT OR IGNORE INTO gmail_operations VALUES(?,?,?,?,?,'PREPARED',NULL)",
                        (account, kind, job, fingerprint, labels))
        row = self.get(account, kind, job)
        if row["fingerprint"] != fingerprint or row["required_labels"] != labels:
            raise HistoryConflict("REMOTE_JOB_COLLISION")
        return row

    def mark(self, account, kind, job, state, remote_id=None):
        self.db.execute("UPDATE gmail_operations SET state=?,remote_id=COALESCE(?,remote_id) WHERE account_id=? AND kind=? AND job_id=?",
                        (state, remote_id, account, kind, job))

    def acknowledged(self, account, source):
        return self.db.execute("SELECT 1 FROM gmail_queue_receipts WHERE account_id=? AND source_id=?", (account, source)).fetchone() is not None

    def acknowledge(self, account, source, disposition):
        if disposition not in {"accepted", "duplicate", "rejected"}:
            raise ValueError("Invalid queue disposition")
        self.db.execute("INSERT OR IGNORE INTO gmail_queue_receipts VALUES(?,?,?)", (account, source, disposition))
