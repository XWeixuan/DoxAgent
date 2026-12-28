import copy

import pytest

from doxagent.message_bus_v2.corporate_ir.catalog import initial_source
from scripts.ops.repair_ir_akamai_routes_20261228 import ROUTES, parameters, apply


def test_ir_route_patch_preserves_cadence_methods_hosts_and_all_other_entries():
    source = initial_source()
    original = copy.deepcopy(source.default_parameters)
    params, changes = parameters(source)
    assert len(changes) == 15
    assert source.default_parameters == original
    for old, new in zip(original['endpoints'], params['endpoints'], strict=True):
        if old['endpoint_id'] not in ROUTES:
            assert new == old
        else:
            expected = copy.deepcopy(old)
            expected['parser_parameters']['http_route'] = ROUTES[old['endpoint_id']]
            expected['revision'] = old.get('revision', 1) + 1
            assert new == expected
    assert {k:v for k,v in params.items() if k != 'endpoints'} == {
        k:v for k,v in original.items() if k != 'endpoints'}
    assert parameters(source.model_copy(update={'default_parameters': params}))[1] == []


def test_ir_route_apply_is_cas_protected_and_idempotent(tmp_path):
    from tests.fixtures.message_bus_v2 import _bus
    repo, bus = _bus(tmp_path / 'bus.db')
    try:
        before = bus.require_source('corporate_ir_press_releases')
        result = apply(bus, expected_version=before.version)
        assert result['changed'] and result['version'] == before.version + 1
        current = bus.require_source(before.source_id)
        with pytest.raises(RuntimeError, match='version changed'):
            apply(bus, expected_version=before.version)
        assert bus.require_source(before.source_id) == current
        assert apply(bus, expected_version=current.version) == {'changed': False, 'version': current.version}
    finally:
        repo.close()
