"""One controlled replacement via existing owners; not a background rotator."""
import argparse
import asyncio
import json
import os
import time
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.governance_repository import GovernanceRepository
from doxagent.site_strategy.governance_models import SourceAccessScope
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.schema import BrowserProfile, BrowserResidency, utc_now
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
from doxagent.site_strategy.targets import TargetOwner

SCOPE = 'source:investing_ticker_news'
OLD = 'investing-backup'
COLD = 'investing-cold-1'

async def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['provision','replace','resume-replace','restore'])
    p.add_argument('--receipt',type=Path,required=True)
    a=p.parse_args();os.umask(0o077)
    s=DoxAgentSettings()
    from doxagent.site_strategy.tokens import read_token
    client=AdminClient(s.site_access_url,read_token(s.site_access_admin_token,s.site_access_admin_token_file))
    repo=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True)
    store=GovernanceRepository(repo)
    supervisor=ChromeSupervisorClient(s.site_access_chrome_supervisor_socket,owner_id='source-cold-experiment')
    scope=store.get_scope(SCOPE);old=repo.get_identity(OLD)
    current={i:await supervisor.status(i) for i in ['public-markets-nl',OLD,COLD,'investing-cold-2']}
    assert sum(bool(x.get('running')) for x in current.values())<=2
    a.receipt.parent.mkdir(parents=True,exist_ok=True)
    with a.receipt.open('x',encoding='utf-8') as f:
        json.dump({'at':utc_now().isoformat(),'scope':scope.model_dump(mode='json'),
                   'old_identity':old.model_dump(mode='json'),'browsers':current,
                   'runtime':repo.get_runtime('scope:'+SCOPE).model_dump(mode='json')},f)
    if a.action=='restore':
        assert scope.primary_identity_id==COLD and scope.fallback_identity_id=='public-markets-nl'
        assert not [x for x in store.list_sessions() if x.identity_id==COLD]
        cold=repo.get_identity(COLD)
        client.request('POST','/v1/identities:apply',json={
            'spec':cold.model_copy(update={'enabled':False}).model_dump(mode='json'),
            'expected_revision':cold.revision,'enabled':False,'actor':'source-cold-experiment'})
        for _ in range(25):
            client.request('POST','/v1/identities/'+COLD+':drain')
            if not (await supervisor.status(COLD)).get('running'):
                break
            await asyncio.sleep(1)
        assert not (await supervisor.status(COLD)).get('running'), 'candidate still owns active pages'
        writable=SiteStrategyRepository(s.site_access_sqlite_path)
        owner=TargetOwner(writable)
        allocations=[x[0] for x in writable._connection.execute(
            "select allocation_id from owned_browser_targets where identity_id=? and state not in ('CLOSED','LOST')",(COLD,))]
        for allocation in allocations:
            await owner.event('state',{'allocation_id':allocation,'state':'LOST'})
        # Restore the frozen original contract, not the runtime/cooldown ledger.
        frozen=json.loads(Path('/site-data/source-repair-20261203/cold-replace-before.private.json').read_text())
        desired=SourceAccessScope.model_validate(frozen['scope'])
        import httpx
        paused=client.request('POST','/v2/scopes:apply',json={
            'spec':scope.model_copy(update={'enabled':False}).model_dump(mode='json'),
            'expected_revision':scope.revision})
        began=time.monotonic()
        with httpx.Client(base_url=s.site_access_url,
            headers={'Authorization':'Bearer '+read_token(s.site_access_admin_token,s.site_access_admin_token_file)},timeout=20) as http:
            while True:
                response=http.post('/v2/scopes:apply',json={
                    'spec':desired.model_dump(mode='json'),'expected_revision':paused['revision']})
                if response.is_success:
                    updated=response.json();break
                if response.status_code!=409 or 'in-flight access' not in response.text or time.monotonic()-began>25:
                    # Reopen the current scope on failure; keep the retired candidate disabled.
                    client.request('POST','/v2/scopes:apply',json={
                        'spec':scope.model_dump(mode='json'),'expected_revision':paused['revision']})
                    response.raise_for_status()
                await asyncio.sleep(1)
        old=repo.get_identity(OLD)
        client.request('POST','/v1/identities:apply',json={
            'spec':old.model_copy(update={'enabled':True}).model_dump(mode='json'),
            'expected_revision':old.revision,'enabled':True,'actor':'source-cold-experiment'})
        print(json.dumps({'restored_at':utc_now().isoformat(),'scope_revision':updated['revision'],
            'candidate_stopped':True,'candidate_enabled':False,'reconciled_absent_targets':len(allocations),
            'original_profile_preserved':True,'pause_seconds':time.monotonic()-began}))
        return
    if a.action=='provision':
        assert not current[COLD].get('running')
        if repo.get_identity(COLD) is None:
            egress=repo.get_egress('tr-standard-1')
            members=[repo.get_egress(repo.get_identity(i).egress_id) for i in [scope.primary_identity_id,scope.fallback_identity_id]]
            assert egress.status=='READY' and egress.observed_ip not in {m.observed_ip for m in members}
            profile=BrowserProfile(profile_id=COLD,site_id='investing',bound_egress_id=egress.egress_id,
                directory_key=COLD,login_url='https://www.investing.com/',environment=old.environment)
            client.request('PUT','/v1/profiles/'+COLD,json=profile.model_dump(mode='json'))
            identity=old.model_copy(update={'identity_id':COLD,'profile_id':COLD,'egress_id':egress.egress_id,
                'owner_scope_id':SCOPE,'revision':0,'credential_ref':None,
                'lifecycle':old.lifecycle.model_copy(update={'residency':BrowserResidency.ON_DEMAND,'idle_seconds':60})})
            client.request('POST','/v1/identities:apply',json={'spec':identity.model_dump(mode='json'),'expected_revision':None,'actor':'source-cold-experiment'})
        assert not (await supervisor.status(COLD)).get('running')
        print(json.dumps({'provisioned':COLD,'running':False,'egress':'tr-standard-1'}));return
    assert scope.fallback_identity_id==OLD and scope.primary_identity_id=='public-markets-nl'
    assert not [x for x in store.list_sessions() if x.identity_id==OLD]
    recovery=store.get_recovery(OLD)
    assert recovery is None or recovery.phase=='RESOLVED'
    assert store.current_challenge(OLD) is None
    assert repo.get_identity(COLD) is not None
    if old.enabled:
        disabled=old.model_copy(update={'enabled':False})
        client.request('POST','/v1/identities:apply',json={'spec':disabled.model_dump(mode='json'),
            'expected_revision':old.revision,'enabled':False,'actor':'source-cold-experiment'})
    stopped=False
    for _ in range(12):
        stopped=client.request('POST','/v1/identities/'+OLD+':drain').get('stopped')
        if not (await supervisor.status(OLD)).get('running'):
            break
        await asyncio.sleep(1)
    assert not (await supervisor.status(OLD)).get('running'), 'old Chrome still owns active pages'
    # The Supervisor proved the instance absent. Reconcile only this retired
    # identity through the existing exact-target owner, without touching humans.
    writable=SiteStrategyRepository(s.site_access_sqlite_path)
    owner=TargetOwner(writable)
    targets=[x[0] for x in writable._connection.execute(
        "select allocation_id from owned_browser_targets where identity_id=? and state not in ('CLOSED','LOST')",(OLD,))]
    for allocation in targets:
        await owner.event('state',{'allocation_id':allocation,'state':'LOST'})
    desired=scope.model_copy(update={'primary_identity_id':COLD,'fallback_identity_id':'public-markets-nl',
        'verification_plan':{**scope.verification_plan,'network_redundancy':'IP_DISTINCT'}})
    # Existing scope owner forbids reassignment with in-flight access. Briefly
    # stop new admission via its existing enabled flag, then drain and CAS.
    import httpx
    from doxagent.site_strategy.tokens import read_token
    paused=client.request('POST','/v2/scopes:apply',json={
        'spec':scope.model_copy(update={'enabled':False}).model_dump(mode='json'),
        'expected_revision':scope.revision})
    began=time.monotonic()
    with httpx.Client(base_url=s.site_access_url,
        headers={'Authorization':'Bearer '+read_token(s.site_access_admin_token,s.site_access_admin_token_file)},timeout=20) as http:
        while True:
            response=http.post('/v2/scopes:apply',json={'spec':desired.model_dump(mode='json'),'expected_revision':paused['revision']})
            if response.is_success:
                updated=response.json();break
            if response.status_code!=409 or 'in-flight access' not in response.text or time.monotonic()-began>25:
                client.request('POST','/v2/scopes:apply',json={'spec':scope.model_dump(mode='json'),'expected_revision':paused['revision']})
                response.raise_for_status()
            await asyncio.sleep(1)
    print(json.dumps({'replaced_at':utc_now().isoformat(),'scope_revision':updated['revision'],
        'retired':OLD,'candidate':COLD,'old_stopped':True,'drain_seconds':time.monotonic()-began,
        'reconciled_absent_targets':len(targets)}),flush=True)
    operation=client.request('POST','/v1/maintenance/operations',json={'action':'ACTIVATE_PRIMARY',
        'scope_id':SCOPE,'identity_id':COLD,'idempotency_key':'cold-experiment-'+str(time.time_ns())})
    print(json.dumps({'activation_operation':operation['operation_id']}))

if __name__=='__main__':asyncio.run(main())
