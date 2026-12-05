"""Distribution receiver role. Default is offline; never auto-imports a v1 INI.

Cutover proof is an installer assertion, not Docker introspection. A human must
stop v1 and disable its restart policy before installing the root-owned proof.
Reboot invalidates it. A separate host operator can still start a legacy engine;
no lock can stop a non-cooperating v1 process. Do not run both deployments.
"""
from contextlib import closing
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import threading

from phase3.product_config import require,identifier
from phase3.settings_store import SettingsStore
from phase3.mail_settings import MailSecretStore
from phase3.v1_receiver import ReceiverMigration,ReceiverSecrets,ReceiveWorker,OwnershipGate


def identity_digest(identity):
    return hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()


class CutoverProof:
    def __init__(self,path,boot_file,record):
        self.path,self.boot,self.record=Path(path),Path(boot_file),record

    def __call__(self,identity):
        try:
            require(os.name=='posix','RECEIVE_POSIX_REQUIRED')
            require(all(not p.is_symlink() for p in (self.path,*self.path.parents)),'RECEIVE_PROOF_UNSAFE')
            info=self.path.stat()
            parent=self.path.parent.stat()
            require(parent.st_uid==0 and not parent.st_mode & 0o022,'RECEIVE_PROOF_UNSAFE')
            require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1 and
                stat.S_IMODE(info.st_mode)==0o440 and info.st_gid==os.getgid() and info.st_size<=4096,'RECEIVE_PROOF_UNSAFE')
            # Reject extended ACLs, including a writable named-user entry.
            require('system.posix_acl_access' not in os.listxattr(self.path),
                    'RECEIVE_PROOF_UNSAFE')
            value=json.loads(self.path.read_bytes())
            require(set(value)=={'migration_id','state_ref','identity_sha256','boot_id','legacy_stopped','restart_disabled'},'RECEIVE_PROOF_INVALID')
            return (value['legacy_stopped'] is True and value['restart_disabled'] is True and
                value['migration_id']==self.record['id'] and value['state_ref']==self.record['state_ref'] and
                value['identity_sha256']==identity_digest(identity) and value['boot_id']==self.boot.read_text().strip())
        except Exception:return False


