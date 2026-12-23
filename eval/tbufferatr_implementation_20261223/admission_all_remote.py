"""Exercise deployed selection/policy pinning for every real config, in /tmp only."""
import json,sqlite3,tempfile
from pathlib import Path
from datetime import datetime,UTC,timedelta
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.schema import historical_profile
from doxagent.exit_strategy.repository import ExitRepository
d=sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=2);d.execute('PRAGMA query_only=ON')
cfg=[(k,json.loads(p))for k,p in d.execute("select key,payload from runtime_values where namespace='execution_config_active'")];d.close();out=[]
with tempfile.TemporaryDirectory(prefix='exit-admission-')as temp:
 repo=ExecutionRepository(RuntimeJournal(Path(temp)/'runtime.sqlite3'))
 profiles={}
 for ticker,a in cfg:
  p=historical_profile(a['execution_pin']['profile']);rev=profiles.get(p.profile_id)
  if rev is None:
   rev=repo.import_profile(p);profiles[p.profile_id]=rev;CapitalLedger(repo).allocate(p.expected_account_id,'20000','validation','isolated config validation')
  ident='validation:'+ticker
  repo.admit(dict(intent_id=ident,ticker=ticker,status='READY',expires_at=(datetime.now(UTC)+timedelta(hours=12)).isoformat(),trade=dict(decision='LONG'),execution_pin=dict(revision=rev,profile=p.model_dump(mode='json')),trading_config=a['configuration']))
  e=repo.require('executions',ident);policy=ExitRepository(repo.journal).policy(e['exit_policy_revision']);assert policy.policy_id=='tbufferatr_v2'
  out.append(dict(ticker=ticker,policy=policy.policy_id,revision=e['exit_policy_revision']))
print(json.dumps(dict(tickers=len(out),all_target=True,orders_sent=0,production_writes=0,results=out)))
