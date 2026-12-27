"""Release checks with a disconnected broker and a real SQLite writer."""

import sqlite3
import time
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from doxagent.trade_execution import risk_budget as risk
from doxagent.trade_execution import target_entry as te
from doxagent.trade_execution.executor import Executor
from tests.test_target_entry import RULE, book, start, step
from tests.test_target_entry import setup as fixture
from tests.test_trade_execution import profile

setup = fixture


def test_low_tier_is_per_grant_and_keeps_equity_loss():
    auth = dict(
        side="SELL",
        initial_margin="2000",
        maintenance_margin="2000",
        equity_with_loan="-3",
        n0=800,
        p0=".922",
        prices=[".65", ".98"],
        mark=".815",
    )
    args = D(".70"), 800, [], D(".75")
    prices = [".6", ".9"]
    assert risk.evaluate_preview(auth, *args, prices=prices) == (D("2180.60"),) * 3
    for patch in (
        dict(side="BUY"),
        dict(initial_margin="2100"),
        dict(maintenance_margin=1900),
        dict(prices=[".65", "2.51"]),
        dict(prices=None),
    ):
        assert risk.evaluate_preview(dict(auth, **patch), *args, prices=prices) is None
    assert risk.evaluate_preview(auth, *args, prices=[".6", "2.51"]) is None
    assert risk.evaluate_preview(auth, D(".70"), 801, [], prices=prices) is None
    assert (
        risk.evaluate_preview(
            auth, D(".70"), 800, [dict(exec_id="f", quantity=1, price=".7")], prices=prices
        )
        is None
    )
    assert risk.evaluate_preview(auth, D("1.08"), 800, [], D("1"), prices=[".9", "1.1"])[1] == 2151


def test_flat_short_crosses_ten_percent_before_ack(setup):
    clock, repo, _, ex, b = setup
    start(setup, side="SHORT")
    b.quote_price = 1.2

    def preview(c, n, **kw):
        b.estimates.append(kw["quantity"])
        x = str(kw["quantity"] * D("2.50"))
        clock.advance(1.4)
        b.quote_price = 1.0 if len(b.estimates) == 1 else 0.8
        return dict(
            status="VALIDATED",
            rows=[
                dict(
                    initial_margin_change=x,
                    maintenance_margin_change=x,
                    equity_with_loan_change="0",
                )
            ],
        )

    b.what_if = preview
    step(setup)
    assert len(b.estimates) == 2 and b.estimates[-1] == 800
    assert len(b.sent) == 1 and b.sent[0]["quantity"] == 800
    assert D(b.sent[0]["limit_price"]) < D(".85")


