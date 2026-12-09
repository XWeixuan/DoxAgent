"""No network: route scope and the hard boundary against real execution."""

from datetime import timedelta

import pytest

from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig, default_new
from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
from tests.test_w3_v5_execution import setup_case


@pytest.mark.parametrize('mode,running,enabled,expected', [
    ('REALTIME', 'LIGHTWEIGHT', True, True),
    ('CLOSED', 'LIGHTWEIGHT', True, False),
    ('REALTIME', 'FULL', True, False),
    ('REALTIME', 'LIGHTWEIGHT', False, False),
])
def test_scope(mode, running, enabled, expected):
    config = FastLaneConfig(enabled, frozenset({'MU'}), frozenset({'sec_edgar'}))
    assert config.admits('mu', 'sec_edgar', running, mode) is expected
    assert not config.admits('OTHER', 'sec_edgar', running, mode)
    assert not config.admits('MU', 'ibkr_news', running, mode)


@pytest.mark.parametrize('expired', [False, True])
def test_fast_output_never_enters_execution_namespace(tmp_path, expired):
    service, journal, _, case, clock = setup_case(tmp_path)
    try:
        case.frozen_inputs['fast_lane'] = dict(shadow_only=True, deadline_at=(
            journal.clock() - timedelta(seconds=1)).isoformat() if expired else None)
        from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
        from doxagent.persistent_runtime_v2.w3_execution import W3Execution
        from tests.test_w3_v5_contracts import direction
        trade, _ = W3Execution(service)._trade_record(case, W3DirectionDecision.model_validate(direction('LONG')))
        output = TradeOutputService(journal)
        first = output.record(case, trade)
        assert output.record(case, trade) == first
        assert first == ('FAST_LANE_EXPIRED' if expired else 'FAST_LANE_SHADOW')
        assert not journal.values('trade_intents')
        assert not journal.values('event_trade_claims')
        assert len(journal.values('fast_lane_shadow_intents')) == 1
    finally:
        service.close()


def test_synthetic_w1_is_explicit_and_has_no_event_attribution():
    result = default_new()
    assert result.result.value == 'NEW'
    assert result.reference_ids == [] and result.fact_attributions is None
    assert '未调用W1' in result.reason


@pytest.mark.asyncio
async def test_race_yields_before_other_branch_initializes():
    import asyncio

    from doxagent.persistent_runtime_v2.fast_race import TradeRace
    tail = asyncio.Event()
    async def sol():
        return 'LONG'
    async def deepseek():
        await tail.wait()
        return 'SHORT'
    race = TradeRace({'A': sol, 'B': deepseek})
    assert await asyncio.wait_for(race.next_results(), 1) == [('A', 'LONG')]
    assert not race.finished
    tail.set()
    assert await asyncio.wait_for(race.next_results(), 1) == [('B', 'SHORT')]
    assert race.finished


@pytest.mark.asyncio
async def test_failed_root_does_not_block_other_branch():
    from doxagent.persistent_runtime_v2.fast_race import TradeRace
    async def failed():
        raise RuntimeError('Root unavailable')
    async def sol():
        return 'LONG'
    race = TradeRace({'B': failed, 'A': sol})
    results = await race.next_results()
    while not race.finished:
        results += await race.next_results()
    assert dict(results)['A'] == 'LONG'
    assert isinstance(dict(results)['B'], RuntimeError)


@pytest.mark.parametrize('phase', ['ALL', 'W4'])
def test_direct_light_route_skips_both_model_gates(tmp_path, phase):
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source
    service, journal, clock = light_runtime(tmp_path)
    source = _source().model_copy(update={'message_bus_event_time': clock[0]})
    service.fast_lane_config = FastLaneConfig(True, frozenset({source.snapshot.ticker}),
                                            frozenset({source.source_id}))
    try:
        case = service.execute_message(source, mode='REALTIME', phase=phase)
        assert case.route.primary_route.value == 'W3'
        assert case.w4_status == 'SKIPPED_SOURCE'
        assert case.w1_final.reference_ids == []
        assert not service.responses.calls
        assert case.frozen_inputs['fast_lane']['shadow_only'] is True
        assert service.execute_message(source).case_id == case.case_id
    finally:
        service.close()


