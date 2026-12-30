"""Atomic boundaries and continuous-stream policy; no external connections."""
import asyncio
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
from doxagent.trade_execution.intake import ExecutionIntake
from doxagent.trade_execution.strategy import entry_book_ready, valid_quote_side
from doxagent.trade_execution.worker import scheduler_health
from tests.test_trade_execution import setup, admit
from tests.test_trade_quote_recovery import socket_session, CONTRACT, publish, reader_for


def ready(repo, revision, **updates):
    intent = dict(intent_id="trade:local", ticker="MU", status="READY",
                  released_at=repo.journal.clock().isoformat(),
                  expires_at=(repo.journal.clock() + timedelta(hours=1)).isoformat(),
                  trade=dict(decision="LONG"),
                  execution_pin=dict(revision=revision, profile=repo.profile_payload(revision)))
    intent.update(updates)
    repo.journal.set("trade_intents", intent["intent_id"], intent)
    return intent


def test_local_delivery_one_commit_and_idempotent(setup, monkeypatch):
    _, repo, rev, _, _ = setup
    intent = ready(repo, rev)
    intake = ExecutionIntake(repo.journal)
    output = TradeOutputService(repo.journal)
    # The opposite-signal cycle freezes cached calendar facts before acceptance.
    # This check measures the business commit, not optional cold cache creation.
    intake.repository.prepare_admission(intent)
    original = repo.journal.transaction
    writes = []
    @contextmanager
    def measured(**kwargs):
        with original(**kwargs) as db:
            yield db
        if kwargs.get("write", True):
            writes.append(kwargs.get("operation"))
    monkeypatch.setattr(repo.journal, "transaction", measured)
    assert asyncio.run(output.deliver(intake)) == 1
    assert writes == ["delivery.local"]
    assert asyncio.run(output.deliver(intake)) == 0
    assert repo.journal.get("trade_intents", intent["intent_id"])["status"] == "EXECUTION_ACCEPTED"
    assert repo.journal.get_task("delivery:" + intent["intent_id"])["status"] == "SUCCEEDED"


@pytest.mark.parametrize("boundary", ["claim_delivery", "admit", "complete_delivery", "commit"])
def test_local_delivery_failure_rolls_back_every_effect(setup, monkeypatch, boundary):
    _, repo, rev, _, _ = setup
    intent = ready(repo, rev)
    intake = ExecutionIntake(repo.journal)
    original = repo.journal.transaction
    class Crash(BaseException):
        pass
    with monkeypatch.context() as patch:
        if boundary == "commit":
            @contextmanager
            def failed(**kwargs):
                with original(**kwargs) as db:
                    yield db
                    if kwargs.get("operation") == "delivery.local":
                        raise Crash
            patch.setattr(repo.journal, "transaction", failed)
        else:
            owner = intake.repository if boundary == "admit" else repo.journal
            method = getattr(owner, boundary)
            def fail(*args, **kwargs):
                method(*args, **kwargs)
                raise Crash
            patch.setattr(owner, boundary, fail)
        with pytest.raises(Crash):
            asyncio.run(TradeOutputService(repo.journal).deliver(intake))
    assert repo.journal.get("trade_intents", intent["intent_id"]) == intent
    assert not repo.get("executions", intent["intent_id"])
    assert not repo.journal.get("trade_receipts", intent["intent_id"])
    assert not repo.journal.get_task("delivery:" + intent["intent_id"])
    assert asyncio.run(TradeOutputService(repo.journal).deliver(intake)) == 1


def test_existing_unknown_and_expired_lease_reconcile_atomically(setup):
    clock, repo, rev, _, _ = setup
    intent = ready(repo, rev)
    task = repo.journal.claim_delivery("delivery:" + intent["intent_id"], intent["ticker"], intent["intent_id"])
    unknown = repo.journal.prepare_delivery(task, intent["intent_id"])
    repo.admit(unknown)
    clock.advance(3601)  # Existing execution must be acknowledged even after semantic expiry.
    assert asyncio.run(TradeOutputService(repo.journal).deliver(ExecutionIntake(repo.journal))) == 1
    with repo.transaction(write=False) as db:
        assert db.execute("SELECT COUNT(*) FROM te_executions").fetchone()[0] == 1


def test_unexpired_delivery_lease_and_nwd_never_use_local_acceptance(setup):
    _, repo, rev, _, _ = setup
    intent = ready(repo, rev)
    repo.journal.claim_delivery("delivery:" + intent["intent_id"], intent["ticker"], intent["intent_id"])
    intake = ExecutionIntake(repo.journal)
    assert asyncio.run(intake.deliver_local(repo.journal, intent)) is False
    assert asyncio.run(intake.deliver_local(repo.journal, dict(intent, strategy_id="NWD"))) is None
    assert not repo.get("executions", intent["intent_id"])


