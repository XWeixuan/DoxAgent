"""No IB client or network. Assertion points are actions, not just final state."""

import asyncio
import sqlite3
from decimal import Decimal as D

import pytest

from doxagent.trade_execution import groups
from doxagent.trade_execution.executor import Executor
from tests.test_target_entry import start
from tests.test_trade_execution_shared_equity import setup_shared

A = "DU_TEST"


@pytest.fixture
def lab(tmp_path):

    f = setup_shared(tmp_path)
    c, r, v, e, b = f
    start(f, "B", ticker="BE")
    b.mode = "fill"
    b.cumulative = {}
    b.connection_generation = 1
    orig = b.sync
    b.sync = lambda: dict(orig(), connection_generation=1, history_complete=True)
    b.resident_snapshot = lambda: b.sync()
    b.account_stream_valid = b.healthy = True
    b.refresh_account = lambda: None
    _s = b.sink

    def emit(k, val):
        if k == "order":
            val = dict(
                val, perm_id=1000 + val["order_id"], connection_generation=1, source="status"
            )
        _s(k, val)

    b.sink = emit
    return f


def fill(b, a, qty, ex="SHARED1.01", price=100, **other):
    return dict(
        dict(
            account=A,
            client_id=a["client_id"],
            order_id=a["order_id"],
            order_ref=a["order_ref"],
            con_id=a["contract"]["con_id"],
            exec_id=ex,
            quantity=str(qty),
            cum_qty=str(qty),
            price=str(price),
            side=a["side"],
            time=b.clock().isoformat(),
        ),
        **other,
    )


async def step(e, j, n=5):
    for _ in range(n):
        e.drain_events()
        if e.repository.require("jobs", j)["state"] in ["DONE", "FAILED"]:
            break
        await e.step(j)
        if t := e.targets.get(j, {}).get("task"):
            await asyncio.wait([t], timeout=1)
        await asyncio.sleep(0)
    e.drain_events()


def close(r, c, n="B"):
    with r.transaction() as db:
        groups.request_group_exit(
            r, db, r.require("executions", n, db=db), c().isoformat(), "MANUAL"
        )
        groups.advance(r, n, db=db)


def revise(r, e, b, job, qty):
    a = r.attempts(job)[0]
    original = r.fills(job)[0]
    record = fill(b, a, qty, original["exec_id"][:-1] + "2", time=original["time"])
    b.positions[record["con_id"]] += (qty - int(D(original["quantity"]))) * (
        1 if a["side"] == "BUY" else -1
    )
    b.sink("fill", record)
    e.drain_events()
    return record


def witness(b, r, *jobs):
    previous = b.sync

    def sync():
        data = previous()
        facts = {}
        for j in jobs:
            for f in r.fills(j):
                facts[f["exec_id"]] = (
                    r.require("attempts", f["attempt_id"])["perm_id"],
                    f["con_id"],
                    f["side"],
                    f["quantity"],
                    f["price"],
                )
        data["_order_proof"] = ([], facts)
        return data

    b.sync = sync


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["old", "proof", "reopen"])
async def test_revised_exit_needs_positive_evidence(lab, mode):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    revise(r, e, b, "B:entry", 11)
    close(r, c)
    c.advance(2)
    if mode != "old":
        witness(b, r, "B:entry")
    if mode == "reopen":
        old = b.sync

        def sync():
            z = old()
            z["_order_proof"][0].append((b.sent[0]["order_id"] + 1000, 1, 0))
            return z

        b.sync = sync
    for _ in range(3):
        await step(e, "B:exit", 1)
        c.advance(6)
    assert [o["quantity"] for o in b.sent] == ([14, 11] if mode == "proof" else [14])
    if mode == "proof":
        assert b.positions[2] == 0
        assert r.require("executions", "B")["group_state"] == "CLOSED"
        assert r.attempts("B:entry")[0]["broker_filled"] == "14"
    else:
        assert r.require("jobs", "B:exit")["state"] == "RECONCILE_REQUIRED"


