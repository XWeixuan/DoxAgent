"""Idempotent, audited exact-host correction; preserve the current production IR catalog."""
import json,sys
from pathlib import Path
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.settings import DoxAgentSettings

def apply(bus):
 with bus.repository.atomic_intake():
  source=bus.require_source('corporate_ir_press_releases');params=dict(source.default_parameters);entries=[dict(v)for v in params['endpoints']];row=next(v for v in entries if v['endpoint_id']=='asts.custom');host='investors.ast-science.com'
  if host in row['allowed_article_hosts']:return {'changed':False,'version':source.version}
  assert row['owner_ticker']=='ASTS'and row['entry_url']=='https://feeds.issuerdirect.com/data/custom_pr_feed.json'
  row['allowed_article_hosts']=[*row['allowed_article_hosts'],host];params['endpoints']=entries
  updated=bus.update_source(source.source_id,{'default_parameters':params},actor=UpdateActor.USER,reason='Repair verified ASTS official custom-feed article host; preserve polling and all other IR entries')
  assert len(updated.default_parameters['endpoints'])==len(source.default_parameters['endpoints'])
  return {'changed':True,'before_version':source.version,'version':updated.version,'endpoint':'asts.custom','host':host}
if __name__=='__main__':
 repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False);bus=MessageBusV2Service(repo)
 try:
  before=bus.require_source('corporate_ir_press_releases');Path(sys.argv[1]).write_text(before.model_dump_json());Path(sys.argv[1]).chmod(0o600);print(json.dumps(apply(bus)))
 finally:repo.close()
