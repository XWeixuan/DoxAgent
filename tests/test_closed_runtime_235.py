import asyncio
from datetime import UTC, date, timedelta

import pytest

from doxagent.persistent_runtime_v2.coordinator import RuntimeCoordinator
from doxagent.persistent_runtime_v2.schema import RuntimeCaseStatus, W4Assessment
from doxagent.persistent_runtime_v2.selection import SelectionResult, WeekendSelection
from doxagent.persistent_runtime_v2.selection_clock import SelectionDeferred
from tests.test_lightweight_runtime import light_runtime
from tests.test_market_clock_235 import at
from tests.test_market_clock_235 import clock as market_clock
from tests.test_persistent_runtime_v2 import _source


def now(value):
    return at(value).astimezone(UTC)


def test_w4_is_parallel_but_w1_lease_is_ticker_serial(tmp_path):
    service, journal, timer = light_runtime(tmp_path)
    try:
        for identity in ("a", "b"):
            journal.put_task(identity, "MU", "CASE", {}, phase="W4")
        a, b = journal.claim("a"), journal.claim("b")
        assert a and b
        journal.advance_case(a, "W1")
        journal.advance_case(b, "W1")
        a = journal.claim("a")
        assert a and journal.claim("b") is None
        journal.finish(a)
        assert journal.claim("b")
    finally:
        service.close()


@pytest.mark.parametrize("decision", ["PASS", "DROP", "FAIL_OPEN"])
def test_closed_w4_precedes_w1_and_each_case_can_route_immediately(tmp_path, decision):
    service, journal, timer = light_runtime(tmp_path)
    try:
        timer[0] = now("2026-12-06T16:30")
        calls = []
        original = service._run_w1_hot

        def w4(case):
            calls.append("W4")
            if decision == "FAIL_OPEN":
                raise RuntimeError("provider unavailable")
            return W4Assessment(decision=decision, reason="filter")

        def w1(*args):
            calls.append("W1")
            return original(*args)

        service._run_w4_hot, service._run_w1_hot = w4, w1
        service.w4_enabled = True
        source = _source().model_copy(update={"message_bus_event_time": timer[0]})
        case = service.execute_message(source, mode="CLOSED", phase="W4")
        assert calls == ["W4"]
        if decision == "DROP":
            assert case.status == RuntimeCaseStatus.ADJUDICATED and case.w1_final is None
            service.process_pending_effects()
            assert service.repository.get_case(case.case_id).status == RuntimeCaseStatus.COMPLETED
            assert calls == ["W4"]
            with journal.transaction(write=False) as db:
                assert db.execute("SELECT count(*) FROM runtime_v2_archives WHERE case_id=?", (case.case_id,)).fetchone()[0] == 1
        else:
            case = service.execute_message(source, mode="CLOSED")
            assert calls == ["W4", "W1"]
            assert case.status == RuntimeCaseStatus.PENDING_W3
            assert any(
                e.effect_type.value == "route_to_w3"
                for e in service.repository.list_effects(case.case_id)
            )
    finally:
        service.close()


def closed_candidate(service, journal, timer):
    timer[0] = now("2026-12-06T17:54")
    cycle = market_clock().closed_cycle(timer[0])
    journal.set("closed_cycles", cycle.identity, dict(freeze=cycle.selection_at.isoformat()))
    source = _source().model_copy(update={"message_bus_event_time": timer[0]})
    service.execute_message(source, mode="CLOSED", closed_cycle_id=cycle.identity, phase="W4")
    service.execute_message(source, mode="CLOSED")
    service.process_pending_effects()
    service.process_pending_effects()
    return journal.values("candidates")[0], cycle


