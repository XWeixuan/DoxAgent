"""A small predeclared mechanism check, not a parameter search or real P&L."""
import json
from pathlib import Path
from doxagent.exit_strategy.dynamic import DynamicState,observe
from doxagent.exit_strategy.schema import DynamicExitPolicy
out=[]
paths={
 'single_35pct_shock_then_recovery':[(0,True)]*12+[(-350,True)]+[(100,True)]*20,
 'six_loss_votes_then_recovery':[(0,True)]*12+[(-120,True)]*6+[(20,True)]*20,
 'alternating_unknown_eight_loss_votes_then_recovery':[(0,True)]*12+[(-120,i not in {2,5,8})for i in range(12)]+[(80,True)]*20,
 'sustained_directional_loss':[(0,True)]*12+[(-120,i%4!=2)for i in range(30)],
 'evidence_expires_before_second_dip':[(0,True)]*12+[(-120,True)]*5+[(0,False)]*15+[(-120,True)]*3+[(50,True)]*20,
}
for name,path in paths.items():
 for version in ['v1','v2']:
  s=DynamicState();trigger=None
  for i,(pnl,valid)in enumerate(path):
   if observe(s,DynamicExitPolicy(policy_id='tbufferatr_'+version),utc=10000+i*5,mono=i*5,pnl=pnl,notional=1000,atr=None,valid=valid,generation=1):trigger=i*5;break
  if name in {'single_35pct_shock_then_recovery','six_loss_votes_then_recovery','evidence_expires_before_second_dip'}:assert trigger is None
  out.append(dict(path=name,version=version,signal_seconds=trigger,reason=s.reason))
Path(__file__).with_name('stress-results.json').write_text(json.dumps(out,indent=2),encoding='utf-8');print(out)
