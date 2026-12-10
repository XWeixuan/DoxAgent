"""Repeat the local native-body/Bus/Runtime path with deterministic model boundaries.

The default measures orchestration boundaries; --native includes the existing
physical capsules, READY, SDK and Native with a local deterministic endpoint.
Provider inference and the external publisher-to-callback interval are excluded.
No production data is modified. --ordinary --fast-ready adds one concurrent race.
"""

import argparse
import asyncio
import hashlib
import json
import math
import re
import sys
import threading
import time
from datetime import UTC, datetime
from functools import partial
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from doxagent.content_enrichment.service import ContentEnrichmentHub
from doxagent.message_bus_v2.polling import CaptureIntake
from doxagent.message_bus_v2.schema import PollResult, RawMessageInput
from doxagent.persistent_runtime_v2.coordinator import RuntimeCoordinator
from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
from doxagent.persistent_runtime_v2.message_content import prepare_message_inputs
from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner, W3ExecutionEnvironment
from tests.test_content_enrichment_hub import _setup
from tests.test_lightweight_runtime import light_runtime


def distribution(values):
    values = sorted(values)
    return dict(
        n=len(values),
        **{
            key: round(values[math.ceil(len(values) * p) - 1], 3)
            for key, p in [("p50", 0.5), ("p95", 0.95), ("max", 1)]
        },
    )


