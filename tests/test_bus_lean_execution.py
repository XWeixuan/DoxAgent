"""Business/commit failure boundaries for the approved lean execution backend."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
from doxagent.message_bus_v2.dispatch_store import DispatchStore, accept_target
from doxagent.message_bus_v2.live_repository import SCHEMA
from doxagent.message_bus_v2.schema import AcquisitionMode, utc_now


def plane(tmp_path, *, shared=False):
    source = SimpleNamespace(
        source_id="source",
        version=1,
        default_parameters={},
        acquisition_mode=AcquisitionMode.BY_DISTRIBUTION if shared else AcquisitionMode.BY_TICKER,
    )
    binding = SimpleNamespace(binding_id="A:source", ticker="A", version=1)
    store = AcquisitionStore(tmp_path / "acquisition.sqlite3", initialize=True)
    state = dict(
        checkpoint={"cursor": 1},
        bootstrap_complete=True,
        target_due_at=utc_now().isoformat(),
        schedule_interval_seconds=30,
    )
    store.save_unit(source, binding, "HEAD", state, "generation")
    return store, source, binding, state


def payload(*keys):
    return dict(
        generation="generation",
        input_keys=list(keys),
        targets=[],
        result={"messages": [{"external_id": key} for key in keys]},
    )


def test_atomic_page_commit_and_conservative_replay_after_storage_failure(tmp_path, monkeypatch):
    store, source, binding, state = plane(tmp_path)
    now = utc_now().isoformat()
    original = store._progress

    def fail(*_, **__):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "_progress", fail)
    with pytest.raises(sqlite3.OperationalError):
        store.capture_page(
            source,
            [binding],
            "HEAD",
            payload("one"),
            None,
            now,
            "run",
            [],
            checkpoint={"cursor": 2},
        )
    assert store.pending() == []
    assert store.states()[(binding.binding_id, "HEAD")]["state"]["checkpoint"] == {"cursor": 1}
    monkeypatch.setattr(store, "_progress", original)
    store.capture_page(
        source, [binding], "HEAD", payload("one"), None, now, "run", [], checkpoint={"cursor": 2}
    )
    capture = store.pending()[0]
    assert store.states()[(binding.binding_id, "HEAD")]["state"]["checkpoint"] == {"cursor": 2}
    store.acknowledge(capture["capture_id"])
    store.capture_page(
        source, [binding], "HEAD", payload("one"), None, now, "run", [], checkpoint={"cursor": 2}
    )
    assert store.pending() == []
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM input_seen").fetchone()[0] == 1
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN ('cycles','physical_cycles','captures')"
        ).fetchone()
    store.close()


def test_split_page_never_advances_past_uncommitted_last_block(tmp_path, monkeypatch):
    store, source, binding, _ = plane(tmp_path)
    now = utc_now().isoformat()
    store.capture_page(source, [binding], "HEAD", payload("first"), None, now, "run", [])
    original = store._progress
    monkeypatch.setattr(
        store, "_progress", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("crash"))
    )
    with pytest.raises(RuntimeError):
        store.capture_page(
            source,
            [binding],
            "HEAD",
            payload("last"),
            None,
            now,
            "run",
            [],
            checkpoint={"cursor": 9},
        )
    assert len(store.pending()) == 1
    assert store.states()[(binding.binding_id, "HEAD")]["state"]["checkpoint"]["cursor"] == 1
    monkeypatch.setattr(store, "_progress", original)
    store.capture_page(source, [binding], "HEAD", payload("first"), None, now, "run", [])
    store.capture_page(
        source, [binding], "HEAD", payload("last"), None, now, "run", [], checkpoint={"cursor": 9}
    )
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM capture_inbox").fetchone()[0] == 2
    assert store.states()[(binding.binding_id, "HEAD")]["state"]["checkpoint"]["cursor"] == 9
    store.close()


def test_unchanged_finish_has_no_critical_write_and_hour_flush_is_idempotent(tmp_path):
    store, source, binding, state = plane(tmp_path)
    now = utc_now()
    requests = [
        dict(
            role="listing",
            list_validated=True,
            proof_basis="TRANSPORT_SEND",
            response_received_at=now.isoformat(),
            status_code=304,
        )
    ]
    statements = []
    with store.connect(write=True) as db:
        db.set_trace_callback(statements.append)
    statements.clear()
    for index in range(4):
        store.finish(
            source,
            [binding],
            "HEAD",
            dict(state, last_latency_ms=10),
            "generation",
            run_id=str(index),
            due=now,
            dispatched=now,
            requests=requests,
            valid=True,
        )
    assert not any(s.startswith("BEGIN") for s in statements)
    store.flush()
    store.flush()
    with store.connect() as db:
        assert tuple(
            db.execute("SELECT seq,requests,refreshes FROM collector_hour").fetchone()
        ) == (4, 4, 4)
    store.close()


def dispatch_database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE collection_acceptances(capture_id TEXT PRIMARY KEY,accepted_at TEXT)")
    db.executescript(SCHEMA)
    # Runtime migration adds optional fields to the original thin work table.
    from doxagent.message_bus_v2.live_repository import LiveRepository

    LiveRepository.migrate(db)
    db.execute("INSERT INTO live_migrations VALUES('compact-targets-active','2026-12-07')")
    return db


def target(ticker, state="WAIT_BODY", **kwargs):
    return dict(
        article_key="article",
        ticker=ticker,
        source_id="source",
        binding_id=ticker + ":source",
        terms_revision=1,
        admission_json='{"mode":"REALTIME"}',
        bootstrap=0,
        state=state,
        due_at="2026-12-07T00:00:00+00:00",
        created_at="2026-12-07T00:00:00+00:00",
        **kwargs,
    )


def test_pending_roster_and_negative_batch_have_no_per_target_hot_rows():
    db = dispatch_database()
    targets = {str(i): target(str(i)) for i in range(92)}
    DispatchStore.save(db, "article", targets)
    assert db.execute("SELECT count(*) FROM live_deliveries").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM live_dispatch_batches").fetchone()[0] == 1
    restored = DispatchStore.article(db, "article")
    for row in restored.values():
        row["state"] = "IRRELEVANT"
    DispatchStore.save(db, "article", restored)
    assert db.execute("SELECT count(*) FROM live_dispatch_batches").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM live_negative_facts").fetchone()[0] == 1
    assert len(DispatchStore.article(db, "article")) == 92
    # A hot callback does not rewrite the settled cold dictionary.
    DispatchStore.hot(db, target("MODEL", "L2_DUE"))
    cold = tuple(db.execute("SELECT * FROM live_negative_facts").fetchone())
    for i in range(5):
        DispatchStore.hot(db, target("MODEL", "L2_DUE", last_error=str(i)))
    assert tuple(db.execute("SELECT * FROM live_negative_facts").fetchone()) == cold
    db.close()


@pytest.mark.parametrize(
    "state",
    [
        "IRRELEVANT",
        "NO_PUBLIC_BODY",
        "L2_DUE",
        "CANCELLED",
        "CONFIG_INCOMPLETE",
        "ADMISSION_REJECTED",
        "WAIT_BODY",
        "PUBLISHED",
    ],
)
@pytest.mark.parametrize(
    "enabled,direct,raw",
    [(False, False, None), (True, False, None), (True, True, None), (False, True, "published")],
)
def test_target_reducer_keeps_original_conflict_identity_and_takeover(state, enabled, direct, raw):
    old = target("A", state, raw_id=raw)
    incoming = target("A", "PENDING") | dict(
        source_id="new",
        binding_id="A:new",
        terms_revision=8,
        admission_json='{"new":true}',
        bootstrap=1,
        first_discovered_at="new-time",
        first_poll_due_at="new-due",
    )
    actual = accept_target(old, incoming, direct=direct, old_binding_enabled=enabled)
    takes_over = raw is None and (direct or not enabled)
    assert actual["binding_id"] == ("A:new" if takes_over else "A:source")
    assert actual["state"] == (
        "PENDING"
        if takes_over
        and state in {"L2_DUE", "CANCELLED", "CONFIG_INCOMPLETE", "ADMISSION_REJECTED"}
        else state
    )
    assert actual["admission_json"] == old["admission_json"]
    assert actual["bootstrap"] == old["bootstrap"]
    assert actual["created_at"] == old["created_at"]


def test_canonical_target_side_wins_independently_of_storage_location():
    db = dispatch_database()
    DispatchStore.save(db, "winner", {"A": target("A", "IRRELEVANT") | {"article_key": "winner"}})
    DispatchStore.save(
        db,
        "source",
        {
            "A": target("A", "PUBLISHED", raw_id="raw") | {"article_key": "source"},
            "B": target("B") | {"article_key": "source"},
        },
    )
    DispatchStore.merge(db, "source", "winner")
    result = DispatchStore.article(db, "winner")
    assert result["A"]["state"] == "IRRELEVANT" and result["A"]["raw_id"] is None
    assert result["B"]["state"] == "WAIT_BODY"
    assert DispatchStore.article(db, "source") == {}
    db.close()


async def test_budget_excludes_permit_wait_but_does_not_refresh_wall_deadline(monkeypatch):
    from doxagent.content_enrichment.budget import ExecutionBudget
    from doxagent.content_enrichment import budget as module

    clock = [0.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    value = ExecutionBudget(10000)
    clock[0] += 5
    with value.waiting():
        clock[0] += 120
    assert value.spent_ms == 15000
    value.charge(10)
    assert value.spent_ms == 25000 and value.remaining == 65


async def test_last_site_waiter_cancels_real_flight_but_one_departure_does_not():
    from doxagent.site_strategy.service import SiteStrategyService

    owner = object.__new__(SiteStrategyService)
    owner._flight_waiters = {}
    exited = asyncio.Event()

    async def actual():
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    flight = asyncio.create_task(actual())
    a = asyncio.create_task(owner._await_access(flight))
    b = asyncio.create_task(owner._await_access(flight))
    await asyncio.sleep(0)
    a.cancel()
    await asyncio.gather(a, return_exceptions=True)
    assert not flight.done()
    b.cancel()
    await asyncio.gather(b, return_exceptions=True)
    assert flight.done() and exited.is_set() and owner._flight_waiters == {}


def test_frozen_compact_preserves_metadata_and_releases_real_file_space(tmp_path):
    from doxagent.message_bus_v2.lean_maintenance import compact

    path = tmp_path / "bus.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE inputs(id INTEGER PRIMARY KEY AUTOINCREMENT,value TEXT)")
    db.executemany("INSERT INTO inputs(value) VALUES(?)", [("x" * 4000,) for _ in range(200)])
    db.execute("DELETE FROM inputs WHERE id<198")
    db.execute("CREATE TABLE views(id TEXT PRIMARY KEY,seq INTEGER,expires TEXT)")
    db.execute("INSERT INTO views VALUES('new-view',198,'original-expiry')")
    db.commit()
    db.close()
    result = compact(path, seconds=30, reserve_bytes=0, writers_stopped=True)
    assert result["stage"] == "COMPLETE" and result["after_bytes"] < result["before_bytes"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM views").fetchone() == ("new-view", 198, "original-expiry")
        assert (
            db.execute("SELECT seq FROM sqlite_sequence WHERE name='inputs'").fetchone()[0] == 200
        )
        assert [r[0] for r in db.execute("SELECT id FROM inputs")] == [198, 199, 200]


def test_cold_decision_cannot_overwrite_a_later_hot_update_in_the_same_article_batch(tmp_path):
    from contextlib import contextmanager
    from doxagent.message_bus_v2.live_repository import LiveRepository

    db = dispatch_database()
    db.execute(
        "CREATE TABLE ticker_monitoring_terms(ticker TEXT PRIMARY KEY,current_revision INTEGER)"
    )
    db.execute(
        "INSERT INTO live_articles(article_key,source_id,url,material_hint,first_seen_at,input_ref,state,due_at,work_kind,result_ref,revision) "
        "VALUES('article','source','https://example.test/a','hint','2026-12-07','','READY','2026-12-07','new_article','ref',1)"
    )
    cold = target("A", "PENDING")
    hot = target("B", "PENDING", claim_token="owner")
    DispatchStore.save(db, "article", {"A": cold, "B": hot})

    @contextmanager
    def scope():
        yield db

    live = LiveRepository(SimpleNamespace(path=tmp_path / "bus.db", transaction=scope))
    rows = [dict(r, revision=1, result_ref="ref", body_digest="digest") for r in (cold, hot)]
    assert live.decisions([(rows[0], "IRRELEVANT", {}), (rows[1], "L2_DUE", {})]) == [True, True]
    logical = DispatchStore.article(db, "article")
    assert logical["A"]["state"] == "IRRELEVANT" and logical["B"]["state"] == "L2_DUE"
    db.close()


def test_seen_input_does_not_suppress_an_added_legal_target(tmp_path):
    store, source, binding, _ = plane(tmp_path, shared=True)
    now = utc_now().isoformat()
    store.capture_page(
        source, [binding], "HEAD", payload("same-article-scope-A"), None, now, "first", []
    )
    first = store.pending()[0]
    store.acknowledge(first["capture_id"])
    second = SimpleNamespace(binding_id="B:source", ticker="B", version=1)
    states = store.states()
    states[(second.binding_id, "HEAD")] = dict(
        states[(binding.binding_id, "HEAD")],
        state=dict(states[(binding.binding_id, "HEAD")]["state"], bootstrap_complete=False),
    )
    store.configure_work(
        source,
        [binding, second],
        "HEAD",
        "generation",
        states,
        physical_key=(source.source_id, "HEAD"),
    )
    # Collector's existing exact key includes target scope, not only article.
    page = payload("same-article-scope-A-B")
    page["targets"] = [{"ticker": "A"}, {"ticker": "B"}]
    store.capture_page(source, [binding, second], "HEAD", page, None, now, "new-target", [])
    assert len(store.pending()) == 1
    assert json.loads(store.pending()[0]["payload"])["targets"] == page["targets"]
    store.close()
