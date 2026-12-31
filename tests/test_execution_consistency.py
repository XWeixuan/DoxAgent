"""V2 regression cases use the disconnected broker and disposable runtime only."""

import asyncio
import sqlite3
import threading
from datetime import datetime
from decimal import Decimal

import pytest

from doxagent.trade_execution import target_execution as target
from doxagent.trade_execution.executor import Executor
from doxagent.trade_execution.recovery import AccountRecovery, SnapshotChanged, storage_busy
from tests.test_target_entry import setup, start, step
from tests.test_trade_sync_protocol import snapshot_session

JOB = "v2:entry"
ACCOUNT = "DU_TEST"


@pytest.mark.parametrize("text,denied", [
    ("IBKR_201: insufficient margin", True),
    ("Insufficient funds for margin requirement.", True),
    ("Equity with Loan Value is below Initial Margin.", True),
    ("Equity with Loan Value must exceed Initial Margin.", True),
    ("Equity with Loan Value change is missing", False),
    ("Margin requirement unavailable", False),
    ("Equity with Loan Value field invalid", False),
    ("Insufficient historical data for equity with loan", False),
    ("MARGIN_FIELDS_CONFLICT", False),
    ("MARGIN_CHECK_UNAVAILABLE", False),
    ("Insufficient shares available for short sale", False),
])
def test_denial_evidence(text, denied):
    assert target.margin_denial(RuntimeError(text)) is denied


@pytest.mark.parametrize("stage", ["reqOpenOrders", "reqExecutions", "reqPositions",
                                   "reqAccountUpdates", "reqCompletedOrders"])
def test_generation_changed_during_snapshot(stage):
    session, calls, _ = snapshot_session()
    session.connect()
    original = getattr(session.app, stage)

    def switch(*args):
        original(*args)
        session.connection_generation += 1

    setattr(session.app, stage, switch)
    with pytest.raises(SnapshotChanged):
        session.sync()
    assert not session.requests
    assert not session.account_stream_valid


def test_real_history_not_fenced_price_controls_ambiguity(setup, monkeypatch):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    b.quote_price = 101
    with monkeypatch.context() as m:
        m.setattr(repo, "send_allowed", lambda *_: False)
        step(setup)
        step(setup)
    a = repo.attempts(JOB)[0]
    assert a["not_called"] == 3 and len(a["changes"]) == 1
    assert not ex.retired
    step(setup)
    a = repo.attempts(JOB)[0]
    assert a["pending"]["seq"] == 4 and not a["pending"]["ambiguous"]
    ex.drain_events()
    assert not repo.attempts(JOB)[0].get("pending")
    b.quote_price = 100
    step(setup)
    a = repo.attempts(JOB)[0]
    assert a["pending"]["seq"] == 5 and a["pending"]["ambiguous"]
    ex.drain_events()
    assert repo.attempts(JOB)[0]["pending"]["ambiguous"]


async def advance(ex, job=JOB):
    ex.drain_events()
    await ex.step(job)
    task = ex.targets.get(job, {}).get("task")
    if task:
        await asyncio.wait([task], timeout=2)
        assert task.done()


def async_fixture(fix):
    _, repo, _, ex, _ = fix
    start(fix)
    ex.dispatch = lambda job: None
    repo.fast_loop = threading.get_ident()
    return repo, ex


@pytest.mark.parametrize("deny", [False, True])
@pytest.mark.parametrize("busy_at", [1, 2])
def test_only_completed_probe_counts(setup, monkeypatch, deny, busy_at):
    _, repo, _, ex, b = setup
    requests = []
    allocate = repo.allocate_order_id
    calls = 0

    def allocate_once(*args):
        nonlocal calls
        calls += 1
        if calls == busy_at:
            con = sqlite3.connect(repo.journal.path, timeout=0)
            try:
                con.execute("BEGIN IMMEDIATE")
                return allocate(*args)
            finally:
                con.close()
        return allocate(*args)

    def preview(c, n, **kw):
        q = kw["quantity"]
        requests.append(q)
        if deny and q > 4:
            raise RuntimeError("insufficient funds")
        return dict(status="VALIDATED", rows=[dict(
            initial_margin_change=str(Decimal(4000)*q/14),
            maintenance_margin_change="400", equity_with_loan_change="0")])

    async def run():
        async_fixture(setup)
        monkeypatch.setattr(repo, "allocate_order_id", allocate_once)
        b.what_if = preview
        busy = 0
        for _ in range(10):
            try:
                await advance(ex)
            except sqlite3.OperationalError as exc:
                assert storage_busy(exc)
                busy += 1
            if b.sent:
                break
        q = 4 if deny else 7
        assert busy == 1 and requests == [14, q]
        assert [a["quantity"] for a in b.sent] == [q]
        assert ex.targets[JOB]["timing"]["issued"] == 2
        assert not ex.recovery.state(ACCOUNT)

    asyncio.run(run())


