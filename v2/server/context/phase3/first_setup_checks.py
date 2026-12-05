"""Read-only environment checks and a Pocket ID change plan.

All I/O ports are supplied by the installer from pinned destinations. The Web
request cannot provide an API key, arbitrary file path, or HTTP fetch function.
No automatic Google reauthorization or changes to existing tokens occur here.
"""
from dataclasses import dataclass
import copy
import re
import time
from urllib.parse import urlsplit

from phase3.errors import check
from phase3.gmail_registration import SCOPES
from phase3.first_setup import https_origin
from phase3.oidc import public_keys


@dataclass(frozen=True)
class OwnerEvidence:
    subject: str


def authenticated_owner(authenticator, token):
    """Existing Principal holds a session tag, not a public subject claim."""
    check(getattr(authenticator,'required_scope',None)=='bridge.manage','SETUP_OWNER_AUTH_REQUIRED',403)
    authenticator.authenticate(token)
    return OwnerEvidence(authenticator.subject)


def validate_google_client(value, callback, *, allow_desktop=False):
    kinds=({'web','installed','authorized_user'} if allow_desktop else {'web'})
    check(isinstance(value,dict) and len(value)==1 and next(iter(value)) in kinds, 'SETUP_GOOGLE_WEB_CLIENT_REQUIRED')
    kind=next(iter(value));web=value[kind]
    check(isinstance(web,dict) and isinstance(web.get('client_id'),str)
          and web['client_id'].endswith('.apps.googleusercontent.com')
          and 0<len(web['client_id'])<=512 and isinstance(web.get('client_secret'),str)
          and 0<len(web['client_secret'])<=4096
          and web.get('auth_uri')=='https://accounts.google.com/o/oauth2/auth'
          and web.get('token_uri')=='https://oauth2.googleapis.com/token'
          and (kind!='web' or isinstance(web.get('redirect_uris'),list) and callback in web['redirect_uris']),
          'SETUP_GOOGLE_CLIENT_CALLBACK_INVALID')
    return web


class EnvironmentChecks:
    def __init__(self, *, https_probe, identity_read, google_read, migration_read, readiness, owner_read=None):
        self.https_probe=https_probe
        self.identity_read=identity_read
        self.google_read=google_read
        self.migration_read=migration_read
        self.readiness=readiness
        self.owner_read=owner_read

    def initial_owner(self, env, response):
        check(callable(self.owner_read),'SETUP_OWNER_CHECK_NOT_CONNECTED',503)
        # The pinned Pocket adapter verifies the newly issued session/subject;
        # it must not infer ownership from a public "users exist" response.
        result=self.owner_read(env,response)
        check(result.get('verified') is True and result.get('subject'), 'SETUP_OWNER_MISMATCH',409)
        return result

    def https(self, choice, callbacks):
        origin=https_origin(choice['origin'])
        # The pinned adapter must verify certificate chain AND hostname, and
        # return the effective URL after a same-origin route challenge. No
        # redirects, TLS bypass, or browser-supplied "verified" booleans.
        result=self.https_probe(origin)
        check(result.get('certificate_verified') is True and result.get('origin')==origin
              and result.get('route_verified') is True, 'SETUP_TLS_NOT_VERIFIED',409)
        return {'verified':True}

    def pocket(self, choice, callbacks):
        issuer=https_origin(choice['issuer'])
        result=self.identity_read(issuer)
        discovery=result['discovery']
        check(discovery['issuer']==issuer and result.get('tls_verified') is True,
              'SETUP_ISSUER_MISMATCH',409)
        # Version 1 of this installer supports same-origin Pocket ID endpoints.
        # Advanced split endpoint layouts require an explicit server-side pin.
        for name in ('authorization_endpoint','token_endpoint','jwks_uri'):
            check(urlsplit(discovery[name]).netloc==urlsplit(issuer).netloc
                  and urlsplit(discovery[name]).scheme=='https', 'SETUP_IDENTITY_ENDPOINT_INVALID')
        public_keys(result['jwks'])
        check(set(callbacks.values()) <= set(result['registered_callbacks']), 'SETUP_CALLBACK_MISSING',409)
        # This evidence comes from existing signed-token authentication, not
        # from the admin REST API's unsigned user listing.
        principal=result['principal']
        check(result.get('management_scope')=='bridge.manage' and result.get('sending_scope')=='bridge'
              and result.get('signature_verified') is True and result.get('audience_verified') is True
              and getattr(principal,'subject',None), 'SETUP_IDENTITY_NOT_VERIFIED',409)
        return dict(verified=True,subject=principal.subject)

    def google(self, choice, callbacks):
        result=self.google_read(choice.get('client_ref'))
        validate_google_client(result['client'],callbacks['google'])
        check(result.get('profile_verified') is True and result.get('token_valid') is True,
              'SETUP_GOOGLE_NOT_VERIFIED',409)
        # Reuse only scopes sufficient for the configured external accounts.
        usage=result.get('usage')
        required=set(SCOPES[usage]) if usage in SCOPES else {'https://www.googleapis.com/auth/gmail.readonly'}
        check(required<=set(result['scopes']), 'SETUP_GOOGLE_SCOPE_MISSING',409)
        return dict(verified=True,mailbox=result['mailbox'],scopes=sorted(set(result['scopes'])),
                    refresh_available=result.get('refresh_available') is True)

    def migration(self, choice, callbacks):
        result=self.migration_read(choice['mode'])
        if choice['mode']=='existing':
            check(result.get('state')=='IMPORTED' and result.get('source_unchanged') is True
                  and result.get('all_rows_match') is True and result.get('legacy_stopped') is True,
                  'SETUP_MIGRATION_NOT_VERIFIED',409)
        else:
            check(result.get('state')=='NEW' and result.get('no_existing_mail_state') is True,
                  'SETUP_EXISTING_INSTALLATION_REQUIRES_MIGRATION',409)
        return {'verified':True}

    def normal_ready(self, state):
        result=self.readiness()
        check(all(result.get(k) is True for k in
                  ('host_permit','settings_applied','sender_disabled','legacy_stopped','same_integrated_gmail')),
              'SETUP_NORMAL_START_NOT_READY',409)
        return {'verified':True}


