import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from doxagent.api_v2.bus import source_status
from doxagent.api_v2.source_catalog import state_bucket
from doxagent.message_bus_v2.collection_plane.observability import states_from_heads
from doxagent.message_bus_v2.schema import TickerSourceBinding


@pytest.mark.parametrize('ticker_state,polling,expected', [
    ('PAUSED', True, 'PAUSED'), ('RUNNING', False, 'PAUSED'),
    ('RUNNING', True, 'SCHEDULED'),
])
def test_paused_polling_is_excluded_without_discarding_failure_history(ticker_state, polling, expected):
    binding = TickerSourceBinding(binding_id='SMMT:test', ticker='SMMT', source_id='test',
                                  polling={'enabled': polling})
    source = dict(source_id='test', display_name='Test', kind='api', enabled=True, version=1)
    poll = dict(status='failed', last_error_code='HTTP_403', target_due_at='2026-11-30T15:00:00+00:00')
    result = source_status(SimpleNamespace(), binding.model_dump(mode='json'), 1,
        {'as_of': datetime.now(UTC).isoformat(), 'wire': {'clock': {'session': {'value': 'REGULAR'}}}},
        live_states={binding.binding_id: poll}, source=source, ticker_state={'run_state': ticker_state})
    assert result['countdown_state'] == expected
    if expected == 'PAUSED':
        assert result['current_error'] is None
        assert result['health_group'] == 'EXCLUDED'
        assert result['poll_status'] == 'disabled'
        assert state_bucket(result) == 'sleeping'
    else:
        assert result['current_error']['code'] == 'HTTP_403'
        assert result['health_group'] == 'ABNORMAL'
    assert poll['last_error_code'] == 'HTTP_403'


@pytest.mark.parametrize('required,code', [(-1, 'HTTP_403'), (1, 'COLLECTION_BINDING_DISABLED')])
def test_disabled_units_and_control_stops_are_not_publisher_failures(required, code):
    result = states_from_heads([dict(binding_id='SMMT:test', unit='HEAD', required=required,
        head_json=json.dumps(dict(status='failed', last_error_code=code)))], None)['SMMT:test']
    assert result['status'] == 'disabled'
    assert result['last_error_code'] is None
