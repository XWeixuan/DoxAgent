"""Six real bodies through isolated Bus -> Stream -> Runtime frozen input.

Local direct ticker bindings isolate transport/body correctness from relevance
and model quality. Original SDK bodies, publication/capture times are retained.
No model request, production write, trade intent or broker call.
"""
import argparse,asyncio,json,tempfile
from contextlib import nullcontext
from pathlib import Path
from replay_ibkr_wire_history import RawMessageInput
from verify_ibkr_story_gold import GOLD
from tests.test_content_enrichment_hub import _setup
from tests.test_cross_source_live_dedup import Extractor,drain
from doxagent.message_bus_v2.live import LiveQueue
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
from doxagent.persistent_runtime_v2.message_content import prepare_message_inputs
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.coordinator import RuntimeCoordinator
from doxagent.persistent_runtime_v2.message_pin import message_content

async def run(args):
 history=json.loads(args.inputs.read_text(encoding='utf-8-sig'));history.sort(key=lambda v:v['capture_committed_at'])
 results=[]
 for ticker,chars,ids in GOLD:
  # Keep the isolated databases as auditable evidence. Windows SQLite readers
  # may retain a handle until GC; cleanup is not part of this acceptance probe.
  with nullcontext(tempfile.mkdtemp(prefix='case-flow-',dir=args.output.parent)) as temporary:
   root=Path(temporary);repo,bus,_,_=_setup(root);bus.live_queue=LiveQueue(bus)
   source=bus.require_source('ibkr_news');pipeline=(repo,bus,Extractor())
   target={'Novo':'HIMS','Merck-Moderna':'TEM'}.get(ticker,ticker)
   binding=bus.configure_binding(ticker=target,source_id=source.source_id,
       source_parameters={},actor=UpdateActor.SYSTEM)
   members=[next(v for v in history if v['input']['raw_payload'].get('articleId')==identity) for identity in ids]
   for item in sorted(members,key=lambda v:v['capture_committed_at']):
    batch=bus.live_queue.repository.prepare_input(source,[(binding.binding_id,binding.ticker,0)],
       [RawMessageInput.model_validate(item['input'])],observed_at=item['capture_committed_at'],unit='frozen-case-fixture')
    bus.live_queue.repository.accept(batch,capture_id=item['capture_id'])
   await drain(pipeline)
   stream=repo.read_stream(binding.ticker,after_offset=0,limit=20)
   assert len(stream)==1,(ticker,len(stream))
   source_message=SourceMessageEnvelope.from_stream_item(stream[0])
   frozen=prepare_message_inputs(dict(mode='REALTIME',source=source_message.model_dump(mode='json')),path=repo.path)
   body=frozen['source']['snapshot']['body'];assert len(body)==chars,(ticker,len(body),chars)
   # Both W3 LIGHTWEIGHT and FULL payloads use this production projection.
   assert message_content(frozen['source'])['body']==body
   if ticker=='CGEM':assert 'ICANS' in body
   journal=RuntimeJournal(root/'runtime.sqlite3');coordinator=RuntimeCoordinator(None,journal)
   coordinator.mode=lambda *_:('OPEN',None)
   try:
    coordinator.accept_stream(stream[0]);coordinator.accept_stream(stream[0])
    assert len(journal.tasks(kind='CASE'))==1
   finally:coordinator.close()
   results.append(dict(family=ticker,ticker=binding.ticker,body_chars=len(body),stream_items=1,case_tasks=1,
       content_frozen=frozen['message_content_frozen'],w3_message_body_exact=True,
       ICANS='ICANS' in body,extractor_calls=len(pipeline[2].calls)))
   await bus.storage.close();repo.close()
 args.output.write_text(json.dumps(dict(results=results,method=__doc__),ensure_ascii=False,indent=2),encoding='utf8')
 print(json.dumps(dict(passed=len(results))))
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('inputs',type=Path);p.add_argument('--output',type=Path,required=True)
 asyncio.run(run(p.parse_args()))
