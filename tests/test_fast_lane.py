"""No network: route scope, frozen output permission and independent model racing."""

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
    race.acknowledge('A')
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


@pytest.mark.parametrize('deferred', [False, True])
@pytest.mark.parametrize('shadow', [True, False])
@pytest.mark.parametrize('a,b,first', [('NO_TRADE','SHORT','A'), ('LONG','SHORT','B'), ('LONG','NO_TRADE','A'),
    ('ROOT_ERROR','LONG','A'), ('SHORT','ROOT_ERROR','B'),
    ('ROOT_LONG','SHORT','B'), ('LONG','ROOT_SHORT','A'),
    ('NO_TRADE','NO_TRADE','A'), ('ROOT_ERROR','NO_TRADE','A')])
def test_real_w3_race_commits_before_tail_and_keeps_winner(tmp_path,a,b,first,deferred,shadow):
    import asyncio
    import threading
    import time

    from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source
    from tests.test_w3_v5_contracts import direction
    service,journal,clock=light_runtime(tmp_path)
    agent=service._w3_agent
    loop=asyncio.new_event_loop()
    thread=threading.Thread(target=loop.run_forever)
    thread.start()
    tail=threading.Event()
    original=agent.run_phase
    operations_threads=[]
    async def phase(**kwargs):
        label=kwargs['case'].frozen_inputs.get('fast_lane_branch')
        if kwargs['phase']=='w3_template' and (a if label=='A' else b)=='ROOT_ERROR':
            raise RuntimeError('injected independent Root failure')
        if kwargs['phase']=='w3_template' and (a if label=='A' else b) in {'ROOT_LONG','ROOT_SHORT'}:
            while not tail.is_set(): await asyncio.sleep(.005)
        if kwargs['phase']=='trade_decision':
            if label != first:
                while not tail.is_set(): await asyncio.sleep(.005)
            _,job=original(**kwargs)
            return W3DirectionDecision.model_validate(direction((a if label=='A' else b).removeprefix('ROOT_'))),job
        result,job=original(**kwargs)
        if kwargs['phase']=='w3_template':
            job.thread_id='root-'+kwargs['record']['record_id']
        return result,job
    def observed(**kwargs):
        if kwargs['phase']=='post_decision_operations':
            operations_threads.append(kwargs['record']['thread_id'])
            from doxagent.persistent_runtime_v2.w3_models import execution_profile
            assert execution_profile(kwargs['case'],phase=kwargs['phase'])['model']=='gpt-6-luna'
            assert execution_profile(kwargs['case'],phase=kwargs['phase'])['effort']=='max'
        return original(**kwargs)
    agent.run_phase=observed
    agent._run_phase=phase
    agent._wait_v4=lambda coro,**kw: asyncio.run_coroutine_threadsafe(coro,loop).result(timeout=5)
    if deferred:
        from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner, W3ExecutionEnvironment
        agent._loop=loop
        agent._journal=journal
        agent._closed=False
        agent._pending_v4={}
        agent._pending_v4_lock=threading.Lock()
        agent._timeout_seconds=5
        agent.environment=W3ExecutionEnvironment()
        agent._wait_v4=CodexW3AgentRunner._wait_v4.__get__(agent)
    service.fast_lane_config=FastLaneConfig(True,frozenset({'MU'}),frozenset({_source().source_id}),shadow_only=shadow)
    namespace = 'fast_lane_shadow_intents' if shadow else 'trade_intents'
    errors=[]
    try:
        case=service.execute_message(_source().model_copy(update={'message_bus_event_time':clock[0]}))
        def execute():
            try:
                service.dispatch_pending_effects() if deferred else service.process_pending_effects()
            except Exception as exc: errors.append(exc)
        worker=threading.Thread(target=execute);worker.start()
        if (a if first=='A' else b) not in {'NO_TRADE','ROOT_ERROR'}:
            until=time.monotonic()+3
            while time.monotonic()<until and not journal.values(namespace): time.sleep(.01)
            assert len(journal.values(namespace))==1, errors
            assert service.realtime_w3_active() if deferred else worker.is_alive()
            if first=='B':
                from doxagent.persistent_runtime_v2.w3_execution import W3Execution
                registry=W3Execution(service).registry
                until=time.monotonic()+2
                while time.monotonic()<until:
                    saved=registry.stage(case.case_id,'trade_decision:B')
                    if saved.get('worker_job_id') and journal.get('w3_resident_release',saved['worker_job_id']):
                        break
                    time.sleep(.01)
                assert journal.get('w3_resident_release',saved['worker_job_id']) is True
                assert not tail.is_set()  # A is still blocked, B is already releasable.
        else:
            time.sleep(.1)
            assert not journal.values(namespace)
        tail.set();worker.join(6)
        if deferred:
            until=time.monotonic()+6
            while service.realtime_w3_active() and time.monotonic()<until: time.sleep(.01)
            assert not service.realtime_w3_active()
        assert not worker.is_alive() and not errors
        assert not journal.values('trade_intents' if shadow else 'fast_lane_shadow_intents')
        outputs=journal.values(namespace)
        expected=(a if first=='A' else b)
        if expected in {'NO_TRADE','ROOT_ERROR'}:expected=b if first=='A' else a
        assert len(outputs)==(0 if expected=='NO_TRADE' else 1)
        if outputs:
            assert outputs[0]['trade']['decision']==expected
        from doxagent.persistent_runtime_v2.w3_execution import W3Execution
        registry=W3Execution(service).registry
        for label,decision in [('A',a),('B',b)]:
            saved_stage=registry.stage(case.case_id,'trade_decision:'+label)
            if decision=='ROOT_ERROR':
                assert saved_stage['status']=='FAILED'
            else:
                assert saved_stage['result_json']['decision']==decision.removeprefix('ROOT_')
        service.process_pending_effects()
        saved=service.repository.get_case(case.case_id)
        assert saved.w3_operations_status==('FAILED' if a=='ROOT_ERROR' else 'COMMITTED')
        assert saved.w3_trade_decision['decision']==expected
        if a=='ROOT_ERROR':
            assert registry.owned(case.case_id) is None
        if a!='ROOT_ERROR':
            assert operations_threads==[registry.stage(case.case_id,'trade_decision:A')['thread_id']]
    finally:
        tail.set();service.close();loop.call_soon_threadsafe(loop.stop);thread.join();loop.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['w3_template','trade_decision'])
