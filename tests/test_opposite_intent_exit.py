"""Real ledger/state-machine regressions with the existing simulated broker only."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest

from doxagent.exit_strategy.repository import ExitRepository
from doxagent.trade_execution import management
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.intake import ExecutionIntake
from doxagent.trade_execution.opposite_exit import LOCKED, LOCKS, entry_lock, lock_key
from doxagent.trade_execution.repository import ExecutionRepository
from doxagent.trade_execution.schema import Strategy
from tests.test_trade_execution import profile, run_job
from tests.test_trade_execution_shared_equity import setup_shared


def intent(repo, revision, identity, *, ticker="MU", direction="LONG", **updates):
    value = dict(
        intent_id=identity,
        case_id="case:" + identity,
        ticker=ticker,
        status="READY",
        runtime_mode="REALTIME",
        w3_contract_version="persistent-runtime.w3.v6",
        released_at=repo.journal.clock().isoformat(),
        expires_at=(repo.journal.clock() + timedelta(hours=12)).isoformat(),
        trade={"decision": direction, "w3_trade_decision": {"decision": direction}},
        audit_context=dict(
            version=1,
            decision_at=repo.journal.clock().isoformat(),
            environment="PAPER",
            account="DU_TEST",
            title=identity,
        ),
        execution_pin={"revision": revision, "profile": repo.profile_payload(revision)},
    )
    value.update(updates)
    return value


def admit(repo, revision, identity, **kwargs):
    value = intent(repo, revision, identity, **kwargs)
    repo.admit(value)
    return value


def opened(tmp_path, *, direction="LONG", hedge=False, trailing=False):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.symbols = {**broker.symbols, "TQQQ": 5}
    broker.prices["TQQQ"] = Decimal(50)
    config = dict(
        environment="PAPER",
        hedge_enabled=hedge,
        margin_index_etf="TQQQ",
        trailing_profit_enabled=trailing,
    )
    admit(repo, revision, "main", direction=direction, trading_config=config)
    asyncio.run(run_job(executor, repo, clock, "main:entry"))
    if hedge:
        asyncio.run(run_job(executor, repo, clock, "main:hedge:entry"))
    return clock, repo, revision, executor, broker


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("hedge", [False, True])
def test_opposite_closes_only_original_group_and_locks_independent_cases(
    tmp_path, direction, hedge
):
    clock, repo, revision, executor, broker = opened(tmp_path, direction=direction, hedge=hedge)
    before = len(broker.sent)
    original = repo.require("lots", "main")["remaining_qty"]
    signal = admit(repo, revision, "reverse", direction="SHORT" if direction == "LONG" else "LONG")
    action = repo.require("executions", "reverse")
    assert action["intent_action"]["kind"] == "EXIT_EXISTING_GROUP"
    assert action["intent_action"]["target_execution_id"] == "main"
    assert not repo.get("jobs", "reverse:entry")
    assert not repo.get("lots", "reverse")
    assert len(broker.sent) == before  # durable request, not a bypass broker call
    assert repo.require("lots", "main")["remaining_qty"] == original
    assert repo.require("executions", "main")["group_state"] == "CLOSING"
    if hedge:
        asyncio.run(executor.step("main:hedge:exit"))
        assert len(broker.sent) == before  # MAIN must be flat first
    asyncio.run(run_job(executor, repo, clock, "main:exit"))
    if hedge:
        asyncio.run(run_job(executor, repo, clock, "main:hedge:exit"))
    assert repo.require("executions", "main")["group_state"] == "CLOSED"
    assert not any(Decimal(q) for q in broker.positions.values())
    for side in ["LONG", "SHORT"]:
        admit(repo, revision, "independent:" + side, direction=side)
        blocked = repo.require("executions", "independent:" + side)
        assert blocked["entry_reason"] == LOCKED
        assert not repo.get("jobs", blocked["id"] + ":entry")
    repo = ExecutionRepository(repo.journal)  # restart does not release cycle lock
    receipt = repo.admit(signal)
    assert receipt == asyncio.run(ExecutionIntake(repo.journal).reconcile(signal["intent_id"]))
    assert receipt["intent_action"]["kind"] == "EXIT_EXISTING_GROUP"
    assert repo.require("executions", "reverse")["intent_action"] == action["intent_action"]
    with repo.transaction(write=False) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM runtime_values WHERE namespace=?", (LOCKS,)
            ).fetchone()[0]
            == 1
        )


def test_same_direction_and_closed_selection_do_not_trigger_exit(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    admit(repo, revision, "same")
    admit(repo, revision, "closed", direction="SHORT", runtime_mode="CLOSED", selection_id="s")
    assert repo.require("executions", "same")["entry_reason"] == "TICKER_ACTIVE_GROUP"
    assert repo.require("executions", "closed")["entry_reason"] == "TICKER_ACTIVE_GROUP"
    assert not repo.require("executions", "main").get("exit_requested_at")


def test_late_locked_signal_does_not_become_next_cycle_entry(tmp_path):
    clock, repo, revision, executor, _ = opened(tmp_path)
    admit(repo, revision, "reverse", direction="SHORT")
    asyncio.run(run_job(executor, repo, clock, "main:exit"))
    cutoff = datetime.fromisoformat(
        repo.require("executions", "reverse")["signal_cycle"]["exit_at"]
    )
    clock.value = cutoff - timedelta(seconds=1)
    queued = intent(repo, revision, "queued", direction="SHORT")
    clock.value = cutoff + timedelta(seconds=1)
    repo.admit(queued)
    assert repo.require("executions", "queued")["entry_reason"] == LOCKED
    admit(repo, revision, "new-cycle", direction="SHORT")
    assert repo.require("jobs", "new-cycle:entry")["state"] == "READY"
    repo.admit(queued)
    assert repo.require("executions", "queued")["entry_reason"] == LOCKED


@pytest.mark.parametrize("stale", ["expiry", "queue"])
def test_stale_reverse_is_consumed_without_touching_target_or_creating_lock(tmp_path, stale):
    clock, repo, revision, _, _ = opened(tmp_path)
    value = intent(repo, revision, "stale", direction="SHORT")
    value["expires_at" if stale == "expiry" else "released_at"] = (
        clock() - timedelta(seconds=1 if stale == "expiry" else 301)
    ).isoformat()
    repo.admit(value)
    assert repo.require("executions", "stale")["entry_reason"] == (
        "EXPIRED_SEMANTIC_DAY" if stale == "expiry" else "ENTRY_QUEUE_AGE_EXCEEDED"
    )
    assert not repo.require("executions", "main").get("exit_requested_at")
    with repo.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM runtime_values WHERE namespace=?", (LOCKS,)).fetchone()


def test_failed_exit_is_not_resumed_or_cycle_locked(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    repo.finish(repo.require("jobs", "main:exit"), "BROKER_REJECTED")
    admit(repo, revision, "reverse", direction="SHORT")
    assert repo.require("executions", "reverse")["entry_reason"] == "FAILED_EXIT_REQUIRES_REVIEW"
    assert repo.require("jobs", "main:exit")["state"] == "FAILED"
    with repo.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM runtime_values WHERE namespace=?", (LOCKS,)).fetchone()


def test_failed_latch_is_respected_even_if_job_projection_is_missing(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    repo.finish(repo.require("jobs", "main:exit"), "BROKER_REJECTED")
    with repo.transaction() as db:
        db.execute("DELETE FROM te_jobs WHERE id='main:exit'")
    admit(repo, revision, "reverse", direction="SHORT")
    assert repo.require("executions", "reverse")["entry_reason"] == "FAILED_EXIT_REQUIRES_REVIEW"
    with repo.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM runtime_values WHERE namespace=?", (LOCKS,)).fetchone()


def test_opposite_joins_manual_exit_without_repricing_or_resetting_active_deadline(tmp_path):
    clock, repo, revision, executor, broker = opened(tmp_path, hedge=True)
    request = dict(
        action="EARLY_EXIT",
        request_id="manual",
        execution_id="main",
        account="DU_TEST",
        actor="operator",
        reason="authorized",
        exit_pricing={"mode": "MIDPOINT"},
    )
    management.submit(repo, request)
    management.apply(repo, repo.journal.get(management.PENDING, "manual"))
    broker.mode = "unfilled"
    asyncio.run(executor.step("main:exit"))
    before = repo.require("jobs", "main:exit")
    sent = len(broker.sent)
    admit(repo, revision, "reverse", direction="SHORT")
    after = repo.require("jobs", "main:exit")
    assert after["state"] == before["state"]
    assert after["due_at"] == before["due_at"]
    assert after["exit_reason"] == "MANUAL_EARLY_EXIT"
    assert repo.require("executions", "main")["manual_exit_pricing"] == {"mode": "MIDPOINT"}
    assert len(broker.sent) == sent


def test_opposite_joins_an_already_sent_plain_scheduled_exit(tmp_path):
    clock, repo, revision, executor, broker = opened(tmp_path)
    clock.value = datetime.fromisoformat(repo.require("lots", "main")["scheduled_exit"])
    broker.mode = "unfilled"
    asyncio.run(executor.step("main:exit"))
    before = repo.require("jobs", "main:exit")
    assert before["state"] == "ACTIVE"
    count = len(broker.sent)
    admit(repo, revision, "reverse", direction="SHORT")
    after = repo.require("jobs", "main:exit")
    assert after["state"] == "ACTIVE" and after["due_at"] == before["due_at"]
    assert after["exit_reason"] == "SESSION_CUTOFF"
    assert len(broker.sent) == count
    action = repo.require("executions", "reverse")
    assert datetime.fromisoformat(action["intent_action"]["locked_until"]) > clock()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_cash_frozen_asset_and_bad_new_mapping_do_not_block_exit(tmp_path, direction):
    clock, repo, _, executor, _ = setup_shared(tmp_path)
    revision = repo.import_profile(profile(account_type="CASH", strategy=Strategy()))
    broker = executor.broker(revision)
    broker.symbols = {**broker.symbols, "MUD": 6}
    broker.prices["MUD"] = Decimal(100)
    sync = broker.sync

    def settled():
        value = sync()
        value["account_values"]["SettledCash"] = {"value": "30000", "currency": "USD"}
        return value

    broker.sync = settled
    admit(
        repo,
        revision,
        "main",
        direction=direction,
        trading_config=dict(
            environment="PAPER",
            cash_short_substitute_enabled=direction == "SHORT",
            inverse_single_stock_etf="MUD",
        ),
    )
    asyncio.run(run_job(executor, repo, clock, "main:entry"))
    admit(
        repo,
        revision,
        "reverse",
        direction="SHORT" if direction == "LONG" else "LONG",
        trading_config={"environment": "PAPER", "hedge_enabled": True},
    )
    assert repo.require("executions", "reverse")["entry_result"] == "SIGNAL_ONLY"
    asyncio.run(run_job(executor, repo, clock, "main:exit"))
    assert repo.require("lots", "main")["remaining_qty"] == 0
    asset = "MU" if direction == "LONG" else "MUD"
    assert [(a["contract"]["symbol"], a["side"]) for a in broker.sent] == [
        (asset, "BUY"),
        (asset, "SELL"),
    ]


def test_unfilled_entry_is_cancelled_without_opening_the_opposite_side(tmp_path):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.mode = "unfilled"
    admit(repo, revision, "main")
    asyncio.run(executor.step("main:entry"))
    assert broker.sent
    admit(repo, revision, "reverse", direction="SHORT")
    asyncio.run(run_job(executor, repo, clock, "main:entry"))
    assert repo.require("jobs", "main:entry")["state"] in {"DONE", "FAILED"}
    assert not repo.get("jobs", "reverse:entry")
    assert len(broker.sent) == 1


def test_account_and_original_ticker_scoping_preserves_shared_hedge(tmp_path):
    clock, repo, revision, executor, broker = opened(tmp_path, hedge=True)
    admit(
        repo,
        revision,
        "other",
        ticker="BE",
        direction="SHORT",
        trading_config={"environment": "PAPER", "hedge_enabled": True, "margin_index_etf": "TQQQ"},
    )
    for suffix in [":entry", ":hedge:entry"]:
        asyncio.run(run_job(executor, repo, clock, "other" + suffix))
    owned = repo.require("lots", "other:hedge")["remaining_qty"]
    admit(repo, revision, "reverse", direction="SHORT")
    for suffix in [":exit", ":hedge:exit"]:
        asyncio.run(run_job(executor, repo, clock, "main" + suffix))
    assert repo.require("lots", "other:hedge")["remaining_qty"] == owned
    assert repo.require("executions", "other")["group_state"] == "OPEN"
    with repo.transaction(write=False) as db:
        assert not entry_lock(db, repo.require("executions", "other"))
        g = dict(repo.require("executions", "main"), account="DU_OTHER")
        assert not entry_lock(db, g)


def test_concurrent_opposite_deliveries_create_one_lock_and_no_second_entry(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    values = [intent(repo, revision, "parallel:" + str(i), direction="SHORT") for i in range(2)]
    gate = Barrier(2)

    def receive(value):
        gate.wait()
        return repo.admit(value)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(r["status"] == "EXECUTION_ACCEPTED" for r in pool.map(receive, values))
    states = [repo.require("executions", v["intent_id"])["entry_reason"] for v in values]
    assert sorted(states) == sorted(["OPPOSITE_INTENT", LOCKED])
    with repo.transaction(write=False) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM runtime_values WHERE namespace=?", (LOCKS,)
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM te_jobs WHERE leg='ENTRY'").fetchone()[0] == 1


def test_failed_transaction_does_not_leave_exit_without_lock(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    with repo.transaction() as db:
        db.execute(
            "CREATE TRIGGER reject_cycle_lock BEFORE INSERT ON runtime_values "
            "WHEN NEW.namespace='execution_opposite_exit_locks' "
            "BEGIN SELECT RAISE(ABORT,'test lock failure'); END"
        )
    with pytest.raises(Exception, match="test lock failure"):
        admit(repo, revision, "reverse", direction="SHORT")
    assert not repo.get("executions", "reverse")
    assert not repo.require("executions", "main").get("exit_requested_at")


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_ambiguous_legacy_groups_never_select_an_arbitrary_target(tmp_path, direction):
    _, repo, revision, _, _ = opened(tmp_path)
    other = repo.require("executions", "main")
    other.update(id="legacy-other", allocation_policy_version=2)
    with repo.transaction() as db:
        db.execute(
            "INSERT INTO te_executions VALUES(?,?,?,?)",
            ("legacy-other", "DU_TEST", "MU", json.dumps(other)),
        )
    admit(repo, revision, "reverse", direction=direction)
    result = repo.require("executions", "reverse")
    assert result["entry_reason"] == "OPPOSITE_EXIT_TARGET_AMBIGUOUS"
    assert result["intent_action"]["target_execution_id"] is None
    assert not repo.require("executions", "main").get("exit_requested_at")
    with repo.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM runtime_values WHERE namespace=?", (LOCKS,)).fetchone()


@pytest.mark.parametrize(
    "day,hour,minute,expected",
    [
        ("2026-12-22", 15, 29, "2026-12-22"),
        ("2026-12-22", 15, 30, "2026-12-23"),
        ("2026-12-22", 20, 30, "2026-12-23"),
        ("2026-12-26", 10, 0, "2026-12-28"),
        ("2026-11-27", 12, 29, "2026-11-27"),
        ("2026-11-27", 12, 30, "2026-11-30"),
        ("2026-03-09", 10, 0, "2026-03-09"),
    ],
)
def test_release_cycle_uses_real_session_calendar(tmp_path, day, hour, minute, expected):
    _, repo, _, _, _ = setup_shared(tmp_path)
    at = datetime.fromisoformat(day).replace(
        hour=hour, minute=minute, tzinfo=ZoneInfo("America/New_York")
    )
    cycle = repo.sessions.signal_cycle(at)
    assert cycle["id"] == expected
    until = datetime.fromisoformat(cycle["exit_at"]).astimezone(ZoneInfo("America/New_York"))
    assert until > at
    assert until.minute == 30
    assert until.hour == (12 if expected == "2026-11-27" else 15)


def test_ownership_v1_noop_and_nwd_do_not_gain_exit_or_entry_authority(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path)
    with repo.transaction() as db:
        g = repo.require("executions", "main")
        g["ownership_version"] = 1
        db.execute("UPDATE te_executions SET payload=? WHERE id='main'", (json.dumps(g),))
    admit(repo, revision, "reverse", direction="SHORT")
    assert repo.require("executions", "reverse")["entry_reason"] == "GROUP_EXIT_UNSUPPORTED"
    with pytest.raises(ValueError, match="NWD_INTENTS_ONLY"):
        repo.admit(intent(repo, revision, "nwd", strategy_id="NWD", direction="SHORT"))
    assert not repo.get("executions", "nwd")


@pytest.mark.parametrize("version", [1, 2, 3])
def test_cycle_lock_wins_during_whatif_and_at_reservation(tmp_path, version):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    admit(repo, revision, "main")
    group = repo.require("executions", "main")
    group["allocation_policy_version"] = version
    with repo.transaction() as db:
        db.execute("UPDATE te_executions SET payload=? WHERE id='main'", (json.dumps(group),))
    preview = broker.what_if

    def race(*args, **kwargs):
        repo.journal.set(
            LOCKS,
            lock_key(group["account"], "MU", group["signal_cycle"]["id"]),
            dict(target_execution_id="main", unlock_at=group["signal_cycle"]["exit_at"]),
        )
        return preview(*args, **kwargs)

    broker.what_if = race
    asyncio.run(executor.step("main:entry"))
    assert not broker.sent
    attempt = repo.attempts("main:entry")[0]
    assert attempt["state"] == "NOT_SENT"
    _, reason = repo.reserve_attempt(
        repo.require("jobs", "main:entry"),
        attempt,
        {"equity": "20000", "cycle_id": attempt["cycle_id"]},
        100,
        82,
        clock().isoformat(),
    )
    assert reason == LOCKED
    asyncio.run(executor.step("main:entry"))
    assert repo.require("jobs", "main:entry")["entry_abandon_reason"] == LOCKED


def test_managed_exit_invalidates_stale_trailing_observation(tmp_path):
    _, repo, revision, _, _ = opened(tmp_path, trailing=True)
    store = ExitRepository(repo.journal)
    before = store.positions()[0]
    admit(repo, revision, "reverse", direction="SHORT")
    assert store.positions()[0]["phase"] == "EXIT_REQUESTED"
    before.update(publish=True, request_reason="TRAILING_PROFIT")
    assert not store.save_batch([before])
    assert store.positions()[0]["exit_reason"] == "OPPOSITE_INTENT"


def test_exit_fill_fees_and_pnl_stay_on_original_group(tmp_path):
    clock, repo, revision, executor, broker = opened(tmp_path)
    quantity = repo.require("lots", "main")["remaining_qty"]
    broker.prices["MU"] = Decimal(110)
    broker.available = Decimal(0)  # Exit signal must not run an ENTRY margin preview.
    CapitalLedger(repo).set_ticker_limit("DU_TEST", 1, "full slot")
    previews = len(broker.previews)
    admit(repo, revision, "reverse", direction="SHORT")
    asyncio.run(run_job(executor, repo, clock, "main:exit"))
    assert len(broker.previews) == previews
    for job in ["main:entry", "main:exit"]:
        for fill in repo.fills(job):
            repo.event(
                "DU_TEST", "fees", dict(exec_id=fill["exec_id"], commission="1", currency="USD")
            )
    executor.drain_events()
    book = CapitalLedger(repo).book("DU_TEST")
    assert book["realized"] == Decimal(quantity) * 10 - 2
    assert not book["provisional"]
    assert not repo.fills("reverse:entry")
    assert not repo.get("lots", "reverse")


@pytest.mark.parametrize("when", ["partial", "late"])
def test_partial_and_late_fills_keep_owned_exit_after_reverse(tmp_path, when):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.mode = "unfilled"
    admit(repo, revision, "main")
    asyncio.run(executor.step("main:entry"))
    attempt = repo.attempts("main:entry")[0]

    def fill():
        broker.positions[1] = 2
        repo.apply_fill(
            dict(
                account="DU_TEST",
                exec_id="LATE.01",
                con_id=1,
                client_id=82,
                order_id=attempt["order_id"],
                order_ref=attempt["order_ref"],
                quantity="2",
                cum_qty="2",
                price="100",
                side="BUY",
                time=clock().isoformat(),
            ),
            executor.sessions.exit_at(clock()).isoformat(),
        )

    if when == "partial":
        fill()
    admit(repo, revision, "reverse", direction="SHORT")
    asyncio.run(run_job(executor, repo, clock, "main:entry"))
    if when == "late":
        fill()
    else:
        # An inconsistent Cancelled/filled=0 callback cannot settle two known
        # fills. Supply the corrected broker cumulative report before exiting.
        broker.sink(
            "order",
            dict(
                order_id=attempt["order_id"],
                client_id=82,
                order_ref=attempt["order_ref"],
                status="Cancelled",
                filled="2",
            ),
        )
        asyncio.run(run_job(executor, repo, clock, "main:entry"))
    assert repo.require("lots", "main")["remaining_qty"] == 2
    broker.mode = "fill"
    asyncio.run(run_job(executor, repo, clock, "main:exit"))
    assert repo.require("lots", "main")["remaining_qty"] == 0
    assert not any(Decimal(q) for q in broker.positions.values())
    assert len(broker.sent) == 2  # one original ENTRY, one EXIT for two owned shares


def test_read_projection_separates_exit_signal_and_removes_revenue_pending_row(tmp_path):
    from doxagent.v2_read.outbox import SourceOutbox
    from doxagent.v2_read.projector import ProjectionWorker
    from doxagent.v2_read.projectors import DomainProjectors
    from doxagent.v2_read.repository import ReadStore
    from tests.v2_backend.test_trade_outcomes import case as case_summary

    _, repo, revision, _, _ = setup_shared(tmp_path)
    store = ReadStore(tmp_path / "read.db")
    store.migrate()
    with store.connect(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO read_meta VALUES('revenue_audit_v1',?)",
            (json.dumps(dict(since="2026-01-01T00:00:00+00:00", opening={})),),
        )
    records = []
    for name in ["main", "reverse"]:
        cid = "case:" + name
        records.extend(
            [
                dict(
                    kind="business_provenance", ticker="MU", id=cid, data={"basis": "TEST_FIXTURE"}
                ),
                dict(kind="case", ticker="MU", id=cid, data={**case_summary(), "case_id": cid}),
            ]
        )
    store.ingest("fixture", "cases", records)
    source = SourceOutbox(repo.journal.path, "runtime")
    source.migrate()
    worker = ProjectionWorker(store, [source], DomainProjectors(store))
    admit(repo, revision, "main")
    signal = intent(repo, revision, "reverse", direction="SHORT")
    repo.journal.set("trade_intents", "reverse", signal)
    for _ in range(3):
        worker.tick(limit=500)
    assert store.get("revenue_record", "PAPER", "reverse")["kind"] == "PENDING"
    repo.admit(signal)
    for _ in range(3):
        worker.tick(limit=500)
    projected = store.get("execution", "MU", "reverse")
    assert projected["execution_state"] == "EXIT_SIGNAL"
    assert projected["intent_action"]["target_case_id"] == "case:main"
    assert projected["has_actual_fill"] is False
    result = store.get("case", "MU", "case:reverse")
    assert result["trade"]["state"] == "EXIT_SIGNAL"
    assert "TRADE_EXECUTION" not in result["results"]
    assert "TRADE_NOT_EXECUTED" not in result["results"]
    assert result["result_settled"]
    assert store.get("revenue_record", "PAPER", "reverse") is None
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM gaps").fetchone()[0] == 0


@pytest.mark.parametrize("crash", [False, True])
def test_atomic_local_delivery_preserves_opposite_exit_and_rolls_back(tmp_path, monkeypatch, crash):
    from doxagent.persistent_runtime_v2.trade_output import TradeOutputService

    _, repo, revision, _, _ = opened(tmp_path)
    # Invalid new hedge mapping is ENTRY-only and must not block an EXIT signal.
    signal = intent(repo, revision, "atomic-reverse", direction="SHORT",
                    trading_config=dict(environment="PAPER", hedge_enabled=True))
    repo.journal.set("trade_intents", signal["intent_id"], signal)
    intake = ExecutionIntake(repo.journal)
    with monkeypatch.context() as patch:
        if crash:
            original = repo.journal.complete_delivery
            class Crash(BaseException):
                pass
            def fail(*args, **kwargs):
                original(*args, **kwargs)
                raise Crash
            patch.setattr(repo.journal, "complete_delivery", fail)
            with pytest.raises(Crash):
                asyncio.run(TradeOutputService(repo.journal).deliver(intake))
            assert not repo.get("executions", signal["intent_id"])
            assert not repo.require("executions", "main").get("exit_requested_at")
            with repo.transaction(write=False) as db:
                assert not db.execute("SELECT 1 FROM runtime_values WHERE namespace=?", (LOCKS,)).fetchone()
    assert asyncio.run(TradeOutputService(repo.journal).deliver(intake)) == 1
    receipt = repo.journal.get("trade_receipts", signal["intent_id"])
    assert receipt["intent_action"]["kind"] == "EXIT_EXISTING_GROUP"
    assert not repo.get("jobs", signal["intent_id"]+":entry")
    assert repo.require("executions", "main")["exit_reason"] == "OPPOSITE_INTENT"
    assert asyncio.run(TradeOutputService(repo.journal).deliver(intake)) == 0
