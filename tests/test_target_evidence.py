"""V2 incident regressions. No network or production database."""

import time
from decimal import Decimal as D

import pytest

from doxagent.trade_execution import target_entry as te
from doxagent.trade_execution.order_control import reduce_order, terms
from tests.test_target_entry import RULE, book, start, step
from tests.test_target_entry import setup as fixture
from tests.test_trade_execution import profile

setup = fixture


@pytest.mark.parametrize("side", ["SELL", "BUY"])
@pytest.mark.parametrize("reverse", [False, True])
def test_side_watermarks_across_sources(setup, monkeypatch, side, reverse):
    pytest.importorskip("ibapi.order_cancel")
    from doxagent.trade_execution.data_session import ReadOnlyDataSession

    ex = setup[3]
    s = ReadOnlyDataSession(profile())
    s.app = app = s._make_app()
    s.healthy = s.socket_ready = True
    c = dict(con_id=77, exchange="SMART")
    k = 77, "SMART"
    s.quote_ids[1] = s.bidask_ids[2] = k
    s.quotes[k] = dict(market_data_type=1, generation=(0, 1))
    s.bidask[k] = dict(generation=(0, 2))
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    sell = side == "SELL"
    own = "ask" if sell else "bid"
    previous = 336.01 if sell else 325
    new = 337.61 if sell else 323

    def feed(tbt, p, size=1):
        bid, ask = (320.05, p) if sell else (p, 342)
        if tbt:
            app.tickByTickBidAsk(
                2, int(now), bid, ask, size if sell else 1, 1 if sell else size, None
            )
        elif size == 1:
            app.tickPrice(1, 1, bid, None)
            app.tickSize(1, 0, 1)
            app.tickPrice(1, 2, ask, None)
            app.tickSize(1, 3, 1)
        else:
            app.tickSize(1, 0 if sell else 3, size)

    def remember(p):
        ex.remember_order(
            dict(
                id="a",
                side=side,
                contract=c,
                state="WORKING",
                limit_price=p,
                confirmed=dict(price=p),
            )
        )

    remember(previous)
    feed(not reverse, previous)
    assert ex.external_book(77, s.target_snapshot(c))["masked"] == own
    now += 0.1
    remember(new)
    now += 0.1
    outside = 342 if sell else 320.05
    feed(reverse, outside)
    good = ex.external_book(77, s.target_snapshot(c))
    assert good[own] == outside
    now += 0.1
    feed(not reverse, previous, 2)
    q = ex.external_book(77, s.target_snapshot(c))
    t = te.price_target(q, side, "EXTENDED", RULE, 5, now)
    assert t and t["mode"] == "PASSIVE", (q, t)
    assert q[own] == outside and q[own + "_received_at"] == good[own + "_received_at"]
    if sell:
        assert D(t["limit_price"]) == D("337.61")