@pytest.mark.asyncio
async def test_active_oversize_cancels_before_sync_or_write(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    close(r, c)
    c.advance(1)
    b.mode = "unfilled"
    await step(e, "B:exit", 1)
    trace = []
    b.cancel = lambda a: trace.append(("cancel", a["order_id"]))
    original = b.sync
    b.sync = lambda: (trace.append(("sync", 0)), original())[1]
    revise(r, e, b, "B:entry", 11)
    assert trace == [("cancel", b.sent[-1]["order_id"])]
    lock = sqlite3.connect(r.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        r.fast_loop = __import__("threading").get_ident()
        with pytest.raises(sqlite3.OperationalError):
            await e.step("B:exit")
    finally:
        lock.rollback()
        lock.close()
        r.fast_loop = None
    assert len(trace) == 1
    await e.step("B:exit")
    assert r.attempts("B:exit")[-1]["cancel_sent_at"]
    assert [k for k, n in trace].count("cancel") == 1 and len(b.sent) == 2


@pytest.mark.asyncio
async def test_shared_hedge_revised_and_two_independent_exits(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    b.symbols = dict(b.symbols, TQQQ=5)
    b.prices["TQQQ"] = D(100)
    for n, sym, side, ratio in zip(
        "XYZ", ("MU", "ONDS", "OTHER"), ("SHORT", "LONG", "SHORT"), (".36", ".36", ".21")
    ):
        start(
            lab,
            n,
            ticker=sym,
            side=side,
            config=dict(hedge_enabled=True, margin_index_etf="TQQQ", hedge_ratio=ratio),
        )
        await step(e, n + ":entry")
        await step(e, n + ":hedge:entry")
    assert b.positions[5] == 3
    revise(r, e, b, "Z:hedge:entry", 2)
    witness(b, r, "Z:hedge:entry")
    assert r.require("executions", "Z")["hedge_filled_qty"] == 2
    for n, expected in (("X", -3), ("Y", 2)):
        close(r, c, n)
        for leg in (":exit", ":hedge:exit"):
            for _ in range(3):
                c.advance(1)
                await step(e, n + leg, 1)
        assert b.positions[5] == expected
    assert r.require("executions", "Z")["leg_quantities"]["HEDGE"] == "2"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["partial", "before", "preview", "commit", "wire", "covered"])
async def test_money_reordered(lab, stage):
    c, r, v, e, b = lab
    b.mode = "unfilled"
    b.available = D(6600)
    old = b.sync

    def sync():
        val = old()
        for k in ("AvailableFunds", "LookAheadAvailableFunds"):
            val["account_values"][k]["asof"] = c().timestamp() - (0 if stage == "covered" else 90)
        return val

    b.sync = sync
    await step(e, "B:entry", 1)
    a = b.sent[0]
    b.order_event(a, "Submitted")
    e.drain_events()
    called = []

    def partial():
        if called:
            return
        called.append(stage)
        b.positions[2] = 5
        b.cumulative[a["id"]] = 5
        b.sink("fill", fill(b, a, 5, "PART.01", time=a["sent_at"]))
        if stage != "partial":
            b.order_event(a, "Cancelled")

    if stage == "partial":
        partial()
        e.drain_events()
    b.cancel = lambda a: b.order_event(a, "Cancelled")
    c.advance(36)
    await step(e, "B:entry", 5)
    if stage in {"before", "covered"}:
        partial()
        e.drain_events()
    c.advance(1)
    start(lab, "A", ticker="MU")
    start(lab, "C", ticker="ONDS")

    def wi(contract, n, **kw):
        if contract["symbol"] == "ONDS" and stage == "preview":
            partial()
        im = (4000 if kw["quantity"] > 7 else 1900) if contract["symbol"] == "MU" else 500
        return dict(
            status="VALIDATED",
            rows=[
                dict(
                    initial_margin_change=str(im),
                    maintenance_margin_change="300",
                    equity_with_loan_change="-2",
                )
            ],
        )

    b.what_if = wi
    await step(e, "A:entry")
    commit = r.commit_action

    def interpose(*args, **kw):
        if stage == "commit":
            partial()
            e.drain_events()
        value = commit(*args, **kw)
        if stage == "wire":
            partial()
            e.drain_events()
        return value

    r.commit_action = interpose
    e.sync_cache.clear()
    await step(e, "C:entry", 6)
    assert called
    assert [(o["job_id"], o["quantity"]) for o in b.sent] == [("B:entry", 14), ("A:entry", 7)] + (
        [("C:entry", 14)] if stage == "covered" else []
    )
    assert r.require("executions", "B")["commitments"]["MAIN"]["funds"] == "502"
    assert r.require("lots", "B")["remaining_qty"] == 5


@pytest.mark.asyncio
async def test_wire_correction_before_main_settlement(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry", 1)
    assert r.attempts("B:entry")[0]["state"] != "SETTLED"
    revise(r, e, b, "B:entry", 11)
    witness(b, r, "B:entry")
    c.advance(36)
    for _ in range(5):
        await step(e, "B:entry", 3)
        c.advance(6)
    a = r.attempts("B:entry")[0]
    assert a["state"] == "SETTLED" and a["fill_reconciliation"]["qty"] == 11
    assert a["broker_filled"] == "14"
    close(r, c)
    await step(e, "B:exit")
    assert [z["quantity"] for z in b.sent] == [14, 11]


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [False, True])
async def test_exit_revision_reopens_exact_residual(lab, before):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    close(r, c)
    c.advance(1)
    await step(e, "B:exit", 1 if before else 5)
    if not before:
        assert r.require("executions", "B")["group_state"] == "CLOSED"
    revise(r, e, b, "B:exit", 11)
    witness(b, r, "B:exit")
    for i in range(9):
        c.advance(6)
        await step(e, "B:exit", 1)
    assert [z["quantity"] for z in b.sent] == [14, 14, 3], r.require("jobs", "B:exit")
    assert b.positions[2] == 0 and r.require("executions", "B")["group_state"] == "CLOSED"


@pytest.mark.asyncio
async def test_main_reappears_hedge_exit_loses_eligibility(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    b.symbols = dict(b.symbols, TQQQ=5)
    b.prices["TQQQ"] = D(100)
    start(
        lab,
        "X",
        ticker="MU",
        side="SHORT",
        config=dict(hedge_enabled=True, margin_index_etf="TQQQ", hedge_ratio=".36"),
    )
    await step(e, "X:entry")
    await step(e, "X:hedge:entry")
    close(r, c, "X")
    c.advance(1)
    await step(e, "X:exit")
    b.mode = "unfilled"
    await step(e, "X:hedge:exit", 1)
    assert b.sent[-1]["job_id"] == "X:hedge:exit"
    gone = []
    b.cancel = lambda a: gone.append(a["id"])
    revise(r, e, b, "X:exit", 12)
    assert gone == [b.sent[-1]["id"]]
    assert r.require("lots", "X")["remaining_qty"] == 3


@pytest.mark.asyncio
async def test_cold_day_and_sqlite_lock_allow_pending_withdraw(lab):
    import threading

    from doxagent.trade_execution.exit_safety import pending_groups

    c, r, v, e, b = lab
    await step(e, "B:entry")
    close(r, c)
    c.advance(1)
    b.mode = "unfilled"
    await step(e, "B:exit", 1)
    begun = threading.Event()
    release = threading.Event()
    old = e.sessions.market_venue

    def cold(at):
        begun.set()
        assert release.wait(2)
        return old(at)

    e.sessions.market_venue = cold
    warm = asyncio.create_task(e.prepare_day(c()))
    assert await asyncio.to_thread(begun.wait, 1)
    trace = []
    b.cancel = lambda a: trace.append(a["id"])
    gate = sqlite3.connect(r.journal.path)
    gate.execute("BEGIN IMMEDIATE")
    try:
        await asyncio.to_thread(b.sink, "fill", fill(b, b.sent[0], 11, "SHARED1.02"))
        assert r.pending_fills
        for name in pending_groups(r):
            e.protect_exits(name)
        assert trace == [b.sent[-1]["id"]] and not warm.done()
    finally:
        gate.rollback()
        gate.close()
        release.set()
        await warm


@pytest.mark.parametrize("mode", ["same", "price", "triggered"])
def test_hold_recheck_lifecycle(tmp_path, mode):
    from doxagent.exit_strategy.hold import basis
    from doxagent.exit_strategy.repository import ExitRepository
    from doxagent.exit_strategy.runner import ExitRunner
    from tests.test_hold_freeze2 import filled
    from tests.test_trade_execution import setup

    f = setup.__wrapped__(tmp_path)
    c, r, v, e, b = f
    pos = filled(f)
    h = ExitRepository(r.journal)
    original = r.fills("v2:entry")[0]
    c.advance(10)
    b.sink(
        "fill",
        dict(
            original,
            exec_id=original["exec_id"][:-1] + "2",
            price=original["price"] if mode == "same" else "99",
        ),
    )
    e.drain_events()
    value = h.positions()[0]
    if mode == "same":
        assert basis(pos) == basis(value) and not value.get("basis_invalid")
        return
    assert value["basis_invalid"] and value["hold_recheck"]
    if mode == "triggered":
        assert h.save_hold([("v2", basis(pos), {}, "HOLD_LOSS", {"decision_at": c().isoformat()})])
        assert r.require("executions", "v2").get("exit_requested_at")
        return

    async def check():
        run = ExitRunner(e)
        run.ensure = lambda *a: (None, None)
        try:
            run.hold.sync(value)
            await asyncio.gather(*run.hold.rechecks.values())
            assert "v2" in run.hold.active
        finally:
            await run.close()

    asyncio.run(check())
    now = h.positions()[0]
    assert not now["basis_invalid"] and now["sample_from"] > pos["sample_from"]


@pytest.mark.asyncio
async def test_thread_not_loaded_missing_index_never_deleted(tmp_path):
    from types import SimpleNamespace

    from doxagent.codex_worker.thread_lifecycle import ThreadStateUnverified
    from tests.test_w3_thread_lifecycle import (
        JobStore,
        LocalWorkspaceStore,
        Transport,
        WorkerJob,
        WorkerThreadLifecycle,
        request,
    )

    store = JobStore(tmp_path)
    store.save(
        WorkerJob(
            job_id="test",
            run_id="w3-template-test",
            attempt_id="init",
            status="succeeded",
            thread_id="mother",
            final_response='{"ready":true}',
        ),
        request(),
    )
    client = Transport()
    obj = WorkerThreadLifecycle(
        SimpleNamespace(store=store, get=store.get), LocalWorkspaceStore(tmp_path), client
    )
    await obj.register_template("test")

    async def unloaded(method, params):
        if method == "thread/read":
            raise RuntimeError("thread not loaded")
        assert method == "thread/list"
        return dict(data=[])

    client.request = unloaded
    with pytest.raises(ThreadStateUnverified):
        await obj.status("mother")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["late", "committed", "active", "fresh"])
async def test_frozen_main_cutoff(lab, mode):
    c, r, v, e, b = lab
    c.value = c.value.replace(hour=19, minute=29, second=54)
    if mode == "fresh":
        c.advance(7)
    start(lab, "X", ticker="MU")
    if mode == "late":
        c.advance(6)
    elif mode == "committed":
        orig = r.commit_action

        def expire(*a, **kw):
            result = orig(*a, **kw)
            c.advance(6)
            return result

        r.commit_action = expire
    elif mode == "active":
        b.mode = "unfilled"
    calls = []

    def cancel(a):
        calls.append(a["id"])
        b.order_event(a, "Cancelled")

    b.cancel = cancel
    await step(e, "X:entry", 1)
    if mode == "active":
        c.advance(6)
    await step(e, "X:entry", 4)
    assert len(b.sent) == int(mode in ("fresh", "active"))
    assert len(calls) == int(mode == "active")
    if mode != "fresh":
        assert r.require("jobs", "X:entry")["reason"] == "CYCLE_CLOSED"


@pytest.mark.asyncio
async def test_unrelated_fill_between_submit_intent_and_wire(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    start(lab, "X", ticker="MU")
    await step(e, "X:entry")
    close(r, c)
    c.advance(1)
    original = r.mark_submitting

    def change(*a, **kw):
        value = original(*a, **kw)
        previous = r.fills("X:entry")[0]
        b.sink("fill", dict(previous, exec_id=previous["exec_id"][:-1] + "2"))
        return value

    r.mark_submitting = change
    await step(e, "B:exit", 1)
    assert [i["job_id"] for i in b.sent] == ["B:entry", "X:entry", "B:exit"]


@pytest.mark.asyncio
async def test_restart_reconcile_before_selling_old_position(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    a = b.sent[0]
    close(r, c)
    c.advance(1)
    b.positions[2] = 11
    b.sink("fill", fill(b, a, 11, "SHARED1.02", time=a["sent_at"]))
    e2 = Executor(r, broker_factory=lambda *a, **kw: b)
    await step(e2, "B:exit", 2)
    assert len(b.sent) == 1
    witness(b, r, "B:entry")
    for _ in range(4):
        c.advance(6)
        await step(e2, "B:exit", 1)
    assert [i["quantity"] for i in b.sent] == [14, 11]
    assert r.require("executions", "B")["group_state"] == "CLOSED" and not b.positions[2]


@pytest.mark.asyncio
async def test_contract_gap_clears_without_failure_latch(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    close(r, c)
    c.advance(1)
    r.journal.set("execution_event_gaps", "key", dict(account=A, con_id=2))
    await step(e, "B:exit", 1)
    assert not r.journal.get("execution_exit_locks", "B:exit") and len(b.sent) == 1
    with r.transaction() as db:
        db.execute(
            "DELETE FROM runtime_values WHERE namespace='execution_event_gaps' AND key='key'"
        )
    c.advance(6)
    await step(e, "B:exit")
    assert [i["quantity"] for i in b.sent] == [14, 14] and b.positions[2] == 0


@pytest.mark.asyncio
async def test_dual_balance_cache_keys_in_both_directions(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    start(lab, "X", ticker="MU")
    c.advance(2)
    snap = await e._sync(b, A, force=True)
    gap = dict(snap, coverage=dict(snap["coverage"], contracts=[]))

    def read(s):
        with r.transaction(write=False) as db:
            return r.risk_view(
                db,
                r.require("executions", "X", db=db),
                r.require("jobs", "X:entry", db=db),
                s,
                {"equity": "20000"},
                D(0),
            ).funds

    x, y = read(snap), read(gap)
    assert x - y == D("502")
    for v in [gap, snap, gap, snap]:
        hot = read(v)
        r.charges.clear()
        assert hot == read(v)


def test_execution_snapshot_witness_scope():
    from types import SimpleNamespace

    from tests.test_trade_sync_protocol import snapshot_session

    s, calls, events = snapshot_session()
    s.connect()
    stub = s.app
    app = s.app = s._make_app()
    s.next_id = 5
    for name in ["reqPositions", "cancelPositions", "reqAccountUpdates", "reqCompletedOrders"]:
        setattr(app, name, getattr(stub, name))
    account = s.profile.expected_account_id
    contract = SimpleNamespace(conId=2, exchange="SMART")
    order = SimpleNamespace(
        whatIf=False,
        account=account,
        action="BUY",
        totalQuantity=14,
        orderType="LMT",
        lmtPrice=100,
        orderRef="test",
        clientId=3,
        permId=9,
        tif="DAY",
        outsideRth=True,
    )

    def open_orders():
        app.openOrder(4, contract, order, SimpleNamespace(status="Submitted"))
        app.openOrderEnd()

    app.reqOpenOrders = open_orders

    def executions(request, filt):
        for num, label, owner in [
            (-1, "push", account),
            (request, "different", "OTHER"),
            (request, "x.02", account),
        ]:
            row = SimpleNamespace(
                acctNumber=owner,
                execId=label,
                clientId=3,
                orderId=4,
                orderRef="test",
                permId=9,
                shares=11,
                cumQty=11,
                price=100,
                side="BOT",
                time="20261231 10:10:10",
            )
            app.execDetails(num, contract, row)
        stub.reqExecutions(request, filt)
        app.execDetailsEnd(request)

    app.reqExecutions = executions
    opened, facts = s.sync()["_order_proof"]
    assert opened == ((9, 3, 4),) and facts == {"x.02": (9, 2, "BUY", "11", "100")}
    assert not s.requests
    app.reqOpenOrders = app.openOrderEnd
    app.reqExecutions = stub.reqExecutions
    assert s.sync()["_order_proof"] == ((), {})


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
async def test_post_close_signed_gap_and_later_restoration(lab, direction):
    c, r, v, e, b = lab
    start(lab, "X", ticker="MU", side=direction)
    await step(e, "X:entry")
    close(r, c, "X")
    c.advance(2)
    await step(e, "X:exit")
    initial = b.sent[0]["quantity"]
    record = revise(r, e, b, "X:entry", initial - 3)
    assert r.require("executions", "X")["group_state"] == "EXIT_BLOCKED"
    gap = r.journal.values("execution_event_gaps")[0]
    assert gap["signed_quantity"] == (-3 if direction == "LONG" else 3)
    assert gap["order_id"] == b.sent[-1]["order_id"] and gap["group"] == "X"
    b.sink(
        "fill",
        dict(
            record,
            exec_id=record["exec_id"][:-1] + "3",
            quantity=str(initial),
            cum_qty=str(initial),
        ),
    )
    b.positions[record["con_id"]] = 0
    e.drain_events()
    assert not r.journal.values("execution_event_gaps")
    assert r.require("executions", "X")["group_state"] == "CLOSED" and len(b.sent) == 2


@pytest.mark.asyncio
async def test_late_older_revision_unchanged_and_external_review_retries(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    record = revise(r, e, b, "B:entry", 11)
    b.sink("fill", dict(record, exec_id=record["exec_id"][:-1] + "3", quantity="10", cum_qty="10"))
    b.sink("fill", record)
    e.drain_events()
    assert r.require("lots", "B")["remaining_qty"] == 10
    assert r.attempts("B:entry")[0]["broker_filled"] == "14"
    close(r, c)
    c.advance(1)
    witness(b, r, "B:entry")
    await step(e, "B:exit", 1)
    assert len(b.sent) == 1
    b.positions[2] = 10
    c.advance(6)
    await step(e, "B:exit")
    assert [o["quantity"] for o in b.sent] == [14, 10]


@pytest.mark.asyncio
async def test_hedge_resize_final_detail(lab):
    from doxagent.v2_read.executions import allocation_detail

    c, r, v, e, b = lab
    b.symbols = dict(b.symbols, TQQQ=5)
    b.prices["TQQQ"] = D(100)
    start(
        lab,
        "X",
        ticker="MU",
        side="SHORT",
        config=dict(hedge_enabled=True, margin_index_etf="TQQQ", hedge_ratio=".36"),
    )
    await step(e, "X:entry")
    await step(e, "X:hedge:entry")
    revise(r, e, b, "X:entry", 3)
    g = r.require("executions", "X")
    assert g["hedge_deviation"]["delta"] == 4 and g["hedge_status"] == "HEDGE_INCOMPLETE"
    assert "目标 1 股 / 成交 5 股 / 偏差 +4 股" in allocation_detail(g)["allocation_detail"]
    assert len(b.sent) == 2


@pytest.mark.asyncio
async def test_ready_trade_bypasses_unfinished_calendar_warm(lab):
    c, r, v, e, b = lab
    e.sessions.signal_cycle(c())
    e.sessions.market_venue(c())
    e.dispatch = lambda job: None
    async with e._calendar_lock:
        await asyncio.wait_for(e.prepare_day(c()), 0.35)
        for _ in range(5):
            await step(e, "B:entry", 1)
            if b.sent:
                break
        assert len(b.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("gen", [1, 2])
async def test_corrected_terminal_when_execution_page_empty(lab, gen):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    a = b.sent[0]
    revise(r, e, b, "B:entry", 11)
    r.event(
        A,
        "order",
        dict(
            order_id=a["order_id"],
            client_id=a["client_id"],
            perm_id=1000 + a["order_id"],
            status="Cancelled",
            source="status",
            connection_generation=gen,
            filled="11",
        ),
    )
    e.drain_events()
    witness(b, r)
    close(r, c)
    c.advance(1)
    await step(e, "B:exit")
    assert len(b.sent) == (2 if gen == 1 else 1)
    if gen == 1:
        assert r.attempts("B:entry")[0]["fill_reconciliation"]["source"] == "terminal"
        assert b.sent[-1]["quantity"] == 11


@pytest.mark.asyncio
async def test_late_low_revision_cannot_cross_bind(lab):
    c, r, v, e, b = lab
    await step(e, "B:entry")
    start(lab, "X", ticker="MU")
    await step(e, "X:entry")
    b.sink("fill", fill(b, b.sent[0], 1, "reverse.02"))
    e.drain_events()
    b.sink("fill", fill(b, b.sent[1], 1, "reverse.01"))
    e.drain_events()
    assert r.journal.values("execution_event_gaps")[0]["error"] == "CORRECTION_OWNER_CONFLICT"
    assert len(r.fills("X:entry")) == 1
