"""Offline receive preflight, protected backup and staging-only restoration.

Never imports an INI, changes a live DB, issues a takeover proof or starts mail.
Backup serializes with the receiver; other independent consumers are not restored.
"""
from contextlib import closing
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import time

from deploy.receive_state_check import report
from phase3.gmail_registration import CredentialGenerations
from phase3.mail_settings import MailSecretStore, secret_identity
from phase3.product_config import ProductConfiguration, identifier
from phase3.receive_runtime import identity_digest
from phase3.v1_receiver import ReceiverSecrets, file_lock, source_identity


def need(value):
    if not value: raise ValueError('RECEIVE_RECOVERY_REVIEW_REQUIRED')


def regular(path):
    path = Path(path).absolute()
    need(all(not p.is_symlink() for p in (path, *path.parents)))
    need(path.is_file() and path.stat().st_nlink == 1)
    if os.name == 'posix':
        need(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077)
        need('system.posix_acl_access' not in os.listxattr(path))
    return path


def readonly(path):
    return sqlite3.connect(regular(path).as_uri() + '?mode=ro', uri=True, timeout=10)


def context(config):
    """Check the CURRENT v2 head, not the old 221-row migration snapshot."""
    with closing(readonly(config['settings_db'])) as db:
        db.row_factory = sqlite3.Row
        need(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
        record = db.execute('SELECT * FROM product_receive_migrations WHERE id=?',
                            (config['migration_id'],)).fetchone()
        need(record and record['state'] == 'IMPORTED'); record = dict(record)
        identifier(record['state_ref'])
        head = db.execute('SELECT saved,requested FROM product_head WHERE singleton=1').fetchone()
        need(head and head['saved'] == head['requested'] and head['requested'] > 0)
        snapshot = ProductConfiguration.from_dict(json.loads(db.execute(
            'SELECT snapshot FROM product_revisions WHERE revision=?', (head['requested'],)).fetchone()[0]))
        need(snapshot.selected_accounts('receive') == (record['account'],))
        value = snapshot.to_dict(); account = value['mail_accounts'][record['account']]
        receiver = account['receive']; gmail = value['gmail_accounts'][receiver['gmail_account_id']]
        need(source_identity(receiver, gmail) == json.loads(record['identity']))
    state = Path(config['state_root']) / record['state_ref']
    regular(state / 'data/state.db')
    vault = MailSecretStore(config['imap_secret_directory'])
    vault.resolve_password(receiver['imap']['credential_ref'],
                           secret_identity(record['account'], 'imap', receiver['imap']))
    profile = value['receive_profiles'][receiver['profile_ref']]
    ReceiverSecrets(config['oauth_directory']).token_path(profile['oauth_ref'])
    notifications = ReceiverSecrets(config['notification_secret_directory'])
    if profile['notification_token_ref']: notifications.load(profile['notification_token_ref'])
    return record, state, head['saved']


def preflight(config):
    if config.get('additional_receivers'):
        from phase3.multi_receive_recovery import preflight as multiple
        return multiple(config)
    record, state, revision = context(config)
    return dict(schema=1, migration_id=record['id'], state_ref=record['state_ref'],
                identity_sha256=identity_digest(json.loads(record['identity'])),
                settings_revision=revision, receive_state=report(state / 'data/state.db'),
                external_checks_required=['V1_STOPPED_RESTART_DISABLED', 'V2_STOPPED_BEFORE_RECOVERY',
                    'NETWORK_DNS_TLS_REVIEW', 'CURRENT_GMAIL_AUTHORIZATION', 'FRESH_ROOT_BOOT_PROOF'],
                start_authorized=False)


def private_mkdir(path):
    path = Path(path)
    if not path.exists():
        private_mkdir(path.parent); path.mkdir(mode=0o700)
    CredentialGenerations(path)


def tree(root):
    root = Path(root).absolute(); CredentialGenerations(root)
    result = {}
    for path in root.rglob('*'):
        need(not path.is_symlink())
        if path.is_dir(): CredentialGenerations(path); continue
        regular(path)
        if path.name.endswith(('.lock', '-wal', '-shm')): continue
        result[path.relative_to(root).as_posix()] = digest(path)
    return result


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024 * 1024), b''): value.update(chunk)
    return value.hexdigest()


def copy_tree(source, destination, *, omit=()):
    before = tree(source)
    private_mkdir(destination)
    for name, expected_hash in before.items():
        if name in omit: continue
        target = destination / name; private_mkdir(target.parent)
        with (Path(source) / name).open('rb') as src, target.open('xb') as stream:
            shutil.copyfileobj(src, stream, length=1024 * 1024)
            stream.flush(); os.fsync(stream.fileno())
        target.chmod(0o600)
        need(digest(target) == expected_hash)
    need(tree(source) == before)


