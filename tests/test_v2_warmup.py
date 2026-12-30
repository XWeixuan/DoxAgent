"""Synthetic only. No real transport, account subscription or transmitted orders."""

import asyncio
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest

from doxagent.trade_execution.ibkr_session import IbkrSession
from doxagent.trade_execution.market_data import ReadOnlyQuotes
from doxagent.trade_execution.schema import ExecutionProfile
from doxagent.trade_execution.warmup import Warmup
from tests.test_trade_execution_shared_equity import setup_shared


def system(root):
    _, repo, _, e, _ = setup_shared(root)
    clock = lambda: datetime.now(UTC)
    e.journal.clock = clock
    e.warm_tickers = frozenset({"TQQQ", "IONQ"})
    e.sessions = NS(market=NS(venue=lambda _: "SMART"), classify=lambda *_: "RTH")
    p = ExecutionProfile(
        profile_id="fake", environment="LIVE", expected_account_id="U_TEST", client_id=7, port=1
    )
    w = IbkrSession(p, write_guard=lambda: None)
    w.accounts = ["U_TEST"]
    w.next_id = 22
    w.resident_account = w.healthy = w.account_stream_valid = True
    w.account_checked = time.monotonic()
    w.positions = {123: "12"}
    w.app = w._make_app()
    w.app.isConnected = lambda: True
    requests = []
    w.app.placeOrder = lambda n, c, o: requests.append((n, c, o))
    e.entry_bases[id(w)] = (
        dict(complete=True, history_complete=True, connection_generation=w.connection_generation),
    )
    repo.journal.set("execution_version", "LIVE/U_TEST", {"version": 2})
    reader = object.__new__(ReadOnlyQuotes)
    reader.warm_cursor = 0
    reader.executor, reader.resident = e, {}
    quotes = {}
    contracts = {}
    reader.session = NS(
        healthy=True,
        connection_generation=1,
        loss_epoch=0,
        quote_snapshot=lambda c: quotes.get(c["symbol"]),
    )
    reader.release_quote = lambda c, _: quotes.pop(c["symbol"], None)
    reader.subscribe_quote = lambda c, _: quotes.update(
        {
            c["symbol"]: dict(
                ask=54.001, ask_size="10", ask_received_at=time.time(), market_data_type=1
            )
        }
    )
    reader.contract = lambda s, v: dict(
        symbol=s, exchange=v, currency="USD", con_id=72539702 if s == "TQQQ" else 123
    )
    w.contract = lambda s, v: contracts.setdefault((s, v), reader.contract(s, v))
    w.market_rules = lambda _: [dict(low_edge="0", increment=".01")]
    w.cached_terms = lambda s, v: (
        (contracts[s, v], w.market_rules(None)) if (s, v) in contracts else None
    )
    return Warmup(), e, reader, w, requests


def respond(w, calls):
    n, c, o = calls[-1]
    assert o.whatIf is True and o.account == "U_TEST" and o.totalQuantity == 1
    assert o.action == "BUY" and o.lmtPrice == 54.01 and c.symbol == "TQQQ"
    w.app.openOrder(
        n,
        c,
        o,
        NS(
            initMarginChange="10",
            maintMarginChange="7",
            equityWithLoanChange="-1",
            status="PreSubmitted",
            warningText="",
        ),
    )


