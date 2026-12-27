"""Offline SQLite/decoder stress cases. No TWS socket, no external accounts."""

import asyncio
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from doxagent.trade_execution.ibkr_session import IbkrSession
from tests.test_target_entry import setup, start, step

__all__ = ["setup"]


@pytest.mark.parametrize("hold", [60, 120, 260, 550, 1800])
def test_deadline_cancels_while_writer_and_cursor_busy(setup, hold):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    step(setup)
    b.mode = "stuck_cancel"
    repo.fast_loop = threading.get_ident()
    with repo.transaction() as db:
        db.executemany(
            "INSERT INTO te_events(account,kind,payload,created_at) VALUES('OTHER','order','{}',?)",
            [(clock().isoformat(),)] * 1000,
        )
    ex.drain_events(single=True)
    previous = ex.cursor
    clock.advance(35)

    async def race():
        blocker = sqlite3.connect(repo.journal.path)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            before = time.monotonic()
            with pytest.raises(sqlite3.OperationalError):
                ex.drain_events(single=True)
            with pytest.raises(sqlite3.OperationalError):
                await ex.step("v2:entry")
            assert len(b.cancels) == 1 and ex.cursor == previous
            elapsed = (time.monotonic() - before) * 1000
            print(f"cancel_busy_ms {hold} {elapsed:.3f}")
            assert elapsed < 50
            await asyncio.sleep(hold / 1000)
        finally:
            blocker.close()
        await ex.step("v2:entry")
        assert len(b.cancels) == 1
        ex.drain_events()
        assert ex.cursor >= previous + 984

    asyncio.run(race())


@pytest.mark.parametrize("hold", [0, 120, 260, 550, 5250])
def test_decoder_preserves_order_and_completes_preview_during_contention(setup, hold):
    pytest.importorskip("ibapi.order_cancel")
    from ibapi.order_state import OrderState

    clock, repo, rev, ex, _ = setup
    p = repo.profile(rev)
    session = IbkrSession(
        p,
        event_sink=lambda kind, data: ex.persist_callback(p.expected_account_id, kind, data),
        write_guard=lambda: None,
    )
    app = session.app = session._make_app()
    session.healthy = True
    session.accounts = [p.expected_account_id]
    app.isConnected = lambda: True
    sent = {}
    app.placeOrder = lambda n, c, o: sent.update({n: (c, o)})
    req = session.start_preview(
        dict(symbol="MU", currency="USD", con_id=123, exchange="SMART"), 75, full=True
    )
    req["deadline"] = time.monotonic() + 5
    state = OrderState()
    state.initMarginChange = "10"
    state.maintMarginChange = "8"
    state.equityWithLoanChange = "-1"
    blocked = threading.Event()
    errors = []

    def decode():
        try:
            blocked.set()
            app.orderStatus(74, "Submitted", 0, 2, 0, 777, 0, 0, p.client_id, "", 0)
            app.openOrder(75, *sent[75], state)
            execution = SimpleNamespace(
                acctNumber=p.expected_account_id,
                execId="isolated.01",
                clientId=p.client_id,
                orderId=74,
                orderRef="other",
                permId=777,
                shares=1,
                cumQty=1,
                price=100,
                side="BOT",
                time="20260908 10:00:00 US/Eastern",
            )
            app.execDetails(0, sent[75][0], execution)
            app.orderStatus(74, "Cancelled", 1, 1, 100, 777, 0, 100, p.client_id, "", 0)
            app.openOrderEnd()
        except BaseException as exc:
            errors.append(exc)

    lock = sqlite3.connect(repo.journal.path, check_same_thread=False)
    lock.execute("BEGIN IMMEDIATE")
    first = time.monotonic()
    t = threading.Thread(target=decode)
    t.start()
    assert blocked.wait(2)
    release = threading.Timer(hold / 1000, lock.close)
    release.start()
    try:
        assert session.await_preview(req)["status"] == "VALIDATED"
        preview_ms = (time.monotonic() - first) * 1000
        t.join(2)
        elapsed = (time.monotonic() - first) * 1000
        if hold > 5000:
            assert release.is_alive() and repo.spill.pending and session.open_event.is_set()
            assert ex.cursor == 0 and elapsed < 1000
    finally:
        release.join()
        t.join(8)
    print(f"decoder_ms {hold} {elapsed:.3f} preview={preview_ms:.3f}")
    assert not t.is_alive() and not errors and session.open_event.is_set()
    assert not session.previews and 75 not in session.orders
    ex.drain_events()
    assert not repo.spill.pending
    with repo.transaction(write=False) as db:
        assert [r[0] for r in db.execute("SELECT kind FROM te_events ORDER BY id")] == [
            "order",
            "fill",
            "order",
        ]
    ex.drain_events()
    assert ex.cursor == 3


