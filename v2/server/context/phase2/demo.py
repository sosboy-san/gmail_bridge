"""Synthetic offline demo: memory queue/history and loopback-only capture SMTP."""

import argparse
import json
import secrets
from tempfile import TemporaryDirectory
import time

from phase2.ports import MemoryHistory, MemoryQueue
from phase2.request import Policy, make_payload, sign
from phase2.smtp import LocalSMTP, MockSMTP
from phase2.state import Store
from phase2.worker import Worker


def run_demo():
    key, encryption_key = secrets.token_bytes(32), secrets.token_bytes(32)
    recipients = frozenset({"to@example.invalid", "cc@example.invalid", "bcc@example.invalid"})
    config = Policy({"company-test": "sender@example.invalid"}, recipients, "history-test")
    queue, history = MemoryQueue(), MemoryHistory()
    now = int(time.time())
    payload = make_payload(now=now, cc=("cc@example.invalid",), bcc=("bcc@example.invalid",),
                           thread_id="synthetic-thread", parent_id="<parent@example.invalid>")
    history.targets["synthetic-thread"] = ("Phase 2 日本語テスト", "<parent@example.invalid>")
    wire = sign(payload, key)
    # Runtime files and encryption keys never enter the repository.
    with TemporaryDirectory(prefix="gmail-send-bridge-phase2-") as folder:
        with Store(folder, encryption_key) as store, MockSMTP(recipients) as sink:
            smtp = LocalSMTP(sink)
            worker = Worker(store, queue, smtp, history, config, {"test-v1": key}, lambda: now)
            queue.put(wire)
            worker.cycle()
            queue.put(wire)
            duplicate = worker.cycle()
            second = make_payload(now=now)
            queue.put(sign(second, key))
            history.failure = "before_save"
            worker.cycle()
            pending = store.row(second["job_id"])["state"]
            attempts_before_retry = smtp.calls
            history.failure = None
            worker.save_history()
            no_smtp_on_retry = smtp.calls == attempts_before_retry
            third = make_payload(now=now)
            queue.put(sign(third, key))
            sink.fault = "lose_final_response"
            worker.cycle()
            sink.fault = None
            worker.cycle()
            states = [store.row(p["job_id"])["state"] for p in (payload, second, third)]
            return {"mode": "offline_local_mock", "live_gmail_calls": 0, "external_deliveries": 0,
                    "states": states, "smtp_attempts": smtp.calls,
                    "local_captures": len(sink.captures), "history_records": len(history.records),
                    "duplicate_rejected_from_execution": duplicate["duplicate"] == 1,
                    "history_failure_state": pending, "history_retry_without_smtp": no_smtp_on_retry,
                    "runtime_outside_project": True, "runtime_removed_on_exit": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-local", action="store_true", help="Run local synthetic capture-only SMTP demo")
    args = parser.parse_args(argv)
    if not args.run_local:
        print(json.dumps({"mode": "offline_plan", "network_calls": 0,
                          "next": "--run-local starts only a 127.0.0.1 mock SMTP sink"}, indent=2))
        return 0
    print(json.dumps(run_demo(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
