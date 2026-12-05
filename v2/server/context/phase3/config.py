"""Strict external configuration for capture and the one-message SMTP trial."""

from dataclasses import dataclass, field
import ipaddress
import os
from pathlib import Path
import re

from phase2.request import Policy
from phase2.state import ROOT
from phase3.errors import ApiError, check
from phase3.oidc import https_url, strict_json


def external_path(value):
    path = Path(value)
    check(path.is_absolute() and not path.is_symlink(), "EXTERNAL_PATH_REQUIRED")
    result = path.resolve()
    check(not result.is_relative_to(ROOT), "EXTERNAL_PATH_REQUIRED")
    return result


def private_file(path, *, size=65536):
    path = external_path(path)
    check(path.is_file() and (os.name == "nt" or path.stat().st_mode & 0o077 == 0), "PRIVATE_FILE_PERMISSIONS")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    check(len(data) <= size, "FILE_TOO_LARGE")
    return data


@dataclass(frozen=True, repr=False)
class Configuration:
    values: dict = field(repr=False)

    @classmethod
    def load(cls, filename):
        try:
            data = strict_json(private_file(filename))
            required = {"version", "mode", "issuer", "audience", "subject", "clients", "origins", "host",
                        "bind_host", "port", "trusted_proxy", "inbox", "worker", "history", "jwks_cache", "jwks_uri",
                        "hmac_key_file", "inbox_key_file", "worker_key_file", "history_key_file",
                        "key_id", "senders", "recipients", "history_account_id"}
            check(isinstance(data, dict) and data.get("mode") in {"capture-only", "smtp-trial", "d3-trial", "beta"}, "CONFIGURATION")
            beta = data["mode"] == "beta"
            d3 = data["mode"] in {"d3-trial", "beta"}
            trial = data["mode"] in {"smtp-trial", "d3-trial", "beta"}
            extra = {"smtp", "gmail"} if d3 else ({"smtp"} if trial else set())
            check(set(data) == required | extra | ({"limits"} if beta else set()) | ({'reply'} if beta and 'reply' in data else set()), "CONFIGURATION")
            if beta and 'reply' in data:
                setting = data['reply']
                check(isinstance(setting, dict) and set(setting) == {'enabled','label_senders'}
                      and type(setting['enabled']) is bool and isinstance(setting['label_senders'],dict)
                      and len(setting['label_senders']) <= 128
                      and all(isinstance(k,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',k)
                              and v in data['senders'] for k,v in setting['label_senders'].items()), 'REPLY_CONFIGURATION')
            if beta:
                limits = data['limits']
                check(isinstance(limits, dict) and set(limits) == {'max_active_operations','max_retained_bytes'}
                      and type(limits['max_active_operations']) is int and 1 <= limits['max_active_operations'] <= 1000
                      and type(limits['max_retained_bytes']) is int and 2097152 <= limits['max_retained_bytes'] <= 1073741824,
                      'BETA_LIMITS')
            check(type(data["version"]) is int and data["version"] == 1, "CONFIGURATION")
            for name in ("issuer", "audience", "jwks_uri"):
                https_url(data[name])
            check(isinstance(data["subject"], str) and 0 < len(data["subject"]) <= 256, "CONFIGURATION")
            check(isinstance(data["clients"], list) and 1 <= len(data["clients"]) <= 8
                  and len(set(data["clients"])) == len(data["clients"])
                  and all(isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", c) for c in data["clients"]), "CONFIGURATION")
            check(isinstance(data["origins"], list) and bool(data["origins"])
                  and all(isinstance(o, str) and re.fullmatch(r"chrome-extension://[a-p]{32}", o) for o in data["origins"]), "CONFIGURATION")
            check(isinstance(data["host"], str) and re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", data["host"]),
                  "CONFIGURATION")
            origin = "https://" + data["host"]
            check(data["audience"] in {origin, origin + "/api"}, "CONFIGURATION")
            check(ipaddress.ip_address(data["bind_host"]).version == 4
                  and ipaddress.ip_address(data["trusted_proxy"]).version == 4
                  and not ipaddress.ip_address(data["trusted_proxy"]).is_unspecified, "PROXY_CONFIGURATION")
            check(type(data["port"]) is int and 1024 <= data["port"] <= 65535, "CONFIGURATION")
            for name in ("inbox", "worker", "history", "jwks_cache", "hmac_key_file", "inbox_key_file", "worker_key_file", "history_key_file"):
                data[name] = external_path(data[name])
            paths = [data[n] for n in ("inbox", "worker", "history")]
            check(all(not a.is_relative_to(b) and not b.is_relative_to(a) for i, a in enumerate(paths) for b in paths[i+1:]), "SEPARATE_STORES_REQUIRED")
            check(isinstance(data["key_id"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["key_id"]), "CONFIGURATION")
            check(isinstance(data["senders"], dict) and all(isinstance(k, str) and re.fullmatch(r"[a-z0-9_-]{1,64}", k) for k in data["senders"])
                  and isinstance(data["recipients"], list) and isinstance(data["history_account_id"], str)
                  and bool(data["history_account_id"]) and data["history_account_id"] != "nas-queue", "CONFIGURATION")
            config = cls(data)
            config.policy()
            if trial:
                smtp = data["smtp"]
                check(isinstance(smtp, dict) and set(smtp) == ({"host", "port", "tls", "auth", "username", "password_file"} | ({"peer"} if d3 else set())),
                      "SMTP_CONFIGURATION")
                check(isinstance(smtp["host"], str) and re.fullmatch(r"(?=.{1,253}$)[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", smtp["host"])
                      and type(smtp["port"]) is int and 1 <= smtp["port"] <= 65535
                      and smtp["tls"] == "implicit" and smtp["auth"] == "password"
                      and smtp["username"] == next(iter(data["senders"].values()))
                      and 1 <= len(data["recipients"]) <= (20 if beta else 1), "SMTP_CONFIGURATION")
                smtp["password_file"] = external_path(smtp["password_file"])
                if d3:
                    check(data['issuer'] == origin and data['audience'] == origin + '/api', 'D3_OIDC_BINDING')
                    check(data['senders'] == {'d3-company':'sender@example.invalid'}
                          and (beta or data['recipients'] == ['recipient@example.invalid'])
                          and data['history_account_id'] == 'd3-history-test'
                          and smtp['host'] == 'smtp.example.invalid' and smtp['port'] == 465
                          and ipaddress.ip_address(smtp['peer']).version == 4, 'D3_POLICY')
                    for name in ('inbox', 'worker', 'history'):
                        check(data[name].parent.name == ('beta' if beta else 'd3') and data[name].name == name
                              and data[name].parent == data['inbox'].parent, 'D3_STORAGE')
                    for name in ('hmac', 'inbox', 'worker', 'history'):
                        check(data[name + '_key_file'].parent.name == ('beta' if beta else 'd3'), 'D3_STORAGE')
                    gmail = data['gmail']
                    check(isinstance(gmail, dict) and set(gmail) == {'mailbox','label','token_file'}
                          and gmail['mailbox'] == 'archive@example.invalid'
                          and gmail['label'] == 'Send Bridge/Sent', 'D3_HISTORY')
                    gmail['token_file'] = external_path(gmail['token_file'])
                    gmail_parent = gmail['token_file'].parent
                    check((gmail_parent.name == 'gmail' and gmail_parent.parent.name == 'beta' if beta else gmail_parent.name == 'd3')
                          and smtp['password_file'].parent.name == ('beta' if beta else 'd3'), 'D3_STORAGE')
                else:
                    for name in ("inbox", "worker", "history"):
                        check(data[name] == Path("/data/d1", name), "D1_STORAGE_REQUIRED")
                    for name in ("hmac", "inbox", "worker", "history"):
                        check(data[name + "_key_file"] == Path("/private/d1", name), "D1_STORAGE_REQUIRED")
                    check(smtp["password_file"] == Path("/private/d1/smtp/password"), "D1_STORAGE_REQUIRED")
            return config
        except Exception:
            raise ApiError(400, "CONFIGURATION_INVALID") from None

    def __getitem__(self, name):
        return self.values[name]

    def key(self, name):
        try:
            value = private_file(self[name + "_key_file"], size=32)
            check(len(value) == 32, "KEY_CONFIGURATION")
            return value
        except Exception:
            raise ApiError(400, "KEY_CONFIGURATION_INVALID") from None

    def policy(self):
        return Policy(self["senders"], frozenset(self["recipients"]), self["history_account_id"],
                      queue_account_id="nas-queue", smtp_trial=self["mode"] in {"smtp-trial", "d3-trial"},
                      smtp_beta=self['mode'] == 'beta')

    def validate_keys(self, *, worker=False):
        names = ["hmac", "inbox"] + (["worker", "history"] if worker else [])
        keys = [self.key(n) for n in names]
        check(len(set(keys)) == len(keys), "DISTINCT_KEYS_REQUIRED")
