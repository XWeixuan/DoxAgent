import json,time,sqlite3
from pathlib import Path
from datetime import UTC,datetime
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
from doxagent.persistent_runtime_v2.fact_periods import visible_pending
from doxagent.persistent_runtime_v2.w1_context import compile_provisional_view
from doxagent.v2_read.native_content import NativeContent
p=Path('/data/runtime/runtime.sqlite3');j=RuntimeJournal(p,initialize=False)
def forbidden(*args,**kwargs):raise RuntimeError('read-only audit')
j.set=forbidden
r=object.__new__(SQLitePersistentRuntimeV2Repository);r.path=p;r.content=NativeContent(p)
with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as d:
 all_counts=dict(d.execute("SELECT ticker,count(*) FROM runtime_v2_candidates WHERE daily_status='PENDING' GROUP BY ticker"))
 tickers=[row[0] for row in d.execute("SELECT key FROM runtime_values WHERE namespace='schedule235'")]
at=datetime.now(UTC);out=[]
for ticker in tickers:
 t=time.perf_counter();facts=visible_pending(r,j,ticker,at);view=compile_provisional_view(facts)
 out.append(dict(ticker=ticker,backlog=all_counts.get(ticker,0),model_visible=len(facts),provisional_utf8_bytes=len(view.encode()),read_ms=round(1000*(time.perf_counter()-t),2)))
print(json.dumps(dict(at=at.isoformat(),network='none',orders_sent=0,model_calls=0,tickers=out)))
