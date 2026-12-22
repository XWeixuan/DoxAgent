"""One isolated, real Sol High/default Web-capability turn; no business output sink."""
import asyncio
import json
import os
import shutil
from pathlib import Path

from openai_codex import CodexConfig
from doxagent.codex_worker.schema import WorkerRunRequest
from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
from doxagent.settings import DoxAgentSettings


async def main():
    home=Path('/tmp/nwd-home');home.mkdir()
    shutil.copyfile('/run/nwd-auth.json',home/'auth.json')
    os.environ['CODEX_HOME']=str(home)
    root=Path('/tmp/nwd-work');root.mkdir()
    runtime=OpenAICodexRuntime(config=CodexConfig(
        codex_bin='/opt/doxagent/codex-runtime/codex',env={'CODEX_HOME':str(home)},
        config_overrides=('features.plugins=false','features.memories=false')),
        capability_secret='nwd-isolated-probe',settings=DoxAgentSettings(_env_file=None),
        container_isolated=True)
    request=WorkerRunRequest(workflow_version='persistent_runtime_w3_v1',research_lane='persistent_runtime',
        run_id='nwd-web-capability',ticker='NWD',node='persistent_runtime_w3',
        agent_role='w3_duty_trading_expert',attempt_id='web',task_phase='trade_decision',
        model='gpt-6.2-sol',effort='high',w3_service_tier='default',read_only=True,
        web_search_mode='live',data_mcp_enabled=False,research_assets_mcp_enabled=False,
        w3_harness_profile='w3-lean-v2',w3_entry_version='w3-entry-v6',
        allow_subagents=False,max_subagents=0,timeout_seconds=120,
        prompt='This is a tool-capability test, not a trading case. You have no internal research. '
        'You MUST make an actual Web Search tool call to find the official Nasdaq Trader Symbol '
        'Directory Definitions page, then open/read that page. Return NO_TRADE; put the verified '
        'two listed-security filenames and the direct source URL in reason. Do not use internal '
        'research, account or trading tools. If no web tool exists, explicitly say WEB_UNAVAILABLE.',
        output_schema={'type':'object','properties':{'decision':{'type':'string','enum':['NO_TRADE']},
            'reason':{'type':'string'},'prior_expectation':{'type':'null'},'expectation_delta':{'type':'null'}},
            'required':['decision','reason','prior_expectation','expectation_delta'],'additionalProperties':False})
    try:
        await runtime.initialize()
        result=await asyncio.wait_for((await runtime.start(request,root)).run(),135)
        calls=[];returns=[]
        for p in home.glob('sessions/**/*.jsonl'):
            for line in p.read_text().splitlines():
                try:r=json.loads(line);v=r.get('payload',{})
                except ValueError:continue
                if v.get('type') in {'function_call','web_search_call'}:
                    calls.append({'type':v.get('type'),'name':v.get('name'),'action':v.get('action')})
                if v.get('type') in {'function_call_output','web_search_call'}:
                    returns.append(str(v.get('output',v.get('status','')))[:300])
        print(json.dumps({'status':result.status,'answer':result.final_response,'calls':calls,
            'tool_results':returns,'telemetry':result.telemetry.model_dump(mode='json') if result.telemetry else None,
            'research_mcp':False,'ordinary_case':False,'service_tier':'default','real_turns':1}),flush=True)
    finally:await runtime.close()


asyncio.run(main())