def test_older_output_receipt_is_reconciled_without_new_execution(setup):
    _, repo, rev, _, _ = setup
    intent = ready(repo, rev, status="UNKNOWN", submitted=True)
    repo.journal.set("trade_receipts", intent["intent_id"],
                     dict(intent_id=intent["intent_id"], status="OUTPUT_RECORDED"))
    assert asyncio.run(TradeOutputService(repo.journal).deliver(ExecutionIntake(repo.journal))) == 1
    assert not repo.get("executions", intent["intent_id"])
    assert repo.journal.get("trade_intents", intent["intent_id"])["status"] == "OUTPUT_RECORDED"


@pytest.mark.parametrize("age", [6, 60, 3600])
def test_quiet_continuous_book_is_valid_without_refresh(socket_session, age):
    session, _, _, requests, cancellations, _ = socket_session
    reader = reader_for(session)
    session.subscribe_quote(CONTRACT, "resident")
    app, req, _ = requests[-1]
    publish(app, req)
    value = session.quotes[(101, "SMART")]
    value["bid_received_at"] -= age
    value["ask_received_at"] -= age
    value["subscribed_mono"] -= age
    quote = reader.watch_quote(CONTRACT, "execution", side="BUY", strategy=session.profile.strategy, both=True)
    assert quote["_diagnostic"] is None and entry_book_ready(quote, 5)
    assert session.wait_quote(CONTRACT, "BUY", 5, True, 0)
    assert reader.current_subscription(CONTRACT, quote, "BUY", session.profile.strategy, both=True)
    assert len(requests) == 1 and not cancellations
    assert not valid_quote_side(dict(quote, _continuous=False), "BUY", 5)


@pytest.mark.parametrize("fault", ["disconnect", "pending", "delayed", "halted", "missing", "generation"])
def test_continuous_final_binding_fails_closed(socket_session, fault):
    session, _, _, requests, _, _ = socket_session
    reader = reader_for(session)
    session.subscribe_quote(CONTRACT, "resident")
    app, req, _ = requests[-1]
    publish(app, req)
    quote = session.quote_snapshot(CONTRACT)
    current = session.quotes[(101, "SMART")]
    if fault == "disconnect": app.error(-1, 0, 1100, "down")
    if fault == "pending": app.tickPrice(req, 2, 101, None)
    if fault == "delayed": app.marketDataType(req, 3)
    if fault == "halted": current["halted"] = 1
    if fault == "missing": current.pop("ask")
    if fault == "generation": session.subscribe_quote(CONTRACT, "resident", refresh=True)
    assert not reader.current_subscription(CONTRACT, quote, "BUY", session.profile.strategy)


def test_necessary_refresh_rechecks_after_callback_arrives(socket_session, monkeypatch):
    session, _, _, requests, cancellations, _ = socket_session
    reader = reader_for(session)
    reader.watch_quote(CONTRACT, "resident", side="BUY", strategy=session.profile.strategy, both=True)
    session.quotes[(101, "SMART")]["subscribed_mono"] -= 1
    original = session.subscribe_quote
    def callback_before_lock(contract, owner, **kwargs):
        if kwargs.get("refresh"):
            app, req, _ = requests[-1]
            publish(app, req)
            session.quotes[(101, "SMART")]["ask_received_at"] -= 60
        return original(contract, owner, **kwargs)
    monkeypatch.setattr(session, "subscribe_quote", callback_before_lock)
    quote = reader.watch_quote(CONTRACT, "execution", side="BUY", strategy=session.profile.strategy, both=True)
    assert quote["_diagnostic"] is None
    assert len(requests) == 1 and not cancellations


