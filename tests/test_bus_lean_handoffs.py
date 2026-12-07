"""Migration and physical-owner fault tests; no production side effects."""

import asyncio
import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock
from contextlib import closing

import pytest

from doxagent.message_bus_v2.schema import AcquisitionMode, utc_now


def old_plane(tmp_path):
    from doxagent.message_bus_v2.collection_plane.store import LegacyAcquisitionStore

    source = SimpleNamespace(
        source_id="shared",
        version=1,
        default_parameters={},
        acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
    )
    store = LegacyAcquisitionStore(tmp_path / "acquisition.sqlite3", initialize=True)
    now = utc_now().isoformat()
    with store.connect(write=True) as db:
        db.execute("INSERT INTO meta VALUES('schema','{\"version\":2}')")
        db.execute(
            "INSERT INTO physical_checkpoints VALUES(?,?)",
            ("shared:HEAD:g", '{"cursor":"opaque","tail_pending":true}'),
        )
        for ticker in ("A", "B"):
            state = json.dumps(
                dict(
                    checkpoint_ref="shared:HEAD:g",
                    bootstrap_complete=ticker == "A",
                    association_roster=["A"],
                    target_due_at=now,
                    schedule_interval_seconds=30,
                )
            )
            db.execute(
                "INSERT INTO units VALUES(?,?,?,?,?,?,?,?,?)",
                (ticker + ":shared", "HEAD", "shared", ticker, 1, "g", state, "old-block", "{}"),
            )
        db.execute("INSERT INTO first_seen VALUES('original',?)", (now,))
        db.execute("INSERT INTO inputs VALUES('exact-input',?)", (now,))
        db.execute(
            "INSERT INTO cycles(run_id,due_at,data_json) VALUES('run:A:shared',?,'{}')", (now,)
        )
        for key, status in [("pending", "PENDING"), ("already-acked", "ACCEPTED")]:
            db.execute(
                "INSERT INTO captures VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    key,
                    "run",
                    "A:shared",
                    "shared",
                    "A",
                    "HEAD",
                    now,
                    now,
                    now,
                    1,
                    1,
                    '[{"binding_id":"A:shared","ticker":"A"}]',
                    status,
                    '{"result":{"messages":[{"external_id":"m"}]}}',
                    None,
                    (utc_now() + timedelta(minutes=5)).isoformat(),
                    None,
                ),
            )
    return store, source, now


def test_collector_migration_keeps_shared_cursor_member_bootstrap_and_all_unacked(tmp_path):
    from doxagent.message_bus_v2.collection_plane.lean_migration import migrate
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore

    old, source, now = old_plane(tmp_path)
    with pytest.raises(RuntimeError, match="explicit lean migration"):
        AcquisitionStore(old.path)
    report = migrate(old.path, {"shared": source}, writers_stopped=True)
    assert report["physical_work"] == 1 and report["pending"] == 1
    new = AcquisitionStore(old.path)
    states = new.states()
    assert states[("A:shared", "HEAD")]["state"]["checkpoint"]["cursor"] == "opaque"
    assert states[("A:shared", "HEAD")]["state"]["bootstrap_complete"]
    assert not states[("B:shared", "HEAD")]["state"]["bootstrap_complete"]
    assert not new.pending()  # Not-before is preserved, not reset by activation.
    with new.connect() as db:
        row = db.execute("SELECT * FROM capture_inbox").fetchone()
        assert row["capture_id"] == "pending" and row["poll_due_at"] == now
        assert json.loads(row["targets_json"])[0]["ticker"] == "A"
        assert db.execute("SELECT observed_at FROM first_seen").fetchone()[0] == now
        assert db.execute("SELECT input_key FROM input_seen").fetchone()[0] == "exact-input"
    assert migrate(old.path, {"shared": source}, writers_stopped=True)["already_activated"]
    from doxagent.message_bus_v2.collection_plane.lean_migration import check

    with new.connect(write=True) as db:
        db.execute("DROP TABLE units")  # Old proof retirement must not break status checks.
    assert check(old.path, {})["already_activated"]
    new.close()
    new.close()


