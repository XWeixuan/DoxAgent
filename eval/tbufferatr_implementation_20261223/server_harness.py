"""Production-host isolated SQLite/Runner workload, actual open-lot sizing; NO broker calls."""
import asyncio,json,sqlite3,time,statistics
from datetime import datetime,UTC,timedelta
from pathlib import Path
from types import SimpleNamespace
from doxagent.persistent_runtime_v2.journal import RuntimeJournal,encode
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.schema import historical_profile
from doxagent.trade_execution.sessions import Sessions
from doxagent.exit_strategy.repository import ExitRepository,_put
from doxagent.exit_strategy.schema import ExitPolicy,DynamicExitPolicy
from doxagent.exit_strategy.runner import ExitRunner

d=sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=2)
d.execute('PRAGMA query_only=ON')
row=d.execute("select payload from te_executions where json_extract(payload,'$.ownership_version')=2 and json_extract(payload,'$.group_state')='OPEN' limit 1").fetchone()
assert row,'No actual open group: do not substitute an invented load silently'
source=json.loads(row[0]);lot=json.loads(d.execute('select payload from te_lots where id=?',(source['id'],)).fetchone()[0]);profile_json=json.loads(d.execute('select payload from te_profiles where revision=?',(source['profile_revision'],)).fetchone()[0]);d.close()
q=abs(int(lot['remaining_qty']));N=float(source['filled_notional']);ep=N/int(source['filled_qty']);sign=lot['sign']
assert q>0 and N>0
async def scenario(dynamic,loss=False):
 now=[datetime(2026,12,23,12,tzinfo=UTC)]
 journal=RuntimeJournal(Path('dynamic'if dynamic else'legacy')/('loss'if loss else'load')/'runtime.sqlite3',clock=lambda:now[0]);repo=ExecutionRepository(journal);rev=repo.import_profile(historical_profile(profile_json));store=ExitRepository(journal);policy=DynamicExitPolicy(policy_id='tbufferatr_v2')if dynamic else ExitPolicy();pin=store.import_policy(policy)
 exe=SimpleNamespace(journal=journal,repository=repo,sessions=Sessions(journal),wake_jobs=lambda:None)
 runner=ExitRunner(exe);price=[ep];mon=[100.]
 class Reader:
  def quote_snapshot(self,c):return dict(bid=price[0],ask=price[0]*1.001,bid_size=10000,ask_size=10000,market_data_type=1,bid_received_mono=mon[0],ask_received_mono=mon[0],generation=(1,1))
  def release_quote(self,*a):pass
 reader=Reader()
 for i in range(3):
  ident='validation:'+str(i);leg=dict(quantity=sign*q,cash=-sign*q*ep,fees=1.,entry_notional=q*ep,lot_id=ident,con_id=lot['con_id'],ticker=lot['ticker'],sign=sign,scheduled_exit=(now[0]+timedelta(hours=8)).isoformat())
  owned=dict(lot,id=ident,group_id=ident,remaining_qty=q,scheduled_exit=leg['scheduled_exit'])
  execution=dict(source,id=ident,legs=[dict(id=ident,role='MAIN',side='BUY'if sign>0 else'SELL',traded_ticker=lot['ticker'])],group_state='OPEN',exit_policy_revision=pin)
  execution.pop('exit_requested_at',None);execution.pop('exit_reason',None)
  value=dict(position_id=ident,account=source['account'],profile_revision=rev,policy_revision=pin,first_fill_at=now[0].isoformat(),phase='TRACKING',legs=[leg],notional=q*ep,book_version='initial',updated_at=now[0].isoformat())
  with repo.transaction()as db:
   db.execute('insert into te_executions values(?,?,?,?)',(ident,source['account'],source['ticker'],encode(execution)))
   db.execute('insert into te_lots values(?,?,?,?)',(ident,source['account'],lot['con_id'],encode(owned)))
   for kind,state in [('entry','DONE'),('exit','READY')]:
    repo._put_job(db,dict(id=ident+':'+kind,execution_id=ident,leg_id=ident,role='MAIN',traded_ticker=lot['ticker'],account=source['account'],ticker=source['ticker'],leg=kind.upper(),state=state,due_at=leg['scheduled_exit'],generation=0,failures=0))
   _put(db,value,0)
  contract=dict(con_id=lot['con_id'],exchange='SMART',trading_hours='20261223:0400-20261223:2000',time_zone='US/Eastern')
  runner.contexts[ident+':'+ident]=(reader,contract);runner.seeded.add(ident)
 times=[];cpu=time.process_time();began=time.monotonic()
 try:
  for i in range(60):
   mon[0]=100+i*5;now[0]=datetime(2026,12,23,12,tzinfo=UTC)+timedelta(seconds=i*5)
   if loss and i>=2:price[0]=ep*(.90 if sign>0 else 1.10)
   start=time.perf_counter();await runner.tick(mono=mon[0]);times.append(time.perf_counter()-start)
  positions=store.positions();requests=sum(x['phase']=='EXIT_REQUESTED'for x in positions)
  if loss:assert requests==3 and all(x['exit_reason']=='DYNAMIC_LOSS'for x in positions)
  else:assert requests==0
  with repo.transaction(write=False)as db:
   events=db.execute("select count(*)from te_events where kind='exit_decision'").fetchone()[0]
   assert events==(3 if loss else 0)
  return dict(dynamic=dynamic,loss_path=loss,observations=60,positions=3,p95_ms=sorted(times)[56]*1000,p99_ms=max(times)*1000,cpu_seconds=time.process_time()-cpu,wall_seconds=time.monotonic()-began,requests=requests,exit_events=events,observed_symbol=source['ticker'],actual_main_quantity=q,actual_main_notional=q*ep)
 finally:await runner.close()
out=asyncio.run(scenario(False));new=asyncio.run(scenario(True));risk=asyncio.run(scenario(True,True));print(json.dumps(dict(legacy=out,dynamic=new,loss=risk,broker_calls=0,production_mutations=0)))
