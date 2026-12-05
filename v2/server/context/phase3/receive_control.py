"""Fresh receiver permission and recovery; never clears UID/unknown markers."""
from pathlib import Path
import json
import sqlite3
from contextlib import closing
from phase3.send_control import SendControl
from phase3.first_setup import private
from phase3.product_config import require

BLOCKED={'RECEIVE_RESULT_UNKNOWN','RECEIVE_INIT_REVIEW_REQUIRED','RECEIVE_UIDVALIDITY_CHANGED',
         'RECEIVER_STATE_REBIND_REQUIRED','LEGACY_RECEIVER_STILL_ACTIVE'}


class ReceiveControl(SendControl):
    def __init__(self,root,**options):
        self.root=Path(root).absolute()
        super().__init__(self.root/'control/receive.sqlite',initially_enabled=True,**options)

    def status(self,revision=None):
        value=super().status(revision)
        # A receive cycle is 60 seconds; an idle receiver still beats its
        # management listener every second. Do not label that normal wait stale.
        if value['phase']=='WAITING' and value['supervisor_available'] and value['reason']=='WORKER_STALE':
            value['reason']=None
        if value.get('error')=='SEND_CYCLE_FAILED':value['error']='RECEIVE_CYCLE_FAILED'
        # Never return untrusted exception text, UID values or private paths.
        try:
            path=self.root/'control/worker-receiver.json';private(path)
            reason=json.loads(path.read_bytes()).get('result',{}).get('reason')
            if reason in BLOCKED:value.update(can_recover=False,can_enable=False,recovery_blocked=True)
        except Exception:pass
        if any((self.root/'states').rglob('receive-result-unknown.json')):
            value.update(can_recover=False,can_enable=False,recovery_blocked=True)
        settings=self.root/'settings/settings.sqlite'
        if settings.exists():
            try:
                with closing(sqlite3.connect(settings.as_uri()+'?mode=ro',uri=True)) as db:
                    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'product_receive_init_requests' in tables and db.execute("SELECT 1 FROM product_receive_init_requests WHERE state='UNKNOWN' LIMIT 1").fetchone():
                        value.update(can_recover=False,can_enable=False,recovery_blocked=True)
            except sqlite3.Error:value.update(can_recover=False,can_enable=False,recovery_blocked=True)
        return value

    def configure(self,enabled,expected_epoch):
        if enabled:require(self.status().get('recovery_blocked') is not True,'RECEIVE_REVIEW_REQUIRED')
        return super().configure(enabled,expected_epoch)

    def request_recovery(self,expected_epoch):
        require(self.status().get('recovery_blocked') is not True,'RECEIVE_REVIEW_REQUIRED')
        return super().request_recovery(expected_epoch)
