"""Offline, all-account backup and staging restore; never activate old state."""
from contextlib import closing,ExitStack
import json
from pathlib import Path,PurePosixPath
import sqlite3
import time

from phase3.receive_recovery import (need,regular,readonly,private_mkdir,tree,copy_tree,snapshot,report,digest)
from phase3.gmail_registration import CredentialGenerations
from phase3.product_config import ProductConfiguration,identifier
from phase3.v1_receiver import source_identity,source_key,source_lock_names,file_lock,ReceiverSecrets
from phase3.mail_settings import MailSecretStore,secret_identity
from phase3.receive_runtime import identity_digest


def inventory(path,ids):
    """Read one consistent settings snapshot; include disabled registered accounts."""
    with closing(readonly(path)) as db:
        db.row_factory=sqlite3.Row;db.execute('BEGIN')
        need(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok')
        head=db.execute('SELECT saved,requested FROM product_head WHERE singleton=1').fetchone()
        need(head and head['saved']==head['requested'] and head['requested']>0)
        config=ProductConfiguration.from_dict(json.loads(db.execute('SELECT snapshot FROM product_revisions WHERE revision=?',(head['requested'],)).fetchone()[0]))
        records=[dict(r) for r in db.execute('SELECT * FROM product_receive_migrations ORDER BY account')]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='product_receive_init_requests'").fetchone():
            need(not db.execute("SELECT 1 FROM product_receive_init_requests WHERE state IN ('QUEUED','RUNNING')").fetchone())
        # A half-created state may contain UID evidence: do not silently omit it.
        need(all(r['state']=='IMPORTED' for r in records))
        need(len(records)==len(ids) and {r['id'] for r in records}==set(ids))
        need(len({r['state_ref'] for r in records})==len(records) and len({r['account'] for r in records})==len(records))
        data=config.to_dict();sources=set()
        for r in records:
            identifier(r['state_ref']);identifier(r['id']);identifier(r['account'])
            a=data['mail_accounts'].get(r['account']);need(a and a.get('receive') and a['receive'].get('imap'))
            receiver=a['receive'];g=data['gmail_accounts'][receiver['gmail_account_id']]
            identity=json.loads(r['identity']);need(source_identity(receiver,g)==identity)
            key=source_key(identity);need(key not in sources);sources.add(key)
        need(set(config.selected_accounts('receive'))<={r['account'] for r in records})
        return records,head['requested'],data


def contexts(config):
    ids=[config['migration_id']]+[e['migration_id'] for e in config.get('additional_receivers',[])]
    need(0<len(ids)<=64 and len(set(ids))==len(ids))
    records,revision,data=inventory(config['settings_db'],ids)
    vault=MailSecretStore(config['imap_secret_directory']);oauth=ReceiverSecrets(config['oauth_directory'])
    ntfy=ReceiverSecrets(config['notification_secret_directory'])
    root=Path(config['state_root']).absolute();CredentialGenerations(root)
    for r in records:
        state=root/r['state_ref'];CredentialGenerations(state);regular(state/'data/state.db')
        a=data['mail_accounts'][r['account']];s=a['receive']['imap']
        vault.resolve_password(s['credential_ref'],secret_identity(r['account'],'imap',s))
        p=data['receive_profiles'][a['receive']['profile_ref']];oauth.token_path(p['oauth_ref'])
        if p['notification_token_ref']:ntfy.load(p['notification_token_ref'])
    return records,revision


def preflight(config):
    records,revision=contexts(config)
    return dict(schema=2,settings_revision=revision,start_authorized=False,
                accounts=[dict(account_id=r['account'],migration_id=r['id'],state_ref=r['state_ref'],
                    receive_state=report(Path(config['state_root'])/r['state_ref']/'data/state.db')) for r in records])


def create_backup(config,destination,*,receiver_stopped=False):
    need(receiver_stopped is True)
    records,revision=contexts(config);destination=Path(destination).absolute()
    CredentialGenerations(destination.parent);need(not destination.exists() and not destination.is_symlink())
    roots=[Path(config['state_root']),Path(config['settings_db']).parent,
           *(Path(config[k]) for k in ('imap_secret_directory','oauth_directory','notification_secret_directory','lock_root'))]
    need(all(not destination.resolve().is_relative_to(r.resolve()) for r in roots))
    # Do not accidentally archive any activation assertion under a data mount.
    proof_paths=[config.get('takeover_file')]+[e.get('takeover_file') for e in config.get('additional_receivers',[])]+[e.get('takeover_file') for e in config.get('initialization_requests',[])]
    need(all(not Path(p).resolve().is_relative_to(root.resolve()) for p in proof_paths if p for root in roots[:1]+roots[2:5]))
    lockroot=Path(config['lock_root']);CredentialGenerations(lockroot)
    names={name for r in records for name in source_lock_names(json.loads(r['identity']))}
    with ExitStack() as locks:
        for name in sorted(names):locks.enter_context(file_lock(lockroot/name))
        need(contexts(config)==(records,revision))
        before={r['id']:report(Path(config['state_root'])/r['state_ref']/'data/state.db') for r in records}
        destination.mkdir(mode=0o700)
        snapshot(Path(config['settings_db']),destination/'settings/settings.sqlite')
        need(inventory(destination/'settings/settings.sqlite',[r['id'] for r in records])[:2]==(records,revision))
        for r in records:
            state=Path(config['state_root'])/r['state_ref'];target=destination/'states'/r['state_ref']
            copy_tree(state,target,omit=('data/state.db',));snapshot(state/'data/state.db',target/'data/state.db')
            need(report(target/'data/state.db')==before[r['id']])
        for key,folder in [('imap_secret_directory','imap'),('oauth_directory','oauth'),('notification_secret_directory','ntfy')]:copy_tree(config[key],destination/folder)
        need(contexts(config)==(records,revision))
        for r in records:need(report(Path(config['state_root'])/r['state_ref']/'data/state.db')==before[r['id']])
        files=tree(destination);need(not any(name.startswith('control/') or name.endswith('takeover.json') for name in files))
        value=dict(schema=2,complete=True,created_at=time.time(),settings_revision=revision,activation_included=False,
            accounts=[dict(account_id=r['account'],migration_id=r['id'],state_ref=r['state_ref'],
                identity_sha256=identity_digest(json.loads(r['identity'])),receive_state=before[r['id']]) for r in records],files=files)
        with (destination/'manifest.json').open('x',encoding='utf-8') as f:
            json.dump(value,f,sort_keys=True);f.flush()
            import os
            os.fsync(f.fileno())
        (destination/'manifest.json').chmod(0o600)
    return preflight_result(value)


def preflight_result(value):
    return dict(settings_revision=value['settings_revision'],accounts=value['accounts'],start_authorized=False)


def stage_restore(backup,destination):
    """Restore EVERY account to a fresh directory; no live path or startup proof."""
    backup=Path(backup).absolute();CredentialGenerations(backup)
    path=regular(backup/'manifest.json');need(path.stat().st_size<=4*1024*1024)
    v=json.loads(path.read_bytes());need(v['schema']==2 and v['complete'] is True and v['activation_included'] is False)
    need(isinstance(v['accounts'],list) and 0<len(v['accounts'])<=64)
    for name in v['files']:
        rel=PurePosixPath(name)
        need(not rel.is_absolute() and '..' not in rel.parts and '\\' not in name and
             rel.parts[0] in {'settings','states','imap','oauth','ntfy'} and not name.endswith('takeover.json'))
    actual=tree(backup);actual.pop('manifest.json');need(actual==v['files'])
    records,revision,_=inventory(backup/'settings/settings.sqlite',[a['migration_id'] for a in v['accounts']])
    need(revision==v['settings_revision'] and len(records)==len(v['accounts']))
    expected=[]
    for r in records:
        state=backup/'states'/r['state_ref']/'data/state.db'
        expected.append(dict(account_id=r['account'],migration_id=r['id'],state_ref=r['state_ref'],
            identity_sha256=identity_digest(json.loads(r['identity'])),receive_state=report(state)))
    need(v['accounts']==expected)
    # Manifest may not hide or add another account directory.
    need({p.name for p in (backup/'states').iterdir()}=={r['state_ref'] for r in records})
    destination=Path(destination).absolute();CredentialGenerations(destination.parent)
    need(not destination.exists() and not destination.is_symlink() and not destination.resolve().is_relative_to(backup.resolve()))
    destination.mkdir(mode=0o700);copy_tree(backup,destination);need(tree(backup)==tree(destination))
    return dict(staged=True,start_authorized=False,live_overwritten=False,accounts_verified=len(records),settings_restoration_requires_review=True)
