"""Closed collection still obeys source ownership and immediate revocation."""

from doxagent.message_bus_v2.collection_plane.config import Configuration
from tests.test_content_enrichment_hub import _setup
from tests.test_market_clock_235 import at


def test_weekend_collection_preserves_source_window_and_pause(tmp_path):
    _, _, source, binding = _setup(tmp_path)
    cfg = Configuration(sources={source.source_id: source},
                        bindings={binding.binding_id: binding}, realtime=False)
    weekend = at('2026-12-06T13:00')
    assert cfg.allowed(binding, weekend)
    cfg.pauses[binding.ticker] = 'all'
    assert not cfg.allowed(binding, weekend)
    cfg.pauses.clear()
    cfg.sources[source.source_id] = source.model_copy(update={
        'default_parameters': {**source.default_parameters, 'activation_window': {
            'start_date': '2026-12-07', 'end_date': '2026-12-09'}}})
    assert not cfg.allowed(binding, weekend)
    assert cfg.allowed(binding, at('2026-12-07T13:00'))


def test_weekend_collection_obeys_new_bus_revocation_snapshot(tmp_path):
    _, _, source, binding = _setup(tmp_path)
    cfg = Configuration(sources={source.source_id: source},
                        bindings={binding.binding_id: binding}, realtime=False)
    control = dict(sources={source.source_id: (source.version, True)},
                   bindings={binding.binding_id: (binding.version, True)},
                   running={binding.ticker}, pauses={})
    weekend = at('2026-12-06T13:00')
    assert cfg.allowed(binding, weekend, control=control)
    control['sources'][source.source_id] = (source.version + 1, True)
    assert not cfg.allowed(binding, weekend, control=control)
