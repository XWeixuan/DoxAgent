"""Repeat the local native-body/Bus/Runtime path with deterministic model boundaries.

This measures local orchestration, not provider latency, physical READY or the
external publisher-to-callback interval. No production files or network calls.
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
    return dict(n=len(values), **{key: round(values[math.ceil(len(values)*p)-1], 3)
                                for key, p in [('p50', .5), ('p95', .95), ('max', 1)]})


async def benchmark(options):
    root = options.root
    root.mkdir(parents=True, exist_ok=True)
    native = json.loads(options.message.read_text(encoding='utf-8-sig'))
    original = native['case']['source']
    bus_repo, bus, _, _ = _setup(root / 'bus')
    bus.start_ticker('IVA')
    source = bus.require_source('synoptic_prnewswire')
    binding = bus_repo.get_binding('IVA:synoptic_prnewswire')
    intake = CaptureIntake(bus)

    class NoFetch:
        async def extract(self, record):
            raise AssertionError('Complete native text must never be fetched again')

    hub = ContentEnrichmentHub(bus_repo, bus, extractor=NoFetch())
    runtime, journal, clock = light_runtime(root / 'runtime')
    clock[0] = datetime.now(UTC)
    journal.clock = lambda: datetime.now(UTC)
    runtime._dispatch_effects = True
    runtime.fast_lane_config = FastLaneConfig(True, frozenset({'IVA'}), frozenset({source.source_id}))
    coordinator = RuntimeCoordinator(runtime, journal, external_delivery=True,
        prepare_case_inputs=partial(prepare_message_inputs, path=bus_repo.path))
    runtime.coordinator = coordinator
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
        case = kwargs['case']
        label = case.frozen_inputs.get('fast_lane_branch')
        if kwargs['phase'] == 'trade_decision':
            values=timings.setdefault(case.case_id, {})
            assert label not in values, 'A branch was dispatched more than once'
            values[label] = time.perf_counter()
            await asyncio.sleep(.01)  # Excluded union of emulated provider intervals.
        result, job = run(**kwargs)
        job.job_id = case.case_id + ':' + str(label) + ':' + kwargs['phase']
        if kwargs['phase'] == 'w3_template':
            job.thread_id = 'root-' + kwargs['record']['record_id']
        elif kwargs['phase'] == 'trade_decision':
            timings[case.case_id][label + '_done'] = time.perf_counter()
        return result, job

    agent._run_phase = phase
    rows = []
    try:
        for number in range(options.count):
            clock[0] = datetime.now(UTC)
            padding=' '.join(hashlib.sha256(f'{number}:{i}'.encode()).hexdigest() for i in range(100))
            body = 'SYNTHETIC LATENCY PAYLOAD '+padding+' '+re.sub(r'\s+', ' ', original['snapshot']['body']).strip()
            message = RawMessageInput(external_id='latency-' + str(number),
                title=original['snapshot']['title'] + f' [isolated {number}]', body=body,
                url=original['url'].rstrip('/') + f'/isolated-latency-{number}', published_at=clock[0],
                source='PR Newswire', publisher_name='PR Newswire',
                metadata=dict(provider='synoptic', isolated_historical_body=True),
                raw_payload=dict(synoptic_complete=True, synoptic_body=escape(body)))
            callback = time.perf_counter()
            identity = 'fast-workflow-' + str(number)
            bus_repo.polling.commit(bus_repo.polling.prepare(source=source, binding=binding,
                result=PollResult(messages=[message]), run_id=identity, observed_at=clock[0], bootstrap=False))
            await intake.wait(identity)
            await hub.run_once()
            items = bus.pending_stream('fast-benchmark', 'IVA', limit=1)
            assert items, 'Native body did not publish'
            stream_at = time.perf_counter()
            item = items[0]
            tasks = coordinator.accept_stream(item)
            coordinator.dispatch_realtime('IVA', task_ids=tasks)
            envelope = SourceMessageEnvelope.from_stream_item(item)
            until = time.perf_counter() + 10
            case = None
            while time.perf_counter() < until:
                case = runtime.repository.get_case_by_source(envelope.source_message_id)
                if case and journal.get('fast_lane_shadow_intents', 'trade:' + case.case_id):
                    break
                await asyncio.sleep(.001)
            else:
                raise TimeoutError('No shadow intent')
            committed = time.perf_counter()
            while runtime.realtime_w3_active():
                await asyncio.sleep(.001)
            values = timings[case.case_id]
            begin, finish = min(values['A'], values['B']), max(values['A_done'], values['B_done'])
            first_done = min(values['A_done'], values['B_done'])
            row = dict(callback_to_intent_nonmodel_ms=(committed-callback-(first_done-begin))*1000,
                       native_body_to_model_boundary_ms=(begin-callback)*1000,
                       capture_to_stream_ms=(stream_at-callback)*1000,
                       send_skew_ms=abs(values['A']-values['B'])*1000,
                       first_valid_to_intent_ms=(committed-first_done)*1000,
                       overlapping_model_union_ms=(finish-begin)*1000)
            rows.append(row)
            bus.commit_stream('fast-benchmark', item)
            assert not journal.values('trade_intents')
        result = dict(scope=__doc__, count=len(rows), metrics={k:distribution([r[k] for r in rows]) for k in rows[0]}, rows=rows)
        (root / 'result.json').write_text(json.dumps(result, indent=2))
        print(json.dumps({k:v for k,v in result.items() if k!='rows'}), flush=True)
    finally:
        runtime.close()
        loop.call_soon_threadsafe(loop.stop)
        serving.join()
        loop.close()
        await intake.close()
        await hub.close()
        await bus.storage.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--message', type=Path, required=True)
    parser.add_argument('--count', type=int, default=100)
    asyncio.run(benchmark(parser.parse_args()))
