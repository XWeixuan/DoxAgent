"""Disposable shared-SQLite load probe. Only the repository's test agent and broker are used.

Run from repository root with python -m scripts.ops.fast_lane_contention_probe.
Pass --split to run the broker and execution in a separate process.
Pass --v2 before counts for target entry and a pinned dynamic exit profile.
No external credentials, HTTP, model calls, production database or orders.
"""

import argparse
import asyncio
import json
import multiprocessing
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

from doxagent.persistent_runtime_v2.fast_execution import FastW3Execution
from doxagent.persistent_runtime_v2.fast_race import TradeRace
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner
from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision
from doxagent.persistent_runtime_v2.w3_execution import W3Execution
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.executor import Executor
from doxagent.trade_execution.recovery import storage_busy
from doxagent.trade_execution.repository import ExecutionRepository
from tests.test_target_entry import start as start_target
from tests.test_trade_execution import Broker, Clock, admit, profile
from tests.test_w3_v5_contracts import direction
from tests.test_w3_v5_execution import setup_case


def material(seed, suffix):
    case = seed.model_copy(deep=True, update={"case_id": suffix})
    case.source = seed.source.model_copy(
        update={"source_message_id": suffix, "stream_item_id": suffix}
    )
    return case


def receipt_pair(execution, seed, suffix):
    """Drive durable branch stages, the actual race consumer and Operations enqueue."""
    service = execution.service
    case = material(seed, suffix)
    case.frozen_inputs["fast_lane"] = dict(shadow_only=True, deadline_at=None)
    service.repository.save_case(case)
    registry = execution.registry
    registry.register_trade_bundle(
        case_id=suffix,
        ticker=case.ticker,
        phases=("trade_decision:A", "trade_decision:B"),
        template=None,
        compatibility="",
        frozen={},
        accepted_at=service.journal.clock(),
        create_threads=False,
    )
    state = {"records": {}}
    for label in ("A", "B"):
        phase = "trade_decision:" + label
        row = registry.create_case(
            ticker=case.ticker,
            case_id=suffix,
            compatibility="fixture",
            parent_id=label,
            accepted_at=service.journal.clock(),
            stage_key=phase,
        )
        registry.set_thread(row["record_id"], suffix + label)
        state["records"][label] = dict(row, thread_id=suffix + label)

    async def resolved(label):
        return W3DirectionDecision.model_validate(direction("NO_TRADE")), SimpleNamespace(
            job_id=suffix + label, thread_id=suffix + label
        )

    async def consume():
        race = TradeRace({label: lambda k=label: resolved(k) for label in ("A", "B")})
        state["race"] = race
        service._w3_agent._fast_races[suffix] = state
        await asyncio.gather(*race.tasks.values())
        return race

    race = asyncio.run(consume())
    FastW3Execution(execution)._consume(suffix, state, lambda: list(race.completed))
    assert registry.stage(suffix, "trade_decision")["status"] == "COMMITTED"


@contextmanager
def transaction_probe(rows):
    original = RuntimeJournal.transaction

    @contextmanager
    def measure(self, *args, **kwargs):
        t0 = time.perf_counter()
        with original(self, *args, **kwargs) as db:
            acquired = time.perf_counter()
            yield db
        if kwargs.get("write", True):
            rows.append(
                [
                    round((acquired - t0) * 1000, 4),
                    round((time.perf_counter() - acquired) * 1000, 4),
                ]
            )

    RuntimeJournal.transaction = measure
    try:
        yield
    finally:
        RuntimeJournal.transaction = original


def execution_probe(database, v2, retries):
    clock = Clock()
    repo = ExecutionRepository(RuntimeJournal(database, clock=clock))
    rev = repo.import_profile(profile())
    CapitalLedger(repo).allocate("DU_TEST", "20000", "initial", "fixture")

    def factory(p, **kwargs):
        broker = Broker(p, **kwargs)
        broker.clock = clock
        return broker

    executor = Executor(repo, broker_factory=factory)
    broker = executor.broker(rev)
    if v2:
        start_target(
            (clock, repo, rev, executor, broker),
            name="trade:A",
            config={"exit_strategy": "TBUFFERATR_V2"},
        )
        broker.mode = "fill"
    else:
        admit(repo, rev)
    marks = {}
    get_quote, send = broker.quote, broker.submit

    def quote(*args, **kwargs):
        result = get_quote(*args, **kwargs)
        marks["quote"] = time.perf_counter()
        return result

    def submit(attempt):
        marks["submit"] = time.perf_counter()
        send(attempt)
        marks["callback"] = time.perf_counter()

    broker.quote, broker.submit = quote, submit

    async def settle(job):
        # Include the event drain that the actual execution worker runs alongside
        # step(). A fill can have been spooled under contention on either build.
        delay = 0.005
        for _ in range(20):
            try:
                await executor.step(job)
            except Exception as exc:
                if not storage_busy(exc):
                    raise
                # Re-dispatch the durable job as worker.step does. Never replay submit.
                retries.append((job, delay))
                await asyncio.sleep(delay)
                delay = min(0.2, 2 * delay)
                continue
            delay = 0.005
            executor.drain_events()
            if repo.get("jobs", job)["state"] == "DONE":
                return
            clock.advance()
        raise AssertionError(repo.require("jobs", job))

    def trading():
        out = {}
        for phase in ("entry", "exit"):
            marks.clear()
            began = time.perf_counter()
            asyncio.run(settle("trade:A:" + phase))
            end = time.perf_counter()
            out[phase] = (end - began) * 1000
            out[phase + "_submit"] = (marks["submit"] - began) * 1000
            out[phase + "_settled"] = (end - marks["callback"]) * 1000
            if "quote" in marks:
                out[phase + "_quote"] = (marks["submit"] - marks["quote"]) * 1000
            if phase == "entry":
                lot = repo.require("lots", "trade:A")
                clock.value = clock.value.fromisoformat(lot["scheduled_exit"])
        assert len(broker.sent) == 2 and repo.require("lots", "trade:A")["remaining_qty"] == 0, (
            len(broker.sent),
            repo.require("jobs", "trade:A:exit"),
            repo.require("executions", "trade:A"),
            repo.require("lots", "trade:A"),
        )
        return out

    return executor, trading


