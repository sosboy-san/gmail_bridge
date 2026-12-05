"""Refresh Web-registered grants into a separate private cache, never the grant.

The caller opts into network access. No credential or queue mutation on import.
Transport reuses the reviewed GoogleRenewal token/profile requests and TLS policy.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from deploy.beta_gmail_refresh import TOKEN_URL, PROFILE_URL, RenewalError
from phase3.config import private_file
from phase3.configured_send import RegisteredGoogle
from phase3.gmail_registration import CredentialGenerations, SCOPES
from phase3.product_config import ProductConfigError, identifier, require
from phase3.v1_receiver import file_lock


def token(value):
    require(isinstance(value,str) and 0<len(value)<=16384 and
            all(32<ord(c)<127 for c in value),'REFERENCE_UNAVAILABLE')
    return value


class RefreshingRegisteredGoogle(RegisteredGoogle):
    def __init__(self,credentials,cache,client_file,transport,*,clock=time.time,allow_network=False):
        super().__init__(credentials,clock=clock)
        self.cache=CredentialGenerations(cache)
        self.client_file=Path(client_file);self.transport=transport;self.allow_network=allow_network

    def _write(self,path,value):
        self.cache._check(self.cache.root,directory=True)
        if path.exists() or path.is_symlink():self.cache._check(path)
        fd,name=tempfile.mkstemp(prefix='.google-refresh-',dir=self.cache.root)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as stream:
                json.dump(self.cache.encode(value,encrypt=value.get('protected_grant',False)),stream,sort_keys=True)
                stream.flush();os.fsync(stream.fileno())
            os.replace(name,path)
            if os.name=='posix':
                d=os.open(self.cache.root,os.O_RDONLY)
                try:os.fsync(d)
                finally:os.close(d)
        finally:Path(name).unlink(missing_ok=True)

    def public(self,gmail):
        """Read effective metadata only; GET must never refresh credentials."""
        ref=gmail['authorization_ref'];original=self.credentials.root/(ref+'.json')
        value=self.credentials.public(ref)
        if value is None:return None
        path=self.cache.root/(ref+'.json')
        if not path.exists():return value
        self.credentials._check(original);self.cache._check(path)
        require(path.stat().st_size<=131072,'REFERENCE_UNAVAILABLE')
        stored=self.cache.read_file(path)
        if (stored.get('source_sha256')!=hashlib.sha256(original.read_bytes()).hexdigest() or
            stored.get('client_sha256')!=hashlib.sha256(private_file(self.client_file)).hexdigest()):return value
        require(stored.get('mailbox')==gmail['mailbox'] and set(stored.get('scopes',[]))==set(value['scopes']),
                'REFERENCE_UNAVAILABLE')
        return {**value,**{k:stored[k] for k in ('expires_at','verified_at')},
                'reauthorization_required':bool(stored.get('reauthorization_required'))}

    def load(self,gmail):
        try:return self._load(gmail)
        except ProductConfigError:raise
        except Exception:raise ProductConfigError('REFERENCE_UNAVAILABLE') from None

    def _load(self,gmail):
        ref=gmail['authorization_ref'];identifier(ref)
        original=self.credentials.root/(ref+'.json');self.credentials._check(original)
        require(original.stat().st_size<=65536,'REFERENCE_UNAVAILABLE')
        raw=original.read_bytes();envelope=json.loads(raw);grant=self.credentials.decode(envelope)
        require(grant['mailbox']==gmail['mailbox'],'GMAIL_REAUTHORIZATION_REQUIRED')
        scopes=set(grant['scopes'])
        require(set(SCOPES['send_only'])<=scopes or
                bool({'https://www.googleapis.com/auth/gmail.modify','https://mail.google.com/'} & scopes),'GMAIL_REAUTHORIZATION_REQUIRED')
        client_raw=private_file(self.client_file);document=json.loads(client_raw)
        require(len(document)==1 and next(iter(document)) in ('web','installed','authorized_user'),'REFERENCE_UNAVAILABLE')
        client=next(iter(document.values()))
        require(client.get('token_uri')==TOKEN_URL,'REFERENCE_UNAVAILABLE')
        identity=dict(source_sha256=hashlib.sha256(raw).hexdigest(),client_sha256=hashlib.sha256(client_raw).hexdigest())
        path=self.cache.root/(ref+'.json');lock=self.cache.root/(ref+'.lock')
        if lock.exists() or lock.is_symlink():self.cache._check(lock)
        with file_lock(lock):
            current={**grant,**identity,'next_attempt_at':0,'reauthorization_required':False,
                     'protected_grant':'google_encrypted_v1' in envelope}
            if path.exists() or path.is_symlink():
                self.cache._check(path);require(path.stat().st_size<=131072,'REFERENCE_UNAVAILABLE')
                stored=self.cache.read_file(path)
                # A replaced grant/client must not inherit another credential's cache.
                if all(stored.get(k)==v for k,v in identity.items()):current=stored
            require(current['mailbox']==gmail['mailbox'] and set(current['scopes'])==scopes,'REFERENCE_UNAVAILABLE')
            now=self.clock();expires=current['expires_at']
            require(type(expires) in (int,float) and expires<=now+86400,'REFERENCE_UNAVAILABLE')
            fresh=token(current['access_token'])
            if expires>now+600:return fresh
            if current.get('reauthorization_required'):
                raise ProductConfigError('GMAIL_REAUTHORIZATION_REQUIRED')
            if not self.allow_network or current.get('next_attempt_at',0)>now:
                require(expires>now,'GMAIL_REAUTHORIZATION_REQUIRED');return fresh
            require(bool(current.get('refresh_token')),'GMAIL_REAUTHORIZATION_REQUIRED')
            try:
                response=self.transport(TOKEN_URL,form=dict(grant_type='refresh_token',
                    client_id=client['client_id'],client_secret=client['client_secret'],
                    refresh_token=token(current['refresh_token'])))
                new_token=token(response.get('access_token'))
                duration=response.get('expires_in')
                require(str(response.get('token_type','')).lower()=='bearer' and
                        type(duration) is int and 1200<=duration<=7200,'REFERENCE_UNAVAILABLE')
                if 'scope' in response:require(set(response['scope'].split())==scopes,'GMAIL_REAUTHORIZATION_REQUIRED')
                if 'refresh_token' in response:
                    current['refresh_token']=token(response['refresh_token'])
                    # Preserve provider rotation even when the following profile GET fails.
                    self._write(path,current)
                profile=self.transport(PROFILE_URL,token=new_token)
                require(profile.get('emailAddress','').casefold()==gmail['mailbox'].casefold(),
                        'GMAIL_REAUTHORIZATION_REQUIRED')
                current.update(access_token=new_token,expires_at=now+duration,verified_at=int(now),
                               next_attempt_at=0,reauthorization_required=False)
                self._write(path,current);return new_token
            except Exception as error:
                current.update(next_attempt_at=now+900,reauthorization_required=
                    isinstance(error,RenewalError) and str(error)=='REAUTH_REQUIRED')
                self._write(path,current)
                # A failed candidate never replaces the last verified access token.
                require(expires>now and not current['reauthorization_required'],'GMAIL_REAUTHORIZATION_REQUIRED')
                return fresh