def test_selection_is_cycle_scoped_and_freeze_is_immutable(tmp_path):
    service, journal, timer = light_runtime(tmp_path)
    coordinator = RuntimeCoordinator(service, journal)
    try:
        candidate, cycle = closed_candidate(service, journal, timer)
        other = {**candidate, "candidate_id": "other", "closed_cycle_id": "prior-cycle"}
        journal.set("candidates", "other", other)
        timer[0] = now("2026-12-06T17:55")
        task = dict(
            id="s",
            ticker="MU",
            due_at=timer[0].isoformat(),
            inputs=dict(
                closed235=True,
                closed_cycle_id=cycle.identity,
                freeze_at=timer[0].isoformat(),
                day="2026-12-07",
            ),
        )
        coordinator._freeze_selection(task)
        frozen = journal.get("selection_snapshot", "s")
        assert frozen["candidate_ids"] == [candidate["candidate_id"]]
        late = {**candidate, "candidate_id": "late", "created_at": timer[0].isoformat()}
        journal.set("candidates", "late", late)
        coordinator._freeze_selection(task)
        assert journal.get("selection_snapshot", "s") == frozen
    finally:
        coordinator.close()
        service.close()


def test_selected_result_waits_for_open_and_releases_once_without_rejudging(tmp_path):
    service, journal, timer = light_runtime(tmp_path)
    try:
        candidate, cycle = closed_candidate(service, journal, timer)
        timer[0] = now("2026-12-06T17:55")
        journal.put_task(
            "s",
            "MU",
            "SELECTION",
            dict(
                closed235=True,
                freeze_at=timer[0].isoformat(),
                release_at=cycle.reopen.isoformat(),
                day="2026-12-07",
            ),
        )
        journal.set(
            "selection_snapshot",
            "s",
            dict(candidate_ids=[candidate["candidate_id"]], cutoff=timer[0].isoformat()),
        )
        calls = []

        async def judge(payload):
            calls.append(payload)
            return SelectionResult(
                selection_id="s", candidate_id=candidate["candidate_id"], reason="chosen"
            )

        handler = WeekendSelection(None, service, journal, judge=judge)
        task = journal.claim("s")
        with pytest.raises(SelectionDeferred):
            asyncio.run(handler(task))
        assert not journal.values("trade_intents")
        timer[0] = now("2026-12-06T18:00")
        asyncio.run(handler(task))
        asyncio.run(handler(task))
        intent = journal.values("trade_intents")[0]
        assert intent["status"] == "READY" and intent["market_trade_date"] == "2026-12-07"
        assert len(calls) == len(journal.values("trade_intents")) == 1
    finally:
        service.close()


def test_post_cutoff_w3_candidate_is_discarded_even_after_reopen(tmp_path):
    service, journal, timer = light_runtime(tmp_path)
    try:
        timer[0] = now("2026-12-06T17:54")
        cycle = market_clock().closed_cycle(timer[0])
        journal.set("closed_cycles", cycle.identity, dict(freeze=cycle.selection_at.isoformat()))
        source = _source().model_copy(update={"message_bus_event_time": timer[0]})
        service.execute_message(source, mode="CLOSED", closed_cycle_id=cycle.identity, phase="W4")
        service.execute_message(source, mode="CLOSED")
        timer[0] = now("2026-12-06T18:01")
        service.process_pending_effects()
        assert journal.values("candidates")[0]["status"] == "DISCARDED_CUTOFF"
        assert not journal.values("trade_intents")
    finally:
        service.close()


