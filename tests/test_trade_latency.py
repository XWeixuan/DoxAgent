"""Isolated release-to-order checks. No real broker sockets."""
import asyncio
import concurrent.futures
import json
import sys
import threading
from types import SimpleNamespace

import pytest

from doxagent.execution_wake import Wake, notify
from tests.test_trade_execution import admit, run_job, setup as execution_setup
from tests.test_trade_quote_recovery import (
    CONTRACT, OTHER, publish, reader_for, socket_session as data_fixture,
)

setup = execution_setup
socket_session = data_fixture


@pytest.mark.skipif(sys.platform != "linux", reason="production Unix socket")
def test_process_wake_coalesces_and_can_rebind(tmp_path):
    journal = SimpleNamespace(path=tmp_path / "runtime.db")

    async def run():
        for _ in range(2):
            wake = Wake()
            await wake.bind(journal, "delivery")
            try:
                assert wake.transport
                for _ in range(3):
                    notify(journal, "delivery")
                await asyncio.wait_for(wake.event.wait(), 1)
                await wake.wait(1)
                assert not wake.event.is_set()
            finally:
                wake.close()
                await asyncio.sleep(0)

    asyncio.run(run())
    notify(journal, "delivery")


def test_connections_are_thread_local_and_rollback_discards(setup):
    _, repo, *_ = setup
    with repo.transaction(write=False) as first:
        with repo.transaction(write=False) as nested:
            assert nested is not first
    with repo.transaction(write=False) as second:
        assert second is first
    with repo.transaction() as writer:
        assert writer is not first
    with pytest.raises(ValueError):
        with repo.transaction() as failed:
            assert failed is writer
            failed.execute("CREATE TABLE must_rollback(x)")
            raise ValueError
    with repo.transaction() as fresh:
        assert fresh is not writer
        assert fresh.execute("SELECT 1 FROM sqlite_master WHERE name='must_rollback'").fetchone() is None

    def read():
        with repo.transaction(write=False) as db:
            assert db is not first

    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        pool.submit(read).result()


def test_historical_replay_preserves_sync_but_new_status_invalidates(setup, monkeypatch):
    clock, repo, rev, executor, broker = setup
    admit(repo, rev)
    asyncio.run(run_job(executor, repo, clock, "trade:A:entry"))
    with repo.transaction(write=False) as db:
        rows = [db.execute("SELECT * FROM te_events WHERE kind=? ORDER BY id DESC LIMIT 1",
                           (kind,)).fetchone() for kind in ("order", "fill")]
    assert all(rows)
    executor.sync_cache[id(broker)] = (0, {"at": clock().isoformat()})
    monkeypatch.setattr(repo, "apply_fill", lambda *a: pytest.fail("already applied"))
    for row in rows:
        executor.apply_event(row)
        assert id(broker) in executor.sync_cache
    event = dict(rows[0])
    event["payload"] = json.dumps(dict(json.loads(event["payload"]), perm_id=99999))
    executor.apply_event(event)
    assert not executor.sync_cache


def test_resident_restores_gradually_and_demand_has_priority(socket_session):
    session, apps, _, requests, cancellations, _ = socket_session
    session.connect()
    session.subscribe_quote(CONTRACT, "resident")
    session.subscribe_quote(OTHER, "resident")
    session.subscribe_quote(OTHER, "order")
    app = apps[-1]
    app.error(-1, 0, 1100, "down")
    app.error(-1, 0, 1101, "lost")
    session.maintain()
    assert [x[2] for x in requests] == [101, 102, 102]
    session.subscribe_quote(CONTRACT, "order")
    session.release_quote(CONTRACT, "order")
    assert len(requests) == 4 and not cancellations
    session.release_quote(CONTRACT, "resident")
    assert len(cancellations) == 1


def test_waiter_wakes_for_required_sides_only(socket_session):
    session, _, _, requests, *_ = socket_session
    session.subscribe_quote(CONTRACT, "resident")
    app, req, _ = requests[0]
    publish(app, req, bid=False)
    assert session.wait_quote(CONTRACT, "BUY", 5, False, 0)
    assert not session.wait_quote(CONTRACT, "BUY", 5, True, 0)
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        fut = pool.submit(session.wait_quote, CONTRACT, "BUY", 5, True, 2)
        publish(app, req, ask=False)
        assert fut.result(timeout=1)
    session.release_quote(CONTRACT, "resident")
    assert not session.waiters


def test_cold_stream_overlaps_account_sync_and_resamples(setup, socket_session):
    clock, repo, rev, executor, broker = setup
    session, apps, _, requests, *_ = socket_session
    reader = reader_for(session)
    reader.contract = broker.contract
    executor.data_readers["shared"] = reader
    executor.market_data = lambda *args: reader
    session.connect()
    app = apps[-1]
    started = threading.Event()
    subscribed = threading.Event()
    sync = broker.sync
    subscribe = app.reqMktData
    calls = []

    def snapshot():
        started.set()
        assert subscribed.wait(2)
        calls.append(len(broker.sent))
        return sync()

    def request(req, contract, *args):
        subscribe(req, contract, *args)
        assert started.wait(2)
        publish(app, req)
        subscribed.set()

    broker.sync = snapshot
    app.reqMktData = request
    admit(repo, rev)
    asyncio.run(executor.step("trade:A:entry"))
    assert len(broker.sent) == 1
    assert calls.count(0) == 1
    assert not executor.preparing
    executor.close()


def test_warm_incremental_and_unsubscribes_only_its_owner(socket_session):
    session, _, _, requests, cancellations, _ = socket_session
    session.connect()
    reader = reader_for(session)
    reader.resident = {}
    reader.warm_cursor = 0
    sessions = SimpleNamespace(market=SimpleNamespace(venue=lambda now: now),
                               classify=lambda now, contract: "RTH")
    reader.executor = SimpleNamespace(sessions=sessions)
    reader.contract = lambda ticker, venue: OTHER if ticker == "TQQQ" else CONTRACT
    for n in [1, 2, 2]:
        reader.warm({"TQQQ", "HIMS"}, "SMART")
        assert len(requests) == n
    reader.subscribe_quote(CONTRACT, "order")
    reader.warm({"TQQQ"}, "SMART")
    assert not cancellations
    reader.warm({"TQQQ"}, "CLOSED")
    assert len(cancellations) == 1
    reader.release_quote(CONTRACT, "order")
    assert not session.quote_owners and len(cancellations) == 2


def test_parallel_qualification_reuses_one_inflight_request(socket_session, monkeypatch):
    session, *_ = socket_session
    session.connect()
    started, release = threading.Event(), threading.Event()
    calls = []

    def qualify(*args):
        calls.append(args)
        started.set()
        assert release.wait(2)
        return CONTRACT

    monkeypatch.setattr(session, "_qualify", qualify)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        a = pool.submit(session.contract, "HIMS")
        assert started.wait(2)
        b = pool.submit(session.contract, "HIMS")
        release.set()
        assert a.result() == b.result() == CONTRACT
    assert len(calls) == 1 and not session.qualifying
