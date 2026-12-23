"""Compare every returned ledger field in one production read snapshot."""
import importlib.util
import json
import sqlite3
import statistics
import time
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.capital import CapitalLedger

spec = importlib.util.spec_from_file_location('doxagent.trade_execution._baseline_capital', '/work/baseline/src/doxagent/trade_execution/capital.py')
old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
path = '/data/runtime/runtime.sqlite3'
journal = RuntimeJournal(path, initialize=False)
repo = ExecutionRepository(journal, initialize=False)
db = sqlite3.connect('file:'+path+'?mode=ro', uri=True)
db.execute('PRAGMA query_only=ON'); db.row_factory=journal.content.row
db.execute('BEGIN')
try:
    account = db.execute('SELECT account FROM te_executions ORDER BY rowid DESC LIMIT 1').fetchone()[0]
    cardinality = {table:db.execute('SELECT COUNT(*) FROM '+table+' WHERE account=?',(account,)).fetchone()[0]
                   for table in ['te_jobs','te_attempts','te_fills']}
    times = {'baseline':[], 'candidate':[]}
    for iteration in range(10):
        values = {}
        order = [('baseline',old.CapitalLedger),('candidate',CapitalLedger)]
        for name, cls in order if iteration % 2 == 0 else reversed(order):
            start = time.perf_counter()
            values[name] = cls(repo).book(account,db=db)
            times[name].append((time.perf_counter()-start)*1000)
        assert values['baseline'] == values['candidate']
    print(json.dumps(dict(all_fields_equal=True,comparisons=10,cardinality=cardinality,
                         elapsed_ms=times,read_only=True)))
finally:
    db.rollback();db.close()