def test_weekend_maintenance_period_uses_insert_time_and_cutoff(tmp_path, monkeypatch):
    from doxagent.persistent_runtime_v2.normal_o2 import freeze_candidates
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate

    service, journal, timer = light_runtime(tmp_path)
    monkeypatch.setattr("doxagent.persistent_runtime_v2.repository.utc_now", journal.clock)
    try:
        timer[0] = now("2026-12-06T17:59")

        def add(i):
            return service.repository.allocate_provisional(
                ticker="MU",
                trading_date=date(2026, 12, 4),
                case_id="original",
                source_message_id="message",
                candidate_index=i,
                candidate=RuntimeFactCandidate(proposition=f"fact {i}", assertion_state="ACTUAL"),
                published_max_event_numeric_id=1,
            )

        before = add(0)
        assert before.maintenance_end == now("2026-12-06T18:00")
        timer[0] = now("2026-12-06T18:00")
        after = add(1)
        assert after.maintenance_period_id == now("2026-12-06T18:00").isoformat()
        journal.put_task(
            "m",
            "MU",
            "MAINTENANCE",
            dict(period235=True, period_start=before.maintenance_period_id, day="2026-12-04", cutoff=timer[0].isoformat()),
        )
        timer[0] += timedelta(minutes=3)  # O2 starts late; membership still closes at 18:00.
        task = journal.claim("m")
        items = freeze_candidates(
            service.repository, journal, task, {"artifacts": {"event_library": {}}}
        )
        assert [i["candidate_index"] for i in items] == [0]
        assert len(service.repository.pending_provisional("MU")) == 2
    finally:
        service.close()


@pytest.mark.parametrize("returned_at,expected", [("18:04:59", "READY"), ("18:05:00", None)])
def test_selection_model_result_has_absolute_cutoff(tmp_path, returned_at, expected):
    service, journal, timer = light_runtime(tmp_path)
    try:
        candidate, cycle = closed_candidate(service, journal, timer)
        timer[0] = now("2026-12-06T17:55")
        journal.put_task(
            "s",
            "MU",
            "SELECTION",
            dict(
                closed235=True,
                freeze_at=timer[0].isoformat(),
                release_at=cycle.reopen.isoformat(),
                day="2026-12-07",
            ),
        )
        journal.set(
            "selection_snapshot",
            "s",
            dict(candidate_ids=[candidate["candidate_id"]], cutoff=timer[0].isoformat()),
        )

        async def judge(payload):
            timer[0] = now("2026-12-06T" + returned_at)
            return SelectionResult(
                selection_id="s", candidate_id=candidate["candidate_id"], reason="chosen"
            )

        result = asyncio.run(
            WeekendSelection(None, service, journal, judge=judge)(journal.claim("s"))
        )
        intents = journal.values("trade_intents")
        assert (intents[0]["status"] if intents else None) == expected
        if expected is None:
            assert result["candidate_id"] is None and result["reason"] == "EXPIRED"
    finally:
        service.close()


def test_six_hour_release_and_maintenance_are_independent(tmp_path):
    from types import SimpleNamespace

    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.schedule235 import filter_stream, reconcile

    timer = [now("2026-12-04T19:59")]
    journal = RuntimeJournal(tmp_path / "clock.db", clock=lambda: timer[0])
    owner = SimpleNamespace(
        journal=journal, calendar=market_clock().calendar, uses_235=lambda ticker: True
    )
    owner._schedule = lambda identity, ticker, kind, inputs, due_at: journal.put_task(
        identity, ticker, kind, inputs, due_at=due_at
    )
    reconcile(owner, "MU", timer[0])
    timer[0] = now("2026-12-04T20:00")
    reconcile(owner, "MU", timer[0])
    assert [t["kind"] for t in journal.tasks(ticker="MU")].count("MAINTENANCE") == 1
    timer[0] = now("2026-12-05T02:00")
    reconcile(owner, "MU", timer[0])
    assert [t["kind"] for t in journal.tasks(ticker="MU")].count("MAINTENANCE") == 1
    old = SimpleNamespace(item=SimpleNamespace(published_at=now("2026-12-05T01:59")))
    new = SimpleNamespace(item=SimpleNamespace(published_at=now("2026-12-05T02:01")))
    assert filter_stream(owner, "MU", [old, new], timer[0]) == [old]
    timer[0] = now("2026-12-06T16:00")
    assert filter_stream(owner, "MU", [old, new], timer[0]) == [old, new]
    timer[0] = now("2026-12-06T18:00")
    reconcile(owner, "MU", timer[0])
    tasks = journal.tasks(ticker="MU")
    assert sum(t["kind"] == "MAINTENANCE" for t in tasks) == 2
    assert sum(t["kind"] == "SELECTION" for t in tasks) == 1
    assert not any(t["kind"] == "SWEEP" for t in tasks)


