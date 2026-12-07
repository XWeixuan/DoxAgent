import json,sqlite3,threading,time
from datetime import datetime,UTC
from pathlib import Path
from doxagent.trade_execution.schema import ExecutionProfile
from doxagent.trade_execution.ibkr_session import IbkrSession
from doxagent.trade_execution.sessions import Sessions
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
with sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True) as db:
 revision=json.loads(db.execute("SELECT payload FROM runtime_values WHERE namespace='execution_account_profiles' AND key='LIVE'").fetchone()[0])
 profile=ExecutionProfile.model_validate_json(db.execute('SELECT payload FROM te_profiles WHERE revision=?',(revision,)).fetchone()[0])
profile=profile.model_copy(update={'client_id':9111,'strategy':profile.strategy.model_copy(update={'request_timeout_seconds':8})})
session=IbkrSession(profile,write_guard=lambda:None)
report={'at':datetime.now(UTC).isoformat(),'orders_sent':0,'client_id':9111,'checks':{}}
try:
 session.connect();report['server_version']=session.app.serverVersion()
 original=session.app.placeOrder
 def preview_only(order_id,contract,order):
  if not order.whatIf:raise PermissionError('Online acceptance permits WhatIf only')
  return original(order_id,contract,order)
 session.app.placeOrder=preview_only
 current=Sessions(RuntimeJournal('/data/runtime/runtime.sqlite3',initialize=False)).venue(datetime.now(UTC))
 report['venue']=current
 for ticker in ['MU','SQQQ']:
  contract=session.contract(ticker,current)
  try:
   quote=session.quote(contract,'BUY');report['checks'][ticker+'_quote']={'status':'PASS','bid':quote.get('bid'),'ask':quote.get('ask'),'market_data_type':quote.get('market_data_type')}
  except Exception as exc:report['checks'][ticker+'_quote']={'status':'UNAVAILABLE','error':str(exc)[:240]}
 smart=session.contract('MU','SMART')
 try:
  bars=session.planning_bars(smart);report['checks']['historical_bars']={'status':'PASS','rows':len(bars)}
 except Exception as exc:report['checks']['historical_bars']={'status':'UNAVAILABLE','error':str(exc)[:240]}
 providers=[];ready=threading.Event()
 session.app.newsProviders=lambda rows:(providers.extend(rows),ready.set())
 session.app.reqNewsProviders();ready.wait(8)
 codes=[p.code for p in providers];report['checks']['news_providers']={'status':'PASS' if ready.is_set() else 'TIMEOUT','codes':codes}
 if codes:
  request=session._request()
  session.app.historicalNews=lambda req,stamp,provider,article,headline:session.requests[req]['rows'].append({'time':stamp,'provider':provider})
  session.app.historicalNewsEnd=lambda req,more:session.requests[req]['event'].set()
  try:
   session.app.reqHistoricalNews(request,smart['con_id'],'+'.join(codes[:2]),'','',5,[])
   rows=session._wait(request);report['checks']['historical_news']={'status':'PASS','rows':len(rows)}
  except Exception as exc:report['checks']['historical_news']={'status':'UNAVAILABLE','error':str(exc)[:240]}
  finally:session.requests.pop(request,None)
 quote=report['checks']['MU_quote']
 if quote['status']=='PASS':
  contract=session.contract('MU',current)
  try:
   result=session.what_if(contract,session.next_id+100,price=float(quote['ask']),quantity=1,session='EARLY' if current=='EARLY' else 'EXTENDED')
   report['checks']['what_if']={'status':'PASS','result':result}
  except Exception as exc:report['checks']['what_if']={'status':'UNAVAILABLE','error':str(exc)[:300]}
except Exception as exc:report['connection_error']=str(exc)[:400]
finally:session.close()
Path('/tmp/ibkr235-online-acceptance.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
