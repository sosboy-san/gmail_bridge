"""Single-owner status and small encrypted settings; no secret-management API."""

from pathlib import Path
import secrets

from phase2.request import canonical, digest
from phase3.errors import check, ApiError
from phase3.oidc import strict_json
from phase3.service import ProducerService
from phase3.modes import DEFAULT_MODE, engine_selection, engine_status

VERSION = "0.3.1-dev"
ASSETS = Path(__file__).with_name("web")


class AdminSettings:
    def __init__(self, inbox, policy):
        self.inbox, self.policy = inbox, policy
        self.binding = digest(canonical({"senders": policy.senders, "history": policy.history_account_id}))

    def current(self):
        row = self.inbox.db.execute("SELECT revision,ciphertext FROM admin_settings WHERE singleton=1").fetchone()
        if row is None:
            return {"revision": 0, "operating_mode": DEFAULT_MODE, "send_paused": False,
                    "sender_names": {key: key for key in sorted(self.policy.senders)}}
        try:
            raw = self.inbox.aes.decrypt(row[1][:12], row[1][12:], self.aad(row[0]))
            value = strict_json(raw)
            value.setdefault("operating_mode", DEFAULT_MODE)
            self.validate(value)
            return {"revision": row[0], **value}
        except Exception:
            raise ApiError(503, "SETTINGS_UNAVAILABLE") from None

    def aad(self, revision):
        return canonical(["admin-settings-v1", self.binding, revision])

    def validate(self, data):
        check(isinstance(data, dict) and set(data) == {"operating_mode", "send_paused", "sender_names"}, "SETTINGS_INVALID")
        engine_selection(data["operating_mode"])
        check(type(data["send_paused"]) is bool and isinstance(data["sender_names"], dict)
              and set(data["sender_names"]) == set(self.policy.senders), "SETTINGS_INVALID")
        check(all(isinstance(name, str) and 1 <= len(name) <= 80 and name.strip() == name
                  and all(ord(c) >= 32 and ord(c) != 127 for c in name)
                  for name in data["sender_names"].values()), "SETTINGS_INVALID")

    def save(self, body):
        check(isinstance(body, dict) and set(body) in ({"revision", "send_paused", "sender_names"},
              {"revision", "operating_mode", "send_paused", "sender_names"})
              and type(body["revision"]) is int and body["revision"] >= 0, "SETTINGS_INVALID")
        with self.inbox.transaction():
            previous = self.current()
            check(body["revision"] == previous["revision"], "SETTINGS_CONFLICT", 409)
            value = {k: body[k] for k in ("send_paused", "sender_names")}
            value["operating_mode"] = body.get("operating_mode", previous["operating_mode"])
            self.validate(value)
            revision = previous["revision"] + 1
            nonce = secrets.token_bytes(12)
            encrypted = nonce + self.inbox.aes.encrypt(nonce, canonical(value), self.aad(revision))
            self.inbox.db.execute("INSERT INTO admin_settings VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision,ciphertext=excluded.ciphertext", (revision, encrypted))
            self.inbox.fault("settings_before_commit")
        self.inbox.fault("settings_after_commit")
        return self.current()

    def overview(self):
        # Job metadata only; no MIME, subject, recipient, credential or filesystem path.
        counts = {}
        for state, count in self.inbox.db.execute("SELECT COALESCE(worker_state,state),COUNT(*) FROM operations GROUP BY COALESCE(worker_state,state)"):
            counts[state] = count
        rows = self.inbox.db.execute("SELECT * FROM operations ORDER BY rowid DESC LIMIT 20").fetchall()
        settings = self.current()
        return {"version": VERSION, "mode": "smtp-trial" if self.policy.smtp_trial else "capture-only", "counts": counts,
                "engines": engine_status(settings["operating_mode"]),
                "recent": [ProducerService.summary(dict(row)) for row in rows],
                "senders": dict(self.policy.senders), "settings": settings,
                "observed_at": int(self.inbox.clock())}


def serve_asset(env, start_response, *, preview=False):
    routes = {"/admin/": ("index.html", "text/html; charset=utf-8"),
              "/admin/app.js": ("app.js", "application/javascript; charset=utf-8"),
              "/admin/style.css": ("style.css", "text/css; charset=utf-8")}
    path = env.get("PATH_INFO")
    if path not in routes or env.get("REQUEST_METHOD") != "GET" or env.get("QUERY_STRING"):
        return None
    filename, mime = routes[path]
    raw = (ASSETS / filename).read_bytes()
    if filename == "index.html":
        raw = raw.replace(b"__PREVIEW__", b"true" if preview else b"false")
    start_response("200 OK", [("Content-Type", mime), ("Content-Length", str(len(raw))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
        ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")])
    return [raw]
