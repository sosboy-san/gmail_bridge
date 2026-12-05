"""Persistent per-account polling schedule; no IMAP work in the scheduler."""
from contextlib import closing
import sqlite3,time
from pathlib import Path
from phase3.first_setup import write_new,private

class ReceiveSchedule:
    def __init__(self,path,clock=time.time):
        self.path,self.clock=Path(path),clock
        if not self.path.exists():write_new(self.path,'')
        private(self.path)
        with closing(sqlite3.connect(self.path)) as db:db.execute('CREATE TABLE IF NOT EXISTS checks(account TEXT PRIMARY KEY,checked REAL NOT NULL)')
    def due(self,account,interval):
        with closing(sqlite3.connect(self.path)) as db:row=db.execute('SELECT checked FROM checks WHERE account=?',(account,)).fetchone()
        return not row or self.clock()-row[0]>=interval or self.clock()<row[0]
    def mark(self,accounts):
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany('INSERT INTO checks VALUES(?,?) ON CONFLICT(account) DO UPDATE SET checked=excluded.checked',[(a,self.clock())for a in accounts]);db.commit()
