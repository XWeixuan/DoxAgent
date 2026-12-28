"""Deterministic implementation contracts only. No broker or research dataset."""

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from doxagent.exit_strategy.hold import Hold, Mark, basis
from doxagent.exit_strategy.hold_runtime import POLICY, Position
from doxagent.exit_strategy.market import PriceWindow, quote_quality
from doxagent.exit_strategy.repository import ExitRepository
from doxagent.exit_strategy.runner import ExitRunner
from doxagent.trade_execution.ibkr_session import IbkrSession
from tests.test_target_entry import setup as fixture
from tests.test_target_entry import start, step

setup = fixture


def model(t=0.0, q=10):
    return dict(
        position_id="pos",
        policy_revision="fixed",
        hold_new=True,
        hold_entry_at=datetime.fromtimestamp(t, UTC).isoformat(),
        fill_ids=["sample"],
        legs=[dict(con_id=1, quantity=q, entry_notional=100 * abs(q))],
    )


def m(r, mid=None, w=0.002):
    return Mark(r, r if mid is None else mid, w, 100 * (1 + r))


def test_natural_clock_and_invalid():
    h = Hold(model(0.85))
    assert not h.second(1, m(0)) and not h.healthy
    h.second(2, m(-0.04))
    h.second(3, m(-0.09))
    assert not h.healthy and h.start is None
    h.second(4, m(-0.12))
    for t in range(5, 14):
        assert h.second(t, None) is None
    assert h.second(14, m(-0.12)) == "REVIEW_TIME"
    assert h.votes == 2


@pytest.mark.parametrize("mid,expected", [(-0.09, "REVIEW_LOW"), (-0.08, None)])
def test_second_low(mid, expected):
    h = Hold(model())
    h.second(2, m(0))
    h.second(3, m(-0.08, -0.09))
    h.second(4, None)
    assert h.second(8, m(-0.08, mid)) == expected
    assert h.second(8, m(-0.20)) is None


def test_reset_and_time_limits():
    h = Hold(model())
    h.second(2, m(0.02))
    h.second(3, m(-0.25))
    h.second(8, m(-0.079))
    assert h.start is None and h.healthy
    h.second(60, m(-0.08))
    assert h.second(120, m(-0.08)) == "REVIEW_LOW"
    assert not h.second(121, m(-0.25))
    h = Hold(model())
    h.second(61, m(-0.25))
    assert h.start is None
    h = Hold(model())
    h.second(20, m(-0.25))
    assert not h.second(81, m(-0.25))
    h.reset()
    assert h.start is None and not h.healthy


def test_net_long_short_overnight():
    for q in (10, -10):
        h = Hold(model(q=q))
        mark = h.mark(86400, 99, 101)
        assert mark.r == pytest.approx((-12 - (1000 * 0.02 / 360 if q < 0 else 0)) / 1000)
        assert mark.m == 0 and mark.w == 0.02


def test_stops_and_gaps():
    h = Hold(model())
    for i in range(11):
        assert not h.five(5 * i, m(-0.12) if i < 7 else None, None, 0)
    assert h.five(55, m(-0.12), None, 0) == "ORDINARY"
    h = Hold(model())
    for t in [0, 5, 15, 20]:
        assert not h.five(t, m(-0.25), None, 0)
    assert h.five(25, m(-0.25), None, 0) == "CATASTROPHE"


def test_acceleration():
    h = Hold(model())
    assert not h.five(5, m(-0.06, -0.05, 0.005), None, 1)
    assert not h.five(10, None, None, 2)
    assert h.five(15, m(-0.06, -0.05, 0.005), None, 3) == "REGULAR"
    h = Hold(model())
    for i, r in enumerate([0.01, 0.02, -0.06, None]):
        assert not h.five(i * 5, m(r, w=0.04) if r else None, None, 0)
    assert h.five(20, m(-0.06, w=0.04), None, 0) == "INTERRUPTED"
    h = Hold(model())
    for i, r in enumerate([0.10, 0.10, 0.10, -0.10, -0.10]):
        assert not h.five((i + 1) * 5, m(r), None, i + 1)


