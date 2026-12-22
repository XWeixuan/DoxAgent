"""Frozen pre-development six-family gold checks and fault/order mutations."""
import argparse,json,random,tempfile
from pathlib import Path
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.wire_stories import WireStories,WireBatch
from replay_ibkr_wire_history import Replay

# The body lengths and critical CGEM safety fact are from the previous signed-off
# investigation, not inferred from the candidate's success/failure.
GOLD=[
 ('CGEM',25496,['DJ-N$2014cb8d','DJ-N$2014cb8f','DJ-N$2014cb90']),
 ('BIOA',12645,['DJ-N$2014cbb3','DJ-GM$2014cbb4']),
 ('MU',18571,['DJ-RTA$200dcb79','DJ-RTA$200dcb7f','DJ-RTG$200dcb88']),
 ('HIMS',12345,['DJ-N$200f5a3a','DJ-GM$200f5a3f']),
 ('Novo',19329,['DJ-N$200e0f74','DJ-N$200e0f75','DJ-GM$200e0f76']),
 ('Merck-Moderna',86125,['DJ-N$2014c7a8','DJ-N$2014c7a9','DJ-N$2014c7ab','DJ-N$2014c7ae',
   'DJ-N$2014c7b2','DJ-N$2014c7b5','DJ-N$2014c7b7','DJ-N$2014c7b8','DJ-GM$2014c7b9'])]

def main():
 p=argparse.ArgumentParser();p.add_argument('inputs',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
 history=json.loads(a.inputs.read_text(encoding='utf-8-sig'));history.sort(key=lambda v:v['capture_committed_at'])
 checks=[]
 for family,chars,ids in GOLD:
  members=[next(v for v in history if v['input']['raw_payload'].get('articleId')==identity) for identity in ids]
  orders=[list(range(len(ids))),list(reversed(range(len(ids))))]
  shuffled=list(range(len(ids)));random.Random(23).shuffle(shuffled);orders.append(shuffled)
  variants=[('order'+str(i),order,True) for i,order in enumerate(orders)]
  variants += [('missing'+str(i),[n for n in range(len(ids)) if n!=i],False) for i in range(len(ids))]
  variants += [('duplicate',orders[0]+orders[0],True)]
  for name,order,expected in variants:
   with tempfile.TemporaryDirectory(prefix='gold-',dir=a.output.parent) as temporary:
    repo=Replay(Path(temporary)/'bus.sqlite3');store=WireStories(repo);versions={}
    for tick,index in enumerate(order):
     item=members[index];msg=RawMessageInput.model_validate(item['input']);source=repo.get_source(item['source_id'])
     rows=store.prepare(source,[(source.source_id,'REPLAY',0)],[msg],
        observed_at=f'2026-12-23T03:00:{tick:02d}+00:00',unit='gold')
     repo.db.execute('BEGIN IMMEDIATE')
     if isinstance(rows,WireBatch):rows.commit(repo.db)
     repo.db.commit()
     for sid,targets,m in rows:
      w=m.metadata['wire_material']
      if w['complete'] and m.raw_payload.get('wire_parts'):versions[w['digest']]=m
    assert bool(versions)==expected,(family,name,len(versions))
    if expected:
     assert len(versions)==1,(family,name,'duplicate material')
     msg=next(iter(versions.values()));assert len(msg.body)==chars,(family,name,len(msg.body),chars)
     assert len(msg.raw_payload['wire_parts'])==len(ids)
     if family=='CGEM':assert 'ICANS' in msg.body
    checks.append(dict(family=family,variant=name,expected_complete=expected,versions=len(versions),passed=True))
    repo.db.close()
 a.output.write_text(json.dumps(dict(checks=checks,count=len(checks),gold=GOLD),ensure_ascii=False,indent=2),encoding='utf8')
 print(json.dumps(dict(passed=len(checks))))
if __name__=='__main__':main()
