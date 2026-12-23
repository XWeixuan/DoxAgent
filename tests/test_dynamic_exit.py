import json
from pathlib import Path

import pytest

from doxagent.exit_strategy.dynamic import DynamicState, observe
from doxagent.exit_strategy.schema import DynamicExitPolicy
from tests.test_trade_execution import setup as execution_setup

setup = execution_setup


@pytest.mark.parametrize("explicit", [None, "NONE"])
def test_new_live_default_and_explicit_opt_out(tmp_path, explicit):
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal, encode
    from doxagent.trade_execution.capital import CapitalLedger, put
    from doxagent.trade_execution.configuration import ExecutionConfiguration
    from doxagent.trade_execution.repository import ExecutionRepository
    from tests.test_trade_execution import profile

    repo = ExecutionRepository(RuntimeJournal(tmp_path / "default.db"))
    p = profile().model_copy(update=dict(environment="LIVE", expected_account_id="U_TEST"))
    rev = repo.import_profile(p)
    CapitalLedger(repo).allocate("U_TEST", "20000", "initial", "test")
    with repo.transaction() as db:
        put(db, "execution_account_profiles", "LIVE", rev)
        put(
            db,
            "execution_config_desired",
            "NEW",
            dict(
                revision=1,
                configuration=dict(environment="LIVE", exit_strategy=explicit),
                actor="test",
            ),
        )
    service = ExecutionConfiguration(repo.journal)
    service.apply(repo)
    value = service.read("NEW")
    assert value["configuration"]["exit_strategy"] == (explicit or "TBUFFERATR_V2")
    assert value["active"]["ticker_revision"] == value["revision"]


def test_known_halt_rejects_entry_and_dynamic_observation():
    import time

    from doxagent.exit_strategy.market import quote_quality
    from doxagent.trade_execution.strategy import entry_book_ready

    q = dict(
        bid=100,
        ask=100.01,
        bid_size=100,
        ask_size=100,
        market_data_type=1,
        bid_received_mono=1,
        ask_received_mono=1,
        bid_received_at=time.time(),
        ask_received_at=time.time(),
        halted=1,
    )
    assert quote_quality(q, 1, DynamicExitPolicy()) == "EXCHANGE_HALTED"
    assert not entry_book_ready(q, 5)


@pytest.mark.parametrize("selection", ["NONE", "LEGACY_TRAILING", "TBUFFERATR_V1", "TBUFFERATR_V2"])
def test_selection_is_pinned_and_none_does_not_remove_fixed_exit(setup, selection):
    from doxagent.exit_strategy.repository import ExitRepository
    from tests.test_trade_execution import admit

    clock, repo, revision, executor, _ = setup
    admit(
        repo,
        revision,
        config=dict(environment="PAPER", trailing_profit_enabled=True, exit_strategy=selection),
    )
    value = repo.require("executions", "trade:A")
    pin = value["exit_policy_revision"]
    if selection == "NONE":
        assert pin is None
        import asyncio

        from tests.test_trade_execution import run_job

        asyncio.run(run_job(executor, repo, clock, "trade:A:entry"))
        assert repo.require("jobs", "trade:A:exit")["due_at"]
    else:
        policy = ExitRepository(repo.journal).policy(pin)
        assert policy.policy_id == (
            "mfe50_atr2p5_v1"
            if selection == "LEGACY_TRAILING"
            else "tbufferatr_" + selection[-2:].lower()
        )


def step(s, t, pnl=-100, valid=True, version="v2", atr=None):
    return observe(
        s,
        DynamicExitPolicy(policy_id="tbufferatr_" + version),
        utc=10000 + t,
        mono=t,
        pnl=pnl,
        notional=1000,
        atr=atr,
        valid=valid,
        generation=1,
    )


def test_v2_unknown_does_not_erase_and_evidence_expires():
    s = DynamicState()
    for i in range(12):
        step(s, i * 5, valid=i not in {3, 6})
    assert s.requested and s.reason == "DYNAMIC_LOSS"
    old = DynamicState()
    for i in range(10):
        step(old, i * 5, valid=False if i == 9 else True)
    step(old, 150, pnl=0)
    assert not old.requested and sum(x[1] for x in old.loss) == 0


def test_v1_invalid_resets_but_atr_not_required_for_loss():
    s = DynamicState()
    for i in range(12):
        step(s, i * 5, valid=i != 6, version="v1")
    assert not s.requested
    for i in range(12, 19):
        step(s, i * 5, version="v1")
    assert s.requested


def test_v1_contiguous_slow_slots_retain_frozen_sample_count():
    s = DynamicState()
    for i in range(12):
        step(s, i * 6, version="v1")
    assert s.requested


def test_catastrophe_needs_three_fresh_prices():
    s = DynamicState()
    assert not step(s, 0, -300)
    assert not step(s, 5, -300, False)
    assert not step(s, 10, -300)
    assert not step(s, 15, -300)
    assert step(s, 20, -300)


