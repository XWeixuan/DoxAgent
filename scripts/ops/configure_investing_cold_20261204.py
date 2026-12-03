"""Provision two off-line Profiles and enable cold routing via existing admin CAS."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.governance_repository import GovernanceRepository
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.schema import BrowserProfile, BrowserResidency, ProxyEgress, utc_now
from doxagent.site_strategy.tokens import read_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    settings = DoxAgentSettings()
    repo = SiteStrategyRepository(settings.site_access_sqlite_path, read_only=True)
    store = GovernanceRepository(repo)
    scope = store.get_scope('source:investing_ticker_news')
    template = repo.get_identity(scope.fallback_identity_id)
    assert scope.verification_plan.get('crawler_routing') == 'active_pool'
    assert template.access.max_concurrency == 2 and template.access.min_interval_ms == 500
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    with args.receipt.open('x', encoding='utf-8') as file:
        json.dump({'at':utc_now().isoformat(),'scope':scope.model_dump(mode='json'),
                   'runtime':repo.get_runtime('scope:'+scope.scope_id).model_dump(mode='json'),
                   'identities':{i:(x.model_dump(mode='json') if (x:=repo.get_identity(i)) else None)
                                 for i in ['investing-cold-1','investing-cold-2']},
                   'sg_egress':repo.get_egress('sg-standard-1').model_dump(mode='json')
                                if repo.get_egress('sg-standard-1') else None},file)
    client = AdminClient(settings.site_access_url,read_token(settings.site_access_admin_token,settings.site_access_admin_token_file))
    if repo.get_egress('sg-standard-1') is None:
        node = 'doxagent-http-ssrdog-sg1'
        egress = ProxyEgress(egress_id='sg-standard-1',node_ref=node,
            node_fingerprint=hashlib.sha256(node.encode()).hexdigest(),listener_port=18086,
            endpoint='http://doxagent-egress-clash:18086')
        client.request('PUT','/v1/egresses/sg-standard-1',json=egress.model_dump(mode='json'))
    routes = []
    for identity_id, route in [('investing-cold-1','tr-standard-1'),('investing-cold-2','sg-standard-1')]:
        verified = client.request('POST','/v1/egresses/'+route+':probe')
        assert verified['status']=='READY' and verified['observed_ip']
        routes.append(verified['observed_ip'])
        existing = repo.get_identity(identity_id)
        if existing is None:
            profile = BrowserProfile(profile_id=identity_id,site_id='investing',bound_egress_id=route,
                directory_key=identity_id,login_url='https://www.investing.com/',environment=template.environment)
            client.request('PUT','/v1/profiles/'+identity_id,json=profile.model_dump(mode='json'))
        else:
            assert existing.egress_id==route and existing.owner_scope_id==scope.scope_id
        spec = (existing or template).model_copy(update={'identity_id':identity_id,'profile_id':identity_id,
            'egress_id':route,'owner_scope_id':scope.scope_id,'credential_ref':None,'enabled':True,
            'lifecycle':template.lifecycle.model_copy(update={'residency':BrowserResidency.ON_DEMAND,'idle_seconds':60})})
        client.request('POST','/v1/identities:apply',json={'spec':spec.model_dump(mode='json'),
            'expected_revision':existing.revision if existing else None,'enabled':True,'actor':'investing-cold-standby'})
    active_ips = {repo.get_egress(repo.get_identity(i).egress_id).observed_ip
                  for i in [scope.primary_identity_id,scope.fallback_identity_id]}
    assert len(set(routes))==2 and not active_ips.intersection(routes), 'cold exits are not independent'
    desired = scope.model_copy(update={'verification_plan':{**scope.verification_plan,
        'cold_standby_identity_ids':['investing-cold-1','investing-cold-2']}})
    updated = client.request('POST','/v2/scopes:apply',json={
        'spec':desired.model_dump(mode='json'),'expected_revision':scope.revision})
    print(json.dumps({'enabled_at':utc_now().isoformat(),'scope_revision':updated['revision'],
        'cold_profiles':['investing-cold-1','investing-cold-2'],'cold_exit_ips':routes,
        'max_active_chrome':2,'source_interval_ms':500,'source_slots':4,'identity_slots':2,
        'cooldown_default_seconds':900,'no_publisher_probe_requests':True}))


if __name__ == '__main__':
    main()
