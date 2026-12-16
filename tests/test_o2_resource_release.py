"""Fault boundaries for physical release; no Native executable or model calls."""
import asyncio
from datetime import UTC, datetime
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from doxagent.codex_runtime.schema import CodexEventLibraryNode, CodexEventLibraryAgentRole, ResearchLane
from doxagent.codex_worker.capsules import Capsule, CapsuleRuntime
from doxagent.codex_worker.job_store import JobStore
from doxagent.codex_worker.jobs import WorkerJobManager
from doxagent.codex_worker.schema import WorkerJob
from doxagent.codex_worker.result_receipt import needs_final_commit, completed_result, commit, receipt_path
from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
from tests.test_worker_resource_budget import request, Runtime


def o2_request(index=0):
    return request(index).model_copy(update=dict(run_id=f'runtime-maintain-{index:024x}',
        node=CodexEventLibraryNode.O2_MAINTAIN, agent_role=CodexEventLibraryAgentRole.O2,
        research_lane=ResearchLane.EVENT_LIBRARY))


@pytest.mark.asyncio
async def test_terminal_storage_stall_does_not_retain_execution(tmp_path, monkeypatch):
    runtime=Runtime();manager=WorkerJobManager(runtime,LocalWorkspaceStore(tmp_path))
    req=o2_request();job=WorkerJob(job_id='job',run_id=req.run_id,attempt_id=req.attempt_id,
        request_sha256='frozen',status='running')
    manager.store.save(job,req);manager._pending_finish[job.job_id]=dict(status='succeeded')
    gate=asyncio.Event();entered=asyncio.Event();original=manager._update
    async def blocked(*args,**kwargs):
        entered.set();await gate.wait();await original(*args,**kwargs)
    monkeypatch.setattr(manager,'_update',blocked)
    task=asyncio.create_task(manager._settle_execution(job.job_id,req))
    await asyncio.wait_for(entered.wait(),2)
    assert runtime.cleaning.is_set()
    assert manager.store.get(job.job_id).status=='running'
    gate.set();await task
    assert manager.store.get(job.job_id).status=='succeeded'
    assert not list(tmp_path.glob('*/audit/jobs/*.json'))
    await manager.close()


def test_job_and_event_rollback_as_one_transaction(tmp_path, monkeypatch):
    store=JobStore(tmp_path);req=o2_request()
    job=WorkerJob(job_id='job',run_id=req.run_id,attempt_id=req.attempt_id,
        request_sha256='frozen',status='queued')
    store.save(job,req)
    def fail_event(db,*args):raise RuntimeError('event storage failed')
    monkeypatch.setattr(store,'_event',fail_event)
    with pytest.raises(RuntimeError):
        store.save(job.model_copy(update={'status':'succeeded'}),event=('job.succeeded',{}))
    assert store.get(job.job_id).status=='queued'
    assert store.events(job.job_id,-1)==[]


@pytest.mark.asyncio
async def test_repeated_identity_does_not_write_or_notify(tmp_path, monkeypatch):
    manager=WorkerJobManager(Runtime(),LocalWorkspaceStore(tmp_path));req=o2_request()
    job=WorkerJob(job_id='job',run_id=req.run_id,attempt_id=req.attempt_id,
        request_sha256='frozen',status='running',thread_id='same-thread')
    manager.store.save(job,req)
    def unexpected(*a,**kw):raise AssertionError('duplicate state must not be persisted')
    monkeypatch.setattr(manager.store,'save',unexpected)
    revision=manager._event_revision
    await manager._update(job.job_id,thread_id='same-thread')
    assert manager._event_revision==revision
    assert manager.store.get(job.job_id).updated_at==job.updated_at
    await manager.close()


def test_eight_counts_starting_idle_and_quarantine_but_reuses_thread(tmp_path):
    runtime=CapsuleRuntime(tmp_path)
    runtime.pool=[SimpleNamespace(o2_owner=True,cleanup_state=None,busy=True,
        thread_id=str(i),healthy=True,process=SimpleNamespace(returncode=None)) for i in range(8)]
    assert runtime.o2_usage() == dict(limit=8, resident=8, starting=0)
    assert not runtime.reserve_o2(o2_request())
    runtime.pool[0].busy=False
    assert runtime.reserve_o2(o2_request().model_copy(update={'thread_id':'0'}))
    runtime.pool[0].cleanup_state='QUARANTINED'
    assert not runtime.reserve_o2(o2_request())
    runtime.pool.pop()  # Only a confirmed physical removal releases this allowance.
    assert runtime.reserve_o2(o2_request())
    assert not runtime.reserve_o2(o2_request(1))
    runtime.abandon_o2_start(o2_request())
    assert runtime.reserve_o2(o2_request(1))
    assert runtime.reserve_o2(request(99))  # Not a global execution cap.