class ExistingGoogleCheck:
    """Use the proven GoogleProvider.profile GET, without renewing/replacing tokens.

    The installer supplies protected read-only loaders. A newly registered Web
    client does not inherit an old client's grant. Expired grants remain intact
    and require the existing, separately authorized refresh/consent workflow.
    """
    def __init__(self, *, client_read, grant_read, provider, expected_mailbox, usage=None, clock=time.time):
        self.client_read,self.grant_read,self.provider=client_read,grant_read,provider
        self.expected_mailbox,self.usage,self.clock=expected_mailbox,usage,clock

    def __call__(self, client_ref):
        client=self.client_read(client_ref); grant=self.grant_read()
        web=client.get('web',{})
        check(grant.get('client_id')==web.get('client_id') and isinstance(grant.get('expires_at'),(int,float))
              and grant['expires_at']>self.clock() and isinstance(grant.get('access_token'),str),
              'SETUP_GOOGLE_EXISTING_GRANT_UNAVAILABLE',409)
        actual=self.provider(web).profile(grant['access_token']).get('emailAddress')
        check(isinstance(actual,str) and actual.casefold()==self.expected_mailbox.casefold(),
              'SETUP_GOOGLE_ACCOUNT_MISMATCH',409)
        return dict(client=client,profile_verified=True,token_valid=True,mailbox=actual,
                    scopes=grant['scopes'],usage=self.usage,
                    refresh_available=bool(grant.get('refresh_token')))


def pocket_client_plan(current, *, client_id, callback, confidential):
    """Plan only the Bridge-owned client; preserve unrelated callbacks/clients.

    An existing ID is a server-configured pin. Do not select an arbitrary
    same-name client, change its authentication type, or replace its callbacks.
    API/resource grants need a separate owner-reviewed plan; no broad defaults.
    """
    check(isinstance(client_id,str) and re.fullmatch('[A-Za-z0-9_-]{2,128}',client_id), 'SETUP_POCKET_CLIENT_INVALID')
    if current is None:
        return {'method':'POST','path':'/api/oidc/clients','body':{
            'id':client_id,'name':'Gmail Bridge 2.0','callbackURLs':[callback],'isPublic':not confidential,
            'pkceEnabled':True,'isGroupRestricted':True,'skipConsent':False}}
    check(current.get('id')==client_id and current.get('isPublic') is (not confidential)
          and isinstance(current.get('callbackURLs'),list), 'SETUP_POCKET_CLIENT_CONFLICT',409)
    if callback in current['callbackURLs']: return None
    # Preserve the provider's complete editable record; never drop existing
    # logout callbacks, algorithms or security settings in a PUT update.
    editable={'name','description','callbackURLs','logoutCallbackURLs','backchannelLogoutURL',
              'isPublic','pkceEnabled','requiresReauthentication','requiresPushedAuthorizationRequests',
              'skipConsent','credentials','launchURL','hasLogo','hasDarkLogo','logoUrl','darkLogoUrl',
              'isGroupRestricted','accessTokenDurationMinutes','refreshTokenDurationMinutes'}
    body=copy.deepcopy({k:v for k,v in current.items() if k in editable})
    body['callbackURLs']=[*current['callbackURLs'],callback]
    return {'method':'PUT','path':'/api/oidc/clients/'+client_id,'body':body}


def runtime_permit(installation, permit):
    """Setup can withhold an existing permit; it can never grant or renew one."""
    try: return installation.snapshot()['mode']=='normal' and bool(permit())
    except Exception: return False