def test_zero_floor_and_durable_reason():
    s = DynamicState()
    for i in range(3):
        step(s, i * 5, 60, atr=1)
    assert s.stop_net == 0
    for i in range(3, 10):
        step(s, i * 5, -10, atr=1)
    assert s.requested and DynamicState.restore(s.durable()).reason == "TRAILING_PROFIT"


def test_partial_fill_revalues_evidence_without_resetting_clock():
    from datetime import UTC, datetime

    from doxagent.exit_strategy.runner import revalue_loss

    s = DynamicState()
    s.loss_started = 0
    s.loss = [(i * 5, True, True) for i in range(12)]
    s.risk_samples = [(i * 5, [90], datetime(2026, 12, 23, tzinfo=UTC)) for i in range(12)]
    value = dict(
        notional=2040,
        first_fill_at="2026-12-23T00:00:00+00:00",
        legs=[dict(quantity=20, cash=-2040, fees=0.5, entry_notional=2040, sign=1)],
    )
    revalue_loss(s, value, DynamicExitPolicy())
    assert len(s.loss) == 12 and all(x[1] for x in s.loss) and s.loss_started == 0
    value["notional"] = 1600
    value["legs"][0].update(cash=-1600, entry_notional=1600)
    revalue_loss(s, value, DynamicExitPolicy())
    assert not any(x[1] for x in s.loss) and s.loss_started == 0


@pytest.mark.parametrize("name", ["CGEM_actual_entry", "BIOA_later_intent_sensitivity"])
def test_real_l1_prefix_v1_golden(name):
    p = Path(__file__).parent / "fixtures/dynamic-exit-l1.json"
    s = DynamicState()
    for x in json.loads(p.read_text(encoding="utf-8"))[name]:
        observe(
            s,
            DynamicExitPolicy(),
            utc=x["at"],
            mono=x["at"],
            pnl=x["net_return"],
            notional=1,
            atr=x["atr_return"],
            valid=x["valid"],
            regular_minutes=0,
            generation=1,
        )
        assert (
            s.stop_net == pytest.approx(x["TbufferATR"]["floor"])
            if x["TbufferATR"]["floor"] is not None
            else s.stop_net is None
        )
        if x["TbufferATR"]["signal"]:
            assert s.requested


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_runner_loss_commit_retry_and_fee_refresh_keep_obligation(setup, version):
    import asyncio
    import sqlite3
    from datetime import timedelta

    from doxagent.exit_strategy.repository import ExitRepository
    from doxagent.exit_strategy.runner import ExitRunner
    from tests.test_exit_strategy import admit
    from tests.test_trade_execution import run_job

    clock, repo, revision, executor, broker = setup
    store = ExitRepository(repo.journal)
    pin = store.import_policy(DynamicExitPolicy(policy_id="tbufferatr_" + version))
    store.bind("DU_TEST", "PAPER", pin, reason="dynamic test")
    admit(repo, revision)
    asyncio.run(run_job(executor, repo, clock, "trade:A:entry"))

    async def run():
        runner = ExitRunner(executor)
        ident = "trade:A"
        key = ident + ":" + ident
        runner.contexts[key] = (broker, broker.contract("MU"))
        runner.seeded.add(ident)
        current = {}
        broker.quote_snapshot = lambda c: current
        broker.release_quote = lambda c, o: None
        initial = clock.value
        original = runner.repository.save_batch
        failed = []

        def save(updates):
            if any(x.get("request_reason") for x in updates) and not failed:
                failed.append(True)
                raise sqlite3.OperationalError("database is locked")
            return original(updates)

        runner.repository.save_batch = save
        try:
            for i in range(14):
                clock.value = initial + timedelta(seconds=i * 5)
                current.update(
                    bid=90,
                    ask=90.01,
                    bid_size=1000,
                    ask_size=1000,
                    market_data_type=1,
                    bid_received_mono=100 + i * 5,
                    ask_received_mono=100 + i * 5,
                    generation=(1, 1),
                )
                if i == 5:
                    fill = repo.fills("trade:A:entry")[0]
                    repo.apply_fee(
                        "DU_TEST", dict(exec_id=fill["exec_id"], commission=0.25, currency="USD")
                    )
                try:
                    await runner.tick(mono=100 + i * 5)
                except sqlite3.OperationalError:
                    pass
            value = store.positions()[0]
            assert failed and value["exit_reason"] == "DYNAMIC_LOSS"
            assert value["phase"] == "EXIT_REQUESTED" and value["stop_net"] is None
            job = repo.require("jobs", "trade:A:exit")
            assert job["exit_requested_at"]
            store.request_exit(ident, "SESSION_CUTOFF")
            assert repo.require("jobs", "trade:A:exit")["id"] == job["id"]
        finally:
            await runner.close()

    asyncio.run(run())
