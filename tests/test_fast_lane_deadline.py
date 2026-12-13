"""Offline checks for deadline fencing and the shared provider budget."""

import asyncio
from datetime import timedelta

import pytest

from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
from doxagent.persistent_runtime_v2.fast_race import TradeRace
from doxagent.persistent_runtime_v2.w3_threads import W3ThreadRegistry
from doxagent.persistent_runtime_v2.worker_receipts import ReceiptWorker
from tests.test_w3_provider_recovery import fixture


def test_budget(tmp_path):
    now, _, _, _ = fixture(tmp_path)
    published = now[0] - timedelta(seconds=50)
    assert (
        FastLaneConfig().freeze(published, now[0])["deadline_at"]
        == (now[0] + timedelta(seconds=25)).isoformat()
    )
    assert (
        FastLaneConfig(max_age_seconds=55).freeze(published, now[0])["deadline_at"]
        == (now[0] + timedelta(seconds=5)).isoformat()
    )


@pytest.mark.asyncio
async def test_timeout_does_not_wait_or_publish_late_direction():
    release = asyncio.Event()

    async def late():
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return "LONG"

    race = TradeRace(
        {"A": lambda: asyncio.sleep(0, result="NO_TRADE"), "B": late}, remaining=lambda: 0.02
    )
    assert await race.next_results() == [("A", "NO_TRADE")]
    race.acknowledge("A")
    assert isinstance((await asyncio.wait_for(race.next_results(), 1))[0][1], TimeoutError)
    race.acknowledge("B")
    release.set()
    await race.tasks["B"]
    assert race.finished and not race.completed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["recover", "exhaust", "committed", "deadline", "sol", "sdk", "router_limit"]
)
async def test_branch_budget(tmp_path, scenario):
    now, journal, worker, request = fixture(tmp_path)
    registry = W3ThreadRegistry(journal)
    registry.begin_stage("case", "trade_decision")
    deepseek = scenario not in ("sol", "sdk")
    request = request.model_copy(
        update=dict(
            deadline_at=now[0] + timedelta(seconds=25),
            thread_id="original-thread",
            model_provider="dox_openrouter_fast" if deepseek else None,
            model="deepseek/deepseek-v4.1-flash-1017" if deepseek else "gpt-6.2-sol",
        )
    )
    original = worker.run

    async def run(req):
        worker.error = (
            "exceeded retry limit, last status: 429"
            if scenario in ("sdk", "router_limit")
            else "http_status_code=429"
        )
        if worker.calls and scenario != "exhaust":
            worker.error = None
        job = await original(req)
        if scenario == "committed":
            with journal.transaction() as db:
                db.execute("UPDATE runtime_v2_w3_stages SET status='COMMITTED'")
        if scenario == "deadline":
            now[0] = req.deadline_at
        return job

    worker.run = run
    receipt = ReceiptWorker(worker, journal, "race", case_id="case", isolated_provider=True)
    if scenario == "committed":
        with pytest.raises(RuntimeError, match="already committed"):
            await receipt.run(request)
    else:
        job = await receipt.run(request)
        assert (job.status == "succeeded") == (scenario in ("sol", "recover", "router_limit"))
        assert (await receipt.run(request)).job_id == job.job_id
    assert len(worker.calls) == (1 if scenario in ("deadline", "committed", "sdk") else 2)
    assert all(r.deadline_at == request.deadline_at for r in worker.calls)
    if len(worker.calls) == 2:
        assert all(
            r.model_provider == request.model_provider and r.thread_id == request.thread_id
            for r in worker.calls
        )
        assert worker.calls[0].idempotency_key != worker.calls[1].idempotency_key
    assert not journal.values("w3_provider_pause")


