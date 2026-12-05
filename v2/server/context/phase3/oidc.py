"""RFC 9068 verification and explicit, bounded public-key refresh; no login flow."""

import base64
import errno
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import socket
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import jwt

from phase2.request import canonical, digest
from phase3.auth import Principal
from phase3.errors import ApiError, check


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("constant")))


def https_url(value):
    check(isinstance(value, str), "OIDC_CONFIGURATION")
    parts = urlsplit(value)
    check(parts.scheme == "https" and bool(parts.hostname) and parts.username is None
          and parts.password is None and not parts.fragment and not parts.query, "OIDC_CONFIGURATION")
    return value


def device_tag(issuer, subject, client_id):
    return digest(canonical(["oidc-client-v1", issuer, subject, client_id]))


def public_keys(document):
    check(isinstance(document, dict) and isinstance(document.get("keys"), list)
          and 1 <= len(document["keys"]) <= 16, "JWKS_INVALID", 503)
    result = {}
    for item in document["keys"]:
        check(isinstance(item, dict) and item.get("kty") == "RSA"
              and item.get("use", "sig") == "sig" and item.get("alg", "RS256") == "RS256"
              and item.get("key_ops", ["verify"]) == ["verify"]
              and not set(item).intersection({"d", "p", "q", "dp", "dq", "qi", "oth", "k"}), "JWKS_INVALID", 503)
        kid = item.get("kid")
        check(isinstance(kid, str) and 1 <= len(kid) <= 128 and kid not in result, "JWKS_INVALID", 503)
        def number(name):
            value = item[name]
            check(isinstance(value, str) and 1 <= len(value) <= 1024, "JWKS_INVALID", 503)
            return int.from_bytes(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True), "big")
        key = rsa.RSAPublicNumbers(number("e"), number("n")).public_key()
        check(2048 <= key.key_size <= 4096, "JWKS_INVALID", 503)
        result[kid] = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return result


