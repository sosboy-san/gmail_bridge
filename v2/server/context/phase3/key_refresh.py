"""One opt-in public-key refresh loop inside the API process. No token issuance."""

import threading

from phase3.errors import check
from phase3.oidc import GatewayNotReady


class KeyRefresher:
    def __init__(self, cache, *, allow_network=False, interval=300, stop=None, on_status=None):
        check(type(interval) is int and 60 <= interval <= 3600, 'KEY_REFRESH_CONFIGURATION')
        self.cache = cache
        self.allow_network = allow_network
        self.interval = interval
        self.stop = stop if stop is not None else threading.Event()
        self.thread = None
        self.last_status = 'NOT_STARTED'
        self.on_status = on_status or (lambda _: None)

    def record(self, status):
        changed = self.last_status != status
        self.last_status = status
        if changed:
            try:
                self.on_status(status)  # Fixed marker only, and only on transition.
            except Exception:
                pass

    def refresh_once(self, *, retry_startup=False):
        check(self.allow_network is True, 'IDP_NETWORK_NOT_AUTHORIZED', 403)
        try:
            # Existing implementation pins discovery/JWKS URLs, validates key types,
            # refuses redirects and atomically replaces a complete cache only.
            for attempt in range(3 if retry_startup else 1):
                try:
                    self.cache.refresh(allow_network=True)
                    break
                except GatewayNotReady:
                    if not retry_startup or attempt == 2 or self.stop.wait(0.5):
                        raise
            self.cache.keys()
            self.record('KEY_REFRESH_OK')
            return True
        except Exception:
            # Never log provider responses, URLs, claims or raw exception messages.
            self.record('KEY_REFRESH_FAILED')
            return False

    def bootstrap(self):
        self.refresh_once(retry_startup=True)
        # If offline, a still-valid old cache can be used. Missing/expired cache stops startup.
        self.cache.keys()

    def run(self):
        while not self.stop.wait(self.interval):
            self.refresh_once()

    def start(self):
        check(self.thread is None, 'KEY_REFRESH_ALREADY_STARTED')
        self.bootstrap()
        self.thread = threading.Thread(target=self.run, name='bridge-public-key-refresh', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=12)
