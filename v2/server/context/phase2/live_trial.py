"""Explicitly approved five-message Gmail trial; loopback SMTP only."""

import argparse
import base64
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import secrets
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from phase2.authorize import validate_config, validate_private_dir
from phase2.gmail_journal import GmailJournal
from phase2.gmail_ports import HISTORY_LABEL, QUEUE_LABEL, GmailHistory, _MailboxPort, _encoded, make_gmail_ports
from phase2.gmail_transport import GmailBinding, GmailError
from phase2.history_content import content_fingerprint
from phase2.ports import HistoryFailure, QueueItem
from phase2.queue_mime import decode_queue_mime
from phase2.request import Policy, canonical, digest, make_payload, sign
from phase2.smtp import LocalSMTP, MockSMTP
from phase2.state import ROOT, Store
from phase2.worker import Worker

FIXTURE_LABEL = "Send Bridge/Phase 2 Fixtures"


def require(condition, code):
    if not condition:
        raise ValueError(code)


class TrialClient:
    """Persistent POST cap and read scope limited to this run's synthetic IDs."""

    def __init__(self, client, store, message_ids, queue_ids=(), *, drop_history_id=None):
        self.inner, self.store = client, store
        self.role, self.account_id, self.mailbox = client.role, client.account_id, client.mailbox
        self.message_ids, self.queue_ids = set(message_ids), tuple(queue_ids)
        self.drop_history_id = drop_history_id
        self.hide_query = False
        store.db.execute("""CREATE TABLE IF NOT EXISTS trial_posts (
            role TEXT NOT NULL, opkey TEXT NOT NULL, kind TEXT NOT NULL,
            state TEXT NOT NULL, remote_id TEXT, PRIMARY KEY(role,opkey))""")

    def request(self, method, path, *, params=None, body=None):
        params = dict(params or {})
        if method == "GET" and path == "messages":
            query = params.get("q")
            if query:
                require(query in {"rfc822msgid:" + mid for mid in self.message_ids}, "TRIAL_QUERY_SCOPE")
                if self.hide_query and query == "rfc822msgid:" + str(self.drop_history_id):
                    return {"messages": []}  # Intentional one-stage search delay.
            else:
                require(self.role == "queue" and params.get("labelIds") and self.queue_ids, "TRIAL_SCAN_SCOPE")
                params["q"] = " OR ".join("rfc822msgid:" + mid for mid in self.queue_ids)
        if method == "GET" and path.startswith("messages/"):
            known = self.store.db.execute("SELECT 1 FROM trial_posts WHERE role=? AND remote_id=?",
                                          (self.role, path.split("/")[1])).fetchone()
            require(known is not None, "TRIAL_RAW_SCOPE")
        if method == "GET" and path.startswith("threads/"):
            row = self.store.db.execute("SELECT value FROM trial_metadata WHERE name='parent_thread'").fetchone()
            require(row is not None and path == "threads/" + row[0], "TRIAL_THREAD_SCOPE")
        if method != "POST":
            return self.inner.request(method, path, params=params)
        require(path in {"messages", "labels"} and not params, "TRIAL_POST_ROUTE")
        if path == "messages":
            raw = base64.urlsafe_b64decode(body["raw"])
            mid = str(BytesParser(policy=policy.default).parsebytes(raw)["Message-ID"])
            require(mid in self.message_ids, "TRIAL_MESSAGE_SCOPE")
            opkey = mid
        else:
            name = body.get("name")
            allowed = {QUEUE_LABEL} if self.role == "queue" else {HISTORY_LABEL, FIXTURE_LABEL}
            require(name in allowed, "TRIAL_LABEL_SCOPE")
            opkey = name
        with self.store.transaction():
            total = self.store.db.execute("SELECT COUNT(*) FROM trial_posts WHERE kind=?", (path,)).fetchone()[0]
            require(total < (5 if path == "messages" else 3), "TRIAL_POST_BUDGET")
            exists = self.store.db.execute("SELECT 1 FROM trial_posts WHERE role=? AND opkey=?", (self.role, opkey)).fetchone()
            require(exists is None, "TRIAL_REPEAT_POST_BLOCKED")
            self.store.db.execute("INSERT INTO trial_posts VALUES(?,?,?,'INTENT',NULL)", (self.role, opkey, path))
        # A recorded intent counts against the cap even if the process dies here.
        result = self.inner.request(method, path, body=body)
        self.store.db.execute("UPDATE trial_posts SET state='RECEIVED',remote_id=? WHERE role=? AND opkey=?",
                              (result.get("id"), self.role, opkey))
        if path == "messages" and opkey == self.drop_history_id:
            self.hide_query = True
            raise GmailError("SYNTHETIC_LOST_POST_RESPONSE", uncertain=True)
        return result


