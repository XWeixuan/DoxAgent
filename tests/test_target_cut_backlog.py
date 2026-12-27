"""Protection under writer contention. No external broker or network."""

import asyncio
import sqlite3
import threading
import time
from decimal import Decimal as D

import pytest

from tests.test_target_entry import setup, start, step

__all__ = ["setup"]
JOB = "v2:entry"


def working(setup, side="LONG", price=90):
    clock, repo, _, ex, b = setup
    start(setup, side=side)
    step(setup)
    a = b.sent[0]
    if price:
        b.fill(a, 1, price)
    clock.advance(9)
    step(setup)
    b.mode = "stuck_cancel"
    ex.dispatch = lambda job: None
    repo.fast_loop = threading.get_ident()
    return a


@pytest.mark.parametrize("gate", ["spill", "cursor", "fault", "combined"])
@pytest.mark.parametrize("side,price", [("LONG", 90), ("SHORT", 115)])
def test_known_partial_at_cut(setup, gate, side, price):
    clock, repo, _, ex, b = setup
    a = working(setup, side, price)
    account = a["account"]
    if side == "LONG":
        assert a["quantity"] == 14 and D(a["limit_price"]) == D("100.50")
    if gate in ("cursor", "combined"):
        repo.event(account, "order", {})
    if gate == "fault":
        ex.callback_faults[account] = RuntimeError("injected")
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        if gate in ("spill", "combined"):
            repo.event("OTHER", "order", {})
            assert repo.spill.pending
        prev = ex.cursor
        clock.advance(1)
        t = time.perf_counter()
        step(setup)
        elapsed = (time.perf_counter() - t) * 1000
        print("cut_cancel_ms", gate, side, round(elapsed, 3))
        assert [x["id"] for x in b.cancels] == [a["id"]]
        assert elapsed < 50 and ex.cursor == prev
        if side == "LONG":
            assert D(ex.targets[JOB]["frozen_anchor"]["limit"]) == D("99.69")
    finally:
        lock.close()
    ex.callback_faults.clear()
    ex.drain_events()
    clock.advance(2)
    step(setup)
    assert len(b.cancels) == len(b.sent) == 1
    assert repo.require("attempts", a["id"])["cancel_intent"]["reason"] == "PRICE_PROTECTION"


@pytest.mark.parametrize("side,price", [("SHORT", 110), ("LONG", 100), ("LONG", None)])
def test_backlog_does_not_cancel_safe_order_or_persist_stale_entry(setup, side, price):
    clock, repo, _, ex, b = setup
    a = working(setup, side, price)
    b.quote_price = 105
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        repo.event("OTHER", "order", {})
        assert repo.spill.pending
        clock.advance(1)
        j = step(setup)
        assert not b.cancels and len(b.sent) == 1
        assert not j["entry"].get("anchor") and ex.targets[JOB]["frozen_anchor"]["limit"]
    finally:
        lock.close()
    ex.drain_events()
    clock.advance(25)
    step(setup)
    assert [x["id"] for x in b.cancels] == [a["id"]]


