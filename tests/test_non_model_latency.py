"""Offline hot-path checks with separate SQLite connections and a simulated broker."""
import asyncio
import sqlite3
from contextlib import contextmanager
from datetime import timedelta

import pytest

from doxagent.persistent_runtime_v2.delivery_worker import _loop
from doxagent.persistent_runtime_v2.journal import LeaseLost, encode
from doxagent.persistent_runtime_v2.message_pin import active_states
from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
from doxagent.trade_execution.intake import ExecutionIntake
from tests.test_execution_round2 import ready
from tests.test_exit_strategy import opened
from tests.test_trade_execution import setup
from tests.test_trade_execution_shared_equity import admit_ticker, setup_shared, run_job


@pytest.mark.parametrize("duration", [0.06, 0.12, 0.26, 0.55])
def test_contended_intake_returns_to_wake_without_batch_sleep(setup, duration):
    _, repo, rev, _, _ = setup
    journal = repo.journal
    output, intake = TradeOutputService(journal), ExecutionIntake(journal)
    ready(repo, rev)
    ready(repo, rev, intent_id="trade:second", ticker="INTC")
    waits = []

    class Wake:
        async def wait(self, delay):
            waits.append(delay)
            if journal.get("trade_receipts", "trade:second") and journal.get("trade_receipts", "trade:local"):
                raise StopAsyncIteration
            await asyncio.sleep(delay)

    async def race():
        with sqlite3.connect(journal.path) as other:
            other.execute("BEGIN IMMEDIATE")
            asyncio.get_running_loop().call_later(duration, other.rollback)
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(_loop(journal, output, intake, Wake(), False), 1.8)
        assert await output.deliver(intake) == 0

    asyncio.run(race())
    if duration == 0.55:
        assert waits[0] == 0.2
    with journal.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM te_executions").fetchone()[0] == 2


def test_heartbeat_busy_skips_only_that_pulse(setup, monkeypatch):
    _, repo, rev, _, _ = setup
    journal = repo.journal
    original = journal.transaction
    pulses = []

    @contextmanager
    def busy(**kwargs):
        if kwargs.get("operation") == "delivery.heartbeat":
            pulses.append(kwargs["timeout"])
            raise sqlite3.OperationalError("database is locked")
        with original(**kwargs) as db:
            yield db

    class Wake:
        async def wait(self, delay):
            if journal.get("trade_receipts", "trade:local"):
                raise StopAsyncIteration
            ready(repo, rev)

    intake = ExecutionIntake(journal)
    monkeypatch.setattr(journal, "transaction", busy)
    with pytest.raises(StopAsyncIteration):
        asyncio.run(_loop(journal, TradeOutputService(journal), intake, Wake(), False))
    assert pulses == [0.05]


def test_busy_after_begin_does_not_take_intake_shortcut(setup, monkeypatch):
    _, repo, rev, _, _ = setup
    intent = ready(repo, rev)
    intake = ExecutionIntake(repo.journal)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repo.journal, "complete_delivery", fail)
    with pytest.raises(sqlite3.OperationalError):
        asyncio.run(intake.deliver_local(repo.journal, intent))
    assert not repo.get("executions", intent["intent_id"])


def test_rollback_of_cursor_does_not_duplicate_broker_error(tmp_path, monkeypatch):
    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.mode = "reject_margin"
    admit_ticker(repo, revision, "BE")
    asyncio.run(run_job(executor, repo, clock, "trade:BE:entry"))
    attempt = repo.attempts("trade:BE:entry")[0]
    repo.event(attempt["account"], "error", dict(
        client_id=attempt["client_id"], order_id=attempt["order_id"], code=123))
    from doxagent.trade_execution import capital
    original = capital.put

    def busy(db, ns, key, value):
        if key == "event_cursor":
            raise sqlite3.OperationalError("database is locked")
        return original(db, ns, key, value)

    with monkeypatch.context() as patch:
        patch.setattr(capital, "put", busy)
        with pytest.raises(sqlite3.OperationalError):
            executor.drain_events()
    assert all(e["code"] != 123 for e in repo.attempts("trade:BE:entry")[0]["broker_errors"])
    executor.drain_events()
    errors = repo.attempts("trade:BE:entry")[0]["broker_errors"]
    assert sum(e["code"] == 123 for e in errors) == 1


def test_requested_exit_publishes_once_with_both_versions(setup):
    store, _ = opened(setup)
    value = store.positions()[0]
    version = value["state_version"]
    with store.journal.transaction() as db:
        db.executescript("""
            CREATE TABLE writes(version INTEGER);
            CREATE TRIGGER track AFTER UPDATE ON ts_positions
            BEGIN INSERT INTO writes VALUES(NEW.version); END;
        """)
    value.update(request_reason="SESSION_CUTOFF", evidence={"reason": "test"})
    assert store.save_batch([value]) == {value["position_id"]}
    with store.journal.transaction(write=False) as db:
        assert [r[0] for r in db.execute("SELECT * FROM writes")] == [version + 2]
    assert store.positions()[0]["exit_evidence"] == {"reason": "test"}


def test_first_input_publication_fences_original_reference(setup):
    _, repo, _, _, _ = setup
    journal = repo.journal
    journal.put_task("case", "MU", "CASE", {"old": True})
    task = journal.claim("case")
    with journal.transaction() as db:
        db.execute("UPDATE runtime_tasks SET inputs='{}' WHERE id='case'")
    with pytest.raises(LeaseLost):
        journal.prepare_claimed(task, lambda inputs: inputs)
    assert not journal.get_task("case")["receipt"].get("inputs_ready")


def test_owner_index_preserves_multi_thread_release_and_exact_ticker(setup):
    from doxagent.persistent_runtime_v2.w3_threads import W3ThreadRegistry, create_owner_index

    _, repo, _, _, _ = setup
    journal = repo.journal
    registry = W3ThreadRegistry(journal)
    now = journal.clock()
    with journal.transaction() as db:
        create_owner_index(db)
        db.executemany(
            "INSERT INTO runtime_v2_w3_threads(record_id,ticker,kind,compatibility_key,"
            "workspace,status,owner_case_id) VALUES(?,'A','CASE','k','w','ACTIVE',?)",
            [("a", "one"), ("b", "one"), ("c", "two")],
        )
        assert "w3_thread_owner" in db.execute(
            "EXPLAIN QUERY PLAN UPDATE runtime_v2_w3_threads SET owner_case_id=NULL "
            "WHERE owner_case_id=?", ("one",)
        ).fetchone()[3]
        for ticker in ('A', 'AA', 'A"B'):
            for days in (-1, 1):
                db.execute("INSERT INTO runtime_values VALUES('message_pins',?,?)", (
                    encode([ticker, days]), encode(dict(ticker=ticker, expires_at=(now + timedelta(days=days)).isoformat()))))
            assert [v["ticker"] for v in active_states(db, "message_pins", ticker, now)] == [ticker]
    registry.release("one")
    with journal.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM runtime_v2_w3_threads WHERE owner_case_id='one'").fetchone()[0] == 0
        assert db.execute("SELECT owner_case_id FROM runtime_v2_w3_threads WHERE record_id='c'").fetchone()[0] == "two"
