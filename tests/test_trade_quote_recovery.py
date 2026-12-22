"""Quote-only failure injection: no Gateway, writer or order calls."""

import asyncio
import concurrent.futures
import json
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from doxagent.trade_execution.data_session import MarketDataUnavailable, ReadOnlyDataSession
from doxagent.trade_execution.market_data import ReadOnlyQuotes, quote_diagnostic
from doxagent.trade_execution.schema import ExecutionProfile, Strategy
from doxagent.trade_execution.worker import maintain_market_data
from tests.test_order_retry_policy import stream, tick
from tests.test_trade_execution import admit
from tests.test_trade_execution import setup as setup_fixture

setup = setup_fixture
CONTRACT = dict(con_id=101, symbol="HIMS", exchange="SMART")
OTHER = dict(con_id=102, symbol="TQQQ", exchange="SMART")


def live_profile():
    return ExecutionProfile(
        profile_id="live",
        environment="LIVE",
        client_id=82,
        port=7497,
        expected_account_id="U_TEST",
        strategy=Strategy(request_timeout_seconds=0.15),
    )


@pytest.fixture
def socket_session(monkeypatch):
    session = ReadOnlyDataSession(live_profile())
    make_app = session._make_app
    apps, client_ids, subscriptions, cancellations = [], [], [], []
    failure = []

    def factory():
        app = make_app()
        app.connected = False
        app.stopped = threading.Event()

        def connect(host, port, client_id):
            client_ids.append(client_id)
            app.connected = True
            if failure:
                app.error(-1, 0, failure.pop(), "injected")
            else:
                app.nextValidId(1)
                app.managedAccounts("U_TEST")

        def disconnect():
            app.connected = False
            app.stopped.set()
            app.connectionClosed()

        app.connect = connect
        app.isConnected = lambda: app.connected
        app.disconnect = disconnect
        app.run = app.stopped.wait
        app.reqMarketDataType = lambda kind: None
        app.reqMktData = lambda req, c, *args: subscriptions.append((app, req, c.conId))
        app.cancelMktData = lambda req: cancellations.append(req)
        apps.append(app)
        return app

    monkeypatch.setattr(session, "_make_app", factory)
    yield session, apps, client_ids, subscriptions, cancellations, failure
    session.close()


def publish(app, req, *, bid=True, ask=True):
    app.marketDataType(req, 1)
    for price_type, size_type, enabled in ((1, 0, bid), (2, 3, ask)):
        if enabled:
            app.tickPrice(req, price_type, 100, None)
            app.tickSize(req, size_type, 100)


def test_326_finishes_handshake_immediately_and_next_generation_is_unique(socket_session):
    session, apps, ids, subscriptions, _, failure = socket_session
    failure.append(326)
    started = time.monotonic()
    with pytest.raises(MarketDataUnavailable) as error:
        session.connect()
    assert time.monotonic() - started < 1  # Includes first import of the official API.
    assert error.value.diagnostic["ib_code"] == 326
    assert not session.app and not session.thread
    session.retry_after = 0
    session.connect()
    assert session.healthy and len(set(ids)) == 2
    assert ids[0] != session.profile.client_id == 82
    assert not subscriptions


def test_concurrent_connect_is_single_flight_and_multiple_reconnects_restore_owners(socket_session):
    session, apps, ids, subscriptions, cancels, _ = socket_session
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: session.connect(), range(16)))
    assert len(ids) == 1
    session.subscribe_quote(CONTRACT, "entry")
    session.subscribe_quote(CONTRACT, "exit")
    session.subscribe_quote(OTHER, "hedge")
    assert len(subscriptions) == 2
    old = apps[0]
    for _ in range(3):
        apps[-1].disconnect()
        session.maintain()
    assert len(ids) == len(set(ids)) == 4
    assert len(subscriptions) == 8
    req = session.quotes[(101, "SMART")]["request_id"]
    publish(old, req)  # An old socket cannot write even a current request ID.
    assert "bid" not in session.quote_snapshot(CONTRACT)
    old.error(-1, 0, 1100, "late")
    old.managedAccounts("WRONG")
    assert session.healthy and session.accounts == ["U_TEST"]
    publish(apps[-1], req)
    assert session.quote_snapshot(CONTRACT)["bid"] == 100
    session.release_quote(CONTRACT, "entry")
    assert req not in cancels
    session.release_quote(CONTRACT, "exit")
    assert req in cancels and (101, "SMART") not in session.subscriptions
    session.close()
    assert not session.quote_owners and not session.quotes and not session.thread
    session.maintain()
    assert len(ids) == 4  # close cannot be undone by maintenance.


