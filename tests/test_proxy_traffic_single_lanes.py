from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.rss_http_race import endpoint_units, execute, poll
from tests.test_rss_http_race import context, response


@pytest.mark.parametrize('sid,policy,lane', [
    ('power_magazine_energy', 'rss_only', 'rss'),
    ('wccftech_hardware', 'http_only', 'http'),
    ('quantum_insider', 'http_only', 'http'),
])
async def test_single_lane_sends_only_selected_network_branch_and_preserves_other_checkpoint(sid, policy, lane):
    called = []
    ctx = context(checkpoint={'race_lanes': {'http': {'old': 'http'}, 'rss': {'old': 'rss'}}})
    ctx.source = ctx.source.model_copy(update={'source_id': sid,
        'default_parameters': {'discovery_mode': 'http_rss_race', 'rss_http_policy': policy}})
    ctx.acquisition_unit = next(iter(endpoint_units(ctx.source)))

    async def http(*args, **kwargs):
        called.append('http')
        return response('http')

    async def rss(*args, **kwargs):
        called.append('rss')
        return response('rss')

    adapter = SimpleNamespace(_one=http, delegate=SimpleNamespace(poll_shared=rss))
    result = await poll(adapter, ctx, shared=True)
    assert called == [lane] and not result.failures
    disabled = 'http' if lane == 'rss' else 'rss'
    assert result.next_checkpoint['race_lanes'][disabled] == {'old': disabled}
    assert result.acquisition_metadata['race']['channels'][disabled] == {
        'enabled': False, 'reason': 'source_' + policy}


@pytest.mark.parametrize('sid,policy', [
    ('power_magazine_energy', 'http_only'), ('quantum_insider', 'rss_only'),
    ('register_software_cloud_security', 'rss_only'),
])
async def test_single_lane_policy_does_not_spread_to_unapproved_source(sid, policy):
    ctx = context()
    ctx.source = ctx.source.model_copy(update={'source_id': sid,
        'default_parameters': {'discovery_mode': 'http_rss_race', 'rss_http_policy': policy}})
    ctx.acquisition_unit = next(iter(endpoint_units(ctx.source)))
    with pytest.raises(ValueError, match='unverified_primary'):
        await poll(None, ctx, shared=True)


@pytest.mark.parametrize('sid,policy,lane', [
    ('power_magazine_energy', 'rss_only', 'rss'),
    ('wccftech_hardware', 'http_only', 'http'),
    ('quantum_insider', 'http_only', 'http'),
])
async def test_failed_selected_lane_never_reintroduces_removed_network_branch(sid, policy, lane):
    calls = []
    ctx = context()
    ctx.source = ctx.source.model_copy(update={'source_id': sid,
        'default_parameters': {'discovery_mode': 'http_rss_race', 'rss_http_policy': policy}})
    ctx.acquisition_unit = next(iter(endpoint_units(ctx.source)))

    async def http(*args, **kwargs):
        assert kwargs['fallback'] is False
        calls.append('http')
        raise TimeoutError('offline test')

    async def rss(*args, **kwargs):
        calls.append('rss')
        raise TimeoutError('offline test')

    result = await poll(SimpleNamespace(_one=http, delegate=SimpleNamespace(poll_shared=rss)), ctx, shared=True)
    assert calls == [lane] and len(result.failures) == 1
    assert result.failures[0].error_code == ('HTTP_LISTING_FAILED' if lane == 'http' else 'RSS_LISTING_FAILED')


async def test_ir_single_lane_failure_keeps_original_error_contract():
    ctx = context()
    ctx.source = ctx.source.model_copy(update={'source_id': 'corporate_ir_press_releases'})

    async def failed(cp):
        raise TimeoutError('offline test')

    result = await execute(ctx, {'http': failed})
    assert result.failures[0].error_code == 'HTTP_RSS_BOTH_FAILED'
