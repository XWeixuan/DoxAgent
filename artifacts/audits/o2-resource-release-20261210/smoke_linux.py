"""Candidate-only Linux checks. No production volume, SDK start or model calls."""
import asyncio,json,os,sys,tempfile,threading,time
from pathlib import Path
from types import SimpleNamespace


async def worker(root):
    from doxagent.codex_worker.capsules import Capsule,CapsuleRuntime
    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.schema import WorkerJob
    from doxagent.control_io import diagnostic_call
    runtime=CapsuleRuntime(root)
    for index in range(12):
        assert runtime.reserve_o2(SimpleNamespace(node='event_library_o2_maintain',
            run_id='test',idempotency_key=str(index),attempt_id=str(index),thread_id=None))
    assert not runtime.reserve_o2(SimpleNamespace(node='event_library_o2_maintain',
        run_id='test',idempotency_key='13',attempt_id='13',thread_id=None))
    assert runtime.o2_usage()==dict(limit=12,resident=0,starting=12)
    store=JobStore(root)
    job=WorkerJob(job_id='test',run_id='runtime-maintain-test',attempt_id='test',request_sha256='x',status='queued')
    store.save(job,event=('job.queued',{}))
    assert len(store.events('test',-1))==1
    blocker=threading.Event();entered=threading.Event()
    def stuck_record():entered.set();blocker.wait(10)
    diagnostic_call(stuck_record)
    while not entered.is_set():await asyncio.sleep(.01)
    capsule=Capsule(root)
    common=dict(stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,start_new_session=True)
    own_env={**os.environ,'DOXAGENT_CAPSULE_ID':capsule.identity}
    other_env=dict(os.environ);other_env.pop('DOXAGENT_CAPSULE_ID',None)
    other=await asyncio.create_subprocess_exec(sys.executable,'-c','import time;time.sleep(60)',env=other_env,**common)
    capsule.process=await asyncio.create_subprocess_exec(sys.executable,'-c','import time;time.sleep(60)',env=own_env,**common)
    try:
        started=time.monotonic();await capsule.close();elapsed=time.monotonic()-started
        assert capsule.cleanup_state=='CLOSED' and capsule.process.returncode is not None
        assert other.returncode is None and not blocker.is_set()
        assert elapsed<10
        return dict(o2_limit=12,physical_close_seconds=elapsed,unrelated_process_preserved=True,
                    diagnostic_stall_did_not_block=True,models_called=0)
    finally:
        blocker.set()
        if other.returncode is None:other.terminate()
        await other.wait()


with tempfile.TemporaryDirectory() as directory:
    if sys.argv[1]=='codex-worker':result=asyncio.run(worker(Path(directory)))
    else:
        from doxagent.persistent_runtime_v2.maintenance import RuntimeMaintenance
        from doxagent.persistent_runtime_v2.fast_execution import FastW3Execution
        result=dict(scheduler_imports=True,models_called=0)
    print(json.dumps(result))
