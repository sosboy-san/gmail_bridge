"""Explicit local entry points; no import side effects or implicit IdP access."""

import argparse
import json
import logging
import os
import signal
import threading
import time

from phase3.config import Configuration, private_file
from phase3.errors import ApiError, check
from phase3.inbox import Inbox
from phase3.oidc import device_tag, strict_json
from phase3.key_refresh import KeyRefresher
from phase3.runtime import CaptureWorker, cache_for, create_server, run_server


def main(argv=None):
    parser = argparse.ArgumentParser(description="NAS runtime for capture or a one-message SMTP trial.")
    parser.add_argument("command", choices=["check", "health", "api", "worker", "revoke", "refresh-keys"])
    parser.add_argument("--config", required=True, help="External private JSON file")
    parser.add_argument("--run", action="store_true", help="Explicitly start the selected service")
    parser.add_argument("--client", help="Public client identifier for local revocation")
    parser.add_argument("--role", choices=["api", "worker"], default="api", help="Check/health role")
    parser.add_argument("--allow-idp-network", action="store_true", help="Only after approval; refresh public keys")
    parser.add_argument("--refresh-key-cache", action="store_true", help="API only; periodically refresh pinned public keys")
    args = parser.parse_args(argv)
    os.umask(0o077)
    # No raw library/server tracebacks or request logging in the service console.
    logging.getLogger("waitress").addHandler(logging.NullHandler())
    logging.getLogger("waitress").propagate = False
    stop = threading.Event()
    previous = {}
    key_refresher = None
    failure_code = "RUNTIME_OPERATION_FAILED"
    try:
        check(not args.refresh_key_cache or args.command == "api", "KEY_REFRESH_API_ONLY")
        if args.command == "api":
            failure_code = "CONFIG_READ_FAILED"
        config = Configuration.load(args.config)
        failure_code = "RUNTIME_OPERATION_FAILED"
        if args.command == "refresh-keys":
            cache_for(config).refresh(allow_network=args.allow_idp_network)
        elif args.command == "revoke":
            check(args.client in config["clients"], "CLIENT_NOT_CONFIGURED")
            with Inbox(config["inbox"], config.key("inbox"), clock=time.time) as inbox:
                inbox.revoke(device_tag(config["issuer"], config["subject"], args.client))
        elif args.command == "check":
            config.validate_keys(worker=args.role == "worker")
            if args.role == "api":
                cache_for(config).keys()
        elif args.command == "health":
            if args.role == "worker":
                data = strict_json(private_file(config["worker"] / "worker-health.json", size=1024))
                check(data["mode"] == config["mode"] and type(data["updated_at"]) is int
                      and 0 <= time.time() - data["updated_at"] <= 30, "WORKER_NOT_HEALTHY")
            else:
                cache_for(config).keys()
                from urllib.request import Request, build_opener, ProxyHandler
                from urllib.error import HTTPError
                from phase3.oidc import HTTPRedirectHandler
                class NoRedirect(HTTPRedirectHandler):
                    def redirect_request(self, *args, **kwargs):
                        return None
                url = "http://127.0.0.1:" + str(config["port"]) + "/healthz"
                try:
                    with build_opener(ProxyHandler({}), NoRedirect()).open(Request(url, headers={"Host": config["host"]}), timeout=3) as response:
                        check(response.status == 200, "API_NOT_HEALTHY")
                except HTTPError as error:
                    error.close()
                    raise ApiError(503, "API_NOT_HEALTHY") from None
        else:
            check(args.run, "EXPLICIT_RUN_REQUIRED")
            for name in (signal.SIGINT, signal.SIGTERM):
                previous[name] = signal.signal(name, lambda *_: stop.set())
            if args.command == "api":
                if args.refresh_key_cache:
                    failure_code = "JWKS_INIT_FAILED"
                    key_refresher = KeyRefresher(cache_for(config), allow_network=args.allow_idp_network, stop=stop,
                        on_status=lambda status: print(json.dumps({"status": status}), flush=True))
                    key_refresher.start()
                failure_code = "HTTP_LISTEN_FAILED"
                try:
                    server = create_server(config)
                except ApiError as error:
                    if error.code in {"JWKS_INIT_FAILED", "KEY_READ_FAILED"}:
                        failure_code = error.code
                    raise
                failure_code = "RUNTIME_OPERATION_FAILED"
                run_server(server, stop)
            else:
                if config['mode'] == 'd3-trial':
                    from phase3.d3_runtime import D3Worker
                    worker_type = D3Worker
                elif config['mode'] == 'beta':
                    from phase3.beta_runtime import BetaWorker
                    worker_type = BetaWorker
                else:
                    worker_type = CaptureWorker
                with worker_type(config) as worker:
                    worker.run(stop)
        print(json.dumps({"status": "ok", "command": args.command, "mode": config["mode"]}))
        return 0
    except (Exception, KeyboardInterrupt):
        # Even configuration parse/key errors may contain private values/paths.
        print(json.dumps({"status": "failed", "code": failure_code}, separators=(",", ":")))
        return 1
    finally:
        if key_refresher is not None:
            key_refresher.close()
        for name, handler in previous.items():
            signal.signal(name, handler)


if __name__ == "__main__":
    raise SystemExit(main())