async def test_deepseek_sdk_identity_tools_and_provider_are_explicit(tmp_path, monkeypatch, phase):
    import json
    from pathlib import Path

    from openai_codex import CodexConfig

    from tests.test_w3_ibkr_permissions import (
        CodexPersistentRuntimeAgentRole,
        CodexPersistentRuntimeNode,
        DoxAgentSettings,
        OpenAICodexRuntime,
        WorkerRunRequest,
        _AsyncSdkClient,
    )
    sdk=_AsyncSdkClient()
    monkeypatch.setattr('doxagent.codex_worker.sdk_runtime.AsyncCodex',lambda *a,**kw:sdk)
    (tmp_path/'manifest.json').write_text(json.dumps(dict(w3_lean_harness_v1=True,
        w3_business_guidance_v2=True,fast_lane_openrouter_v1=True)))
    runtime=OpenAICodexRuntime(config=CodexConfig(codex_bin=str(tmp_path/'codex')),
        settings=DoxAgentSettings(_env_file=None),capability_secret='s'*32,container_isolated=True)
    request=WorkerRunRequest(workflow_version='persistent_runtime_w3_v1',research_lane='persistent_runtime',
        run_id='fast',ticker='IVA',node=CodexPersistentRuntimeNode.W3,
        agent_role=CodexPersistentRuntimeAgentRole.W3,attempt_id='test',prompt='test',
        output_schema={'type':'object'},task_phase=phase,model='deepseek/deepseek-v4.1-flash-1017',
        model_provider='dox_openrouter_fast',effort='high',read_only=True,
        data_mcp_enabled=False,research_assets_mcp_enabled=False,web_search_mode='live',
        w3_harness_profile='w3-lean-v2',w3_entry_version='w3-entry-v6',allow_subagents=False,max_subagents=0)
    await runtime.start(request,tmp_path)
    cfg=sdk.thread_start_kwargs['config']
    assert sdk.thread_start_kwargs['model']==request.model
    assert sdk.thread_start_kwargs['model_provider']==request.model_provider
    provider = 'model_providers.dox_openrouter_fast.'
    assert cfg[provider+'wire_api'] == 'responses'
    assert cfg[provider+'request_max_retries'] == cfg[provider+'stream_max_retries'] == 0
    assert cfg[provider+'base_url'] == 'https://openrouter.ai/api/v1'
    assert cfg['web_search']=='live' and cfg['mcp_servers.w3_research.enabled'] is False
    assert not cfg['features.fast_mode'] and cfg['service_tier']=='default'
    catalog=json.loads(Path(cfg['model_catalog_json']).read_text())
    assert catalog['models'][0]['slug']==request.model
    assert catalog['models'][0]['tool_mode']=='direct'