@pytest.mark.parametrize("recovered", [1101, 1102])
def test_backend_recovery_preserves_socket_and_obeys_data_lost_semantics(socket_session, recovered):
    session, apps, ids, subscriptions, _, _ = socket_session
    session.subscribe_quote(CONTRACT, "entry")
    app, req, _ = subscriptions[-1]
    publish(app, req)
    app.error(-1, 0, 1100, "backend down")
    assert not session.healthy and session.quote_snapshot(CONTRACT) is None
    for _ in range(3):
        session.maintain()
    assert len(ids) == 1
    publish(app, req)  # Ticks during outage cannot refresh old prices.
    app.error(-1, 0, recovered, "restored")
    session.maintain()
    assert len(ids) == 1 and session.healthy
    assert len(subscriptions) == (2 if recovered == 1101 else 1)
    new_req = subscriptions[-1][1]
    value = session.quote_snapshot(CONTRACT)
    assert not value.get("bid") and not value.get("ask")
    if recovered == 1101:
        publish(app, req)
        assert not session.quote_snapshot(CONTRACT).get("bid")
    publish(app, new_req)
    assert not quote_diagnostic(session.quote_snapshot(CONTRACT), "BUY", 5, both=True)


def reader_for(session):
    reader = ReadOnlyQuotes.__new__(ReadOnlyQuotes)
    reader.session, reader.profile = session, session.profile
    reader.source = {"name": "live-data"}
    reader.lock, reader.contracts = (
        threading.Lock(),
        {(101, "SMART"): CONTRACT, (102, "SMART"): OTHER},
    )
    return reader


@pytest.mark.parametrize("stale", [False, True])
def test_gate_reuses_current_price_only_until_first_submission(setup, socket_session, stale):
    clock, repo, revision, executor, broker = setup
    clock.value = datetime(2026, 9, 8, 21, tzinfo=UTC)
    session, apps, _, subscriptions, cancellations, _ = socket_session
    reader = reader_for(session)
    reader.contract = broker.contract
    executor.market_data = lambda *args: reader
    session.connect()
    app = apps[-1]
    subscribe = app.reqMktData

    def initial(req, contract, *args):
        subscribe(req, contract, *args)
        publish(app, req)

    app.reqMktData = initial
    rules = broker.market_rules
    submitted = []
    submit = broker.submit

    def after_gate(contract):
        assert len(subscriptions) == 1
        req = subscriptions[0][1]
        app.tickPrice(req, 2, 101, None)
        app.tickSize(req, 3, 100)
        if stale:
            session.quotes[(9939, "SMART")]["ask_received_at"] -= 60
        return rules(contract)

    def send(attempt):
        submitted.append((len(subscriptions), float(attempt["quote"]["ask"])))
        assert not session.quote_owners
        submit(attempt)

    broker.market_rules, broker.submit = after_gate, send
    broker.mode = "unfilled"
    admit(repo, revision)
    tick(executor, clock)
    assert submitted == ([(2, 100)] if stale else [(1, 101)])
    assert len(cancellations) == submitted[0][0]
    # A new working-order watch belongs to the already submitted order.
    assert len(subscriptions) == submitted[0][0] + 1
    executor.close()
    assert not session.quote_owners


def test_no_refresh_after_order_quote_deadline(socket_session):
    session, _, _, subscriptions, _, _ = socket_session
    reader = reader_for(session)
    with pytest.raises(MarketDataUnavailable) as exc:
        reader.quote(CONTRACT, "BUY")
    assert exc.value.diagnostic["reason"] == "QUOTE_MISSING"
    assert len(subscriptions) == 1 and not session.quote_owners


def test_one_contract_error_or_missing_side_never_cools_other_contract(socket_session):
    session, apps, _, subscriptions, _, _ = socket_session
    reader = reader_for(session)
    strategy = session.profile.strategy
    reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy)
    app, req, _ = subscriptions[-1]
    publish(app, req, bid=False)
    assert not reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy)["_diagnostic"]
    assert (
        reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy, both=True)[
            "_diagnostic"
        ]["reason"]
        == "QUOTE_MISSING"
    )
    app.error(req, 0, 354, "Not subscribed")
    with pytest.raises(MarketDataUnavailable) as error:
        reader.quote(CONTRACT, "BUY")
    assert error.value.diagnostic["ib_code"] == 354
    assert error.value.diagnostic["scope"] == "contract"
    reader.watch_quote(OTHER, "hedge", side="SELL", strategy=strategy)
    publish(app, subscriptions[-1][1])
    assert reader.quote(OTHER, "SELL")["bid"] == 100
    assert session.healthy and len(apps) == 1
    assert len(subscriptions) == 2  # Repeated empty/error observations do not resubscribe.