@pytest.mark.parametrize("cut", [10, 35])
def test_unsent_reprice_does_not_delay_protection(setup, cut, monkeypatch):
    clock, repo, _, ex, b = setup

    async def run():
        async_fixture(setup)
        for _ in range(4):
            await advance(ex)
        b.mode = "stuck_cancel"
        if cut == 10:
            b.fill(b.sent[0], 1, 90)
            await advance(ex)
        b.quote_price = 101
        monkeypatch.setattr(repo, "send_allowed", lambda *_: False)
        original = repo.unsent

        def fail(*args):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(repo, "unsent", fail)
        with pytest.raises(sqlite3.OperationalError):
            await advance(ex)
        monkeypatch.setattr(repo, "unsent", original)
        clock.advance(cut+.01)
        con = sqlite3.connect(repo.journal.path)
        con.execute("BEGIN IMMEDIATE")
        try:
            await advance(ex)
            assert len(b.cancels) == 1
            with pytest.raises(sqlite3.OperationalError):
                await advance(ex)
        finally:
            con.close()
        await advance(ex)
        await advance(ex)
        assert len(b.sent) == len(b.cancels) == 1
        assert not repo.attempts(JOB)[0].get("pending")
        assert repo.attempts(JOB)[0]["cancel_intent"]["reason"] == (
            "PRICE_PROTECTION" if cut == 10 else "ENTRY_WINDOW_ENDED")

    asyncio.run(run())


@pytest.mark.parametrize("state", ["Inactive", "Rejected"])
def test_exit_latch_rolls_back_with_settlement_then_restarts(setup, monkeypatch, state):
    clock, repo, rev, ex, b = setup
    start(setup)
    b.mode = "fill"
    for _ in range(6):
        if step(setup)["state"] == "DONE":
            break
    clock.value = datetime.fromisoformat(repo.get("lots","v2")["scheduled_exit"])
    repo.fast_loop = threading.get_ident()
    exit_job = "v2:exit"

    def reject(a):
        b.sent.append(a)
        b.order_event(a, state)

    b.submit = reject
    original = repo.update_job

    def fail(j, **kw):
        if kw.get("state") == "FAILED":
            raise sqlite3.OperationalError("database is locked")
        return original(j, **kw)

    with monkeypatch.context() as m:
        m.setattr(repo, "update_job", fail)
        with pytest.raises(sqlite3.OperationalError):
            for _ in range(6):
                ex.drain_events()
                step(setup, exit_job)
                clock.advance(6)
    assert repo.attempts(exit_job)[0]["state"] != "SETTLED"
    ex = Executor(repo, broker_factory=lambda *args, **kw: b)
    clock.advance(6)
    step((clock, repo, rev, ex, b), exit_job)
    assert repo.require("jobs", exit_job)["state"] == "FAILED"
    assert repo.journal.get("execution_exit_locks", exit_job)
    assert len(b.sent) == 2 and repo.get("lots","v2")["remaining_qty"] == 14


def test_recovery_coalesces_and_does_not_wait_on_fast_loop(setup):
    clock, repo, _, ex, _ = setup
    r = ex.recovery
    calls = []
    r.on_failure = calls.append
    con = sqlite3.connect(repo.journal.path)
    con.execute("BEGIN IMMEDIATE")
    try:
        r.fail(ACCOUNT, ConnectionError("wire"))
        r.fail(ACCOUNT, ConnectionError("same"))
        assert calls == [ACCOUNT] and r.pending[ACCOUNT]["failures"] == 1
        r.success(ACCOUNT)
        assert r.pending[ACCOUNT] == {}
    finally:
        con.close()
    r.flush()
    assert not r.pending and not AccountRecovery(repo.journal).state(ACCOUNT)
    assert repo.journal.get("execution_recovery", ACCOUNT) == {}


def test_stale_snapshot_never_installed_in_new_cache(setup):
    _, repo, _, ex, b = setup
    original = b.sync
    b.connection_generation = 1
    b.sync = lambda: dict(original(), connection_generation=1)
    wait = ex.wait_watermark

    async def rotate(mark):
        await wait(mark)
        b.connection_generation = 2

    ex.wait_watermark = rotate
    with pytest.raises(SnapshotChanged):
        asyncio.run(ex._sync(b, ACCOUNT))
    assert id(b) not in ex.sync_cache and id(b) not in ex.entry_bases
    with pytest.raises(SnapshotChanged):
        asyncio.run(ex._sync(b, ACCOUNT))
    b.sync = lambda: dict(original(), connection_generation=2)
    assert asyncio.run(ex._sync(b, ACCOUNT))["connection_generation"] == 2


