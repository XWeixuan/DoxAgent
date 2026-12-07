"""Bounded read-only release evidence; Native payloads are only hashed."""
import hashlib,json,sqlite3
from contextlib import closing
from datetime import UTC,datetime
from pathlib import Path
from doxagent.ticker_initialization.repository import InitializationRepository
root=Path('/data');control=InitializationRepository(root/'initialization/control.sqlite3',initialize=False)
result=dict(at=datetime.now(UTC).isoformat(),libraries={})
with closing(sqlite3.connect((root/'runtime/runtime.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
    db.row_factory=sqlite3.Row
    cols={r[1] for r in db.execute('PRAGMA table_info(runtime_v2_candidates)')}
    result['finite_columns']={'o2_disposition','o2_retry_period_id'}<=cols
    projection='daily_status,o2_disposition' if result['finite_columns'] else 'daily_status'
    result['candidates']=[dict(r) for r in db.execute('SELECT '+projection+',count(*) AS n FROM runtime_v2_candidates GROUP BY '+projection)]
    result['active_tasks']=[dict(r) for r in db.execute("SELECT kind,status,count(*) AS n FROM runtime_tasks INDEXED BY runtime_tasks_recovery_active WHERE status IN ('PENDING','RUNNING') GROUP BY kind,status")]
    tickers=[r[0] for r in db.execute('SELECT DISTINCT ticker FROM runtime_v2_candidates')]
    if result['finite_columns']:
        result['legacy_handoffs']=[dict(r) for r in db.execute("SELECT id,json_array_length(json_extract(receipt,'$.legacy_final_ids')) AS n FROM runtime_tasks WHERE id LIKE 'maintain235:%' AND json_extract(receipt,'$.legacy_final_ids') IS NOT NULL")]
for ticker in tickers:
    revision=control.active_revision(ticker);artifact=revision['artifacts']['event_library']
    path=Path(artifact.get('root') or root/'events')/'US'/ticker/'event_library.sqlite3'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        canonical={}
        for table in ['library_heads','canonical_events','canonical_event_revisions','canonical_facts','canonical_fact_revisions']:
            rows=db.execute('SELECT * FROM '+table+' ORDER BY 1,2').fetchall()
            canonical[table]=dict(n=len(rows),sha256=hashlib.sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest())
        result['libraries'][ticker]=dict(schema=db.execute('PRAGMA user_version').fetchone()[0],active_version=artifact['version'],canonical=canonical,mappings=db.execute('SELECT disposition,count(*) FROM runtime_atomic_mappings WHERE runtime_scope=? GROUP BY disposition',('runtime-v2:'+ticker,)).fetchall())
print(json.dumps(result))
