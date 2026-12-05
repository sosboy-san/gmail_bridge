"""Loopback-only dashboard fixture. Ephemeral synthetic identity; never real OAuth."""

import argparse
import json
import secrets
from tempfile import TemporaryDirectory
import threading
import time
from pathlib import Path
import uuid

from phase2.ports import MemoryHistory
from phase2.smtp import LocalSMTP, MockSMTP
from phase2.state import Store
from phase2.worker import Worker
from phase3.admin import AdminSettings, serve_asset
from phase3.api import Api
from phase3.demo import synthetic_identity, synthetic_policy, synthetic_dto
from phase3.inbox import Inbox, SqliteInboxQueuePort
from phase3.runtime import run_server, reply
from phase3.service import ProducerService
from phase3.modes import engine_selection


class Preview:
    def __init__(self, folder):
        self.root = Path(folder)
        self.clock = time.time
        self.hmac, self.key, self.worker_key = (secrets.token_bytes(32) for _ in range(3))
        self.auth, self.token = synthetic_identity(self.clock)
        self.policy = synthetic_policy()
        self.seed()
        from waitress import create_server
        self.server = create_server(self.application, host="127.0.0.1", port=0, threads=2,
                                    expose_tracebacks=False, max_request_body_size=2*1024*1024,
                                    inbuf_overflow=4*1024*1024, outbuf_overflow=4*1024*1024)
        self.host = "127.0.0.1:" + str(self.server.effective_port)
        self.url = "http://" + self.host

    def seed(self):
        with Inbox(self.root/"inbox", self.key, clock=self.clock) as inbox, Store(self.root/"worker", self.worker_key) as store, MockSMTP(self.policy.recipients) as sink:
            queue = SqliteInboxQueuePort(inbox, store)
            history = MemoryHistory()
            service = ProducerService(inbox, self.policy, self.hmac)
            worker = Worker(store, queue, LocalSMTP(sink), history, self.policy, service.keys, self.clock, authorize=queue.authorize)
            principal = self.auth.authenticate(self.token())
            for fault in (None, "lose_final_response"):
                operation = uuid.uuid4().hex
                prepared = service.prepare(operation, principal, synthetic_dto())
                service.commit(operation, principal, {"revision": 1, "digest": prepared["digest"]})
                sink.fault = fault
                worker.cycle()
            inbox.publish(store)

    def application(self, env, start_response):
        if env.get("REMOTE_ADDR") != "127.0.0.1" or env.get("HTTP_HOST") != self.host:
            return reply(start_response, "403 Forbidden", "LOOPBACK_ONLY")
        # Top-level navigation from another site may fetch the public shell only.
        asset = serve_asset(env, start_response, preview=True)
        if asset is not None:
            return asset
        if env.get("HTTP_ORIGIN") not in {None, self.url}:
            return reply(start_response, "403 Forbidden", "ORIGIN_REJECTED")
        if env.get("HTTP_SEC_FETCH_SITE") not in {None, "same-origin", "none"}:
            return reply(start_response, "403 Forbidden", "ORIGIN_REJECTED")
        if env.get("PATH_INFO") == "/__offline/session" and env.get("REQUEST_METHOD") == "GET" and not env.get("QUERY_STRING"):
            data = json.dumps({"access_token": self.token()}).encode()
            start_response("200 OK", [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                                       ("Content-Length", str(len(data)))])
            return [data]
        with Inbox(self.root/"inbox", self.key, clock=self.clock) as inbox:
            admin = AdminSettings(inbox, self.policy)
            service = ProducerService(inbox, self.policy, self.hmac,
                can_submit=lambda: engine_selection(admin.current()["operating_mode"])["send"])
            return Api(service, self.auth, host=self.host, origins=[self.url], allow_local_http=True,
                       admin=admin)(env, start_response)

    def close(self):
        from waitress import wasyncore
        self.server.task_dispatcher.shutdown(timeout=5)
        wasyncore.close_all(map=self.server._map)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Synthetic dashboard preview; localhost only")
    parser.add_argument("--run-local", action="store_true")
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args(argv)
    if not args.run_local:
        print('{"mode":"offline-preview","started":false}')
        return
    if not 1 <= args.seconds <= 1800:
        parser.error("seconds must be 1..1800")
    with TemporaryDirectory(prefix="bridge-admin-preview-") as folder:
        preview = Preview(folder)
        stop = threading.Event()
        timer = threading.Timer(args.seconds, stop.set)
        timer.daemon = True
        timer.start()
        print(json.dumps({"url": preview.url + "/admin/", "mode": "synthetic-only", "external_delivery": False}), flush=True)
        try:
            run_server(preview.server, stop)
        except KeyboardInterrupt:
            stop.set()
        finally:
            timer.cancel()
            preview.close()


if __name__ == "__main__":
    main()
