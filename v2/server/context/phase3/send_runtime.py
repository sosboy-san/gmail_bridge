"""Opt-in settings-backed daily sender. Inert without --run; no legacy fallback."""
import argparse
from contextlib import contextmanager,ExitStack
import json
import signal
import threading
import time
import uuid
from contextlib import closing

from deploy.beta_gmail_refresh import GoogleRenewal
from phase2.state import Store
from phase3.config import private_file
from phase3.configured_send import ConfiguredSendWorker,SendBoundary
from phase3.gmail_registration import CredentialGenerations
from phase3.inbox import Inbox,identifier as operation_identifier
from phase3.mail_settings import MailSecretStore
from phase3.product_config import require
from phase3.registered_google_refresh import RefreshingRegisteredGoogle
from phase3.settings_store import SettingsStore
from pathlib import Path
from phase3.send_control import SendControl


def log_sender_fault(stage, error):
    # Log a bounded stage and exception category only. SMTP bodies, URLs and
    # credential material can be present in exception messages and tracebacks.
    import sqlite3
    import sys
    category = type(error).__name__
    location = ''
    if isinstance(error, sqlite3.Error):
        category = getattr(error, 'sqlite_errorname', None) or category
        trace = error.__traceback__
        while trace is not None:
            source = Path(trace.tb_frame.f_code.co_filename)
            if source.parent.name in ('phase2','phase3'):
                location = f' location={source.stem}:{trace.tb_lineno}'
            trace = trace.tb_next
    print(f'GMB_SEND_WORKER_FAULT stage={stage} category={category}{location}', file=sys.stderr, flush=True)


def serve(worker,stop,*,interval=1,history_only=False,settings_only=False,observe=lambda value:None):
    """SIGTERM waits for the current item; unexpected faults stop for review."""
    require(type(interval) in (int,float) and 0<interval<=60,'INTERVAL_CONFIGURATION')
    control=getattr(worker,'send_control',None)
    # Mock/legacy workers without an explicitly attached operational gate are unchanged.
    if not isinstance(control,SendControl):control=None
    run=uuid.uuid4().hex
    def beat(phase,error=None):
        if control:
            with closing(worker.boundary.factory()) as store:
                revision=store.status()['consumers']['send']['applied_revision']
            control.heartbeat(run,revision,phase,error)
    if control:
        control.start(run)
        worker.send_run=run
    prioritize_eml=getattr(type(worker),'send_eml_before_maintenance',None)
    while not stop.is_set():
        stage='eml_priority'
        try:
            front = prioritize_eml(worker) if prioritize_eml and not (history_only or settings_only) else 0
            stage='heartbeat'
            beat('WAITING')
            if control:
                stage='permission_sync'
                from phase3.account_operations import sync_service
                sync_service(worker.boundary.factory,control,'send')
            stage='apply' if settings_only else 'cycle'
            if settings_only:
                worker.boundary.apply()
                result={'processed':0,'held':0,'apply_error':None}
            else:
                result=worker.cycle(history_only=history_only)
                result['processed'] += front
        except Exception as error:
            log_sender_fault(stage, error)
            beat('ERROR','SEND_CYCLE_FAILED')
            if control:
                try:
                    from phase3.send_diagnostics import publish_attention
                    publish_attention(worker)
                except Exception:pass  # Preserve previous projection if stores are unavailable.
            observe({'state':'STOPPED_REVIEW_REQUIRED','error':'SEND_CYCLE_FAILED'})
            return False
        observe({'state':'WAITING' if not result['processed'] else 'RUNNING',
                 'processed':result['processed'],'held':result['held'],'apply_error':result['apply_error']})
        if control:
            from phase3.send_diagnostics import publish_attention
            publish_attention(worker)
        # The cycle begins with a durable WAITING heartbeat. An empty cycle
        # leaves that state in effect, so avoid a second write on the idle path.
        if result['processed'] or result['held'] or result['apply_error']:
            beat('ERROR' if result['apply_error'] else 'WAITING',result['apply_error'])
        waiter=getattr(type(worker),'wait_for_work',None)
        if callable(waiter):waiter(worker,stop,interval)
        else:stop.wait(interval)
    beat('STOPPED')
    observe({'state':'STOPPED','error':None});return True


def trial_once(worker,operation,stop,*,timeout=300,poll_seconds=0.5,monotonic=time.monotonic,observe=lambda marker:None):
    """Wait for the person's commit, run only the named fresh request once, stop.

    Neither timeout nor an uncertain result creates/replaces/retries a request.
    The original signed request's ten-minute expiry is never extended.
    """
    operation_identifier(operation)
    require(type(timeout) in (int,float) and 0<timeout<=300,'TRIAL_CONFIGURATION')
    require(type(poll_seconds) in (int,float) and 0<poll_seconds<=1,'TRIAL_CONFIGURATION')
    source=worker.inbox.row(operation)
    require(source is not None and source['state']=='PREPARED' and source['worker_state'] is None
            and not source['smtp_attempts'] and worker.store.row(source['job_id']) is None,'TRIAL_NOT_FRESH')
    deadline=monotonic()+timeout
    observe('SEND_DAILY_TRIAL_WAITING_COMMIT')
    while not stop.is_set() and monotonic()<deadline:
        source=worker.inbox.row(operation)
        if source is None or source['expires']<=worker.clock():break
        if source['state']=='READY':
            result=worker.cycle(operation=operation)
            final=worker.inbox.row(operation)
            ok=final['worker_state']=='COMPLETED'
            observe('SEND_DAILY_TRIAL_COMPLETED' if ok else 'SEND_DAILY_TRIAL_HELD_NO_RETRY')
            return ok
        if source['state']!='PREPARED':break
        stop.wait(poll_seconds)
    observe('SEND_DAILY_TRIAL_NOT_DELIVERED_NO_RETRY');return False