@pytest.mark.parametrize("fault", ["quiet", "disconnect", "pending", "halted", "generation"])
def test_what_if_final_check_uses_continuous_binding(setup, socket_session, fault):
    clock, repo, rev, executor, broker = setup
    clock.value = datetime(2026, 9, 8, 21, tzinfo=UTC)
    session, apps, _, requests, _, _ = socket_session
    reader = reader_for(session)
    reader.contract = broker.contract
    executor.market_data = lambda *args: reader
    session.connect()
    app = apps[-1]
    request = app.reqMktData
    def initial(req, contract, *args):
        request(req, contract, *args)
        publish(app, req)
    app.reqMktData = initial
    preview = broker.what_if
    def after_preview(contract, *args, **kwargs):
        value = preview(contract, *args, **kwargs)
        key = (contract["con_id"], contract["exchange"])
        quote = session.quotes[key]
        if fault == "quiet":
            quote["ask_received_at"] -= 3600
            quote["bid_received_at"] -= 3600
        if fault == "disconnect": app.error(-1, 0, 1100, "down")
        if fault == "pending": app.tickPrice(quote["request_id"], 2, 101, None)
        if fault == "halted": quote["halted"] = 1
        if fault == "generation": session.subscribe_quote(contract, "resident", refresh=True)
        return value
    broker.what_if = after_preview
    admit(repo, rev)
    try:
        asyncio.run(executor.step("trade:A:entry"))
        assert len(broker.sent) == int(fault == "quiet")
        attempt = repo.attempts("trade:A:entry")[0]
        assert attempt["state"] == ("WORKING" if fault == "quiet" else "NOT_SENT")
        with repo.transaction(write=False) as db:
            assert db.execute("SELECT COUNT(*) FROM te_events WHERE kind='margin_decision'").fetchone()[0] == 1
        if fault == "quiet": assert len(requests) == 1
    finally:
        executor.close()


def test_retry_resamples_same_stream_without_resubscribing(setup, socket_session):
    clock, repo, rev, executor, broker = setup
    clock.value = datetime(2026, 9, 8, 21, tzinfo=UTC)
    session, apps, _, requests, cancellations, _ = socket_session
    reader = reader_for(session)
    reader.contract = broker.contract
    executor.market_data = lambda *args: reader
    session.connect()
    app = apps[-1]
    request = app.reqMktData
    def initial(req, contract, *args):
        request(req, contract, *args); publish(app, req)
    app.reqMktData = initial
    broker.mode = "unfilled"
    admit(repo, rev)
    try:
        asyncio.run(executor.step("trade:A:entry"))
        assert len(broker.sent) == 1
        req = requests[0][1]
        app.tickPrice(req, 2, 101, None); app.tickSize(req, 3, 100)
        session.quotes[(9939, "SMART")]["ask_received_at"] -= 60
        async def retry():
            for _ in range(20):
                clock.advance(1)
                await executor.step("trade:A:entry")
                if len(broker.sent) == 2: return
        asyncio.run(retry())
        assert len(broker.sent) == 2
        assert broker.sent[1]["quote"]["ask"] == 101
        assert len(requests) == 1 and not cancellations
    finally:
        executor.close()


def test_exit_quality_obeys_continuous_policy_without_relaxing_spread():
    from doxagent.exit_strategy.market import quote_quality
    from doxagent.exit_strategy.schema import ExitPolicy
    quote = dict(bid=100, ask=100.1, bid_size=1, ask_size=1, market_data_type=1,
                 bid_received_mono=10, ask_received_mono=10, _continuous=True)
    policy = ExitPolicy()
    assert quote_quality(quote, 100, policy) == "OK"
    assert quote_quality(dict(quote, _continuous=False), 100, policy) == "STALE"
    assert quote_quality(dict(quote, ask=110), 100, policy) == "WIDE_SPREAD"


def test_health_write_busy_does_not_advance_receipt_and_recovers(setup):
    clock, repo, _, executor, _ = setup
    scheduler_health(executor)
    original = repo.journal.get("v2_workers", "executor")
    clock.advance(40)
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        scheduler_health(executor)
        assert time.monotonic() - started < .25
        assert repo.journal.get("v2_workers", "executor") == original
    finally:
        lock.rollback()
        lock.close()
    scheduler_health(executor)
    assert repo.journal.get("v2_workers", "executor")["heartbeat_at"] == clock().isoformat()


def test_connection_metadata_busy_keeps_downstream_maintenance(setup, monkeypatch):
    from doxagent.trade_execution.worker import maintain_connections
    _, repo, rev, executor, broker = setup
    monkeypatch.setattr("doxagent.trade_execution.worker.active_profile_revisions", lambda _: [rev])
    broker.profile = broker.profile.model_copy(update={"environment": "LIVE"})  # Test double only.
    from doxagent.trade_execution.warmup import warm_terms
    candidate = dict(symbol="MU", exchange="SMART", con_id=9939)
    broker.cached_terms = lambda *_: None
    executor.warm_tickers = {"MU"}
    called = []
    broker.market_rules = lambda contract: called.append(contract["con_id"])
    lock = sqlite3.connect(repo.journal.path)
    lock.execute("BEGIN IMMEDIATE")
    try:
        assert maintain_connections(executor)[rev] == "CONNECTED"
        assert not called  # Metadata maintenance never waits for optional preparation.
        assert warm_terms(broker, candidate)
        assert called == [9939]
        assert repo.journal.get("execution_connections", rev) is None
    finally:
        lock.rollback(); lock.close()
    maintain_connections(executor)
    assert repo.journal.get("execution_connections", rev)["status"] == "CONNECTED"