async def benchmark(options):
    root = options.root
    root.mkdir(parents=True, exist_ok=True)
    native = json.loads(options.message.read_text(encoding="utf-8-sig"))
    original = native["case"]["source"]
    bus_repo, bus, _, _ = _setup(root / "bus")
    bus.start_ticker("IVA")
    source = bus.require_source("synoptic_prnewswire")
    intake = CaptureIntake(bus)

    class NoFetch:
        async def extract(self, record):
            raise AssertionError("Complete native text must never be fetched again")

    hub = ContentEnrichmentHub(bus_repo, bus, extractor=NoFetch())
    runtime, journal, clock = light_runtime(root / "runtime")
    clock[0] = datetime.now(UTC)
    journal.clock = lambda: datetime.now(UTC)
    runtime._dispatch_effects = True
    runtime.lightweight_w3_sol = True
    runtime.fast_lane_config = FastLaneConfig(
        True, frozenset({"IVA"}), frozenset({source.source_id})
    )
    coordinator = RuntimeCoordinator(
        runtime,
        journal,
        external_delivery=True,
        prepare_case_inputs=partial(prepare_message_inputs, path=bus_repo.path),
    )
    runtime.coordinator = coordinator
    worker = forwarder = None
    if options.native:
        from doxagent.persistent_runtime_v2.schema import W3ContextVersionPin
        from doxagent.persistent_runtime_v2.w3 import W3PreparedContext
        from doxagent.persistent_runtime_v2.w3_execution import W3Execution
        from doxagent.w3_backtest.runner import FrozenContextProvider
        from scripts.verify_fast_lane_models import (
            BudgetForwarder,
            factory,
            install_physical_ready,
            physical_stock,
        )

        wire = root / "wire"
        wire.mkdir(exist_ok=True)
        forwarder = BudgetForwarder(wire, 0, fake=True, model_delay=options.model_delay)
        worker, workspace = factory(root / "worker", forwarder, physical=True)
        prompt_root = Path("prompts/persistent_runtime_v2/w3")
        assets = {
            "w3/" + name: (prompt_root / name).read_text(encoding="utf-8")
            for name in ("trade.md", "operations.md")
        }
        runtime.execution_bundles.publish(
            runtime.prompts,
            assets=assets,
            orchestration_revision=3,
            w3_contract_version=native["contracts"]["w3_contract_version"],
        )
        context = W3PreparedContext(
            version_pin=W3ContextVersionPin(
                running_mode="LIGHTWEIGHT",
                document1_run_id="d1",
                event_library_version=runtime.input_snapshot_loader("IVA").index.version,
            ),
            document1=native["research"]["document1"]["content"],
            document2_publication_state="NOT_APPLICABLE",
            context_cutoffs={"D1": None},
        )
        runtime._w3_agent = CodexW3AgentRunner(
            worker=worker,
            workspace=workspace,
            journal=journal,
            context_provider=FrozenContextProvider(context),
            prompt_root=prompt_root,
            environment=W3ExecutionEnvironment(),
            time_awareness_enabled=True,
            timeout_seconds=300,
        )
        agent = runtime._w3_agent
        agent._wait_v4(install_physical_ready(worker))
        execution = W3Execution(runtime)
        execution.prepare_public("IVA")
        expected = {"ordinary": 6}
        # The production coordinator retries public preparation periodically.
        # This one-shot fixture settles the shared ordinary Root before A's config.
        agent._wait_v4(physical_stock(worker, expected))
        if not options.ordinary or options.fast_ready:
            for branch in ("A", "B"):
                execution.prepare_public("IVA", fast_branch=branch)
            expected.update(fast_sol=1, fast_deepseek=1)
        ready = agent._wait_v4(physical_stock(worker, expected))
        (root / "ready-before.json").write_text(json.dumps(ready))
        serving = None
        loop = agent._loop
        run_async = agent._run_phase
        timings = {}

        async def phase(**kwargs):
            entered = time.perf_counter()
            result, job = await run_async(**kwargs)
            if kwargs["phase"] == "trade_decision":
                case = kwargs["case"]
                label = case.frozen_inputs.get("fast_lane_branch") or "T"
                values = timings.setdefault(case.case_id, {})
                assert label not in values, "A branch was dispatched more than once"
                model = "deepseek/deepseek-v4.1-flash-1017" if label == "B" else "gpt-6.2-sol"
                candidates = [
                    r
                    for r in forwarder.rows
                    if r.get("thread_id") == job.thread_id
                    and r.get("model") == model
                    and r["started"] >= entered
                    and r.get("counted_model_request")
                ]
                if not candidates:
                    candidates = [
                        r
                        for r in forwarder.rows
                        if r.get("model") == model and r["started"] >= entered
                    ]
                values[label] = candidates[0]["started"] if len(candidates) == 1 else entered
                values[label + "_done"] = time.perf_counter()
                values[label + "_observed"] = len(candidates) == 1
                values[label + "_mock_ms"] = (
                    candidates[0].get("elapsed_ms", 0) if len(candidates) == 1 else 0
                )
            return result, job

        agent._run_phase = phase
    else:
        agent = runtime._w3_agent
        loop = asyncio.new_event_loop()
        serving = threading.Thread(target=loop.run_forever)
        serving.start()
        agent._loop, agent._journal, agent._closed = loop, journal, False
        agent._pending_v4, agent._pending_v4_lock = {}, threading.Lock()
        agent._timeout_seconds, agent.environment = 30, W3ExecutionEnvironment()
        agent._wait_v4 = CodexW3AgentRunner._wait_v4.__get__(agent)
        run = agent.run_phase
        timings = {}

        async def phase(**kwargs):
            case = kwargs["case"]
            label = case.frozen_inputs.get("fast_lane_branch") or "T"
            if kwargs["phase"] == "trade_decision":
                values = timings.setdefault(case.case_id, {})
                assert label not in values, "A branch was dispatched more than once"
                values[label] = time.perf_counter()
                await asyncio.sleep(0.01)
            result, job = run(**kwargs)
            job.job_id = case.case_id + ":" + label + ":" + kwargs["phase"]
            if kwargs["phase"] == "w3_template":
                job.thread_id = "root-" + kwargs["record"]["record_id"]
            elif kwargs["phase"] == "trade_decision":
                timings[case.case_id][label + "_done"] = time.perf_counter()
            return result, job

        agent._run_phase = phase
    if options.ordinary:
        bus.start_ticker("MU")
    sample_ticker = "MU" if options.ordinary else "IVA"
    sample_binding = bus_repo.get_binding(sample_ticker + ":" + source.source_id)
    phase_stats = []
    from contextlib import closing

    def resources():
        if not worker:
            return None
        with closing(worker.manager.store.connect()) as db:
            claims = db.execute(
                "SELECT claim_kind,count(*) FROM w3_ready_slots WHERE case_id IS NOT NULL GROUP BY 1"
            ).fetchall()
        pss = 0
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                text = (proc / "smaps_rollup").read_text()
                pss += int(
                    next(line.split()[1] for line in text.splitlines() if line.startswith("Pss:"))
                )
            except (OSError, StopIteration):
                pass
        return dict(
            pool_size=len(worker.manager._runtime.pool),
            claims=dict(claims),
            container_pss_kib=pss,
            cpu_stat=dict(
                line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
            ),
        )

    while time.time() < options.start_at:
        await asyncio.sleep(min(0.5, options.start_at - time.time()))
    before = resources()
    rows = []
    side_task = None
    measured_started = time.perf_counter()
    try:
        for number in range(options.count):
            if options.native and not options.ordinary:
                # Warm-stock benchmark, matching the low-volume production premise.
                agent._wait_v4(physical_stock(worker, expected))
            iteration_started = time.perf_counter()
            clock[0] = datetime.now(UTC)
            padding = " ".join(
                hashlib.sha256(f"{number}:{i}".encode()).hexdigest() for i in range(100)
            )
            body = (
                "SYNTHETIC LATENCY PAYLOAD "
                + padding
                + " "
                + re.sub(r"\s+", " ", original["snapshot"]["body"]).strip()
            )
            message = RawMessageInput(
                external_id="latency-" + str(number),
                title=original["snapshot"]["title"] + f" [isolated {number}]",
                body=body,
                url=original["url"].rstrip("/") + f"/isolated-latency-{number}",
                published_at=clock[0],
                source="PR Newswire",
                publisher_name="PR Newswire",
                metadata=dict(provider="synoptic", isolated_historical_body=True),
                raw_payload=dict(synoptic_complete=True, synoptic_body=escape(body)),
            )
            callback = time.perf_counter()
            identity = "fast-workflow-" + str(number)
            bus_repo.polling.commit(
                bus_repo.polling.prepare(
                    source=source,
                    binding=sample_binding,
                    result=PollResult(messages=[message]),
                    run_id=identity,
                    observed_at=clock[0],
                    bootstrap=False,
                )
            )
            await intake.wait(identity)
            await hub.run_once()
            items = bus.pending_stream("fast-benchmark", sample_ticker, limit=1)
            assert items, "Native body did not publish"
            stream_at = time.perf_counter()
            item = items[0]
            tasks = coordinator.accept_stream(item)
            coordinator.dispatch_realtime(sample_ticker, task_ids=tasks)
            envelope = SourceMessageEnvelope.from_stream_item(item)
            if options.ordinary and options.fast_ready and number == options.count // 2:
                side_source = envelope.model_copy(deep=True)
                side_source.admission_context = None
                side_source.source_message_id += "-concurrent-fast"
                side_source.binding_id = "IVA:" + source.source_id
                side_source.snapshot.ticker = "IVA"
                side_task = asyncio.create_task(
                    asyncio.to_thread(runtime.execute_message, side_source)
                )
            until = time.perf_counter() + 10
            case = None
            while time.perf_counter() < until:
                case = runtime.repository.get_case_by_source(envelope.source_message_id)
                stage = (
                    execution.registry.stage(case.case_id, "trade_decision")
                    if options.native and case
                    else None
                )
                if case and (
                    (stage and stage["status"] == "COMMITTED")
                    if options.ordinary
                    else journal.get("fast_lane_shadow_intents", "trade:" + case.case_id)
                ):
                    break
                await asyncio.sleep(0.001)
            else:
                raise TimeoutError("No shadow intent")
            committed = time.perf_counter()
            while runtime.realtime_w3_active():
                await asyncio.sleep(0.001)
            values = timings[case.case_id]
            labels = ["T"] if options.ordinary else ["A", "B"]
            begin = min(values[k] for k in labels)
            finish = max(values[k + "_done"] for k in labels)
            first_done = min(values[k + "_done"] for k in labels)
            excluded = 0 if options.native else first_done - begin
            if options.native and options.model_delay:
                winner = min(labels, key=lambda k: values[k + "_done"])
                excluded = values[winner + "_mock_ms"] / 1000
            row = dict(
                callback_to_intent_nonmodel_ms=(committed - callback - excluded) * 1000,
                native_body_to_model_boundary_ms=(begin - callback) * 1000,
                capture_to_stream_ms=(stream_at - callback) * 1000,
                send_skew_ms=(abs(values["A"] - values["B"]) * 1000 if len(labels) == 2 else 0),
                first_valid_to_intent_ms=(committed - first_done) * 1000,
                overlapping_model_union_ms=(finish - begin) * 1000,
            )
            if options.native:
                assert all(values[k + "_observed"] for k in labels), (
                    "Native send boundary was not observed"
                )
            rows.append(row)
            bus.commit_stream("fast-benchmark", item)
            if not options.ordinary:
                assert not journal.values("trade_intents")
            await asyncio.sleep(
                max(0, options.interval - (time.perf_counter() - iteration_started))
            )
        if options.native:
            if side_task:
                side_case = await side_task
                assert journal.get("fast_lane_shadow_intents", "trade:" + side_case.case_id)
                phase_stats.append(dict(concurrent_fast_case=side_case.case_id))
            after_stock = agent._wait_v4(physical_stock(worker, expected))
            phase_stats.append(
                dict(
                    ready_after=after_stock,
                    resources_before=before,
                    resources_after=resources(),
                    paid_requests=forwarder.model_count,
                )
            )
            assert forwarder.model_count == 0
        result = dict(
            scope=__doc__,
            native=options.native,
            ordinary=options.ordinary,
            fast_ready=options.fast_ready,
            mock_model_delay_seconds=options.model_delay,
            phase_stats=phase_stats,
            count=len(rows),
            measurement_seconds=time.perf_counter() - measured_started,
            metrics={k: distribution([r[k] for r in rows]) for k in rows[0]},
            rows=rows,
        )
        (root / "result.json").write_text(json.dumps(result, indent=2))
        print(json.dumps({k: v for k, v in result.items() if k != "rows"}), flush=True)
    finally:
        runtime.close()
        if serving is not None:
            loop.call_soon_threadsafe(loop.stop)
            serving.join()
            loop.close()
        if forwarder:
            forwarder.close()
        await intake.close()
        await hub.close()
        await bus.storage.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--message", type=Path, required=True)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--ordinary", action="store_true")
    parser.add_argument("--fast-ready", action="store_true")
    parser.add_argument("--interval", type=float, default=0)
    parser.add_argument(
        "--model-delay",
        type=float,
        default=0,
        help="Mock provider wait; observed duration is excluded from non-model metrics",
    )
    parser.add_argument(
        "--start-at", type=float, default=0, help="Paired isolated comparison wall-clock start"
    )
    asyncio.run(benchmark(parser.parse_args()))
