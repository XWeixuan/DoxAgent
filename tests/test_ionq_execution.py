"""Offline V2 callback order, hard deadline and resident account regressions."""

import asyncio

import pytest

from tests.test_target_entry import fixture, start, step


def resident(b):
    b.connection_generation = 1
    sync = b.sync
    b.resident_account = b.account_stream_valid = b.healthy = True
    b.sync = lambda: dict(sync(), connection_generation=b.connection_generation)
    b.resident_snapshot = lambda: dict(
        {k: v for k, v in sync().items() if k not in ("at", "complete")},
        connection_generation=b.connection_generation,
    )


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    "scenario",
    [
        "early",
        "fill_first",
        "progress",
        "duplicate",
        "reverse",
        "too_large",
        "fractional",
        "external",
        "expiry",
        "series",
        "stale",
        "stop",
        "cut",
    ],
)
def test_basis_lead(fixture, side, scenario):
    clock, repo, _, executor, b = fixture
    start(fixture, side=side)
    resident(b)
    step(fixture)
    (a,) = b.sent
    b.mode = "stuck_cancel"
    ctx = executor.targets["v2:entry"]
    sign = 1 if side == "LONG" else -1

    def see(n):
        b.positions[9939] = str(50 + sign * n)

    def own(n):
        see(b.cumulative.get(a["id"], 0))
        b.fill(a, n)

    def advance(ms=0):
        clock.advance(ms / 1000)
        step(fixture)
        assert len(b.sent) == 1
        return (repo.require("attempts", a["id"]).get("cancel_intent") or {}).get("reason")

    invalid = "POSITION_BASIS_CHANGED"
    if scenario in ("reverse", "too_large", "fractional", "external"):
        see(dict(reverse=-1, too_large=a["quantity"] + 1, fractional=1.5, external=2)[scenario])
        ctx["external_execution"] = scenario == "external"
        assert advance() == invalid
        return
    if scenario == "fill_first":
        own(3)
        see(0)
        assert not advance()
        see(3)
        assert not advance(70)
        assert "basis_pending" not in ctx
        return
    if scenario == "stop":
        clock.advance(34.9)
    if scenario == "cut":
        b.fill(a, 1, 90 if side == "LONG" else 115)
        clock.advance(9.9)
    see(4)
    if scenario == "stop":
        clock.advance(0.101)
        assert advance() == "ENTRY_WINDOW_ENDED"
        return
    assert not advance()
    deadline = ctx["basis_pending"]
    if scenario in ("early", "series"):
        own(4)
        assert not advance(68)
        assert "basis_pending" not in ctx
        if scenario == "series":
            see(8)
            assert not advance(8)
            own(1)
            see(8)
            assert not advance(188)
            own(3)
            assert not advance(48)
            assert "basis_pending" not in ctx
        return
    if scenario == "cut":
        assert advance(101) == "PRICE_PROTECTION"
        return
    if scenario == "progress":
        own(2)
        see(6)
    assert not advance(180)
    assert not advance(119)
    assert ctx["basis_pending"] == deadline
    if scenario == "stale":
        b.resident_snapshot = lambda: None
    assert advance(1) == invalid


def test_maintenance_joins_completed_sync_not_explicit_recovery(fixture):
    _, _, _, executor, b = fixture
    resident(b)
    account = b.profile.expected_account_id
    calls = []
    sync = b.sync

    def counted():
        calls.append(1)
        return sync()

    b.sync = counted

    async def run():
        await asyncio.gather(
            executor._sync(b, account, force=True),
            executor._sync(b, account, force=True, maintenance=True),
        )
        assert len(calls) == 1
        await executor._sync(b, account, force=True)
        assert len(calls) == 2
        b.connection_generation += 1
        await executor._sync(b, account, force=True, maintenance=True)
        assert len(calls) == 3

    asyncio.run(run())


