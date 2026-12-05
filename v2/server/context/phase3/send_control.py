"""Non-secret operational permission/status ledger; mail settings stay separate.

One short-lived connection per call. No SMTP, token, Docker or receiver access.
"""
import errno
import time
import os
import sqlite3
import stat
import threading
import json
from pathlib import Path
from contextlib import ExitStack, closing, contextmanager
from phase3.product_config import ProductConfigError, require
from phase3.inbox import identifier


class SendControl:
    def __init__(self,path,*,clock=time.time,stale_seconds=15,initially_enabled=False):
        self.path,self.clock,self.stale=path,clock,stale_seconds
        self.initially_enabled=initially_enabled

    def connect(self):
        path=Path(self.path).absolute()
        require(path.parent.is_dir() and all(not p.is_symlink() for p in (path,*path.parents)), 'SEND_CONTROL_PATH')
        if os.name=='posix':
            s=path.parent.stat();require(s.st_uid==os.getuid() and not s.st_mode&0o077,'SEND_CONTROL_PATH')
        created=False
        try:fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            s=path.stat();require(stat.S_ISREG(s.st_mode) and s.st_nlink==1,'SEND_CONTROL_PATH')
            if os.name=='posix':require(s.st_uid==os.getuid() and not s.st_mode&0o077,'SEND_CONTROL_PATH')
        else:os.close(fd);created=True
        db=sqlite3.connect(path,timeout=5);db.row_factory=sqlite3.Row
        if created:
            mode=db.execute('PRAGMA journal_mode=WAL').fetchone()[0]
            if mode!='wal':
                db.close();require(False,'SEND_CONTROL_WAL_UNAVAILABLE')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables-{'send_permission','send_intents','send_attention'}:
            db.close();require(False,'SEND_CONTROL_NOT_DEDICATED')
        if tables == {'send_permission','send_intents','send_attention'}:
            columns = {r[1] for r in db.execute('PRAGMA table_info(send_permission)')}
            attention_columns = {r[1] for r in db.execute('PRAGMA table_info(send_attention)')}
            if ({'supervisor_run','supervisor_heartbeat','recovery_requested','recovery_completed','discard_before_epoch'} <= columns
                    and 'breakdown' in attention_columns
                    and db.execute('SELECT 1 FROM send_permission WHERE singleton=1').fetchone()
                    and db.execute('SELECT 1 FROM send_attention WHERE singleton=1').fetchone()):
                return db
        db.executescript('''
          CREATE TABLE IF NOT EXISTS send_permission(singleton INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL, epoch INTEGER NOT NULL, run TEXT, heartbeat REAL,
            revision INTEGER, phase TEXT NOT NULL, error TEXT);
          CREATE TABLE IF NOT EXISTS send_intents(operation TEXT PRIMARY KEY,epoch INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS send_attention(singleton INTEGER PRIMARY KEY,count INTEGER NOT NULL,reason TEXT);
          INSERT OR IGNORE INTO send_attention(singleton,count,reason) VALUES(1,0,NULL);
        ''')
        db.execute("INSERT OR IGNORE INTO send_permission(singleton,enabled,epoch,run,heartbeat,revision,phase,error) VALUES(1,?,0,NULL,NULL,NULL,'STOPPED',NULL)",
                   (int(self.initially_enabled),));db.commit()
        # Additive migration: keep existing permissions, intents and attention.
        db.execute('BEGIN IMMEDIATE')
        columns={r[1] for r in db.execute('PRAGMA table_info(send_permission)')}
        for name,kind in (('supervisor_run','TEXT'),('supervisor_heartbeat','REAL'),
                          ('recovery_requested','INTEGER NOT NULL DEFAULT 0'),
                          ('recovery_completed','INTEGER NOT NULL DEFAULT 0'),
                          ('discard_before_epoch','INTEGER NOT NULL DEFAULT 0')):
            if name not in columns:db.execute('ALTER TABLE send_permission ADD COLUMN '+name+' '+kind)
        if 'breakdown' not in {r[1] for r in db.execute('PRAGMA table_info(send_attention)')}:
            db.execute("ALTER TABLE send_attention ADD COLUMN breakdown TEXT NOT NULL DEFAULT '{}'")
        db.commit()
        return db

    def status(self,revision=None):
        with closing(self.connect()) as db:
            r=dict(db.execute('SELECT * FROM send_permission').fetchone())
            attention=dict(db.execute('SELECT count,reason,breakdown FROM send_attention').fetchone())
        from phase3.send_diagnostics import public_counts
        try:attention['breakdown']=public_counts(json.loads(attention['breakdown']))
        except (ValueError,TypeError):attention['breakdown']={}
        fresh=r['heartbeat'] is not None and 0<=self.clock()-r['heartbeat']<=self.stale
        ready=bool(r['enabled'] and fresh and r['phase'] in ('WAITING','PROCESSING')
                   and r['error'] is None and revision is not None and r['revision']==revision)
        reason=('DISABLED' if not r['enabled'] else 'WORKER_STOPPED' if r['phase']=='STOPPED'
                else 'WORKER_STALE' if not fresh else r['error'] or
                ('SETTINGS_NOT_ALIGNED' if r['revision']!=revision else None))
        supervisor_fresh=r['supervisor_run'] is not None and r['supervisor_heartbeat'] is not None and 0<=self.clock()-r['supervisor_heartbeat']<=self.stale
        pending=r['recovery_requested']>r['recovery_completed'] or r['phase']=='RECOVERING'
        phase='PROCESSING' if r['phase']=='WAITING' and self.smtp_active() else r['phase']
        return dict(available=True,enabled=bool(r['enabled']),epoch=r['epoch'],ready=ready,
                    phase=phase,last_check=r['heartbeat'],applied_revision=r['revision'],reason=reason,attention=attention,
                    error=r['error'],supervisor_available=supervisor_fresh,
                    can_enable=r['phase']!='ERROR' and not pending,
                    can_recover=bool(supervisor_fresh and r['phase']=='ERROR' and r['run'] is None and
                                     r['error']=='SEND_CYCLE_FAILED' and not pending),recovery_pending=pending)

    @contextmanager
    def smtp_activity(self):
        # The shared control volume lets the API observe this without a
        # database commit. The OS releases the lock on worker exit.
        from phase3.v1_receiver import file_lock
        with ExitStack() as stack:
            try:
                stack.enter_context(file_lock(Path(self.path).with_suffix('.smtp.lock')))
            except OSError as error:
                if error.errno not in (errno.EACCES,errno.EAGAIN):
                    raise
                yield False
            else:
                yield True

    def smtp_active(self):
        if not Path(self.path).with_suffix('.smtp.lock').exists():
            return False
        with self.smtp_activity() as available:
            return not available

    def supervise(self,run):
        """Caller holds the process-lifetime supervisor file lock."""
        identifier(run)
        with closing(self.connect()) as db:
            db.execute("UPDATE send_permission SET supervisor_run=?,supervisor_heartbeat=?,recovery_completed=recovery_requested,phase='RECOVERING',revision=NULL,run=NULL,epoch=epoch+1",
                       (run,self.clock()));db.commit()

    def supervisor_beat(self,run):
        with closing(self.connect()) as db:
            now=self.clock()
            current=db.execute('SELECT supervisor_heartbeat FROM send_permission WHERE supervisor_run=?',(run,)).fetchone()
            require(current is not None,'SEND_WORKER_REPLACED')
            if current[0] is not None and 0<=now-current[0]<self.stale/4:return
            # This timestamp is refreshed after a restart. Permission changes
            # and epoch changes continue to use their durable transactions.
            db.execute('PRAGMA synchronous=NORMAL')
            require(db.execute('UPDATE send_permission SET supervisor_heartbeat=? WHERE supervisor_run=?',
                               (now,run)).rowcount==1,'SEND_WORKER_REPLACED');db.commit()

    def supervisor_stop(self,run):
        with closing(self.connect()) as db:
            db.execute('UPDATE send_permission SET supervisor_run=NULL,supervisor_heartbeat=NULL WHERE supervisor_run=?',(run,));db.commit()

    def failed(self,run):
        """Worker is closed before publishing recovery availability."""
        with closing(self.connect()) as db:
            require(db.execute("UPDATE send_permission SET enabled=0,epoch=epoch+1,run=NULL,revision=NULL,phase='ERROR',error='SEND_CYCLE_FAILED',heartbeat=?,supervisor_heartbeat=? WHERE supervisor_run=?",
                               (self.clock(),self.clock(),run)).rowcount==1,'SEND_WORKER_REPLACED');db.commit()

    def request_recovery(self,expected_epoch):
        require(type(expected_epoch) is int,'SEND_CONTROL_INVALID')
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('SELECT * FROM send_permission').fetchone()
            require(r['epoch']==expected_epoch,'SEND_CONTROL_CONFLICT')
            require(r['supervisor_run'] is not None and r['supervisor_heartbeat'] is not None and
                    0<=self.clock()-r['supervisor_heartbeat']<=self.stale and r['phase']=='ERROR' and
                    r['run'] is None and r['error']=='SEND_CYCLE_FAILED' and
                    r['recovery_requested']==r['recovery_completed'],'SEND_RECOVERY_UNAVAILABLE')
            db.execute('UPDATE send_permission SET enabled=0,epoch=epoch+1,revision=NULL,recovery_requested=recovery_requested+1');db.commit()

    def take_recovery(self,run):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('SELECT * FROM send_permission').fetchone()
            require(r['supervisor_run']==run,'SEND_WORKER_REPLACED')
            pending=r['recovery_requested']>r['recovery_completed']
            if pending:db.execute("UPDATE send_permission SET recovery_completed=recovery_requested,phase='RECOVERING'")
            db.commit();return pending

    def attention(self,count,reason,*,breakdown=None):
        require(type(count) is int and count>=0 and reason in (None,'SMTP_RESULT_UNKNOWN','HISTORY_PENDING','DELIVERY_HELD'),'SEND_CONTROL_INVALID')
        from phase3.send_diagnostics import public_counts
        clean=public_counts(breakdown or {})
        require(breakdown is None or clean==breakdown,'SEND_CONTROL_INVALID')
        with closing(self.connect()) as db:
            values=(count,reason,json.dumps(clean,sort_keys=True))
            current=db.execute('SELECT count,reason,breakdown FROM send_attention').fetchone()
            if current is not None and tuple(current)==values:return
            db.execute('UPDATE send_attention SET count=?,reason=?,breakdown=?',values);db.commit()

    def configure(self,enabled,expected_epoch):
        require(type(enabled) is bool and type(expected_epoch) is int,'SEND_CONTROL_INVALID')
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            r=db.execute('SELECT * FROM send_permission').fetchone()
            require(r['epoch']==expected_epoch,'SEND_CONTROL_CONFLICT')
            if enabled:
                require(r['phase'] not in ('ERROR','RECOVERING') and r['recovery_requested']==r['recovery_completed'],
                        'SEND_RECOVERY_REQUIRED')
            if bool(r['enabled'])!=enabled:
                db.execute("""UPDATE send_permission SET enabled=?,epoch=epoch+1,revision=NULL,
                    discard_before_epoch=CASE WHEN ? THEN discard_before_epoch ELSE epoch+1 END
                    WHERE singleton=1""", (int(enabled), int(enabled)))
            db.commit()

    def start(self,run):
        identifier(run)
        with closing(self.connect()) as db:
            db.execute("UPDATE send_permission SET epoch=epoch+1,run=?,heartbeat=?,revision=NULL,phase='WAITING',error=NULL",(run,self.clock()))
            db.commit()

    def heartbeat(self,run,revision,phase='WAITING',error=None):
        require(phase in ('WAITING','PROCESSING','STOPPED','ERROR'),'SEND_CONTROL_INVALID')
        require(error in (None,'SETTINGS_APPLY_FAILED','SEND_CYCLE_FAILED'),'SEND_CONTROL_INVALID')
        with closing(self.connect()) as db:
            now=self.clock()
            current=db.execute('SELECT heartbeat,revision,phase,error FROM send_permission WHERE run=?',(run,)).fetchone()
            require(current is not None,'SEND_WORKER_REPLACED')
            if current[0] is not None and 0<=now-current[0]<self.stale/4 and tuple(current)[1:]==(revision,phase,error):
                return
            if tuple(current)[1:]==(revision,phase,error):
                db.execute('PRAGMA synchronous=NORMAL')
            require(db.execute('UPDATE send_permission SET heartbeat=?,revision=?,phase=?,error=? WHERE run=?',
                (now,revision,phase,error,run)).rowcount==1,'SEND_WORKER_REPLACED')
            db.commit()

    def refresh_processing(self,run,*,allow_waiting=False):
        # A managed worker actively preparing a request can still be WAITING
        # until the final authorization. Never renew a revoked or replaced run.
        # Keep its settings revision, state, and send intent epoch intact.
        with closing(self.connect()) as db, db:
            db.execute('PRAGMA synchronous=NORMAL')
            return db.execute("""UPDATE send_permission SET heartbeat=? WHERE run=?
                                  AND enabled=1 AND error IS NULL AND revision IS NOT NULL
                                  AND (phase='PROCESSING' OR (? AND phase='WAITING'))""",
                              (self.clock(),run,allow_waiting)).rowcount==1

    @contextmanager
    def keep_processing_alive(self,run,should_stop,*,allow_waiting=False,refresh_now=True):
        finished=threading.Event()
        interval=min(5,self.stale/3)
        deadline=time.monotonic()+60

        def refresh():
            try:
                return not should_stop() and self.refresh_processing(run,allow_waiting=allow_waiting)
            except (OSError,sqlite3.Error,ProductConfigError):
                return False

        def renew():
            while not finished.wait(interval) and time.monotonic()<deadline:
                if not refresh():return

        thread=None
        if (refresh() if refresh_now else not should_stop()):
            thread=threading.Thread(target=renew,daemon=True)
            thread.start()
        try:
            yield
        finally:
            finished.set()
            if thread:thread.join()

    def pin(self,operation,revision):
        identifier(operation)
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            # Read the permission under the write transaction: no disable/pin race.
            r=db.execute('SELECT * FROM send_permission').fetchone()
            self._permit(r,revision)
            old=db.execute('SELECT epoch FROM send_intents WHERE operation=?',(operation,)).fetchone()
            require(old is None or old[0]==r['epoch'],'SEND_INTENT_HELD')
            db.execute('INSERT OR IGNORE INTO send_intents VALUES(?,?)',(operation,r['epoch']))
            db.commit()

    def admission_epoch(self,operation,revision):
        identifier(operation)
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            r=db.execute('SELECT * FROM send_permission').fetchone()
            self._permit(r,revision)
            old=db.execute('SELECT epoch FROM send_intents WHERE operation=?',(operation,)).fetchone()
            require(old is None or old[0]==r['epoch'],'SEND_INTENT_HELD')
            return r['epoch']

    def authorize(self,operation,revision,*,begin=False,bound_epoch=None,discard_waiting=False,
                  fail_after_restart=False):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE' if begin else 'BEGIN')
            r=db.execute('SELECT * FROM send_permission').fetchone()
            old=db.execute('SELECT epoch FROM send_intents WHERE operation=?',(operation,)).fetchone()
            # A legacy or explicit review/retry record overrides the original
            # admission bundled with the immutable delivery settings.
            epoch = old[0] if old is not None else bound_epoch
            require(not (discard_waiting and bound_epoch is not None and bound_epoch < r['discard_before_epoch']),
                    'EML_SEND_DISCARDED')
            require(not (fail_after_restart and bound_epoch is not None and bound_epoch < r['epoch']),
                    'EML_SEND_INTERRUPTED')
            self._permit(r,revision)
            require(epoch==r['epoch'],'SEND_INTENT_HELD')
            if begin:
                db.execute("UPDATE send_permission SET phase='PROCESSING',heartbeat=? WHERE singleton=1",(self.clock(),))
            db.commit()

    def hold(self,operation):
        identifier(operation)
        with closing(self.connect()) as db:
            db.execute('INSERT INTO send_intents VALUES(?,-1) ON CONFLICT(operation) DO UPDATE SET epoch=-1',(operation,))
            db.commit()

    def _permit(self,r,revision):
        require(r['enabled']==1 and r['heartbeat'] is not None and
                0<=self.clock()-r['heartbeat']<=self.stale and r['error'] is None and
                r['phase'] in ('WAITING','PROCESSING') and r['revision']==revision,'SEND_NOT_READY')
