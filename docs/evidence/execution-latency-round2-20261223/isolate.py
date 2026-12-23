"""Temporary, offline diagnosis against the released image; no candidate fixes."""
import asyncio
import inspect
import json
import pathlib
import statistics
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

from tests.test_fast_lane_live import test_live_output_delivery_intake_broker_and_duplicate_group_use_existing_chain as fixture
from tests.test_trade_execution import profile
from doxagent.trade_execution.ibkr_session import IbkrSession
from doxagent.trade_execution.portfolio import account_funds, validated_margin_change, funds_after

out = {}

# Decode invokes callbacks serially: a preceding durable order callback can block
# an already available WhatIf callback, even though WhatIf itself does no DB I/O.
def callback_case(delay):
    calls=[]
    def sink(*args):
        calls.append(args[0]);time.sleep(delay)
    s=IbkrSession(profile(),event_sink=sink)
    app=s._make_app();s.app=app
    event=threading.Event();s.requests[900]={'event':event,'rows':[],'error':None}
    state=SimpleNamespace(status='PreSubmitted',initMarginChange='1',maintMarginChange='1',warningText='')
    order=SimpleNamespace(whatIf=True)
    start=time.perf_counter()
    def decode():
        app.orderStatus(1,'Submitted',0,1,0,1,0,0,82,'',0)
        app.openOrder(900,None,order,state)
    thread=threading.Thread(target=decode);thread.start()
    assert event.wait(2);thread.join()
    return {'ms':(time.perf_counter()-start)*1000,'durable_sink_calls':calls}
out['serial_callback_head_of_line']={str(delay):callback_case(delay) for delay in [0,.15]}

# Event-loop default-pool contention can delay WhatIf before it starts.
async def pool_case():
    from concurrent.futures import ThreadPoolExecutor
    loop=asyncio.get_running_loop();loop.set_default_executor(ThreadPoolExecutor(1))
    occupied=threading.Event()
    def slow():occupied.set();time.sleep(.15)
    task=asyncio.create_task(asyncio.to_thread(slow))
    while not occupied.is_set():await asyncio.sleep(0)
    start=time.perf_counter()
    worker=await asyncio.to_thread(time.perf_counter)
    await task
    return (worker-start)*1000
out['default_pool_injected_queue_ms']=asyncio.run(pool_case())

preview={'status':'VALIDATED','rows':[{'initial_margin_change':'500','warning':''}]}
snap={'account_values':{'AccountReady':'true',**{k:{'value':'20000','currency':'USD'} for k in ['NetLiquidation','AvailableFunds','LookAheadAvailableFunds']}}}
times=[]
from decimal import Decimal
for _ in range(1000):
    t=time.perf_counter();funds_after(account_funds(snap),validated_margin_change(preview),Decimal(1500));times.append((time.perf_counter()-t)*1000)
out['risk_arithmetic_ms']={'median':statistics.median(times),'max':max(times)}

# Reuse the original release acceptance fixture. Count each transaction and
# method span; the broker remains a test double, with a zero-delay WhatIf.
src=inspect.getsource(fixture).split('):\n',1)[1].split('        assert output.record')[0]
src=src.replace('2026,10,9,14','2026,12,16,12').replace('case.market_trade_date = None','case.market_trade_date = clock().date()')
samples=[]
for iteration in range(8):
    scope=dict(fixture.__globals__,tmp_path=pathlib.Path(tempfile.mkdtemp()))
    exec('if True:\n'+src+'        pass\n    finally: pass',scope)
    output,journal,case,trade,executor,repo,revision,service=(scope[n] for n in ('output','journal','case','trade','executor','repo','revision','service'))
    broker=executor.broker(revision);original_sync=broker.sync
    broker.sync=lambda:dict(original_sync(),connection_generation=0)
    broker.resident_account=True;broker.healthy=True;broker.account_stream_valid=True;broker.connection_generation=0
    broker.resident_snapshot=broker.sync
    asyncio.run(executor._sync(broker,'DU_TEST'))
    executor.sessions.venue(journal.clock());executor.sessions.cycle_id(journal.clock())
    from doxagent.trade_execution.intake import ExecutionIntake
    intake=ExecutionIntake(journal)  # Once at process startup, outside intent timings.
    segments=[];transactions=[];stage=['release'];stamps={}
    original_transaction=journal.transaction
    @contextmanager
    def transaction(**kw):
        t=time.perf_counter();acquired=None;statements=[];tx_stage=stage[0]
        try:
            with original_transaction(**kw) as db:
                acquired=time.perf_counter()
                db.set_trace_callback(lambda sql: statements.append(sql[:110]))
                try:yield db
                finally:db.set_trace_callback(None)
        finally:
            transactions.append({'stage':tx_stage,'write':kw.get('write',True),'elapsed_ms':(time.perf_counter()-t)*1000,'begin_ms':None if acquired is None else (acquired-t)*1000,'sql':statements})
    journal.transaction=transaction
    for obj,names in [(repo,['admit','cycle_for_entry_read','reserve_attempt','mark_submitting','event']),
                      (broker,['connect','contract','market_rules','what_if','submit'])]:
        for name in names:
            original=getattr(obj,name)
            def wrap(*a,_fn=original,_name=name,**kw):
                t=time.perf_counter()
                if _name=='submit':stamps['submit_start']=t;stage[0]='after_submit'
                try:return _fn(*a,**kw)
                finally:segments.append({'name':_name,'ms':(time.perf_counter()-t)*1000})
            setattr(obj,name,wrap)
    t=time.perf_counter();assert output.record(case,trade)=='READY';released=time.perf_counter()
    stage[0]='delivery';assert asyncio.run(output.deliver(intake))==1
    delivered=time.perf_counter();stage[0]='step'
    asyncio.run(executor.step('trade:'+case.case_id+':entry'));finished=time.perf_counter()
    assert len(broker.sent)==1
    samples.append({'record_ms':(released-t)*1000,'delivery_ms':(delivered-released)*1000,
                    'step_ms':(finished-delivered)*1000,'record_return_to_step_return_ms':(finished-released)*1000,
                    'record_return_to_submit_ms':(stamps['submit_start']-released)*1000,
                    'segments':segments,'transactions':transactions})
    service.close()
out['isolated_zero_network_samples']=samples

# No polling sleeps are inserted: publish a valid book after 50ms and measure
# callback -> return from the actual read-only quote Condition.
import pytest
from tests.test_trade_quote_recovery import socket_session, CONTRACT, publish
mp=pytest.MonkeyPatch()
fixture_generator=socket_session.__wrapped__(mp)
session,apps,ids,subscriptions,cancels,_=next(fixture_generator)
session.subscribe_quote(CONTRACT,'resident')
app,req,_=subscriptions[0]
book_stamp={}
def inject():
    publish(app,req);book_stamp['at']=time.perf_counter()
timer=threading.Timer(.05,inject);timer.start();started=time.perf_counter()
assert session.wait_quote(CONTRACT,'BUY',5,True,1)
finished=time.perf_counter();timer.join()
out['quote_wait']={'start_to_ready_ms':(finished-started)*1000,'callback_to_return_ms':(finished-book_stamp['at'])*1000}
session.close();fixture_generator.close();mp.undo()
print(json.dumps(out))
