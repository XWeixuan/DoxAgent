"""Bounded, isolated real-model acceptance using existing Runtime and replay helpers.

The forwarding endpoint counts actual HTTP attempts without changing model,
provider, tools or request bodies. It is created only for this test process.
"""

import argparse
import json
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx


class BudgetForwarder:
    def __init__(self, root, limit):
        self.root, self.limit, self.lock = root, limit, threading.Lock()
        self.rows = json.loads((root / 'requests.json').read_text()) if (root / 'requests.json').exists() else []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = b'{"data":[]}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                packet = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                if self.headers.get('Content-Encoding') == 'zstd':
                    import zstandard
                    decoded = zstandard.decompress(packet)
                else:
                    decoded = packet
                body = json.loads(decoded)
                route = 'openrouter' if self.path.startswith('/openrouter/') else 'openai'
                target = ('https://openrouter.ai/api/v1' + self.path.removeprefix('/openrouter')
                          if route == 'openrouter' else 'https://chatgpt.com/backend-api' + self.path.removeprefix('/openai'))
                with owner.lock:
                    if len(owner.rows) >= owner.limit:
                        self.send_error(429, 'isolated test request budget exhausted')
                        return
                    row = dict(sequence=len(owner.rows) + 1, model=body.get('model'), route=route,
                               provider=body.get('provider'), tools=[t.get('type') for t in body.get('tools', [])],
                               service_tier=body.get('service_tier'), sent_at=datetime.now(UTC).isoformat(),
                               started=time.monotonic(), tool_events=[])
                    owner.rows.append(row)
                    owner.save()
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in {'host', 'connection', 'content-length'}}
                event = bytearray()
                try:
                    with httpx.Client(timeout=httpx.Timeout(300, connect=20)) as client:
                        with client.stream('POST', target, headers=headers, content=packet) as response:
                            row['http_status'] = response.status_code
                            self.send_response(response.status_code)
                            self.send_header('Content-Type', response.headers.get('Content-Type', 'text/event-stream'))
                            self.end_headers()
                            for chunk in response.iter_bytes():
                                row.setdefault('first_byte_ms', (time.monotonic() - row['started']) * 1000)
                                self.wfile.write(chunk)
                                self.wfile.flush()
                                event.extend(chunk)
                                while b'\n\n' in event:
                                    frame, _, rest = event.partition(b'\n\n')
                                    event = bytearray(rest)
                                    for line in frame.splitlines():
                                        if not line.startswith(b'data:'):
                                            continue
                                        try:
                                            value = json.loads(line[5:].strip())
                                        except ValueError:
                                            continue
                                        kind = value.get('type', '')
                                        item = value.get('item', {})
                                        if 'search' in kind or 'search' in item.get('type', ''):
                                            row['tool_events'].append(dict(type=kind, item=item))
                                        if kind in {'response.completed', 'response.failed', 'response.incomplete'}:
                                            terminal = value.get('response', {})
                                            row.update(response_id=terminal.get('id'), response_status=terminal.get('status'),
                                                       usage=terminal.get('usage'), error=terminal.get('error'))
                                            row['output_types'] = [x.get('type') for x in terminal.get('output', [])]
                                            row['annotations'] = [a for x in terminal.get('output', [])
                                                for c in x.get('content', []) for a in c.get('annotations', [])]
                            if response.status_code >= 400:
                                row['error_body'] = event.decode(errors='replace')[:2000]
                except Exception as exc:
                    row['transport_error'] = type(exc).__name__ + ': ' + str(exc)
                finally:
                    row['elapsed_ms'] = (time.monotonic() - row['started']) * 1000
                    with owner.lock:
                        owner.save()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def save(self):
        (self.root / 'requests.json').write_text(json.dumps(self.rows, ensure_ascii=False, indent=2))

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def factory(root, forwarder):
    from openai_codex import AsyncCodex

    from doxagent.codex_worker.schema import W3PrepareRequest
    from doxagent.w3_backtest.runner import local_worker
    worker, workspace = local_worker(root, time_awareness_enabled=True)
    runtime = worker.manager._runtime.runtime
    config = replace(runtime._config, config_overrides=runtime._config.config_overrides + (
        'chatgpt_base_url=' + json.dumps(forwarder.url + '/openai'),
        'model_providers.openai.supports_websockets=false',
        'model_providers.openai.request_max_retries=0',
        'model_providers.openai.stream_max_retries=0',
    ))
    runtime._config = config
    runtime._time_control.config = config
    runtime._client = AsyncCodex(config)
    worker.manager.thread_lifecycle.transport.config = config

    def redirected(function):
        async def invoke(*args, **kwargs):
            if kwargs.get('model_provider') == 'dox_openrouter_fast':
                kwargs.setdefault('config', {})['model_providers.dox_openrouter_fast.base_url'] = forwarder.url + '/openrouter'
            return await function(*args, **kwargs)
        return invoke
    for method in ('thread_start', 'thread_resume', 'thread_fork'):
        setattr(runtime._client, method, redirected(getattr(runtime._client, method)))

    async def claim(request):
        # Existing replay helper hard-codes Research=true/Web=disabled. This
        # isolated projection uses the real branch profile, without changing production.
        configuration = worker.ready_configs[request['parent_thread_id']]
        run_id = 'w3-ready-replay-' + request['record_id']
        worker.manager._workspaces.materialize_case(run_id, {}, configuration['instructions'])
        prepared = await worker.client.prepare_thread(W3PrepareRequest(
            operation_key='w3-fork:' + request['record_id'], record_id=request['record_id'],
            source_case_id=request['case_id'], parent_thread_id=request['parent_thread_id'],
            run_id=run_id, attempt_id='prepared', research_pack_id='', reference_pack_id='',
            case_overlay_sha='isolated', cutoff_at=datetime.now(UTC),
            capability_contract_version=configuration['w3_entry_version'],
            profile={**request['profile'], 'ticker': 'IVA', 'data_mcp_enabled': 'false',
                     'research_assets_mcp_enabled': request['profile'].get('research_assets_mcp_enabled', 'true'),
                     'w3_harness_profile': configuration.get('w3_harness_profile'),
                     'w3_entry_version': configuration['w3_entry_version'], 'web_search_mode': 'live'}))
        return {**prepared, 'run_id': run_id}
    worker.claim_w3_ready = claim
    return worker, workspace