def supervise(value,stop,*,worker_factory=None,control=None,observe=lambda value:None):
    """Keep the management recovery listener alive, never retry a failed worker
    until a new authenticated request is accepted by SendControl.
    Reopening reuses Store.recover/UNKNOWN and invalidates previous send intents.
    """
    from phase3.v1_receiver import file_lock
    control=control or SendControl(value['control_db']);run=uuid.uuid4().hex
    worker_factory=worker_factory or (lambda:open_worker(value,stop=stop))
    control.status()  # Validate protected parent/path before creating the lock.
    with file_lock(Path(value['control_db']).with_suffix('.supervisor.lock')):
        control.supervise(run)
        try:
            while not stop.is_set():
                stage='open_worker'
                try:
                    with worker_factory() as worker:
                        stage='serve_worker'
                        def report(status):
                            control.supervisor_beat(run);observe(status)
                        result=serve(worker,stop,interval=value['interval_seconds'],observe=report)
                    if result:return True
                except Exception as error:
                    log_sender_fault(stage, error)
                control.failed(run)
                observe({'state':'RECOVERY_REQUIRED','error':'SEND_CYCLE_FAILED'})
                while not stop.is_set():
                    control.supervisor_beat(run)
                    if control.take_recovery(run):break
                    stop.wait(1)
            return True
        finally:control.supervisor_stop(run)


FIELDS={'settings_db','inbox','worker','history','key_id','hmac_key_file','inbox_key_file',
        'worker_key_file','history_key_file','smtp_secret_directory','google_credential_directory',
        'google_refresh_directory','google_web_client_file','ca_file','endpoints','recipients',
        'session_tags','interval_seconds','max_active_operations','max_retained_bytes'}


@contextmanager
def open_worker(value,*,history_only=False,stop=None):
    require(isinstance(value,dict) and set(value)-{'control_db'}==FIELDS,'SEND_RUNTIME_CONFIGURATION')
    require(type(value['interval_seconds']) in (int,float) and 0<value['interval_seconds']<=60,
            'INTERVAL_CONFIGURATION')
    if value.get('control_db'):require(value['interval_seconds']<=5,'CONTROL_HEARTBEAT_INTERVAL')
    require(isinstance(value['session_tags'],list) and bool(value['session_tags']) and
            all(isinstance(x,str) and x for x in value['session_tags']),'SEND_RUNTIME_CONFIGURATION')
    keys={name:private_file(value[name+'_key_file'],size=32) for name in ('hmac','inbox','worker','history')}
    require(all(len(x)==32 for x in keys.values()),'SEND_RUNTIME_CONFIGURATION')
    with ExitStack() as stack:
        inbox=stack.enter_context(Inbox(value['inbox'],keys['inbox'],clock=time.time,
            max_active_operations=value['max_active_operations'],max_bytes=value['max_retained_bytes']))
        store=stack.enter_context(Store(value['worker'],keys['worker']))
        history=stack.enter_context(Store(value['history'],keys['history']))
        google=RefreshingRegisteredGoogle(CredentialGenerations(value['google_credential_directory']),
            value['google_refresh_directory'],value['google_web_client_file'],
            GoogleRenewal(Path(value['ca_file'])),allow_network=True)
        # History recovery does not construct a resolver with access to SMTP secrets.
        vault=None if history_only else MailSecretStore(value['smtp_secret_directory'])
        boundary=SendBoundary(lambda:SettingsStore(value['settings_db']),vault,google,value['endpoints'])
        yield ConfiguredSendWorker(inbox,store,history,boundary,
            keys={value['key_id']:keys['hmac']},recipients=value['recipients'],
            session_tags=value['session_tags'],allow_network=True,allow_writes=True,
            should_stop=stop.is_set if stop is not None else lambda:False,
            send_control=SendControl(value['control_db']) if value.get('control_db') else None)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True);parser.add_argument('--run',action='store_true')
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--history-only',action='store_true')
    group.add_argument('--settings-only',action='store_true')
    group.add_argument('--trial-operation')
    args=parser.parse_args(argv)
    if not args.run:print('SEND_DAILY_OFFLINE_NO_NETWORK');return 0
    stop=threading.Event()
    previous={s:signal.signal(s,lambda *_:stop.set()) for s in (signal.SIGINT,signal.SIGTERM)}
    try:
        value=json.loads(private_file(args.config))
        if value.get('control_db') and not (args.trial_operation or args.history_only or args.settings_only):
            print('SEND_DAILY_MANAGED_RUNNING',flush=True)
            result=supervise(value,stop)
            print('SEND_DAILY_STOPPED' if result else 'SEND_DAILY_REVIEW_REQUIRED',flush=True)
            return 0 if result else 1
        with open_worker(value,history_only=args.history_only,stop=stop) as worker:
            print('SEND_DAILY_RUNNING',flush=True)
            if args.trial_operation:
                result=trial_once(worker,args.trial_operation,stop,observe=lambda marker:print(marker,flush=True))
            else:
                result=serve(worker,stop,interval=value['interval_seconds'],history_only=args.history_only,
                             settings_only=args.settings_only)
        print('SEND_DAILY_STOPPED' if result else 'SEND_DAILY_REVIEW_REQUIRED',flush=True)
        return 0 if result else 1
    except Exception:print('SEND_DAILY_REVIEW_REQUIRED',flush=True);return 1
    finally:
        for s,handler in previous.items():signal.signal(s,handler)


if __name__=='__main__':raise SystemExit(main())
