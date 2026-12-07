"""Local, isolated SQLite comparison; no production or external provider access."""
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
from statistics import median
from time import perf_counter
from datetime import UTC,datetime
from unittest.mock import Mock
import json
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from doxagent.persistent_runtime_v2.schedule235 import market_clock,market_round

at=datetime(2026,12,8,6,tzinfo=UTC)
with TemporaryDirectory() as temp:
    journal=RuntimeJournal(Path(temp)/'runtime.db',clock=lambda:at)
    owner=SimpleNamespace(journal=journal,calendar=MarketCalendar(journal))
    clock=market_clock(owner);clock.maintenance_period(at);clock.closed_cycle(at)
    report={}
    for phase in ('recovery','ingress'):
        report[phase]={}
        for shared in (False,True):
            samples=[];snapshot=Mock(wraps=owner.calendar.snapshot);owner.calendar.snapshot=snapshot
            for repeat in range(5):
                began=perf_counter()
                with market_round(owner,at) if shared else nullcontext():
                    for ticker in range(26):
                        clock=market_clock(owner)
                        if phase=='recovery':clock.maintenance_period(at)
                        clock.closed_cycle(at)
                samples.append((perf_counter()-began)*1000)
            report[phase]['shared' if shared else 'baseline']=dict(median_ms=round(median(samples),3),snapshots_per_round=snapshot.call_count//5)
            owner.calendar.snapshot=snapshot._mock_wraps
    with journal.transaction() as db:
        db.executemany("INSERT INTO runtime_tasks(id,ticker,kind,status,inputs,receipt,due_at,updated_at) VALUES(?,'MU','CASE','SUCCEEDED','{}','{}','2000','2000')",[(f'history-{i}',) for i in range(50000)])
    journal.put_task('pending','MU','CASE',{})
    report['health']={}
    for label,sql in [('baseline',"SELECT min(due_at) FROM runtime_tasks WHERE status='PENDING'"),('active',"SELECT min(due_at) FROM runtime_tasks INDEXED BY runtime_tasks_recovery_active WHERE status IN ('PENDING','RUNNING') AND status='PENDING'")]:
        samples=[]
        with journal.transaction(write=False,expand=False) as db:
            for _ in range(20):
                began=perf_counter();db.execute(sql).fetchone();samples.append((perf_counter()-began)*1000)
            plan=[r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql)]
        report['health'][label]=dict(median_ms=round(median(samples),4),plan=plan)
    report.update(tickers=26,rounds=5,history_tasks=50000,environment='Local Windows SQLite; not production latency',production_writes=0,paid_model_calls=0)
    Path(__file__).with_name('clock-benchmark.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))
    # This standalone audit owns the journal and its same-thread reusable reader.
    journal._reads.connection.close()
