from datetime import timedelta

import pytest

from doxagent.site_strategy.governance_models import scope_active_identity_ids
from doxagent.site_strategy.governance_repository import capability_fingerprint
from doxagent.site_strategy.schema import CombinationRuntime, utc_now
from tests.test_investing_cold_standby import pool


def test_grow_preserves_actual_replaced_pair_health_and_capability_fingerprint(pool):
    repo, _, store, scope, ids, _, _ = pool
    route = repo.get_runtime('scope:' + scope.scope_id)
    route.combinations[ids[0]] = CombinationRuntime(
        state='COOLDOWN', last_failure='http_429', cooldown_until=utc_now() + timedelta(minutes=8),
        capabilities={'POOL_ROUTING': {'active_identity_ids': ids[1:3]}, 'BODY': {'result': 'FULL'}},
    )
    repo.save_runtime(route, expected_generation=route.generation)
    deadline = route.combinations[ids[0]].cooldown_until
    member = repo.get_identity(ids[1]);egress = repo.get_egress(member.egress_id)
    before = capability_fingerprint(repo, scope, member, egress)
    desired = scope.model_copy(update={'verification_plan': {
        **scope.verification_plan, 'active_identity_count': 3,
        'additional_active_identity_ids': [ids[2]], 'cold_standby_identity_ids': [ids[3]],
    }})
    applied = store.apply_scope(desired, scope.revision)
    current = repo.get_runtime(route.runtime_key)
    assert scope_active_identity_ids(applied, current) == [ids[1], ids[2], ids[0]]
    assert current.combinations[ids[0]].cooldown_until == deadline
    assert current.combinations[ids[0]].capabilities['BODY'] == {'result': 'FULL'}
    assert capability_fingerprint(repo, applied, member, egress) == before
    assert applied.verification_plan['max_parallel_concurrency'] == scope.verification_plan['max_parallel_concurrency']
    assert applied.verification_plan['min_parallel_interval_ms'] == scope.verification_plan['min_parallel_interval_ms']
    with pytest.raises(RuntimeError, match='revision conflict'):
        store.apply_scope(desired, scope.revision)
    assert repo.get_runtime(route.runtime_key) == current
