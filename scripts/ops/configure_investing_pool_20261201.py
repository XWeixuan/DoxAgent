"""Reuse verified independent profiles; routing-only scope update via CAS."""
import argparse
import json
import os
from pathlib import Path
import httpx
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.governance_repository import GovernanceRepository

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--receipt',type=Path,required=True);args=p.parse_args()
    s=DoxAgentSettings();repo=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True)
    governance=GovernanceRepository(repo);scope=governance.get_scope('source:investing_ticker_news')
    members=[repo.get_identity(i) for i in [scope.primary_identity_id,scope.fallback_identity_id]]
    assert len({m.profile_id for m in members})==2
    assert all(m.access.max_concurrency==2 for m in members)
    egresses=[repo.get_egress(m.egress_id) for m in members]
    assert len({e.observed_ip for e in egresses})==2 and all(e.observed_ip for e in egresses)
    regions=[governance.egress_region(e) for e in egresses]
    assert regions[0] and regions[0]==regions[1]
    assert not any(x.state=='OPEN' and x.identity_id in [m.identity_id for m in members] for x in governance.list_sessions())
    site=repo.get_strategy('investing')
    desired=scope.model_copy(update={'verification_plan':{**scope.verification_plan,'crawler_routing':'active_pool',
        'max_parallel_concurrency':4,'min_parallel_interval_ms':site.access.min_interval_ms}})
    os.umask(0o077);args.receipt.parent.mkdir(parents=True,exist_ok=True)
    with args.receipt.open('x') as f:json.dump(scope.model_dump(mode='json'),f)
    token=Path(s.site_access_admin_token_file).read_text().strip()
    with httpx.Client(base_url=s.site_access_url,headers={'Authorization':'Bearer '+token},timeout=60) as c:
        response=c.post('/v2/scopes:apply',json={'spec':desired.model_dump(mode='json'),'expected_revision':scope.revision})
        response.raise_for_status();value=response.json()
    print(json.dumps({'revision':value['revision'],'members':[m.identity_id for m in members],
        'capacity':4,'source_interval_ms':site.access.min_interval_ms,'regions':regions,'public_ips':[e.observed_ip for e in egresses]}))
