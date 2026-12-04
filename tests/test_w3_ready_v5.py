import asyncio
from contextlib import closing
from types import SimpleNamespace

import pytest

from doxagent.codex_worker.job_store import JobStore
from doxagent.codex_worker.thread_lifecycle import WorkerThreadLifecycle
from doxagent.codex_worker.w3_ready import W3ReadySlots
from doxagent.codex_worker.workspace_store import LocalWorkspaceStore


class Runtime:
    def __init__(self):
        self.forks = 0

    async def prepare_fork(self, request, cwd, parent):
        self.forks += 1
        assert request.research_assets_mcp_enabled and not request.data_mcp_enabled
        assert request.w3_entry_version == getattr(self, "entry_version", "w3-entry-v5")
        await asyncio.sleep(0.01)
        return "child-" + request.run_id


@pytest.mark.asyncio
async def test_failed_empty_bound_slot_reconciles_original_operation_once(tmp_path):
    from doxagent.codex_worker.w3_ready import ReadySlotError

    class FlakyRuntime(Runtime):
        fail = True

        async def prepare_fork(self, request, cwd, parent):
            if self.fail:
                self.fail = False
                raise TimeoutError("startup timed out")
            return await super().prepare_fork(request, cwd, parent)

    class Threads:
        async def request(self, method, params):
            assert method == "thread/list"
            return {"data": []}

        async def close(self):
            pass

    runtime = FlakyRuntime()
    jobs = SimpleNamespace(
        store=JobStore(tmp_path), _runtime=runtime, _startup=asyncio.Semaphore(3)
    )
    jobs.thread_lifecycle = WorkerThreadLifecycle(jobs, LocalWorkspaceStore(tmp_path), Threads())
    with closing(jobs.store.connect()) as db, db:
        db.execute(
            "INSERT INTO w3_thread_registry VALUES('parent','TEMPLATE',NULL,'mother','ACTIVE')"
        )
    slots = W3ReadySlots(
        jobs,
        LocalWorkspaceStore(tmp_path),
        SimpleNamespace(w3_ready_luna=0, w3_ready_sol=0),
        SimpleNamespace(ready={}),
    )
    profile = dict(model="gpt-6-luna", provider=None, effort="max")
    await slots.configure(
        dict(parent_thread_id="parent", profile=profile, instructions={"AGENTS.md": "public"})
    )
    request = dict(case_id="case", record_id="record", parent_thread_id="parent", profile=profile)
    original = await slots.claim(request)
    while slots.tasks:
        await asyncio.gather(*list(slots.tasks.values()))
    runtime.fail = False
    restored = await slots.claim(request)
    assert restored["status"] in {"CREATING", "COMPLETED"}
    while slots.tasks:
        await asyncio.gather(*list(slots.tasks.values()))
    result = await slots.claim(request)
    assert result["status"] == "COMPLETED" and result["slot_id"] == original["slot_id"]
    assert runtime.forks == 1
    with pytest.raises(ReadySlotError) as exc:
        await slots.claim({**request, "profile": {**profile, "effort": "low"}})
    assert exc.value.code == "w3_ready_identity_conflict"
    await slots.close()
    await jobs.thread_lifecycle.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_version", ["w3-entry-v5", "w3-entry-v6"])
