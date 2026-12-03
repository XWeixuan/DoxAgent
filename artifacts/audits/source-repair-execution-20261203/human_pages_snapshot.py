import asyncio,json,httpx
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.governance_repository import GovernanceRepository
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
from doxagent.site_strategy.schema import utc_now
async def main():
 s=DoxAgentSettings();r=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True);g=GovernanceRepository(r)
 sv=ChromeSupervisorClient(s.site_access_chrome_supervisor_socket,owner_id='human-preservation-snapshot');out=[]
 for identity in ['ft-1','bloomberg-latest-lab-1']:
  records=[(x.session_id,x.state,x.target_id,x.browser_instance_id) for x in g.list_sessions() if x.identity_id==identity]
  task=g.current_challenge(identity)
  if task:records.append((task.task_id,task.state,task.original_target_id,task.browser_instance_id))
  status=await sv.status(identity);targets=set()
  if status.get('running'):
   async with httpx.AsyncClient(trust_env=False,timeout=3) as client:
    response=await client.get(str(status['cdp_http_url']).rstrip('/')+'/json/list');response.raise_for_status();targets={v.get('id') for v in response.json()}
  out.append({'identity':identity,'running':status.get('running'),'instance':status.get('instance_id'),'pages':[{'owner':owner,'state':state,'target':target,'expected_instance':instance,'present':status.get('instance_id')==instance and target in targets} for owner,state,target,instance in records]})
 print(json.dumps({'at':utc_now().isoformat(),'identities':out}))
asyncio.run(main())