@pytest.mark.asyncio
async def test_owner_projection_never_precedes_physical_close(tmp_path,monkeypatch):
    import doxagent.control_io as io
    callbacks=[];monkeypatch.setattr(io,'diagnostic_call',lambda fn,*a,**kw:callbacks.append((fn,a,kw)))
    capsule=Capsule(tmp_path);exited=asyncio.Event()
    async def physical():exited.set()
    capsule._close_process=physical
    await capsule.close()
    assert exited.is_set() and capsule.cleanup_state=='CLOSED'
    assert callbacks  # Not executed: a blocked record cannot hold the execution.


@pytest.mark.asyncio
async def test_reaper_continues_without_dispatch_sql(tmp_path):
    manager=WorkerJobManager(Runtime(),LocalWorkspaceStore(tmp_path));calls=[]
    async def reap(**kw):calls.append(kw)
    manager._runtime.reap_idle=reap
    task=asyncio.create_task(manager._reap_loop())
    try:
        await asyncio.sleep(1.1)
        assert len(calls)>=2
    finally:
        task.cancel();await asyncio.gather(task,return_exceptions=True)
        await manager.close()


def test_o2_keeps_first_paid_result_and_only_omits_enrichment(tmp_path):
    req=o2_request();first=dict(thread_id='thread',turn_id='turn',status='completed',
        final_response='{"business":"result"}',execution_timing=dict(
        sdk_completed_monotonic=10,sdk_deadline_monotonic=20))
    final={**first,'telemetry':{'usage':{'tokens':10}}}
    assert not needs_final_commit(req.node,first,final)
    assert needs_final_commit(req.node,first,{**final,'final_response':'changed'})
    assert needs_final_commit(request().node,first,final)
    commit(receipt_path(tmp_path,req),first)
    assert completed_result(tmp_path,req)['final_response']==first['final_response']
    assert completed_result(tmp_path,o2_request(1)) is None


def test_stale_preserves_pressure_without_inventing_a_memory_floor(tmp_path):
    from doxagent.resource_safety import SafetyStateReader,SafetyLevel
    import time
    path=tmp_path/'safety.json';reader=SafetyStateReader(path)
    path.write_text(json.dumps(dict(level='PRESSURE',observed_at=time.time(),reasons=['existing'])))
    assert reader.read().level is SafetyLevel.PRESSURE
    path.write_text(json.dumps(dict(level='NORMAL',observed_at=0)))
    assert reader.read().stale and reader.read().level is SafetyLevel.PRESSURE
    path.write_text(json.dumps(dict(level='NORMAL',observed_at=time.time(),metrics={'host_available':1})))
    assert reader.read().level is SafetyLevel.NORMAL  # No 3GiB gate or new global threshold.


@pytest.mark.asyncio
async def test_capacity_wait_stays_queued_then_progresses_without_failure(tmp_path):
    class LimitedRuntime(Runtime):
        def __init__(self):
            super().__init__();self.residents=CapsuleRuntime(tmp_path);self.owners={}
        def reserve_o2(self,req):return self.residents.reserve_o2(req)
        def abandon_o2_start(self,req):self.residents.abandon_o2_start(req)
        async def start(self,req,cwd):
            capsule=SimpleNamespace(o2_owner=True,cleanup_state=None,busy=True,
                thread_id=None,healthy=True,process=SimpleNamespace(returncode=None))
            self.owners[req.attempt_id]=capsule;self.residents.pool.append(capsule)
            self.abandon_o2_start(req)
            return await super().start(req,cwd)
        async def release(self,req):
            await super().release(req)
            self.residents.pool.remove(self.owners.pop(req.attempt_id))
    runtime=LimitedRuntime();manager=WorkerJobManager(runtime,LocalWorkspaceStore(tmp_path),
        launch_wave_size=20,launch_interval_seconds=.05,startup_concurrency=20)
    try:
        jobs=[await manager.submit(o2_request(i)) for i in range(13)]
        async def wait_until(predicate):
            async with asyncio.timeout(5):
                while not predicate():await asyncio.sleep(.02)
        await wait_until(lambda:len(runtime.started)==8)
        await asyncio.sleep(.3)
        waiting=manager.store.get(jobs[-1].job_id)
        assert waiting.status=='queued' and waiting.wait_reason=='O2_RESIDENT_CAPACITY'
        assert waiting.started_at is None and waiting.infra_recovery_count==0
        runtime.gate.set()
        await wait_until(lambda:all(manager.store.get(j.job_id).status=='succeeded' for j in jobs))
        assert len(runtime.started)==13 and runtime.peak<=8
    finally:
        runtime.gate.set();await manager.close()


