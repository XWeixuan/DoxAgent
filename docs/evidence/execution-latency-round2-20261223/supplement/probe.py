"""Offline source-behavior and transaction-envelope probes; no production writes."""
import asyncio, inspect, json, pathlib, statistics, tempfile, threading, time, sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
import pytest
from tests.test_trade_quote_recovery import socket_session, CONTRACT, OTHER, publish, reader_for
from tests.test_fast_lane_live import test_live_output_delivery_intake_broker_and_duplicate_group_use_existing_chain as fixture

out={}
mp=pytest.MonkeyPatch();gen=socket_session.__wrapped__(mp)
s,apps,ids,requests,cancels,_=next(gen)
r=reader_for(s);r.resident={};r.warm_cursor=0
r.executor=SimpleNamespace(sessions=SimpleNamespace(market=SimpleNamespace(venue=lambda now:'SMART'),classify=lambda now,c:'EXTENDED'))
r.contract=lambda symbol,venue: dict(CONTRACT if symbol=='HIMS' else OTHER,exchange=venue)
now=datetime.now(UTC);s.connect()
r.warm({'HIMS','TQQQ'},now);r.warm({'HIMS','TQQQ'},now)
key=(101,'SMART');app,req,_=next(x for x in requests if x[2]==101)
publish(app,req);before=len(requests)
r.watch_quote(CONTRACT,'prepare',side='BUY',strategy=s.profile.strategy,both=True)
out['fresh_resident_reuse']={'requests_added':len(requests)-before,'owners':sorted(s.quote_owners[key])}

def expire():
    with s.quote_lock:
        q=s.quotes[key];q['bid_received_at']=q['ask_received_at']=time.time()-6;q['subscribed_mono']=time.monotonic()-10
expire();before=len(requests);before_cancel=len(cancels)
v=r.watch_quote(CONTRACT,'prepare',side='BUY',strategy=s.profile.strategy,both=True)
out['stale_resident_refresh']={'requests_added':len(requests)-before,'cancels_added':len(cancels)-before_cancel,'owners_preserved':sorted(s.quote_owners[key]),'diagnostic':v['_diagnostic']['reason']}
new_req=s.quotes[key]['request_id'];publish(app,new_req)
expire();s.quote_refresh_after[key]=0
original=s.subscribe_quote;injected=[]
def race(c,owner,*,refresh=False):
    if refresh:
        publish(app,new_req);injected.append(s.quote_snapshot(CONTRACT)['ask_received_at'])
    return original(c,owner,refresh=refresh)
s.subscribe_quote=race;before=len(requests);before_cancel=len(cancels)
v=r.watch_quote(CONTRACT,'prepare',side='BUY',strategy=s.profile.strategy,both=True)
out['tick_between_refresh_decision_and_execution']={'fresh_tick_injected':bool(injected),'requests_added':len(requests)-before,'cancels_added':len(cancels)-before_cancel,'result':v['_diagnostic']['reason'] if v['_diagnostic'] else 'VALID'}
s.subscribe_quote=original
# Reconnect maintenance rebuilds resident-only streams incrementally.
s.release_quote(CONTRACT,'prepare');app.error(-1,0,1100,'down');app.error(-1,0,1101,'lost');s.maintain()
out['resident_after_lost_data_restore']={'resident_keys':len(r.resident),'snapshots_before_rotation':sum(s.quote_snapshot(c) is not None for c in r.resident.values())}
r.warm({'HIMS','TQQQ'},now)
out['resident_after_lost_data_restore']['snapshots_after_one_tick']=sum(s.quote_snapshot(c) is not None for c in r.resident.values())
s.close();gen.close();mp.undo()

src=inspect.getsource(fixture).split('):\n',1)[1].split('        assert output.record')[0]
src=src.replace('2026,10,9,14','2026,12,16,12').replace('case.market_trade_date = None','case.market_trade_date = clock().date()')
rows=[]
for size in [0,32768]:
 for mode in ['original','one_transaction_envelope']:
  for trial in range(12):
   scope=dict(fixture.__globals__,tmp_path=pathlib.Path(tempfile.mkdtemp()))
   exec('if True:\n'+src+'        pass\n    finally: pass',scope)
   output,j,case,trade,repo,service=(scope[k] for k in ['output','journal','case','trade','repo','service'])
   from doxagent.trade_execution.intake import ExecutionIntake
   intake=ExecutionIntake(j)
   assert output.record(case,trade)=='READY'
   identity='trade:'+case.case_id
   if size:
    with j.transaction() as db:
     v=json.loads(db.execute("select payload from runtime_values where namespace='trade_intents' and key=?",(identity,)).fetchone()[0]);v['audit_context']['title']='x'*size
     db.execute("update runtime_values set payload=? where namespace='trade_intents' and key=?",(json.dumps(v),identity))
   with j.transaction() as db:db.execute("insert into runtime_values values('probe','counter','0')")
   competitor=[];stop=threading.Event();started=threading.Event()
   def writer():
    c=sqlite3.connect(j.path,timeout=1);c.execute('pragma synchronous=FULL')
    while not stop.is_set():
     t=time.perf_counter();c.execute('begin immediate');acquired=time.perf_counter()
     c.execute("update runtime_values set payload=cast(cast(payload as integer)+1 as text) where namespace='probe' and key='counter'");c.commit()
     competitor.append({'wait_ms':(acquired-t)*1000,'total_ms':(time.perf_counter()-t)*1000});started.set();stop.wait(.002)
    c.close()
   thread=threading.Thread(target=writer);thread.start();assert started.wait(2)
   original=j.transaction;tx=[]
   @contextmanager
   def measured(**kw):
    t=time.perf_counter();a=None;precommit=None
    with original(**kw) as db:
     a=time.perf_counter();yield db;precommit=time.perf_counter()
    if kw.get('write',True):tx.append({'wait_ms':(a-t)*1000,'hold_body_ms':(precommit-a)*1000,'commit_exit_ms':(time.perf_counter()-precommit)*1000})
   j.transaction=measured
   t=time.perf_counter()
   if mode=='original':assert asyncio.run(output.deliver(intake))==1
   else:
    # Execute unchanged existing SQL methods under one outer transaction.
    # This is an envelope cost estimate, not the proposed adapter implementation.
    with measured(expand=False) as db:
     @contextmanager
     def shared(**kw):yield db
     j.transaction=shared
     task=j.claim_delivery('delivery:'+identity,case.ticker,identity)
     intent=j.prepare_delivery(task,identity);receipt=repo.admit(intent);j.complete_delivery(task,intent,receipt)
    j.transaction=measured
   elapsed=(time.perf_counter()-t)*1000
   stop.set();thread.join();j.transaction=original
   with original(write=False) as db:
    assert db.execute('select count(*) from te_executions where id=?',(identity,)).fetchone()[0]==1
   rows.append({'payload_padding_bytes':size,'mode':mode,'elapsed_ms':elapsed,'write_transactions':tx,'competitor':competitor})
   service.close()
out['delivery_sql_envelope_samples']=rows
print(json.dumps(out))
