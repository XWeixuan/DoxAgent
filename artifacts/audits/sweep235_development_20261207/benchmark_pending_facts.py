from pathlib import Path
import time,json,hashlib
from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
from doxagent.v2_read.native_content import NativeContent
r=object.__new__(SQLitePersistentRuntimeV2Repository);r.path=Path('/data/runtime/runtime.sqlite3');r.content=NativeContent(r.path)
out=[]
for ticker in ['INTC','MU','COHR']:
 row={'ticker':ticker,'calls':[]}
 for _ in range(2):
  at=time.perf_counter();cpu=time.process_time();v=r.pending_provisional(ticker)
  row['calls'].append(dict(count=len(v),wall_ms=round(1000*(time.perf_counter()-at),1),cpu_ms=round(1000*(time.process_time()-cpu),1),digest=hashlib.sha256(json.dumps([x.model_dump(mode='json') for x in v],sort_keys=True).encode()).hexdigest()))
 out.append(row)
print(json.dumps(out))
