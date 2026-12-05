"""Explicit management import. Fixed Google endpoints; never trusts token metadata.

Uploaded authorized-user JSON is a candidate. Refresh and profile verification
prove its current account before the owner confirms a configuration change.
"""
import json
from contextlib import closing

from phase3.errors import check
from phase3.gmail_registration import SCOPES, REGISTRATION_SCOPES, PREFIX, DRIVE_SHARING_SCOPE, GMAIL_FULL_SCOPE, gmail_use
from phase3.product_config import identifier, mailbox

FULL_MAIL=GMAIL_FULL_SCOPE


def secret(value,limit):
    check(isinstance(value,str) and 0<len(value)<=limit and
          all(32<ord(c)<127 for c in value),'GOOGLE_TOKEN_IMPORT_INVALID')
    return value


def import_token(controller,body,principal,switch_guard,reauthorization_guard=None):
    check(isinstance(body,dict) and set(body)=={'client_revision','expected_revision','account_id','route','token'},
          'GOOGLE_TOKEN_IMPORT_INVALID')
    check(body['route'] in ('token','credentials') and type(body['expected_revision']) is int,
          'GOOGLE_TOKEN_IMPORT_INVALID')
    identifier(body['account_id'])
    check(bool(getattr(principal,'session_tag',None)),'MANAGEMENT_IDENTITY_REQUIRED',403)
    state=controller.installation.snapshot()
    check(type(body['client_revision']) is int and state['revision']==body['client_revision'],'GOOGLE_CLIENT_CONFLICT',409)
    value=body['token'];check(isinstance(value,dict),'GOOGLE_TOKEN_IMPORT_INVALID')
    client_id=secret(value.get('client_id'),512);secret_value=secret(value.get('client_secret'),4096)
    refresh=secret(value.get('refresh_token'),16384)
    check(client_id.endswith('.apps.googleusercontent.com') and
          value.get('token_uri','https://oauth2.googleapis.com/token')=='https://oauth2.googleapis.com/token',
          'GOOGLE_TOKEN_IMPORT_INVALID')
    client={'authorized_user':dict(client_id=client_id,client_secret=secret_value,
        auth_uri='https://accounts.google.com/o/oauth2/auth',token_uri='https://oauth2.googleapis.com/token')}
    if body['route']=='credentials':
        choice=state['choices'].get('google',{});ref=choice.get('pending_client_ref') or choice.get('client_ref')
        check(ref,'GOOGLE_CLIENT_NOT_CONFIGURED',409)
        path=controller.installation.vault.root/(ref+'.json');controller.installation.vault._check(path)
        registered=json.loads(path.read_bytes());kind=next(iter(registered))
        check(kind=='installed' and registered[kind].get('client_id')==client_id and
              registered[kind].get('client_secret')==secret_value,'GOOGLE_TOKEN_CLIENT_MISMATCH')
        client=registered
    # Do not modify the installation's active/pending choices before confirmation.
    ref=controller.installation.vault.publish(client)
    def before_commit():
        check(controller.installation.snapshot()['revision']==state['revision'],'GOOGLE_CLIENT_CONFLICT',409)
    def activate():
        with controller.installation.transaction() as (_,current):
            check(current['revision']==state['revision'],'GOOGLE_CLIENT_CONFLICT',409)
            current['choices'].setdefault('google',{})['client_ref']=ref
            current['choices']['google'].pop('pending_client_ref',None)
            current['revision']+=1
    registration=controller.registration_factory(ref,activate)
    registration.switch_guard=switch_guard;registration.before_commit=before_commit
    registration.reauthorization_guard=reauthorization_guard or switch_guard
    with closing(registration.store_factory()) as store:current=store.current()
    check(current['saved_revision']==body['expected_revision'],'SETTINGS_REVISION_CONFLICT',409)
    accounts=(current['settings'] or {}).get('gmail_accounts',{})
    check(not accounts or body['account_id'] in accounts,'INTEGRATED_GMAIL_CHANGE_REQUIRES_MIGRATION')
    if accounts:registration.reauthorization_guard()
    tokens=registration.provider.refresh(refresh)
    check(isinstance(tokens,dict) and str(tokens.get('token_type','')).lower()=='bearer','GOOGLE_TOKEN_IMPORT_INVALID')
    secret(tokens.get('access_token'),16384)
    tokens['refresh_token']=secret(tokens.get('refresh_token',refresh),16384)
    check(type(tokens.get('expires_in')) is int and 60<=tokens['expires_in']<=86400,'GOOGLE_TOKEN_IMPORT_INVALID')
    scopes=set(tokens.get('scope','').split())
    allowed=set(REGISTRATION_SCOPES).union(*map(set,SCOPES.values()))|{FULL_MAIL,PREFIX+'drive.file',DRIVE_SHARING_SCOPE}
    check(scopes and scopes<=allowed,'GOOGLE_SCOPE_MISMATCH')
    usage=gmail_use(current['settings'],body['account_id'])
    required=set(SCOPES.get(usage,REGISTRATION_SCOPES))
    if registration.receive_drive and usage in ('receive_only','both'):required.add(PREFIX+'drive.file')
    satisfied=scopes|({s for s in required if s.startswith(PREFIX+'gmail.')} if FULL_MAIL in scopes else set())
    if PREFIX+'gmail.modify' in scopes:
        # Gmail accepts modify for both getProfile and messages.insert.
        satisfied.update((PREFIX+'gmail.readonly', PREFIX+'gmail.insert'))
    check(required<=satisfied,'GOOGLE_SCOPE_MISMATCH')
    actual=registration.provider.profile(tokens['access_token']).get('emailAddress');mailbox(actual)
    previous=accounts.get(body['account_id'],{}).get('mailbox')
    if previous and previous.casefold()!=actual.casefold():switch_guard()
    check(all(ord(c)>=33 and ord(c)!=127 for c in actual),'GOOGLE_MAILBOX_INVALID')
    attempt=dict(account_id=body['account_id'],expected_revision=body['expected_revision'],mode='auto',
                 owner=principal.session_tag,scopes=tuple(sorted(scopes)),confirm_account_change=True)
    result=registration.stage_verified(attempt,tokens,actual)
    return registration,result
