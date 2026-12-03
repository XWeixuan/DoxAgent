"""Bounded read-only receipts; run manually, never as a resident checker."""
import asyncio
import collections
import json
import sys

from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.governance_models import scope_active_identity_ids, scope_identity_ids
from doxagent.site_strategy.governance_repository import GovernanceRepository
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.schema import utc_now
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient


async def main():
    s=DoxAgentSettings();repo=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True)
    store=GovernanceRepository(repo);scope=store.get_scope('source:investing_ticker_news')
    state=repo.get_runtime('scope:'+scope.scope_id)
    supervisor=ChromeSupervisorClient(s.site_access_chrome_supervisor_socket,owner_id='cold-readonly-observer')
    rows=repo._connection.execute("select category,occurred_at,payload_json from access_events where site_id='investing' and occurred_at>=? order by occurred_at",(sys.argv[1],)).fetchall()
    counts=collections.Counter();events=[];first_success={};last_success={}
    for cat,at,raw in rows:
        p=json.loads(raw);identity=p.get('identity_id');purpose=p.get('purpose')
        counts[(cat,identity,purpose,p.get('disposition'),p.get('reason'))]+=1
        if cat=='ACCESS_RESULT' and p.get('disposition')=='SUCCESS':
            first_success.setdefault((identity,purpose),at);last_success[(identity,purpose)]=at
        if cat.startswith('INVESTING_COLD_') or cat=='COMBINATION_RISK_FAILURE' and p.get('status_code')==429:
            events.append({'at':at,'category':cat,'data':p})
    browsers={};members={}
    for identity_id in scope_identity_ids(scope):
        status=await supervisor.status(identity_id)
        browsers[identity_id]={k:status.get(k) for k in ['running','instance_id','pid','egress_id']}
        spec=repo.get_identity(identity_id);member=state.combinations.get(identity_id)
        members[identity_id]={'enabled':spec.enabled,'profile_id':spec.profile_id,'egress_id':spec.egress_id,
            'observed_ip':repo.get_egress(spec.egress_id).observed_ip,'slots':spec.access.max_concurrency,
            'interval_ms':spec.access.min_interval_ms,'health':member.model_dump(mode='json') if member else None}
    print(json.dumps({'at':utc_now().isoformat(),'since':sys.argv[1],'scope_revision':scope.revision,
        'active_pair':scope_active_identity_ids(scope,state),'generation':state.generation,
        'site_budget':{k:scope.verification_plan.get(k) for k in ['max_parallel_concurrency','min_parallel_interval_ms']},
        'members':members,'browsers':browsers,'events':events,
        'counts':[{'key':list(k),'n':n} for k,n in counts.items()],
        'success_bounds':[{'identity':i,'purpose':p,'first':v,'last':last_success[(i,p)]} for (i,p),v in first_success.items()]}))


asyncio.run(main())
