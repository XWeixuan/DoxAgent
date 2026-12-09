"""Zero-paid Native/SDK contract probe; run in an isolated Linux container."""

import argparse
import asyncio
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from openai_codex import CodexConfig

from doxagent.codex_worker.schema import WorkerRunRequest
from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
from doxagent.settings import DoxAgentSettings


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(body)
        answer = json.dumps(dict(decision='NO_TRADE', reason='offline contract probe',
                                 prior_expectation=None, expectation_delta=None))
        identity = uuid4().hex
        item = dict(id='msg_' + identity, type='message', role='assistant', status='completed',
                    content=[dict(type='output_text', text=answer, annotations=[])])
        response = dict(id='resp_' + identity, object='response', status='completed',
                        model=body['model'], output=[item], usage=dict(input_tokens=100,
                        output_tokens=10, total_tokens=110))
        events = [('response.created', dict(response={'id': response['id']})),
                  ('response.output_item.added', dict(output_index=0, item={**item, 'content': []})),
                  ('response.output_text.delta', dict(item_id=item['id'], output_index=0,
                                                     content_index=0, delta=answer)),
                  ('response.output_item.done', dict(output_index=0, item=item)),
                  ('response.completed', dict(response=response))]
        packet = ''.join('event: ' + kind + '\ndata: ' + json.dumps(dict(type=kind, **payload))
                         + '\n\n' for kind, payload in events).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(packet)))
        self.end_headers()
        self.wfile.write(packet)


async def verify(binary, *, profile_only=False):
    with tempfile.TemporaryDirectory(prefix='fast-native-') as directory:
        root = Path(directory)
        home, workspace = root / 'home', root / 'workspace'
        home.mkdir()
        workspace.mkdir()
        # A legacy binary may test metadata resolution, never the new transport.
        if profile_only:
            native = root / 'native'
            native.mkdir()
            (native / 'codex').symlink_to(binary)
            (native / 'codex-code-mode-host').symlink_to(binary.with_name('codex-code-mode-host'))
            manifest = json.loads(binary.with_name('manifest.json').read_bytes())
            manifest['fast_lane_openrouter_v1'] = True
            (native / 'manifest.json').write_text(json.dumps(manifest))
            binary = native / 'codex'
        server = ThreadingHTTPServer(('127.0.0.1', 0), Endpoint)
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = CodexConfig(codex_bin=str(binary), env={
            'CODEX_HOME': str(home), 'OPENROUTER_API_KEY': 'offline-dummy',
            'OPENAI_API_KEY': 'offline-dummy',
        }, config_overrides=('features.memories=false', 'features.plugins=false',
                             'features.multi_agent=false'))
        runtime = OpenAICodexRuntime(config=config, capability_secret='offline-only',
                    settings=DoxAgentSettings(_env_file=None), container_isolated=True)
        start, resume, fork = (runtime._client.thread_start, runtime._client.thread_resume,
                               runtime._client.thread_fork)

        def redirected(function):
            async def invoke(*args, **kwargs):
                cfg = kwargs.setdefault('config', {})
                if kwargs.get('model_provider')=='dox_openrouter_fast':
                    cfg['model_providers.dox_openrouter_fast.base_url'] = f'http://127.0.0.1:{server.server_port}/v1'
                cfg.update({'model_providers.offline_sol.name':'Offline ordinary control',
                    'model_providers.offline_sol.base_url':f'http://127.0.0.1:{server.server_port}/v1',
                    'model_providers.offline_sol.wire_api':'responses',
                    'model_providers.offline_sol.requires_openai_auth':False,
                    'model_providers.offline_sol.supports_websockets':False,
                    'model_providers.offline_sol.capabilities.external_web_access':True})
                return await function(*args, **kwargs)
            return invoke

        runtime._client.thread_start = redirected(start)
        runtime._client.thread_resume = redirected(resume)
        runtime._client.thread_fork = redirected(fork)
        request = WorkerRunRequest(workflow_version='persistent_runtime_w3_v1',
            research_lane='persistent_runtime', run_id='offline', ticker='IVA',
            node='persistent_runtime_w3', agent_role='w3_duty_trading_expert', attempt_id='root',
            prompt='Return only the four-field JSON decision; this is an offline transport probe.',
            output_schema={'type': 'object', 'properties': {'decision': {'type': 'string'}}},
            task_phase='w3_template', model='deepseek/deepseek-v4.1-flash-1017',
            model_provider='dox_openrouter_fast', effort='high', read_only=True,
            data_mcp_enabled=False, research_assets_mcp_enabled=False, web_search_mode='live',
            w3_harness_profile='w3-lean-v2', w3_entry_version='w3-entry-v6',
            allow_subagents=False, max_subagents=0)
        try:
            await runtime.initialize()
            handle = await runtime.start(request, workspace)
            result = await asyncio.wait_for(handle.run(), 30)
            assert result.status == 'completed', result.error_message
            assert json.loads(result.final_response)['decision'] == 'NO_TRADE'
            child_request = request.model_copy(update=dict(attempt_id='child', task_phase='trade_decision'))
            child = await runtime.prepare_fork(child_request, workspace, result.thread_id)
            handle = await runtime.start(child_request.model_copy(update={'thread_id': child}), workspace)
            result = await asyncio.wait_for(handle.run(), 30)
            assert result.status == 'completed', result.error_message
            assert len(server.requests) == 2
            rows = []
            for body in server.requests:
                tools = [t['type'] for t in body.get('tools', [])]
                assert body['model'] == request.model
                assert not any('mcp' in str(t).lower() or 'exec' in str(t).lower()
                               for t in body.get('tools', [])), tools
                if not profile_only:
                    assert body['provider'] == dict(only=['baseten/fast'], allow_fallbacks=False)
                    assert tools == ['openrouter:web_search'], tools
                    assert not any(k in body for k in ('text', 'include', 'prompt_cache_key', 'service_tier'))
                else:
                    assert tools == ['web_search'], tools
                rows.append(dict(model=body['model'], tools=tools,
                                 provider=body.get('provider'), reasoning=body.get('reasoning')))
            ordinary = request.model_copy(update=dict(model='gpt-6.2-sol',model_provider='offline_sol',w3_service_tier='default'))
            handle = await runtime.start(ordinary, workspace)
            result = await asyncio.wait_for(handle.run(), 30)
            assert result.status=='completed', result.error_message
            body=server.requests[-1]
            assert body['model']=='gpt-6.2-sol' and 'provider' not in body
            assert 'text' in body  # ordinary structured-output transport remains untouched
            print(json.dumps(dict(passed=True, ordinary_after_deepseek=True, profile_only=profile_only, paid_requests=0,
                                  root_and_fork_requests=rows)), flush=True)
        finally:
            await runtime.close()
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, default=Path('/native/codex'))
    parser.add_argument('--profile-only', action='store_true')
    options = parser.parse_args()
    asyncio.run(verify(options.binary, profile_only=options.profile_only))