@pytest.mark.parametrize("unsupported", ["MU", "OTHER"])
def test_unsupported_early_main_or_hedge_discards_main_intent(tmp_path, unsupported):
    from doxagent.trade_execution.planning import TradingConfig
    from tests.test_trade_execution_shared_equity import setup_shared
    from tests.test_trade_groups_capital import open_trade

    timer, repo, revision, executor, broker = setup_shared(tmp_path)
    timer.value = now("2026-12-06T18:01")
    original = broker.contract

    def contract(ticker, exchange="SMART"):
        if exchange == "EARLY" and ticker == unsupported:
            raise ValueError("IBKR contract not available on EARLY")
        return {**original(ticker, exchange), "trading_hours": "20261206:1800-20261207:2000"}

    broker.contract = contract
    open_trade(
        repo, revision, "MU", "group", TradingConfig(hedge_enabled=True, margin_index_etf="OTHER")
    )
    asyncio.run(executor.step("group:entry"))
    assert not broker.sent and repo.require("jobs", "group:entry")["state"] == "DONE"
    assert repo.require('executions', 'group')['entry_reason'] == 'EARLY_ENTRY_UNAVAILABLE'
    timer.value = now('2026-12-06T21:00')
    asyncio.run(executor.step('group:entry'))
    assert not broker.sent


def test_legacy_w1_receipt_is_adopted_without_refreezing_or_new_case(tmp_path):
    from doxagent.persistent_runtime_v2.legacy235 import migrate

    service, journal, timer = light_runtime(tmp_path)
    coordinator = RuntimeCoordinator(service, journal)
    try:
        timer[0] = now("2026-12-06T16:30")
        source = _source().model_copy(update={"message_bus_event_time": timer[0]})
        case = service.execute_message(source, mode="CLOSED", phase="W1")
        pin, final = case.version_pin, case.w1_final
        case.frozen_inputs.pop("w1_context235_ready", None)
        service.repository.save_case(case)
        journal.put_task(
            "original",
            "MU",
            "CASE",
            dict(
                source=source.model_dump(mode="json"),
                admitted_at=timer[0].isoformat(),
                mode="CLOSED",
                sweep_id="old-sweep",
                closed_cycle_id="legacy",
                stream_offset=12,
            ),
        )
        migrate(coordinator, "MU", identity="original")
        task = journal.get_task("original")
        restored = service.repository.get_case(case.case_id)
        assert task["phase"] == "W4" and task["inputs"]["sweep_id"] is None
        assert task["inputs"]["legacy_sweep_id"] == "old-sweep"
        assert restored.version_pin == pin and restored.w1_final == final
        assert restored.frozen_inputs["w1_context235_ready"] is True
        assert len(service.repository.list_cases("MU")) == 1
    finally:
        coordinator.close()
        service.close()


@pytest.mark.parametrize(
    "coverage,complete", [("COMPLETE", True), ("UNKNOWN", False), ("PARTIAL", False)]
)
def test_legacy_light_sweep_finishes_only_coverage_without_wave_or_o2(tmp_path, coverage, complete):
    service, journal, timer = light_runtime(tmp_path)
    coordinator = RuntimeCoordinator(service, journal)
    try:
        journal.put_task("old-sweep", "MU", "SWEEP", {"cutoff": timer[0].isoformat()})
        journal.put_task("source", "MU", "SOURCE_SWEEP", {})
        journal.finish(journal.claim("source"), coverage=coverage, stream_highwater=999)
        journal.set("sweep_roster", "old-sweep", {"source_tasks": ["source"]})
        coordinator._sweep(journal.claim("old-sweep"))
        task = journal.get_task("old-sweep")
        assert task["status"] == "SUCCEEDED" and task["receipt"]["coverage_only"]
        assert task["receipt"]["coverage_complete"] is complete
        assert journal.get("sweep_members", "old-sweep") is None
        assert not journal.tasks(ticker="MU", kind="MAINTENANCE")
    finally:
        coordinator.close()
        service.close()


