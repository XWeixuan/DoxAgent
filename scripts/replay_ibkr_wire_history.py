"""Replay retained immutable acquisition batches in original commit order, offline.

Exercises production WireStories prepare/Native/CAS/commit and native validation.
The downstream recorder is deliberately not a model or a trading runtime.
"""
import argparse,json,sqlite3,time,statistics
from pathlib import Path
from types import SimpleNamespace
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.wire_stories import WireStories,WireBatch,supported,fragment
from doxagent.content_enrichment.native import native_article
from doxagent.v2_read.native_content import NativeContent
from doxagent.v2_read.artifact_registry import migrate

class Replay:
    def __init__(self,path):
        self.path=path;self.content=NativeContent(path);self.db=sqlite3.connect(path,isolation_level=None)
        self.db.row_factory=self.content.row;self.db.execute('PRAGMA journal_mode=WAL');migrate(self.db)
        WireStories.migrate(self.db);self.bus=self;self.sources={}
    def _connect(self):
        from contextlib import nullcontext
        return nullcontext(self.db)
    def get_source(self,sid):return self.sources.setdefault(sid,SimpleNamespace(source_id=sid,delivery_mode='production'))
    def _prepare_input(self,source,targets,messages,**kwargs):return [(source.source_id,targets,m) for m in messages]

def main():
    p=argparse.ArgumentParser();p.add_argument('inputs',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--database',type=Path,required=True);args=p.parse_args()
    assert not args.database.exists(),'Use a fresh isolated replay database'
    args.database.parent.mkdir(parents=True,exist_ok=True)
    repo=Replay(args.database);store=WireStories(repo)
    observations=json.loads(args.inputs.read_text(encoding='utf-8-sig'))
    observations.sort(key=lambda v:(v['capture_committed_at'],v['capture_id']))
    seen=set();published={};events=[];latencies=[];partial=[];supported_count=0;parser_ms=[];assembled_ms=[];single_ms=[]
    for item in observations:
        assert item['capture_id'] and item['capture_committed_at']
        msg=RawMessageInput.model_validate(item['input'])
        if not supported(msg):continue
        supported_count+=1
        tick=time.perf_counter();_,frag=fragment(msg);parser_ms.append((time.perf_counter()-tick)*1000)
        source=repo.get_source(item['source_id']);started=time.perf_counter()
        prepared=store.prepare(source,[(source.source_id+':replay','REPLAY',0)],[msg],
            observed_at=item['capture_committed_at'],unit='historical-capture')
        repo.db.execute('BEGIN IMMEDIATE')
        try:
            if isinstance(prepared,WireBatch):prepared.commit(repo.db)
            repo.db.commit()
        except Exception:repo.db.rollback();raise
        latencies.append((time.perf_counter()-started)*1000)
        if not frag['is_part'] and frag['marker']!='MORE':single_ms.append(latencies[-1])
        seen.add(item['capture_id'])
        for sid,targets,message in prepared:
            material=message.metadata.get('wire_material',{});identity=material.get('identity')
            if not identity or not material.get('complete'):continue
            digest=material['digest'];key=(identity,digest)
            if key in published:continue
            if message.raw_payload.get('wire_parts') and native_article(message) is None:
                partial.append(identity)
            published[key]=message
            if message.raw_payload.get('wire_parts'):assembled_ms.append(latencies[-1])
            events.append(dict(identity=identity,digest=digest,title=message.title,
                at=item['capture_committed_at'],trigger_capture=item['capture_id'],
                source=sid,chars=len(message.body or ''),parts=len(message.raw_payload.get('wire_parts') or []),
                member_ids=[p['articleId'] for p in message.raw_payload.get('wire_parts') or []],
                ICANS='ICANS' in (message.body or '')))
    selected=[]
    for term,n in [('Cullinan Therapeutics Showcases',3),('BioAge Reports Positive Topline',2),
                   ('Micron Technology, Inc. Reports',3),('Hims Expands Erectile',2),
                   ("FDA approves Novo's",3),('Merck and Moderna Receive',9)]:
        hits=[e for e in events if term in e['title'] and e['parts']==n]
        assert hits,(term,'missing complete online material')
        if 'Cullinan' in term:assert all(e['ICANS'] for e in hits)
        selected.append(dict(family=term,expected_parts=n,events=hits))
    assert not partial
    def distribution(values):
        return dict(n=len(values),p50=statistics.median(values),p95=sorted(values)[int(.95*len(values))],max=max(values))
    out=dict(captures=len(observations),supported_captures=supported_count,unique_capture_ids=len(seen),
        complete_material_versions=len(events),assembled_material_versions=sum(e['parts']>0 for e in events),
        partial_releases=partial,latency_ms=dict(p50=statistics.median(latencies),p95=sorted(latencies)[int(.95*len(latencies))],max=max(latencies)),
        parser_ms=distribution(parser_ms),assembled_commit_ms=distribution(assembled_ms),single_commit_ms=distribution(single_ms),
        selected_real_cases=selected,events=events,method='original capture_committed_at; production prepare/native/CAS; no model/broker')
    args.output.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps({k:v for k,v in out.items() if k not in ['events','selected_real_cases']},ensure_ascii=False))

if __name__=='__main__':main()