@pytest.mark.parametrize("width,permit", [(0.005, True), (0.00501, False)])
def test_permit_at_first_alarm_recovery(width, permit):
    h = Hold(model())
    for t in (5, 10, 15):
        assert not h.five(t, m(0.065), 1, 0)
    assert h.line == 0
    for t in range(20, 45, 5):
        assert not h.five(t, m(-0.01, w=width), 1, 0)
    assert h.five(45, m(-0.01, w=width), 1, 0) == (None if permit else "PROFIT")
    assert h.permit is permit
    if permit:
        z = Hold(dict(model(), hold=h.durable()))
        assert z.permit and not z.degraded and z.line == 0 and z.start is None
        for t in range(50, 80, 5):
            assert not z.five(t, m(-0.01, w=0.03), None, 0)
        assert z.five(80, m(-0.03, w=0.03), None, 0) == "PROFIT"


@pytest.mark.parametrize("bad", [None, {}, {"permit": True}, ["bad"]])
def test_recovery_never_invents_permission(bad):
    h = Hold(dict(model(), hold=bad, hold_new=False))
    assert h.degraded and not h.permit
    for t in range(11):
        assert not h.five(t * 5, m(-0.12), 1, t)
    assert h.five(55, m(-0.12), 1, 11) == "ORDINARY"
    assert h.five(60, m(-0.25), 1, 12) == "ORDINARY"
    h.five(65, m(-0.25), 1, 13)
    assert h.five(70, m(-0.25), 1, 14) == "CATASTROPHE"


def test_cache_boundary(monkeypatch):
    s = IbkrSession(SimpleNamespace(account_type="MARGIN"))
    s.healthy = True
    contract = dict(con_id=1, exchange="SMART")
    key = 1, "SMART"
    monkeypatch.setattr(time, "time", lambda: 50.4)
    s.quotes[key] = dict(
        bid=39,
        ask=41,
        generation=(1, 1),
        request_id=1,
        subscribed_mono=1,
        bid_received_mono=2,
        ask_received_mono=2,
        market_data_type=1,
        bid_size=1,
        ask_size=1,
    )
    s.track_close(contract, True)
    assert s.completed_quote(contract, 50)[1] is None
    monkeypatch.setattr(time, "time", lambda: 51.05)
    s._before_change(key)
    s.quotes[key]["bid"] = 40
    token, previous = s.completed_quote(contract, 51)
    assert quote_quality(previous, 3, POLICY) == "WIDE_SPREAD"
    assert quote_quality(s.quotes[key], 3, POLICY) == "OK"
    s.quotes[key]["subscribed_mono"] = 4
    other, previous = s.completed_quote(contract, 51)
    assert other != token and previous is None
    s.track_close(contract, False)
    assert not s.close_views


def filled(setup):
    clock, repo, rev, ex, b = setup
    offers = []
    repo.sampling_ready = offers.append
    start(setup, config=dict(exit_strategy="HOLD_FREEZE2"))
    step(setup)
    a = b.sent[0]
    b.fill(a, 3, 100)
    step(setup)
    assert not offers
    clock.advance(1)
    final = clock().isoformat()
    b.fill(a, a["quantity"] - 3, 100)
    b.order_event(a, "Filled")
    clock.advance(2)
    for _ in range(3):
        if step(setup)["state"] == "DONE":
            break
    assert len(offers) == 1
    v = offers[0]
    assert v["hold_entry_at"] == final and v["sample_from"] == clock().isoformat()
    assert ExitRepository(repo.journal).policy(v["policy_revision"]) == POLICY
    return v