@pytest.mark.asyncio
async def test_critical_cancellation_cannot_repeat_a_paid_success(tmp_path):
    req=o2_request();runtime=Runtime();manager=WorkerJobManager(runtime,LocalWorkspaceStore(tmp_path))
    job=WorkerJob(job_id='paid',run_id=req.run_id,attempt_id=req.attempt_id,
        request_sha256='original',status='running')
    manager.store.save(job,req)
    commit(receipt_path(tmp_path,req),dict(thread_id='thread',turn_id='turn',status='completed',
        final_response='paid-result',execution_timing=dict(sdk_completed_monotonic=10,sdk_deadline_monotonic=20)))
    manager._pending_finish['paid']=dict(status='cancelled')
    manager._forced_reason['paid']='WORKER_RESOURCE_CRITICAL'
    await manager._settle_execution('paid',req)
    result=manager.store.get('paid')
    assert result.status=='succeeded' and result.final_response=='paid-result'
    assert result.infra_recovery_count==0 and runtime.started==[]
    await manager.close()


@pytest.mark.asyncio
async def test_process_cleanup_does_not_queue_behind_default_disk_executor():
    import threading
    from doxagent.codex_worker.process_tree import process_io
    loop=asyncio.get_running_loop();executor=ThreadPoolExecutor(max_workers=1)
    previous=loop._default_executor;loop.set_default_executor(executor)
    entered=threading.Event();release=threading.Event()
    def stalled():entered.set();release.wait(5)
    disk=asyncio.create_task(asyncio.to_thread(stalled))
    try:
        while not entered.is_set():await asyncio.sleep(.01)
        assert await asyncio.wait_for(process_io(lambda:'ownership-checked'),1)=='ownership-checked'
    finally:
        release.set();await disk
        if previous is not None:loop.set_default_executor(previous)
        else:loop._default_executor=None
        executor.shutdown()


def test_o2_continuations_only_reorder_undated_o2_slots(tmp_path):
    store = JobStore(tmp_path)
    requests = [
        o2_request(0), request(1), o2_request(2).model_copy(update={"thread_id": "live"}),
        o2_request(3).model_copy(update={"deadline_at": datetime.now(UTC)}),
    ]
    for i, req in enumerate(requests):
        store.save(WorkerJob(job_id=str(i), run_id=req.run_id, attempt_id=req.attempt_id,
                             request_sha256="frozen", status="queued"), req)
    assert store.queued(lane="background") == ["3", "0", "1", "2"]
    assert store.queued(lane="background", idle_o2={"live"}) == ["3", "2", "1", "0"]


@pytest.mark.asyncio
async def test_claim_survives_idle_reap_and_is_released_on_abandon(tmp_path, monkeypatch):
    runtime = CapsuleRuntime(tmp_path)
    req = o2_request().model_copy(update={"thread_id": "same"})
    c = SimpleNamespace(o2_owner=True, thread_id="same", busy=False, healthy=True,
                        idle_at=-100, prepared=False, ready_slot=False, cleanup_state=None)
    runtime.pool.append(c)
    disposed = []

    async def dispose(items):
        disposed.extend(items)

    monkeypatch.setattr(runtime, "_dispose_batch", dispose)
    assert runtime.reserve_o2(req)
    assert await runtime.reap_idle() == 0
    assert await runtime._take("same", o2_key=runtime.key(req)) is c
    c.busy = False
    runtime.abandon_o2_start(req)
    assert await runtime.reap_idle() == 1
    assert disposed == [c]


