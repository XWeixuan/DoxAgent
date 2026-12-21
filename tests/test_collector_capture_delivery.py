"""Capture remains prompt, atomic and recoverable under independent deliveries."""
import asyncio
import functools
import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.collection_plane.worker import Collector
from doxagent.message_bus_v2.schema import PollResult, utc_now
from doxagent.message_bus_v2.storage_lane import StorageLane
from tests.test_content_enrichment_hub import _message
from tests.test_message_collection_plane import setup_plane


async def close_plane(repo, worker, store):
    await worker._storage.close()
    worker._configuration_reader.shutdown(wait=True)
    store.close()
    repo.close()


@pytest.mark.parametrize('count', [1, 2, 4, 12, 33])
async def test_concurrent_page_callbacks_capture_only_their_own_inputs(tmp_path, monkeypatch, count):
    repo, _, worker, adapter, store = setup_plane(tmp_path)
    calls = []
    capture = store.capture_page
    @functools.wraps(capture)
    def recorded(*args, **kwargs):
        calls.append(args[3])
        return capture(*args, **kwargs)
    monkeypatch.setattr(store, 'capture_page', recorded)
    monkeypatch.setattr(store, 'normalize_unknown', lambda *a: pytest.fail('known timestamps must not enter normalize'))
    async def poll(context):
        await asyncio.gather(*(context.on_page([_message(i)], observed_at=utc_now()) for i in range(count)))
        return PollResult(next_checkpoint={'done': count})
    adapter.poll = poll
    try:
        await worker.refresh(seeds=True)
        await worker.acquire(*next(iter(worker.desired.values())))
        assert len(calls) == count
        assert sorted(int(p['result']['messages'][0]['external_id']) for p in calls) == list(range(count))
        assert len(store.pending(limit=count+1)) > 0
        with store.connect() as db:
            assert db.execute('SELECT count(*) FROM capture_inbox').fetchone()[0] == count
            assert db.execute('SELECT count(*) FROM input_seen').fetchone()[0] == count
    finally:
        await close_plane(repo, worker, store)


async def test_failed_poll_capture_keeps_existing_finish_fallback(tmp_path, monkeypatch):
    repo, _, worker, _, store = setup_plane(tmp_path)
    monkeypatch.setattr(store, 'capture_page', lambda *a, **k: (_ for _ in ()).throw(OSError('test capture failure')))
    try:
        await worker.refresh(seeds=True)
        await worker.acquire(*next(iter(worker.desired.values())))
        with store.connect() as db:
            assert db.execute('SELECT count(*) FROM capture_inbox').fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM input_seen').fetchone()[0] == 1
    finally:
        await close_plane(repo, worker, store)


async def test_multi_page_input_commits_final_checkpoint(tmp_path):
    repo, _, worker, adapter, store = setup_plane(tmp_path)
    async def poll(context):
        await context.on_page([_message(i) for i in range(33)], checkpoint={'cursor':'33'}, observed_at=utc_now())
        return PollResult(next_checkpoint={'cursor':'33'})
    adapter.poll=poll
    try:
        await worker.refresh(seeds=True)
        await worker.acquire(*next(iter(worker.desired.values())))
        with store.connect() as db:
            payloads=[json.loads(r[0]) for r in db.execute('SELECT payload FROM capture_inbox')]
            assert sorted(len(p['result']['messages']) for p in payloads)==[1,32]
            assert db.execute('SELECT count(*) FROM input_seen').fetchone()[0]==33
            assert json.loads(db.execute('SELECT state_json FROM collector_work').fetchone()[0])['checkpoint']=={'cursor':'33'}
    finally:
        await close_plane(repo,worker,store)