@pytest.mark.parametrize("model,target", [("gpt-6-luna", 2), ("gpt-6-luna", 6), ("gpt-6.1-sol", 1), ("gpt-6.2-sol", 6)])
async def test_bound_ready_inventory_is_idempotent_concurrent_and_not_per_ticker(
    tmp_path, model, target, entry_version
):
    workspaces = LocalWorkspaceStore(tmp_path)
    jobs = SimpleNamespace(
        store=JobStore(tmp_path), _runtime=Runtime(), _startup=asyncio.Semaphore(3)
    )
    jobs._runtime.entry_version = entry_version
    jobs.thread_lifecycle = WorkerThreadLifecycle(jobs, workspaces)
    with closing(jobs.store.connect()) as db, db:
        db.execute(
            "INSERT INTO w3_thread_registry VALUES('parent','TEMPLATE',NULL,'mother','ACTIVE')"
        )
    settings = SimpleNamespace(w3_ready_luna=target if model == 'gpt-6-luna' else 2, w3_ready_sol=target if model != "gpt-6-luna" else 1)
    slots = W3ReadySlots(jobs, workspaces, settings, SimpleNamespace(ready={}))
    profile = dict(model=model, provider=None, effort="medium" if model == "gpt-6.1-sol" else "max")
    config = dict(parent_thread_id="parent", profile=profile, instructions={"AGENTS.md": "public"})
    config["w3_entry_version"] = entry_version
    try:
        key = await slots.configure(config)
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        requests = [
            dict(
                case_id=f"case{i}",
                record_id=f"record{i}",
                parent_thread_id="parent",
                profile=profile,
                **({"w3_entry_version": entry_version} if entry_version != "w3-entry-v5" else {}),
            )
            for i in range(20)
        ]
        values = await asyncio.gather(*(slots.claim(r) for r in requests))
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        values = await asyncio.gather(*(slots.claim(r) for r in requests))
        assert len({v["slot_id"] for v in values}) == 20
        assert all(v["status"] == "COMPLETED" for v in values)
        assert (await slots.claim(requests[0]))["slot_id"] == values[0]["slot_id"]
        with closing(jobs.store.connect()) as db:
            count = db.execute(
                "SELECT count(*) FROM w3_ready_slots WHERE scope=? AND state='READY'", (key,)
            ).fetchone()[0]
            assert count == target
            assert (
                db.execute(
                    "SELECT kind FROM w3_thread_registry WHERE thread_id=?",
                    (values[0]["thread_id"],),
                ).fetchone()[0]
                == "CASE"
            )
    finally:
        await slots.close()
        await jobs.thread_lifecycle.close()


@pytest.mark.asyncio
async def test_restart_reclaims_original_bound_slot_and_completed_fork(tmp_path):
    workspaces = LocalWorkspaceStore(tmp_path)
    runtime = Runtime()
    jobs = SimpleNamespace(
        store=JobStore(tmp_path), _runtime=runtime, _startup=asyncio.Semaphore(3)
    )
    jobs.thread_lifecycle = WorkerThreadLifecycle(jobs, workspaces)
    with closing(jobs.store.connect()) as db, db:
        db.execute(
            "INSERT INTO w3_thread_registry VALUES('parent','TEMPLATE',NULL,'mother','ACTIVE')"
        )
    settings = SimpleNamespace(w3_ready_luna=1, w3_ready_sol=1)
    profile = dict(model="gpt-6-luna", provider=None, effort="max")
    slots = W3ReadySlots(jobs, workspaces, settings, SimpleNamespace(ready={}))
    await slots.configure(
        dict(parent_thread_id="parent", profile=profile, instructions={"AGENTS.md": "public"})
    )
    while slots.tasks:
        await asyncio.gather(*list(slots.tasks.values()))
    request = dict(case_id="case", record_id="record", parent_thread_id="parent", profile=profile)
    original = await slots.claim(request)
    while slots.tasks:
        await asyncio.gather(*list(slots.tasks.values()))
    await slots.close()
    before = runtime.forks
    with closing(jobs.store.connect()) as db, db:
        db.execute("UPDATE w3_ready_slots SET thread_id=NULL WHERE id=?", (original["slot_id"],))
        db.execute(
            "UPDATE w3_thread_operations SET owner_token=NULL WHERE operation_key=?",
            ("w3-slot-fork:" + original["slot_id"],),
        )
    runtime.pool = []

    async def prepare_resume(request, cwd):
        from doxagent.codex_worker.startup_admission import progress

        await progress("BOOT_ATTEMPT")
        runtime.pool.append(
            SimpleNamespace(
                thread_id=request.thread_id,
                identity="resumed",
                healthy=True,
                process=SimpleNamespace(returncode=None),
            )
        )
        return request.thread_id

    runtime.prepare_resume = prepare_resume
    restarted = W3ReadySlots(jobs, workspaces, settings, SimpleNamespace(ready={"resumed": True}))
    try:
        assert (await restarted.claim(request))["status"] == "CREATING"
        await asyncio.gather(*list(restarted.tasks.values()))
        recovered = await restarted.claim(request)
        assert recovered["thread_id"] == original["thread_id"]
        assert recovered["slot_id"] == original["slot_id"] and runtime.forks == before
        operation = jobs.thread_lifecycle.operation("w3-slot-fork:" + original["slot_id"])
        assert operation["owner_token"] and operation["startup_attempts"] == "1"
    finally:
        await restarted.close()
        await jobs.thread_lifecycle.close()