class FixturePort(_MailboxPort):
    kind = "fixture"

    def save(self, job, raw):
        self.journal.reserve(self.account_id, self.kind, job, content_fingerprint(raw), canonical([FIXTURE_LABEL]).decode())
        label = self._label_id(FIXTURE_LABEL, create=True)
        candidate = self._candidate(job, f"<{job}@phase2.example.invalid>")
        if candidate is None:
            candidate = self._post_once(job, {"raw": _encoded(raw), "labelIds": [label]})
        got, stored = candidate
        require(content_fingerprint(raw) == content_fingerprint(stored) and label in got["labelIds"], "FIXTURE_READBACK")
        self.journal.mark(self.account_id, self.kind, job, "VERIFIED", got["id"])
        return got["threadId"]


def sealed_save(path, data, key):
    nonce = secrets.token_bytes(12)
    with path.open("xb") as output:
        output.write(nonce + AESGCM(key).encrypt(nonce, data, path.name.encode("ascii")))


def load_binding(private, role):
    folder = validate_private_dir(private / role, role)
    config = json.loads((folder / "oauth-client.json").read_text(encoding="utf-8"))
    binding = json.loads((folder / "oauth-binding.json").read_text(encoding="utf-8"))
    mailbox = validate_config(config, binding, role)
    return GmailBinding(role + "-test", role, mailbox, folder / "access-token.txt")


class ReplayQueue:
    """Replay raw requests fetched from Gmail, without creating extra messages."""
    def __init__(self, queue, items):
        self.queue, self.items = queue, items
        self.account_id, self.mailbox = queue.account_id, queue.mailbox

    def poll(self):
        return self.items

    def acknowledge(self, source_id, disposition):
        self.queue.acknowledge(source_id, disposition)