@pytest.mark.asyncio
async def test_deepseek_ready_does_not_wait_for_disabled_research(tmp_path):
    import asyncio
    from contextlib import closing
    from types import SimpleNamespace

    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.thread_lifecycle import WorkerThreadLifecycle
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore

    resident=SimpleNamespace(thread_id='child', identity='deepseek-capsule',healthy=True,process=SimpleNamespace(returncode=None))
    class Runtime:
        pool=[resident]
        async def prepare_fork(self,request,cwd,parent):
            assert request.research_assets_mcp_enabled is False
            assert request.model_provider=='dox_openrouter_fast'
            return 'child'
    workspace=LocalWorkspaceStore(tmp_path)
    jobs=SimpleNamespace(store=JobStore(tmp_path),_runtime=Runtime(),_startup=asyncio.Semaphore(3))
    jobs.thread_lifecycle=WorkerThreadLifecycle(jobs,workspace)
    with closing(jobs.store.connect()) as db,db:
        db.execute("INSERT INTO w3_thread_registry VALUES('parent','TEMPLATE',NULL,'mother','ACTIVE')")
    slots=W3ReadySlots(jobs,workspace,SimpleNamespace(w3_ready_sol=6,w3_ready_luna=6),SimpleNamespace(ready={}))
    try:
        key=await slots.configure(dict(parent_thread_id='parent',instructions={},profile=dict(
            model='deepseek/deepseek-v4.1-flash-1017',provider='dox_openrouter_fast',effort='high',
            inventory_group='fast_deepseek',research_assets_mcp_enabled='false')))
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        with closing(jobs.store.connect()) as db:
            assert tuple(db.execute("SELECT state,capsule_id FROM w3_ready_slots WHERE scope=?",(key,)).fetchone())==('READY','deepseek-capsule')
        assert resident.ready_slot
    finally:
        await slots.close()
        await jobs.thread_lifecycle.close()


@pytest.mark.asyncio
async def test_fast_provider_failure_cannot_pause_the_other_or_ordinary_workflow(tmp_path):
    from datetime import timedelta

    from doxagent.persistent_runtime_v2.worker_receipts import ReceiptWorker
    from tests.test_w3_provider_recovery import fixture
    now,journal,worker,request=fixture(tmp_path)
    pause=dict(job_id='ordinary-pause',until=(now[0]+timedelta(seconds=900)).isoformat())
    journal.set('w3_provider_pause','codex',pause)
    worker.error='usage_limit_exceeded'
    failed=await ReceiptWorker(worker,journal,'fast-B',case_id='B',isolated_provider=True).run(request)
    assert failed.status=='failed'
    worker.error=None
    assert (await ReceiptWorker(worker,journal,'fast-A',case_id='A',isolated_provider=True).run(request)).status=='succeeded'
    assert journal.get('w3_provider_pause','codex')==pause


