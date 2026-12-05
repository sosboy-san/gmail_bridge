"""Offline, synthetic Pocket ID for loopback UI tests; never a NAS authenticator."""
import time
from urllib.parse import urlencode
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from google.auth import crypt
from phase2.request import canonical
from phase3.errors import check
from phase3.management_login import b64, ManagementLogin
from phase3.oidc import AccessAuthenticator
import hashlib
import secrets


class DemoPocket:
    demo=True
    issuer='https://pocket.example.invalid'
    client_id='demo-web-manager'
    enabled=True

    def __init__(self):
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        self.signer=crypt.RSASigner.from_string(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,serialization.NoEncryption()),key_id='demo-key')
        public=key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
        self.cache=SimpleNamespace(keys=lambda:{'demo-key':public})
        self.pending={}

    def authorization_url(self,state,challenge,nonce,redirect,audience):
        self.pending[state]=(challenge,nonce)
        return '/auth/manage/demo?'+urlencode({'state':state})

    def issue(self,nonce=None):
        now=int(time.time())
        def sign(payload,typ):
            parts=[b64(canonical({'typ':typ,'kid':'demo-key','alg':'RS256'})),b64(canonical(payload))]
            parts.append(b64(self.signer.sign('.'.join(parts).encode())))
            return '.'.join(parts)
        access=sign(dict(iss=self.issuer,sub='demo-admin',aud='https://management.example.invalid/api',
            client_id=self.client_id,scope='openid bridge.manage',iat=now,exp=now+600,jti=secrets.token_hex(16)),
            'at+jwt')
        result=dict(access_token=access,refresh_token='SYNTHETIC-POCKET-REFRESH',token_type='Bearer')
        if nonce is not None:
            result['id_token']=sign(dict(iss=self.issuer,sub='demo-admin',aud=self.client_id,
                nonce=nonce,iat=now,exp=now+600,at_hash=b64(hashlib.sha256(access.encode()).digest()[:16])),
                'JWT')
        return result

    def exchange(self,code,verifier,redirect):
        challenge,nonce=self.pending.pop(code)
        check(challenge==b64(hashlib.sha256(verifier.encode()).digest()),'DEMO_PKCE_INVALID')
        return self.issue(nonce)

    def refresh(self,token):
        check(token=='SYNTHETIC-POCKET-REFRESH','DEMO_REFRESH_INVALID')
        return self.issue()


def demo_login(origin):
    provider=DemoPocket()
    auth=AccessAuthenticator(issuer=provider.issuer,audience='https://management.example.invalid/api',
        subject='demo-admin',clients=[provider.client_id],cache=provider.cache,required_scope='bridge.manage')
    return ManagementLogin(provider,auth,origin+'/auth/manage/callback')
