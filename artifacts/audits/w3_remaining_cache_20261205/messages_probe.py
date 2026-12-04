"""Bounded, direct-endpoint OAuth check. No broker, production workspaces or auth output."""
import asyncio, ctypes, hashlib, json, os, pathlib, shutil, sqlite3, struct, tempfile
import runpy
from datetime import datetime, UTC
from openai_codex import AsyncCodex, CodexConfig, ApprovalMode, Sandbox
from openai_codex.generated.v2_all import ReasoningEffort
from openai_codex._inputs import TextInput
from pydantic import BaseModel
class EmptyResponse(BaseModel):
    pass
from openai_codex.api import _collect_async_turn_result
from doxagent.persistent_runtime_v2.w3_contracts import contract_models, W3_V6_CONTRACT
from doxagent.persistent_runtime_v2.schema import strict_json_schema
from doxagent.persistent_runtime_v2.w3_research_store import W3ResearchStore
from doxagent.persistent_runtime_v2.w3_v6 import scoped_manifest

def emit(kind, **v): print(json.dumps(dict(kind=kind, **v), ensure_ascii=True), flush=True)
def digest(v): return hashlib.sha256(json.dumps(v, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
ACK = dict(decision='NO_TRADE', reason='W3_TEMPLATE_READY', prior_expectation=None, expectation_delta=None)

async def main():
    assert json.loads(pathlib.Path('/opt/doxagent/codex-runtime/manifest.json').read_text())['w3_lean_harness_v1']
    with tempfile.TemporaryDirectory(prefix='w3-boundary-' ) as td:
        root=pathlib.Path(td); home=root/'home'; home.mkdir(); cwd=root/'template'; cwd.mkdir()
        shutil.copy('/audit-auth.json',home/'auth.json'); os.chmod(home/'auth.json',0o600)
        shutil.copy('/audit-models.json',home/'models_cache.json')
        env={'CODEX_HOME':str(home),'HOME':str(root),'PATH':os.environ.get('PATH',''), 'CODEX_ROLLOUT_TRACE_ROOT':str(root/'trace')}
        env.update({k:v for k,v in os.environ.items() if k.lower() in ('http_proxy','https_proxy','all_proxy','no_proxy')})
        env['DOXAGENT_W3_TIME_CONTEXT_FILE']=str(root/'time.json')
        env['DOXAGENT_W3_CACHE_DIAGNOSTICS']='1'
        flags={"experimental_w3_lean_harness":True,"agents.enabled":False,"features.multi_agent":False,"features.multi_agent_v2":False,
            "include_collaboration_mode_instructions":False,"features.apps":False,"include_apps_instructions":False,
            "skills.include_instructions":False,"skills.bundled.enabled":False,"features.skip_host_skill_discovery":True,
            "features.image_generation":False,"features.shell_tool":False,"features.view_image":False,
            "include_environment_context":False,"features.goals":False,"features.sleep_tool":False,
            "tools.experimental_request_user_input.enabled":False,"tools.update_plan.enabled":False,
            "features.send_message_to_user_async":False,"project_doc_max_bytes":0,"experimental_inherit_fork_cache_affinity":True,
            "features.fast_mode":True,"web_search":"live","check_for_update_on_startup":False,
            "mcp_servers.w3_research.command":os.sys.executable,"mcp_servers.w3_research.args":["/audit-research-server.py",str(root/'research')],
            "mcp_servers.w3_research.required":True,"mcp_servers.w3_research.enabled":True,"tool_output_token_limit":8192}
        config=CodexConfig(codex_bin='/opt/doxagent/codex-runtime/codex',cwd=str(cwd),env=env,
            config_overrides=tuple(k+'='+json.dumps(v) for k,v in flags.items()),client_name='doxagent-codex-worker')
        W3ResearchStore(root/'research').initialize()
        trade,ops=contract_models(W3_V6_CONTRACT)
        schema=strict_json_schema(trade.model_json_schema()); ops_schema=strict_json_schema(ops.model_json_schema())
        labels={}; calls=0; origins={}; model_ids=set()
        async def call(t,label,prompt,fmt=schema,model='gpt-6.2-sol',tier='default',timeout=90):
            nonlocal calls
            assert calls<3
            calls+=1
            origin=origins.setdefault(t.id,datetime.now(UTC).isoformat())
            (root/'time.json').write_text(json.dumps(dict(enabled=label not in ('root','operations'),
                case_id=t.id, thread_id=t.id, task_phase='trade_decision', started_at_utc=origin)))
            handle=await t.turn(prompt,model=model,effort=ReasoningEffort.max if model=='gpt-6-luna' else ReasoningEffort.high,
                approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.full_access,turn_service_tier=tier,output_schema=fmt)
            capture=runpy.run_path('/audit-harness.py')['cache_attribution_record']
            async def observed():
                async for notification in handle.stream():
                    if notification.method=='rawResponse/completed':
                        record=capture(getattr(notification.payload,'params',None))
                        if record:
                            model_ids.add(record['response_id'])
                            emit('cache_attribution',label=label,**record)
                            assert len(model_ids)<=3, 'audit model response cap'
                    yield notification
            r=await asyncio.wait_for(_collect_async_turn_result(observed(),turn_id=handle.id),timeout)
            labels[(t.id,r.id)]=label
            value=json.loads(r.final_response or '{}')
            (ops if model=='gpt-6-luna' else trade).model_validate(value)
            emit('result',label=label,thread_id=t.id,turn_id=r.id,status=str(r.status),result=value)
            return value
        base='Work only inside the current run workspace and preserve workspace audit boundaries. For W3, use the frozen business instructions supplied by the template. The current user turn is the authoritative phase input. Do not reread contracts/task/schema unless a real version or input discrepancy requires it. Use configured MCP tools only within their granted capability. Never spawn more than 0 subagents.'
        business=pathlib.Path('/audit-trade.md').read_text()
        async with AsyncCodex(config) as c:
            parent=await c.thread_start(cwd=str(cwd),model='gpt-6.2-sol',base_instructions=base,approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.full_access)
            result=await call(parent,'root',business+'\n\n'+json.dumps(dict(phase='w3_template',instruction='Initialize the frozen trade.md only. Do not evaluate a message, use tools, research a trade, or perform operations. This is a template acknowledgement, not a business decision. Return exactly '+json.dumps(ACK))))
            assert result==ACK
        fixtures=json.loads(pathlib.Path('/audit-coins.json').read_text())
        for layout in ['messages']:
            for i,fixture in enumerate(fixtures):
                async with AsyncCodex(config) as c:
                    path=root/(layout+str(i));path.mkdir()
                    t=await c.thread_fork(parent.id,cwd=str(path),model='gpt-6.2-sol',include_turns=False,config={'experimental_inherit_fork_cache_affinity':True},approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.full_access)
                    body=json.loads(json.dumps(fixture))
                    body['instruction']+=' Cache-layout diagnostic only. Use no tools. Return exactly '+json.dumps(dict(decision='NO_TRADE',reason='cache layout audit',prior_expectation=None,expectation_delta=None))+'.'
                    stable_keys=['ticker','pins','recent_trade','contexts']
                    stable=dict(phase=body['phase'],input={k:body['input'][k] for k in stable_keys})
                    dynamic={**body,'input':{k:v for k,v in body['input'].items() if k not in stable_keys}}
                    stable_text=json.dumps(stable,ensure_ascii=False)
                    dynamic_text=json.dumps(dynamic,ensure_ascii=False)
                    if layout=='concat':prompt=json.dumps(body,ensure_ascii=False)
                    elif layout=='blocks':prompt=[TextInput(text=stable_text),TextInput(text=dynamic_text)]
                    else:
                        await c._client.request('thread/inject_items',dict(threadId=t.id,items=[dict(type='message',role='user',content=[dict(type='input_text',text=stable_text)])]),response_model=EmptyResponse)
                        prompt=dynamic_text
                    emit('layout',label=layout+'_'+str(i),thread_id=t.id,stable_hash=digest(stable_text),stable_chars=len(stable_text),dynamic_chars=len(dynamic_text))
                    await call(t,layout+'_'+str(i),prompt)
        db=sqlite3.connect(str(home/'state_5.sqlite')); count=0; seen=set()
        for tid,path in db.execute('select id,rollout_path from threads'):
            for line in pathlib.Path(path).read_text().splitlines():
                v=json.loads(line)
                if v.get('type')=='token_usage_record':
                    p=v['payload']
                    if p['thread_id']!=tid or p['response_id'] in seen:continue
                    seen.add(p['response_id']);count+=1
                    emit('receipt',label=labels.get((tid,p['turn_id']),'unmapped'),thread_id=tid,response_id=p['response_id'],usage=p['usage'])
        db.close()
        assert count<=3, 'generated response budget exceeded; do not extend this probe'
        if (root/'research/calls.jsonl').exists():
            for line in (root/'research/calls.jsonl').read_text().splitlines():emit('research_call',**json.loads(line))
        lib=ctypes.CDLL('libzstd.so.1');lib.ZSTD_decompressBound.argtypes=[ctypes.c_void_p,ctypes.c_size_t];lib.ZSTD_decompressBound.restype=ctypes.c_ulonglong
        lib.ZSTD_decompress.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_size_t];lib.ZSTD_decompress.restype=ctypes.c_size_t
        for folder in (root/'trace').iterdir():
            refs={}
            def find(v):
                if isinstance(v,dict):
                    if 'request_payload' in v:refs[v['request_payload']['raw_payload_id']]=v
                    for val in v.values():find(val)
                elif isinstance(v,list):
                    for val in v:find(val)
            for line in (folder/'trace.jsonl').read_text().splitlines():find(json.loads(line))
            for shard in (folder/'payloads').glob('*.zst'):
                raw=shard.read_bytes();bound=lib.ZSTD_decompressBound(raw,len(raw));assert bound<32_000_000
                out=ctypes.create_string_buffer(bound);size=lib.ZSTD_decompress(out,bound,raw,len(raw));assert size<=bound;buf=out.raw[:size];off=0
                while off+10<=len(buf):
                    ni,nb=struct.unpack_from('<HQ',buf,off);off+=10;identity=buf[off:off+ni].decode();off+=ni;body=buf[off:off+nb];off+=nb
                    if identity not in refs:continue
                    b=json.loads(body);shapes=[]
                    for item in b.get('input',[]):
                        content=item.get('content',[]);text=''.join(x.get('text','') for x in content if isinstance(x,dict)) if isinstance(content,list) else ''
                        entry=dict(type=item.get('type'),role=item.get('role'),chars=len(text),hash=digest(text),
                            business=text.startswith('# W3'),time_awareness='<w3_time_awareness>' in text,blocks=len(content) if isinstance(content,list) else 0)
                        if item.get('type')=='additional_tools':entry.update(tools=item['tools'],tools_hash=digest(item['tools']))
                        shapes.append(entry)
                    emit('wire',thread_id=refs[identity].get('thread_id'),model=b.get('model'),service_tier=b.get('service_tier'),reasoning=b.get('reasoning'),schema_hash=digest(b.get('text')),cache_key=b.get('prompt_cache_key'),previous_response_id=bool(b.get('previous_response_id')),shapes=shapes)
        emit('done',generated_responses=count)

asyncio.run(main())
