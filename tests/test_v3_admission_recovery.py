"""Exercise the existing writer/Executor with a deterministic local broker."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from threading import Barrier

import pytest

from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.trade_execution import groups, management
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.executor import Executor
from doxagent.trade_execution.planning import TradingConfig
from doxagent.trade_execution.repository import ExecutionRepository
from tests.test_trade_execution import run_job
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_groups_capital import open_trade


class Crash(BaseException):
    pass


def restart(repo, broker):
    restored = ExecutionRepository(RuntimeJournal(repo.journal.path, clock=repo.journal.clock))
    ex = Executor(restored, broker_factory=lambda p, **kw: broker)
    # Preserve the broker, replace only the process-local executor and callback sink.
    broker.sink = lambda kind, value: restored.event(
        broker.profile.expected_account_id, kind, value
    )
    return restored, ex


def emit_fill(broker, attempt, clock, qty, serial="delayed", price="100"):
    broker.sink(
        "fill",
        dict(
            account=attempt["account"],
            client_id=attempt["client_id"],
            order_id=attempt["order_id"],
            order_ref=attempt["order_ref"],
            con_id=attempt["contract"]["con_id"],
            exec_id=serial + ".01",
            quantity=str(qty),
            cum_qty=str(qty),
            price=price,
            side=attempt["side"],
            time=clock().isoformat(),
        ),
    )


def request_exit(repo, clock, identity):
    with repo.transaction() as db:
        groups.request_exit(db, identity, clock().isoformat(), "TEST")


def test_same_ticker_parallel_admit_reserve_submit_and_account_isolation(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    gate = Barrier(2)

    def admit(identity):
        other = ExecutionRepository(
            RuntimeJournal(repo.journal.path, clock=clock), initialize=False
        )
        gate.wait(timeout=5)
        return open_trade(other, rev, "MU", identity)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(admit, ["one", "two"]))
    winner = next(
        i for i in ["one", "two"] if not repo.require("executions", i).get("blocked_by_group")
    )
    loser = next(i for i in ["one", "two"] if i != winner)
    assert repo.require("executions", loser)["blocked_by_group"] == winner

    # Both worker tasks can race, but the losing Case never owns an attempt.
    async def execute():
        await asyncio.gather(*(run_job(ex, repo, clock, i + ":entry") for i in ["one", "two"]))

    asyncio.run(execute())
    assert len(b.sent) == 1
    assert not repo.attempts(loser + ":entry")
    with repo.transaction(write=False) as db:
        assert not groups.ticker_blocker(db, dict(id="other", account="OTHER_ACCOUNT", ticker="MU"))


@pytest.mark.parametrize("phase", ["PREPARED", "SUBMITTING", "CANCEL_UNKNOWN", "FILL_GAP"])
def test_restart_keeps_exclusive_ticker_and_never_blind_resubmits(tmp_path, phase):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    open_trade(repo, rev, "MU", "first")
    what_if = b.what_if
    submit = b.submit
    if phase == "PREPARED":

        def crash(*args, **kw):
            raise Crash()

        b.what_if = crash
        with pytest.raises(Crash):
            asyncio.run(ex.step("first:entry"))
    elif phase in {"SUBMITTING", "FILL_GAP"}:

        def ambiguous(a):
            b.sent.append(a)
            if phase == "FILL_GAP":
                b.positions[a["contract"]["con_id"]] = a["quantity"]
                b.sink(
                    "order",
                    dict(
                        order_id=a["order_id"],
                        client_id=a["client_id"],
                        order_ref=a["order_ref"],
                        status="Filled",
                        filled=str(a["quantity"]),
                    ),
                )
            raise Crash()

        b.submit = ambiguous
        with pytest.raises(Crash):
            asyncio.run(ex.step("first:entry"))
    else:
        b.mode = "unfilled"
        b.cancel = lambda a: None
        asyncio.run(ex.step("first:entry"))
        clock.advance()
        asyncio.run(ex.step("first:entry"))
    repo, ex = restart(repo, b)
    b.what_if, b.submit = what_if, submit
    open_trade(repo, rev, "MU", "second")
    assert repo.require("executions", "second")["entry_reason"] == "TICKER_ACTIVE_GROUP"
    asyncio.run(run_job(ex, repo, clock, "first:entry", limit=8))
    assert len(b.sent) == 1
    if phase == "PREPARED":
        assert repo.attempts("first:entry")[0]["state"] == "NOT_SENT"
        assert repo.require("executions", "first")["entry_result"] == "FILLED"
    elif phase == "FILL_GAP":
        assert repo.require("jobs", "first:entry")["state"] == "RECONCILE_REQUIRED"
        a = b.sent[0]
        emit_fill(b, a, clock, a["quantity"])
        asyncio.run(run_job(ex, repo, clock, "first:entry"))
        assert repo.require("lots", "first")["remaining_qty"] == a["quantity"]
        assert len(b.sent) == 1
    else:
        assert repo.attempts("first:entry")[0]["state"] not in {"SETTLED", "NOT_SENT"}
        assert repo.require("jobs", "first:entry")["state"] in {"ACTIVE", "RECONCILE_REQUIRED"}


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("residual", ["lot", "unattributed", "unknown", "entry", "reconcile"])
def test_closed_label_cannot_hide_legacy_occupation(tmp_path, version, residual):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    open_trade(repo, rev, "MU", "old")
    asyncio.run(run_job(ex, repo, clock, "old:entry"))
    g = repo.require("executions", "old")
    g.update(group_state="CLOSED", allocation_policy_version=version)
    if version == 1:
        g.pop("ownership_version")
    with repo.transaction() as db:
        db.execute("UPDATE te_executions SET payload=? WHERE id='old'", (json.dumps(g),))
        lot = repo.require("lots", "old")
        lot["remaining_qty"] = 1 if residual == "lot" else 0
        lot["unattributed_qty"] = 1 if residual == "unattributed" else 0
        db.execute("UPDATE te_lots SET payload=? WHERE id='old'", (json.dumps(lot),))
    if residual == "unknown":
        repo.update_attempt(repo.attempts("old:entry")[0], state="SUBMITTING")
    if residual in {"entry", "reconcile"}:
        repo.update_job(
            repo.require("jobs", "old:entry"),
            state="READY" if residual == "entry" else "RECONCILE_REQUIRED",
        )
    open_trade(repo, rev, "MU", "new")
    assert repo.require("executions", "new")["entry_reason"] == "TICKER_ACTIVE_GROUP"
    with repo.transaction(write=False) as db:
        assert [g["id"] for g in CapitalLedger.groups(db, "DU_TEST")] == ["old"]


@pytest.mark.parametrize("version", [1, 2, 3])
def test_final_submit_guard_rechecks_legacy_conflict(tmp_path, version):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    open_trade(repo, rev, "MU", "first")

    def crash(*a, **kw):
        raise Crash()

    b.what_if = crash
    with pytest.raises(Crash):
        asyncio.run(ex.step("first:entry"))
    a = repo.attempts("first:entry")[0]
    # An old PREPARED MAIN cannot bypass uniqueness simply by lacking the new pin.
    own = repo.require("executions", "first")
    own["allocation_policy_version"] = version
    own.pop("single_ticker_group", None)
    with repo.transaction() as db:
        db.execute("UPDATE te_executions SET payload=? WHERE id='first'", (json.dumps(own),))
    # Model a historical row imported while WhatIf was outside the transaction.
    g = repo.require("executions", "first")
    g.update(id="legacy", allocation_policy_version=2, single_ticker_group=False)
    with repo.transaction() as db:
        db.execute(
            "INSERT INTO te_executions VALUES(?,?,?,?)", ("legacy", "DU_TEST", "MU", json.dumps(g))
        )
    assert repo.mark_submitting(a, wait_seconds=5) is None
    # The same gate also runs before issuing any replacement authorization.
    _, reason = repo.reserve_attempt(
        repo.require("jobs", "first:entry"),
        a,
        {"equity": "20000", "cycle_id": a["cycle_id"]},
        100,
        82,
        clock().isoformat(),
    )
    assert reason == "TICKER_ACTIVE_GROUP"
    assert not b.sent


@pytest.mark.parametrize("failure", ["margin", "what_if", "rejected"])
def test_main_keeps_owned_exit_when_hedge_cannot_open(tmp_path, failure):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    CapitalLedger(repo).allocate("DU_TEST", "4000", "fund", "test")
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "first", cfg)
    asyncio.run(run_job(ex, repo, clock, "first:entry"))
    main_qty = repo.require("lots", "first")["remaining_qty"]
    if failure == "margin":
        b.available = D(1000)  # 500 after WhatIf is below 0.20E=800.
    elif failure == "what_if":

        def denied(*a, **kw):
            raise ValueError("WHAT_IF_UNAVAILABLE")

        b.what_if = denied
    else:
        b.mode = "reject_margin"
    asyncio.run(run_job(ex, repo, clock, "first:hedge:entry", limit=6))
    assert repo.require("lots", "first")["remaining_qty"] == main_qty > 0
    assert not repo.get("lots", "first:hedge")
    assert repo.require("executions", "first").get("hedge_status") != "COMPLETE"
    assert repo.require("jobs", "first:exit")["state"] == "READY"
    b.mode = "fill"
    request_exit(repo, clock, "first")
    asyncio.run(run_job(ex, repo, clock, "first:hedge:entry"))
    asyncio.run(run_job(ex, repo, clock, "first:exit"))
    assert repo.require("lots", "first")["remaining_qty"] == 0


def test_two_slots_keep_margin_constraint(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    CapitalLedger(repo).allocate("DU_TEST", "4000", "fund", "test")
    open_trade(repo, rev, "MU", "first")
    open_trade(repo, rev, "ONDS", "second")
    asyncio.run(run_job(ex, repo, clock, "first:entry"))
    b.available = D(1000)
    asyncio.run(run_job(ex, repo, clock, "second:entry"))
    assert len(b.sent) == 1
    assert repo.require("executions", "second")["entry_reason"] == "INSUFFICIENT_MARGIN"
    assert repo.require("lots", "first")["remaining_qty"] > 0


def test_opposite_shared_tqqq_partial_exit_failed_exit_and_controlled_recovery(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    b.symbols = {**b.symbols, "TQQQ": 20}
    b.prices.update(MU=D(200), ONDS=D(200), TQQQ=D(100))
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(1), margin_index_etf="TQQQ")
    for identity, ticker, direction in [("a", "MU", "LONG"), ("b", "ONDS", "SHORT")]:
        open_trade(repo, rev, ticker, identity, cfg, direction)
        for suffix in [":entry", ":hedge:entry"]:
            asyncio.run(run_job(ex, repo, clock, identity + suffix))
    assert b.positions[20] == 0
    assert repo.require("lots", "a:hedge")["remaining_qty"] == 14
    assert repo.require("lots", "b:hedge")["remaining_qty"] == 14
    request_exit(repo, clock, "a")
    asyncio.run(run_job(ex, repo, clock, "a:exit"))
    b.mode = "unfilled"
    asyncio.run(ex.step("a:hedge:exit"))
    a = b.sent[-1]
    b.positions[20] += 5
    emit_fill(b, a, clock, 5, "partial-exit")
    b.sink(
        "order",
        dict(
            order_id=a["order_id"],
            client_id=a["client_id"],
            order_ref=a["order_ref"],
            status="Cancelled",
            filled="5",
        ),
    )
    b.mode = "fill"
    asyncio.run(run_job(ex, repo, clock, "a:hedge:exit"))
    assert b.sent[-1]["quantity"] == 9
    assert b.positions[20] == 14
    assert repo.require("executions", "a")["group_state"] == "CLOSED"
    assert repo.require("lots", "b:hedge")["remaining_qty"] == 14
    request_exit(repo, clock, "b")
    asyncio.run(run_job(ex, repo, clock, "b:exit"))
    repo.finish(repo.require("jobs", "b:hedge:exit"), "BROKER_REJECTED")
    sent = len(b.sent)
    asyncio.run(ex.step("b:hedge:exit"))
    assert len(b.sent) == sent
    view = management.view(repo, "b")
    snap = {**b.sync(), "history_complete": True}
    request = dict(
        action="RESUME_FAILED_EXIT",
        request_id="review-b",
        execution_id="b",
        account="DU_TEST",
        actor="test-reviewed",
        reason="verify remaining responsibility",
        verification=dict(
            verified_at=clock().isoformat(),
            account="DU_TEST",
            execution_id="b",
            failure_versions={k: v["version"] for k, v in view["locks"].items()},
            lot_quantities=view["lots"],
            broker_positions={str(k): str(v) for k, v in b.positions.items()},
            disposition="REMAINING_EXIT_CONFIRMED",
            broker_history_checked=True,
            strategy_ledger_checked=True,
            user_manual_operations_checked=True,
            evidence_refs=["local broker and strategy fills checked"],
        ),
    )
    pending = management.submit(repo, request)
    receipt = management.apply(repo, pending, snap)
    assert management.apply(repo, pending, snap) == receipt
    asyncio.run(run_job(ex, repo, clock, "b:hedge:exit"))
    assert b.positions[20] == 0
    assert repo.require("executions", "b")["group_state"] == "CLOSED"


@pytest.mark.parametrize("direction,execution_price", [("LONG", D(99)), ("SHORT", D(110))])
def test_authorized_price_and_actual_main_price_improvement(tmp_path, direction, execution_price):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    real_submit = b.submit

    def improved(a):
        ticker = a["contract"]["symbol"]
        before = b.prices[ticker]
        if ticker == "MU":
            b.prices[ticker] = execution_price
        real_submit(a)
        b.prices[ticker] = before

    b.submit = improved
    open_trade(repo, rev, "MU", "price", cfg, direction)
    for suffix in [":entry", ":hedge:entry"]:
        asyncio.run(run_job(ex, repo, clock, "price" + suffix))
    main = b.sent[0]
    assert D(main["quantity"]) * D(main["sizing_price"]) <= 1500
    assert main["sizing_price"] == (main["limit_price"] if direction == "LONG" else "100")
    actual = main["quantity"] * execution_price
    hedge = repo.require("jobs", "price:hedge:entry")
    assert D(hedge["main_notional_usd"]) == actual
    assert D(hedge["planning_diagnostic"]["target"]) == min(2 * actual, D(2250))
    assert repo.require("executions", "price")["hedge_status"] == "COMPLETE"
    if direction == "SHORT":
        assert D(repo.require("executions", "price")["main_notional_excess_usd"]) == 150
    for suffix in [":entry", ":hedge:entry"]:
        asyncio.run(ex.step("price" + suffix))
    assert len(b.sent) == 2


def test_partial_main_drives_uncapped_hedge_not_initial_plan(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    b.prices["MU"] = D(200)
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "partial-main", cfg)
    b.mode = "unfilled"
    asyncio.run(ex.step("partial-main:entry"))
    a = b.sent[0]
    b.positions[a["contract"]["con_id"]] = 3
    emit_fill(b, a, clock, 3, price="200")
    b.sink(
        "order",
        dict(
            order_id=a["order_id"],
            client_id=a["client_id"],
            order_ref=a["order_ref"],
            status="Cancelled",
            filled="3",
        ),
    )
    asyncio.run(run_job(ex, repo, clock, "partial-main:entry"))
    assert repo.require("executions", "partial-main")["entry_result"] == "PARTIAL_FILLED"
    assert len(b.sent) == 3
    b.mode = "fill"
    asyncio.run(run_job(ex, repo, clock, "partial-main:hedge:entry"))
    assert b.sent[-1]["quantity"] == 12
    assert D(repo.require("jobs", "partial-main:hedge:entry")["main_notional_usd"]) == 600


@pytest.mark.parametrize("hedged", [False, True])
def test_no_zero_main_or_hedge_only_orders(tmp_path, hedged):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    b.prices["MU"] = D(1600)
    cfg = TradingConfig(hedge_enabled=hedged, margin_index_etf="BE")
    open_trade(repo, rev, "MU", "too-expensive", cfg)
    asyncio.run(run_job(ex, repo, clock, "too-expensive:entry"))
    if hedged:
        asyncio.run(run_job(ex, repo, clock, "too-expensive:hedge:entry"))
    assert not b.sent
    assert repo.require("executions", "too-expensive")["group_state"] == "CLOSED"


def test_unhedged_zero_hedge_grant_and_no_added_broker_requests(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    counts = dict(quote=0, sync=0, what_if=0)
    for name in counts:
        original = getattr(b, name)

        def track(*a, _name=name, _fn=original, **kw):
            counts[_name] += 1
            return _fn(*a, **kw)

        setattr(b, name, track)
    open_trade(repo, rev, "MU", "unhedged")
    asyncio.run(run_job(ex, repo, clock, "unhedged:entry"))
    g = repo.require("executions", "unhedged")
    assert D(g["hedge_grant_usd"]) == 0
    assert D(g["plan"]["main_cap"]) == 1500
    assert len(b.sent) == 1 and b.sent[0]["quantity"] == 14
    assert counts["quote"] == 2  # Pricing plus existing post-submit observer fallback.
    assert counts["what_if"] == 1
    # Existing initial/cached sync and post-submit/fill reconciliation only.
    assert counts["sync"] == 4


def test_existing_v3_group_executes_frozen_2000_3000_after_default_change(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    ledger = CapitalLedger(repo)
    ledger.set_main_limit("DU_TEST", "2000", "prior v3 setting")
    b.prices.update(MU=D(200), BE=D(70))
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "old-v3", cfg)
    ledger.set_main_limit("DU_TEST", "1500", "new v3 setting")
    for suffix in [":entry", ":hedge:entry"]:
        asyncio.run(run_job(ex, repo, clock, "old-v3" + suffix))
    g = repo.require("executions", "old-v3")
    assert D(g["plan"]["main_cap"]) == 2000
    assert D(g["hedge_grant_usd"]) == 3000
    assert b.sent[0]["quantity"] == 9
    request_exit(repo, clock, "old-v3")
    for suffix in [":exit", ":hedge:exit"]:
        asyncio.run(run_job(ex, repo, clock, "old-v3" + suffix))
    assert repo.require("executions", "old-v3")["group_state"] == "CLOSED"
    assert all(v == 0 for v in b.positions.values())