@pytest.mark.asyncio
async def test_ready_groups_preserve_six_plus_one_plus_one(tmp_path):
    import json
    from contextlib import closing
    from types import SimpleNamespace

    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
    jobs = SimpleNamespace(store=JobStore(tmp_path), _runtime=SimpleNamespace())
    slots = W3ReadySlots(jobs, LocalWorkspaceStore(tmp_path),
                         SimpleNamespace(w3_ready_sol=6, w3_ready_luna=6), None)
    slots._start_build = lambda *args: None
    try:
        for group, count in [('ordinary', 6), ('fast_sol', 1), ('fast_deepseek', 1)]:
            config = dict(parent_thread_id='parent-' + group, instructions={}, profile=dict(
                model='gpt-6.2-sol', effort='high', provider=None, inventory_group=group))
            key = await slots.configure(config)
            for _ in range(count):
                with closing(jobs.store.connect()) as db, db:
                    db.execute("UPDATE w3_ready_slots SET state='READY' WHERE scope=?", (key,))
                await slots.fill(key)
        with closing(jobs.store.connect()) as db:
            rows = db.execute("SELECT config,count(*) FROM w3_ready_slots WHERE state IN ('READY','BUILDING') GROUP BY scope").fetchall()
        counts = {json.loads(config)['profile']['inventory_group']: n for config, n in rows}
        assert counts == {'ordinary': 6, 'fast_sol': 1, 'fast_deepseek': 1}
        assert len(slots.configs) == 3
        assert sorted(jobs._runtime.w3_ready_targets.values()) == [1, 1, 6]
    finally:
        await slots.close()


@pytest.mark.parametrize('a,b,first', [('NO_TRADE','SHORT','A'), ('LONG','SHORT','B'), ('LONG','NO_TRADE','A')])
def test_real_w3_race_commits_before_tail_and_keeps_winner(tmp_path,a,b,first):
    import asyncio
    import threading
    import time
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source
    from tests.test_w3_v5_contracts import direction
    from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
    service,journal,clock=light_runtime(tmp_path)
    agent=service._w3_agent
    loop=asyncio.new_event_loop()
    thread=threading.Thread(target=loop.run_forever)
    thread.start()
    tail=threading.Event()
    original=agent.run_phase
    async def phase(**kwargs):
        label=kwargs['case'].frozen_inputs.get('fast_lane_branch')
        if kwargs['phase']=='trade_decision':
            if label != first:
                while not tail.is_set(): await asyncio.sleep(.005)
            _,job=original(**kwargs)
            return W3DirectionDecision.model_validate(direction(a if label=='A' else b)),job
        result,job=original(**kwargs)
        if kwargs['phase']=='w3_template':
            job.thread_id='root-'+kwargs['record']['record_id']
        return result,job
    agent._run_phase=phase
    agent._wait_v4=lambda coro,**kw: asyncio.run_coroutine_threadsafe(coro,loop).result(timeout=5)
    service.fast_lane_config=FastLaneConfig(True,frozenset({'MU'}),frozenset({_source().source_id}))
    errors=[]
    try:
        case=service.execute_message(_source().model_copy(update={'message_bus_event_time':clock[0]}))
        def execute():
            try: service.process_pending_effects()
            except Exception as exc: errors.append(exc)
        worker=threading.Thread(target=execute);worker.start()
        if (a if first=='A' else b) != 'NO_TRADE':
            until=time.monotonic()+3
            while time.monotonic()<until and not journal.values('fast_lane_shadow_intents'): time.sleep(.01)
            assert len(journal.values('fast_lane_shadow_intents'))==1, errors
            assert worker.is_alive()
        else:
            time.sleep(.1)
            assert not journal.values('fast_lane_shadow_intents')
        tail.set();worker.join(6)
        assert not worker.is_alive() and not errors
        assert not journal.values('trade_intents')
        outputs=journal.values('fast_lane_shadow_intents')
        assert len(outputs)==1
        expected=(a if first=='A' else b)
        if expected=='NO_TRADE':expected=b if first=='A' else a
        assert outputs[0]['trade']['decision']==expected
        from doxagent.persistent_runtime_v2.w3_execution import W3Execution
        registry=W3Execution(service).registry
        assert registry.stage(case.case_id,'trade_decision:A')['result_json']['decision']==a
        assert registry.stage(case.case_id,'trade_decision:B')['result_json']['decision']==b
        service.process_pending_effects()
        saved=service.repository.get_case(case.case_id)
        assert saved.w3_operations_status=='COMMITTED'
        assert saved.w3_trade_decision['decision']==expected
    finally:
        tail.set();service.close();loop.call_soon_threadsafe(loop.stop);thread.join();loop.close()