def test_late_clean_start_keeps_clock(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    clock.advance(12)
    job = step(setup)
    assert b.sent and job["entry"]["anchor"]["price"] == "100.50", job
    clock.advance(23)
    step(setup)
    assert len(b.cancels) == 1


def test_cap_is_visible_until_actual_release(setup):
    clock, repo, _, ex, b = setup
    start(setup, side="SHORT")
    step(setup)
    ex.drain_events()
    a = repo.require("attempts", b.sent[0]["id"])
    packet = dict(status="Submitted", filled="0", connection_generation=1)
    reduce_order(a, dict(packet, price_cap=102, received_at=10))
    reduce_order(a, dict(terms(a), **packet, source="open"))
    ex.remember_order(a)
    assert a["held"]
    assert ex.external_book(9939, book(97, 102)).get("masked") == "ask"
    reduce_order(a, dict(packet, price_cap=0, received_at=9))
    assert a["held"]
    reduce_order(a, dict(packet, price_cap=0, received_at=11))
    ex.remember_order(a)
    assert not a["held"]
    assert ex.external_book(9939, book(97, 102)).get("masked") == "ask"
    assert not ex.external_book(9939, book(97, 102, time.time() + 1)).get("masked")


def test_warning_only_mask_and_sustained_cap(setup):
    clock, repo, _, ex, b = setup
    start(setup, side="SHORT")
    step(setup)
    a = b.sent[0]
    packet = dict(order_id=a["order_id"], client_id=a["client_id"], connection_generation=1)
    b.sink(
        "error",
        dict(
            packet, code=2161, message="price of your Limit Order to 102 or a more aggressive price"
        ),
    )
    ex.drain_events()
    current = repo.require("attempts", a["id"])
    assert current["state"] == "WORKING" and not current.get("held")
    assert ex.external_book(9939, book(98, 102)).get("masked") == "ask"

    def no_sync():
        pytest.fail("A working cap alone is not a reconciliation gap")

    b.sync = no_sync
    b.sink(
        "order",
        dict(packet, status="Submitted", price_cap=103, filled="0", received_at=time.time()),
    )
    b.order_event(a, "Submitted")
    ex.drain_events()
    assert ex.external_book(9939, book(98, 103)).get("masked") == "ask"
    for i in range(12):
        clock.advance(0.5)
        b.quote_price = 100 + i % 2
        step(setup)
    assert not b.cancels and len(b.sent) == 1
    b.sink(
        "order", dict(packet, status="Submitted", price_cap=0, filled="0", received_at=time.time())
    )
    step(setup)
    assert len(b.sent) == 2 and b.sent[-1]["order_id"] == a["order_id"]
    b.sink(
        "order",
        dict(packet, status="Submitted", why_held="locate", filled="0", received_at=time.time()),
    )
    clock.advance(29)
    step(setup)
    assert len(b.cancels) == 1
    assert step(setup)["state"] == "DONE"


@pytest.mark.parametrize("duration", [0.6, 1.4])
def test_progressive_downsize_with_slow_moving_preview(setup, duration):
    clock, repo, _, ex, b = setup
    start(setup, side="SHORT")
    b.quote_price = 5.74
    orig = b.what_if

    def slow(c, n, **kw):
        b.margin = D(kw["price"]) * kw["quantity"] * 2
        clock.advance(duration)
        b.quote_price = 5.76
        return orig(c, n, **kw)

    b.what_if = slow
    job = step(setup)
    assert [k["quantity"] for _, k in b.estimates] == [261, 174]
    assert b.margin <= 2000 and len(b.sent) == 1
    assert job["entry"]["Q"] == b.sent[0]["quantity"] == 174


def test_price_runs_away_during_whatif_then_stabilizes(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    orig = b.what_if
    prices = iter([116, 91, 105, 105])

    def slow(c, n, **kw):
        b.quote_price = next(prices)
        clock.advance(1.4)
        return orig(c, n, **kw)

    b.what_if = slow
    job = step(setup)
    assert len(b.estimates) == 4 and len(b.sent) == 1 and not b.cancels
    assert b.sent[0]["quantity"] <= min(k["quantity"] for _, k in b.estimates)
    assert b.sent[0]["limit_price"] == job["entry"]["auth"]["p0"]


def test_preview_crossing_deadline_does_not_submit(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    clock.advance(34)
    orig = b.what_if

    def slow(*a, **kw):
        clock.advance(1.4)
        return orig(*a, **kw)

    b.what_if = slow
    assert step(setup)["state"] == "DONE"
    assert len(b.estimates) == 1 and not b.sent
    assert repo.require("executions", "v2")["entry_reason"] == "ENTRY_WINDOW_ENDED"


def test_late_precut_fill_correction_and_completion(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    clock.advance(3)
    b.fill(a, 1, 100)
    step(setup)
    clock.advance(6)
    pending = []
    sink = b.sink
    b.sink = lambda k, v: pending.append((k, v))
    b.fill(a, 2, 95)
    b.sink = sink
    clock.advance(1)
    first = step(setup)["entry"]["anchor"]
    assert first["q"] == 1
    sink(*pending[0])
    second = step(setup)["entry"]["anchor"]
    assert second["q"] == 3 and D(second["limit"]) <= D(first["limit"])
    fill = pending[0][1]
    sink("fill", dict(fill, exec_id=fill["exec_id"][:-2] + "02", price="99"))
    third = step(setup)["entry"]["anchor"]
    assert third["q"] == 3 and D(third["limit"]) <= D(second["limit"])
    clock.advance(2)
    b.fill(a, 11, 100)
    b.order_event(a, "Filled")
    assert step(setup)["state"] == "DONE"
    assert len(repo.fills("v2:entry")) == 3
    assert repo.require("lots", "v2")["remaining_qty"] == 14
    assert len(b.estimates) == 1 and not b.cancels
    assert D(repo.require("jobs", "v2:entry")["entry"]["entry_cost"]) == 1398


def test_fully_filled_before_cut_terminal_after_cut(setup):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 1, 99)
    clock.advance(8)
    b.fill(a, 13, 100)
    clock.advance(3)
    step(setup)
    assert not b.cancels
    b.order_event(a, "Filled")
    assert step(setup)["state"] == "DONE"
    assert repo.require("executions", "v2")["entry_reason"] == "ORDER_FILLED"


def test_hedge_qualification_does_not_gate_worker(tmp_path):
    import asyncio
    import threading

    from doxagent.trade_execution.worker import run_worker
    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    clock, repo, _, ex, b = data
    start(data, config=dict(hedge_enabled=True, margin_index_etf="BE", hedge_ratio="0.5"))
    orig = b.contract
    waiting = threading.Event()
    release = threading.Event()

    def blocked(sym, *a, **kw):
        if sym == "BE":
            waiting.set()
            release.wait(5)
        return orig(sym, *a, **kw)

    b.contract = blocked

    async def run():
        task = asyncio.create_task(run_worker(ex))
        try:
            assert await asyncio.to_thread(waiting.wait, 2)
            for _ in range(150):
                if b.sent:
                    break
                await asyncio.sleep(0.01)
            assert b.sent and b.sent[0]["contract"]["symbol"] == "MU"
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_boundary_capture_and_cancel_require_market_side(setup, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from doxagent.trade_execution import target_execution as flow
    from doxagent.trade_execution.data_session import ReadOnlyDataSession

    pytest.importorskip("ibapi.order_cancel")
    clock, repo, rev, ex, b = setup
    clock.value = clock().replace(hour=11)
    start(setup, side="SHORT")
    times = SimpleNamespace(time=lambda: clock().timestamp(), monotonic=time.monotonic)
    monkeypatch.setattr(flow, "time", times)
    times.time_ns = time.time_ns
    monkeypatch.setattr("doxagent.trade_execution.ibkr_session.time", times)
    s = ReadOnlyDataSession(profile())
    s.app = app = s._make_app()
    s.healthy = s.socket_ready = True
    k = 9939, "SMART"
    s.quote_ids[1] = s.bidask_ids[2] = k
    s.quotes[k] = dict(market_data_type=1, generation=(0, 1))
    s.bidask[k] = dict(generation=(0, 2))
    b.session = s
    b.subscribe_quote = lambda *a: None
    b.release_quote = lambda *a: None
    b.quote_snapshot = s.quote_snapshot
    ex.dispatch = lambda *a: None
    job = repo.require("jobs", "v2:entry")
    ctx = ex.targets[job["id"]] = dict(
        job=job,
        leases=[],
        profile=b.profile,
        broker=b,
        observed=True,
        cut_ts=clock().timestamp() + 10,
    )

    async def run():
        await flow.inputs(ex, ctx, repo.require("executions", "v2"), b.profile, b)
        ctx["inputs"] = True
        t = int(clock().timestamp())
        app.tickByTickBidAsk(2, t, 320.05, 336.01, 10, 5, None)
        clock.advance(0.1)
        app.tickPrice(1, 1, 320.05, None)
        app.tickSize(1, 0, 11)
        app.tickPrice(1, 2, 342, None)
        app.tickSize(1, 3, 6)
        ctx["observe_after"] = s.quotes[k]["ask_received_at"]
        clock.advance(0.1)
        app.tickByTickBidAsk(2, t, 320.05, 336.01, 11, 5, None)
        assert flow.target_quote(ex, ctx, b.profile, clock())[2] is None
        assert ctx["boundary_tick"]["ask"] == 342
        ctx.pop("observe_after")
        clock.advance(9.8)
        await ex.step(job["id"])
        assert repo.require("jobs", job["id"])["entry"]["anchor"]["price"] == "337.61"
        task = ctx.get("task")
        if task:
            await task
        ex.release_target(job["id"])

    asyncio.run(run())


def test_preview_warning_is_not_a_rejection(setup):
    pytest.importorskip("ibapi.order_cancel")
    from ibapi.order_state import OrderState

    from doxagent.trade_execution.ibkr_session import IbkrSession

    p = setup[4].profile
    s = IbkrSession(p, write_guard=lambda: None)
    s.app = app = s._make_app()
    app.isConnected = lambda: True
    s.healthy = True
    s.accounts = [p.expected_account_id]
    records = []
    app.placeOrder = lambda *args: records.append(args)
    req = s.start_preview(
        dict(symbol="ANNX", con_id=12, exchange="SMART", currency="USD"), 75, full=True
    )
    app.error(75, 0, 2161, "initial cap")
    assert not req["event"].is_set() and 75 not in s.invalid_previews
    state = OrderState()
    state.initMarginChange = "1400"
    state.maintMarginChange = "1000"
    state.equityWithLoanChange = "-1"
    app.openOrder(*records[0], state)
    assert s.await_preview(req)["status"] == "VALIDATED" and not s.orders


def test_cap_after_change_and_fill_before_cancel(setup):
    clock, repo, _, ex, b = setup
    start(setup, side="SHORT")
    step(setup)
    a = b.sent[0]
    b.fill(a, 1, 100)
    b.quote_price = 101
    b.order_event = lambda *_: None
    step(setup)
    updated = b.sent[-1]
    packet = dict(
        order_id=a["order_id"],
        client_id=a["client_id"],
        connection_generation=1,
        status="Submitted",
        filled="1",
        perm_id=a["order_id"] + 1000,
    )
    b.sink("order", dict(packet, price_cap=104, received_at=time.time()))
    b.sink("order", dict(terms(updated), **packet, source="open"))
    ex.drain_events()
    state = repo.require("attempts", a["id"])
    assert state["pending"]["kind"] == "REPRICE" and state.get("held")
    assert all(
        ex.external_book(9939, book(98, p)).get("masked") == "ask"
        for p in (a["limit_price"], updated["limit_price"], 104)
    )
    clock.advance(35)
    step(setup)
    b.fill(a, 2, 101)
    b.sink("order", dict(packet, status="Cancelled", source="status", filled="3"))
    assert step(setup)["state"] == "DONE"
    assert repo.require("lots", "v2")["remaining_qty"] == 3
    assert len(b.sent) == 2 and len(b.cancels) == 1


def test_v1_rollback_keeps_v2_pressure_until_terminal(setup):
    clock, repo, rev, ex, b = setup
    repo.select_version(rev, 2, "qa")
    start(setup)
    step(setup)
    repo.select_version(rev, 1, "rollback")
    acct = b.profile.expected_account_id

    def pressure():
        with repo.transaction(write=False) as db:
            return repo.other_pressure(db, acct, "another")

    assert pressure() == 502
    clock.advance(35)
    b.mode = "stuck_cancel"
    step(setup)
    assert pressure() == 502
    b.order_event(b.sent[0], "Cancelled")
    assert step(setup)["state"] == "DONE"
    assert pressure() == 0


def test_old_group_pressure_does_not_gain_false_coverage(setup):
    from doxagent.trade_execution.capital import CapitalLedger

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 14, 100)
    b.order_event(a, "Filled")
    step(setup)
    with repo.transaction() as db:
        db.execute(
            "UPDATE te_executions SET payload=json_set(payload,'$.execution_version',1,"
            "'$.allocation_policy_version',3,'$.budget_usd','1402',"
            "'$.pending_margin','1600') WHERE id='v2'"
        )
        assert len(CapitalLedger.groups(db, a["account"])) == 1
    start(setup, "another", ticker="BE")
    group = repo.require("executions", "another")
    job = repo.require("jobs", "another:entry")
    snap = b.sync()
    cycle = ex.targets.get("v2:entry", {}).get("cycle")
    if not cycle:
        import json

        with repo.transaction(write=False) as db:
            cycle = json.loads(
                db.execute("SELECT payload FROM te_account_cycles LIMIT 1").fetchone()[0]
            )
    with repo.transaction(write=False) as db:
        view = repo.risk_view(db, group, job, snap, cycle, D(1))
        assert view.funds == D(100000) - D(20000) / 5 - D(1600) - 1


def test_numeric_shrink_then_explicit_denial_only_probes_unused_floor(setup):
    _, _, _, _, b = setup
    start(setup)
    original = b.what_if
    tried = []

    def limited(*a, **kw):
        tried.append(kw["quantity"])
        if len(tried) == 2:
            raise RuntimeError("IBKR_201: insufficient margin")
        b.margin = 3000 if len(tried) == 1 else 900
        return original(*a, **kw)

    b.what_if = limited
    step(setup)
    assert len(tried) == 3 and tried[0] > tried[1] > tried[2] == 4
    assert len(b.sent) == 1 and b.sent[0]["quantity"] == 4


def test_eight_jobs_reuse_restored_account_stream(tmp_path):
    import asyncio

    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    _, repo, _, ex, b = data
    b.healthy = b.resident_account = True
    original = b.sync
    count = 0

    def sync():
        nonlocal count
        count += 1
        return dict(original(), connection_generation=b.connection_generation)

    b.sync = sync
    b.resident_snapshot = lambda: dict(original(), connection_generation=1) if count else None
    jobs = []
    for n in range(8):
        name = "KEY" + chr(65 + n)
        start(data, name, ticker=name)
        jobs.append(repo.require("jobs", name + ":entry"))

    async def run():
        return await asyncio.gather(*(ex.entry_snapshot(b, j) for j in jobs))

    snaps = asyncio.run(run())
    assert count == 1
    assert sum(s.get("source") == "STREAM" for s in snaps) == 7


def test_restricted_order_session_change_requires_withdrawal(setup):
    _, repo, _, ex, b = setup
    start(setup, side="SHORT")
    step(setup)
    a = b.sent[0]
    packet = dict(order_id=a["order_id"], client_id=a["client_id"], connection_generation=1)
    b.sink(
        "order",
        dict(packet, status="Submitted", price_cap=102, filled="0", received_at=time.time()),
    )
    ex.drain_events()
    b.connection_generation += 1
    step(setup)
    assert len(b.cancels) == 1
    assert repo.require("attempts", a["id"])["cancel_intent"]["reason"] == "SESSION_CHANGED"
