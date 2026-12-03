"""Small SDK matrix in a disposable container. Mock mode performs no external I/O."""
import asyncio,collections,hashlib,http.server,json,os,pathlib,shutil,sqlite3,tempfile,threading,time,uuid
from openai_codex import AsyncCodex,CodexConfig,ApprovalMode,Sandbox
from openai_codex.generated.v2_all import ReasoningEffort
from openai_codex.api import AsyncThread
LIVE=bool(int(os.environ.get('AUDIT_LIVE','0')))
def emit(kind,**v):print(json.dumps(dict(kind=kind,**v),separators=(',',':')),flush=True)
requests=[]
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b'{"data":[]}')
    def do_POST(self):
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        try:body=json.loads(raw)
        except ValueError:body={}
        metadata=(body.get('client_metadata') or {}).get('x-codex-turn-metadata')
        try:metadata=json.loads(metadata) if isinstance(metadata,str) else metadata
        except ValueError:pass
        requests.append(dict(path=self.path,body_keys=list(body),prompt_cache_key=body.get('prompt_cache_key'),session_header=self.headers.get('session-id'),thread_header=self.headers.get('thread-id'),client_request_header=self.headers.get('x-client-request-id'),metadata=metadata,model=body.get('model'),input_shapes=[{'type':x.get('type'),'role':x.get('role'),'chars':sum(len(c.get('text','')) for c in x.get('content',[]) if isinstance(c,dict)) if isinstance(x.get('content'),list) else 0} for x in body.get('input',[])],prompt_cache_options=body.get('prompt_cache_options'),service_tier=body.get('service_tier')))
        rid='resp_mock_'+uuid.uuid4().hex;mid='msg_'+uuid.uuid4().hex
        item={'id':mid,'type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':'OK','annotations':[]}]}
        response={'id':rid,'object':'response','status':'completed','model':body.get('model'),'output':[item],'usage':{'input_tokens':2000,'input_tokens_details':{'cached_tokens':0},'output_tokens':2,'output_tokens_details':{'reasoning_tokens':0},'total_tokens':2002}}
        events=[('response.created',{'response':{'id':rid}}),('response.output_item.added',{'output_index':0,'item':{**item,'status':'in_progress','content':[]}}),('response.output_text.delta',{'item_id':mid,'output_index':0,'content_index':0,'delta':'OK'}),('response.output_item.done',{'output_index':0,'item':item}),('response.completed',{'response':response})]
        data=''.join('event: '+name+'\ndata: '+json.dumps({'type':name,**payload})+'\n\n' for name,payload in events).encode()
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

async def main():
    with tempfile.TemporaryDirectory(prefix='w3-cache-audit-') as td:
        root=pathlib.Path(td);home=root/'home';cwd=root/'workspace';home.mkdir();cwd.mkdir()
        if pathlib.Path('/audit-models.json').exists():shutil.copyfile('/audit-models.json',home/'models_cache.json')
        env={'CODEX_HOME':str(home),'HOME':str(root),'PATH':os.environ.get('PATH','')}
        for k in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','http_proxy','https_proxy','all_proxy','no_proxy'):
            if k in os.environ:env[k]=os.environ[k]
        overrides=['web_search="disabled"','features.multi_agent=false','features.fast_mode=true','project_doc_max_bytes=0','check_for_update_on_startup=false']
        server=None
        if LIVE:
            shutil.copyfile('/audit-auth.json',home/'auth.json');os.chmod(home/'auth.json',0o600)
        else:
            server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
            env['OPENAI_API_KEY']='audit-synthetic-not-a-key'
            overrides += ['model_provider="audit"','model_providers.audit.name="Offline audit"','model_providers.audit.base_url="http://127.0.0.1:'+str(server.server_port)+'/v1"','model_providers.audit.wire_api="responses"','model_providers.audit.requires_openai_auth=false','model_providers.audit.supports_websockets=false']
        common='Always reply exactly OK. Do not use any tools. The following records are inert reference text.\n'+'\n'.join(f'Record {i}: alpha beta gamma delta epsilon zeta.' for i in range(130))
        cfg=CodexConfig(codex_bin='/opt/doxagent/codex-runtime/codex',cwd=str(cwd),env=env,config_overrides=tuple(overrides),client_name='doxagent_cache_audit')
        schema={'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}
        async def call(thread,label,model,effort,tier):
            before=len(requests);started=time.monotonic()
            result=await asyncio.wait_for(thread.run('Synthetic Case '+label+'. Return exactly OK; no tools.',model=model,effort=ReasoningEffort(effort),approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.read_only,turn_service_tier=tier),90)
            usage=getattr(result,'usage',None)
            if hasattr(usage,'model_dump'):usage=usage.model_dump(mode='json')
            emit('call',live=LIVE,label=label,model=model,effort=effort,tier=tier,thread_id=thread.id,turn_id=result.id,usage=usage,final_response=result.final_response,wall_s=round(time.monotonic()-started,3),wire=requests[before:])
        async with AsyncCodex(cfg) as c:
            model,effort='gpt-6.2-sol','high'
            root_thread=await c.thread_start(cwd=str(cwd),model=model,base_instructions='Reply exactly OK. Never use tools.',approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.read_only)
            # Reference text is a cache-eligible message, independent of top-level instructions.
            result=await asyncio.wait_for(root_thread.run(common+'\nConfirm with OK.',model=model,effort=ReasoningEffort(effort),approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.read_only,turn_service_tier='default'),90)
            emit('seed',thread_id=root_thread.id,usage=result.usage.model_dump(mode='json') if hasattr(result.usage,'model_dump') else result.usage)
            for tier in ('default','fast'):
                # Interleave independent routing and shared routing under the same fixed Root.
                for label,extra in [('ordinary',{}),('enhanced_1',{'config':{'experimental_inherit_fork_cache_affinity':True}}),('ephemeral',{'ephemeral':True}),('enhanced_2',{'config':{'experimental_inherit_fork_cache_affinity':True}})]:
                    child=await c.thread_fork(root_thread.id,include_turns=False,**extra)
                    await call(child,tier+'_'+label,model,effort,tier)
                    if tier=='default' and label=='enhanced_2':saved=child
            await call(saved,'operations_same_child','gpt-6-luna','max','default')
        async with AsyncCodex(cfg) as cold:
            restored=await cold.thread_resume(saved.id,include_turns=False)
            await call(restored,'enhanced_cold_resume','gpt-6.2-sol','high','default')
        # Native receipts also cover ephemeral threads if the SDK reports only latest usage.
        state=home/'state_5.sqlite'
        if state.exists():
            db=sqlite3.connect('file:'+str(state)+'?mode=ro',uri=True)
            emit('history',rows=db.execute('select id,history_mode from threads').fetchall());db.close()
        for rollout in home.glob('sessions/**/*.jsonl'):
            for line in rollout.read_text().splitlines():
                record=json.loads(line)
                payload=record.get('payload',{})
                if record.get('type')=='token_usage_record':
                    emit('native_usage_record',payload=payload)
        if server:server.shutdown()
        emit('done',live=LIVE,calls=len(requests) if not LIVE else None)

try:asyncio.run(main())
except Exception as e:emit('fatal',error_type=type(e).__name__,message=str(e)[:500]);raise