def run(options):
    from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
    from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope, W3ContextVersionPin
    from doxagent.persistent_runtime_v2.w3 import (
        CodexW3AgentRunner,
        W3ExecutionEnvironment,
        W3PreparedContext,
    )
    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from doxagent.w3_backtest.runner import FrozenContextProvider
    from tests.test_lightweight_runtime import light_runtime

    root = options.root
    root.mkdir(parents=True, exist_ok=True)
    forwarder = BudgetForwarder(root, options.limit)
    worker, workspace = factory(root / 'worker', forwarder)
    runtime, journal, clock = light_runtime(root / 'runtime')
    native = json.loads(options.message.read_text(encoding='utf-8-sig'))
    original = native['case']
    clock[0] = datetime.fromisoformat(original['created_at'])
    context = W3PreparedContext(version_pin=W3ContextVersionPin(
        running_mode='LIGHTWEIGHT', document1_run_id='d1', event_library_version=runtime.input_snapshot_loader('IVA').index.version),
        document1=native['research']['document1']['content'],
        document2_publication_state='NOT_APPLICABLE', context_cutoffs={'D1': None})
    prompt_root = Path('prompts/persistent_runtime_v2/w3')
    assets = {'w3/' + name: (prompt_root / name).read_text(encoding='utf-8')
              for name in ('trade.md', 'operations.md')}
    runtime.execution_bundles.publish(runtime.prompts, assets=assets, orchestration_revision=3,
                                      w3_contract_version=native['contracts']['w3_contract_version'])
    runtime._w3_agent = CodexW3AgentRunner(worker=worker, workspace=workspace,
        context_provider=FrozenContextProvider(context), prompt_root=prompt_root,
        journal=journal, environment=W3ExecutionEnvironment(), timeout_seconds=300,
        workspace_namespace='fast-isolated-acceptance')
    runtime.fast_lane_config = FastLaneConfig(True, frozenset({'IVA'}),
                                             frozenset({original['source']['source_id']}))
    try:
        execution = W3Execution(runtime)
        for label in ('A', 'B'):
            execution.prepare_public('IVA', fast_branch=label)
        source = SourceMessageEnvelope.model_validate(original['source'])
        case = runtime.execute_message(source)
        if options.web_probe:
            from doxagent.codex_worker.schema import WorkerRunRequest
            from doxagent.persistent_runtime_v2.fast_lane import branch_case
            from doxagent.persistent_runtime_v2.journal import digest
            branch = branch_case(case, 'B')
            _, new_entry, compatibility, layout = execution._thread_signature(branch)
            template = execution.registry.find_ready_template(digest([None if new_entry else 'IVA', compatibility, layout]), compatibility)
            profile = runtime._w3_agent._ready_configuration(branch, template)['profile']
            async def probe():
                prepared = await worker.claim_w3_ready(dict(case_id=case.case_id+'-web',record_id=case.case_id+'-web',
                    parent_thread_id=template['thread_id'],profile=profile))
                request=WorkerRunRequest(workflow_version='persistent_runtime_w3_v1',research_lane='persistent_runtime',
                    run_id=prepared['run_id'],ticker='IVA',node='persistent_runtime_w3',agent_role='w3_duty_trading_expert',
                    attempt_id='web-probe',thread_id=prepared['thread_id'],task_phase='trade_decision',
                    model='deepseek/deepseek-v4.1-flash-1017',model_provider='dox_openrouter_fast',effort='high',
                    read_only=True,data_mcp_enabled=False,research_assets_mcp_enabled=False,
                    web_search_mode='live',w3_harness_profile='w3-lean-v2',w3_entry_version='w3-entry-v6',
                    timeout_seconds=180,allow_subagents=False,max_subagents=0,
                    prompt='This is an isolated Web capability probe, not a trading case. Execute Web Search now for the latest FDA Inventiva lanifibranor NATiV3 announcement. Use the search result and give its actual URL and publication date in reason. Return the inherited four fields with decision NO_TRADE. Do not answer from memory or claim a search you did not execute.',
                    output_schema=case.frozen_inputs['w3_contracts']['w3_trade_schema'])
                job=await worker.run(request)
                (root/'web-result.json').write_text(job.model_dump_json(indent=2))
                print(json.dumps(dict(web_probe_status=job.status,output=job.final_response,error=job.error_message)),flush=True)
                return job
            runtime._w3_agent._wait_v4(probe())
        started = time.monotonic()
        runtime.dispatch_pending_effects()
        deadline = time.monotonic() + 600
        first = None
        while time.monotonic() < deadline:
            outputs = journal.values('fast_lane_shadow_intents')
            if outputs and first is None:
                first = (time.monotonic() - started) * 1000
                print(json.dumps(dict(first_intent_ms=first)), flush=True)
            stages = [execution.registry.stage(case.case_id, 'trade_decision:' + k) for k in ('A', 'B')]
            if all(s and (s.get('result_json') or s['status'] == 'FAILED') for s in stages) and not runtime.realtime_w3_active():
                break
            time.sleep(.02)
        else:
            raise TimeoutError('isolated race did not settle')
        runtime.process_pending_effects()
        saved = runtime.repository.get_case(case.case_id)
        result = dict(case_id=case.case_id, first_intent_ms=first,
                      total_ms=(time.monotonic()-started)*1000,
                      decision=saved.w3_trade_decision, operations_status=saved.w3_operations_status,
                      branches=[execution.registry.stage(case.case_id, 'trade_decision:' + k) for k in ('A', 'B')],
                      shadow_intents=journal.values('fast_lane_shadow_intents'),
                      ordinary_intents=journal.values('trade_intents'), paid_requests=len(forwarder.rows))
        (root / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps({k:v for k,v in result.items() if k not in {'branches','shadow_intents','ordinary_intents'}}, ensure_ascii=False), flush=True)
        assert not result['ordinary_intents']
        assert all(s.get('result_json') for s in result['branches']), result['branches']
    finally:
        runtime.close()
        forwarder.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--message', type=Path, required=True)
    parser.add_argument('--limit', type=int, default=14)
    parser.add_argument('--web-probe', action='store_true')
    arguments = parser.parse_args()
    run(arguments)