class KeyCache:
    """Public cache on disk; no network on authenticate, including unknown kid."""
    def __init__(self, path, issuer, jwks_uri, *, clock=time.time, max_age=3600):
        self.path, self.issuer, self.uri = Path(path), https_url(issuer), https_url(jwks_uri)
        check(type(max_age) is int and 60 <= max_age <= 86400, "OIDC_CONFIGURATION")
        self.clock, self.max_age = clock, max_age

    def keys(self):
        try:
            check(self.path.is_file() and not self.path.is_symlink(), "AUTH_KEYS_UNAVAILABLE", 503)
            with self.path.open("rb") as stream:
                raw = stream.read(65537)
            check(len(raw) <= 65536, "AUTH_KEYS_UNAVAILABLE", 503)
            data = strict_json(raw)
            check(set(data) == {"issuer", "jwks_uri", "fetched_at", "jwks"}
                  and data["issuer"] == self.issuer and data["jwks_uri"] == self.uri
                  and type(data["fetched_at"]) is int
                  and 0 <= self.clock() - data["fetched_at"] <= self.max_age, "AUTH_KEYS_UNAVAILABLE", 503)
            return public_keys(data["jwks"])
        except Exception:
            raise ApiError(503, "AUTH_KEYS_UNAVAILABLE") from None

    def refresh(self, *, allow_network=False, fetch=None):
        check(allow_network, "IDP_NETWORK_NOT_AUTHORIZED", 403)
        # URLs are configuration pins, never token-controlled or discovered redirects.
        fetch = fetch or fetch_json
        try:
            discovery = fetch(self.issuer.rstrip("/") + "/.well-known/openid-configuration")
            check(discovery["issuer"] == self.issuer and discovery["jwks_uri"] == self.uri,
                  "DISCOVERY_MISMATCH", 503)
            jwks = fetch(self.uri)
            public_keys(jwks)
            data = canonical({"issuer": self.issuer, "jwks_uri": self.uri,
                              "fetched_at": int(self.clock()), "jwks": jwks})
            check(len(data) <= 65536 and not self.path.is_symlink(), "JWKS_INVALID", 503)
            # Atomic replacement: readers see the old complete cache or the new one.
            import tempfile
            fd, name = tempfile.mkstemp(prefix=".jwks-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, self.path)
                if os.name != "nt":
                    fd = os.open(self.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        except GatewayNotReady:
            raise
        except Exception:
            raise ApiError(503, "AUTH_KEY_REFRESH_FAILED") from None


class GatewayNotReady(ApiError):
    def __init__(self):
        super().__init__(503, "JWKS_GATEWAY_NOT_READY")


RETRYABLE_KEY_HTTP_STATUS = {408, 429, 500, 502, 503, 504}


def fetch_json(url):
    https_url(url)
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(Request(url, headers={"Accept": "application/json"}), timeout=5) as response:
            check(response.status == 200, "JWKS_FETCH", 503)
            raw = response.read(65537)
    except HTTPError as error:
        error.close()
        if error.code in RETRYABLE_KEY_HTTP_STATUS:
            raise GatewayNotReady() from None
        raise ApiError(503, "JWKS_FETCH") from None
    except URLError as error:
        reason = error.reason
        if isinstance(reason, (ConnectionError, TimeoutError)) or getattr(reason, "errno", None) in {
            errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH, socket.EAI_AGAIN
        }:
            raise GatewayNotReady() from None
        raise ApiError(503, "JWKS_FETCH") from None
    except (ConnectionError, TimeoutError, IncompleteRead):
        raise GatewayNotReady() from None
    check(len(raw) <= 65536, "JWKS_FETCH", 503)
    return strict_json(raw)


def extension_client_id(identity, existing_client=None, *, override=False):
    client_id=identity['clients'].get('extension',{}).get('id')
    if identity.get('existing') and (override or not client_id):
        client_id=existing_client
    if client_id is not None:
        check(isinstance(client_id,str) and bool(re.fullmatch(r'[A-Za-z0-9._~-]{1,256}',client_id))
              and client_id!=identity['clients'].get('management',{}).get('id'),'SETUP_EXTENSION_CLIENT_REQUIRED')
    return client_id


class AccessAuthenticator:
    def __init__(self, *, issuer, audience, subject, clients, cache, clock=time.time, required_scope='bridge',lifetime_rounding_seconds=0,client_allowed=None):
        self.issuer, self.audience, self.subject = https_url(issuer), https_url(audience), subject
        self.clients, self.cache, self.clock = frozenset(clients), cache, clock
        check(required_scope in {'bridge', 'bridge.manage'}, 'OIDC_CONFIGURATION')
        self.required_scope = required_scope
        self.client_allowed=client_allowed or self.clients.__contains__
        check(type(lifetime_rounding_seconds) is int and lifetime_rounding_seconds in (0,1),'OIDC_CONFIGURATION')
        self.max_lifetime_seconds=900+lifetime_rounding_seconds
        check(bool(subject) and bool(self.clients), "OIDC_CONFIGURATION")

    def authenticate(self, token):
        # Key availability has its own closed error code; no exceptions/claims leak.
        certs = self.cache.keys()
        try:
            check(isinstance(token, str) and 0 < len(token) <= 8192, "UNAUTHORIZED", 401)
            pieces = token.split(".")
            check(len(pieces) == 3, "UNAUTHORIZED", 401)
            header, unsigned = [strict_json(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))) for p in pieces[:2]]
            check(isinstance(header, dict) and isinstance(unsigned, dict), "UNAUTHORIZED", 401)
            check(header.get("alg") == "RS256" and header.get("typ", "").lower() in {"at+jwt", "application/at+jwt"}
                  and header.get("kid") in certs and not set(header).intersection({"jku", "x5u", "crit", "jwk"}), "UNAUTHORIZED", 401)
            # google.auth.jwt.decode's audience option expects a scalar token aud.
            # Pocket ID resource + OIDC identity scopes can produce an aud array.
            # Verify the signature/time first, then strictly check the SIGNED claim.
            claims = jwt.decode(token, certs=certs)
            audience = claims.get("aud")
            if isinstance(audience, str):
                check(audience == self.audience, "UNAUTHORIZED", 401)
            else:
                check(isinstance(audience, list) and 1 <= len(audience) <= 16
                      and all(isinstance(item, str) and 0 < len(item) <= 512 for item in audience)
                      and self.audience in audience, "UNAUTHORIZED", 401)
            now = int(self.clock())
            check(claims.get("iss") == self.issuer and claims.get("sub") == self.subject
                  and self.client_allowed(claims.get("client_id")), "UNAUTHORIZED", 401)
            check(type(claims.get("iat")) is int and type(claims.get("exp")) is int
                  and claims["iat"] <= now < claims["exp"] and 0 < claims["exp"] - claims["iat"] <= self.max_lifetime_seconds,
                  "UNAUTHORIZED", 401)
            if "nbf" in claims:
                check(type(claims["nbf"]) is int and claims["nbf"] <= now, "UNAUTHORIZED", 401)
            check(isinstance(claims.get("scope"), str) and self.required_scope in claims["scope"].split()
                  and isinstance(claims.get("jti"), str) and 1 <= len(claims["jti"]) <= 256, "UNAUTHORIZED", 401)
            return Principal(device_tag(self.issuer, self.subject, claims["client_id"]))
        except Exception:
            raise ApiError(401, "UNAUTHORIZED") from None
