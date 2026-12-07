from pathlib import Path
import time,json,hashlib
from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
from doxagent.persistent_runtime_v2.service import PersistentRuntimeV2Service
from doxagent.persistent_runtime_v2.schema import RuntimeCase
from doxagent.persistent_runtime_v2.providers import PublishedEventLibraryRuntimeProvider
from doxagent.event_library.provider import PublishedEventLibraryReader
from doxagent.v2_read.native_content import NativeContent
r=object.__new__(SQLitePersistentRuntimeV2Repository);r.path=Path('/data/runtime/runtime.sqlite3');r.content=NativeContent(r.path)
s=object.__new__(PersistentRuntimeV2Service);s.repository=r;s._w1_frozen_fact_contents={}
out=[]
for cid in ['case_7e4fdd65ba144333b07eb7e81c1bd5a4','case_749b55f17a714b8db5c59b0dfc47be51','case_121ea13dd0214ae38f442f90c6c0940d']:
 with r._connect() as d:case=RuntimeCase.model_validate_json(d.execute('SELECT payload_json FROM runtime_v2_cases WHERE case_id=?',(cid,)).fetchone()[0])
 s.known_events=PublishedEventLibraryRuntimeProvider(PublishedEventLibraryReader(case.version_pin.event_library_root))
 row={'ticker':case.ticker,'calls':[]}
 for _ in range(3):
  at=time.perf_counter();cpu=time.process_time();v=s._visible_provisional(case)
  row['calls'].append(dict(count=len(v),wall_ms=round(1000*(time.perf_counter()-at),1),cpu_ms=round(1000*(time.process_time()-cpu),1),digest=hashlib.sha256(json.dumps([x.model_dump(mode='json') for x in v],sort_keys=True).encode()).hexdigest()))
 out.append(row)
print(json.dumps(out))