def test_early_has_no_wait_exemption_and_cannot_carry_into_smart(tmp_path):
    from doxagent.trade_execution.recovery import entry_queue_age, entry_queue_expired
    from doxagent.trade_execution.planning import TradingConfig
    from tests.test_trade_execution_shared_equity import setup_shared
    from tests.test_trade_groups_capital import open_trade

    timer, repo, revision, executor, broker = setup_shared(tmp_path)
    timer.value = now("2026-12-06T18:01")
    original = broker.contract

    def contract(ticker, exchange="SMART"):
        if ticker == "OTHER" and exchange == "EARLY":
            raise ValueError("EARLY unavailable")
        return {**original(ticker, exchange), "trading_hours": "20261206:1800-20261207:2000"}

    broker.contract = contract
    open_trade(
        repo, revision, "MU", "group", TradingConfig(hedge_enabled=True, margin_index_etf="OTHER")
    )
    with repo.transaction() as db:
        db.execute(
            "UPDATE te_executions SET payload=json_set(payload,'$.intent.time_semantics_version',3) WHERE id='group'"
        )
    timer.value += timedelta(seconds=5)  # Real intake lag remains charged.
    asyncio.run(executor.step("group:entry"))
    execution = repo.require("executions", "group")
    assert 'venue_wait_until' not in execution
    assert execution['entry_reason'] == 'EARLY_ENTRY_UNAVAILABLE'
    timer.value = now("2026-12-06T20:59")
    assert entry_queue_age(execution, timer()) == 178 * 60
    assert entry_queue_expired(execution, timer())
    old_exemption = {**execution, 'venue_wait_started_at': execution['created_at'],
                     'venue_wait_until': now('2026-12-06T21:00').isoformat()}
    assert entry_queue_age(old_exemption, timer()) == 178 * 60
    timer.value = now('2026-12-06T21:00')
    asyncio.run(executor.step('group:entry'))
    assert not broker.sent


def test_new_intent_banned_day_is_its_market_day_across_0200(tmp_path):
    from doxagent.trade_execution.configuration import banned_in
    from doxagent.trade_execution.groups import entry_block_reason

    service, journal, timer = light_runtime(tmp_path)
    try:
        timer[0] = now("2026-12-07T01:59")
        journal.set(
            "execution_config_active",
            "MU",
            dict(
                applied_revision="config", configuration={"banned_semantic_dates": ["2026-12-07"]}
            ),
        )
        with journal.transaction(write=False) as db:
            assert banned_in(db, "MU", timer[0]) is None  # Frozen legacy semantic contract.
            assert banned_in(db, "MU", timer[0], trade_day="2026-12-07")
        assert (
            entry_block_reason(
                {"intent": {"market_trade_date": "2026-12-07"}},
                {},
                timer[0],
                {"banned_semantic_dates": ["2026-12-07"]},
            )
            == "BANNED_TRADE_DAY"
        )
    finally:
        service.close()


def test_release_highwater_does_not_expand_during_same_six_hour_slot(tmp_path):
    from types import SimpleNamespace
    from doxagent.persistent_runtime_v2.schedule235 import filter_stream
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal

    journal = RuntimeJournal(tmp_path / "release.db")
    owner = SimpleNamespace(
        journal=journal, calendar=market_clock().calendar, uses_235=lambda ticker: True
    )
    old = SimpleNamespace(
        item=SimpleNamespace(stream_offset=10, published_at=now("2026-12-05T01:59"))
    )
    late = SimpleNamespace(
        item=SimpleNamespace(stream_offset=11, published_at=now("2026-12-05T01:59"))
    )
    assert filter_stream(owner, "MU", [old], now("2026-12-05T02:00"), head=10) == [old]
    assert filter_stream(owner, "MU", [late], now("2026-12-05T02:05"), head=11) == []
    assert journal.get("release235", "MU")["head"] == 10
    assert filter_stream(owner, "MU", [late], now("2026-12-05T08:00"), head=11) == [late]


