"""SELECT-only equivalence experiment, not an implementation patch."""
import json
import sqlite3
import statistics
import time
from contextlib import contextmanager
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.capital import CapitalLedger

path='/data/runtime/runtime.sqlite3'
journal=RuntimeJournal(path,initialize=False)
projection=[False]
class DB:
    def __init__(self, connection):self.connection=connection
    def execute(self, sql, args=()):
        if projection[0]:
            if sql=='SELECT id,payload FROM te_attempts WHERE account=?':
                sql="SELECT id,json_object('job_id',job_id) AS payload FROM te_attempts WHERE account=?"
            elif sql=='SELECT id,payload FROM te_jobs WHERE account=?':
                sql="SELECT id,json_object('leg',leg,'execution_id',execution_id,'leg_id',CASE WHEN json_type(payload,'$.leg_id') IS NULL THEN execution_id ELSE json_extract(payload,'$.leg_id') END) AS payload FROM te_jobs WHERE account=?"
        return self.connection.execute(sql,args)
@contextmanager
def readonly(**kw):
    assert not kw.get('write',True)
    c=sqlite3.connect('file:'+path+'?mode=ro',uri=True)
    c.execute('pragma query_only=on');c.row_factory=journal.content.row
    try:yield DB(c)
    finally:c.close()
journal.transaction=readonly
repo=ExecutionRepository(journal,initialize=False)
with readonly(write=False) as db:
    account=db.execute('select account from te_executions order by rowid desc limit 1').fetchone()[0]
    cardinality={t:db.execute('select count(*) from '+t+' where account=?',(account,)).fetchone()[0] for t in ['te_attempts','te_jobs','te_fills']}
    payload_bytes={t:db.execute('select sum(length(payload)) from '+t+' where account=?',(account,)).fetchone()[0] for t in ['te_attempts','te_jobs']}
times={'baseline':[],'projection':[]};equal=[]
for _ in range(5):
    values=[]
    for mode in [False,True]:
        projection[0]=mode
        start=time.perf_counter();values.append(CapitalLedger(repo).book(account))
        times['projection' if mode else 'baseline'].append((time.perf_counter()-start)*1000)
    equal.append(values[0]==values[1])
assert all(equal)
print(json.dumps(dict(cardinality=cardinality,payload_bytes=payload_bytes,times_ms=times,all_fields_equal=equal,read_only=True)))
