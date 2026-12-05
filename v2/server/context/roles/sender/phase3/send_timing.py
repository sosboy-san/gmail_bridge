"""Opt-in fixed-stage timing only. Never store mail or credential values."""
from contextlib import contextmanager,closing
import os,re,sqlite3,sys,time
from pathlib import Path
STAGES=frozenset(('api_prepare','api_commit','api_status','api_version','api_capabilities','api_setup','api_auth','api_quota','api_intent','api_settings_pin','api_queue_prepare','api_queue_commit','bridge_read','bridge_prepare','source_check','smtp','history_preflight','history_validate','history_find','history_prefetch','history_insert','worker_cycle','cleanup_check','cleanup_delete',
                  'history_prepare','smtp_recheck','smtp_defer_history','smtp_defer_permission','smtp_defer_validation',
                  'worker_dispatch','worker_setup','smtp_policy','smtp_ingest','delivery_lookup','smtp_authorize','smtp_claim','smtp_connect',
                  'smtp_verify','smtp_permission_commit','api_eml','api_eml_body','api_eml_validate','api_eml_queue','api_eml_binding','api_eml_file',
                  'smtp_dns','smtp_tcp','smtp_tls','smtp_greeting','smtp_data_write','smtp_final_reply',
                  'api_eml_seal','api_eml_write','api_eml_sync','api_eml_publish',
                  'eml_file_read','eml_worker_settings','eml_worker_permission','eml_worker_verify','eml_worker_smtp_setup',
                  'eml_result_record','eml_history_archive','eml_history_prepare_overlap','eml_result_publish','history_google_profile',
                  'history_google_labels','history_google_search','history_google_readback','history_google_insert'))
@contextmanager
def span(root,operation,stage,*,started=None):
 start=time.perf_counter() if started is None else started
 try:yield
 finally:
  valid=stage in STAGES and re.fullmatch('[a-f0-9]{32}',operation or '')
  elapsed_ms=round((time.perf_counter()-start)*1000,2)
  if valid and os.environ.get('BRIDGE_SEND_TIMING_STDOUT')=='1':
   print(f'GMB_SEND_TIMING stage={stage} elapsed_ms={elapsed_ms} operation={operation}',file=sys.stderr,flush=True)
  if valid and os.environ.get('BRIDGE_SEND_TIMING')=='1':
   try:
    path=Path(root)/'control/send-timings.sqlite';path.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(path,timeout=.2)) as db:
     db.execute('CREATE TABLE IF NOT EXISTS timings (operation_id TEXT,stage TEXT,at REAL,elapsed_ms REAL)')
     db.execute('INSERT INTO timings VALUES (?,?,?,?)',(operation,stage,time.time(),elapsed_ms))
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
