"""R4 lifecycle tests. All transports here are disconnected."""

import asyncio
import sqlite3
from datetime import timedelta
from decimal import Decimal as D

import pytest

from doxagent.trade_execution import groups
from doxagent.trade_execution import risk_budget as risk
from doxagent.trade_execution import target_entry as te
from doxagent.trade_execution.order_control import terms
from tests.test_trade_execution import setup as fixture

setup = fixture
RULE = [dict(low_edge="0", increment=".01")]


def book(bid, ask, t=100):
    return dict(
        bid=bid,
        ask=ask,
        bid_received_at=t,
        ask_received_at=t,
        bid_size=1,
        ask_size=1,
        market_data_type=1,
    )


def start(setup, name="v2", side="LONG", ticker="MU", options=None, config=None):
    clock, repo, rev, ex, b = setup
    intent = dict(
        intent_id=name,
        ticker=ticker,
        status="READY",
        released_at=clock().isoformat(),
        expires_at=(clock() + timedelta(hours=2)).isoformat(),
        trade={"decision": side},
        execution_version=2,
        execution_options=options
        if options is not None
        else dict(
            modify=["SMART/RTH", "SMART/EXTENDED"], fast_settle=["SMART/RTH", "SMART/EXTENDED"]
        ),
        execution_pin=dict(revision=rev, profile=repo.profile_payload(rev)),
    )
    if config:
        intent["trading_config"] = config
    repo.admit(intent)
    if not hasattr(b, "estimates"):
        b.mode = "working"
        b.estimates = []
        b.connection_generation = 1
        b.margin = D(500)

        def preview(c, num, **kw):
            b.estimates.append((num, kw))
            return dict(
                status="VALIDATED",
                rows=[
                    dict(
                        initial_margin_change=str(b.margin),
                        maintenance_margin_change="400",
                        equity_with_loan_change="-2",
                    )
                ],
            )

        b.what_if = preview

        def event(a, status):
            t = terms(a)
            b.sink(
                "order",
                dict(
                    t,
                    perm_id=a["order_id"] + 1000,
                    status=status,
                    connection_generation=b.connection_generation,
                    source="open" if status == "Submitted" else "status",
                    filled=str(b.cumulative.get(a["id"], 0)),
                ),
            )

        b.order_event = event
    return intent


def step(setup, job="v2:entry"):
    clock, repo, rev, ex, b = setup
    asyncio.run(ex.step(job))
    return repo.require("jobs", job)


def test_first_order_modify_partial_cancel_finish(setup):
    clock, repo, rev, ex, b = setup
    start(setup, config=dict(exit_strategy="TBUFFERATR_V2"))
    job = step(setup)
    assert b.sent, job
    a = b.sent[0]
    assert a["quantity"] == 14 and len(b.estimates) == 1
    assert b.estimates[0][0] < a["order_id"]
    b.fill(a, 3, 100)
    b.quote_price = 101
    step(setup)
    assert len(b.sent) == 2 and len(b.estimates) == 1
    assert b.sent[1]["order_id"] == a["order_id"] and b.sent[1]["quantity"] == 14
    with repo.transaction(write=False) as db:
        assert (
            db.execute(
                "SELECT json_extract(payload,'$.protection_state') FROM ts_positions"
            ).fetchone()[0]
            == "BUILDING"
        )
    clock.advance(10)
    job = step(setup)
    assert job["entry"]["anchor"]["q"] == 3
    clock.advance(25)
    step(setup)
    assert len(b.cancels) == 1
    assert step(setup)["state"] == "DONE"
    assert repo.require("lots", "v2")["remaining_qty"] == 3
    assert repo.require("executions", "v2")["entry_result"] == "PARTIAL_FILLED"
    with repo.transaction(write=False) as db:
        assert (
            db.execute("SELECT json_extract(payload,'$.sample_from') FROM ts_positions").fetchone()[
                0
            ]
            == clock().isoformat()
        )


def test_price_and_protection():
    for side, expected in [("BUY", "9.84"), ("SELL", "10.15")]:
        assert (
            te.price_target(book(9.75, 10.25), side, "EXTENDED", RULE, 5, 100)["limit_price"]
            == expected
        )
    assert (
        te.price_target(
            book(0.65, 0.98), "BUY", "EARLY", [dict(low_edge="0", increment=".0001")], 5, 100
        )["limit_price"]
        == "0.7005"
    )
    assert (
        te.grid(
            D(".999"), True, [dict(low_edge=0, increment=".03"), dict(low_edge=1, increment=".05")]
        )
        == 1
    )