def test_hold_confirm_commit_wake_and_fee_race(setup):
    clock, repo, rev, ex, b = setup
    v = filled(setup)

    async def run():
        r = ExitRunner(ex)
        calls = []
        ex.wake_jobs = lambda: calls.append(1)
        p = Position(v, clock().timestamp())
        r.windows["v2"] = PriceWindow()
        r.hold.active["v2"] = p
        p.read = lambda runner, t, now: ("OK", m(0 if t % 100 == 4 else -0.13), {})
        p.h.healthy = True
        clock.advance(3)
        t = int(clock().timestamp())
        p.advance(r, t)
        assert not p.pending
        with repo.transaction() as db:
            db.execute("UPDATE ts_positions SET version=version+1 WHERE id='v2'")
        clock.advance(5)
        r.hold.fire(t + 5)
        assert p.pending
        await r.hold.writer
        assert calls == [1]
        assert repo.require("jobs", "v2:exit")["exit_reason"] == "DYNAMIC_LOSS"
        assert repo.require("jobs", "v2:exit")["hold_cutoff"]
        assert r.repository.save_hold([p.pending]) == {"v2": "STALE"}
        assert r.repository.positions()[0]["exit_evidence"]["branch"] == "REVIEW_LOW"
        await r.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "extended,bid,ask,accepted",
    [(False, 39, 41, True), (True, 39, 41, False), (True, 40, 41, True), (True, 39, 42, False)],
)
def test_dynamic_exit_execution(setup, extended, bid, ask, accepted):
    clock, repo, rev, ex, b = setup
    if extended:
        clock.value = clock().replace(hour=12)
    v = filled(setup)
    store = ExitRepository(repo.journal)
    assert store.save_hold([("v2", basis(v), {}, "DYNAMIC_LOSS", {})])["v2"] == "LOCKED"
    b.quote = lambda *a, **kw: dict(
        bid=bid,
        ask=ask,
        bid_size=1,
        ask_size=1,
        market_data_type=1,
        bid_received_at=time.time(),
        ask_received_at=time.time(),
    )
    b.quote_snapshot = lambda c: b.quote()
    n = len(b.sent)
    step(setup, "v2:exit")
    assert len(b.sent) == n + int(accepted)
    if accepted:
        assert b.sent[-1]["quantity"] == 14
    else:
        assert repo.require("jobs", "v2:exit")["state"] == "WAIT_QUOTE"


def test_read_failures_preserve_damage_and_generation_break_resets(setup, monkeypatch):
    clock, repo, rev, ex, b = setup
    v = filled(setup)

    async def run():
        runner = ExitRunner(ex)
        pos = Position(v, clock().timestamp())
        runner.windows["v2"] = PriceWindow()
        src = IbkrSession(b.profile)
        src.healthy = True
        c = b.contract("MU")
        start = int(clock().timestamp())
        now = [start]
        monkeypatch.setattr(time, "time", lambda: now[0])
        stamp = time.monotonic()
        q = dict(
            bid=100,
            ask=100.1,
            bid_size=1,
            ask_size=1,
            bid_received_mono=stamp,
            ask_received_mono=stamp,
            bid_received_at=start,
            ask_received_at=start,
            market_data_type=1,
            generation=(1, 1),
            request_id=1,
            subscribed_mono=stamp - 1,
        )
        src.quotes[c["con_id"], "SMART"] = q
        pos.attach(src, c, runner)

        def read(t, price):
            q.update(
                bid=price,
                ask=price + 0.01,
                bid_received_at=start + t - 0.2,
                ask_received_at=start + t - 0.2,
            )
            now[0] = start + t
            return pos.advance(runner, start + t)

        read(1, 100)
        read(2, 90)
        assert pos.h.healthy and pos.h.start == start + 2
        q["ask_pending"] = True
        read(3, 89)
        q["ask_pending"] = False
        assert pos.h.votes == 1
        unchanged = src.completed_quote
        src.completed_quote = lambda *_: (None, None)
        read(4, 88)
        src.completed_quote = unchanged
        assert pos.h.start == start + 2
        q["subscribed_mono"] = stamp - 0.1
        read(7, 88)
        assert pos.h.start == start + 7 and not pos.h.healthy
        assert read(17, 87)[3] == "DYNAMIC_LOSS"
        pos.disconnect()
        assert not src.close_views
        await runner.close()

    asyncio.run(run())


def test_opposite_already_locked_never_relabels(setup):
    v = filled(setup)
    clock, repo, rev, ex, b = setup
    store = ExitRepository(repo.journal)
    store.request_exit("v2", "OPPOSITE_INTENT")
    assert store.save_hold([("v2", basis(v), {}, "DYNAMIC_LOSS", {})]) == {"v2": "STALE"}
    assert repo.require("jobs", "v2:exit")["exit_reason"] == "OPPOSITE_INTENT"
    with repo.transaction(write=False) as db:
        assert (
            db.execute("SELECT count(*) FROM te_events WHERE kind='exit_decision'").fetchone()[0]
            == 1
        )