@pytest.mark.asyncio
async def test_o2_same_request_callback_and_targeted_wait(tmp_path):
    class Capture(Runtime):
        receipt_callback = None

        async def start(self, req, cwd):
            await self.receipt_callback(req, "native-thread", "native-turn")
            return await super().start(req, cwd)

    runtime = Capture()
    manager = WorkerJobManager(runtime, LocalWorkspaceStore(tmp_path))
    try:
        job = await manager.submit(o2_request())
        async with asyncio.timeout(5):
            while manager.get(job.job_id).execution_phase != "RUNNING":
                await asyncio.sleep(.01)
        assert not manager._o2_starts
        events = manager.store.events(job.job_id, -1)
        assert any(e.payload.get("turn_id") == "native-turn" for e in events)
        assert (await manager.wait_for_change(job.job_id, "queued/QUEUED")).status == "running"
        wait = asyncio.create_task(manager.wait_for_change(job.job_id, "running/RUNNING"))
        await asyncio.sleep(.05)
        assert not wait.done()
        wait.cancel()
        with pytest.raises(asyncio.CancelledError):
            await wait
        assert not manager._job_changes
        runtime.gate.set()
        async with asyncio.timeout(3):
            result = await manager.wait_for_change(job.job_id, "running/RUNNING")
            while result.status == "running":
                result = await manager.wait_for_change(job.job_id, f"running/{result.execution_phase}")
        assert result.status == "succeeded"
        assert not manager._job_changes
    finally:
        runtime.gate.set()
        await manager.close()


@pytest.mark.asyncio
async def test_o2_bulk_detail_inventory_preserves_resume_checks(tmp_path, monkeypatch):
    from doxagent.workflows.codex_event_library import remote_runner as rr
    from tests.test_codex_event_library_initialization import AsyncLocalWorkspace

    runner = object.__new__(rr.RemoteEventLibraryInitializer)
    runner.workspace = AsyncLocalWorkspace(tmp_path / "remote")
    runner.prompt_root = tmp_path
    calls = []

    async def query(run_id, paths):
        calls.append(len(paths))
        return runner.workspace.store.inventory_query(run_id, paths=paths)

    runner.workspace.inventory_query = query
    monkeypatch.setattr(rr, "build_attempt_assets", lambda **kw: {})
    monkeypatch.setattr(runner, "_required_frozen_paths", lambda **kw: [])
    ids = [f"ev-{i}" for i in range(117)]
    (tmp_path / "events").mkdir()
    for name in ids:
        (tmp_path / "events" / f"{name}.json").write_text("{}")
    args = dict(run_id="run", manifest=SimpleNamespace(), attempt_id="edit",
                stage=rr.EventLibraryRunStage.RECONSTRUCT_AND_EDIT, skill_asset="skill",
                assigned_delta_ids=[], prior_attempt_paths=[], frozen_root=tmp_path,
                allowed_event_detail_ids=ids + ids[:1])
    await runner._seed_attempt(**args)
    await runner._seed_attempt(**args)
    assert calls == [117, 1, 117, 1]
    (tmp_path / "events" / "ev-0.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="immutable O2 input mismatch"):
        await runner._seed_attempt(**args)


@pytest.mark.asyncio
async def test_lost_o2_claim_cannot_consume_unbound_slot(tmp_path):
    from doxagent.codex_worker.capsules import CapsuleError

    runtime = CapsuleRuntime(tmp_path)
    req = o2_request().model_copy(update={"thread_id": "original"})
    owner, spare = Capsule(tmp_path), Capsule(tmp_path)
    owner.busy = spare.busy = False
    owner.healthy = spare.healthy = True
    owner.thread_id = "original"
    owner.o2_owner = True
    runtime.pool.extend([owner, spare])
    assert runtime.reserve_o2(req)
    owner.healthy = False
    with pytest.raises(CapsuleError, match="owner exited"):
        await runtime._take("original", o2_key=runtime.key(req))
    assert not spare.busy
    runtime.abandon_o2_start(req)


@pytest.mark.asyncio
async def test_o2_wait_resumes_existing_job_without_post(monkeypatch):
    import httpx
    from doxagent.codex_runtime.client import HttpCodexWorkerClient

    request = o2_request()
    job = WorkerJob(job_id="one", run_id=request.run_id, attempt_id=request.attempt_id,
                    request_sha256="frozen", status="queued")
    calls = []

    def respond(req):
        calls.append((req.method, req.url.path, req.url.params.get("observed")))
        if len(calls) == 1:
            raise httpx.ReadError("lost connection")
        result = job.model_copy(update={"status": "succeeded", "execution_phase": "SETTLED"})
        return httpx.Response(200, json=result.model_dump(mode="json"))

    async def instant(_):
        return None

    client = HttpCodexWorkerClient("http://localhost", "test")
    await client._client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond),
                                 base_url="http://localhost") as transport:
        client._client = transport
        monkeypatch.setattr(asyncio, "sleep", instant)
        assert (await client.resume_job(request, job)).status == "succeeded"
    assert calls == [("GET", "/v1/jobs/one", "queued/QUEUED")] * 2