def test_stale_missing_and_delayed_quotes_have_distinct_diagnostics():
    book = dict(ask=100, ask_size="1", ask_received_at=time.time() - 10, market_data_type=1)
    assert quote_diagnostic(book, "BUY", 5)["reason"] == "QUOTE_STALE"
    assert quote_diagnostic({}, "BUY", 5)["reason"] == "QUOTE_MISSING"
    assert (
        quote_diagnostic({**book, "market_data_type": 3}, "BUY", 5)["reason"]
        == "QUOTE_NOT_REALTIME"
    )


def test_empty_book_refresh_is_bounded_per_contract_and_permission_cooldown_is_local(
    socket_session,
):
    session, apps, _, subscriptions, _, _ = socket_session
    reader = reader_for(session)
    strategy = session.profile.strategy
    reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy)
    # Clearly exceed the timeout; an exact float subtraction can remain just
    # below the threshold on Windows' monotonic clock without another tick.
    session.quotes[(101, "SMART")]["subscribed_mono"] -= strategy.request_timeout_seconds + 1
    reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy)
    assert len(subscriptions) == 2
    for _ in range(20):
        reader.watch_quote(CONTRACT, "entry", side="BUY", strategy=strategy)
    assert len(subscriptions) == 2
    apps[-1].error(subscriptions[-1][1], 0, 354, "Not subscribed")
    reader.release_quote(CONTRACT, "entry")
    with pytest.raises(MarketDataUnavailable) as error:
        reader.watch_quote(CONTRACT, "new-owner", side="BUY", strategy=strategy)
    assert error.value.diagnostic["ib_code"] == 354 and len(subscriptions) == 2
    reader.watch_quote(OTHER, "hedge", side="SELL", strategy=strategy)
    assert len(subscriptions) == 3


def test_paper_is_ignored_even_if_first_in_config(monkeypatch):
    live = live_profile()
    paper = live.model_copy(
        update=dict(environment="PAPER", port=7496, expected_account_id="DU_TEST")
    )
    profiles = dict(live=live, paper=paper)
    executor = SimpleNamespace(
        journal=SimpleNamespace(values=lambda _: list(profiles)),
        repository=SimpleNamespace(profile=profiles.__getitem__),
    )
    monkeypatch.setenv(
        "IBKR_DATA_SOURCES_JSON",
        json.dumps(
            [
                dict(name="paper", host=paper.host, port=7496, capabilities=["realtime"]),
                dict(name="live", host=live.host, port=7497, capabilities=["realtime"]),
            ]
        ),
    )
    reader = ReadOnlyQuotes(executor, paper)
    assert reader.source["name"] == "live"
    assert reader.session.profile == live
    reader.close()


def test_existing_maintenance_lane_recovers_without_new_intent(monkeypatch):
    calls = []
    monkeypatch.setenv("IBKR_DATA_SOURCES_JSON", "[{}]")
    executor = SimpleNamespace(
        data_readers={"shared": SimpleNamespace(maintain=lambda: calls.append("maintain"))}
    )
    maintain_market_data(executor)
    assert calls == ["maintain"]


def test_maintenance_bootstraps_registered_live_even_without_active_jobs(monkeypatch):
    calls = []
    monkeypatch.setenv("IBKR_DATA_SOURCES_JSON", "[{}]")
    p = live_profile()
    reader = SimpleNamespace(maintain=lambda: calls.append("maintain"))
    executor = SimpleNamespace(
        data_readers={},
        journal=SimpleNamespace(get=lambda *args: "live-pin"),
        repository=SimpleNamespace(profile=lambda revision: p),
        market_data=lambda profile, revision: calls.append(revision) or reader,
    )
    maintain_market_data(executor)
    assert calls == ["live-pin", "maintain"]


