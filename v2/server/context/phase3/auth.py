"""Single-subject API JWT verification using installed google-auth; no issuance."""

from dataclasses import dataclass, field
import time

from google.auth import jwt

from phase2.request import canonical, digest
from phase3.errors import ApiError, check


@dataclass(frozen=True)
class Principal:
    # Never expose subject, session claims or credentials in repr/logs.
    session_tag: str = field(repr=False)


class JWTAuthenticator:
    def __init__(self, *, issuer, audience, subject, certs, clock=time.time):
        check(isinstance(issuer, str) and issuer.startswith("https://"), "AUTH_CONFIGURATION")
        check(bool(audience) and bool(subject) and bool(certs), "AUTH_CONFIGURATION")
        self.issuer, self.audience, self.subject = issuer, audience, subject
        self.certs, self.clock = dict(certs), clock

    def authenticate(self, token):
        try:
            check(isinstance(token, str) and 0 < len(token) <= 8192, "UNAUTHORIZED", 401)
            header = jwt.decode_header(token)
            check(header.get("alg") == "RS256" and header.get("kid") in self.certs, "UNAUTHORIZED", 401)
            # Pinned keys only: never follow jku/x5u or fetch a token-supplied URL.
            claims = jwt.decode(token, certs=self.certs, audience=self.audience)
            now = int(self.clock())
            check(claims.get("iss") == self.issuer and claims.get("sub") == self.subject, "UNAUTHORIZED", 401)
            check(type(claims.get("iat")) is int and type(claims.get("exp")) is int, "UNAUTHORIZED", 401)
            check(claims["iat"] <= now and now < claims["exp"] and 0 < claims["exp"] - claims["iat"] <= 900,
                  "UNAUTHORIZED", 401)
            if "nbf" in claims:
                check(type(claims["nbf"]) is int and claims["nbf"] <= now, "UNAUTHORIZED", 401)
            sid = claims.get("sid")
            check(isinstance(sid, str) and 1 <= len(sid) <= 128 and all(32 < ord(c) < 127 for c in sid), "UNAUTHORIZED", 401)
            check("bridge" in str(claims.get("scope", "")).split(), "UNAUTHORIZED", 401)
            return Principal(digest(canonical([self.issuer, self.subject, sid])))
        except Exception:
            # Library exceptions can contain raw claims. Do not forward them.
            raise ApiError(401, "UNAUTHORIZED") from None
