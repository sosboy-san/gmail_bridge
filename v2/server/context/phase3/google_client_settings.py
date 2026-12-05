"""Management-only OAuth client staging; existing grants keep their active client."""

from phase3.errors import check
from phase3.first_setup_checks import validate_google_client


class GoogleClientSettings:
    def __init__(self, installation, callback, registration_factory):
        self.installation, self.callback, self.registration_factory = installation, callback, registration_factory

    def status(self):
        state = self.installation.snapshot()
        choice = state['choices'].get('google', {})
        ref=choice.get('pending_client_ref') or choice.get('client_ref')
        kind=None
        if ref:
            import json
            path=self.installation.vault.root/(ref+'.json');self.installation.vault._check(path)
            kind=next(iter(json.loads(path.read_bytes())))
        return dict(available=True, registered=bool(choice.get('client_ref')),
                    pending=bool(choice.get('pending_client_ref')), revision=state['revision'],
                    redirect_uri=self.callback(),client_type=kind)

    def save(self, body):
        check(isinstance(body, dict) and set(body) == {'revision', 'client'}, 'GOOGLE_CLIENT_INVALID')
        state = self.installation.snapshot()
        check(type(body['revision']) is int and body['revision'] == state['revision'], 'GOOGLE_CLIENT_CONFLICT', 409)
        check(isinstance(body['client'],dict) and set(body['client']) in ({'web'},{'installed'}),'GOOGLE_CLIENT_INVALID')
        web = validate_google_client(body['client'], self.callback(),allow_desktop=True)
        check(all(isinstance(web[k], str) and all(32 < ord(c) < 127 for c in web[k])
                  for k in ('client_id', 'client_secret')), 'GOOGLE_CLIENT_INVALID')
        # Never replace the active pointer merely because a file was uploaded.
        ref = self.installation.vault.publish({next(iter(body['client'])): web})
        with self.installation.transaction() as (_, current):
            check(current['revision'] == body['revision'], 'GOOGLE_CLIENT_CONFLICT', 409)
            current['choices'].setdefault('google', {})['pending_client_ref'] = ref
            current['revision'] += 1
        return self.status()

    def discard(self, body):
        check(isinstance(body, dict) and set(body) == {'revision'} and type(body['revision']) is int,
              'GOOGLE_CLIENT_INVALID')
        with self.installation.transaction() as (_, current):
            check(current['revision'] == body['revision'], 'GOOGLE_CLIENT_CONFLICT', 409)
            current['choices'].setdefault('google', {}).pop('pending_client_ref', None)
            current['revision'] += 1
        return self.status()

    def registration(self):
        snapshot=self.installation.snapshot();choice = snapshot['choices'].get('google', {})
        ref = choice.get('pending_client_ref') or choice.get('client_ref')
        check(ref, 'GOOGLE_WEB_CLIENT_REQUIRED', 409)
        def activate():
            with self.installation.transaction() as (_, state):
                google = state['choices'].get('google', {})
                check(google.get('pending_client_ref', google.get('client_ref')) == ref,
                      'GOOGLE_CLIENT_CONFLICT', 409)
                if google.get('pending_client_ref'):
                    google['client_ref'] = ref
                    google.pop('pending_client_ref')
                    state['revision'] += 1
        registration=self.registration_factory(ref, activate)
        def before_commit():
            state=self.installation.snapshot();google=state['choices'].get('google',{})
            check(state['revision']==snapshot['revision'] and
                  (google.get('pending_client_ref') or google.get('client_ref'))==ref,'GOOGLE_CLIENT_CONFLICT',409)
        registration.before_commit=before_commit
        return registration