@pytest.mark.asyncio
async def test_recovery_single_shot_never_holds_send_lock(tmp_path):
    a, e, r, w, calls = system(tmp_path)

    async def run():
        return await a.prepare(e, r, w, lambda: True)

    async def check():
        task = asyncio.create_task(run())
        async with asyncio.timeout(2):
            while not calls or calls[-1][0] not in w.previews or e.issue[id(w)].locked():
                await asyncio.sleep(0.002)
        # A real issue may acquire this while the warm callback is still outstanding.
        async with e.issue[id(w)]:
            assert not task.done()
            assert e.repository.allocate_order_id("U_TEST", 7, 1) == calls[-1][0] + 1
        respond(w, calls)
        await task

    await check()
    assert calls[0][0] == 22
    for _ in range(3):
        await run()
    r.session.loss_epoch += 1
    await run()
    assert len(calls) == 1
    assert set(r.resident) == {"TQQQ", "IONQ"}
    w.connection_generation += 1
    e.entry_bases[id(w)][0]["connection_generation"] = w.connection_generation
    await run()
    assert len(calls) == 1
    r.session.connection_generation += 1
    await check()
    assert len(calls) == 2
    assert not w.previews and not e.recovery.state("U_TEST")
    with e.repository.transaction(write=False) as db:
        for table in ("te_jobs", "te_attempts", "te_executions"):
            assert not db.execute("SELECT 1 FROM " + table).fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["busy", "closed", "v1", "timeout", "disabled", "real", "no_base", "locked"]
)
async def test_background_deferral(tmp_path, mode):
    a, e, r, w, calls = system(tmp_path)
    lock = None
    if mode == "closed":
        e.sessions.market.venue = lambda _: "CLOSED"
    if mode == "v1":
        e.journal.set("execution_version", "LIVE/U_TEST", {"version": 1})
    if mode == "disabled":
        a.enabled = False
    if mode == "real":
        w.preview_generation = w.connection_generation
    if mode == "no_base":
        e.entry_bases.clear()
    if mode == "locked":
        lock = sqlite3.connect(e.journal.path)
        lock.execute("BEGIN IMMEDIATE")
    if mode == "timeout":
        w.profile = w.profile.model_copy(
            update={
                "strategy": w.profile.strategy.model_copy(update={"request_timeout_seconds": 0.03})
            }
        )
    try:
        for _ in range(3):
            await a.prepare(e, r, w, lambda: mode != "busy")
    finally:
        if lock:
            lock.close()
    if mode == "closed":
        assert not r.resident and w.cached_terms("IONQ", "SMART")
    if mode == "busy":
        assert not r.resident
    assert len(calls) == int(mode == "timeout")
    assert not w.previews and not e.recovery.state("U_TEST")


def test_client_id_denial_wakes_handshake(tmp_path):
    _, _, _, w, _ = system(tmp_path)
    w.healthy = False
    app = w._make_app()
    app.isConnected = lambda: True
    app.connect = lambda *_: None
    app.run = lambda: app.error(-1, 0, 326, "client busy")
    app.disconnect = lambda: None
    w.app = None
    w._make_app = lambda: app
    t = time.monotonic()
    with pytest.raises(ConnectionError, match="CLIENT_IN_USE"):
        w.connect()
    assert time.monotonic() - t < 1 and w.connection_failures == 1


@pytest.mark.asyncio
async def test_unlinked_socket_restored(tmp_path):
    import sys
    from doxagent.execution_wake import Wake, address, notify
    from pathlib import Path

    if sys.platform != "linux":
        pytest.skip("Unix datagrams")
    journal = NS(path=tmp_path / "w.db")
    wake = Wake()
    try:
        await wake.bind(journal, "delivery")
        Path(address(journal, "delivery")).unlink()
        assert notify(journal, "delivery") is False
        await wake.repair(journal, "delivery")
        assert notify(journal, "delivery")
        await asyncio.wait_for(wake.event.wait(), 1)
    finally:
        wake.close()

@pytest.mark.asyncio
async def test_saturated_pool_does_not_capture_issue(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from doxagent.trade_execution.warmup import preview_once

    _, e, r, w, calls = system(tmp_path)
    gate = threading.Event()
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(1) as pool:
        loop.set_default_executor(pool)
        full = loop.run_in_executor(None, gate.wait, 4)
        try:
            args = (r.contract("TQQQ", "SMART"), 54.01, "RTH")
            task = asyncio.create_task(preview_once(e, w, args, lambda: True))
            async with asyncio.timeout(1):
                while not calls or e.issue[id(w)].locked():
                    await asyncio.sleep(0.002)
                respond(w, calls)
                await task
            assert not full.done()
        finally:
            gate.set()
            await full


@pytest.mark.asyncio
async def test_recovery_full_roster_and_rollover(tmp_path):
    a, e, r, w, calls = system(tmp_path)
    a.enabled = False
    e.warm_tickers |= frozenset(f"T{i}" for i in range(37))
    seen = []
    original = w.contract

    def qualify(s, v):
        seen.append((s, v))
        return original(s, v)

    w.contract = qualify
    await a.prepare(e, r, w, lambda: len(seen) < 3)
    assert len(seen) == 3 and seen[0][0] == "TQQQ"
    await a.prepare(e, r, w, lambda: True)
    assert len(seen) == 39 and set(r.resident) == e.warm_tickers
    e.sessions.market.venue = lambda _: "CLOSED"
    await a.prepare(e, r, w, lambda: True)
    assert not r.resident and len(seen) == 39
    e.sessions.market.venue = lambda _: "SMART"
    await a.prepare(e, r, w, lambda: True)
    assert len(seen) == 39 and set(r.resident) == e.warm_tickers and not calls
