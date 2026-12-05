"""Production WSGI factory and separately locked delivery worker."""

from contextlib import ExitStack
import os
import tempfile
import threading
import time

from phase2.smtp import LocalSMTP, MockSMTP
from phase2.state import Store
from phase2.worker import Worker
from phase3.api import Api
from phase3.admin import AdminSettings, serve_asset
from phase3.capture_history import CaptureHistory
from phase3.errors import ApiError, check
from phase3.inbox import Inbox, SqliteInboxQueuePort
from phase3.oidc import AccessAuthenticator, KeyCache, device_tag
from phase3.service import ProducerService
from phase3.smtp_trial import TrialSMTP
from phase2.request import canonical
from phase3.modes import engine_selection


def cache_for(config, *, clock=time.time):
    return KeyCache(config["jwks_cache"], config["issuer"], config["jwks_uri"], clock=clock)


def reply(start_response, status, code):
    # Fixed codes only; server/DB/library exceptions never appear in the response.
    data = ('{"status":"' + code + '"}').encode("ascii")
    start_response(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                            ("Content-Length", str(len(data))), ("X-Content-Type-Options", "nosniff")])
    return [data]


class Application:
    def __init__(self, config, *, clock=time.time):
        try:
            config.validate_keys()
        except Exception:
            raise ApiError(503, "KEY_READ_FAILED") from None
        self.config, self.clock = config, clock
        self.management = None  # Explicit opt-in only; retained across HTTP requests.
        self.settings_service_factory = None
        self.cache = cache_for(config, clock=clock)
        try:
            self.cache.keys()  # No bind with missing/stale/untrusted key cache.
        except Exception:
            raise ApiError(503, "JWKS_INIT_FAILED") from None
        self.auth = AccessAuthenticator(issuer=config["issuer"], audience=config["audience"], subject=config["subject"],
                                        clients=config["clients"], cache=self.cache, clock=clock)
        try:
            self.hmac, self.enc = config.key("hmac"), config.key("inbox")
        except Exception:
            raise ApiError(503, "KEY_READ_FAILED") from None
        self.lock = threading.Lock()
        self.bucket, self.requests = None, 0

    def __call__(self, env, start_response):
        # Fixed global pre-auth cap, bounded memory. Per-device limits remain in Inbox.
        with self.lock:
            bucket = int(self.clock()) // 60
            if bucket != self.bucket:
                self.bucket, self.requests = bucket, 0
            self.requests += 1
            limited = self.requests > 300
        if limited:
            return reply(start_response, "429 Too Many Requests", "INGRESS_LIMIT")
        if env.get("HTTP_HOST") != self.config["host"]:
            return reply(start_response, "403 Forbidden", "HOST_REJECTED")
        if (env.get("PATH_INFO") == "/healthz" and env.get("REQUEST_METHOD") == "GET"
                and not env.get("QUERY_STRING") and env.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}):
            return reply(start_response, "200 OK", self.config["mode"])
        if env.get("REMOTE_ADDR") != self.config["trusted_proxy"] or env.get("wsgi.url_scheme") != "https":
            return reply(start_response, "403 Forbidden", "HTTPS_PROXY_REQUIRED")
        # One explicit non-secret liveness route. Readiness is authenticated capabilities.
        if env.get("PATH_INFO") == "/healthz" and env.get("REQUEST_METHOD") == "GET" and not env.get("QUERY_STRING"):
            return reply(start_response, "200 OK", self.config["mode"])
        try:
            path=env.get('PATH_INFO','')
            if self.management is not None and (path.startswith(('/manage/','/v1/manage/','/auth/manage/'))
                                               or path=='/oauth/google/callback'):
                # Management never opens or migrates the sending Inbox.
                return Api(None,self.auth,host=self.config['host'],
                           origins=['https://'+self.config['host']],management=self.management)(env,start_response)
            asset = serve_asset(env, start_response)
            if asset is not None:
                return asset
            limit = 1 if self.config["mode"] in {"smtp-trial", "d3-trial"} else 10000
            beta = self.config['mode'] == 'beta'
            options = (dict(max_active_operations=self.config['limits']['max_active_operations'],
                            max_bytes=self.config['limits']['max_retained_bytes']) if beta else {})
            with Inbox(self.config["inbox"], self.enc, clock=self.clock, max_operations=limit, **options) as inbox:
                admin = AdminSettings(inbox, self.config.policy())
                service = ProducerService(inbox, self.config.policy(), self.hmac, key_id=self.config["key_id"],
                    can_submit=lambda: engine_selection(admin.current()["operating_mode"])["send"])
                if self.config['mode'] == 'd3-trial':
                    service.capability_overrides = {'mode':'smtp_gmail_trial','history_account_id':self.config['history_account_id'],
                        'recipients':self.config['recipients'], 'sender_address':next(iter(self.config['senders'].values())), 'max_operations':1}
                if beta:
                    service.capability_overrides = dict(mode='smtp_gmail_beta', history_account_id=self.config['history_account_id'],
                        recipients=self.config['recipients'], sender_address=next(iter(self.config['senders'].values())),
                        max_active_operations=self.config['limits']['max_active_operations'],
                        max_retained_bytes=self.config['limits']['max_retained_bytes'], capacity=inbox.capacity(),
                        attachment_content_types=True, namespace='phase-e-beta-v1', commit_enabled=True)
                    from phase3.gmail_drafts import DraftReader
                    service.draft_reader = DraftReader(self.config)
                    if self.config.values.get('reply', {}).get('enabled'):
                        from phase3.replies import ReplyContexts
                        service.reply_resolver = ReplyContexts(self.config, service.draft_reader)
                        service.capability_overrides['reply_enabled'] = True
                if self.settings_service_factory is not None:
                    service=self.settings_service_factory(inbox)
                return Api(service, self.auth, host=self.config["host"],
                           origins=[*self.config["origins"], "https://" + self.config["host"]],
                           admin=admin,management=self.management)(env, start_response)
        except Exception:
            return reply(start_response, "503 Service Unavailable", "SERVICE_UNAVAILABLE")


