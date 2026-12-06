import json
from datetime import datetime, timedelta, timezone


def test_hourly_archive_preserves_counts_without_fabricating_percentiles():
    from doxagent.message_bus_v2.cadence import cadence
    from doxagent.message_bus_v2.collection_plane.observability import _include_archives
    start=datetime(2026,10,20,tzinfo=timezone.utc);end=start+timedelta(hours=1)
    schedule={'run_id':'schedule','binding_id':'b','unit':'HEAD','status':'SCHEDULE',
              'reason':'ENABLED','dispatch_at':start.isoformat(),'due_at':start.isoformat(),'interval_seconds':30}
    result=cadence([schedule],[],start,end)
    prior={**result['units'][0],'dispatched_cycles':120,'request_cycles':80,'fresh_cycles':40,
           'statuses':{'CAPTURED':40,'FAILED':80}}
    output=_include_archives(result,[{'data_json':json.dumps({'units':[prior]})}])
    assert output['expected_cycles']==120 and output['fresh_cycles']==40
    assert output['missing_cycles']==0 and output['all_cycle_coverage']==1/3
    assert output['units'][0]['statuses']=={'CAPTURED':40,'FAILED':80}
    assert output['fresh_gap_seconds']['p95'] is None


async def test_hundred_unchanged_lists_do_not_write_business_or_native(tmp_path):
    from tests.test_message_collection_plane import setup_plane
    from doxagent.message_bus_v2.collection_plane.bridge import CaptureBridge

    repo, bus, collector, adapter, store = setup_plane(tmp_path)
    await collector.refresh(seeds=True)
    source, targets, unit, options = next(iter(collector.desired.values()))
    bridge = CaptureBridge(bus, store=store)
    await collector.acquire(source, targets, unit, options)
    assert await bridge.once() == 1
    before = {str(p) for p in repo.content.files.root.rglob("*") if p.is_file()}
    with repo._connect() as db:
        original = dict(db.execute("SELECT article_key,input_revision FROM live_articles"))
        counts = {
            t: db.execute("SELECT count(*) FROM " + t).fetchone()[0]
            for t in ("live_articles", "live_deliveries", "live_origins", "collection_acceptances")
        }
    for _ in range(100):
        await collector.acquire(source, targets, unit, options)
        assert await bridge.once() == 0
    with repo._connect() as db:
        assert dict(db.execute("SELECT article_key,input_revision FROM live_articles")) == original
        assert {t: db.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in counts} == counts
    assert {str(p) for p in repo.content.files.root.rglob("*") if p.is_file()} == before
    assert adapter.calls == 101


def test_direct_hour_retirement_is_bounded_and_preserves_first_seen(tmp_path,monkeypatch):
    from doxagent.message_bus_v2.collection_plane.store import AcquisitionStore
    store=AcquisitionStore(tmp_path/'acquisition.sqlite3',initialize=True)
    now=datetime(2026,12,7,tzinfo=timezone.utc)
    with store.connect(write=True) as db:
        db.execute("INSERT INTO first_seen VALUES('forever','2026-10-01T00:00:00+00:00')")
        db.execute("INSERT INTO collector_plan VALUES('plan','work','g','{}')")
        db.execute("INSERT INTO collector_work VALUES('work','source','HEAD','plan','{}',0,'{}')")
        db.executemany('INSERT INTO collector_hour VALUES(?,?,?,?,?,?,?,?,?)',
            [('work','plan',(now-timedelta(hours=i)).isoformat(),120,120,0,120,0,1000) for i in range(120)])
    monkeypatch.setattr('doxagent.message_bus_v2.collection_plane.lean_store.utc_now',lambda:now)
    store.maintain()
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM collector_hour').fetchone()[0]==73
        assert db.execute('SELECT count(*) FROM first_seen').fetchone()[0]==1
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('cycles','physical_cycles','unit_hours')").fetchone()
    store.close()