@pytest.mark.asyncio
async def test_old_version_recovery_cannot_retire_current_public_inventory(tmp_path):
    workspaces = LocalWorkspaceStore(tmp_path)
    jobs = SimpleNamespace(
        store=JobStore(tmp_path), _runtime=Runtime(), _startup=asyncio.Semaphore(3)
    )
    jobs.thread_lifecycle = WorkerThreadLifecycle(jobs, workspaces)
    with closing(jobs.store.connect()) as db, db:
        for parent in ("current", "previous"):
            db.execute(
                "INSERT INTO w3_thread_registry VALUES(?,'TEMPLATE',NULL,?,'ACTIVE')",
                (parent, parent),
            )
    slots = W3ReadySlots(
        jobs,
        workspaces,
        SimpleNamespace(w3_ready_luna=1, w3_ready_sol=1),
        SimpleNamespace(ready={}),
    )
    profile = dict(model="gpt-6-luna", provider=None, effort="max")
    try:
        key = await slots.configure(
            dict(parent_thread_id="current", profile=profile, instructions={"AGENTS.md": "new"})
        )
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        await slots.configure(
            dict(
                parent_thread_id="previous",
                profile=profile,
                instructions={"AGENTS.md": "old"},
                active_public=False,
            )
        )
        with closing(jobs.store.connect()) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM w3_ready_slots WHERE scope=? AND state='READY'", (key,)
                ).fetchone()[0]
                == 1
            )
    finally:
        await slots.close()
        await jobs.thread_lifecycle.close()