@pytest.mark.parametrize('branch',['A','B'])
def test_full_mode_does_not_prepare_fast_roots(tmp_path,branch):
    from dataclasses import replace

    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from doxagent.running_mode import RunningMode
    from tests.test_lightweight_runtime import light_runtime
    service,journal,clock=light_runtime(tmp_path)
    original=service.input_snapshot_loader
    service.input_snapshot_loader=lambda ticker:replace(original(ticker),running_mode=RunningMode.FULL)
    try:
        W3Execution(service).prepare_public('MU',fast_branch=branch)
        assert not service._w3_agent.calls
    finally:
        service.close()


def test_deepseek_tool_projection_keeps_following_business_sections():
    from types import SimpleNamespace

    from doxagent.persistent_runtime_v2.fast_lane import branch_case
    case=SimpleNamespace(frozen_inputs={'w3_assets':{'w3/trade.md':
        'business before\n## 工具操作约定\nResearch MCP command\n# Later business\nkeep this as-of rule\n'}})
    projected=branch_case(case,'B').frozen_inputs['w3_assets']['w3/trade.md']
    assert 'business before' in projected and 'keep this as-of rule' in projected
    assert 'Research MCP command' not in projected


@pytest.mark.asyncio
@pytest.mark.parametrize('group',['fast_sol','fast_deepseek'])
async def test_only_speculative_fast_stock_waits_for_realtime_jobs(tmp_path,group):
    from contextlib import closing
    from types import SimpleNamespace

    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
    jobs=SimpleNamespace(store=JobStore(tmp_path),_runtime=SimpleNamespace(),_active_lanes={'normal':'realtime'})
    slots=W3ReadySlots(jobs,LocalWorkspaceStore(tmp_path),SimpleNamespace(w3_ready_sol=6,w3_ready_luna=6),None)
    slots._start_build=lambda *args:None
    try:
        config=dict(parent_thread_id='root',instructions={},profile=dict(model='gpt-6.2-sol',effort='high',provider=None,inventory_group=group))
        key=await slots.configure(config)
        await slots.configure({**config,'profile':{**config['profile'],'inventory_group':'ordinary'}})
        with closing(jobs.store.connect()) as db:
            assert db.execute('SELECT count(*) FROM w3_ready_slots WHERE scope=?',(key,)).fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM w3_ready_slots').fetchone()[0]==1
        jobs._active_lanes.clear()
        await slots.fill(key)  # The existing maintenance retry restores the exclusive target.
        with closing(jobs.store.connect()) as db:
            assert db.execute('SELECT count(*) FROM w3_ready_slots WHERE scope=?',(key,)).fetchone()[0]==1
    finally:
        await slots.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('group',['ordinary','fast_sol','fast_deepseek'])
async def test_live_cold_claim_never_waits_for_speculative_refill(tmp_path,group):
    from types import SimpleNamespace

    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
    jobs=SimpleNamespace(store=JobStore(tmp_path),_runtime=SimpleNamespace(),_active_lanes={'normal':'realtime'})
    slots=W3ReadySlots(jobs,LocalWorkspaceStore(tmp_path),SimpleNamespace(),None)
    config=dict(profile=dict(inventory_group=group))
    built=[];refilled=[]
    slots._completed_binding=lambda *args:None
    slots._claim=lambda *args:({'thread_id':None,'slot_id':'private','status':'CREATING'},config)
    slots._start_build=lambda *args:built.append(args)
    slots._schedule_fill=lambda key:refilled.append(key)
    async def handoff(*args):pass
    slots._handoff_private=handoff
    try:
        result=await slots.claim(dict(parent_thread_id='root',profile=config['profile']))
        assert result['status']=='CREATING' and len(built)==1
        assert len(refilled)==(1 if group=='ordinary' else 0)
    finally:
        await slots.close()
