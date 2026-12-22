"""Grow the existing four-identity Investing pool through its Admin Owner."""
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.governance_models import scope_active_identity_ids, scope_identity_ids
from doxagent.site_strategy.governance_repository import GovernanceRepository
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.tokens import read_token


def main():
    os.umask(0o077)
    settings = DoxAgentSettings()
    repo = SiteStrategyRepository(settings.site_access_sqlite_path, read_only=True)
    store = GovernanceRepository(repo)
    scope = store.get_scope('source:investing_ticker_news')
    route = repo.get_runtime('scope:' + scope.scope_id)
    if scope.verification_plan.get('active_identity_count', 2) == 3:
        print(json.dumps({'changed': False, 'active': scope_active_identity_ids(scope, route)}))
        return
    assert set(scope_identity_ids(scope)) == {
        'public-markets-nl', 'investing-backup', 'investing-cold-1', 'investing-cold-2'
    }
    backup = Path(settings.site_access_sqlite_path).parent / 'investing-two-before-20261223.private.json'
    if not backup.exists():
        with backup.open('x') as file:
            json.dump({'scope': scope.model_dump(mode='json'), 'route': route.model_dump(mode='json')}, file)
    desired = scope.model_copy(update={'verification_plan': {
        **scope.verification_plan, 'active_identity_count': 3,
        'additional_active_identity_ids': ['investing-cold-1'],
        'cold_standby_identity_ids': ['investing-cold-2'],
    }})
    client = AdminClient('http://127.0.0.1:8011', read_token(
        settings.site_access_admin_token, settings.site_access_admin_token_file))
    updated = client.request('POST', '/v2/scopes:apply', json={
        'spec': desired.model_dump(mode='json'), 'expected_revision': scope.revision})
    current = store.get_scope(scope.scope_id)
    active = scope_active_identity_ids(current, repo.get_runtime(route.runtime_key))
    assert len(active) == 3
    assert updated['verification_plan']['max_parallel_concurrency'] == scope.verification_plan['max_parallel_concurrency']
    assert updated['verification_plan']['min_parallel_interval_ms'] == scope.verification_plan['min_parallel_interval_ms']
    print(json.dumps({'changed': True, 'revision': updated['revision'], 'active': active,
                     'cold': sorted(set(scope_identity_ids(current)) - set(active)),
                     'site_concurrency': updated['verification_plan']['max_parallel_concurrency'],
                     'site_min_interval_ms': updated['verification_plan']['min_parallel_interval_ms'],
                     'no_publisher_probe': True}))


if __name__ == '__main__':
    main()