def report(a, at, rev, qty, price, **changes):
    value = dict(
        account=a["account"],
        con_id=a["contract"]["con_id"],
        side=a["side"],
        client_id=a["client_id"],
        order_id=a["order_id"],
        order_ref=a["order_ref"],
        exec_id=f"EXEC0001.{rev:02}",
        quantity=str(qty),
        price=str(price),
        time=at.isoformat(),
        precision_s=1,
    )
    return dict(value, **changes)


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("late", True),
        ("correction", True),
        ("old_revision", False),
        ("zero", False),
        ("time_uncertain", False),
        ("different_order", False),
        ("wrong_side", False),
    ],
)
def test_only_proven_pending_fills_influence_withdrawal(setup, kind, expected):
    clock, repo, _, ex, b = setup
    a = working(setup, price=100 if kind == "correction" else None)
    stamp = clock()
    clock.advance(1)
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        repo.event("OTHER", "order", {})
        step(setup)
        assert not b.cancels
        clock.advance(0.01)
        kwargs = {
            "time_uncertain": {"precision_s": 2},
            "different_order": {"order_id": 999, "order_ref": "unrelated"},
            "wrong_side": {"side": "SELL"},
        }.get(kind, {})
        if kind == "old_revision":
            b.sink("fill", report(a, stamp, 2, 1, 100))
        f = report(a, stamp, 2 if kind == "correction" else 1, 1, 90, **kwargs)
        b.sink("fill", f)
        b.sink("fill", f)
        if kind == "zero":
            b.sink("fill", report(a, stamp, 2, 0, 0))
        j = step(setup)
        assert bool(b.cancels) == expected and len(b.sent) == 1
        assert len(repo.fills(JOB)) == int(kind == "correction")
        assert not j["entry"].get("anchor")
        if expected:
            assert D(ex.targets[JOB]["frozen_anchor"]["limit"]) == D("99.69")
    finally:
        lock.close()
    ex.drain_events()
    assert not repo.pending_fills
    if expected:
        step(setup)
        assert len(b.cancels) == 1 and len(repo.fills(JOB)) == 1


def test_cut_pending_reprice_and_no_replacement_until_fills_settle(setup):
    clock, repo, _, ex, b = setup
    a = working(setup)
    current = repo.require("attempts", a["id"])
    confirmed = dict(current["confirmed"], price="99")
    repo.update_attempt(
        current,
        confirmed=confirmed,
        pending=dict(kind="REPRICE", terms=dict(confirmed, price="100.50"), generation=1),
    )
    repo.event(a["account"], "order", {})
    clock.advance(1)
    step(setup)
    assert len(b.cancels) == 1
    b.fill(a, 2, 99)
    b.order_event(a, "Cancelled")
    step(setup)
    assert len(b.sent) == 1 and repo.require("jobs", JOB)["entry"]["active_attempt_id"]
    ex.drain_events()
    assert not repo.pending_fills
    del ex.dispatch
    for _ in range(4):
        clock.advance(0.2)
        step(setup)
    assert len(b.cancels) == 1 and len(b.sent) == 2
    new = b.sent[-1]
    assert new["quantity"] == 11 and D(new["limit_price"]) <= D("99.69")
    assert repo.require("attempts", a["id"])["state"] == "SETTLED"
    assert repo.require("lots", "v2")["remaining_qty"] == 3


@pytest.mark.parametrize("late", [False, True])
def test_worker_timer_and_late_fill_wake_under_lock(setup, late):
    from doxagent.trade_execution.worker import run_worker
    from doxagent.v2_read.outbox import SourceOutbox

    clock, repo, _, ex, b = setup
    SourceOutbox(repo.journal.path, "runtime").migrate()
    start(setup)
    b.mode = "stuck_cancel"

    async def wait_for(predicate, timeout=5):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.002)

    async def exercise():
        worker = asyncio.create_task(run_worker(ex))
        lock = sqlite3.connect(repo.journal.path)
        try:
            await wait_for(
                lambda: b.sent and repo.require("attempts", b.sent[0]["id"]).get("confirmed")
            )
            a = b.sent[0]
            ctx = ex.targets[JOB]
            if not late:
                await asyncio.to_thread(b.fill, a, 1, 90)
                await wait_for(lambda: repo.fills(JOB))
            # Disable job scans after admission. Timer and callback must suffice.
            repo.jobs = lambda: []
            clock.advance(9)
            stamp = clock()
            clock.advance(0.85)
            lock.execute("BEGIN IMMEDIATE")
            await asyncio.to_thread(repo.event, "OTHER", "order", {})
            assert repo.spill.pending
            ex.dispatch(ctx["job"])
            await wait_for(
                lambda: (
                    ctx.get("timer")
                    and 0 < ctx["timer"].when() - asyncio.get_running_loop().time() < 0.25
                )
            )
            clock.advance(0.15)
            if late:
                await wait_for(lambda: ctx.get("frozen_anchor"), 1)
                assert not b.cancels
                t = asyncio.get_running_loop().time()
                await asyncio.to_thread(b.sink, "fill", report(a, stamp, 1, 1, 90))
            else:
                t = ctx["timer"].when()
            await wait_for(lambda: b.cancels, 1)
            delta = asyncio.get_running_loop().time() - t
            print("wake_late_ms" if late else "timer_delta_ms", round(1000 * delta, 3))
            assert delta < 0.15
            assert lock.in_transaction and repo.spill.pending
            assert len(b.sent) == len(b.cancels) == 1
            assert D(ctx["frozen_anchor"]["limit"]) == D("99.69")
            assert repo.require("jobs", JOB)["entry"]["active_attempt_id"] == a["id"]
            lock.rollback()
            await wait_for(lambda: not repo.spill.pending and not repo.pending_fills)
            assert len(b.cancels) == 1
        finally:
            lock.close()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(exercise())