def test_busy_short_page_keeps_newer_committed_tail(setup):
    _, repo, _, ex, _ = setup
    repo.fast_loop = threading.get_ident()
    repo.event("OTHER", "order", {})
    blocker = sqlite3.connect(repo.journal.path)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            ex.drain_events(single=True)
    finally:
        blocker.close()
    page = ex.event_page
    prior = page[0]
    repo.event("OTHER", "order", {})
    assert not ex.drain_events(single=True)
    assert ex.cursor == repo.event_heads["OTHER"] == 2
    assert ex.event_page is page and page[0] is prior


def test_wait_for_frozen_watermark_yields_without_repeating_io(setup):
    _, repo, _, ex, _ = setup
    repo.fast_loop = threading.get_ident()
    repo.event("OTHER", "order", {})

    async def busy():
        blocker = sqlite3.connect(repo.journal.path)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            task = asyncio.create_task(ex.wait_watermark(1))
            await asyncio.sleep(0.012)
            assert not task.done() and ex.cursor == 0
        finally:
            blocker.close()
        await asyncio.wait_for(task, 1)
        assert ex.cursor == 1

    asyncio.run(busy())


@pytest.mark.parametrize("case", ["zero", "partial", "missing_fill", "conflict", "unverified"])
def test_worker_terminal_closure_shares_atomic_cursor_commit(setup, case):
    clock, repo, _, ex, b = setup
    start(setup, options={} if case == "unverified" else None)
    step(setup)
    step(setup)
    a = b.sent[0]
    if case == "partial":
        b.fill(a, 3)
        ex.drain_events()
    if case in {"missing_fill", "conflict"}:
        b.cumulative[a["id"]] = 2
    clock.advance(35)
    ex.dispatch = lambda job: None
    step(setup)
    if case == "conflict":
        b.cumulative[a["id"]] = 0
        b.order_event(a, "Cancelled")
    assert len(b.cancels) == 1
    before = ex.cursor
    with repo.transaction() as db:
        db.execute("""CREATE TRIGGER block_cursor BEFORE INSERT ON runtime_values
                    WHEN NEW.key='event_cursor' BEGIN SELECT RAISE(ABORT,'blocked'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        ex.drain_events()
    assert ex.cursor == before and "v2:entry" in ex.targets
    assert repo.require("attempts", a["id"])["state"] != "SETTLED"
    with repo.transaction() as db:
        db.execute("DROP TRIGGER block_cursor")
    ex.drain_events()
    assert ex.cursor > before
    closed = case in {"partial", "zero"}
    assert (repo.require("jobs", "v2:entry")["state"] == "DONE") == closed
    assert (repo.require("attempts", a["id"])["state"] == "SETTLED") == closed
    assert ("v2:entry" not in ex.targets) == closed
    if case == "partial":
        assert repo.require("lots", "v2")["remaining_qty"] == 3


@pytest.mark.parametrize("late_conflict", [True, False])
def test_worker_terminal_waits_for_next_slice(setup, late_conflict):
    clock, repo, _, ex, b = setup
    start(setup)
    step(setup)
    step(setup)
    clock.advance(35)
    ex.dispatch = lambda job: None
    step(setup)
    a = b.sent[0]
    for _ in range(15):
        repo.event(a["account"], "order", {})
    if late_conflict:
        b.cumulative[a["id"]] = 1
        b.order_event(a, "Cancelled")
    else:
        repo.event(a["account"], "order", {})
    assert ex.drain_events(single=True)
    assert repo.require("attempts", a["id"])["state"] != "SETTLED"
    ex.drain_events(single=True)
    assert (repo.require("jobs", "v2:entry")["state"] == "DONE") == (not late_conflict)


def test_cli_backup_and_version_roundtrip(setup, monkeypatch, tmp_path):
    import sys

    from doxagent.trade_execution import cli

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    ex.drain_events()
    initial = repo.require("attempts", b.sent[0]["id"])
    backup = tmp_path / "backup.sqlite"

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["trade", "--db", str(repo.journal.path), *args])
        cli.main()

    run("migrate", "--dry-run")
    run("migrate", "--backup", str(backup))
    with sqlite3.connect(backup) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM te_attempts").fetchone()[0] == 1
    with pytest.raises(ValueError, match="backup"):
        run("migrate", "--backup", str(backup))
    for version in ("2", "1"):
        run("set-execution-version", "--profile", rev, "--version", version, "--reason", "offline")
        profile = repo.profile(rev)
        selection = repo.journal.get(
            "execution_version", profile.environment + "/" + profile.expected_account_id
        )
        assert selection["version"] == int(version)
        assert repo.require("attempts", initial["id"]) == initial
        assert repo.require("jobs", "v2:entry")["execution_version"] == 2