def test_fixed_manual_opposite_and_hedge_keep_existing_rules(setup):
    clock, repo, rev, ex, b = setup
    v = filled(setup)
    execution = repo.require("executions", "v2")
    job = dict(leg="EXIT", role="MAIN", hold_cutoff=v["legs"][0]["scheduled_exit"])
    for reason in ("SESSION_CUTOFF", "MANUAL_EARLY_EXIT", "OPPOSITE_INTENT", "RESIDUAL_GROUP_EXIT"):
        assert not ex.hold_extended(execution, dict(job, exit_reason=reason), "EXTENDED", clock())
    job.update(exit_reason="TRAILING_PROFIT")
    assert ex.hold_extended(execution, job, "OVERNIGHT", clock())
    assert not ex.hold_extended(execution, dict(job, role="HEDGE"), "EXTENDED", clock())
    assert not ex.hold_extended(
        execution, job, "EXTENDED", datetime.fromisoformat(job["hold_cutoff"])
    )


def test_wide_on_submit_voids_without_order(setup):
    clock, repo, rev, ex, b = setup
    clock.value = clock().replace(hour=12)
    v = filled(setup)
    store = ExitRepository(repo.journal)
    store.save_hold([("v2", basis(v), {}, "DYNAMIC_LOSS", {})])
    b.quote_snapshot = lambda c: dict(b.quote(c, "SELL"), bid=39, ask=41)
    n = len(b.sent)
    step(setup, "v2:exit")
    assert len(b.sent) == n
    assert repo.require("jobs", "v2:exit")["exit_reason"] == "DYNAMIC_LOSS"
    assert repo.attempts("v2:exit")[-1]["state"] == "NOT_SENT"
    b.quote_snapshot = lambda c: b.quote(c, "SELL")
    clock.advance(2)
    step(setup, "v2:exit")
    assert len(b.sent) == n + 1 and b.sent[-1]["quantity"] == 14


def test_second_confirm_retries_busy_without_next_grid(setup, monkeypatch):
    import sqlite3

    clock, repo, rev, ex, b = setup
    v = filled(setup)

    async def run():
        runner = ExitRunner(ex)
        mon = runner.hold
        count = []
        fn = runner.repository.save_hold

        def flaky(batch):
            count.append(1)
            if len(count) == 1:
                raise sqlite3.OperationalError("database is locked")
            return fn(batch)

        monkeypatch.setattr(runner.repository, "save_hold", flaky)
        mon.queue["v2"] = ("v2", basis(v), {}, "DYNAMIC_LOSS", {})
        await mon.flush()
        assert count == [1, 1]
        assert repo.require("jobs", "v2:exit")["exit_reason"] == "DYNAMIC_LOSS"
        await runner.close()

    asyncio.run(run())


def test_timer_and_committed_status_restore(setup):
    clock, repo, rev, ex, b = setup
    filled(setup)

    async def run():
        r = ExitRunner(ex)
        r.ensure = lambda *_: (None, None)
        await r.tick()
        p = r.hold.active["v2"]
        assert r.hold.timer and not p.h.degraded
        clock.advance(2)
        t = int(clock().timestamp())
        assert t % 5 == 0
        r.hold.fire(t)
        await r.hold.writer
        row = r.repository.positions()[0]
        assert row["hold"]["version"] == 1 and row["invalid_observations"] == 1
        assert not Hold(row).degraded
        with repo.transaction() as db:
            db.execute("UPDATE ts_positions SET payload=json_set(payload,'$.hold','broken')")
        await r.close()
        r = ExitRunner(ex)
        r.ensure = lambda *_: (None, None)
        await r.tick()
        pos = r.hold.active["v2"]
        assert pos.h.degraded
        pos.read = lambda *_: ("OK", m(-0.30), {})
        for offset in [5, 10, 15]:
            clock.advance(5)
            r.hold.fire(t + offset)
            await r.hold.writer
        assert repo.require("jobs", "v2:exit")["exit_reason"] == "DYNAMIC_CATASTROPHE"
        await r.close()

    asyncio.run(run())
