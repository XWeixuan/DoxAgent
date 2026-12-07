import time,json
from datetime import datetime,UTC
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from doxagent.market_clock import MarketClock
from doxagent.v2_control.repository import ControlRepository
j=RuntimeJournal('/data/runtime/runtime.sqlite3',initialize=False)
def forbidden(*a,**kw):raise RuntimeError('read only benchmark')
j.set=forbidden
get=j.get;calls=[0]
def counted(*a,**kw):calls[0]+=1;return get(*a,**kw)
j.get=counted
c=MarketCalendar(j);at=datetime.now(UTC);t=time.perf_counter();cpu=time.process_time()
for _ in range(26):
 m=MarketClock(c.snapshot() if hasattr(c,'snapshot') else c);m.maintenance_period(at);m.closed_cycle(at)
out=dict(iterations=26,calendar_scalar_reads=calls[0],wall_ms=round(1000*(time.perf_counter()-t),1),cpu_ms=round(1000*(time.process_time()-cpu),1))
control=ControlRepository(j);t=time.perf_counter()
for _ in range(100):control.get('MU')
out['control_100_ms']=round(1000*(time.perf_counter()-t),1)
print(json.dumps(out))
