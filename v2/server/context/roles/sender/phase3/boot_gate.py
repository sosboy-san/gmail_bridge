"""Unprivileged startup fence with read-only installation checks.

Run the existing role command only under a current host authorization. Keep the
container alive on an unexpected role failure. The product sender can resume
after a clean stop and a fresh sequence of successful authorization checks.
Host uptime (rather than wall time) makes NTP changes irrelevant.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import threading
import time

MAX_LEASE_SECONDS = 180


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def protected_read(path, *, limit=131072):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('BOOT_PATH_UNSAFE')
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError('BOOT_PATH_UNSAFE')
    if os.name == 'posix':
        if {'system.posix_acl_access', 'system.posix_acl_default'} & set(os.listxattr(path)):
            raise ValueError('BOOT_PATH_UNSAFE')
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('BOOT_PATH_UNSAFE')
        for parent in path.parents:
            s = parent.stat()
            if (s.st_uid != 0 or s.st_mode & 0o022 or
                    {'system.posix_acl_access', 'system.posix_acl_default'} & set(os.listxattr(parent))):
                raise ValueError('BOOT_PATH_UNSAFE')
    return path.read_bytes()


def allowed(lease, boot, uptime, deployment, role):
    try:
        return (set(lease) == {'schema', 'boot_id', 'deployment', 'issued', 'expires', 'roles'}
                and type(lease['schema']) is int and lease['schema'] == 1 and lease['boot_id'] == boot
                and lease['deployment'] == deployment and isinstance(lease['roles'], list)
                and all(r in ('api', 'sender', 'receiver') for r in lease['roles'])
                and role in lease['roles']
                and all(type(lease[k]) in (int, float) for k in ('issued', 'expires'))
                and 0 <= lease['issued'] <= uptime < lease['expires']
                and lease['issued'] < lease['expires'] <= lease['issued'] + MAX_LEASE_SECONDS)
    except (TypeError, KeyError):
        return False


def authorized(directory, deployment, role, boot_file, uptime_file):
    return authorization_failure(directory, deployment, role, boot_file, uptime_file) is None


def authorization_failure(directory, deployment, role, boot_file, uptime_file):
    try:
        lease = json.loads(protected_read(Path(directory) / 'ready.json'))
        boot = Path(boot_file).read_text().strip()
        uptime = float(Path(uptime_file).read_text().split()[0])
    except FileNotFoundError:
        return 'HOST_AUTHORIZATION_INPUT_MISSING'
    except OSError:
        return 'HOST_AUTHORIZATION_READ_FAILED'
    except Exception:
        return 'HOST_AUTHORIZATION_INVALID'
    return None if allowed(lease, boot, uptime, deployment, role) else 'HOST_AUTHORIZATION_DENIED'


def installation_complete(path):
    """Additional deny-only fence for NEW installers, never a host permit.

    Existing installations do not opt in. A missing journal does not mean a
    fresh installation. Read-only SQLite includes committed state after restart.
    The installation API must not be behind this fence: it serves setup only
    until the original host checks permit the normal application.
    """
    return installation_failure(path) is None


def installation_failure(path):
    import sqlite3
    from contextlib import closing
    try:
        path=Path(path).absolute()
        if any(p.is_symlink() for p in (path,*path.parents)):return 'INSTALLATION_STATE_INVALID'
        info=path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:return 'INSTALLATION_STATE_INVALID'
        if os.name=='posix' and (info.st_uid!=os.getuid() or info.st_mode&0o077):return 'INSTALLATION_STATE_INVALID'
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            db.execute('PRAGMA query_only=ON')
            s=json.loads(db.execute('SELECT value FROM installation WHERE singleton=1').fetchone()[0])
        complete = (s['schema']==1 and s['mode']=='normal' and bool(s['owner']) and s['completed_at'] is not None
                    and set(s['verified'])=={'https','pocket','google','migration'})
        return None if complete else 'INSTALLATION_NOT_COMPLETE'
    except sqlite3.Error as error:
        if getattr(error, 'sqlite_errorcode', 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return 'INSTALLATION_DB_BUSY'
        return 'INSTALLATION_DB_READ_FAILED'
    except OSError:
        return 'INSTALLATION_STATE_READ_FAILED'
    except Exception:
        return 'INSTALLATION_STATE_INVALID'


def supervise(command, permit, stop, *, launch=subprocess.Popen, observe=lambda state: None,
              poll=1, grace=120, wait=None, clock=time.monotonic, startup_notice=1200,
              resume=False):
    wait = wait or stop.wait
    recovering = False
    while not stop.is_set():
        result = run_authorized(command, permit, stop, launch=launch, observe=observe,
                                poll=poll, grace=grace, wait=wait, clock=clock,
                                startup_notice=startup_notice, recovering=recovering, resume=resume)
        if result != 'AUTHORIZATION_LOST' or not resume:
            return result
        recovering = True
    return 'STOPPED'


def run_authorized(command, permit, stop, *, launch, observe, poll, grace, wait, clock,
                   startup_notice, recovering, resume):
    started_waiting = clock()
    consecutive = 0
    while not stop.is_set():
        consecutive = consecutive + 1 if permit() else 0
        if consecutive >= (5 if recovering else 1):
            break
        if recovering:
            observe('WAITING_FOR_AUTHORIZATION_RECOVERY')
        else:
            observe('STARTUP_DELAYED' if clock()-started_waiting >= startup_notice else 'WAITING_FOR_SAFE_START')
        wait(poll)
    if stop.is_set():
        return 'STOPPED'
    child = launch(command)
    if recovering:
        observe('AUTHORIZATION_RECOVERED')
    observe('RUNNING')
    while not stop.is_set():
        code = child.poll()
        if code is not None:
            observe('REVIEW_REQUIRED')
            return 'REVIEW_REQUIRED'  # Includes an unexpected exit 0.
        if not permit():
            break
        wait(poll)
    child.terminate()  # Existing sender finishes its current transaction on SIGTERM.
    try:
        exit_code = child.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        exit_code = None
    if resume and not stop.is_set() and exit_code != 0:
        observe('REVIEW_REQUIRED')
        return 'REVIEW_REQUIRED'
    state = 'STOPPED' if stop.is_set() else 'AUTHORIZATION_LOST'
    observe(state)
    return state


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--launch', required=True)
    p.add_argument('--deployment', required=True)
    p.add_argument('--role', choices=('api', 'sender', 'receiver'), required=True)
    p.add_argument('--boot-directory', default='/run/bridge/boot')
    p.add_argument('--boot-file', default='/run/bridge/host-boot-id')
    p.add_argument('--uptime-file', default='/run/bridge/host-uptime')
    p.add_argument('--installation-state', help='New-installation deny-only fence; never initialize here')
    args = p.parse_args(argv)
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    last = None
    def report(state):
        nonlocal last
        if state != last:
            print('BRIDGE_BOOT_' + state, flush=True)
            last = state
    try:
        command = json.loads(protected_read(args.launch))
        if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
            raise ValueError()
        # Launch hash is part of the host-approved bundle identifier.
        expected = json.loads(protected_read(Path(args.launch).parent / 'launch-hashes.json'))
        if expected.get(args.role) != digest(command):
            raise ValueError()
        previous_failure = None
        def permit():
            nonlocal previous_failure
            failure = authorization_failure(args.boot_directory, args.deployment, args.role,
                                            args.boot_file, args.uptime_file)
            if failure is None and args.installation_state:
                failure = installation_failure(args.installation_state)
            if failure != previous_failure:
                print('BRIDGE_BOOT_' + (failure or 'CHECKS_READY'), flush=True)
                previous_failure = failure
            return failure is None

        # The product daemon has an exclusive worker lock and existing UNKNOWN
        # reconciliation. Reviewed one-shot and legacy commands still hold.
        resume = (args.role == 'sender' and bool(args.installation_state)
                  and command[2:] == ['-m', 'phase3.installer_runtime', '--role', 'sender'])
        result = supervise(command, permit, stop, observe=report, resume=resume)
        if result != 'STOPPED':
            # Hold after a failure. No Docker restart loop, no automatic resend.
            while not stop.wait(5):
                pass
    except Exception:
        report('REVIEW_REQUIRED')
        while not stop.wait(5):
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
