"""40-Ticker controlled localhost HTTP envelopes; no sites, models or production DB.

Exercises real Source/joint/Client/Curl admission, RSS parsing, one inflight per
physical Work, Acquisition finish/hour flushing. BODY/Stream burst is a separate
benchmark. Website TLS, parser diversity and access risk are not simulated.
"""
import argparse
import asyncio
from collections import Counter
from datetime import timedelta
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import math
from pathlib import Path
import threading
import time
from types import SimpleNamespace

from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
from doxagent.message_bus_v2.news_adapters import _rss_rows
from doxagent.message_bus_v2.publisher_http import PublisherClients,source_http_scope
from doxagent.message_bus_v2.scheduler import SchedulerGroupLimiter,POLL_TIMINGS
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.schema import AcquisitionMode,SchedulerConstraints,utc_now

XML=('<rss><channel>'+''.join(f'<item><guid>{i}</guid><title>Known synthetic item {i}</title><description>'+('known material '*100)+'</description></item>' for i in range(5))+'</channel></rss>').encode()
class Server(ThreadingHTTPServer):
    request_queue_size=512
    daemon_threads=True
class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    active=peak=0
    lock=threading.Lock()
    def log_message(self,*args):pass
    def do_GET(self):
        value=int(self.path.strip('/'))
        # Service-time mix must be independent of the simulated publisher key.
        # Otherwise modulo-20 routing puts every slow request on host zero.
        sample=(value//20 + value*37)%100
        delay=3 if sample==0 else 1.5 if sample%10==0 else .35
        with self.lock:
            Handler.active+=1;Handler.peak=max(Handler.peak,Handler.active)
        try:
            time.sleep(delay)
            self.send_response(200);self.send_header('Content-Length',str(len(XML)));self.end_headers();self.wfile.write(XML)
        except (BrokenPipeError,ConnectionResetError):pass
        finally:
            with self.lock:Handler.active-=1

def distribution(values):
    v=sorted(values)
    return {'n':len(v),**{label:round(v[min(len(v)-1,math.ceil(len(v)*p)-1)],3) if v else None
                        for label,p in [('p50',.5),('p95',.95),('p99',.99),('max',1)]}}

async def scenario(root,rate,seconds,port):
    store=AcquisitionStore(root/f'acquisition-{rate}.sqlite3',initialize=True)
    clients=PublisherClients();sources=[];bindings=[];states=[];limiters=[]
    count=rate*20
    for group in range(math.ceil(count/40)):
        source=SimpleNamespace(source_id=f'envelope{group}',version=1,default_parameters={},acquisition_mode=AcquisitionMode.BY_TICKER)
        sources.append(source);limiters.append(SchedulerGroupLimiter(SchedulerConstraints(max_concurrency=4,minimum_request_gap_seconds=0)))
    now=utc_now()
    for i in range(count):
        binding=SimpleNamespace(binding_id=f'Z{i%40:02}:envelope{i//40}',ticker=f'Z{i%40:02}',version=1)
        state={'checkpoint':{'known_items':list(range(5))},'bootstrap_complete':True,'target_due_at':now.isoformat(),'schedule_interval_seconds':20}
        store.save_unit(sources[i//40],binding,'HEAD',state,'isolated');bindings.append(binding);states.append(state)
    started=time.monotonic();deadline=started+seconds;cpu=time.process_time()
    admission=[];wall=[];interval=[];failures=Counter();done=0;spike=[]
    work_locks=[asyncio.Lock() for _ in range(count)]
    async def one(i,due):
        async with work_locks[i]:
            await execute(i,due)
    async def execute(i,due):
        nonlocal done
        began=time.monotonic();stamp=utc_now();timings={};requests=[]
        token=POLL_TIMINGS.set(timings);rt=REQUESTS.set(requests)
        try:
            # 20 independent simulated publishers on ONE local server; each
            # uses its real 16-handle Curl pool and real Client semaphore.
            async with source_http_scope(limiters[i//40].permit):
                response=await clients.request(('simulated-publisher',(i//40)%20),'GET',f'http://127.0.0.1:{port}/{i}',timeout=45)
            assert len(_rss_rows(response.text))==5
            for request in requests:
                request.update(role='listing',list_validated=True,proof_basis='TRANSPORT_SEND',status_code=200,response_received_at=utc_now().isoformat())
            state=dict(states[i],last_latency_ms=round((time.monotonic()-began)*1000),last_attempt_at=stamp.isoformat())
            await asyncio.to_thread(store.finish,sources[i//40],[bindings[i]],'HEAD',state,'isolated',run_id=f'{i}:{began}',due=stamp,dispatched=stamp,requests=requests,valid=True)
            done+=1;admission.append(timings.get('http_admission_ms',0));wall.append((time.monotonic()-began)*1000)
        except Exception as exc:failures[type(exc).__name__]+=1
        finally:POLL_TIMINGS.reset(token);REQUESTS.reset(rt)
    async def actor(i):
        # Same per-Source spreading contract as _initialize_due_slots: a
        # Source's 40 Tickers occupy its whole 20s period, not a .4s cohort.
        members=min(40,count-(i//40)*40)
        due=started+(i%40)*20/members;previous=None
        while due<deadline:
            await asyncio.sleep(max(0,due-time.monotonic()))
            began=time.monotonic()
            if previous is not None:interval.append(max(0,(began-previous-20)*1000))
            previous=began
            await one(i,due)  # one physical Work never overlaps itself
            due+=20
    async def flush():
        while time.monotonic()<deadline:
            await asyncio.sleep(10);await asyncio.to_thread(store.flush)
    async def burst():
        await asyncio.sleep(min(seconds/2,300))
        # Force-refresh pulse through existing Work locks: a refresh cannot
        # overlap its own normal poll or advance a concurrent cursor.
        pulse=[(j%len(sources))*40+j//len(sources) for j in range(min(160,count))]
        await asyncio.gather(*(one(i,0) for i in pulse if i<count))
    actors=[asyncio.create_task(actor(i)) for i in range(count)]
    f=asyncio.create_task(flush());b=asyncio.create_task(burst())
    try:await asyncio.gather(*actors,b)
    finally:
        f.cancel();await asyncio.gather(f,return_exceptions=True);await clients.close();await asyncio.to_thread(store.flush);store.close()
    return {'tickers':40,'rps':rate,'seconds':seconds,'physical_works':count,'requests_completed':done,'failures':dict(failures),
        'cpu_s':round(time.process_time()-cpu,3),'wall_s':round(time.monotonic()-started,3),'peak_local_http':Handler.peak,
        'admission_ms':distribution(admission),'poll_wall_ms':distribution(wall),'interval_late_ms':distribution(interval),
        'scope':'localhost only; real Source/Client/Curl/role, RSS parser, Acquisition finish and hour flush; no TLS or BODY'}

async def main(args):
    root=Path(args.directory);root.mkdir(parents=True,exist_ok=True)
    server=Server(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    results=[]
    try:
        for rate in args.rates:
            result=await scenario(root,rate,args.seconds,server.server_port);results.append(result)
            Path(args.output).write_text(json.dumps(results,indent=2),encoding='utf-8');print(json.dumps(result),flush=True)
    finally:server.shutdown();server.server_close();thread.join(2)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--directory',required=True);p.add_argument('--output',required=True)
    p.add_argument('--seconds',type=int,default=600);p.add_argument('--rates',type=int,nargs='+',default=[96,225]);asyncio.run(main(p.parse_args()))
