import json
import shutil
import sys
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from phase3.first_setup import DESKTOP_CALLBACK, Installation, write_new
from phase3.gmail_registration import SCOPES, CredentialGenerations
from phase3.local_management import LocalLogin
from phase3.mail_settings import MailSecretStore, secret_identity
from phase3.settings_store import SettingsStore
from phase3.v1_receiver import ReceiverMigration, ReceiverSecrets, copied_database
from tests.test_fresh_receive import FreshReceiveTests
from tests.test_v1_receiver import Gmail, Imap

root = Path('/data')
installation = Installation(root/'install/installation')
def store():
    return SettingsStore(root/'settings/settings.sqlite')


vault = CredentialGenerations(root/'google', encrypt=True)
password = 'Synthetic-password-only-45'
if sys.argv[1] == 'seed':
    case = FreshReceiveTests()
    case.setUp()
    try:
        case.r.requests.request(case.body)
        assert case.r.tick()['state']=='SETUP_WAITING'
        case.state['mode']='normal'
        assert case.r.tick()['state']=='COMPLETE'
        assert len(case.f.fresh_gmail.imports)==2
        for source, target in [('states','states'),('private','mail')]:
            shutil.copytree(case.f.root/source, root/target, dirs_exist_ok=True)
        with closing(case.f.factory()) as src, closing(store()) as dest:
            src.db.backup(dest.db)
            mailbox_address = dest.current()['settings']['gmail_accounts']['gmail-main']['mailbox']
    finally:
        case.doCleanups()
    grant = dict(mailbox=mailbox_address,refresh_token='synthetic-refresh-only',
                 client_id='synthetic-id.apps.googleusercontent.com',client_secret='synthetic-secret',
                 access_token='synthetic-access-only',scopes=list(SCOPES['both']),
                 verified_at=time.time(),expires_at=time.time()+3600,refresh_available=True)
    ref = vault.publish(grant)
    with closing(store()) as settings:
        current=settings.current()
        data=current['settings']
        data['revision']+=1
        data['gmail_accounts']['gmail-main']['authorization_ref']=ref
        data['receive_profiles']['receiver-fresh']['oauth_ref']=ref
        account=data['mail_accounts']['fresh']
        smtp=dict(host='smtp.example.invalid',port=465,tls='implicit',
                  auth='password',username=account['address'])
        smtp['credential_ref']=MailSecretStore(root/'mail').publish_password(
            secret_identity('fresh','smtp',smtp),'SYNTHETIC SMTP')
        account.update(smtp=smtp,history={'gmail_account_id':'gmail-main','label_name':'QA/Sent'},
                       delivery_revision=account['delivery_revision']+1)
        settings.save(data,current['saved_revision'])
        settings.request_apply(data['revision'])
    web=dict(client_id=grant['client_id'],client_secret=grant['client_secret'],
             auth_uri='https://accounts.google.com/o/oauth2/auth',token_uri='https://oauth2.googleapis.com/token')
    client = installation.vault.publish(dict(installed=web))
    fingerprint=sha256(json.dumps(web,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    write_new(root/'control/google-client-binding.json', json.dumps(dict(client_id=grant['client_id'],
        authorization_ref=ref,mailbox=grant['mailbox'],callback=DESKTOP_CALLBACK,client_fingerprint=fingerprint)))
    with installation.transaction() as (_, state):
        state.update(mode='normal', owner='local-owner', setup_access='lan', completed_at=time.time())
        state['choices'].update(google={'client_ref':client},migration={'mode':'new'})
        state['verified'].update(google={'mailbox':mailbox_address},migration={})
    LocalLogin(root/'control',installation).enroll(password)
    # The runtime's verified completion marker, using the real installation ID.
    ready=root/'control/fresh-ready.json'
    ready.write_text(json.dumps(dict(installation=installation.snapshot()['installation_id'],
                                    mode='RECEIVE_READY',mail_network_authorized=True)))
    ready.chmod(0o600)

    print('SEED two messages imported by beta.1 using simulated mail ports')
else:
    mail=MailSecretStore(root/'mail')
    secrets=ReceiverSecrets(root/'mail')
    migration=ReceiverMigration(store,mail,secrets,root/'states')
    record=migration.status('new-fresh')
    def read(table):
        with copied_database(root/'states'/record['state_ref']) as db:
            return [dict(r) for r in db.execute('SELECT * FROM '+table)]
    with closing(store()) as settings:
        data=settings.current()['settings']
    grant=vault.read_file(root/'google'/(data['gmail_accounts']['gmail-main']['authorization_ref']+'.json'))
    state=installation.snapshot()
    client=installation.vault.read_file(installation.vault.root/(state['choices']['google']['client_ref']+'.json'))
    assert grant['refresh_token']=='synthetic-refresh-only' and client['installed']['client_id']==grant['client_id']
    account=data['mail_accounts']['fresh']
    imap=account['receive']['imap']
    mail_data=mail.read_file(root/'mail'/(imap['credential_ref']+'.json'))
    assert mail_data['password']=='SYNTHETIC FRESH'
    assert mail.resolve_password(account['smtp']['credential_ref'],secret_identity('fresh','smtp',account['smtp']))=='SYNTHETIC SMTP'
    messages, mailbox=read('messages'),read('mailbox_state')
    assert {r['uid'] for r in messages if r['status']=='imported'}=={1,2}
    assert any(str(row['uidvalidity'])=='42' for row in mailbox)
    if sys.argv[1]=='dedup':
        from phase3.fresh_receive import FreshReceive
        source, gmail=Imap(),Gmail()
        def ports(*_):
            return SimpleNamespace(imap=source,gmail=gmail,ntfy=Mock(),drive=Mock())

        worker=FreshReceive(root,enabled=True,installation=installation,ports_factory=ports)
        with closing(store()) as config:
            worker.worker.render(config.snapshot(config.status()['requested_revision']),'fresh',root/'states'/record['state_ref'])
        result=worker.tick()
        assert result['state']=='COMPLETE', result
        assert not source.fetches and not gmail.imports and read('messages')==messages
        source.uids.append(3)
        result=worker.tick()
        assert result['state']=='COMPLETE' and source.fetches==[3] and len(gmail.imports)==1, result
        print('PASS beta.2 skipped UIDs 1 and 2 and imported only new UID 3')
    else:
        print(json.dumps(dict(installation=state['installation_id'],
            google=sha256(json.dumps([grant,client],sort_keys=True).encode()).hexdigest(),
            settings=sha256(json.dumps(data,sort_keys=True).encode()).hexdigest(),
            messages=messages, mailbox=mailbox),sort_keys=True,default=str))
