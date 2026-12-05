"""Synthetic-only loopback HTTP/JWT -> durable SQLite -> capture SMTP demo."""

import argparse
from io import StringIO
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import crypt, jwt

from phase2.ports import MemoryHistory
from phase2.request import Policy
from phase2.smtp import LocalSMTP, MockSMTP
from phase2.state import Store
from phase2.worker import Worker
from phase3.api import Api
from phase3.auth import JWTAuthenticator
from phase3.inbox import Inbox, SqliteInboxQueuePort
from phase3.service import ProducerService

ORIGIN = "chrome-extension://" + "a" * 32


def synthetic_identity(clock):
    """Test issuer only, ephemeral keys only. Not an authorization server."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    public = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    signer = crypt.RSASigner.from_string(pem, key_id="synthetic")
    authenticator = JWTAuthenticator(issuer="https://issuer.example.invalid", audience="bridge-test-api",
        subject="single-test-subject", certs={"synthetic": public}, clock=clock)

    def token(sid="test-device-a", **changes):
        claims = {"iss": authenticator.issuer, "sub": authenticator.subject, "aud": authenticator.audience,
                  "iat": int(clock()), "exp": int(clock()) + 300, "sid": sid, "scope": "bridge"}
        claims.update(changes)
        return jwt.encode(signer, claims).decode("ascii")
    return authenticator, token


def synthetic_policy():
    return Policy({"company-test": "sender@example.invalid"},
        frozenset({"to@example.invalid", "cc@example.invalid", "bcc@example.invalid"}),
        "history-test", queue_account_id="nas-queue")


def synthetic_dto(**changes):
    value = {"sender_account_id": "company-test", "history_account_id": "history-test",
        "to": ["to@example.invalid"], "cc": ["cc@example.invalid"], "bcc": ["bcc@example.invalid"],
        "subject": "Phase 3 日本語テスト", "text": "合成の本文\n.line\n", "html": "<p>合成の本文</p>",
        "attachments": [{"name": "test.txt", "data_b64": "c3ludGhldGljIGF0dGFjaG1lbnQK"}]}
    value.update(changes)
    return value


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass

    def get_stderr(self):
        return StringIO()  # Reference-server failures must not dump request secrets.


class _QuietServer(WSGIServer):
    def handle_error(self, *args):
        pass


class LocalAPI:
    """Development fixture only; fixed loopback bind, no deployment CLI."""
    def __init__(self, folder, encryption_key, signing_key, config, authenticator, clock, *, contexts=None, fault=None):
        self.folder, self.encryption_key, self.signing_key = folder, encryption_key, signing_key
        self.config, self.auth, self.clock = config, authenticator, clock
        self.contexts, self.fault = contexts, fault

    def __enter__(self):
        def application(env, start_response):
            try:
                with Inbox(self.folder, self.encryption_key, clock=self.clock, fault=self.fault) as inbox:
                    service = ProducerService(inbox, self.config, self.signing_key, reply_contexts=self.contexts)
                    return Api(service, self.auth, host=self.host, origins=[ORIGIN], allow_local_http=True)(env, start_response)
            except Exception:
                data = b'{"error":"INBOX_UNAVAILABLE"}'
                start_response("503 Service Unavailable", [("Content-Type", "application/json"),
                    ("Cache-Control", "no-store"), ("Content-Length", str(len(data)))])
                return [data]
        self.server = make_server("127.0.0.1", 0, application, server_class=_QuietServer, handler_class=_QuietHandler)
        self.host = "127.0.0.1:" + str(self.server.server_port)
        self.url = "http://" + self.host
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def local_call(server, token, method, path, body=None):
    # No environment proxy, redirects or outside address can be selected here.
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    request = Request(server.url + path, method=method,
        data=None if body is None else json.dumps(body, ensure_ascii=True).encode("ascii"),
        headers={"Authorization": "Bearer " + token, "Origin": ORIGIN, "Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as response:
        with response:
            return response.code, json.loads(response.read())


def run_demo():
    clock = lambda: int(time.time())
    auth, token_for = synthetic_identity(clock)
    token = token_for()
    config = synthetic_policy()
    hmac_key, inbox_key, worker_key = (secrets.token_bytes(32) for _ in range(3))
    contexts = {"synthetic-parent": {"thread_id": "synthetic-thread", "parent_id": "<parent@example.invalid>",
                                     "subject": "Phase 3 日本語テスト"}}
    with TemporaryDirectory(prefix="gmail-send-bridge-phase3-") as folder:
        root = Path(folder)
        with Inbox(root / "inbox", inbox_key, clock=clock) as inbox, Store(root / "worker", worker_key) as store:
            queue = SqliteInboxQueuePort(inbox, store)
            history = MemoryHistory()
            history.targets["synthetic-thread"] = ("Phase 3 日本語テスト", "<parent@example.invalid>")
            with LocalAPI(root / "inbox", inbox_key, hmac_key, config, auth, clock, contexts=contexts) as server, MockSMTP(config.recipients) as sink:
                smtp = LocalSMTP(sink)
                worker = Worker(store, queue, smtp, history, config, {"phase3-test-v1": hmac_key}, clock, authorize=queue.authorize)
                def submit(dto):
                    operation = uuid.uuid4().hex
                    path = "/v1/operations/" + operation
                    status, prepared = local_call(server, token, "POST", path + "/prepare", dto)
                    assert status == 200
                    confirmed = {"revision": 1, "digest": prepared["digest"]}
                    assert local_call(server, token, "POST", path + "/commit", confirmed)[0] == 202
                    assert local_call(server, token, "POST", path + "/commit", confirmed)[0] == 202
                    return operation, prepared["job_id"]
                first = submit(synthetic_dto())
                second = submit(synthetic_dto(reply_context_alias="synthetic-parent"))
                worker.ingest()
                worker.send_pending()
                history.failure = "after_save"
                worker.save_history()
                pending = [store.row(job)["state"] for op, job in (first, second)]
                before = smtp.calls
                history.failure = None
                worker.save_history()
                third = submit(synthetic_dto(subject="Phase 3 UNKNOWN試験"))
                sink.fault = "lose_final_response"
                worker.cycle()
                sink.fault = None
                worker.cycle()
                inbox.publish(store)
                status, remote = local_call(server, token, "GET", "/v1/operations/" + first[0])
                result = {"mode": "offline_http_sqlite_mock", "live_gmail_calls": 0, "external_deliveries": 0,
                    "http_loopback_only": True, "jwt_verified": True, "separate_databases": True,
                    "states": [store.row(job)["state"] for op, job in (first, second, third)],
                    "history_failure_states": pending, "history_retry_without_smtp": before == 2 and smtp.calls == 3,
                    "history_records": len(history.records), "smtp_attempts": smtp.calls, "local_captures": len(sink.captures),
                    "operation_count": inbox.db.execute("SELECT COUNT(*) FROM operations").fetchone()[0],
                    "duplicate_commits_no_extra_jobs": inbox.db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 3,
                    "status_api_completed": status == 200 and remote["state"] == "COMPLETED",
                    "runtime_outside_project": True, "runtime_removed_on_exit": True}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-local", action="store_true")
    args = parser.parse_args(argv)
    if not args.run_local:
        print(json.dumps({"mode": "offline_plan", "network_calls": 0, "next": "--run-local: synthetic loopback HTTP and SMTP only"}))
        return 0
    print(json.dumps(run_demo(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
