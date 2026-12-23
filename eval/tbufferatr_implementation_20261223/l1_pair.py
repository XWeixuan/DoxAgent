import sys,json
from pathlib import Path
R=Path(__file__).resolve().parent;B=R.parent/'bioa_cgem_exit_review_20261222'
sys.path.insert(0,str(B))
from common import *
from calculate import Execution
from doxagent.exit_strategy.dynamic import DynamicState,observe
from doxagent.exit_strategy.schema import DynamicExitPolicy
t=Tape()
for p in (R/'history').glob('*.json'):t.add(read(p),p.name)
exe=Execution(t);out=[]
for en in read(B/'entry-audit.json')['entries']:
 trace=read(B/('trace-'+en['event']+'-L1.json'))
 for version in ['tbufferatr_v1','tbufferatr_v2']:
  state=DynamicState();at=None
  for x in trace:
   if observe(state,DynamicExitPolicy(policy_id=version),utc=x['at'],mono=x['at'],pnl=x['net_return'],notional=1,atr=x['atr_return'],valid=x['valid'],generation=1):at=x['at'];break
  ex=exe.exit(en['ticker'],at,1,en['quantity']);hx=exe.exit(en['hedge'],ex['time'],-1,en['hedge_quantity'])if ex else None
  net=None
  if ex and hx:net=en['quantity']*(ex['price']-en['entry_price'])+en['hedge_quantity']*(en['hedge_price']-hx['price'])-fee(en['quantity'],en['entry_price'])-fee(en['quantity'],ex['price'])-fee(en['hedge_quantity'],en['hedge_price'])-fee(en['hedge_quantity'],hx['price'])
  out.append(dict(event=en['event'],version=version,signal=at,reason=state.reason,main=ex,hedge=hx,net=net))
(R/'l1-paired.json').write_text(json.dumps(out,indent=2),encoding='utf-8');print([(x['event'],x['version'],iso(x['signal']),x['net'])for x in out]);print('missing',exe.missing)