def execute(private):
    private = Path(private).resolve(strict=True)
    require(not private.is_relative_to(ROOT), "PRIVATE_OUTSIDE_PROJECT")
    queue_binding, history_binding = load_binding(private, "queue"), load_binding(private, "history")
    require(queue_binding.mailbox.casefold() != history_binding.mailbox.casefold(), "DISTINCT_ACCOUNTS")
    runtime = private / "runtime" / "five-message-trial"
    # Never start another five-message batch implicitly after a stopped run.
    runtime.mkdir(parents=True, exist_ok=False)
    signing_key, spool_key = secrets.token_bytes(32), secrets.token_bytes(32)
    for name, value in (("signing.key", signing_key), ("spool.key", spool_key)):
        with (runtime / name).open("xb") as output:
            output.write(value)
    now = int(time.time())
    parent_job, new_job, reply_job = (uuid.uuid4().hex for _ in range(3))
    parent_mid = f"<{parent_job}@phase2.example.invalid>"
    new_mid, reply_mid = (f"<{job}@phase2.example.invalid>" for job in (new_job, reply_job))
    queue_mids = [f"<{job}.queue@phase2.example.invalid>" for job in (new_job, reply_job)]
    manifest = {"run_id": uuid.uuid4().hex, "created_at": now,
                "parent_job": parent_job, "new_job": new_job, "reply_job": reply_job}
    (runtime / "manifest.json").write_bytes(canonical(manifest))
    report = {"mode": "live_gmail_local_mock", "status": "STARTED", "stage": "preflight",
              "external_smtp_deliveries": 0, "gmail_message_cap": 5, "sent_option": False}
    report_path = runtime / "observations.json"
    store = None
    try:
        store = Store(runtime, spool_key)
        store.db.execute("CREATE TABLE trial_metadata(name TEXT PRIMARY KEY,value TEXT NOT NULL)")
        recipients = frozenset({"to@example.invalid", "cc@example.invalid", "bcc@example.invalid"})
        config = Policy({"company-test": "sender@example.invalid"}, recipients, "history-test")
        keys = {"test-v1": signing_key}
        clock = lambda: int(time.time())
        queue, history = make_gmail_ports(queue_binding, history_binding, store, config, keys, clock,
                                           allow_network=True, allow_writes=True)
        queue.client = TrialClient(queue.client, store, queue_mids, queue_mids)
        history.client = TrialClient(history.client, store, [parent_mid, new_mid, reply_mid], drop_history_id=reply_mid)
        # Verify both tokens before any writes. No mailbox-content list here.
        queue.client.request("GET", "profile")
        history.client.request("GET", "profile")
        report["identities_verified"] = True
        report["stage"] = "fixture"
        subject = "Phase 2 日本語通し試験 " + manifest["run_id"][:10]
        parent = make_payload(now=now, job_id=parent_job, sender="parent@example.invalid",
                              to=("sender@example.invalid",), subject=subject, lifetime=3600)
        raw_parent = base64.b64decode(parent["mime_b64"])
        sealed_save(runtime / "parent.sealed", raw_parent, spool_key)
        fixture = FixturePort(history.client, history.journal, "history")
        thread = fixture.save(parent_job, raw_parent)
        store.db.execute("INSERT INTO trial_metadata VALUES('parent_thread',?)", (thread,))
        report["fixture_content_label_verified"] = True
        payloads = [make_payload(now=now, job_id=new_job, subject=subject + " 新規", lifetime=3600,
                                 cc=("cc@example.invalid",), bcc=("bcc@example.invalid",)),
                    make_payload(now=now, job_id=reply_job, subject=subject, lifetime=3600,
                                 cc=("cc@example.invalid",), bcc=("bcc@example.invalid",),
                                 thread_id=thread, parent_id=parent_mid)]
        wires = [sign(p, signing_key) for p in payloads]
        for name, wire in zip(("new-request.sealed", "reply-request.sealed"), wires):
            sealed_save(runtime / name, wire, spool_key)
        report["stage"] = "queue_insert"
        source_ids = [queue.put(wire) for wire in wires]
        report["queue_content_label_verified"] = True
        with MockSMTP(recipients) as sink:
            smtp = LocalSMTP(sink)
            report["smtp_host_loopback"] = sink.server.server_address[0] == "127.0.0.1"
            worker = Worker(store, queue, smtp, history, config, keys, clock)
            report["stage"] = "ingest_and_smtp"
            ingest = worker.ingest()
            require(ingest == {"accepted": 2, "duplicate": 0, "rejected": 0}, "INGEST_EXPECTED_TWO")
            worker.send_pending()
            require(smtp.calls == 2 and len(sink.captures) == 2, "SMTP_EXPECTED_TWO")
            expected_recipients = {"to@example.invalid", "cc@example.invalid", "bcc@example.invalid"}
            payload_by_job = {p["job_id"]: p for p in payloads}
            for capture in sink.captures:
                captured_message = BytesParser(policy=policy.default).parsebytes(capture.raw)
                payload = payload_by_job[str(captured_message["X-Send-Bridge-Job"])]
                expected_raw = base64.b64decode(payload["mime_b64"])
                require(capture.sender == "sender@example.invalid" and set(capture.recipients) == expected_recipients,
                        "SMTP_ENVELOPE_MISMATCH")
                require(content_fingerprint(capture.raw) == content_fingerprint(expected_raw), "SMTP_MIME_MISMATCH")
                require(not BytesParser(policy=policy.default).parsebytes(capture.raw).get_all("Bcc"), "SMTP_BCC_DISCLOSURE")
            report["smtp_envelope_mime_japanese_html_attachment_reply_headers_verified"] = True
            report["bcc_envelope_only"] = True
            report["stage"] = "history_response_loss"
            worker.save_history()
            require(store.row(new_job)["state"] == "COMPLETED", "NEW_HISTORY_INCOMPLETE")
            require(store.row(reply_job)["state"] == "HISTORY_PENDING", "LOST_RESPONSE_NOT_HELD")
            require(history.journal.get("history-test", "history", reply_job)["state"] == "HOLD", "SAVE_NOT_HOLD")
            report["history_lost_response_held"] = True
            # Empty query is an injected search-index delay, not an actual Gmail observation.
            worker.save_history()
            require(store.row(reply_job)["state"] == "HISTORY_PENDING" and smtp.calls == 2, "EMPTY_SEARCH_NOT_HELD")
            report["injected_empty_search_held_without_reinsert"] = True
            report["stage"] = "restart_reconcile"
            store.close()
            store = Store(runtime, spool_key)
            queue, history = make_gmail_ports(queue_binding, history_binding, store, config, keys, clock,
                                               allow_network=True, allow_writes=True)
            queue.client = TrialClient(queue.client, store, queue_mids, queue_mids)
            history.client = TrialClient(history.client, store, [parent_mid, new_mid, reply_mid])
            worker = Worker(store, queue, smtp, history, config, keys, clock)
            require(worker.ingest() == {"accepted": 0, "duplicate": 0, "rejected": 0}, "RECEIPTS_NOT_DURABLE")
            for attempt in range(4):
                worker.save_history()
                if store.row(reply_job)["state"] == "COMPLETED":
                    break
                if attempt < 3:
                    time.sleep(2)
            require(store.row(reply_job)["state"] == "COMPLETED", "REAL_SEARCH_RECONCILIATION_PENDING")
            report["restarted_history_reconciled"] = True
            report["stage"] = "duplicate_fetch"
            require([queue.put(w) for w in wires] == source_ids, "QUEUE_DUPLICATE_CHANGED")
            fetched = [QueueItem(mid, decode_queue_mime(queue._message(mid)[1])) for mid in source_ids]
            replay = Worker(store, ReplayQueue(queue, fetched), smtp, history, config, keys, clock)
            require(replay.cycle() == {"accepted": 0, "duplicate": 2, "rejected": 0}, "DUPLICATE_NOT_REJECTED")
            require(smtp.calls == 2 and len(sink.captures) == 2, "SMTP_DUPLICATED")
            records = [history.find(p["job_id"]) for p in payloads]
            require(all(content_fingerprint(r.raw) == content_fingerprint(base64.b64decode(p["mime_b64"]))
                        and HISTORY_LABEL in r.labels for r, p in zip(records, payloads)), "HISTORY_FINAL_CONTENT_LABEL")
            require(records[1].thread_id == thread, "REPLY_THREAD_MISMATCH")
            # Verify real Gmail threadIds using direct raw readback of our own IDs.
            parent_id = history.journal.get("history-test", "fixture", parent_job)["remote_id"]
            reply_id = history.journal.get("history-test", "history", reply_job)["remote_id"]
            require(history._message(parent_id)[0]["threadId"] == history._message(reply_id)[0]["threadId"], "REPLY_THREAD_FINAL")
            rows = [store.row(p["job_id"]) for p in payloads]
            require(all(r["state"] == "COMPLETED" and r["smtp_attempts"] == 1 for r in rows), "FINAL_STATE")
            report.update({"status": "PASSED", "stage": "complete", "states": [r["state"] for r in rows],
                "smtp_attempts": smtp.calls, "local_captures": len(sink.captures),
                "smtp_attempts_per_job": [r["smtp_attempts"] for r in rows],
                "history_content_label_verified": True, "reply_thread_verified": True,
                "duplicate_retrieval_blocked": True, "queue_duplicate_put_no_new_insert": True,
                "history_retry_without_smtp": True, "history_retry_without_reinsert": True})
    except Exception:
        # Never log exception text, raw responses, addresses, tokens or MIME.
        report["status"] = "STOPPED_REVIEW_REQUIRED"
    finally:
        if store is not None and store.db is not None:
            report["gmail_message_post_intents"] = store.db.execute("SELECT COUNT(*) FROM trial_posts WHERE kind='messages'").fetchone()[0]
            report["gmail_label_post_intents"] = store.db.execute("SELECT COUNT(*) FROM trial_posts WHERE kind='labels'").fetchone()[0]
            report["gmail_message_responses_received"] = store.db.execute("SELECT COUNT(*) FROM trial_posts WHERE kind='messages' AND state='RECEIVED'").fetchone()[0]
            report["job_states"] = [r["state"] for r in store.rows({"PENDING","SENDING","SMTP_ACCEPTED","HISTORY_PENDING","COMPLETED","UNKNOWN","FAILED"})]
            store.close()
        report_path.write_bytes(canonical(report))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-approved-five", action="store_true")
    parser.add_argument("--private-root", type=Path)
    args = parser.parse_args(argv)
    if not args.execute_approved_five:
        print(json.dumps({"mode": "offline_plan", "network_calls": 0, "gmail_message_cap": 5,
                          "smtp": "127.0.0.1 capture-only", "writes_require_user_approval": True}))
        return 0
    if args.private_root is None:
        parser.error("--private-root is required")
    try:
        result = execute(args.private_root)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "PASSED" else 1
    except Exception:
        print("TRIAL_NOT_STARTED; inspect external setup; no automatic retry")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