def test_terminal_recovery_result_does_not_certify_next_connection(setup):
    _, repo, _, ex, b = setup

    async def run():
        async_fixture(setup)
        for _ in range(4):
            await advance(ex)
        original = b.sync
        calls = []

        def sync():
            calls.append(b.connection_generation)
            return dict(original(), connection_generation=b.connection_generation)

        b.sync = sync
        b.order_event(b.sent[0], "Cancelled")
        b.connection_generation = 2
        await advance(ex)
        b.connection_generation = 3
        await advance(ex)
        assert calls == [2, 3]
        assert not repo.attempts(JOB)[0].get("reconciled_generation")
        await advance(ex)
        assert repo.attempts(JOB)[0]["reconciled_generation"] == 3
        assert repo.attempts(JOB)[0]["state"] == "SETTLED"

    asyncio.run(run())


def test_snapshot_save_busy_after_fill_retries_only_remaining(setup, monkeypatch):
    clock, repo, _, ex, b = setup

    async def run():
        async_fixture(setup)
        for _ in range(4):
            await advance(ex)
        b.fill(b.sent[0], 3)
        await advance(ex)
        b.quote_price = 80
        clock.advance(.1)
        await advance(ex)
        await advance(ex)
        ctx = ex.targets[JOB]
        ctx["refreshed"] = True
        original = ex._sync_fresh

        async def busy(*args):
            monkeypatch.setattr(ex, "_sync_fresh", original)
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(ex, "_sync_fresh", busy)
        await advance(ex)
        with pytest.raises(sqlite3.OperationalError):
            await advance(ex)
        assert not ctx.get("residual_sync")
        for _ in range(5):
            await advance(ex)
            if len(b.sent) == 2:
                break
        assert [a["quantity"] for a in b.sent] == [14, 11]
        assert ctx["auth"]["covered"] == ["EXEC0001.01"]

    asyncio.run(run())

def test_idle_recovery_rejects_cross_generation_without_new_backoff(setup, monkeypatch):
    from doxagent.trade_execution import worker

    clock, repo, rev, ex, b = setup
    monkeypatch.setattr(worker, "active_profile_revisions", lambda _: [rev])
    b.connection_generation = 1
    sync = b.sync
    b.sync = lambda: dict(sync(), connection_generation=b.connection_generation)
    ex.recovery.fail(ACCOUNT, ConnectionError("previous"))
    clock.advance(ex.recovery.delay(ACCOUNT))
    pending = ex.recovery.state(ACCOUNT)
    wait = ex.wait_watermark

    async def rotate(mark):
        await wait(mark)
        b.connection_generation = 2
        ex.wait_watermark = wait

    ex.wait_watermark = rotate
    asyncio.run(worker.recover_idle_accounts(ex))
    assert ex.recovery.state(ACCOUNT) is pending
    assert not ex.recovery.delay(ACCOUNT) and id(b) not in ex.sync_cache
    asyncio.run(worker.recover_idle_accounts(ex))
    assert not ex.recovery.state(ACCOUNT)
    assert ex.sync_cache[id(b)][0] == 2



def test_execution_snapshot_request_send_error_cleans_request():
    session, _, _ = snapshot_session()
    session.connect()

    def fail(*_):
        raise ConnectionError("transport lost")

    session.app.reqExecutions = fail
    with pytest.raises(ConnectionError, match="transport lost"):
        session.sync()
    assert not session.requests and not session.account_stream_valid


def test_failed_preview_entered_count_excludes_local_abort(setup):
    _, repo, _, ex, _ = setup
    session, _, _ = snapshot_session()
    session.connect()
    session.app.isConnected = lambda: True
    session.write_guard = lambda: None
    session.next_id = 100
    ctx = dict(job=dict(account=ACCOUNT, side="BUY"), timing={},
               contract=dict(con_id=101, symbol="TEST", exchange="EARLY"))

    def send(n, c, o):
        assert o.whatIf is True
        raise ConnectionError("transport lost")

    session.app.placeOrder = send

    async def probe():
        await target.preview(ex, session, ctx, {"limit_price": "10.00"}, "RTH", 1, [])

    with pytest.raises(ValueError, match="ORDER_SESSION_MISMATCH"):
        asyncio.run(probe())
    assert not ctx["timing"].get("issued")
    ctx["contract"]["exchange"] = "SMART"
    with pytest.raises(ConnectionError, match="transport lost"):
        asyncio.run(probe())
    assert ctx["timing"]["issued"] == 1
    assert not session.previews and "probe" not in ctx