def test_legal_historical_source_cannot_create_fresh_realtime_trade_after_reopen(tmp_path):
    from doxagent.message_bus_v2.admission import AdmissionContext

    service, journal, timer = light_runtime(tmp_path)
    coordinator = RuntimeCoordinator(service, journal)
    try:
        timer[0] = now("2026-12-07T02:00")
        source = _source().model_copy(
            update=dict(
                message_bus_event_time=timer[0],
                published_at=now("2026-12-06T19:00"),
                admission_context=AdmissionContext(
                    mode="CLOSED_SWEEP",
                    sweep_id="old-owner",
                    source_task_id="old-source",
                    window_start=now("2026-12-06T02:00"),
                    cutoff=timer[0],
                ),
            )
        )
        inputs = coordinator._case_task_inputs(source, 1, timer[0])
        assert inputs["mode"] == "REALTIME" and inputs["trade_expired"]
        case = service.execute_message(source, trade_expired=inputs["trade_expired"])
        assert case.trade_expired
        service.process_pending_effects()
        assert journal.values("trade_intents")[0]["status"] == "EXPIRED_SEMANTIC_DAY"
        assert not journal.values("candidates")
    finally:
        coordinator.close()
        service.close()


def test_real_case_pool_routes_first_w3_before_other_w4_and_serializes_w1(tmp_path):
    from threading import Event, Lock
    from time import monotonic, sleep

    service, journal, timer = light_runtime(tmp_path)
    coordinator = RuntimeCoordinator(service, journal, prepare_case_inputs=lambda inputs: inputs)
    gate, routed, lock = Event(), Event(), Lock()
    w4_active = w4_peak = w1_active = w1_peak = 0
    w1_seen = []
    original_w1, original_route = service._run_w1_hot, service._enqueue_route_effects

    def w4(case):
        nonlocal w4_active, w4_peak
        with lock:
            w4_active += 1
            w4_peak = max(w4_peak, w4_active)
        try:
            if case.source.source_message_id != 'cohort-0':
                assert gate.wait(15)
            return W4Assessment(decision='PASS', reason='cohort')
        finally:
            with lock:
                w4_active -= 1

    def w1(case, index):
        nonlocal w1_active, w1_peak
        with lock:
            w1_active += 1
            w1_peak = max(w1_peak, w1_active)
            w1_seen.append(case.source.source_message_id)
        try:
            sleep(.01)
            return original_w1(case, index)
        finally:
            with lock:
                w1_active -= 1

    def route(case, response):
        result = original_route(case, response)
        if case.source.source_message_id == 'cohort-0':
            routed.set()
        return result

    try:
        timer[0] = now('2026-12-06T16:30')
        service.w4_enabled = True
        service._run_w4_hot, service._run_w1_hot = w4, w1
        service._enqueue_route_effects = route
        ids = []
        for number in range(8):
            source = _source().model_copy(update=dict(
                source_message_id=f'cohort-{number}', published_at=timer[0],
                message_bus_event_time=timer[0]))
            ids.append(coordinator.accept(source))
        coordinator.dispatch_realtime('MU')
        assert routed.wait(12), [journal.get_task(i) for i in ids]
        assert not gate.is_set() and w1_seen == ['cohort-0']
        gate.set()
        until = monotonic() + 15
        while monotonic() < until:
            if all(journal.get_task(i)['status'] == 'SUCCEEDED' for i in ids):
                break
            sleep(.02)
        assert all(journal.get_task(i)['status'] == 'SUCCEEDED' for i in ids)
        assert 2 <= w4_peak <= 6 and w1_peak == 1
        assert len(w1_seen) == len(set(w1_seen)) == 8
    finally:
        gate.set()
        coordinator.close()
        service.close()
