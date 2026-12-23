"""Targeted, paired frozen-entry comparison. Never modifies earlier research."""
import sys,json,collections,math,importlib.util
from pathlib import Path
OUT=Path(__file__).resolve().parent;OLD=OUT.parent/'event_exit_oos_20261222'
sys.path.insert(0,str(OLD))
import common as c
from calculate import Execution,prefix_end
from doxagent.exit_strategy.dynamic import DynamicState,observe
from doxagent.exit_strategy.schema import DynamicExitPolicy
def dump(n,x):(OUT/n).write_text(json.dumps(x,indent=2),encoding='utf-8')
class Adapter:
 def __init__(self,v,N):self.state=DynamicState();self.policy=DynamicExitPolicy(policy_id=v);self.N=N;self.signal=None;self.diag={}
 def step(self,t,r,atr,age,vol,valid,**kw):
  if observe(self.state,self.policy,utc=t,mono=t,pnl=kw.get('pnl'),notional=self.N,atr=kw.get('atr_dollar'),valid=valid,regular_minutes=age,generation=1):
   self.signal=t;self.diag=dict(reason=self.state.reason)
def run():
 (OUT/'history').mkdir(exist_ok=True);c.ROOT=OUT;tape=c.Tape();c.ROOT=OLD
 tickers={'TARA','ABSI','BHVN','LAES','TQQQ','SOXL'}
 names={x['file']for x in map(json.loads,(OLD/'history-index.jsonl').read_text().splitlines())if x['query']['ticker']in tickers}
 for n in sorted(names):tape.add(c.read(OLD/'history'/n),n)
 for p in (OUT/'history').glob('*.json'):tape.add(c.read(p),p.name)
 entries=[x for x in c.read(OLD/'entries-progress.json')if x['ticker']in tickers-{'TQQQ','SOXL'}and x['status']=='ADMITTED']
 cached={(x['event'],x['seed']):x for x in c.read(OLD/'replayed-signals.json')}
 rows=[];exe=Execution(tape);parity=[]
 for en in entries:
  cr=c.CausalReplay(en,tape);cr.states={v:Adapter(v,cr.N)for v in ['tbufferatr_v1','tbufferatr_v2']};end=prefix_end(tape,en['ticker'],en['entry_at']//5*5,en['cap_at']);cr.advance(end)
  previous=cached[(en['event'],en['seed'])]['signals']['TbufferATR']['at'];parity.append(dict(event=en['event'],seed=en['seed'],same=cr.states['tbufferatr_v1'].signal==previous))
  for v,st in cr.states.items():
   at=st.signal or en['cap_at'];complete_signal=st.signal is not None or end>=en['cap_at'];ex=exe.exit(en['ticker'],at,cr.sign,en['quantity'])if complete_signal else None;hx=exe.exit(en['hedge'],ex['time'],-cr.sign,en['hedge_quantity'])if ex and en['hedge_quantity']else None
   net=None
   if ex and(hx or not en['hedge_quantity']):
    net=cr.sign*en['quantity']*(ex['price']-en['entry_price'])-c.fee(en['quantity'],en['entry_price'])-c.fee(en['quantity'],ex['price'])
    if hx:net+=-cr.sign*en['hedge_quantity']*(hx['price']-en['hedge_price'])-c.fee(en['hedge_quantity'],en['hedge_price'])-c.fee(en['hedge_quantity'],hx['price'])
   rows.append(dict(event=en['event'],ticker=en['ticker'],seed=en['seed'],version=v,signal=at,reason=st.diag.get('reason','FIXED_1530'),main_exit=ex,hedge_exit=hx,net=net,signal_complete=complete_signal))
 dump('paired.json',rows);dump('parity.json',parity);dump('missing.json',list(exe.missing.values()));print('entries',len(entries),'parity',sum(x['same']for x in parity),'/',len(parity),'missing',len(exe.missing),flush=True)
if __name__=='__main__':run()
