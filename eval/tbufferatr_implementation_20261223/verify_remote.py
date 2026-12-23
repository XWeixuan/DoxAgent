"""Read-only rollout/coverage health; no synthetic orders in production."""
import json,sqlite3,hashlib
from datetime import datetime,UTC
from pathlib import Path
d=sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=2);d.execute('PRAGMA query_only=ON');d.execute('BEGIN')
def values(ns):return {k:json.loads(p)for k,p in d.execute('select key,payload from runtime_values where namespace=?',(ns,))}
desired=values('execution_config_desired');active=values('execution_config_active');configs=[]
for ticker,p in d.execute('select ticker,payload from v2_ticker_control order by ticker'):
 a=active[ticker];z=desired[ticker];c=json.loads(p)
 configs.append(dict(ticker=ticker,status=c['status'],new_intent_allowed=c.get('new_intent_allowed'),desired_strategy=z['configuration'].get('exit_strategy'),active_strategy=a['configuration'].get('exit_strategy'),desired_revision=z['revision'],active_revision=a['ticker_revision'],environment=a['configuration']['environment']))
out=dict(at=datetime.now(UTC).isoformat(),configs=configs,fully_applied=all(x['desired_strategy']==x['active_strategy']=='TBUFFERATR_V2'and x['desired_revision']==x['active_revision']for x in configs),workers={k:v for k,v in values('v2_workers').items()if k in {'executor','exit_strategy'}},scheduler=values('execution_scheduler'),config_errors=values('execution_config_errors'),open_groups=[{k:v for k,v in json.loads(p).items()if k in ['id','ticker','group_state','exit_policy_revision','leg_quantities','created_at','exit_reason']}for p, in d.execute("select payload from te_executions where json_extract(payload,'$.group_state')!='CLOSED'")],unsettled=d.execute("select count(*)from te_attempts where state not in ('SETTLED','NOT_SENT')").fetchone()[0],policy_ids=[json.loads(p)['policy_id']for p, in d.execute('select payload from ts_policies')])
from doxagent.exit_strategy.schema import DynamicExitPolicy
from doxagent.exit_strategy.repository import ExitRepository
from doxagent.persistent_runtime_v2.journal import digest
p=DynamicExitPolicy(policy_id='tbufferatr_v2');out['target_policy_revision']='xp_'+digest(p.model_dump(mode='json'))[:24]
d.close();print(json.dumps(out,ensure_ascii=False))