def test_one_timeout_does_not_block_the_account(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    b.healthy = True
    original = b.what_if

    def late(*a, **kw):
        clock.advance(5)
        raise TimeoutError("IBKR_PREVIEW_TIMEOUT")

    b.what_if = late
    job = step(setup)
    assert not ex.recovery.state(job["account"]) and not b.sent
    assert not job.get("entry_failures")
    b.what_if = original
    step(setup)
    assert len(b.sent) == 1 and not ex.recovery.state(job["account"])


@pytest.mark.parametrize("new,allowed", [(100.002, True), (100.04, False)])
def test_commit_uses_effective_terms(setup, new, allowed):
    clock, repo, _, ex, b = setup
    start(setup)
    original = repo.commit_action
    q = book(100, 100.001, time.time())
    b.quote_snapshot = lambda c: q.copy()

    def changed(*a, **kw):
        result = original(*a, **kw)
        q.update(book(100, new, time.time()))
        return result

    repo.commit_action = changed
    step(setup)
    assert bool(b.sent) == allowed
    assert len(b.estimates) == 1
    if not allowed:
        assert repo.attempts("v2:entry")[0]["state"] == "NOT_SENT"


def test_cross_channel_coincidental_narrow_is_not_marketable():
    pytest.importorskip("ibapi.order_cancel")
    from doxagent.trade_execution.data_session import ReadOnlyDataSession

    s = ReadOnlyDataSession(profile())
    s.healthy = True
    c = dict(con_id=72, exchange="SMART")
    k = (72, "SMART")
    s.quotes[k] = book(90, 101, 12)
    s.bidask[k] = dict(book(100, 115, 11), bid_received_at=13)
    q = s.target_snapshot(c)
    assert (q["bid"], q["ask"]) == (100, 101)
    for side in ("BUY", "SELL"):
        assert te.price_target(q, side, "EXTENDED", RULE, 5, 14)["mode"] == "PASSIVE"
        assert te.price_target(q, side, "RTH", RULE, 5, 14)["mode"] == "ACTIVE"
    s.bidask[k]["ask"] = 101
    assert te.price_target(s.target_snapshot(c), "BUY", "EXTENDED", RULE, 5, 14)["mode"] == "ACTIVE"


def test_confirmed_passive_shadow_at_cut(setup):
    clock, repo, _, ex, b = setup
    clock.value = clock().replace(hour=11)
    start(setup, side="SHORT")
    clock.advance(8)
    q = book(320.05, 342, time.time())
    b.quote = lambda *a, **k: q.copy()
    step(setup)
    a = b.sent[0]
    assert D(a["limit_price"]) == D("337.61")
    clock.advance(1)
    q.update(book(320.05, 337.61, time.time()))
    step(setup)
    clock.advance(1)
    j = step(setup)
    assert not b.cancels and j["entry"]["anchor"]["price"] == "337.61"


def test_191_explicit_price_cancel_does_not_repeat(setup):
    clock, repo, _, ex, b = setup
    b.quote_price = 1.30
    start(setup, side="SHORT")
    step(setup)
    a = b.sent[0]
    b.sink(
        "error",
        dict(
            order_id=a["order_id"],
            client_id=a["client_id"],
            code=202,
            message=(
                "Order Canceled - reason:We cannot accept an order at a "
                "limit price at or more aggressive than 1.3023192. Please submit your order"
            ),
        ),
    )
    b.order_event(a, "Cancelled")
    for _ in range(6):
        clock.advance(0.5)
        step(setup)
    assert len(b.sent) == len(b.estimates) == 1
    b.quote_price = 1.37
    step(setup)
    assert len(b.sent) == 2 and D(b.sent[-1]["limit_price"]) > D("1.3023192")


def test_spill_restart_after_main_commit_before_ack(setup, monkeypatch):
    clock, repo, _, ex, b = setup
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        for n in range(39):
            ex.persist_callback("OTHER", "order", dict(order_id=n, client_id=4, status="Submitted"))
        assert repo.spill.pending
    finally:
        lock.close()

    def crash(last):
        raise SystemExit

    monkeypatch.setattr(repo.spill, "_ack", crash)
    with pytest.raises(SystemExit):
        ex.drain_events()
    recovered = Executor(repo)
    assert recovered.repository.spill.pending
    recovered.drain_events()
    with repo.transaction(write=False) as db:
        ids = [
            r[0]
            for r in db.execute(
                "SELECT json_extract(payload,'$.order_id') FROM te_events ORDER BY id"
            )
        ]
    assert ids == list(range(39)) and recovered.cursor == 39
    assert not repo.spill.pending


def test_control_heartbeat_yields_and_recovers(setup):
    from doxagent.v2_control.service import ControlService

    _, repo, _, _, _ = setup
    control = SimpleNamespace(
        _heartbeat_at=None,
        _report_at=repo.journal.clock(),
        reconcile_initializations=lambda: None,
        repository=SimpleNamespace(journal=repo.journal, pending=lambda: []),
    )
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    t = time.perf_counter()
    try:
        ControlService.tick(control)
        assert time.perf_counter() - t < 0.15 and control._heartbeat_at is None
    finally:
        lock.close()
    ControlService.tick(control)
    assert repo.journal.get("v2_workers", "control")["heartbeat_at"]


def test_late_adverse_bulk_never_trades_through_boundary(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 1, 90)
    clock.advance(9)
    step(setup)
    b.quote_price = 109
    clock.advance(1)
    step(setup)
    assert len(b.cancels) == 1
    for _ in range(3):
        clock.advance(0.2)
        j = step(setup)
    anchor = j["entry"]["anchor"]
    assert D(anchor["limit"]) == D("99.69") and anchor["q"] == 1
    last = b.sent[-1]
    assert last["order_id"] != a["order_id"] and last["quantity"] == 13
    assert D(last["limit_price"]) <= D("99.69")
    b.fill(last, 13, 99.69)
    b.order_event(last, "Filled")
    assert step(setup)["state"] == "DONE"
    assert repo.require("lots", "v2")["remaining_qty"] == 14
    assert D(repo.require("jobs", "v2:entry")["entry"]["entry_cost"]) == D("1385.97")


def test_silent_post_observation_refresh_once(setup, monkeypatch):
    clock, repo, rev, ex, b = setup
    clock.value = clock().replace(hour=11)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    start(setup, side="SHORT", options=repo.select_version(rev, 2, "test")["options"])
    q = book(0.65, 0.98, now)
    b.quote = lambda *a, **k: q.copy()
    b.market_rules = lambda c: [dict(low_edge=0, increment=".0001")]
    calls = []
    b.refresh_observed = lambda *a: calls.append(a)
    step(setup)
    for sec in (1, 8):
        clock.advance(sec)
        now += sec
        q.update(book(0.65, b.sent[0]["limit_price"], now))
        step(setup)
    assert len(b.cancels) == 1
    step(setup)
    for _ in range(5):
        clock.advance(0.2)
        now += 0.2
        step(setup)
    assert len(calls) == 1 and len(b.sent) == 1
    q.update(book(0.65, 0.97, now))
    step(setup)
    assert len(b.sent) == 2 and len(b.estimates) == 1
