"""Bounded SELECT-only post-release observation; no synthetic Cases or orders."""
import json,sqlite3,math,statistics,os
from contextlib import closing
from pathlib import Path
from datetime import UTC,datetime
import sys
start=sys.argv[1]
root=Path('/data');result=dict(at=datetime.now(UTC).isoformat(),start=start)
health=root/'runtime/runtime.scheduler-health.json'
if health.is_file():result['health']=json.loads(health.read_text())
active=root/'read/active.json'
read=Path(json.loads(active.read_text())['path']) if active.is_file() else root/'read/v2.sqlite3'
result['read_database']=str(read)
cases=[]
with closing(sqlite3.connect((root/'runtime/runtime.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
    result['active_tasks']=db.execute("SELECT kind,status,count(*) FROM runtime_tasks INDEXED BY runtime_tasks_recovery_active WHERE status IN ('PENDING','RUNNING') GROUP BY kind,status").fetchall()
    headers=[r for r in db.execute('SELECT ticker,case_id,status,created_at FROM runtime_v2_cases ORDER BY rowid DESC LIMIT 500') if r[3]>=start]
with closing(sqlite3.connect(read.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
    for ticker,case,status,created in headers:
        row=db.execute("SELECT payload FROM object_current WHERE kind='case' AND ticker=? AND id=?",(ticker,case)).fetchone()
        value=json.loads(row[0]) if row else {}
        cases.append(dict(ticker=ticker,case_id=case,status=status,created_at=created,non_model_seconds=value.get('non_model_seconds')))
values=sorted(c['non_model_seconds'] for c in cases if isinstance(c['non_model_seconds'],(int,float)))
result.update(cases=cases,latency=dict(n=len(values),p50=statistics.median(values) if values else None,p95=values[math.ceil(len(values)*.95)-1] if values else None,max=max(values) if values else None))
print(json.dumps(result))