async def test_empty_page_checkpoint_and_unknown_first_seen_remain_valid(tmp_path):
    repo, _, worker, adapter, store = setup_plane(tmp_path)
    first = utc_now()-timedelta(minutes=1)
    async def poll(context):
        one = _message(1).model_copy(update={'publication_time_basis':'UNKNOWN_FIRST_SEEN'})
        await context.on_page([one], observed_at=first)
        await context.on_page([one.model_copy(update={'title':'Updated title'})], observed_at=utc_now())
        await context.on_page([], checkpoint={'cursor':'after'}, observed_at=utc_now())
        return PollResult(next_checkpoint={'cursor':'after'})
    adapter.poll = poll
    try:
        await worker.refresh(seeds=True)
        await worker.acquire(*next(iter(worker.desired.values())))
        with store.connect() as db:
            rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM capture_inbox')]
            assert len(rows) == 2
            assert all(p['result']['messages'][0]['published_at'].replace('Z','+00:00') == first.isoformat() for p in rows)
            assert json.loads(db.execute('SELECT state_json FROM collector_work').fetchone()[0])['checkpoint'] == {'cursor':'after'}
    finally:
        await close_plane(repo, worker, store)


async def test_writer_runs_while_all_default_io_threads_are_occupied():
    from doxagent.message_bus_v2.execution_capacity import configure_loop
    configure_loop()
    loop = asyncio.get_running_loop()
    previous = loop._default_executor
    pool = ThreadPoolExecutor(max_workers=32)
    loop.set_default_executor(pool)
    owner = object.__new__(Collector)
    owner._storage = StorageLane(log_slow=False)
    release = threading.Event()
    entered = []
    def blocked():
        entered.append(True)
        release.wait(5)
    occupied = [loop.run_in_executor(None, blocked) for _ in range(32)]
    try:
        while len(entered) < 32:
            await asyncio.sleep(.001)
        assert await asyncio.wait_for(owner.persist(lambda:'durable', _lane_priority=0), .5) == 'durable'
    finally:
        release.set()
        await asyncio.gather(*occupied)
        await owner._storage.close()
        loop._default_executor = previous
        pool.shutdown(wait=True)


async def test_capture_reuses_connection_skips_state_read_and_fences_generation(tmp_path, monkeypatch):
    repo, _, worker, _, store = setup_plane(tmp_path)
    try:
        await worker.refresh(seeds=True)
        source, targets, unit, _ = next(iter(worker.desired.values()))
        row = worker.states[(targets[0].binding_id,unit)]
        payloads=[]
        worker.add_payload(payloads,source,targets,unit,[_message(22)],utc_now().isoformat(),'test',False)
        payload,key,at=payloads[0]
        statements=[]
        store._db.set_trace_callback(statements.append)
        def forbidden(*a,**kw):raise AssertionError('capture opened another connection')
        with monkeypatch.context() as scoped:
            scoped.setattr(sqlite3,'connect',forbidden)
            store.capture_page(source,targets,unit,payload,key,at,'test',[])
            store.capture_page(source,targets,unit,payload,key,at,'test',[])
        assert not any('SELECT state_json' in sql for sql in statements)
        assert sum(sql.startswith('BEGIN') for sql in statements)==1
        work=store._members[(targets[0].binding_id,unit)]
        with store.connect(write=True) as db:
            original=json.loads(db.execute('SELECT state_json FROM collector_work WHERE work_id=?',(work,)).fetchone()[0])
            store._progress(db,work,'wrong-generation',dict(original,checkpoint={'wrong':True}))
            assert json.loads(db.execute('SELECT state_json FROM collector_work WHERE work_id=?',(work,)).fetchone()[0])==original
            store._progress(db,work,row['generation'],dict(original,checkpoint={'right':True}))
            assert json.loads(db.execute('SELECT state_json FROM collector_work WHERE work_id=?',(work,)).fetchone()[0])['checkpoint']=={'right':True}
            sql=next(s for s in reversed(statements) if s.startswith('UPDATE collector_work SET state_json'))
            plan=[r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql)]
            assert not any('SCAN' in detail for detail in plan)
        store._db.set_trace_callback(None)
    finally:
        await close_plane(repo,worker,store)


