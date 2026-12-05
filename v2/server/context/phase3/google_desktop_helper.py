"""Build a credential-free local authorization helper download for this client."""
import hashlib,json
from contextlib import closing
from pathlib import Path
from phase3.errors import check
from phase3.gmail_registration import gmail_use,SCOPES,REGISTRATION_SCOPES,PREFIX


def helper_download(controller):
    state=controller.installation.snapshot();choice=state['choices'].get('google',{})
    ref=choice.get('pending_client_ref') or choice.get('client_ref');check(ref,'GOOGLE_CLIENT_NOT_CONFIGURED',409)
    path=controller.installation.vault.root/(ref+'.json');controller.installation.vault._check(path)
    client=json.loads(path.read_bytes());check(set(client)=={'installed'},'GOOGLE_DESKTOP_HELPER_REQUIRED',409)
    registration=controller.registration_factory(ref)
    with closing(registration.store_factory()) as store:settings=store.current()['settings'] or {}
    accounts=settings.get('gmail_accounts',{});check(len(accounts)<=1,'SETUP_SINGLE_GMAIL_REQUIRED')
    gid=next(iter(accounts),'gmail-1');usage=gmail_use(settings,gid)
    scopes=set(SCOPES.get(usage,REGISTRATION_SCOPES))
    if registration.receive_drive and usage in ('receive_only','both'):scopes.add(PREFIX+'drive.file')
    source=(Path(__file__).with_name('management_web')/'google_authorize.py').read_text(encoding='utf-8')
    source=source.replace('DEFAULT_SCOPES = None','DEFAULT_SCOPES = '+repr(sorted(scopes)))
    source=source.replace('EXPECTED_CLIENT_SHA256 = None','EXPECTED_CLIENT_SHA256 = '+repr(hashlib.sha256(client['installed']['client_id'].encode()).hexdigest()))
    return {'filename':'gmail-bridge-google-authorize.py','source':source,'scopes':sorted(scopes)}
