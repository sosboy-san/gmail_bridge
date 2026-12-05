"""Content-free receiver status; health checks never connect or restart anything."""
import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

from phase3.gmail_registration import CredentialGenerations

STATES = {'STARTING', 'RUNNING', 'COMPLETE', 'RETRY_PENDING', 'RETRY_WAIT', 'DISABLED', 'HELD', 'STOPPED'}
REASONS = {'LEGACY_RECEIVER_STILL_ACTIVE', 'V1_IMPORT_INCOMPLETE',
           'RECEIVER_STATE_REBIND_REQUIRED', 'RECEIVE_UIDVALIDITY_CHANGED',
           'RECEIVE_NETWORK_NOT_APPROVED', 'SETTINGS_NOT_REQUESTED', 'RECEIVE_CONNECTION_RETRY','RECEIVE_RESULT_UNKNOWN'}
FIELDS = {'schema', 'run_id', 'boot_id', 'state', 'reason', 'interval_seconds',
          'cycle_timeout_seconds', 'updated_at', 'last_started_at',
          'last_finished_at', 'last_success_at', 'pending_messages', 'pending_notifications'}
EXTRA_FIELDS = {'diagnostic', 'retry_active', 'next_retry_at', 'retry_count'}


def valid_fields(value):
    return FIELDS <= set(value) <= FIELDS | EXTRA_FIELDS


class Monitor:
    def __init__(self, path, boot_id, interval, cycle_timeout=300, *, clock=time.time):
        self.path = Path(path).absolute()
        self.directory = CredentialGenerations(self.path.parent)
        if self.path.exists(): self.directory._check(self.path)
        if self.path.is_symlink(): raise ValueError('RECEIVE_STATUS_UNSAFE')
        if not boot_id or not 10 <= interval <= 3600 or not 30 <= cycle_timeout <= 3600:
            raise ValueError('RECEIVE_STATUS_CONFIGURATION')
        self.clock = clock
        # Never inherit another run's successful status after a restart.
        self.value = dict(schema=1, run_id=secrets.token_hex(16), boot_id=boot_id,
            state='STARTING', reason=None, interval_seconds=interval,
            cycle_timeout_seconds=cycle_timeout, updated_at=clock(), last_started_at=None,
            last_finished_at=None, last_success_at=None, pending_messages=0, pending_notifications=0)
        self.value.update(diagnostic=None,retry_active=False,next_retry_at=None,retry_count=0)

    def update(self, state, result=None):
        if state not in STATES: raise ValueError('RECEIVE_STATUS_INVALID')
        now = self.clock(); self.value.update(state=state, updated_at=now, reason=None)
        if state == 'RUNNING': self.value['last_started_at'] = now
        if state in {'COMPLETE', 'RETRY_PENDING', 'RETRY_WAIT', 'DISABLED', 'HELD'}:
            self.value['last_finished_at'] = now
        if state == 'COMPLETE': self.value['last_success_at'] = now
        if state in {'COMPLETE','DISABLED'}:
            self.value.update(diagnostic=None,retry_active=False,next_retry_at=None,retry_count=0)
        if state == 'RETRY_WAIT':
            self.value.update(retry_active=True,next_retry_at=now+self.value['interval_seconds'],
                              retry_count=min(self.value['retry_count']+1,10**9))
        if result:
            from phase3.receive_diagnostics import public_diagnostic
            self.value['diagnostic']=public_diagnostic(result.get('diagnostic'))
            reason = result.get('reason')
            self.value['reason'] = reason if reason in REASONS else ('RECEIVE_REVIEW_REQUIRED' if reason else None)
            for key in ('pending_messages', 'pending_notifications'):
                count = result.get(key, 0)
                self.value[key] = count if type(count) is int and 0 <= count <= 10**9 else 0
        self.directory._check(self.path.parent, directory=True)
        if self.path.exists(): self.directory._check(self.path)
        fd, name = tempfile.mkstemp(prefix='.receiver-status-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(self.value, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)


def health(path, boot_id, *, now=None):
    """Return only a fixed diagnostic code; do not echo untrusted status content."""
    now = time.time() if now is None else now
    try:
        path = Path(path).absolute(); vault = CredentialGenerations(path.parent); vault._check(path)
        if path.stat().st_size > 4096: raise ValueError()
        v = json.loads(path.read_bytes())
        if not valid_fields(v) or v['schema'] != 1 or v['state'] not in STATES: raise ValueError()
        if type(v.get('retry_active',False)) is not bool: raise ValueError()
        if v['boot_id'] != boot_id: return 'BOOT_CHANGED'
        for key in ('updated_at', 'last_started_at', 'last_finished_at', 'last_success_at'):
            stamp = v[key]
            if stamp is not None and (type(stamp) not in (float, int) or not 0 <= stamp <= now + 5):
                raise ValueError()
        interval, timeout = v['interval_seconds'], v['cycle_timeout_seconds']
        if type(interval) is not int or not 10 <= interval <= 3600: raise ValueError()
        if type(timeout) is not int or not 30 <= timeout <= 3600: raise ValueError()
        if now - v['updated_at'] > max(timeout, interval * 3 + 30): return 'STALE'
        if v['state'] == 'RUNNING':
            if v['last_started_at'] is None: raise ValueError()
            if now - v['last_started_at'] > timeout: return 'CYCLE_OVERRUN'
            if v.get('retry_active'):return 'RETRY_WAIT'
            return 'RUNNING' if v['last_success_at'] is not None else 'WARMING_UP'
        if v['state'] != 'COMPLETE': return v['state']
        if v['last_success_at'] is None: raise ValueError()
        if now - v['last_success_at'] > interval * 3 + 30: return 'STALE'
        if v['pending_messages'] or v['pending_notifications']: return 'PENDING'
        return 'OK'
    except Exception:
        return 'STATUS_UNAVAILABLE'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status', required=True); parser.add_argument('--boot-file', required=True)
    args = parser.parse_args(argv)
    try: result = health(args.status, Path(args.boot_file).read_text().strip())
    except Exception: result = 'STATUS_UNAVAILABLE'
    print('RECEIVE_HEALTH_' + result)
    return 0 if result in {'OK', 'RUNNING'} else 1


if __name__ == '__main__': raise SystemExit(main())
