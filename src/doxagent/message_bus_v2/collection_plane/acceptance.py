"""Opt-in, absolute-deadline acceptance sample; no SQL or per-round logging."""
import asyncio
from array import array
from collections import Counter
from datetime import datetime, UTC
import json
import logging
import os
import time

_until = os.getenv('DOXAGENT_SOURCE_ACCEPTANCE_UNTIL','')
try:_until = datetime.fromisoformat(_until).timestamp() if _until else 0
except (ValueError,TypeError):_until=0
_samples = {}
_count = 0
_started = False
_closed = False


async def _finish():
    global _closed, _samples
    _closed = True
    samples, _samples = _samples, {}
    def emit():
        for source,(counts,columns) in samples.items():
            result={}
            for name,values in columns.items():
                values=sorted(values);n=len(values)
                result[name]={'n':n,'p50':values[(n-1)//2],
                    'p95':values[max(0,(95*n+99)//100-1)],'max':values[-1]} if n else {'n':0}
            logging.getLogger(__name__).warning('source_acceptance %s',json.dumps(
                {'source':source,'until':_until,'counts':dict(counts),'seconds':result},separators=(',',':')))
    await asyncio.to_thread(emit)


def observe(source, **values):
    try:_observe(source,**values)
    except Exception:pass  # Optional sampling must never affect collection.


def _observe(source, *, due, dispatched, elapsed_ms, status, timings):
    global _started,_count
    if not _until or _closed or time.time()>=_until:return
    if not _started:
        _started=True
        asyncio.get_running_loop().call_later(max(0,_until-time.time()),lambda:asyncio.create_task(_finish()))
    counts,columns=_samples.setdefault(source,(Counter(),{}))
    counts['rounds']+=1;counts[status]+=1
    if _count>=100000:
        counts['diagnostic_truncated']+=1;return
    _count+=1
    values={'due_to_dispatch':max(0,(dispatched-due).total_seconds()),'dispatch_to_finish':elapsed_ms/1000}
    for key in ('http_admission_ms','source_http_wait_ms','http_transport_ms'):
        if timings.get(key) is not None:values[key.removesuffix('_ms')]=timings[key]/1000
    for key,value in values.items():columns.setdefault(key,array('d')).append(value)