def test_non_busy_health_failure_is_propagated(setup, monkeypatch):
    _, repo, _, executor, _ = setup
    original = repo.journal.transaction
    @contextmanager
    def failed(**kwargs):
        if kwargs.get("operation") == "executor.health":
            raise sqlite3.OperationalError("disk I/O error")
        with original(**kwargs) as db: yield db
    monkeypatch.setattr(repo.journal, "transaction", failed)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        scheduler_health(executor)


def test_margin_decision_and_submit_barrier_have_one_transaction(setup, monkeypatch):
    _, repo, rev, executor, broker = setup
    admit(repo, rev)
    original = repo.journal.transaction
    statements = []
    @contextmanager
    def measured(**kwargs):
        with original(**kwargs) as db:
            sql = []
            db.set_trace_callback(sql.append)
            try:
                yield db
            finally:
                db.set_trace_callback(None)
        if kwargs.get("write", True): statements.append(sql)
    monkeypatch.setattr(repo.journal, "transaction", measured)
    asyncio.run(executor.step("trade:A:entry"))
    assert len(broker.sent) == 1
    decisions = [sql for sql in statements if any("'margin_decision'" in x for x in sql)]
    assert len(decisions) == 1
    assert any("state='SUBMITTING'" in x for x in decisions[0])


def test_failure_after_submitting_update_rolls_back_decision_and_barrier(setup, monkeypatch):
    _, repo, rev, executor, broker = setup
    admit(repo, rev)
    mark = repo.mark_submitting
    class Crash(BaseException): pass
    def fail(*args, **kwargs):
        assert mark(*args, **kwargs)["state"] == "SUBMITTING"
        raise Crash
    monkeypatch.setattr(repo, "mark_submitting", fail)
    with pytest.raises(Crash): asyncio.run(executor.step("trade:A:entry"))
    assert not broker.sent
    assert repo.attempts("trade:A:entry")[0]["state"] == "PREPARED"
    with repo.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM te_events WHERE kind='margin_decision'").fetchone()


def test_callback_trace_is_request_scoped_across_threads():
    from types import SimpleNamespace
    from doxagent.w3_timing import BoundaryTrace
    from doxagent.control_io import read_io
    from doxagent.trade_execution.ibkr_session import IbkrSession
    from tests.test_trade_execution import profile
    session = IbkrSession(profile(), event_sink=lambda *args: time.sleep(.005))
    session._fuse = lambda: None
    app = session._make_app()
    session.app = app
    state = SimpleNamespace(status="PreSubmitted", initMarginChange="10", maintMarginChange="10", warningText="")
    threads = []
    def place(order_id, contract, order):
        assert order.whatIf
        def callback():
            session._emit("order", {})
            app.openOrder(order_id, contract, order, state)
        thread = threading.Thread(target=callback)
        thread.start(); threads.append(thread)
    app.placeOrder = place
    trace = BoundaryTrace(segment="isolated-execution")
    with trace.activate():
        result = asyncio.run(read_io(session.what_if, CONTRACT, 901))
    for thread in threads: thread.join()
    assert result["status"] == "VALIDATED" and not session.requests and not session.previews and len(session.preview_ids)==1
    totals = trace.snapshot()["totals"]
    assert totals["execution.callback.persist"]["elapsed_ms"] >= 4
    assert "execution.what_if.callback.enter" in totals
    assert "execution.what_if.callback.set" in totals
    assert "io.read" in totals


def test_short_state_change_preserves_decision_without_reopening_job(tmp_path):
    from tests.test_short_margin import setup as short_setup
    from tests.test_trade_groups_capital import open_trade
    _, repo, rev, executor, broker = short_setup(tmp_path)
    open_trade(repo, rev, "MU", "short", direction="SHORT")
    preview = broker.what_if
    def finish_during_preview(*args, **kwargs):
        result = preview(*args, **kwargs)
        repo.finish(repo.require("jobs", "short:entry"), "POSITION_EXIT_REQUESTED")
        return result
    broker.what_if = finish_during_preview
    asyncio.run(executor.step("short:entry"))
    assert not broker.sent
    assert repo.require("jobs", "short:entry")["state"] == "DONE"
    assert repo.attempts("short:entry")[0]["state"] == "NOT_SENT"
    with repo.transaction(write=False) as db:
        rows = db.execute("SELECT payload FROM te_events WHERE kind='margin_decision'").fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0])["short_margin_applied"] is False