def test_retired_shared_members_keep_individual_recovery_seeds(tmp_path):
    from doxagent.message_bus_v2.collection_plane.lean_migration import migrate
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore

    old, source, _ = old_plane(tmp_path)
    with old.connect(write=True) as db:
        db.execute("UPDATE units SET required=-1")
        db.execute("INSERT INTO physical_checkpoints VALUES('other', '{\"cursor\":\"other\"}')")
        db.execute("UPDATE units SET generation='retired-other',state=json_set(state,'$.checkpoint_ref','other') WHERE ticker='B'")
    assert migrate(old.path, {'shared': source}, writers_stopped=True)['physical_work'] == 2
    new = AcquisitionStore(old.path)
    states = new.states()
    assert states[('A:shared', 'HEAD')]['state']['checkpoint']['cursor'] == 'opaque'
    assert states[('B:shared', 'HEAD')]['state']['checkpoint']['cursor'] == 'other'
    assert all(row['required'] == -1 for row in states.values())
    new.close()


def test_acquisition_compact_copies_all_live_facts_and_exits_raw_proof(tmp_path, monkeypatch):
    from doxagent.message_bus_v2.collection_plane.lean_migration import migrate
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
    from doxagent.message_bus_v2 import lean_maintenance as maintenance

    old, source, _ = old_plane(tmp_path)
    migrate(old.path, {'shared': source}, writers_stopped=True)
    with closing(sqlite3.connect(old.path)) as db, db:
        db.execute("INSERT INTO first_seen(rowid,identity,observed_at) VALUES(-5,'negative-rowid','original-clock')")
    original = maintenance._copy_acquisition_live
    monkeypatch.setattr(maintenance, '_copy_acquisition_live', lambda *args: (_ for _ in ()).throw(TimeoutError('interrupted copy')))
    with pytest.raises(TimeoutError, match='interrupted copy'):
        maintenance.compact(old.path, seconds=30, reserve_bytes=0, writers_stopped=True)
    with closing(sqlite3.connect(old.path)) as db:
        assert db.execute('SELECT 1 FROM units LIMIT 1').fetchone()
    monkeypatch.setattr(maintenance, '_copy_acquisition_live', original)
    result = maintenance.compact(old.path, seconds=30, reserve_bytes=0, writers_stopped=True)
    assert result['copy_policy'] == 'FROZEN_SCHEMA3_LIVE_TABLES'
    with closing(sqlite3.connect(old.path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='cycles'").fetchone()
        assert db.execute("SELECT rowid,observed_at FROM first_seen WHERE identity='negative-rowid'").fetchone() == (-5, 'original-clock')
        assert db.execute('SELECT capture_id FROM capture_inbox').fetchone()[0] == 'pending'
        assert db.execute('SELECT input_key FROM input_seen').fetchone()[0] == 'exact-input'
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    current = AcquisitionStore(old.path)
    assert len(current.states()) == 2
    current.close()


@pytest.mark.parametrize('journal', ['wal', 'delete'])
def test_compact_preserves_persistent_journal_mode(tmp_path, journal):
    from doxagent.message_bus_v2.lean_maintenance import compact
    path = tmp_path / 'journal.sqlite3'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA journal_mode='+journal)
        db.execute('CREATE TABLE actual(k TEXT PRIMARY KEY)')
        db.execute("INSERT INTO actual VALUES('retained')")
    compact(path, seconds=10, reserve_bytes=0, writers_stopped=True)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == journal
        assert db.execute('SELECT k FROM actual').fetchone()[0] == 'retained'


def test_missing_shared_checkpoint_never_silently_resets_cursor(tmp_path):
    from doxagent.message_bus_v2.collection_plane.lean_migration import migrate

    old, source, _ = old_plane(tmp_path)
    with old.connect(write=True) as db:
        db.execute("DELETE FROM physical_checkpoints")
    with pytest.raises(ValueError, match="Missing referenced checkpoint"):
        migrate(old.path, {"shared": source}, writers_stopped=True)
    with old.connect() as db:
        assert not db.execute("SELECT 1 FROM meta WHERE key='lean_writer_activated'").fetchone()


@pytest.mark.parametrize("cut", ["PREPARED", "OLD_MOVED", "INSTALLED"])
def test_compaction_recovers_each_durable_rename_boundary(tmp_path, monkeypatch, cut):
    from doxagent.message_bus_v2 import lean_maintenance as tool
    from doxagent.sqlite_handoff import assert_ready

    path = tmp_path / "bus.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,value TEXT)")
        db.executemany("INSERT INTO messages(value) VALUES(?)", [("a",), ("b",), ("c",)])
        db.execute("DELETE FROM messages WHERE id=2")
    receipt = tool._receipt

    def crash(file, state):
        receipt(file, state)
        if state["stage"] == cut:
            raise KeyboardInterrupt("simulated process exit")

    monkeypatch.setattr(tool, "_receipt", crash)
    with pytest.raises(KeyboardInterrupt):
        tool.compact(path, seconds=10, reserve_bytes=0, writers_stopped=True)
    with pytest.raises(RuntimeError):
        assert_ready(path)
    monkeypatch.setattr(tool, "_receipt", receipt)
    report = tool.recover(path, writers_stopped=True)
    assert report["stage"] in {"ABORTED", "COMPLETE"}
    assert_ready(path)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT * FROM messages").fetchall() == [(1, "a"), (3, "c")]
        assert (
            db.execute("SELECT seq FROM sqlite_sequence WHERE name='messages'").fetchone()[0] == 3
        )


def test_temporary_candidates_use_real_recovery_identity_schema(tmp_path):
    from doxagent.site_strategy.repository import SiteStrategyRepository
    from doxagent.site_strategy.governance_repository import GovernanceRepository
    from doxagent.site_strategy.governance_models import OwnedBrowserTarget
    from doxagent.site_strategy.target_expiry import candidates

    repo = SiteStrategyRepository(tmp_path / 'site.sqlite3')
    store = GovernanceRepository(repo)
    assert candidates(store) == []  # Prepare all owner-kind predicates on real DDL.
    target = OwnedBrowserTarget(identity_id='identity', browser_instance_id='instance',
        worker_epoch=1, owner_kind='RECOVERY', owner_ref='recovery', state='LIVE')
    with repo.transaction() as db:
        store._write_target(db, target)
        db.execute('INSERT INTO browser_recoveries VALUES(?,?,?,?,?,?,?)',
            ('identity','scope','BACKOFF',None,1,json.dumps({'recovery_id':'recovery'}),utc_now().isoformat()))
    assert candidates(store) == []
    with repo.transaction() as db:
        db.execute("UPDATE browser_recoveries SET data_json=?", (json.dumps({'recovery_id':'replacement'}),))
    assert [t.allocation_id for t in candidates(store)] == [target.allocation_id]
    repo.close()


def test_temporary_deadline_uses_original_scene_and_never_slides():
    from doxagent.site_strategy.target_expiry import scene_deadline

    opened = utc_now() - timedelta(days=2)
    original = opened.isoformat()
    assert scene_deadline(
        {"created_at": utc_now().isoformat()}, {"opened_at": original}
    ) == opened + timedelta(hours=24)
    assert (
        scene_deadline({"temporary_deadline_at": original}, {"opened_at": utc_now().isoformat()})
        == opened
    )
    assert scene_deadline({}).year == 1970


async def test_expired_scene_forces_exact_mixed_instance_and_immediately_restores(monkeypatch):
    from doxagent.site_strategy import target_expiry as module
    from doxagent.site_strategy.schema import BrowserRuntimeKind

    target = SimpleNamespace(
        allocation_id="old-page",
        owner_ref="scene",
        identity_id="identity",
        browser_instance_id="old-instance",
        target_id="native-page",
    )
    identity = SimpleNamespace(
        identity_id="identity",
        runtime_kind=BrowserRuntimeKind.MANAGED_PLAYWRIGHT,
        egress_id="route",
    )
    facade = SimpleNamespace(stop_identity=AsyncMock(return_value=True), restore_normal=AsyncMock())
    runtime = SimpleNamespace(
        workers=SimpleNamespace(command=AsyncMock(side_effect=TimeoutError)),
        browser_runtimes=facade,
    )
    repo = SimpleNamespace(get_identity=lambda _: identity, get_egress=lambda _: "same-egress")
    service = SimpleNamespace(runtime=runtime, repository=repo)
    monkeypatch.setattr(module, "GovernanceRepository", lambda _: None)
    monkeypatch.setattr(module, "candidates", lambda _: [target])

    async def registry(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(module, "registry_io", registry)
    finish = AsyncMock()
    monkeypatch.setattr(module, "_finish_scene", finish)
    assert await module.expire_targets(service) == 1
    facade.stop_identity.assert_awaited_once_with(
        identity, reason="temporary_scene_cleanup", expected_instance_id="old-instance", force=True
    )
    facade.restore_normal.assert_awaited_once_with(identity)
    finish.assert_awaited_once()


async def test_close_ack_without_native_absence_is_not_success(monkeypatch):
    from doxagent.site_strategy.targets import close_native_target

    class CDP:
        async def send(self, method, params=None):
            return (
                {"success": True}
                if method == "Target.closeTarget"
                else {"targetInfos": [{"targetId": "owned"}]}
            )

    async def no_sleep(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    with pytest.raises(RuntimeError, match="cleanup_pending"):
        await close_native_target(CDP(), "owned")


async def test_body_timeout_cancels_actual_execution_and_publishes_available_summary(tmp_path):
    from tests.test_content_enrichment_hub import _setup, _message
    from doxagent.content_enrichment.service import ContentEnrichmentHub

    repo, bus, source, binding = _setup(tmp_path)
    job, _ = bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(99, summary="Available material"),
        bootstrap=False,
        poll_run_id="test",
    )
    job = repo.claim_enrichment_jobs(limit=1, now=utc_now())[0]
    ended = asyncio.Event()
    started = asyncio.Event()

    class Extractor:
        async def extract(self, record):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

    hub = ContentEnrichmentHub(repo, bus, extractor=Extractor())
    # Keep the same production budget math; exercise a task with 20ms remaining.
    task_at = utc_now() - timedelta(seconds=179.98)
    job = job.model_copy(update={"first_task_at": task_at})
    await asyncio.wait_for(hub._process_guarded(job, utc_now()), 3)
    assert ended.is_set() or not started.is_set()
    assert not hub._stranded
    assert repo.list_enrichment_jobs() == []
    assert repo.list_raw(ticker="MU")[0].body == "Available material"
    await hub.close()


def test_crash_budget_only_charges_a_proven_execution_phase():
    from doxagent.content_enrichment.budget import ExecutionBudget, recovery_spent

    budget = ExecutionBudget(1000)
    assert budget.stage_checkpoint is None
    assert recovery_spent(1000, None) == 1000
    with budget.executing(8, "http"):
        assert recovery_spent(1000, budget.stage_checkpoint) == 9000
    assert budget.stage_checkpoint is None


def test_read_negative_retirement_keeps_pinned_preimage_and_formal_head(tmp_path):
    from doxagent.v2_read.repository import ReadStore
    from doxagent.message_bus_v2.lean_maintenance import retire_read_negatives

    store = ReadStore(tmp_path / "read.db")
    store.migrate()
    store.ingest(
        "bus",
        "old",
        [
            dict(
                kind="native:live_deliveries",
                ticker="A",
                id="negative",
                data={"initial_decision": "IRRELEVANT"},
            ),
            dict(
                kind="native:live_deliveries",
                ticker="A",
                id="positive",
                data={"standard_id": "message"},
            ),
        ],
    )
    with store.connect(write=True) as db:
        db.execute("INSERT INTO views VALUES('pin','owner',1,'scope','{}','2999-01-01T00:00:00Z')")
    assert retire_read_negatives(store, projector_stopped=True)["closed_heads"] == 1
    assert store.get("native:live_deliveries", "A", "negative") is None
    assert store.get("native:live_deliveries", "A", "positive")["standard_id"] == "message"
    with store.connect() as db:
        from doxagent.v2_read.serving_schema import history_relation

        table = history_relation(db)
        assert (
            db.execute("SELECT count(*) FROM " + table + " WHERE id='negative'").fetchone()[0] == 1
        )
        assert db.execute("SELECT seq FROM views").fetchone()[0] == 1


async def test_current_direct_ingress_uses_one_shared_core_and_does_not_reopen_history(tmp_path):
    from tests.test_content_enrichment_hub import _setup,_message,_GovernedExtractor
    from doxagent.message_bus_v2.live import LiveQueue,LiveDeliveryWorker
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    repo,bus,source,binding=_setup(tmp_path)
    bus.live_queue=LiveQueue(bus)
    message=_message(7788)
    job,created=bus.enqueue_enrichment(source=source,binding=binding,message=message,bootstrap=False,poll_run_id='manual')
    assert created and job.job_id.startswith('live:')
    hub=ContentEnrichmentHub(repo,bus,extractor=_GovernedExtractor())
    assert await hub.run_once()==1
    assert await LiveDeliveryWorker(bus).run_available()==1
    bus.enqueue_enrichment(source=source,binding=binding,message=message,bootstrap=False,poll_run_id='manual-again')
    assert await hub.run_once()==0
    assert repo.latest_stream_offset('MU')==1
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM content_enrichment_jobs').fetchone()[0]==0
    await hub.close()


def test_legacy_body_handoff_requires_verified_task_clock_and_keeps_future_due(tmp_path):
    from tests.test_content_enrichment_hub import _setup,_message
    from doxagent.message_bus_v2.lean_migration import migrate_body
    repo,bus,source,binding=_setup(tmp_path)
    job,_=bus.enqueue_enrichment(source=source,binding=binding,message=_message(4567),bootstrap=False,poll_run_id='legacy')
    now=utc_now();due=(now+timedelta(minutes=5)).isoformat()
    with repo.transaction() as db:
        db.execute("UPDATE content_enrichment_jobs SET not_before=?,data_json=json_remove(json_set(data_json,'$.not_before',?),'$.first_task_at') WHERE job_id=?",(due,due,job.job_id))
    with pytest.raises(ValueError,match='verified first-task clock'):
        migrate_body(repo,writers_stopped=True)
    report=migrate_body(repo,writers_stopped=True,t0_overrides={job.job_id:now.isoformat()})
    assert report['legacy_normal_tasks']==1
    row=repo.list_enrichment_jobs()[0]
    assert row.not_before.isoformat()==due
    assert row.first_task_at==now and row.deadline_at==now+timedelta(seconds=180)


async def test_success_spool_survives_expired_download_budget_during_handoff(tmp_path):
    from tests.test_content_enrichment_hub import _setup,_message
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.message_bus_v2.lean_migration import migrate_body
    repo,bus,source,binding=_setup(tmp_path);bus.live_queue=LiveQueue(bus)
    live=bus.live_queue.repository
    rows=live.prepare_input(source,[(binding.binding_id,binding.ticker,0)],[_message(2233)],observed_at=utc_now().isoformat(),unit='HEAD')
    live.accept(rows);job=(await bus.live_queue.claim(1))[0]
    full=job.message.model_copy(update={'body':'Durable successful article. '*50,'metadata':{'media_enrichment':{'outcome':'FULL','succeeded':True},'v2_body_completion':{'network_attempted':True}}})
    packet=live.prepare_result(job,full,outcome=None)
    with repo.transaction() as db:
        db.execute("UPDATE live_articles SET state='COMMIT_DUE',first_task_at=? WHERE article_key=?",((utc_now()-timedelta(minutes=10)).isoformat(),job.article_id))
    result=migrate_body(repo,writers_stopped=True)
    assert result['successful_spools']==1
    assert live.get(job.article_id)['outcome']=='FULL'
    assert not Path(packet['spool_path']).exists()
    await bus.storage.close()


async def test_settled_article_does_not_reopen_from_an_older_failed_spool(tmp_path):
    from tests.test_content_enrichment_hub import _setup, _message
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.message_bus_v2.lean_migration import migrate_body

    repo, bus, source, binding = _setup(tmp_path)
    bus.live_queue = LiveQueue(bus)
    live = bus.live_queue.repository
    live.accept(live.prepare_input(source, [(binding.binding_id,binding.ticker,0)],
        [_message(2234)], observed_at=utc_now().isoformat(), unit='HEAD'))
    job = (await bus.live_queue.claim(1))[0]
    packet = live.prepare_result(job, job.message, outcome=None)
    with repo.transaction() as db:
        db.execute("UPDATE live_articles SET state='READY',claim_token=NULL,last_result_id='later-authoritative',outcome='FULL' WHERE article_key=?", (job.article_id,))
    report = migrate_body(repo, writers_stopped=True)
    current = live.get(job.article_id)
    assert report['retired_spools'] == 1 and report['successful_spools'] == 0
    assert current['last_result_id'] == 'later-authoritative' and current['outcome'] == 'FULL'
    assert not Path(packet['spool_path']).exists()
    await bus.storage.close()


async def test_schema2_capture_bridge_can_ship_before_collector_backend(tmp_path):
    from tests.test_content_enrichment_hub import _setup,_message
    from doxagent.message_bus_v2.collection_plane.store import LegacyAcquisitionStore
    from doxagent.message_bus_v2.collection_plane.bridge import CaptureBridge
    repo,bus,source,binding=_setup(tmp_path)
    old=LegacyAcquisitionStore(tmp_path/'acquisition.sqlite3',initialize=True)
    now=utc_now().isoformat()
    payload={'source_id':source.source_id,'generation':'old','targets':[{'binding_id':binding.binding_id,'ticker':binding.ticker,'terms_revision':0}],
        'result':{'messages':[_message(4455).model_dump(mode='json')]},'bootstrap':False,'admission':{'observed_at':now}}
    old.capture_page(source,[binding],'HEAD',payload,'input',now,'run',[])
    bridge=CaptureBridge(bus)
    assert isinstance(bridge.store,LegacyAcquisitionStore)
    assert await bridge.once()==1
    assert await bridge.once()==0
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM live_articles').fetchone()[0]==1
    await bridge.close();old.close();await bus.storage.close();repo.close()


def test_staged_collector_handoff_blocks_consumption_until_abort(tmp_path):
    from doxagent.message_bus_v2.collection_plane.store import consumer_store
    from doxagent.message_bus_v2.collection_plane.lean_migration import abort_handoff
    old,_,_=old_plane(tmp_path)
    with old.connect(write=True) as db:
        db.execute("INSERT INTO meta VALUES('lean_pending_copy','{\"rowid\":0}')")
    with pytest.raises(RuntimeError,match='handoff is staged'):
        consumer_store(old.path)
    assert abort_handoff(old.path,writers_stopped=True)['legacy_authority_retained']
    store=consumer_store(old.path);store.close();old.close()


def test_existing_bus_compact_activation_is_explicit_and_does_not_emit_negative_cdc(tmp_path):
    from tests.test_content_enrichment_hub import _setup,_message
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.message_bus_v2.lean_migration import compact_targets
    from doxagent.v2_read.outbox import SourceOutbox
    repo,bus,source,binding=_setup(tmp_path);bus.live_queue=LiveQueue(bus)
    with repo.transaction() as db:db.execute("DELETE FROM live_migrations WHERE name='compact-targets-active'")
    live=bus.live_queue.repository;live.install()
    live.accept(live.prepare_input(source,[(binding.binding_id,binding.ticker,0)],[_message(6677)],observed_at=utc_now().isoformat(),unit='HEAD'))
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM live_deliveries').fetchone()[0]==1
    with pytest.raises(ValueError,match='direct SQL writers'):
        compact_targets(repo)
    outbox=SourceOutbox(repo.path,'bus');outbox.migrate();before=outbox.head()
    assert compact_targets(repo,writers_stopped=True)['compacted_targets']==1
    assert outbox.head()==before
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM live_deliveries').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM live_dispatch_batches').fetchone()[0]==1
    assert compact_targets(repo)['done']
    repo.close()


def test_compatibility_cli_installs_revision_and_reports_actual_backend(tmp_path, monkeypatch, capsys):
    from tests.test_content_enrichment_hub import _setup
    from doxagent.message_bus_v2 import lean_migration

    repo, _, _, _ = _setup(tmp_path)
    with repo.transaction() as db:
        db.execute('DROP TABLE bus_configuration')
    monkeypatch.setattr('sys.argv', ['lean_migration', 'install-compat', str(repo.path)])
    lean_migration.main()
    assert json.loads(capsys.readouterr().out)['compact_backend_activated'] is True
    with repo._connect() as db:
        assert db.execute('SELECT revision FROM bus_configuration WHERE id=1').fetchone()
    repo.close()


def test_target_migration_keyset_advances_past_retained_hot_rows(tmp_path):
    from tests.test_content_enrichment_hub import _setup, _message
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.message_bus_v2.lean_migration import compact_targets

    repo, bus, source, binding = _setup(tmp_path)
    live = LiveQueue(bus).repository
    with repo.transaction() as db:
        db.execute("DELETE FROM live_migrations WHERE name='compact-targets-active'")
    for index in [6678, 6679]:
        live.accept(live.prepare_input(source, [(binding.binding_id,binding.ticker,0)],
            [_message(index)], observed_at=utc_now().isoformat(), unit='HEAD'))
    with repo.transaction() as db:
        db.execute("UPDATE live_deliveries SET claim_token='still-owned',state='RUNNING'")
    first = compact_targets(repo, limit=1, writers_stopped=True)
    second = compact_targets(repo, limit=1)
    assert second['cursor'] > first['cursor']
    assert compact_targets(repo, limit=1)['done']
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM live_deliveries').fetchone()[0] == 2
    repo.close()


async def test_read_executor_handles_are_explicitly_closed_after_owner_stops(tmp_path):
    from tests.test_content_enrichment_hub import _setup
    repo,bus,_,_=_setup(tmp_path)
    for _ in range(3):
        await bus.storage.read(repo.bus_read_only,repo.list_sources)
    handles=list(repo._bus_reader_handles)
    assert 1<=len(handles)<=2
    await bus.storage.close();repo.close();repo.close()
    for connection in handles:
        with pytest.raises(sqlite3.ProgrammingError,match='closed'):
            connection.execute('SELECT 1')