def test_reheat_after_writer_miss_and_reuse_validated_rules(monkeypatch):
    import threading
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from doxagent.trade_execution import worker
    from doxagent.trade_execution.ibkr_session import IbkrSession
    from doxagent.trade_execution.market_data import ReadOnlyQuotes

    now = datetime.now(UTC)
    c = dict(
        con_id=17, symbol="MU", exchange="SMART", valid_exchanges=["SMART"], market_rule_ids=["26"]
    )
    calls = []
    ready = threading.Event()
    ready.set()
    key = "MU", "SMART", now.date().isoformat()
    writer = SimpleNamespace(
        healthy=True,
        contracts={},
        rule_requests={},
        connect=lambda: None,
        profile=SimpleNamespace(environment="LIVE"),
    )
    writer.cached_terms = lambda *args: IbkrSession.cached_terms(writer, *args)

    def contract(*args):
        calls.append(args)
        if len(calls) == 1:
            raise TimeoutError()
        writer.contracts[key] = c
        return c

    def rules(contract):
        writer.rule_requests[26] = dict(event=ready, rows=[{"increment": ".01"}], error=None)

    writer.contract, writer.market_rules = contract, rules
    e = SimpleNamespace(
        repository=SimpleNamespace(
            profile=lambda _: SimpleNamespace(expected_account_id="DU_TEST")
        ),
        recovery=SimpleNamespace(state=lambda _: None),
        broker=lambda _: writer,
        journal=SimpleNamespace(
            clock=lambda: now, get=lambda *_: dict(status="CONNECTED", checked_at=now.isoformat())
        ),
        sessions=SimpleNamespace(
            market=SimpleNamespace(venue=lambda now: "SMART"), classify=lambda *_: "RTH"
        ),
        warm_tickers={"MU"},
    )
    monkeypatch.setattr(worker, "active_profile_revisions", lambda _: [1])
    reader = object.__new__(ReadOnlyQuotes)
    reader.executor, reader.resident, reader.warm_cursor = e, {"MU": c}, 0
    reader.session = SimpleNamespace(
        healthy=True,
        quote_snapshot=lambda _: {},
        quote_lock=threading.Lock(),
        quotes={(17, "SMART"): {}},
        subscriptions={(17, "SMART"): c},
        rejections={},
        quote_owners={(17, "SMART"): {"resident"}},
    )
    reader.contract = lambda *_: c
    for expected in (1, 2, 2):
        from doxagent.trade_execution.warmup import warm_terms
        candidate = reader.warm(e.warm_tickers, now)
        if expected == 1:
            with pytest.raises(TimeoutError):
                warm_terms(writer, candidate)
        else:
            assert warm_terms(writer, candidate)
        assert len(calls) == expected
    assert writer.cached_terms("MU", "SMART")[0] is c
    assert not writer.cached_terms("MU", "EARLY")
    ready.clear()
    assert not writer.cached_terms("MU", "SMART")
    assert reader.attach_resident(c, "trial")
    assert reader.session.quote_owners[17, "SMART"] == {"resident", "trial"}
    with reader.session.quote_lock:
        assert not reader.attach_resident(c, "busy")
    assert not reader.attach_resident(dict(c, symbol="OTHER"), "wrong")


def test_overlay_contract_closure():
    from scripts.ops.dynamic_ownership_release import MAPPER, WIRE, closure, verify_code
    from doxagent.api_v2 import dto

    assert set(closure([MAPPER])) == {MAPPER, *WIRE}
    assert closure(["unrelated"]) == ["unrelated"]
    with pytest.raises(ValueError):
        verify_code({MAPPER: "partial"})
    props = dto.SCHEMA["$defs"]["ExecutionSummary"]["properties"]
    assert {"main_finished_at", "finish_reason", "execution_version"} <= props.keys()


@pytest.mark.parametrize("stale", [False, True])
def test_hedge_reuses_covered_baseline_but_not_an_old_generation(tmp_path, stale):
    from tests.test_trade_execution_shared_equity import setup_shared

    data = setup_shared(tmp_path)
    clock, repo, _, ex, b = data
    start(data, config=dict(hedge_enabled=True, margin_index_etf="BE", hedge_ratio="0.5"))
    resident(b)
    b.mode = "fill"
    sink = b.sink

    def emit(kind, value):
        if kind == "order":
            value = dict(
                value,
                perm_id=1000 + value["order_id"],
                connection_generation=b.connection_generation,
                source="status",
            )
        sink(kind, value)

    b.sink = emit
    step(data)
    assert step(data)["state"] == "DONE"
    job = repo.require("jobs", "v2:hedge:entry")
    assert job["state"] == "READY"
    before = repo.require("executions", "v2")["commitments"]
    assert "MAIN" in before
    calls, sync = [], b.sync

    def counted():
        calls.append(1)
        return sync()

    b.sync = counted
    if stale:
        b.connection_generation += 1
    clock.advance(2)
    step(data, job["id"])
    assert step(data, job["id"])["state"] == "DONE"
    assert len(calls) == int(stale)
    assert len(b.estimates) == len(b.sent) == 2
    assert b.estimates[0][0] != b.estimates[1][0]
    assert repo.require("lots", "v2:hedge")["remaining_qty"] == 7


def test_funds_still_override_pending_position(fixture):
    _, repo, _, ex, b = fixture
    start(fixture)
    resident(b)
    step(fixture)
    (a,) = b.sent
    b.mode = "stuck_cancel"
    b.positions[9939] = "52"
    step(fixture)
    assert ex.targets["v2:entry"]["basis_pending"]
    source = b.resident_snapshot

    def depleted():
        val = source()
        for key in ("AvailableFunds", "LookAheadAvailableFunds"):
            val["account_values"][key]["value"] = "0"
        return val

    b.resident_snapshot = depleted
    step(fixture)
    assert repo.require("attempts", a["id"])["cancel_intent"]["reason"] == "CAPACITY"
    assert len(b.sent) == len(b.estimates) == 1