def server_options(config):
    return dict(host=config["bind_host"], port=config["port"], threads=2,
                trusted_proxy=config["trusted_proxy"], trusted_proxy_count=1,
                trusted_proxy_headers={"x-forwarded-proto"}, clear_untrusted_proxy_headers=True,
                log_untrusted_proxy_headers=False, expose_tracebacks=False,
                connection_limit=16, backlog=16, channel_timeout=15, cleanup_interval=1,
                max_request_body_size=2 * 1024 * 1024, max_request_header_size=16384,
                # Accepted mail bodies stay in RAM, not Waitress plaintext tempfiles.
                inbuf_overflow=4 * 1024 * 1024, outbuf_overflow=4 * 1024 * 1024,
                ident="gmail-send-bridge")


def create_server(config):
    from waitress import create_server as waitress_server
    return waitress_server(Application(config), **server_options(config))


def run_server(server, stop):
    from waitress import wasyncore
    try:
        while not stop.is_set():
            wasyncore.loop(timeout=0.1, count=1, map=server._map)
    finally:
        # Drain in-flight requests; durable operation IDs handle interrupted replies.
        server.task_dispatcher.shutdown(timeout=5)
        wasyncore.close_all(map=server._map)


class CaptureWorker:
    def __init__(self, config, *, clock=time.time):
        self.stack = ExitStack()
        self.mode = config["mode"]
        try:
            config.validate_keys(worker=True)
            self.inbox = self.stack.enter_context(Inbox(config["inbox"], config.key("inbox"), clock=clock))
            self.store = self.stack.enter_context(Store(config["worker"], config.key("worker")))
            self.history = CaptureHistory(config["history"], config.key("history"), config["history_account_id"])
            self.stack.callback(self.history.close)
            self.queue = SqliteInboxQueuePort(self.inbox, self.store)
            self.sink = None
            if self.mode == "smtp-trial":
                self.smtp = TrialSMTP(config["smtp"], next(iter(config["senders"].values())),
                                      config["recipients"][0])
            else:
                self.sink = self.stack.enter_context(MockSMTP(config.policy().recipients))
                self.smtp = LocalSMTP(self.sink)
            allowed = {device_tag(config["issuer"], config["subject"], c) for c in config["clients"]}
            def authorize(verified):
                try:
                    settings = AdminSettings(self.inbox, config.policy()).current()
                    if settings["send_paused"] or not engine_selection(settings["operating_mode"])["send"]:
                        return None
                except Exception:
                    return None  # Corrupt/unreadable settings must never allow SMTP.
                row = self.inbox.by_job(verified.job_id)
                if row and row["session_tag"] not in allowed:
                    return False
                return self.queue.authorize(verified)
            self.worker = Worker(self.store, self.queue, self.smtp, self.history, config.policy(),
                                 {config["key_id"]: config.key("hmac")}, clock, authorize=authorize)
        except BaseException:
            self.stack.close()
            raise

    def cycle(self):
        result = self.worker.cycle()
        self.inbox.publish(self.store)
        # Capture-only sink has no permanent plaintext retention in a long-lived service.
        if self.sink is not None:
            with self.sink.guard:
                self.sink.captures.clear()
        path = self.store.folder / "worker-health.json"
        fd, name = tempfile.mkstemp(prefix=".worker-health-", dir=self.store.folder)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(canonical({"mode": self.mode, "updated_at": int(time.time())}))
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        return result

    def close(self):
        self.stack.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def run(self, stop, *, interval=1):
        check(0 < interval <= 60, "INTERVAL_CONFIGURATION")
        while not stop.is_set():
            self.cycle()
            stop.wait(interval)