@pytest.mark.asyncio
@pytest.mark.parametrize("sol", ["NO_TRADE", "LONG", "failed", "limit"])
async def test_deadline_at_commit_keeps_only_prior_result(tmp_path, monkeypatch, sol):
    from types import SimpleNamespace

    from doxagent.persistent_runtime_v2.fast_execution import FastW3Execution
    from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
    from doxagent.persistent_runtime_v2.w3 import W3Error
    from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from tests.test_fast_lane_live import live_case
    from tests.test_w3_v5_contracts import direction

    service, journal, agent, case, clock = live_case(tmp_path)
    try:
        end = journal.clock() + timedelta(seconds=25)
        case.frozen_inputs["fast_lane"]["deadline_at"] = end.isoformat()
        service.repository.save_case(case)
        execution = W3Execution(service)
        fast = FastW3Execution(execution)
        registry = execution.registry
        registry.begin_stage(case.case_id, "trade_decision")
        records = {}
        for label in ("A", "B"):
            phase = "trade_decision:" + label
            registry.begin_stage(case.case_id, phase)
            record = registry.create_case(
                ticker=case.ticker,
                case_id=case.case_id,
                compatibility="test",
                parent_id="root-" + label,
                accepted_at=journal.clock(),
                stage_key=phase,
            )
            registry.set_thread(record["record_id"], "thread-" + label)
            records[label] = dict(record, thread_id="thread-" + label)

        async def branch(label):
            if label == "A" and sol == "failed":
                raise ValueError("failed")
            if sol == "limit" and label == "B":
                exc = W3Error("rate_limit", "429")
                exc.fast_job_id = "job-B"
                raise exc
            decision = ("NO_TRADE" if sol == "limit" else sol) if label == "A" else "SHORT"
            return W3DirectionDecision.model_validate(direction(decision)), SimpleNamespace(
                job_id="job-" + label, thread_id="thread-" + label
            )

        race = TradeRace({k: lambda k=k: branch(k) for k in ("A", "B")})
        state = dict(race=race, records=records)
        agent._fast_races = {case.case_id: state}
        await asyncio.gather(*race.tasks.values())
        original = TradeOutputService.record_in_transaction

        def cross(*args, **kwargs):
            value = original(*args, **kwargs)
            if sol != "LONG":
                journal.clock = lambda: end
            return value

        monkeypatch.setattr(TradeOutputService, "record_in_transaction", cross)
        monkeypatch.setattr(execution, "_queue_ack", lambda ids: None)
        if sol == "failed":
            with pytest.raises(W3Error, match="Neither branch"):
                fast._consume(case.case_id, state, lambda: list(race.completed))
        else:
            fast._consume(case.case_id, state, lambda: list(race.completed))
            assert registry.stage(case.case_id, "trade_decision")["result_json"]["decision"] == (
                "NO_TRADE" if sol == "limit" else sol
            )
            if sol == "limit":
                assert journal.get("w3_resident_release", "job-B") is True
        assert len(journal.values("trade_intents")) == int(sol == "LONG")
    finally:
        service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [False, True])
async def test_worker_decision_uses_original_runtime(tmp_path, expired):
    from types import SimpleNamespace

    from doxagent.codex_worker.jobs import WorkerJobManager
    from doxagent.codex_worker.schema import WorkerJob
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore

    now, _, _, request = fixture(tmp_path)
    request = request.model_copy(
        update=dict(
            model_provider="dox_openrouter_fast",
            effort="high",
            prompt="{}",
            thread_id="thread",
            model="deepseek/deepseek-v4.1-flash-1017",
            deadline_at=now[0] + timedelta(seconds=-1 if expired else 25),
        )
    )
    workspace = LocalWorkspaceStore(tmp_path / "jobs")
    calls = []

    class Runtime:
        async def start(self, req, root):
            calls.append((req.thread_id, req.model_provider, req.deadline_at))

            async def run():
                return SimpleNamespace(
                    status="completed",
                    thread_id=req.thread_id,
                    turn_id="turn",
                    final_response="{}",
                    telemetry=None,
                )

            return SimpleNamespace(run=run, thread_id=req.thread_id)

    mgr = WorkerJobManager(Runtime(), workspace)
    job = WorkerJob(
        job_id="job", run_id=request.run_id, attempt_id=request.attempt_id, status="queued"
    )
    mgr.store.save(job, request)
    try:
        await mgr._execute(job.job_id, mgr.store.request(job.job_id))
        result = mgr.store.get(job.job_id)
        assert calls == (
            [] if expired else [("thread", "dox_openrouter_fast", request.deadline_at)]
        )
        assert result.status == ("failed" if expired else "succeeded")
        assert result.execution_phase == "SETTLED" and result.infra_recovery_count == 0
        assert not mgr._active and not mgr._handles and not mgr._starting
    finally:
        await mgr.thread_lifecycle.close()