def test_gate_temporary_failure_can_recover_inside_original_thirty_seconds(setup):
    clock, repo, revision, executor, broker = setup
    clock.value = datetime(2026, 9, 8, 21, tzinfo=UTC)
    stream(broker, clock)
    observations = []

    def watch(contract, owner, **kwargs):
        observations.append(kwargs["both"])
        if len(observations) == 1:
            raise MarketDataUnavailable("MARKET_DATA_HANDSHAKE_FAILED", code=326)
        return broker.quote_snapshot(contract)

    broker.watch_quote = watch
    admit(repo, revision)
    tick(executor, clock)
    job = repo.require("jobs", "trade:A:entry")
    assert job["entry_book_diagnostic"]["ib_code"] == 326
    assert not executor.recovery.state(job["account"])
    tick(executor, clock, 1)
    assert len(broker.sent) == 1 and observations[:2] == [True, True]
    assert all(not both for both in observations[2:])  # Working-order observation is single-side.
    assert repo.require("jobs", job["id"])["entry_book_started_at"] == job["entry_book_started_at"]


@pytest.mark.parametrize("leg", ["ENTRY", "EXIT"])
def test_quote_fault_does_not_poison_writer_or_terminate_exit_after_three_failures(setup, leg):
    clock, repo, revision, executor, broker = setup
    admit(repo, revision)
    job_id = "trade:A:entry"
    if leg == "EXIT":
        from tests.test_trade_execution import run_job

        asyncio.run(run_job(executor, repo, clock, job_id))
        job_id = "trade:A:exit"
        clock.advance(86400)
    original = executor._step

    async def broken(job):
        raise MarketDataUnavailable("QUOTE_REQUEST_REJECTED", code=354, scope="contract")

    executor._step = broken
    for _ in range(4):
        tick(executor, clock, 1, job=job_id)
    job = repo.require("jobs", job_id)
    assert job["state"] == "WAIT_QUOTE"
    assert not executor.recovery.state(job["account"])
    assert not job.get("entry_failures")
    executor._step = original
    if leg == "ENTRY":
        tick(executor, clock, 301, job=job_id)
        assert repo.require("executions", "trade:A")["entry_reason"] == "ENTRY_QUEUE_AGE_EXCEEDED"
        assert not broker.sent


def test_hedge_quote_failure_after_main_fill_recovers_without_resubmitting_main(tmp_path):
    from decimal import Decimal

    from doxagent.trade_execution.planning import TradingConfig
    from tests.test_trade_execution import run_job
    from tests.test_trade_execution_shared_equity import setup_shared
    from tests.test_trade_groups_capital import open_trade

    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.symbols = {**broker.symbols, "SOXX": 100001}
    broker.prices["SOXX"] = Decimal(100)
    open_trade(
        repo,
        revision,
        "MU",
        "group:quote",
        TradingConfig(hedge_enabled=True, margin_index_etf="SOXX"),
    )
    asyncio.run(run_job(executor, repo, clock, "group:quote:entry"))
    assert len(broker.sent) == 1 and repo.require("lots", "group:quote")["remaining_qty"] > 0
    quote = broker.quote

    def broken(contract, side, **kwargs):
        raise MarketDataUnavailable("QUOTE_REQUEST_REJECTED", code=354, scope="contract")

    broker.quote = broken
    for _ in range(4):
        tick(executor, clock, 1, job="group:quote:hedge:entry")
    assert len(broker.sent) == 1
    assert repo.require("jobs", "group:quote:hedge:entry")["state"] == "WAIT_QUOTE"
    assert not executor.recovery.state(broker.profile.expected_account_id)
    broker.quote = quote
    asyncio.run(run_job(executor, repo, clock, "group:quote:hedge:entry"))
    assert [a["contract"]["symbol"] for a in broker.sent] == ["MU", "SOXX"]


def test_quote_fault_preserves_outstanding_order_identity_and_reconcile_state(setup):
    clock, repo, revision, executor, broker = setup
    broker.mode = "unfilled"
    admit(repo, revision)
    tick(executor, clock)
    identity = repo.attempts("trade:A:entry")[0]["id"]

    async def broken(job):
        raise MarketDataUnavailable("MARKET_DATA_SOCKET_LOST")

    executor._step = broken
    for _ in range(4):
        tick(executor, clock, 1)
    assert repo.require("jobs", "trade:A:entry")["state"] == "RECONCILE_REQUIRED"
    assert [a["id"] for a in repo.attempts("trade:A:entry")] == [identity]
    assert len(broker.sent) == 1 and not broker.cancels