def test_cancel_under_contention(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    step(setup)
    b.mode = "stuck_cancel"
    repo.fast_loop = __import__("threading").get_ident()
    blocker = sqlite3.connect(repo.journal.path)
    clock.advance(35)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            step(setup)
    finally:
        blocker.close()
    assert len(b.cancels) == 1
    step(setup)
    assert len(b.cancels) == 1


def test_risk_examples():
    auth = dict(
        p0="1.52",
        n0=413,
        side="SELL",
        initial_margin="1996.19",
        maintenance_margin="1900",
        equity_with_loan="-104.24",
        mark="1.52",
    )
    fills = [dict(quantity=200, price="1.52", exec_id="a")]
    assert risk.evaluate_preview(auth, D("1.37"), 213, fills)[0] == D("2132.38")
    assert risk.evaluate_preview(auth, D("1.36"), 213, fills) is None
    assert risk.price_envelope(200, 1000, 800, D("1.4"), D("1.6")) == 1120
    assert risk.hedge_size(D(1500), D(1) / 3, D(2250), D(50), D(100)) == 2


def test_cross_version_opposite_while_pending(setup):
    from tests.test_opposite_intent_exit import intent

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    event = b.order_event
    b.fill(a, 3)
    b.quote_price = 101
    b.order_event = lambda *_: None
    step(setup)
    assert len(b.sent) == 2
    repo.admit(
        intent(
            repo,
            rev,
            "reverse",
            direction="SHORT",
            released_at=(clock() - timedelta(seconds=41)).isoformat(),
        )
    )
    assert repo.require("executions", "reverse")["intent_action"]["kind"] == "EXIT_EXISTING_GROUP"
    step(setup)
    assert len(b.cancels) == 1
    b.sink("error", dict(client_id=a["client_id"], order_id=a["order_id"], code=201))
    event(a, "Submitted")
    b.fill(a, 2)
    event(a, "Cancelled")
    event(b.sent[-1], "Submitted")
    step(setup)
    step(setup)
    assert len(b.sent) == 2
    assert repo.require("lots", "v2")["remaining_qty"] == 5
    assert repo.require("jobs", "v2:entry")["state"] == "DONE"
    b.mode = "fill"
    b.order_event = event
    step(setup, "v2:exit")
    assert b.sent[-1]["side"] == "SELL" and b.sent[-1]["quantity"] == 5


def test_wallet_revisions_and_zero_correction(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 2)
    b.fill(a, 3)
    ex.drain_events()

    def equal():
        from doxagent.trade_execution.capital import CapitalLedger

        with repo.transaction(write=False) as db:
            truth = CapitalLedger(repo).book("DU_TEST", db=db)
            view, _ = repo.wallet(db, "DU_TEST")
            for key in ("equity", "cash", "cash_debits", "realized"):
                assert truth[key] == view[key], key

    equal()
    f = repo.fills("v2:entry")[0]
    repo.event("DU_TEST", "fees", dict(exec_id=f["exec_id"], commission="2.3", currency="USD"))
    ex.drain_events()
    equal()
    repo.event("DU_TEST", "fill", dict(f, exec_id=f["exec_id"][:-2] + "02", quantity="0"))
    ex.drain_events()
    assert repo.require("lots", "v2")["remaining_qty"] == 3
    equal()


def test_restart_cut_loss_does_not_reanchor(setup):
    from doxagent.trade_execution.executor import Executor

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    clock.advance(12)
    other = Executor(repo, broker_factory=lambda *a, **k: b)
    new = (clock, repo, rev, other, b)
    step(new)
    step(new)
    assert len(b.sent) == len(b.cancels) == 1
    assert repo.require("executions", "v2")["finish_reason"] == "PROTECTION_EVIDENCE_LOST"


def test_same_id_reject_and_aba(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    b.quote_price = 101
    step(setup)
    b.quote_price = 100
    step(setup)
    a = b.sent[-1]
    ex.drain_events()
    attempt = repo.require("attempts", a["id"])
    assert attempt["pending"]["ambiguous"]
    b.sink(
        "order",
        dict(
            terms(a),
            source="open",
            snapshot_started=clock().timestamp() + 1,
            perm_id=1000 + a["order_id"],
            status="Submitted",
            connection_generation=1,
        ),
    )
    ex.drain_events()
    assert "pending" not in repo.require("attempts", a["id"])
    assert len(b.estimates) == 1


def test_improvement_high_initial_and_second_preview(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    b.quote_price = 9.95
    orig = b.what_if

    def what(*a, **kw):
        b.margin = 2500 if not b.estimates else 2000
        b.quote_price = 9.85
        return orig(*a, **kw)

    b.what_if = what
    step(setup)
    assert len(b.estimates) == 2
    assert b.sent[0]["quantity"] == 120
    assert b.sent[0]["limit_price"] == "9.90"


def test_500_page_and_failed_batch(setup):
    clock, repo, rev, ex, b = setup
    with repo.transaction() as db:
        db.executemany(
            "INSERT INTO te_events(account,kind,payload,created_at) "
            "VALUES('DU_TEST','connection','{}',?)",
            [(clock().isoformat(),)] * 1000,
        )
    pages = []
    while True:
        prev = ex.event_page
        more = ex.drain_events(single=True)
        if prev is not ex.event_page and ex.event_page:
            pages.append(len(ex.event_page))
        if not more:
            break
    assert pages == [500, 500]
    assert ex.cursor == 1000


def test_authorized_quantity_unchanged(setup):
    _, repo, rev, ex, b = setup
    start(setup)
    b.quote_price = 9.95
    orig = b.what_if

    def change(*a, **kw):
        b.quote_price = 9.85
        return orig(*a, **kw)

    b.what_if = change
    step(setup)
    assert len(b.estimates) == 1
    assert b.sent[0]["quantity"] == 150
    assert b.sent[0]["limit_price"] == "9.90"


def test_cold_switch_preserves_old_and_unknown(setup):
    clock, repo, rev, ex, b = setup
    selected = repo.select_version(rev, 2, "fixture")
    intent = start(setup)
    repo.select_version(rev, 1, "rollback")
    repo.admit(dict(intent, execution_version=1))
    assert selected["version"] == repo.require("executions", "v2")["execution_version"] == 2
    with pytest.raises(ValueError, match="UNSUPPORTED_EXECUTION_VERSION"):
        repo.admit(dict(intent, intent_id="bad", execution_version=5))
    with repo.transaction(write=False) as db:
        assert groups.active_truth(db, "DU_TEST") == groups.active_executions(db, "DU_TEST")


def test_official_preview_and_late_packet():
    pytest.importorskip("ibapi.order_cancel")
    from ibapi.order_state import OrderState

    from doxagent.trade_execution.ibkr_session import IbkrSession
    from tests.test_trade_execution import profile

    calls = []
    session = IbkrSession(
        profile(), event_sink=lambda *a: calls.append(a), write_guard=lambda: None
    )
    app = session.app = session._make_app()
    app.isConnected = lambda: True
    session.accounts = ["DU_TEST"]
    session.healthy = True
    orders = {}
    app.placeOrder = lambda n, c, o: orders.update({n: (c, o)})
    contract = dict(con_id=1, exchange="SMART", symbol="MU", currency="USD")
    req = session.start_preview(contract, 1, full=True)
    second = session.start_preview(contract, 2, full=True)
    state = OrderState()
    state.warningText = "info"
    app.openOrder(1, *orders[1], state)
    assert not req["event"].is_set()
    state.initMarginChange = "1996.19"
    state.maintMarginChange = "1550"
    state.equityWithLoanChange = "-104.24"
    app.openOrder(2, *orders[2], state)
    assert not req["event"].is_set()
    assert risk.merge_preview(session.await_preview(second)["rows"])["initial_margin"] == "1996.19"
    app.openOrder(1, *orders[1], state)
    assert len(session.await_preview(req)["rows"]) == 2
    app.openOrder(1, *orders[1], state)
    assert not calls and not session.orders


def test_worker_owns_one_order_and_exit_during_preview(setup, monkeypatch):
    import threading

    from doxagent.execution_wake import notify
    from doxagent.trade_execution.worker import run_worker

    clock, repo, rev, ex, b = setup
    start(setup)
    entered = threading.Event()
    release = threading.Event()
    original = b.what_if

    def slow(*a, **kwargs):
        entered.set()
        release.wait(2)
        return original(*a, **kwargs)

    b.what_if = slow

    async def run():
        task = asyncio.create_task(run_worker(ex))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            with repo.journal.transaction() as db:
                groups.request_exit(db, "v2", clock().isoformat(), "TEST")
            notify(repo.journal, "executor")
            for _ in range(100):
                if repo.require("jobs", "v2:entry")["state"] == "DONE":
                    break
                await asyncio.sleep(0.01)
            assert repo.require("jobs", "v2:entry")["state"] == "DONE"
            release.set()
            await asyncio.sleep(0.03)
            assert not b.sent
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_worker_live_event_flow_without_network(setup):
    from doxagent.trade_execution.worker import run_worker

    clock, repo, rev, ex, b = setup
    start(setup)
    b.mode = "fill"

    async def run():
        task = asyncio.create_task(run_worker(ex))
        try:
            for _ in range(200):
                j = repo.require("jobs", "v2:entry")
                if j["state"] == "DONE":
                    break
                await asyncio.sleep(0.01)
            assert j["state"] == "DONE", j
            assert len(b.sent) == len(b.estimates) == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_shared_hedge_main_and_late_callback(tmp_path):
    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    clock, repo, rev, ex, b = data
    start(data, config=dict(hedge_enabled=True, margin_index_etf="BE", hedge_ratio="0.5"))
    b.mode = "fill"
    sink = b.sink

    def emit(kind, v):
        if kind == "order":
            v = dict(v, perm_id=1000 + v["order_id"], connection_generation=1, source="status")
        sink(kind, v)

    b.sink = emit
    step(data)
    assert step(data)["state"] == "DONE"
    assert repo.require("jobs", "v2:hedge:entry")["state"] == "READY"
    clock.advance(36)
    step(data, "v2:hedge:entry")
    hedge = step(data, "v2:hedge:entry")
    assert len(b.sent) == 2, hedge
    assert hedge["state"] == "DONE"
    assert repo.require("lots", "v2:hedge")["remaining_qty"] == 7
    assert len(b.estimates) == 2


def test_cash_substitute_no_margin_no_slots(setup):
    from doxagent.trade_execution.capital import CapitalLedger
    from tests.test_trade_execution import profile

    clock, repo, _, ex, b = setup
    rev = repo.import_profile(profile(account_type="CASH"))
    CapitalLedger(repo).set_main_limit("DU_TEST", 1500, "cash explicit config")
    data = clock, repo, rev, ex, b
    start(
        data,
        side="SHORT",
        config=dict(cash_short_substitute_enabled=True, inverse_single_stock_etf="MUD"),
    )
    b.mode = "fill"
    j = step(data)
    assert b.sent, j
    assert b.sent[0]["contract"]["symbol"] == "MUD"
    assert b.sent[0]["side"] == "BUY" and not b.estimates
    with repo.transaction(write=False) as db:
        assert db.execute("SELECT COUNT(*) FROM te_cash_slots").fetchone()[0] == 0


def test_late_status_does_not_release_until_fill_and_no_duplicate(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.cumulative[a["id"]] = 1
    b.order_event(a, "Cancelled")
    step(setup)
    assert repo.require("attempts", a["id"])["state"] != "SETTLED"
    b.cumulative.clear()
    b.fill(a, 1)
    step(setup)
    assert repo.require("attempts", a["id"])["state"] == "SETTLED"
    assert len(b.sent) == 1
    clock.advance(1)
    step(setup)
    assert b.sent[-1]["order_id"] != a["order_id"]
    assert b.sent[-1]["quantity"] == a["quantity"] - 1


def test_historical_cancel_windows():
    """Nine Dec 2026 windows. Identifiers are local aliases, event order preserved."""
    import json
    from collections import Counter
    from pathlib import Path

    from doxagent.trade_execution.order_control import reconcile_need, reduce_order

    cases = json.loads(
        (Path(__file__).parent / "fixtures" / "trade_cancel_windows.json").read_text()
    )
    counts = Counter()
    totals = []
    for case in cases:
        t = case["terminal"]
        a = dict(
            order_id=t["order_id"],
            client_id=t["client_id"],
            state="CANCEL_PENDING",
            quantity=int(t["filled"]) + int(t["remaining"]),
        )
        closed = dict(t, connection_generation=1, source="status")
        reduce_order(a, closed)
        owned = dict(case["matches"])
        seen = set(case["prior"])
        for kind, number, order, value in case["events"]:
            counts[kind] += 1
            if kind == "fill":
                assert number in seen
                if order == a["order_id"]:
                    assert owned[number] == int(value)
            if kind == "order" and order == a["order_id"]:
                assert value == t["status"]
                reduce_order(a, closed)
        n = sum(owned.values())
        totals.append(n)
        assert reconcile_need(a, n, 1) == "SETTLE"
        if n:
            assert reconcile_need(a, n - 1, 1) == "EXECUTIONS"
        assert reconcile_need(a, n, 2) == "RECOVER"
    assert totals == [0, 400, 1, 0, 0, 0, 0, 0, 0]
    assert counts == dict(fill=58, fees=58, order=66)


def test_mnov_no_price_and_late_correction(setup):
    clock, *_ = setup
    cut = clock()
    rules = [dict(low_edge=0, increment=".0001")]
    target = te.price_target(book(".70", ".90"), "SELL", "EXTENDED", rules, 5, 100)
    assert D(target["limit_price"]) == D(".86")

    def at(anchor, fs=(), price=target, observed=True):
        return te.boundary(
            cut, cut, dict(Q=413, anchor=anchor), fs, "SELL", rules, price, observed=observed
        )

    empty = at(None, price=None)
    assert empty["status"] == "NO_PRICE_AT_CUT"
    assert at(empty, observed=False) is None
    fixed = at(empty)
    assert D(fixed["limit"]) == D(".774")
    fill = dict(time=(cut - timedelta(seconds=1)).isoformat(), quantity="200", price="1.52")
    revised = at(fixed, [fill])
    assert D(revised["limit"]) > D(fixed["limit"])
    assert at(revised)["limit"] == revised["limit"]
    assert (
        te.boundary(cut, cut, dict(Q=413), [fill], "SELL", RULE, None, observed=True)["limit"]
        == "1.23"
    )
    assert (
        te.boundary(
            cut,
            cut,
            dict(Q=413),
            [dict(fill, time=cut.isoformat())],
            "SELL",
            RULE,
            None,
            observed=True,
        )["q"]
        == 0
    )


@pytest.mark.parametrize("keys", [2, 4, 8])
def test_parallel_authorizations_never_double_spend(tmp_path, keys):
    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    clock, repo, rev, ex, b = data
    b.symbols = {**b.symbols, **{f"STK{chr(65 + i)}": 100 + i for i in range(keys)}}
    names = list(b.symbols)[-keys:]
    for name in names:
        b.prices[name] = D(100)
        start(data, name, ticker=name)
    b.mode = "unfilled"
    b.available = D(5050)

    async def run():
        for _ in range(keys + 3):
            await asyncio.gather(*(ex.step(name + ":entry") for name in names))
            ex.drain_events()

    asyncio.run(run())
    assert len(b.sent) == 2
    assert len(set(a["order_id"] for a in b.sent)) == 2
    assert len(set(a["job_id"] for a in b.sent)) == 2
    assert (
        sum(
            D(repo.require("executions", k).get("commitments", {}).get("MAIN", {}).get("funds", 0))
            for k in names
        )
        <= 1050
    )
    assert len(b.estimates) == keys


def test_callback_write_failure_freezes_risk_but_not_cancel(setup, monkeypatch):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    step(setup)
    a = b.sent[0]
    with monkeypatch.context() as patch:

        def failed(*args):
            raise sqlite3.OperationalError("disk I/O error")

        patch.setattr(repo, "event", failed)
        with pytest.raises(sqlite3.OperationalError):
            ex.persist_callback(a["account"], "order", terms(a))
    b.quote_price = 101
    step(setup)
    assert len(b.sent) == 1
    clock.advance(35)
    step(setup)
    step(setup)
    assert len(b.cancels) == 1
    assert repo.require("attempts", a["id"])["state"] != "SETTLED"


def test_unsent_fence_rollback_and_no_reuse(setup, monkeypatch):
    clock, repo, rev, ex, b = setup
    start(setup)
    with monkeypatch.context() as patch:
        patch.setattr(repo, "send_allowed", lambda *a: False)
        j = step(setup)
    assert not b.sent and "Q" not in j["entry"]
    void = repo.attempts("v2:entry")[0]
    assert void["state"] == "NOT_SENT"
    step(setup)
    assert len(b.estimates) == 1
    assert b.sent[0]["order_id"] > void["order_id"]


def test_post_submit_crash_no_duplicate(setup):
    from doxagent.trade_execution.executor import Executor

    clock, repo, rev, ex, b = setup
    start(setup)

    def crash(a):
        b.sent.append(a)
        raise SystemExit

    b.submit = crash
    with pytest.raises(SystemExit):
        step(setup)
    assert repo.attempts("v2:entry")[0]["state"] == "SUBMITTING"
    after = Executor(repo, broker_factory=lambda *a, **k: b)
    b.connection_generation += 1
    clock.advance(2)
    for _ in range(3):
        step((clock, repo, rev, after, b))
    assert len(b.sent) == 1
    assert len(b.cancels) == 1


def test_144_price_mark_and_partial_coverage():
    import itertools

    auth = dict(
        side="SELL",
        n0=413,
        p0="1.52",
        initial_margin="1996.19",
        maintenance_margin="1395.94",
        equity_with_loan="-72.29",
        mark="1.75",
    )
    for mark, expected in [("1.40", [14, 0, 34]), ("1.75", [14, 0, 34]), ("2.10", [14, 34, 0])]:
        counts = [0, 0, 0]
        for filled, price, room in itertools.product(
            (0, 200, 412), ("1.37", "1.51", "1.53", "1.67"), (2050, 2100, 2250, 2500)
        ):
            fills = [dict(quantity=filled, price="1.52", exec_id="a")]
            need, stress, _ = risk.evaluate_preview(auth, D(price), 413 - filled, fills, D(mark))
            counts[0 if need > room else 1 if stress > room else 2] += 1
        assert counts == expected
    partial = dict(
        auth, initial_margin="1030", equity_with_loan="-37", reflected=["a"], marked_qty=213
    )
    fills = [dict(quantity=200, price="1.52", exec_id="a")]
    need, stress, _ = risk.evaluate_preview(auth, D("1.37"), 213, fills, D("2.10"), basis=partial)
    assert need == D("1098.95") and stress == D("1379.50")
    assert (
        risk.fit(
            dict(auth, initial_margin=10000, n0=150),
            150,
            20000,
            20000,
            None,
            (D(10000), D(10000), D(10000)),
            first=True,
            cap_units=3,
        )
        == 100
    )


def test_reject_modify_open_proof_does_not_reopen_old_request(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.quote_price = 101
    b.order_event = lambda *a: None
    step(setup)
    b.sink("error", dict(client_id=a["client_id"], order_id=a["order_id"], code=201))
    b.sink(
        "order",
        dict(
            terms(a),
            perm_id=1000 + a["order_id"],
            source="open",
            status="Submitted",
            connection_generation=1,
            snapshot_started=clock().timestamp() + 1,
        ),
    )
    step(setup)
    order = repo.require("attempts", a["id"])
    assert order["refused"]["kind"] == "REPRICE" and not order.get("pending")
    assert len(b.sent) == 2 and not b.cancels
    assert D(repo.require("executions", "v2")["commitments"]["MAIN"]["funds"]) == 502


def test_no_prorata_release_and_residual_covered_once(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 5)
    step(setup)
    clock.advance(35)
    step(setup)
    step(setup)
    g = repo.require("executions", "v2")
    charge = g["commitments"]["MAIN"]
    assert D(charge["funds"]) == 502
    assert D(g["main_exposure"]) == 500
    snapshot = dict(
        b.sync(),
        ownership_fill_start=charge["watermark"],
        portfolio=[dict(con_id=9939, quantity=55)],
    )
    with repo.transaction(write=False) as db:
        assert repo.coverage(db, a["account"], snapshot)["contracts"] == [9939]
        snapshot["positions"][9939] = 56
        assert not repo.coverage(db, a["account"], snapshot)["contracts"]
        assert not repo.coverage(db, a["account"], dict(snapshot, source="STREAM"))
    assert risk.contribution(g, {}, lambda c: False).unresolved == 502
    assert risk.contribution(g, {}, lambda c: True).unresolved == 0


def test_crossed_or_incomplete_bidask_falls_back_to_l1():
    from doxagent.trade_execution.ibkr_session import IbkrSession
    from tests.test_trade_execution import profile

    s = IbkrSession(profile(), event_sink=lambda *a: None)
    s.healthy = True
    c = dict(con_id=99, exchange="SMART")
    s.quotes[99, "SMART"] = book(8, 10)
    s.bidask[99, "SMART"] = book(10, 8, 101)
    assert s.target_snapshot(c)["bid"] == 8
    s.bidask[99, "SMART"] = book(9, 10, 102)
    assert s.target_snapshot(c)["bid"] == 9
    s.quotes[99, "SMART"]["halted"] = 1
    assert s.target_snapshot(c)["halted"] == 1


def test_price_already_reduced_still_needs_proven_initial_margin(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    b.quote_price = 9.95
    original = b.what_if

    def price_change(*a, **kw):
        b.margin = 2050 if not b.estimates else 1999
        b.quote_price = 10.65
        return original(*a, **kw)

    b.what_if = price_change
    step(setup)
    assert [kw["quantity"] for _, kw in b.estimates] == [150, 140]
    assert len(b.sent) == 1 and b.sent[0]["quantity"] == 140


def test_denial_without_amount_only_one_floor_probe(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    original = b.what_if
    tried = []

    def denied(*a, **kw):
        tried.append(kw["quantity"])
        if len(tried) == 1:
            raise RuntimeError("IBKR_201: insufficient margin")
        return original(*a, **kw)

    b.what_if = denied
    step(setup)
    assert tried == [14, 4] and b.sent[0]["quantity"] == 4


def test_activity_index_old_database_rebuild_and_bounded_history(setup):
    from doxagent.trade_execution.repository import ExecutionRepository

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    ex.drain_events()
    before = repo.require("attempts", b.sent[0]["id"])
    with repo.transaction() as db:
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'target_%'"
        ).fetchall():
            db.execute("DROP TRIGGER " + row[0])
        db.execute("DROP TABLE te_active_groups")
        db.execute("DELETE FROM te_meta WHERE key IN ('targets_schema','active_index')")
    migrated = ExecutionRepository(repo.journal)
    assert migrated.require("attempts", before["id"]) == before
    assert migrated.journal.get("trade_execution", "event_cursor") == ex.cursor
    sizes = []
    with migrated.transaction() as db:
        for n in (10, 100, 1000):
            db.executemany(
                "INSERT INTO te_executions VALUES(?,'DU_TEST','MU',?)",
                [(f"old-{n}-{i}", '{"group_state":"CLOSED"}') for i in range(n)],
            )
            ticks = []
            db.set_progress_handler(lambda counter=ticks: counter.append(1), 1)
            active = groups.active_executions(db, "DU_TEST", ticker="MU", limit=2)
            db.set_progress_handler(None, 0)
            sizes.append(len(ticks))
            assert len(active) == 1 and active == groups.active_truth(
                db, "DU_TEST", ticker="MU", limit=2
            )
    assert max(sizes) - min(sizes) <= 5


def test_main_priority_trims_only_second_hedge(tmp_path):
    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    clock, repo, revision, executor, b = data
    b.available = D("6400")  # E=20,000. Same 2,400 of usable funds as R4 case A.
    config = dict(hedge_enabled=True, margin_index_etf="OTHER", hedge_ratio=".33")
    for ticker in ("MU", "BE"):
        start(data, ticker, ticker=ticker, config=config)
        b.prices[ticker] = D("9.95")
    b.prices["OTHER"] = D("50")
    b.mode = "unfilled"
    b.margin = D("998")
    step(data, "MU:entry")
    step(data, "BE:entry")
    g = [repo.require("executions", name) for name in ("MU", "BE")]
    assert len(b.estimates) == 2
    assert [a["quantity"] for a in b.sent] == [150, 150]
    assert [x["plan"]["hedge_quantity"] for x in g] == [10, 2]
    assert (
        sum(
            D(x["fee_reserve_usd"]) + sum(D(v["funds"]) for v in x["commitments"].values())
            for x in g
        )
        == 2400
    )


def test_mnov_last_diagnostic_with_two_competing_intents(setup):
    """No intervening quotes are inferred. The last diagnostic is the first supplied price."""
    import time
    from datetime import UTC, datetime

    clock, repo, rev, ex, b = setup
    clock.value = datetime(2026, 12, 23, 11, 0, 35, 760521, tzinfo=UTC)
    contract = b.contract
    b.contract = lambda *a, **kw: dict(
        contract(*a, **kw), trading_hours="20261223:0400-20261223:2000"
    )
    b.market_rules = lambda _: [dict(low_edge=0, increment=".0001")]
    b.quote = lambda *a, **kw: {}
    start(setup, "first", "SHORT", "MNOV")
    step(setup, "first:entry")
    clock.advance(10)
    assert step(setup, "first:entry")["entry"]["anchor"]["status"] == "NO_PRICE_AT_CUT"
    for name, sec, usec in [("IR", 55, 949797), ("GW", 64, 812313)]:
        clock.value = datetime(2026, 12, 23, 11, 0, tzinfo=UTC) + timedelta(
            seconds=sec, microseconds=usec
        )
        start(setup, name, "SHORT", "MNOV")
        assert repo.require("executions", name)["entry_reason"] == "TICKER_ACTIVE_GROUP"
    clock.value = datetime(2026, 12, 23, 11, 1, 6, 172305, tzinfo=UTC)
    b.quote = lambda *a, **kw: book(".65", ".98", time.time())
    j = step(setup, "first:entry")
    assert len(b.estimates) == len(b.sent) == 1, j
    assert b.sent[0]["mode"] == "PASSIVE" and D(b.sent[0]["limit_price"]) == D(".914")
    assert D(j["entry"]["anchor"]["limit"]) == D(".8226")
    clock.advance(5)
    step(setup, "first:entry")
    assert len(b.cancels) == 1
    assert step(setup, "first:entry")["state"] == "DONE"


def test_late_partial_fill_between_cancel_and_reprice(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 2)
    b.quote_price = 88
    b.mode = "stuck_cancel"
    step(setup)
    assert len(b.cancels) == 1 and len(b.estimates) == 1
    b.fill(a, 1)
    b.order_event(a, "Cancelled")
    step(setup)
    clock.advance(1)
    j = step(setup)
    assert len(b.estimates) == 2, j
    assert b.sent[-1]["quantity"] == 11 and j["entry"]["Q"] == 14
    assert b.sent[-1]["order_id"] > a["order_id"]
    holds = repo.require("executions", "v2")["commitments"]
    assert D(holds["MAIN_PRIOR"]["funds"]) == 502
    assert D(holds["MAIN"]["funds"]) == 502


def test_older_status_and_price_cap_cannot_ack_a_pending_change(setup):
    from doxagent.trade_execution.order_control import reduce_order

    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = repo.require("attempts", b.sent[0]["id"])
    packet = dict(terms(a), status="Submitted", perm_id=101, connection_generation=1)
    reduce_order(a, dict(status="Submitted", price_cap=100, filled="3"))
    reduce_order(a, dict(status="Submitted", price_cap=0, filled="1"))
    reduce_order(a, packet)
    assert a.get("pending") and a["broker_filled"] == "3" and not a.get("quantity_conflict")
    reduce_order(a, dict(status="Submitted", price_cap=0, filled="3"))
    reduce_order(a, packet)
    assert not a.get("pending")


def test_unverified_modify_route_does_not_cancel_still_marketable_order(setup):
    clock, repo, rev, ex, b = setup
    start(setup, options={})
    step(setup)
    b.quote_price = 100.10
    step(setup)
    assert len(b.sent) == 1 and not b.cancels
    b.quote_price = 101
    step(setup)
    assert len(b.cancels) == 1 and len(b.sent) == 1


def test_different_af_and_lookahead_watermarks_only_debit_the_uncovered_side(setup):
    clock, repo, rev, ex, b = setup
    start(setup)
    step(setup)
    a = b.sent[0]
    b.fill(a, 5)
    step(setup)
    clock.advance(35)
    step(setup)
    step(setup)
    g = repo.require("executions", "v2")
    charge = g["commitments"]["MAIN"]
    clock.advance(2)
    snapshot = dict(
        b.sync(),
        ownership_fill_start=charge["watermark"],
        portfolio=[dict(con_id=9939, quantity=55)],
    )
    values = snapshot["account_values"]
    af, laaf = values["AvailableFunds"], values["LookAheadAvailableFunds"]
    af.update(value="10000", asof=clock().timestamp())
    laaf.update(value="12000", asof=clock().timestamp() - 5)
    j = dict(account=a["account"], role="MAIN")
    new = dict(account_type="MARGIN", id="new")
    with repo.transaction(write=False) as db:

        def available():
            snapshot["coverage"] = repo.coverage(db, a["account"], snapshot)
            return repo.risk_view(db, new, j, snapshot, {"equity": "10000"}, D(0))

        view = available()
        assert view.high == view.funds
        af["value"], laaf["value"] = "12000", "10000"
        view = available()
        assert view.high - view.funds == D(502)
        laaf["asof"] = clock().timestamp()
        view = available()
        assert view.high == view.funds


def test_micro_reprice_keeps_existing_authority_not_rolling_budget(setup):
    _, repo, rev, _, b = setup
    opts = repo.select_version(rev, 2, "candidate")["options"]
    assert opts["modify"] == opts["fast_settle"] == ["SMART/RTH", "SMART/EXTENDED"]
    assert opts["observation_gap"] == {"SMART/EXTENDED": 2}
    assert opts["bid_ask_streams"] == 2
    b.market_rules = lambda _: [dict(low_edge=0, increment=".0001")]
    b.quote_price = ".5000"
    start(setup, options=opts)
    j = step(setup)
    assert b.sent, j.get("error") or j.get("reason")
    a = b.sent[0]
    assert a["quantity"] == 2985 and D(a["limit_price"]) * 2985 <= 1500
    for p in (".5005", ".502", ".509"):
        b.quote_price = p
        step(setup)
        assert not b.cancels and b.sent[-1]["order_id"] == a["order_id"]
        assert b.sent[-1]["quantity"] == a["quantity"]
        assert D(b.sent[-1]["limit_price"]) * a["quantity"] <= 1530
    assert len(b.sent) == 4 and len(b.estimates) == 1
    b.quote_price = ".51"
    step(setup)
    assert len(b.cancels) == 1
    assert risk.reprice_quantity(D(1500), D(1501), D(750), D(".502"), 1500) < 1500
    assert risk.reprice_quantity(D(1500), D(2000), D(750), D(".502"), 1500) == 1500
    assert risk.reprice_quantity(D(1500), D(2000), D(778), D(".502"), 1500) < 1500
    assert risk.reprice_quantity(D(500), D(2000), D(0), D(".530"), 1000) == 1000
    assert risk.initial_plan(D(1500), D(2000), D("1.53"))[1] == 980
    for cost, unit, room, expected in (
        ("750", ".5200", "1530", 1500),
        ("750", ".5201", "2000", 1442),
        ("750", ".5200", "1529.99", 1442),
        ("0", "1.0200", "1530", 1500),
        ("0", "1.0201", "2000", 1470),
    ):
        assert risk.reprice_quantity(D(1500), D(room), D(cost), D(unit), 1500) == expected
    assert (
        repo.select_version(rev, 1, "back")["options"]
        == repo.select_version(
            rev, 2, "explicit", modify=[], fast_settle=[], bid_ask_streams=0, observation_gap={}
        )["options"]
    )


def test_observe_requires_sustained_mask_and_post_terminal_quote(setup):
    import time
    from datetime import UTC, datetime

    clock, repo, rev, ex, b = setup
    clock.value = datetime(2026, 9, 8, 11, tzinfo=UTC)
    q = book(".65", ".98", time.time())
    b.quote = lambda *a, **kw: q
    b.market_rules = lambda _: [dict(low_edge=0, increment=".0001")]
    start(setup, side="SHORT", options=repo.select_version(rev, 2, "observe")["options"])
    step(setup)
    a = b.sent[0]
    clock.advance(1)
    q.update(book(".65", a["limit_price"], time.time()))
    step(setup)
    clock.advance(7)
    step(setup)
    assert not b.cancels
    clock.advance(1)
    step(setup)
    assert len(b.cancels) == 1
    stale = time.time()
    step(setup)
    assert repo.require("attempts", a["id"])["state"] == "SETTLED"
    q.update(book(".65", ".97", stale))
    step(setup)
    assert len(b.sent) == 1
    clock.advance(4)
    q.update(book(".65", ".97", time.time()))
    step(setup)
    assert len(b.sent) == 2 and a["order_id"] < b.sent[-1]["order_id"]
    assert len(b.estimates) == 1
    step(setup)
    assert ex.targets["v2:entry"]["measured_gap"] >= 4
    q.update(book(".65", b.sent[-1]["limit_price"], time.time()))
    step(setup)
    clock.advance(8.1)
    step(setup)
    assert len(b.cancels) == 1


def test_report_dedup_only_after_commit_and_not_corrections(setup):
    from doxagent.trade_execution.ibkr_session import IbkrSession
    from tests.test_trade_execution import profile

    seen = []

    def hook(kind, payload):
        seen.append((kind, payload))
        if len(seen) == 1:
            raise sqlite3.OperationalError("database is locked")

    s = IbkrSession(profile(), event_sink=hook)
    v = dict(exec_id="F.01", price="9")
    with pytest.raises(sqlite3.OperationalError):
        s._report("fill", v)
    for value in (v, v.copy(), dict(v, price="10"), v):
        s._report("fill", value)
    s._report("fees", v)
    assert len(seen) == 5
    for i in range(1026):
        s._report("fill", dict(v, exec_id=str(i)))
    assert len(s.durable_reports) == 1024


def test_tick_stream_lifecycle_and_socket_loss():
    import time

    pytest.importorskip("ibapi.order_cancel")
    from doxagent.trade_execution.data_session import ReadOnlyDataSession
    from tests.test_trade_execution import profile

    s = ReadOnlyDataSession(profile())
    s.app = app = s._make_app()
    s.healthy = s.socket_ready = True
    sub, seen, cancelled = [], [], []
    app.reqTickByTickData = lambda *args: sub.append(args)
    app.cancelTickByTickData = cancelled.append
    s._contract_object = lambda c: c
    c = dict(con_id=77, exchange="SMART")
    key = 77, "SMART"
    s.quotes[key] = book(8, 10)
    s.listen(c, "a", seen.append, 2)
    s.listen(c, "b", seen.append, 2)
    assert len(sub) == 1 and sub[0][2:] == ("BidAsk", 0, False)
    req = sub[0][0]
    app.tickByTickBidAsk(req, int(time.time()) - 70, 9, 10, 5, 6, None)
    assert not seen
    app.tickByTickBidAsk(req, int(time.time()), 9, 10, 5, 6, None)
    assert len(seen) == 2 and s.target_snapshot(c)["bid"] == 9
    before = s.target_snapshot(c)["ask_received_at"]
    app.tickByTickBidAsk(req, int(time.time()), 9.1, 10, 6, 6, None)
    assert s.target_snapshot(c)["ask_received_at"] == before
    app.tickByTickBidAsk(req, int(time.time()), 9.1, 10, 6, 9, None)
    assert s.target_snapshot(c)["ask_received_at"] >= before
    s.release_quote(c, "a")
    app.error(-1, 0, 1100, "down")
    app.error(-1, 0, 1102, "up")
    assert not (s.target_snapshot(c) or {}).get("bid")
    s.release_quote(c, "b")
    assert not s.bidask
    s.listen(dict(c, exchange="EARLY"), "later", seen.append, 2)
    assert len(sub) == 1


@pytest.mark.parametrize("session", ["RTH", "EXTENDED"])
def test_official_adapter_roundtrip_offline(setup, session):
    """Real adapter and order objects. No socket. Model actual separate status/open packets."""
    pytest.importorskip("ibapi.order_cancel")
    from ibapi.order_state import OrderState

    from doxagent.trade_execution.ibkr_session import IbkrSession

    clock, repo, rev, executor, broker = setup
    if session == "EXTENDED":
        clock.value = clock().replace(hour=11)
    start(setup, options=repo.select_version(rev, 2, "adapter")["options"])
    adapter = IbkrSession(broker.profile, event_sink=broker.sink, write_guard=lambda: None)
    app = adapter.app = adapter._make_app()
    app.isConnected = lambda: True
    adapter.accounts = [broker.profile.expected_account_id]
    adapter.healthy = True
    adapter.connection_generation = broker.connection_generation
    calls = []
    cancellations = []
    app.placeOrder = lambda n, c, o: calls.append((n, c, o))
    app.cancelOrder = lambda n, c: cancellations.append(n)

    def send(a):
        broker.sent.append(a)
        adapter.submit(a)
        broker.next_id = adapter.next_id

    broker.submit = send
    broker.cancel = adapter.cancel

    def echo(n, c, o):
        o.permId = 44
        o.clientId = broker.profile.client_id
        state = OrderState()
        state.status = "Submitted"
        app.openOrder(n, c, o, state)

    def status(name, n, q):
        app.orderStatus(n, name, q, 14 - q, 0, 44, 0, 0, broker.profile.client_id, "", 0)

    step(setup)
    n, c, o = calls[0]
    assert o.outsideRth == (session == "EXTENDED") and int(o.totalQuantity) == 14
    status("Submitted", n, 0)
    step(setup)
    assert repo.attempts("v2:entry")[0].get("pending")
    echo(n, c, o)
    broker.fill(broker.sent[0], 3, 100)
    broker.quote_price = 101
    step(setup)
    assert len(calls) == 2 and calls[1][0] == n and int(calls[1][2].totalQuantity) == 14
    status("Submitted", n, 3)
    broker.quote_price = 102
    step(setup)
    assert len(calls) == 2
    echo(*calls[1])
    step(setup)
    assert len(calls) == 3 and calls[2][0] == n
    clock.advance(35)
    step(setup)
    assert cancellations == [n]
    status("Cancelled", n, 3)
    step(setup)
    assert repo.require("jobs", "v2:entry")["state"] == "DONE"
    assert repo.require("lots", "v2")["remaining_qty"] == 3


def test_maintenance_and_leg_reads_do_not_scale_with_closed_history(setup):
    from doxagent.trade_execution.manual_finance import closes

    _, repo, _, ex, b = setup
    account = "DU_TEST"
    start(setup)
    step(setup)
    ex.drain_events()
    sizes = []
    with repo.transaction() as db:
        for n in (1, 10, 100, 1000):
            for i in range(n):
                k = f"old-{n}-{i}"
                db.execute(
                    "INSERT INTO te_jobs(id,account,leg,state,payload) "
                    "VALUES(?,?,'ENTRY','DONE','{}')",
                    (k, account),
                )
                db.execute(
                    "INSERT INTO te_attempts(id,account,order_id,client_id,state,payload) "
                    "VALUES(?,?,?,82,'SETTLED','{}')",
                    (k, account, 1000 + i),
                )
                db.execute(
                    "INSERT INTO te_lots VALUES(?,?,1,?)", (k, account, '{"remaining_qty":0}')
                )
                db.execute(
                    "INSERT INTO te_lot_adjustments VALUES(?,?,1,?)",
                    (k, account, '{"lot_id":"other"}'),
                )
                db.execute(
                    "INSERT INTO te_events(account,kind,payload) VALUES(?,'order','{}')", (account,)
                )
            cursor = db.execute("SELECT max(id) FROM te_events").fetchone()[0]
            steps = []
            db.set_progress_handler(lambda log=steps: log.append(1), 1)
            try:
                assert not list(closes(db, account, "v2"))
                assert not repo.leg_fills(db, ("v2:entry", "v2:exit"))
                for sql in (
                    "SELECT execution_id FROM te_jobs WHERE state NOT IN ('DONE','FAILED')",
                    "SELECT 1 FROM te_attempts WHERE account='DU_TEST' "
                    "AND state NOT IN ('SETTLED','NOT_SENT') LIMIT 1",
                    "SELECT MAX(order_id) FROM te_attempts WHERE account='DU_TEST' "
                    "AND client_id=82",
                    "SELECT 1 FROM te_lots WHERE account='DU_TEST' "
                    "AND CAST(json_extract(payload,'$.remaining_qty') AS REAL)>0 LIMIT 1",
                    "SELECT id FROM te_attempts WHERE state='PREPARED'",
                ):
                    db.execute(sql).fetchall()
                assert not db.execute(
                    "SELECT * FROM te_events WHERE id>? ORDER BY id LIMIT 500", (cursor,)
                ).fetchall()
            finally:
                db.set_progress_handler(None, 0)
            sizes.append(len(steps))
    print("sql_vm_steps_cold_then_warm", sizes)
    assert max(sizes[1:]) - min(sizes[1:]) <= 10
    assert max(sizes) < 300


def test_mnov_gateway_bidask_shadow():
    # reqHistoricalTicks BID_ASK, 2026-12-23 UTC. Whole-second timestamps only.
    from datetime import UTC, datetime

    released = datetime(2026, 12, 23, 11, 0, 35, 760521, tzinfo=UTC)
    cut, end = te.window(
        dict(
            released_at=released.isoformat(), expires_at=(released + timedelta(hours=1)).isoformat()
        )
    )
    rows = [
        (36, ".6128", ".9993", 100, 200),
        (40, ".6128", ".9993", 200, 200),
        (42, ".6128", ".9993", 300, 200),
        (50, ".655", ".9993", 100, 200),
        (52, ".65", ".9993", 100, 200),
        (53, ".65", ".98", 100, 5000),
        (66, ".65", ".9799", 100, 100),
        (68, ".65", ".9799", 1100, 100),
        (69, ".654", ".9799", 200, 100),
    ]
    rules = [dict(low_edge=0, increment=".0001"), dict(low_edge=1, increment=".01")]
    prices = []
    entry = {}
    previous = None
    for sec, bid, ask, n, m in rows:
        at = released.replace(second=0, microsecond=0) + timedelta(seconds=sec)
        assert released < at < end
        if at >= cut and not entry:
            entry["anchor"] = te.boundary(cut, cut, {}, [], "SELL", rules, previous, observed=True)
        q = dict(book(bid, ask, at.timestamp()), bid_size=n, ask_size=m)
        previous = te.price_target(
            q, "SELL", "EXTENDED", rules, 5, at.timestamp(), entry.get("anchor", {}).get("limit")
        )
        assert previous["mode"] == "PASSIVE"
        prices.append(D(previous["limit_price"]))
    assert D(entry["anchor"]["limit"]) == D(".8298")
    assert prices == list(
        map(D, [".9220"] * 3 + [".9305", ".9295", ".9140", ".9140", ".9140", ".9148"])
    )