def snapshot(source, target):
    private_mkdir(target.parent)
    need(not target.exists())
    with closing(readonly(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst); need(dst.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
    target.chmod(0o600)


def create_backup(config, destination, *, receiver_stopped=False):
    if config.get('additional_receivers'):
        from phase3.multi_receive_recovery import create_backup as multiple
        return multiple(config,destination,receiver_stopped=receiver_stopped)
    # A long backup must not contend with the next receive cycle. This is an
    # operator assertion after GUI stop, not an automatic Docker-state check.
    need(receiver_stopped is True)
    destination = Path(destination).absolute(); CredentialGenerations(destination.parent)
    need(not destination.exists() and not destination.is_symlink())
    # Same lock/identity as OwnershipGate; no IMAP/Gmail/ntfy call takes place.
    record, state, _ = context(config)
    roots = [state, Path(config['settings_db']).parent,
             *(Path(config[k]) for k in ('imap_secret_directory', 'oauth_directory', 'notification_secret_directory', 'lock_root'))]
    need(all(not destination.resolve().is_relative_to(root.resolve()) for root in roots))
    lock_name = hashlib.sha256(json.dumps(json.loads(record['identity'])['imap'], sort_keys=True).encode()).hexdigest() + '.lock'
    CredentialGenerations(config['lock_root'])
    with file_lock(Path(config['lock_root']) / lock_name):
        # A settings transaction snapshots revisions and the receive state binding.
        with closing(readonly(config['settings_db'])) as settings:
            settings.execute('BEGIN'); settings.execute('SELECT saved FROM product_head').fetchone()
            record2, state2, revision = context(config)
            need(record2 == record and state2 == state)
            destination.mkdir(mode=0o700)
            (destination / 'settings').mkdir(mode=0o700)
            with closing(sqlite3.connect(destination / 'settings/settings.sqlite')) as dst:
                settings.backup(dst); need(dst.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
            settings.execute('COMMIT')  # Do not block Web settings edits while copying files.
            (destination / 'settings/settings.sqlite').chmod(0o600)
            target = destination / 'states' / record['state_ref']
            copy_tree(state, target, omit=('data/state.db',))
            snapshot(state / 'data/state.db', target / 'data/state.db')
            for key, folder in [('imap_secret_directory','imap'), ('oauth_directory','oauth'),
                                ('notification_secret_directory','ntfy')]:
                copy_tree(config[key], destination / folder)
            # Concurrent Web edits cannot silently mix settings versions.
            need(context(config)[2] == revision)
            need(report(state / 'data/state.db') == report(target / 'data/state.db'))
            manifest = dict(schema=1, complete=True, created_at=time.time(), migration_id=record['id'],
                state_ref=record['state_ref'], settings_revision=revision,
                receive_state=report(target / 'data/state.db'), files=tree(destination),
                activation_included=False)
            with (destination / 'manifest.json').open('x', encoding='utf-8') as stream:
                json.dump(manifest, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
            (destination / 'manifest.json').chmod(0o600)
    return manifest['receive_state']


def stage_restore(backup, destination):
    """Verify an archive, then copy to a NEW private directory. No live overwrite."""
    backup = Path(backup).absolute(); CredentialGenerations(backup)
    path = regular(backup / 'manifest.json'); need(path.stat().st_size <= 4 * 1024 * 1024)
    value = json.loads(path.read_bytes())
    if value.get('schema')==2:
        from phase3.multi_receive_recovery import stage_restore as multiple
        return multiple(backup,destination)
    need(value['schema'] == 1 and value['complete'] is True and value['activation_included'] is False)
    identifier(value['state_ref'])
    for name in value['files']:
        rel = PurePosixPath(name)
        need(not rel.is_absolute() and '..' not in rel.parts and '\\' not in name)
    actual = tree(backup); actual.pop('manifest.json')
    need(actual == value['files'])
    need(not any(name.startswith('control/') or name.endswith('takeover.json') for name in actual))
    need(report(backup / 'states' / value['state_ref'] / 'data/state.db') == value['receive_state'])
    destination = Path(destination).absolute(); CredentialGenerations(destination.parent)
    need(not destination.exists() and not destination.is_symlink())
    need(not destination.resolve().is_relative_to(backup.resolve()))
    destination.mkdir(mode=0o700)
    copy_tree(backup, destination)
    need(tree(destination) == tree(backup))
    return dict(staged=True, start_authorized=False, live_overwritten=False,
                settings_restoration_requires_review=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'backup', 'stage-restore'))
    parser.add_argument('--config'); parser.add_argument('--backup'); parser.add_argument('--destination')
    parser.add_argument('--receiver-stopped', action='store_true')
    args = parser.parse_args(argv)
    try:
        if os.name != 'posix': raise ValueError('RECEIVE_POSIX_REQUIRED')
        if args.action == 'stage-restore':
            stage_restore(args.backup, args.destination); print('RECEIVE_RESTORE_STAGED_NOT_ACTIVATED')
        else:
            config = json.loads(Path(args.config).read_bytes())
            if args.action == 'check': print(json.dumps(preflight(config), sort_keys=True))
            else:
                create_backup(config, args.destination, receiver_stopped=args.receiver_stopped)
                print('RECEIVE_BACKUP_COMPLETE')
        return 0
    except Exception:
        print('RECEIVE_RECOVERY_STOP_REVIEW_REQUIRED'); return 1


if __name__ == '__main__': raise SystemExit(main())
