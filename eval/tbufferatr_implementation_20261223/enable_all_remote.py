"""Authorized one-time, atomic desired-config update. No orders or lot migration."""
import json,sqlite3
from datetime import datetime,UTC
from doxagent.persistent_runtime_v2.journal import RuntimeJournal,encode
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.configuration import ExecutionConfiguration,account_pin
from doxagent.trade_execution.planning import TradingConfig
from doxagent.trade_execution.schema import historical_profile
from doxagent.trade_execution.capital import get,put

j=RuntimeJournal('/data/runtime/runtime.sqlite3',initialize=False);repo=ExecutionRepository(j,initialize=False)
with repo.transaction(write=False)as db:
 tickers=[r[0]for r in db.execute('select ticker from v2_ticker_control order by ticker')]
 before={s:get(db,'execution_config_desired',s)for s in tickers}
 controls={s:get(db,'execution_config_active',s)for s in tickers}
assert tickers and all(before.values())and all(controls.values())
after={}
with repo.transaction()as db:
 assert tickers==[r[0]for r in db.execute('select ticker from v2_ticker_control order by ticker')]
 for s in tickers:
  assert get(db,'execution_config_desired',s)==before[s],s+' configuration changed; nothing applied'
 for s in tickers:
  prior=before[s];cfg=TradingConfig.model_validate(dict(prior['configuration'],exit_strategy='TBUFFERATR_V2',trailing_profit_enabled=True))
  pin=account_pin(db,cfg.environment);assert pin is not None
  cfg.validate_account(historical_profile(pin['profile']).account_type)
  value=dict(revision=prior['revision']+1,configuration=cfg.model_dump(mode='json'),actor='codex-user-approved-tbufferatr-v2-20261223',saved_at=j.clock().isoformat())
  put(db,'execution_config_desired',s,value);after[s]=value
print(json.dumps(dict(at=datetime.now(UTC).isoformat(),target='TBUFFERATR_V2',tickers=tickers,before=before,after=after,scope='new_executions_only',no_orders=True),ensure_ascii=False))
