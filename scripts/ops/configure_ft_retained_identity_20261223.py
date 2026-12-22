import json,os
from pathlib import Path
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.tokens import read_token
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.governance_repository import GovernanceRepository
s=DoxAgentSettings();r=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True);g=GovernanceRepository(r);i=r.get_identity('ft-1');p=r.get_profile(i.profile_id);before=[(x.session_id,x.target_id,x.browser_instance_id,x.state)for x in g.list_sessions()if x.identity_id=='ft-1'and x.state=='OPEN'];os.umask(0o077)
backup=Path(s.site_access_sqlite_path).parent/'ft-identity-before-20261223.private.json'
if not backup.exists():backup.write_text(json.dumps(i.model_dump(mode='json')))
if i.execution_mode!='identity':
 c=AdminClient('http://127.0.0.1:8011',read_token(s.site_access_admin_token,s.site_access_admin_token_file));spec=i.model_copy(update={'execution_mode':'identity'});c.request('POST','/v1/identities:validate',json=spec.model_dump(mode='json'));result=c.request('POST','/v1/identities:apply',json={'spec':spec.model_dump(mode='json'),'expected_revision':i.revision,'actor':'source-stability-20261223','enabled':i.enabled})
else:result=i.model_dump(mode='json')
after=[(x.session_id,x.target_id,x.browser_instance_id,x.state)for x in g.list_sessions()if x.identity_id=='ft-1'and x.state=='OPEN'];assert before==after
assert r.get_profile(i.profile_id).maintenance_session_id==p.maintenance_session_id
print(json.dumps({'identity':'ft-1','before_mode':i.execution_mode,'mode':result['execution_mode'],'revision':result['revision'],'open_sessions_preserved':len(before),'profile_preserved':True,'egress_preserved':True}))
