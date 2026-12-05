"""Role-bound, opt-in local OAuth; never writes Gmail or sends mail."""

import argparse
import json
import logging
from pathlib import Path
import sys

from phase2.gmail_transport import GmailBinding, GmailClient, ROOT, SCOPES

PROJECT_ID = "gmail-send-bridge-phase2"
FULL_SCOPES = ["https://www.googleapis.com/auth/" + scope for scope in SCOPES]
PRIVATE_FILES = ("oauth-client.json", "oauth-binding.json", "authorization-url.txt", "access-token.txt")


def validate_private_dir(path, role):
    folder = Path(path).resolve(strict=True)
    if role not in {"queue", "history"} or folder.name != role:
        raise ValueError("Expected a role-specific private directory")
    if not folder.is_dir() or folder.is_relative_to(ROOT):
        raise ValueError("Credentials must stay outside the project")
    for name in PRIVATE_FILES:
        item = folder / name
        if item.is_symlink() or item.is_junction() or item.resolve().parent != folder:
            raise ValueError("Private files must not redirect")
    return folder


def validate_config(config, binding, role):
    installed = config.get("installed", {})
    mailbox = binding.get("mailbox", "")
    GmailBinding(role + "-test", role, mailbox, ROOT.parent / "unused-private-token")
    if (binding.get("role") != role
            or installed.get("project_id") != PROJECT_ID
            or installed.get("auth_uri") != "https://accounts.google.com/o/oauth2/auth"
            or installed.get("token_uri") != "https://oauth2.googleapis.com/token"
            or not installed.get("client_id", "").endswith(".apps.googleusercontent.com")
            or installed.get("client_id") != binding.get("client_id")
            or not installed.get("client_secret")):
        raise ValueError("Unexpected Phase 2 role, desktop client or OAuth endpoints")
    return mailbox


def build_flow(config, url_file, *, scopes=None):
    from google_auth_oauthlib.flow import InstalledAppFlow

    class PrivateUrlFlow(InstalledAppFlow):
        def authorization_url(self, **kwargs):
            url, state = super().authorization_url(**kwargs)
            with url_file.open("x", encoding="utf-8") as output:
                output.write(url)
            print("AUTHORIZATION_URL_READY; waiting for user-approved consent", flush=True)
            return url, state

    return PrivateUrlFlow.from_client_config(config, selected_scopes(scopes), autogenerate_code_verifier=True)


def selected_scopes(scopes=None):
    wanted = list(FULL_SCOPES if scopes is None else scopes)
    minimum = {"https://www.googleapis.com/auth/gmail.insert", "https://www.googleapis.com/auth/gmail.readonly"}
    if len(set(wanted)) != len(wanted) or set(wanted) not in (set(FULL_SCOPES), minimum):
        raise ValueError("Unexpected OAuth scope set")
    return wanted


def verify_profile(token, mailbox, role, token_file):
    # Reuse the restricted transport without writing a token before identity verification.
    client = GmailClient(GmailBinding(role + "-test", role, mailbox, token_file), allow_network=True)
    client._token = token
    client.request("GET", "profile")


def authorize(path, role, *, scopes=None):
    wanted = selected_scopes(scopes)
    folder = validate_private_dir(path, role)
    url_file, token_file = folder / "authorization-url.txt", folder / "access-token.txt"
    if url_file.exists() or token_file.exists():
        raise ValueError("Existing authorization attempt or token; no overwrite")
    config = json.loads((folder / "oauth-client.json").read_text(encoding="utf-8"))
    binding = json.loads((folder / "oauth-binding.json").read_text(encoding="utf-8"))
    mailbox = validate_config(config, binding, role)
    flow = build_flow(config, url_file) if scopes is None else build_flow(config, url_file, scopes=wanted)
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1", port=0, open_browser=False,
            authorization_prompt_message="",
            success_message="Phase 2 authorization received. You may close this tab.",
            timeout_seconds=1800, access_type="online", prompt="consent",
            login_hint=mailbox, include_granted_scopes="false")
        if set(credentials.granted_scopes or []) != set(wanted):
            raise ValueError("Actual granted scopes do not match the required scopes")
        if not credentials.token or credentials.refresh_token:
            raise ValueError("Expected an online-only access token")
        verify_profile(credentials.token, mailbox, role, token_file)
        with token_file.open("x", encoding="utf-8") as output:
            output.write(credentials.token + "\n")
        print("TOKEN_SAVED_OUTSIDE_PROJECT; role, account and scopes verified", flush=True)
    finally:
        url_file.unlink(missing_ok=True)
        logging.disable(previous_logging)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--role", choices=("queue", "history"))
    parser.add_argument("--private-dir", type=Path)
    args = parser.parse_args(argv)
    if not args.prepare:
        print(json.dumps({"mode": "offline_plan", "scopes": FULL_SCOPES,
                          "network_calls": 0, "browser_opened": False, "gmail_writes": 0}, indent=2))
        return 0
    if not args.role or not args.private_dir:
        parser.error("--prepare requires --role and --private-dir")
    try:
        authorize(args.private_dir, args.role)
        return 0
    except (Exception, KeyboardInterrupt):
        print("AUTHORIZATION_STOPPED; details suppressed; no automatic retry", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
