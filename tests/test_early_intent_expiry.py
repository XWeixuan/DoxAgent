import asyncio

import pytest

from doxagent.trade_execution.executor import Executor
from doxagent.trade_execution.planning import TradingConfig
from doxagent.trade_execution.recovery import ENTRY_QUEUE_EXPIRED, entry_queue_age
from tests.test_closed_runtime_235 import now
from tests.test_trade_groups_capital import open_trade
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_execution import setup as _setup_fixture, admit, run_job

setup_fixture = _setup_fixture


def test_main_early_deadline_survives_restart_without_changing_hedge_budget(tmp_path):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    clock.value = now('2026-12-06T20:59:30')
    open_trade(repo, revision, 'MU', 'early',
               TradingConfig(hedge_enabled=True, margin_index_etf='OTHER'))
    assert not executor.abandon_entry(repo.require('jobs', 'early:entry'))
    assert repo.require('jobs', 'early:entry')['entry_session_end'] == now('2026-12-06T21:00').isoformat()
    clock.value = now('2026-12-06T21:00')
    restored = Executor(repo, broker_factory=lambda *a, **kw: broker)
    # A hedge protecting actual main ownership is not given a 21:00 entry cap.
    hedge = repo.update_job(repo.require('jobs', 'early:hedge:entry'), state='READY')
    assert not restored.abandon_entry(hedge)
    assert not repo.require('jobs', hedge['id']).get('entry_session_end')
    assert restored.abandon_entry(repo.require('jobs', 'early:entry'))
    assert repo.require('executions', 'early')['entry_reason'] == 'EARLY_ENTRY_WINDOW_CLOSED'
    assert entry_queue_age(repo.require('executions', 'early'), clock()) == 30


def test_early_keeps_original_300_second_expiry(tmp_path):
    clock, repo, revision, executor, _ = setup_shared(tmp_path)
    clock.value = now('2026-12-06T18:01')
    open_trade(repo, revision, 'MU', 'early')
    clock.advance(299)
    assert not executor.abandon_entry(repo.require('jobs', 'early:entry'))
    clock.advance(1)
    assert executor.abandon_entry(repo.require('jobs', 'early:entry'))
    assert repo.require('executions', 'early')['entry_reason'] == ENTRY_QUEUE_EXPIRED


@pytest.mark.parametrize('mode', ['unfilled', 'partial'])
def test_early_boundary_cancels_and_reconciles_without_top_up(setup_fixture, mode):
    clock, repo, revision, executor, broker = setup_fixture
    clock.value = now('2026-12-06T20:59:50')
    original = broker.contract
    broker.contract = lambda ticker, exchange='SMART': {
        **original(ticker, exchange), 'trading_hours': '20261206:1800-20261207:2000'}
    admit(repo, revision)
    broker.mode = mode
    asyncio.run(executor.step('trade:A:entry'))
    assert len(broker.sent) == 1
    clock.value = now('2026-12-06T21:00')
    broker.mode = 'unfilled'
    asyncio.run(run_job(executor, repo, clock, 'trade:A:entry'))
    assert len(broker.sent) == 1 and len(broker.cancels) == 1
    execution = repo.require('executions', 'trade:A')
    assert execution['entry_reason'] == 'EARLY_ENTRY_WINDOW_CLOSED'
    if mode == 'partial':
        assert execution['entry_result'] == 'PARTIAL_FILLED'
        assert repo.require('jobs', 'trade:A:exit')['state'] == 'READY'
        assert repo.require('lots', 'trade:A')['remaining_qty'] > 0
