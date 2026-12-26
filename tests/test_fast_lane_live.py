import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from doxagent.persistent_runtime_v2.fast_execution import FastW3Execution
from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
from doxagent.persistent_runtime_v2.fast_race import TradeRace
from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
from doxagent.persistent_runtime_v2.w3 import W3Error
from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
from doxagent.persistent_runtime_v2.w3_execution import W3Execution
from tests.test_w3_v5_contracts import direction
from tests.test_w3_v5_execution import setup_case


def live_case(tmp_path):
    service, journal, agent, case, clock = setup_case(tmp_path, action='LONG')
    case.frozen_inputs['fast_lane'] = dict(shadow_only=False, deadline_at=None)
    service.repository.save_case(case)
    return service, journal, agent, case, clock


def test_cutover_does_not_promote_old_shadow_case(tmp_path):
    service, journal, _, case, _ = live_case(tmp_path)
    try:
        case.frozen_inputs['fast_lane'] = FastLaneConfig(shadow_only=True).freeze(case.source.published_at, journal.clock())
        trade, _ = W3Execution(service)._trade_record(case, W3DirectionDecision.model_validate(direction('LONG')))
        output = TradeOutputService(journal)
        assert output.record(case, trade) == 'FAST_LANE_SHADOW'
        service.fast_lane_config = FastLaneConfig(enabled=True, shadow_only=False)
        assert output.record(case, trade) == 'FAST_LANE_SHADOW'
        assert not journal.values('trade_intents')
        assert len(journal.values('fast_lane_shadow_intents')) == 1
        assert service.fast_lane_config.freeze(case.source.published_at, journal.clock())['shadow_only'] is False
    finally:
        service.close()


def test_live_deadline_uses_existing_nonready_intent_disposition(tmp_path):
    service, journal, _, case, _ = live_case(tmp_path)
    try:
        case.frozen_inputs['fast_lane']['deadline_at'] = (journal.clock()-timedelta(seconds=1)).isoformat()
        trade, _ = W3Execution(service)._trade_record(case, W3DirectionDecision.model_validate(direction('LONG')))
        assert TradeOutputService(journal).record(case, trade) == 'FAST_LANE_EXPIRED'
        assert journal.values('trade_intents')[0]['status'] == 'FAST_LANE_EXPIRED'
        assert not journal.values('fast_lane_shadow_intents')
    finally:
        service.close()


@pytest.mark.asyncio
async def test_two_failed_branches_close_race_without_intent_or_redispatch(tmp_path, monkeypatch):
    service, journal, agent, case, _ = live_case(tmp_path)
    execution = W3Execution(service)
    fast = FastW3Execution(execution)
    execution.registry.begin_stage(case.case_id, 'trade_decision')
    for label in ('A', 'B'):
        execution.registry.begin_stage(case.case_id, 'trade_decision:'+label)
    async def failed(error):
        raise error
    race = TradeRace({'A': lambda: failed(TimeoutError('original timeout')),
                      'B': lambda: failed(ValueError('invalid structured output'))})
    state = dict(race=race, records={})
    agent._fast_races = {case.case_id: state}
    try:
        await asyncio.gather(*race.tasks.values())
        with pytest.raises(W3Error) as error:
            fast._consume(case.case_id, state, lambda: list(race.completed))
        assert error.value.code == 'fast_no_valid_result'
        assert not journal.values('trade_intents') and not race.completed
        assert case.case_id not in agent._fast_races
        def unexpected(*args, **kwargs):
            pytest.fail('failed branch attempted another model request')
        monkeypatch.setattr(fast, '_phase', unexpected)
        for label in ('A', 'B'):
            assert execution.registry.stage(case.case_id, 'trade_decision:'+label)['status']=='FAILED'
            with pytest.raises(W3Error) as recovered:
                phase = 'trade_decision:' + label
                await fast._branch(case, label, dict(records={}, stages={
                    phase: execution.registry.stage(case.case_id, phase)}))
            assert recovered.value.code == 'fast_branch_failed'
    finally:
        service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('winner', ['A','B'])
