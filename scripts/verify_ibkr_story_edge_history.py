"""Observed paging-edition conflicts and cross-minute non-PR table acceptance."""
import argparse,json,tempfile
from pathlib import Path
from replay_ibkr_wire_history import Replay
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.wire_stories import WireStories,WireBatch
from doxagent.message_bus_v2.ibkr_identity import native_content

EDGES=[
 ('Forward',['200de57d','200de57e','200de57f','200de580'],['200de59c','200de59e','200de5a2','200de5a5']),
 ('ZenaTech',['2014fea8','2014feaa'],['2014fef6','2014fef7']),
 ('Mango',['20125fef','20125ff1'],['20126018','2012601a'])]
CFA=['201239a1','201239be','201239db','20123a05','20123a2c']

def main():
 p=argparse.ArgumentParser();p.add_argument('inputs',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
 history=json.loads(a.inputs.read_text(encoding='utf-8-sig'));history.sort(key=lambda v:v['capture_committed_at']);checks=[]
 def core(v):return v['input']['raw_payload'].get('articleId','').split('$')[-1]
 def material(ids):
  values=[next(v for v in history if core(v)==key) for key in ids]
  return values,'\n\n'.join(native_content(v['input']['raw_payload']).body for v in values)
 def replay(records,bulk=False):
  with tempfile.TemporaryDirectory(prefix='edge-',dir=a.output.parent) as temporary:
   repo=Replay(Path(temporary)/'bus.sqlite3');store=WireStories(repo);outputs={}
   groups=[records] if bulk else [[v] for v in records]
   for group in groups:
    src=repo.get_source(group[0]['source_id'])
    rows=store.prepare(src,[(src.source_id,'REPLAY',0)],[RawMessageInput.model_validate(v['input']) for v in group],
       observed_at=max(v['capture_committed_at'] for v in group),unit='original-edition-history')
    repo.db.execute('BEGIN IMMEDIATE')
    if isinstance(rows,WireBatch):rows.commit(repo.db)
    repo.db.commit()
    for _,_,msg in rows:
     w=msg.metadata['wire_material']
     if w['complete'] and msg.raw_payload.get('wire_parts'):outputs[w['digest']]=msg.body
   repo.db.close();return outputs
 for family,first,later in EDGES:
  records=[v for v in history if core(v) in set(first+later)];_,expected=material(first)
  out=replay(records);assert len(out)==1 and set(out.values())=={expected},(family,'mixed online edition')
  checks.append(dict(family=family,mode='original capture order',versions=1,body_chars=len(expected),passed=True))
  out=replay(records,True);assert not out,(family,'known conflicting editions must not mix')
  checks.append(dict(family=family,mode='all competing editions already visible',versions=0,passed=True))
 records,expected=material(CFA)
 for label,values in [('original',sorted(records,key=lambda v:v['capture_committed_at'])),('reverse',list(reversed(records)))]:
  out=replay(values);assert len(out)==1 and set(out.values())=={expected}
  checks.append(dict(family='CFA Technology',mode=label,versions=1,parts=5,body_chars=len(expected),passed=True))
 for missing in range(5):
  assert not replay([v for i,v in enumerate(records) if i!=missing])
  checks.append(dict(family='CFA Technology',mode='missing part '+str(missing+1),versions=0,passed=True))
 a.output.write_text(json.dumps(dict(count=len(checks),checks=checks,
   boundary='Online acceptance uses evidence available on arrival. A coherent edition may publish before a later conflicting edition; known ambiguous editions never form a new mixed material. No universal waiting window.'),indent=2),encoding='utf8')
 print(json.dumps(dict(passed=len(checks))))
if __name__=='__main__':main()