def build(config):
    required={'settings_db','state_root','imap_secret_directory','oauth_directory','notification_secret_directory',
              'lock_root','migration_id','takeover_file','boot_id_file','interval_seconds'}
    require(isinstance(config,dict) and set(config)-{'status_file','cycle_timeout_seconds','additional_receivers','initialization_requests','watchdog_notifications'}==required,'RECEIVE_RUNTIME_CONFIGURATION')
    require(type(config.get('watchdog_notifications',False)) is bool,'RECEIVE_RUNTIME_CONFIGURATION')
    if 'status_file' in config:
        path=Path(config['status_file'])
        require(path.is_absolute() and path.parent.is_dir() and not path.is_symlink(),'RECEIVE_RUNTIME_CONFIGURATION')
    require(type(config.get('cycle_timeout_seconds',300)) is int and
            30<=config.get('cycle_timeout_seconds',300)<=3600,'RECEIVE_RUNTIME_CONFIGURATION')
    require(type(config['interval_seconds']) is int and 10<=config['interval_seconds']<=3600,'RECEIVE_RUNTIME_CONFIGURATION')
    identifier(config['migration_id'])
    for key in required-{'migration_id','interval_seconds'}:
        p=Path(config[key]);require(p.is_absolute() and p.exists() and not p.is_symlink(),'RECEIVE_RUNTIME_PATH_MISSING')
    factory=lambda:SettingsStore(config['settings_db'])
    vault=MailSecretStore(config['imap_secret_directory']);oauth=ReceiverSecrets(config['oauth_directory'])
    notifications=ReceiverSecrets(config['notification_secret_directory'])
    migration=ReceiverMigration(factory,vault,oauth,config['state_root'],notification_secrets=notifications)
    record=migration.status(config['migration_id']);require(record and record['state']=='IMPORTED','V1_IMPORT_INCOMPLETE')
    state=Path(config['state_root'])/record['state_ref']/'data/state.db'
    require(state.is_file() and not state.is_symlink(),'RECEIVE_STATE_MISSING')
    with closing(factory()) as store:
        require(store.db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECEIVE_SETTINGS_INVALID')
        require(record['account'] in store.current()['settings']['mail_accounts'],'RECEIVE_ACCOUNT_MISSING')
    proof=CutoverProof(config['takeover_file'],config['boot_id_file'],record)
    extra=config.get('additional_receivers',[])
    require(isinstance(extra,list) and len(extra)<=63,'RECEIVE_RUNTIME_CONFIGURATION')
    records=[record];proofs=[proof]
    for entry in extra:
        require(isinstance(entry,dict) and set(entry)=={'migration_id','takeover_file'},'RECEIVE_RUNTIME_CONFIGURATION')
        identifier(entry['migration_id']);other=migration.status(entry['migration_id'])
        require(other and other['state']=='IMPORTED','V1_IMPORT_INCOMPLETE')
        path=Path(entry['takeover_file'])
        require(path.is_absolute() and path.is_file() and not path.is_symlink(),'RECEIVE_RUNTIME_PATH_MISSING')
        state=Path(config['state_root'])/other['state_ref']/'data/state.db'
        require(state.is_file() and not state.is_symlink(),'RECEIVE_STATE_MISSING')
        records.append(other);proofs.append(CutoverProof(path,config['boot_id_file'],other))
    require(len({r['id'] for r in records})==len(records) and
            len({r['account'] for r in records})==len(records),'RECEIVE_RUNTIME_CONFIGURATION')
    if extra:
        def all_proofs(identity):
            matches=[p for r,p in zip(records,proofs) if json.loads(r['identity'])==identity]
            return len(matches)==1 and matches[0](identity)
        proof=all_proofs
    gate=OwnershipGate(config['lock_root'],proof)
    worker=ReceiveWorker(migration,vault,oauth,gate,allow_network=True,notification_secrets=notifications)
    worker.runtime_migrations=tuple(r['id'] for r in records)
    if 'initialization_requests' in config:
        options=config['initialization_requests']
        require(isinstance(options,list) and 0<len(options)<=64,'RECEIVE_RUNTIME_CONFIGURATION')
        pending={}
        with closing(factory()) as store:data=store.current()['settings']
        for entry in options:
            require(isinstance(entry,dict) and set(entry)=={'account_id','takeover_file'},'RECEIVE_RUNTIME_CONFIGURATION')
            key=entry['account_id'];identifier(key);require(key not in pending,'RECEIVE_RUNTIME_CONFIGURATION')
            init_path=Path(entry['takeover_file'])
            require(init_path.is_absolute() and init_path.is_file() and not init_path.is_symlink(),'RECEIVE_RUNTIME_PATH_MISSING')
            a=data['mail_accounts'].get(key);require(a and a.get('receive'),'RECEIVE_ACCOUNT_MISSING')
            from phase3.v1_receiver import source_identity
            identity=source_identity(a['receive'],data['gmail_accounts'][a['receive']['gmail_account_id']])
            # Pre-init proof cannot name a state DB that does not exist yet.
            # A separate post-init proof is still required for actual receiving.
            descriptor=dict(id='initialize-'+key,state_ref='uninitialized')
            pending[key]=(identity,CutoverProof(entry['takeover_file'],config['boot_id_file'],descriptor))
        worker.initialization_gate=OwnershipGate(config['lock_root'],lambda identity:
            any(saved==identity and checker(identity) for saved,checker in pending.values()))
        from phase3.receive_initialization import ReceiveInitialization
        worker.initialization_requests=ReceiveInitialization(factory,worker_connected=True)
    return worker,proof,record


def main(argv=None):
    parser=argparse.ArgumentParser(description='v1-compatible receiver; offline check unless explicitly activated')
    parser.add_argument('--config',required=True);parser.add_argument('--run',action='store_true')
    args=parser.parse_args(argv)
    stop=threading.Event();previous={};monitor=None;failed=False
    try:
        config=json.loads(Path(args.config).read_bytes());worker,proof,record=build(config)
        worker.retry_wait=stop.wait
        worker.watchdog_notifications=config.get('watchdog_notifications',False)
        if not args.run:
            print('RECEIVE_OFFLINE_CONFIGURATION_OK_NO_NETWORK');return 0
        if 'status_file' in config:
            from phase3.receive_monitor import Monitor
            monitor=Monitor(config['status_file'],Path(config['boot_id_file']).read_text().strip(),
                            config['interval_seconds'],config.get('cycle_timeout_seconds',300))
            monitor.update('STARTING')
        require(proof(json.loads(record['identity'])),'LEGACY_RECEIVER_STILL_ACTIVE')
        for sig in (signal.SIGINT,signal.SIGTERM):previous[sig]=signal.signal(sig,lambda *_:stop.set())
        while not stop.is_set():
            if monitor:monitor.update('RUNNING')
            if getattr(worker,'initialization_requests',None):worker.initialization_requests.process_next(worker)
            result=(worker.cycle_all(worker.runtime_migrations) if config.get('additional_receivers') else worker.cycle(config['migration_id']))
            if monitor:monitor.update(result['state'],result)
            # Fixed state/reason only; never upstream logs, mail, credentials.
            print('RECEIVE_CYCLE_'+result['state'],flush=True)
            if result['state']=='HELD':failed=True;return 1
            stop.wait(config['interval_seconds'])
        return 0
    except Exception:
        failed=True
        if monitor:
            try:monitor.update('HELD',{'reason':'RECEIVE_REVIEW_REQUIRED'})
            except Exception:pass  # Health reports stale/missing; never hide the stop.
        print('RECEIVE_HELD_REVIEW_REQUIRED_NO_AUTOMATIC_RESTART');return 1
    finally:
        if monitor and not failed:
            try:monitor.update('STOPPED')
            except Exception:pass
        for sig,handler in previous.items():signal.signal(sig,handler)


if __name__=='__main__':raise SystemExit(main())