async def test_commit_failure_retries_same_completion_without_repeating_model(tmp_path, monkeypatch, winner):
    service, journal, agent, case, _ = live_case(tmp_path)
    execution = W3Execution(service)
    fast = FastW3Execution(execution)
    registry = execution.registry
    registry.begin_stage(case.case_id, 'trade_decision')
    records = {}
    for label in ('A','B'):
        phase = 'trade_decision:'+label
        registry.begin_stage(case.case_id, phase)
        record = registry.create_case(ticker=case.ticker, case_id=case.case_id, compatibility='test',
            parent_id='root-'+label, accepted_at=journal.clock(), stage_key=phase)
        registry.set_thread(record['record_id'], 'thread-'+label)
        records[label] = {**record, 'thread_id':'thread-'+label}
    tail = asyncio.Event()
    calls = []
    async def branch(label):
        calls.append(label)
        if label != winner:
            await tail.wait()
        return W3DirectionDecision.model_validate(direction('LONG' if label==winner else 'SHORT')), SimpleNamespace(job_id='job-'+label, thread_id='thread-'+label)
    race = TradeRace({label:lambda label=label:branch(label) for label in ('A','B')})
    state = dict(race=race,records=records)
    agent._fast_races = {case.case_id:state}
    monkeypatch.setattr(fast, '_next', lambda *args: None)
    acks = []
    monkeypatch.setattr(execution, '_queue_ack', lambda ids:acks.extend(ids))
    original = TradeOutputService.record_in_transaction
    def blocked(*args, **kwargs):
        raise sqlite3.OperationalError('database is locked')
    try:
        values = await race.next_results()
        monkeypatch.setattr(TradeOutputService, 'record_in_transaction', blocked)
        with pytest.raises(sqlite3.OperationalError):
            fast._consume(case.case_id, state, lambda: values)
        assert not journal.values('trade_intents')
        assert registry.stage(case.case_id,'trade_decision:'+winner)['result_json'] is None
        assert await race.next_results() == values
        monkeypatch.setattr(TradeOutputService, 'record_in_transaction', original)
        fast._consume(case.case_id,state,lambda:values)
        assert journal.values('trade_intents')[0]['trade']['decision']=='LONG'
        assert not race.completed
        if winner=='B':
            assert journal.get('w3_resident_release','job-B') is True
            assert acks.count('job-B') == 1
        tail.set()
        values = await race.next_results()
        fast._consume(case.case_id,state,lambda:values)
        assert len(journal.values('trade_intents'))==1
        assert journal.values('trade_intents')[0]['trade']['decision']=='LONG'
        assert sorted(calls)==['A','B']
        assert case.case_id not in agent._fast_races
        # A fresh coordinator reattaches durable branch results after restart;
        # it must not send another model request or replace the committed winner.
        restored = dict(records={}, stages={
            phase: registry.stage(case.case_id, phase)
            for phase in ('trade_decision:A', 'trade_decision:B')})
        def unexpected(*args, **kwargs):
            pytest.fail('saved Fast result attempted another model request')
        monkeypatch.setattr(agent, 'prepare_case', unexpected)
        monkeypatch.setattr(fast, '_phase', unexpected)
        for label in ('A', 'B'):
            result, job = await fast._branch(case, label, restored)
            assert result.decision == ('LONG' if label==winner else 'SHORT')
            assert job.job_id == 'job-'+label
        assert registry.stage(case.case_id,'trade_decision')['result_json']['decision']=='LONG'
    finally:
        tail.set()
        await asyncio.gather(*race.tasks.values(),return_exceptions=True)
        service.close()


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("version",[1,2])
def test_live_output_delivery_intake_broker_and_duplicate_group_use_existing_chain(tmp_path, fast, version):
    from doxagent.trade_execution.capital import CapitalLedger
    from doxagent.trade_execution.configuration import ExecutionConfiguration
    from doxagent.trade_execution.executor import Executor
    from doxagent.trade_execution.intake import ExecutionIntake
    from doxagent.trade_execution.repository import ExecutionRepository
    from doxagent.trade_execution.schema import Strategy
    from doxagent.v2_control.repository import ControlRepository
    from tests.test_trade_execution import Clock, profile, run_job
    from tests.test_trade_execution_shared_equity import PortfolioBroker
    from tests.v2_backend.test_control import start
    service, journal, _, case, _ = live_case(tmp_path)
    if not fast:
        case.frozen_inputs.pop('fast_lane', None)
    clock = Clock();clock.value = datetime(2026,10,9,14,tzinfo=UTC);journal.clock = clock
    case.trading_date = clock().date()
    case.market_trade_date = None
    case.source = case.source.model_copy(update={'message_bus_event_time':clock(), 'published_at':clock()})
    repo = ExecutionRepository(journal)
    revision = repo.import_profile(profile(strategy=Strategy()))
    CapitalLedger(repo).allocate('DU_TEST','20000','initial','test')
    control = ControlRepository(journal);control.migrate()
    control.bind('*','PAPER_TRADING',revision);start(control,'PAPER_TRADING')
    ExecutionConfiguration(journal).apply(repo)
    control.admit(case.case_id,case.ticker)
    if version==2:
        repo.select_version(revision,2,"new entries",fast_settle=["SMART/RTH"])
    broker_holder = []
    def factory(p,**kwargs):
        broker = PortfolioBroker(p,**kwargs);broker.clock=clock;broker_holder.append(broker)
        if version==2:
            broker.connection_generation=1
            sink=broker.sink
            def emit(kind,v):
                if kind=="order":
                    v=dict(v,perm_id=v["order_id"]+1000,source="status",connection_generation=1)
                sink(kind,v)
            broker.sink=emit
            broker.what_if=lambda *a,**kw:dict(status="VALIDATED",rows=[dict(
                initial_margin_change="500",maintenance_margin_change="400",equity_with_loan_change="-2")])
        return broker
    executor = Executor(repo,broker_factory=factory)
    output = TradeOutputService(journal)
    try:
        decision = W3DirectionDecision.model_validate(direction('LONG'))
        trade,_ = W3Execution(service)._trade_record(case,decision)
        assert output.record(case,trade)=='READY'
        intent = journal.values('trade_intents')[0]
        assert intent["execution_version"]==version
        if version==2:
            repo.select_version(revision,1,"rollback before delivery")
        assert intent['execution_pin']['revision']==revision
        assert intent['audit_context']['account']=='DU_TEST'
        assert intent['runtime_mode'] == 'REALTIME'
        assert intent['w3_contract_version'] == case.w3_contract_version
        intake = ExecutionIntake(journal)
        assert asyncio.run(output.deliver(intake))==1
        assert asyncio.run(output.deliver(intake))==0
        asyncio.run(run_job(executor,repo,clock,'trade:'+case.case_id+':entry'))
        broker = broker_holder[0]
        assert len(broker.sent)==1, (repo.require('jobs','trade:'+case.case_id+':entry'), repo.require('executions','trade:'+case.case_id))
        assert repo.require('executions','trade:'+case.case_id)['entry_result']=='FILLED'
        assert output.record(case,trade)=='EXECUTION_ACCEPTED'
        duplicate = case.model_copy(update={'case_id':case.case_id+'-other-source'})
        control.admit(duplicate.case_id,case.ticker)
        duplicate_trade,_=W3Execution(service)._trade_record(duplicate,decision)
        assert output.record(duplicate,duplicate_trade)=='READY'
        assert asyncio.run(output.deliver(intake))==1
        blocked = repo.require('executions','trade:'+duplicate.case_id)
        assert blocked["execution_version"]==1
        assert blocked['entry_reason']=='TICKER_ACTIVE_GROUP'
        assert len(broker.sent)==1
        opposite = case.model_copy(update={'case_id': case.case_id + '-reverse'})
        control.admit(opposite.case_id, case.ticker)
        reverse_decision = W3DirectionDecision.model_validate(direction('SHORT'))
        reverse_trade, _ = W3Execution(service)._trade_record(opposite, reverse_decision)
        assert output.record(opposite, reverse_trade) == 'READY'
        assert asyncio.run(output.deliver(intake)) == 1
        signal = repo.require('executions', 'trade:' + opposite.case_id)
        assert signal['intent_action']['kind'] == 'EXIT_EXISTING_GROUP'
        assert not repo.get('jobs', signal['id'] + ':entry')
        assert len(broker.sent) == 1
        asyncio.run(run_job(executor, repo, clock, 'trade:' + case.case_id + ':exit'))
        assert repo.require('executions', 'trade:' + case.case_id)['group_state'] == 'CLOSED'
        assert len(broker.sent) == 2
    finally:
        service.close()