async def test_cross_process_ack_contention_preserves_capture_and_input_seen(tmp_path):
    repo, _, worker, _, store=setup_plane(tmp_path)
    process=None
    try:
        await worker.refresh(seeds=True)
        source,targets,unit,_=next(iter(worker.desired.values()))
        def make(i):
            pages=[];worker.add_payload(pages,source,targets,unit,[_message(i)],utc_now().isoformat(),'cross',False)
            return pages[0]
        payload,key,at=make(1);await worker.persist(store.capture_page,source,targets,unit,payload,key,at,'cross',[],_lane_priority=0)
        with store.connect() as db:old=db.execute('SELECT capture_id FROM capture_inbox').fetchone()[0]
        code="import sqlite3,sys;c=sqlite3.connect(sys.argv[1],isolation_level=None);c.execute('BEGIN IMMEDIATE');c.execute('DELETE FROM capture_inbox WHERE capture_id=?',(sys.argv[2],));print('locked',flush=True);sys.stdin.readline();c.commit();c.close()"
        process=subprocess.Popen([sys.executable,'-c',code,str(store.path),old],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        assert process.stdout.readline().strip()=='locked'
        payload,key,at=make(2)
        task=asyncio.create_task(worker.persist(store.capture_page,source,targets,unit,payload,key,at,'cross',[],_lane_priority=0))
        await asyncio.sleep(.03);assert not task.done()
        process.stdin.write('\n');process.stdin.flush()
        await asyncio.wait_for(task,2)
        assert process.wait(timeout=2)==0
        with store.connect() as db:
            assert db.execute('SELECT count(*) FROM input_seen').fetchone()[0]==2
            assert db.execute('SELECT count(*) FROM capture_inbox').fetchone()[0]==1
            assert db.execute('SELECT capture_id FROM capture_inbox').fetchone()[0]!=old
    finally:
        if process and process.poll() is None:
            process.stdin.write('\n');process.stdin.flush();process.wait(timeout=2)
        await close_plane(repo,worker,store)


async def test_acceptance_sample_is_bounded_and_records_real_commit(tmp_path, monkeypatch, caplog):
    repo,_,worker,_,store=setup_plane(tmp_path)
    monkeypatch.setenv('DOXAGENT_SOURCE_ACCEPTANCE_UNTIL',(utc_now()+timedelta(minutes=1)).isoformat())
    try:
        await worker.refresh(seeds=True)
        await worker.acquire(*next(iter(worker.desired.values())))
        assert len(worker._capture_samples)==1
        sample=worker._capture_samples[0]
        assert sample['capture_id'] and sample['begin_ms']>=0 and sample['commit_ms']>=0
        assert sample['prepared_at']<=sample['durable_return_at']
        for _ in range(2):
            await worker.acquire(*next(iter(worker.desired.values())))
        assert len(worker._capture_samples)==1 and worker._capture_noop==2
        worker._capture_summary(force=True)
        assert 'collector_capture_summary' in caplog.text
        monkeypatch.delenv('DOXAGENT_SOURCE_ACCEPTANCE_UNTIL')
        worker._capture_summary(force=True)
        assert not worker._capture_samples
    finally:
        await close_plane(repo,worker,store)


@pytest.mark.parametrize('source_id',['reuters_site_search','calcalist_search','ordinary'])
async def test_grouped_planning_matches_live_and_retired_state_without_global_rescan(tmp_path,source_id):
    repo,_,worker,_,store=setup_plane(tmp_path)
    try:
        await worker.refresh(seeds=True)
        binding=next(iter(worker.config.bindings.values())).model_copy(update={'source_id':source_id})
        head=worker.states[(binding.binding_id,'HEAD')]
        tail=dict(head,state=dict(head['state'],status='deferred',checkpoint={
            'queries':{'q':{'done':True}},'endpoints':{'e':{'tail_pending':False}}}),required=-1)
        worker.states[(binding.binding_id,'QUERY:q')]=head
        worker.states[(binding.binding_id,'TAIL:q')]=tail
        records=[(k,v) for k,v in worker.states.items() if k[0]==binding.binding_id]
        expected=worker.binding_state(binding).model_dump(mode='json')
        class IndexedOnly(dict):
            def items(self):raise AssertionError('planning rescanned unrelated bindings')
        worker.states=IndexedOnly(worker.states)
        assert worker.binding_state(binding,_records=records).model_dump(mode='json')==expected
        head['state']['checkpoint']={'new':'cursor'}
        assert worker.binding_state(binding,_records=records).units['HEAD']['checkpoint']=={'new':'cursor'}
    finally:
        await close_plane(repo,worker,store)
