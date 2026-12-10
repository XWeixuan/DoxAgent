"""Real Runtime recovery after transport loss, without model or Broker calls."""

import asyncio
import threading
from collections import Counter, defaultdict
from datetime import timedelta

import httpx
import pytest

from doxagent.codex_runtime.errors import W3PreparationError
from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
from doxagent.persistent_runtime_v2.schema import RuntimeEffectStatus
from doxagent.persistent_runtime_v2.w3_contracts import TRADE_PHASE, W3DirectionDecision
from doxagent.persistent_runtime_v2.w3_execution import W3Execution
from tests.test_lightweight_runtime import light_runtime
from tests.test_persistent_runtime_v2 import _source
from tests.test_w3_v5_contracts import direction


@pytest.mark.parametrize('initial_a', [None, 'NO_TRADE', 'LONG'])
@pytest.mark.parametrize('shadow', [True, False])
@pytest.mark.parametrize('failure', ['connect', 'unknown'])
def test_transport_recovery_preserves_branch_identity_and_first_decision(tmp_path, monkeypatch, initial_a, shadow, failure):
    service, journal, clock = light_runtime(tmp_path)
    agent = service._w3_agent
    original = agent.run_phase
    fork = agent.fork_thread
    network_up = False
    operations = Counter()
    trades = Counter()
    forks = defaultdict(list)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()

    async def phase(**kwargs):
        label = kwargs['case'].frozen_inputs.get('fast_lane_branch')
        result, job = original(**kwargs)
        if kwargs['phase'] == 'w3_template':
            job.thread_id = 'root-'+label
        elif kwargs['phase'] == TRADE_PHASE:
            trades[label] += 1
            result = W3DirectionDecision.model_validate(direction(initial_a if label=='A' and initial_a else 'SHORT'))
        return result, job

    def prepare(request):
        label = request.parent_thread_id.removeprefix('root-')
        forks[label].append(request.idempotency_key)
        if not network_up and (initial_a is None or label=='B'):
            if failure == 'unknown':
                raise W3PreparationError('w3_dispatch_unknown', 'ConnectError')
            raise httpx.ConnectError('All connection attempts failed')
        return fork(request)

    def observed(**kwargs):
        if kwargs['phase'] == 'post_decision_operations':
            operations['sol'] += 1
        return original(**kwargs)

    agent.fork_thread = prepare
    agent.run_phase = observed
    agent._run_phase = phase
    agent._wait_v4 = lambda coro, **kwargs: asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=5)
    service.fast_lane_config = FastLaneConfig(True, frozenset({'MU'}), frozenset({_source().source_id}), shadow_only=shadow)
    namespace = 'fast_lane_shadow_intents' if shadow else 'trade_intents'
    try:
        case = service.execute_message(_source().model_copy(update={'message_bus_event_time':clock[0]}))
        registry = W3Execution(service).registry
        service.process_pending_effects()
        effect = next(e for e in service.repository.list_effects(case.case_id) if e.effect_type.value=='route_to_w3')
        assert effect.status == RuntimeEffectStatus.PENDING_RETRY
        assert effect.attempt_count == 0
        assert 'fast_no_valid_result' not in (effect.last_error or '')
        assert registry.stage(case.case_id, TRADE_PHASE+':B')['status'] != 'FAILED'
        assert len(journal.values(namespace)) == (1 if initial_a=='LONG' else 0)
        if initial_a:
            assert trades['A'] == 1
        else:
            assert not trades
        assert case.case_id not in agent._fast_races
        # Existing Effect scheduling supplies the retry; advance its test clock
        # rather than bypassing production lease fencing with an out-of-owner save.
        network_up = True
        monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',
                            lambda: effect.available_at+timedelta(seconds=1))
        service.process_pending_effects()
        service.process_pending_effects()
        assert all(len(set(keys)) == 1 for keys in forks.values())
        assert trades == {'A':1,'B':1}
        assert len(journal.values(namespace)) == 1
        expected = 'LONG' if initial_a=='LONG' else 'SHORT'
        assert journal.values(namespace)[0]['trade']['decision'] == expected
        assert registry.stage(case.case_id, TRADE_PHASE)['status'] == 'COMMITTED'
        assert operations['sol'] == 1
        assert not journal.values('trade_intents' if shadow else 'fast_lane_shadow_intents')
    finally:
        service.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()
