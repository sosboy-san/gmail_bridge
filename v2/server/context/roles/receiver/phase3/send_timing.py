"""Opt-in fixed-stage timing only. Never store mail or credential values."""
from contextlib import contextmanager,closing
import os,re,sqlite3,time
from pathlib import Path
STAGES=frozenset(('api_prepare','api_commit','api_status','api_version','bridge_read','bridge_prepare','source_check','smtp','history_preflight','history_validate','history_find','history_prefetch','history_insert','worker_cycle','cleanup_check','cleanup_delete',
                  'history_prepare','smtp_recheck','smtp_defer_history','smtp_defer_permission','smtp_defer_validation',
                  'worker_dispatch','worker_setup','smtp_policy','smtp_ingest'))
@contextmanager
def span(root,operation,stage):
 start=time.perf_counter()
 try:yield
 finally:
  if os.environ.get('BRIDGE_SEND_TIMING')=='1' and stage in STAGES and re.fullmatch('[a-f0-9]{32}',operation or ''):
   try:
    path=Path(root)/'control/send-timings.sqlite';path.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(path,timeout=.2)) as db:
     db.execute('CREATE TABLE IF NOT EXISTS timings (operation_id TEXT,stage TEXT,at REAL,elapsed_ms REAL)')
     db.execute('INSERT INTO timings VALUES (?,?,?,?)',(operation,stage,time.time(),round((time.perf_counter()-start)*1000,2)))
     db.execute('DELETE FROM timings WHERE rowid <= (SELECT max(rowid)-2000 FROM timings)')
     db.commit()
   except Exception:pass
class TimedPort:
 def __init__(self,port,root,operation,methods):self.port,self.root,self.operation,self.methods=port,root,operation,methods
 def __getattr__(self,name):
  value=getattr(self.port,name)
  if name not in self.methods:return value
  def call(*args,**kwargs):
   with span(self.root,self.operation,self.methods[name]):return value(*args,**kwargs)
  return call