def execution_worker(pipe):
    with pipe:
        while (request := pipe.recv()) is not None:
            rows, retries = [], []
            executor, trading = execution_probe(*request, retries)
            try:
                pipe.send("ready")
                if pipe.recv() != "go":
                    raise RuntimeError("invalid barrier")
                cpu = time.process_time()
                with transaction_probe(rows):
                    result = trading()
                pipe.send((result, rows, retries, time.process_time() - cpu))
            finally:
                executor.close()


@contextmanager
def separate_executor():
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=execution_worker, args=(child,))
    process.start()
    child.close()
    try:
        yield parent
    finally:
        if process.is_alive():
            parent.send(None)
        parent.close()
        process.join(timeout=10)
        if process.is_alive():
            process.terminate()
            process.join()
        if process.exitcode:
            raise RuntimeError("execution process failed")


def trial(path, fast_count, *, v2=False, child=None, existing_fast=False):
    if os.environ.get("IBKR_DATA_SOURCES_JSON", "[]").strip() not in ("", "[]"):
        raise ValueError("Run this offline with IBKR_DATA_SOURCES_JSON unset")
    service, journal, agent, seed, _ = setup_case(path, novelty="OLD")
    agent._fast_races = {}
    queue_ms = []
    if child:
        # The production SQL owner is synchronous and must run off the agent event loop.
        agent._journal = journal

        def write_result(callback):
            submitted = time.perf_counter()

            def observed():
                queue_ms.append((time.perf_counter() - submitted) * 1000)
                return callback()

            return CodexW3AgentRunner.write_result(agent, observed)

        agent.write_result = write_result
    execution = W3Execution(service)
    execution.trade(seed)
    old = service.repository.get_case(seed.case_id)
    normal = material(seed, "ordinary")
    normal.w3_trade_decision = None
    service.repository.save_case(normal)
    rows = []

    def burst():
        for i in range(abs(fast_count)):
            if fast_count >= 0:
                receipt_pair(execution, seed, "fast-" + str(i))
            else:
                extra = material(seed, "normal-" + str(i))
                extra.w3_trade_decision = None
                service.repository.save_case(extra)
                execution.trade(extra)

    retries = []
    if child:
        child.send((journal.path, v2))
        assert child.poll(30) and child.recv() == "ready"
        executor = None

        def trading():
            child.send("go")
            if not child.poll(60):
                raise TimeoutError("execution process timed out")
            stats, timings, backoffs, cpu_seconds = child.recv()
            rows.extend(timings)
            retries.extend(backoffs)
            return dict(stats, executor_cpu=cpu_seconds * 1000)
    else:
        executor, trading = execution_probe(journal.path, v2, retries)

    barrier = threading.Barrier(5 if existing_fast else 4)
    elapsed = {}
    work = {
        "trading": trading,
        "operations": lambda: execution.operations(old),
        "normal": lambda: execution.trade(normal),
        "burst": burst,
    }

    if existing_fast:
        work["existing_fast"] = lambda: receipt_pair(execution, seed, "original-fast")

    def run(name):
        barrier.wait(timeout=15)
        begin = time.perf_counter()
        result = work[name]()
        elapsed[name] = (time.perf_counter() - begin) * 1000
        if name == "trading":
            elapsed.update(result)

    try:
        cpu = time.process_time()
        with transaction_probe(rows), ThreadPoolExecutor(max_workers=len(work)) as workers:
            list(workers.map(run, work))
        elapsed["cpu"] = (time.process_time() - cpu) * 1000 + elapsed.get("executor_cpu", 0)
        assert service.repository.get_case(old.case_id).w3_operations_status == "COMMITTED"
        assert service.repository.get_case(normal.case_id).w3_trade_decision
        assert not journal.values("trade_intents")
        wal = Path(str(journal.path) + "-wal")
        return dict(
            fast=fast_count,
            ms=elapsed,
            writes=rows,
            version=2 if v2 else 1,
            retries=retries,
            result_wait_ms=queue_ms,
            wal=wal.stat().st_size if wal.exists() else 0,
        )
    finally:
        if executor:
            executor.close()
        service.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v2", action="store_true")
    parser.add_argument("--existing-fast", action="store_true")
    parser.add_argument("--split", action="store_true")
    parser.add_argument("counts", type=int, nargs="*")
    args = parser.parse_args()
    with separate_executor() if args.split else nullcontext() as pipe:
        for amount in args.counts or [0, 0, 4, 4, 0, 4, 0, 18]:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                print(
                    json.dumps(
                        trial(
                            Path(folder),
                            amount,
                            v2=args.v2,
                            child=pipe,
                            existing_fast=args.existing_fast,
                        )
                    ),
                    flush=True,
                )
