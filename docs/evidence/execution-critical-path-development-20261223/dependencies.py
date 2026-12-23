"""Controlled whole-order dependency A/B; injected waits are not production causes."""
import asyncio, json, pathlib, tempfile, threading, time
from datetime import UTC, datetime
import pytest
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_groups_capital import open_trade
from tests.test_trade_quote_recovery import socket_session, reader_for, publish
from doxagent.trade_execution.planning import TradingConfig

results = []
for quote_delay, preview_delay in [(.05, 0), (.5, .3)]:
 for trial in range(10):
  clock,repo,rev,ex,broker = setup_shared(pathlib.Path(tempfile.mkdtemp(prefix='dep-')))
  clock.value = datetime(2026,12,16,12,tzinfo=UTC)
  patch=pytest.MonkeyPatch();gen=socket_session.__wrapped__(patch)
  session,apps,_,requests,cancels,_=next(gen)
  reader=reader_for(session);reader.contracts={}
  ex.data_readers['shared']=reader;ex.market_data=lambda *args:reader
  session.connect();app=apps[-1]
  contract=broker.contract;rule=broker.market_rules;preview=broker.what_if;send=broker.submit
  calls={};cached={};rule_cache={};timers=[];stamps={}
  def qualify(symbol,venue):
   if (symbol,venue) not in cached:
    calls[symbol]=calls.get(symbol,0)+1
    time.sleep(.15 if symbol=='BE' else .01)
    cached[symbol,venue]=contract(symbol,venue)
   return cached[symbol,venue]
  broker.contract=qualify
  def reader_qualify(symbol,venue):
   time.sleep(.18 if symbol=='BE' else .01)
   return contract(symbol,venue)
  session._qualify=reader_qualify
  def rules(c):
   if c['con_id'] not in rule_cache:
    time.sleep(.12 if c['symbol']=='MU' else .04)
    rule_cache[c['con_id']]=rule(c)
   return rule_cache[c['con_id']]
  broker.market_rules=rules
  subscribe=app.reqMktData
  def request(req,c,*args):
   subscribe(req,c,*args)
   timer=threading.Timer(quote_delay if c.symbol=='MU' else 0,lambda:publish(app,req))
   timer.start();timers.append(timer)
  app.reqMktData=request
  def what_if(*args,**kwargs):
   time.sleep(preview_delay)
   return preview(*args,**kwargs)
  broker.what_if=what_if
  def submitted(a):
   stamps['submit']=time.perf_counter()
   return send(a)
  broker.submit=submitted
  gate=ex._entry_book_gate
  async def observed_gate(*args):
   stamps.setdefault('gate',time.perf_counter())
   return await gate(*args)
  ex._entry_book_gate=observed_gate
  try:
   open_trade(repo,rev,'MU','dep',TradingConfig(hedge_enabled=True,margin_index_etf='BE'))
   started=time.perf_counter()
   async def run():
    while not broker.sent and time.perf_counter()-started<3:
     await ex.step('dep:entry')
     if not broker.sent:
      clock.advance(.01);await asyncio.sleep(.01)
   asyncio.run(run())
   assert len(broker.sent)==1,repo.require('jobs','dep:entry')
   results.append(dict(quote_delay_ms=quote_delay*1000,what_if_delay_ms=preview_delay*1000,
    admit_to_submit_ms=(stamps['submit']-started)*1000,
    gate_enter_ms=(stamps['gate']-started)*1000,writer_requests=calls,subscriptions=len(requests)))
  finally:
   for timer in timers:timer.join()
   ex.close();gen.close();patch.undo()
print(json.dumps(results))