@pytest.mark.asyncio
async def test_v5_attempt_and_cutoff_changes_keep_prepared_sdk_and_mcp(tmp_path):
    from datetime import timedelta

    from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
    from doxagent.settings import DoxAgentSettings
    from tests.test_w3_thread_lifecycle import request

    calls = []

    class Thread:
        id = "child"

        async def turn(self, *args, **kwargs):
            calls.append("turn")
            return SimpleNamespace(id="turn")

    class Client:
        async def thread_fork(self, *args, **kwargs):
            calls.append("fork")
            assert kwargs["config"]["mcp_servers.w3_research.enabled"]
            for server in ("data", "source_capture", "o4_operations", "d2_discovery"):
                prefix = f"mcp_servers.{server}."
                config = kwargs["config"]
                assert config[prefix + "enabled"] is False
                assert config[prefix + "command"]
                assert config[prefix + "args"][:1] == ["-m"]
                assert config[prefix + "args"][1].startswith("doxagent.")
                assert not any(k.startswith(prefix + "env.") for k in config)
            return Thread()

        async def thread_resume(self, *args, **kwargs):
            calls.append("resume")
            return Thread()

        async def close(self):
            pass

    runtime = OpenAICodexRuntime(settings=DoxAgentSettings(codex_capability_secret="s" * 32))
    await runtime._client.close()
    runtime._client = Client()
    req = request(data_mcp_enabled=False).model_copy(
        update=dict(
            w3_entry_version="w3-entry-v5",
            research_assets_mcp_enabled=True,
            task_phase="trade_decision",
            web_search_mode="disabled",
        )
    )
    try:
        assert await runtime.prepare_fork(req, tmp_path, "mother") == "child"
        await runtime.start(req.model_copy(update=dict(thread_id="child")), tmp_path)
        await runtime.start(
            req.model_copy(
                update=dict(
                    thread_id="child",
                    attempt_id="operations",
                    task_phase="post_decision_operations",
                    cutoff_at=req.cutoff_at + timedelta(days=1),
                )
            ),
            tmp_path,
        )
        # Operations disables Fast, so the same physical thread must resume with
        # its phase configuration instead of retaining Trade's resident config.
        assert calls == ["fork", "turn", "resume", "turn"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_sol_replaces_only_unclaimed_stock_without_doubling_capacity(tmp_path):
    workspaces = LocalWorkspaceStore(tmp_path)
    jobs = SimpleNamespace(store=JobStore(tmp_path), _runtime=Runtime(),
                           _startup=asyncio.Semaphore(3))
    jobs.thread_lifecycle = WorkerThreadLifecycle(jobs, workspaces)
    with closing(jobs.store.connect()) as db, db:
        for parent in ("old", "new"):
            db.execute("INSERT INTO w3_thread_registry VALUES(?,'TEMPLATE',NULL,?,'ACTIVE')",
                       (parent, parent))
    slots = W3ReadySlots(jobs, workspaces,
                         SimpleNamespace(w3_ready_luna=1, w3_ready_sol=1),
                         SimpleNamespace(ready={}))
    old_profile = dict(model="gpt-6-luna", provider=None, effort="max")
    old = dict(parent_thread_id="old", profile=old_profile, instructions={})
    new = dict(parent_thread_id="new", profile=dict(model="gpt-6.2-sol", provider=None,
               effort="high", service_tier="default"), instructions={})
    try:
        await slots.configure(old)
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        request = dict(case_id="case", record_id="record", parent_thread_id="old",
                       profile=old_profile)
        binding = await slots.claim(request)
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        forks_before = jobs._runtime.forks
        key = await slots.configure(new)
        assert jobs._runtime.forks == forks_before  # retiring slot still owns capacity
        assert (await slots.claim(request))["slot_id"] == binding["slot_id"]
        with closing(jobs.store.connect()) as db, db:
            assert db.execute("SELECT state FROM w3_ready_slots WHERE case_id='case'").fetchone()[0] == "BOUND"
            db.execute("UPDATE w3_ready_slots SET state='RETIRED' WHERE state='RETIRING' AND case_id IS NULL")
        await slots.fill(key)
        while slots.tasks:
            await asyncio.gather(*list(slots.tasks.values()))
        assert jobs._runtime.forks == forks_before + 1  # preparation is Fork only
    finally:
        await slots.close()
        await jobs.thread_lifecycle.close()


def test_retiring_history_without_a_process_does_not_block_new_stock(tmp_path):
    runtime = SimpleNamespace(pool=[SimpleNamespace(thread_id='old-thread',
                              process=SimpleNamespace(returncode=None))])
    jobs = SimpleNamespace(store=JobStore(tmp_path), _runtime=runtime)
    slots = W3ReadySlots(jobs, LocalWorkspaceStore(tmp_path),
                         SimpleNamespace(w3_ready_luna=1, w3_ready_sol=1), None)
    config = dict(profile=dict(model='gpt-6.2-sol'), active_public=True)
    slots.configs['new'] = config
    with closing(jobs.store.connect()) as db, db:
        db.execute("INSERT INTO w3_ready_slots(id,scope,config,state,run_id,thread_id) "
                   "VALUES('old','old','{}','RETIRING','old-run','old-thread')")
        db.execute("INSERT INTO w3_ready_slots(id,scope,config,state,run_id) "
                   "VALUES('failed','old','{}','RETIRING','failed-run')")
    assert slots._fill('new', config) is None  # Still a real resident.
    runtime.pool[0].process.returncode = 0
    slots.tasks['old'] = SimpleNamespace(done=lambda: False)
    assert slots._fill('new', config) is None  # Preparation has not unwound yet.
    slots.tasks.clear()
    runtime.pool.append(SimpleNamespace(thread_id=None, process=SimpleNamespace(returncode=None)))
    assert slots._fill('new', config) is not None
    with closing(jobs.store.connect()) as db:
        assert db.execute("SELECT state FROM w3_ready_slots WHERE id='old'").fetchone()[0] == 'RETIRING'
