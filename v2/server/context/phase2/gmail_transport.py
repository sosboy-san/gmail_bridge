"""Explicitly gated, identity-bound Gmail REST transport; no OAuth login/refresh."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from phase2.send_limits import GOOGLE_RESPONSE_BYTES


ROOT = Path(__file__).resolve().parents[1]
SCOPES = ("gmail.insert", "gmail.readonly", "gmail.labels")


class GmailError(Exception):
    def __init__(self, code, *, status=None, uncertain=False):
        super().__init__(code)
        self.status = status
        self.uncertain = uncertain


@dataclass(frozen=True)
class GmailBinding:
    account_id: str
    role: str
    mailbox: str = field(repr=False)
    access_token_file: Path = field(repr=False)

    def __post_init__(self):
        if self.role not in {"queue", "history"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.account_id):
            raise ValueError("Invalid Gmail binding")
        if not re.fullmatch(r"[A-Za-z0-9._%+-]+@gmail\.com", self.mailbox):
            raise ValueError("Use the exact primary address of an owned test Gmail")
        path = Path(self.access_token_file).resolve()
        if path.is_relative_to(ROOT):
            raise ValueError("Gmail credentials must stay outside the project")
        object.__setattr__(self, "access_token_file", path)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GmailClient:
    """Construction is inert. All API calls require explicit network opt-in."""

    def __init__(self, binding, *, allow_network=False, allow_writes=False, reload_token=False, token_loader=None):
        self.binding = binding
        self.account_id, self.role = binding.account_id, binding.role
        self.mailbox = binding.mailbox.casefold()
        self.allow_network, self.allow_writes = allow_network, allow_writes
        self.reload_token = reload_token
        self.token_loader = token_loader
        self._token = None
        self._verified = False
        self._opener = build_opener(_NoRedirect())

    @staticmethod
    def _validate_route(method, path, params):
        if method == "POST" and path in {"messages", "labels"} and not params:
            return
        if method == "GET" and path in {"profile", "labels"} and not params:
            return
        if method == "GET" and path == "messages" and set(params) <= {
                "q", "labelIds", "includeSpamTrash", "maxResults", "pageToken"}:
            if not params.get("q") and not params.get("labelIds"):
                raise GmailError("UNSCOPED_MAILBOX_LIST_BLOCKED")
            return
        if method == "GET" and re.fullmatch(r"messages/[A-Za-z0-9_-]{1,128}", path) and params == {"format": "raw"}:
            return
        if method == "GET" and re.fullmatch(r"threads/[A-Za-z0-9_-]{1,128}", path) and params == {
                "format": "metadata", "metadataHeaders": ["Message-ID", "Subject"]}:
            return
        raise GmailError("API_OPERATION_BLOCKED")

    def request(self, method, path, *, params=None, body=None):
        params = params or {}
        self._validate_route(method, path, params)
        if not self.allow_network:
            raise GmailError("NETWORK_NOT_APPROVED")
        if method == "POST" and not self.allow_writes:
            raise GmailError("GMAIL_WRITES_NOT_APPROVED")
        if self._token is None or self.reload_token:
            try:
                token = (self.token_loader() if self.token_loader else
                         self.binding.access_token_file.read_text(encoding="utf-8").strip())
                if not token or any(c.isspace() for c in token):
                    raise ValueError()
                if token != self._token:
                    self._verified = False
                    self._token = token
            except (OSError, ValueError):
                raise GmailError("TOKEN_UNAVAILABLE") from None
        if not self._verified:
            profile = self._http("GET", "profile", {}, None)
            if str(profile.get("emailAddress", "")).casefold() != self.mailbox:
                self._token = None
                raise GmailError("AUTHENTICATED_ACCOUNT_MISMATCH")
            self._verified = True
            if method == "GET" and path == "profile":
                return profile
        return self._http(method, path, params, body)

    def _http(self, method, path, params, body):
        query = "?" + urlencode(params, doseq=True) if params else ""
        request = Request("https://gmail.googleapis.com/gmail/v1/users/me/" + path + query,
                          data=None if body is None else json.dumps(body).encode("utf-8"),
                          method=method, headers={"Authorization": "Bearer " + self._token,
                                                  "Content-Type": "application/json"})
        try:
            with self._opener.open(request, timeout=30) as response:
                data = response.read(GOOGLE_RESPONSE_BYTES + 1)
            if len(data) > GOOGLE_RESPONSE_BYTES:
                raise GmailError("API_RESPONSE_TOO_LARGE", uncertain=method == "POST")
            parsed = json.loads(data)
            if not isinstance(parsed, dict):
                raise ValueError()
            return parsed
        except HTTPError as exc:
            status = exc.code
            exc.close()
            # No HTTP body, reason phrase, token, URL or callback code is logged.
            raise GmailError("GMAIL_HTTP_ERROR", status=status,
                             uncertain=method == "POST" and status not in {400, 401, 403, 404, 409, 413, 429}) from None
        except (OSError, URLError, ValueError):
            raise GmailError("GMAIL_RESPONSE_UNKNOWN", uncertain=method == "POST") from None