def test_status_only_then_conflicting_perm_id_then_valid_late_fill(setup):
    clock, repo, _, ex, b = setup
    a = working(setup, price=None)
    b.cumulative[a["id"]] = 1
    b.order_event(a, "Submitted")
    ex.drain_events()
    assert D(repo.require("attempts", a["id"])["broker_filled"]) == 1
    clock.advance(1)
    repo.event(a["account"], "order", {})
    step(setup)
    assert not b.cancels and not repo.fills(JOB)
    b.sink("fill", report(a, a_time(a), 1, 1, 90, perm_id=100000))
    step(setup)
    assert not b.cancels
    b.sink("fill", report(a, a_time(a), 2, 1, 90))
    step(setup)
    assert len(b.cancels) == 1 and len(b.sent) == 1


def a_time(a):
    from datetime import datetime

    return datetime.fromisoformat(a["sent_at"])


def test_locked_writer_without_backlog_sends_once_before_audit(setup):
    clock, repo, _, ex, b = setup
    a = working(setup)
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        clock.advance(0.99)
        step(setup)
        assert not b.cancels
        clock.advance(0.01)
        step(setup)
        assert len(b.cancels) == 1
        assert not repo.require("attempts", a["id"]).get("cancel_intent")
        with pytest.raises(sqlite3.OperationalError):
            step(setup)
        assert len(b.cancels) == 1
    finally:
        lock.close()
    step(setup)
    assert repo.require("attempts", a["id"])["state"] == "CANCEL_PENDING"
    assert len(b.cancels) == 1


def test_partial_newer_correction_cannot_loosen_fixed_cap(setup):
    clock, repo, _, ex, b = setup
    a = working(setup, price=91)
    clock.advance(1)
    j = step(setup)
    anchor = j["entry"]["anchor"]
    assert D(anchor["limit"]) >= D(a["limit_price"]) and not b.cancels
    b.sink("fill", report(a, a_time(a), 2, 1, 92))
    step(setup)
    assert ex.targets[JOB]["frozen_anchor"]["limit"] == anchor["limit"]
    assert not b.cancels
    b.sink("fill", report(a, a_time(a), 3, 1, 90))
    step(setup)
    assert len(b.cancels) == 1
    assert D(ex.targets[JOB]["frozen_anchor"]["limit"]) == D("99.69")
    assert repo.require("jobs", JOB)["entry"]["anchor"] == anchor


def test_pending_cancel_terminal_not_repeated_during_backlog(setup):
    clock, repo, _, ex, b = setup
    a = working(setup)
    b.order_event(a, "Cancelled")
    ex.drain_events()
    assert repo.require("attempts", a["id"])["terminal_evidence"]
    repo.event(a["account"], "order", {})
    clock.advance(1)
    step(setup)
    assert not b.cancels and len(b.sent) == 1
    assert repo.require("jobs", JOB)["entry"]["active_attempt_id"] == a["id"]
