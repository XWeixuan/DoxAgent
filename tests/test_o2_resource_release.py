"""Fault boundaries for physical release; no Native executable or model calls."""
import asyncio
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


def test_twelve_counts_starting_idle_and_quarantine_but_reuses_thread(tmp_path):
    runtime=CapsuleRuntime(tmp_path)
    runtime.pool=[SimpleNamespace(o2_owner=True,cleanup_state=None,busy=True,
        thread_id=str(i),healthy=True,process=SimpleNamespace(returncode=None)) for i in range(12)]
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
        await wait_until(lambda:len(runtime.started)==12)
        await asyncio.sleep(.3)
        waiting=manager.store.get(jobs[-1].job_id)
        assert waiting.status=='queued' and waiting.wait_reason=='O2_RESIDENT_CAPACITY'
        assert waiting.started_at is None and waiting.infra_recovery_count==0
        runtime.gate.set()
        await wait_until(lambda:all(manager.store.get(j.job_id).status=='succeeded' for j in jobs))
        assert len(runtime.started)==13 and runtime.peak<=12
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
