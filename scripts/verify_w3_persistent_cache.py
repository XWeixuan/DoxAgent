"""Offline Native lifecycle checks in a disposable, network-disabled container."""
from dataclasses import replace
import asyncio,base64,hashlib,http.server,importlib.metadata,json,os,pathlib,shutil,sqlite3,struct,subprocess,tempfile,threading,uuid
from openai_codex import AsyncCodex,CodexConfig,ApprovalMode,Sandbox
from openai_codex.types import ReasoningEffort
requests=[]
ws_handshakes=[]
def emit(kind,**v):print(json.dumps(dict(kind=kind,**v),separators=(',',':')),flush=True)
class Handler(http.server.BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*args):pass
 def do_GET(self):
  if self.headers.get('Upgrade','').lower()=='websocket':
   ws_handshakes.append(dict(session=self.headers.get('session-id'),thread=self.headers.get('thread-id')))
   if not getattr(self.server,'accept_ws',False):
    self.send_response(426);self.send_header('Content-Length','0');self.end_headers();return
   accept=base64.b64encode(hashlib.sha1((self.headers['Sec-WebSocket-Key']+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   while True:
    head=self.rfile.read(2)
    if len(head)!=2 or head[0]&15==8:return
    size=head[1]&127
    if size==126:size=struct.unpack('!H',self.rfile.read(2))[0]
    elif size==127:size=struct.unpack('!Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4) if head[1]&128 else None
    data=self.rfile.read(size)
    if mask:data=bytes(b^mask[i%4] for i,b in enumerate(data))
    if head[0]&15==1:
     self.respond(json.loads(data),ws=True)
     self.close_connection=True
     return  # Force a fresh handshake on the next turn.
  self.send_response(200);self.send_header('Content-Length','11');self.end_headers();self.wfile.write(b'{"data":[]}')
 def do_POST(self):
  self.respond(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
 def respond(self,body,ws=False):
  text=json.dumps(body.get('input',[]))
  markers=[m for m in ('AUDIT_A','AUDIT_B','AUDIT_C') if m in text]
  meta=json.loads((body.get('client_metadata') or {}).get('x-codex-turn-metadata','{}'))
  req=dict(transport='ws' if ws else 'http',model=body.get('model'),key=body.get('prompt_cache_key'),session=self.headers.get('session-id'),thread=self.headers.get('thread-id'),metadata_session=meta.get('session_id'),turn=meta.get('turn_id'),markers=markers,turn_state=self.headers.get('x-codex-turn-state'))
  requests.append(req);answer=','.join(markers) or 'ROOT_OK';rid='resp_mock_'+uuid.uuid4().hex;mid='msg_'+uuid.uuid4().hex
  item=dict(id=mid,type='message',role='assistant',status='completed',content=[dict(type='output_text',text=answer,annotations=[])])
  resp=dict(id=rid,object='response',status='completed',model=body.get('model'),output=[item],usage=dict(input_tokens=2000,input_tokens_details=dict(cached_tokens=0),output_tokens=2,output_tokens_details=dict(reasoning_tokens=0),total_tokens=2002))
  events=[('response.created',dict(response=dict(id=rid))),('response.output_item.added',dict(output_index=0,item={**item,'status':'in_progress','content':[]})),('response.output_text.delta',dict(item_id=mid,output_index=0,content_index=0,delta=answer)),('response.output_item.done',dict(output_index=0,item=item)),('response.completed',dict(response=resp))]
  if ws:
   for name,payload in events:
    frame=json.dumps(dict(type=name,**payload)).encode()
    prefix=bytes([len(frame)]) if len(frame)<126 else b'\x7e'+struct.pack('!H',len(frame))
    self.wfile.write(b'\x81'+prefix+frame)
   self.wfile.flush();return
  data=''.join('event: '+n+'\ndata: '+json.dumps(dict(type=n,**v))+'\n\n' for n,v in events).encode()
  self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.send_header('x-codex-turn-state',rid);self.end_headers();self.wfile.write(data)
async def main():
 runtime=pathlib.Path('/opt/doxagent/codex-runtime')
 manifest=json.loads((runtime/'manifest.json').read_text())
 assert manifest['w3_persistent_fork_cache_affinity_v1'] is True
 assert manifest['storage_local_root_exit'] is True
 assert manifest['upstream_version']==importlib.metadata.version('openai-codex')==importlib.metadata.version('openai-codex-cli-bin')
 for name,expected in [('codex',manifest['binary_sha256']),('codex-code-mode-host',manifest['companions']['codex-code-mode-host']['sha256'])]:
  with (runtime/name).open('rb') as file:assert hashlib.file_digest(file,'sha256').hexdigest()==expected
 emit('paired_native',sdk=manifest['upstream_version'],native=subprocess.check_output([str(runtime/'codex'),'--version'],text=True).strip(),manifest=manifest)
 with tempfile.TemporaryDirectory(prefix='w3-fork-design-') as td:
  root=pathlib.Path(td);home=root/'home';cwd=root/'cwd';home.mkdir();cwd.mkdir()
  shutil.copyfile('/audit-models.json',home/'models_cache.json')
  server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
  config=CodexConfig(codex_bin='/opt/doxagent/codex-runtime/codex',cwd=str(cwd),env=dict(CODEX_HOME=str(home),HOME=str(root),PATH=os.environ['PATH'],OPENAI_API_KEY='synthetic-not-a-key'),config_overrides=('experimental_inherit_fork_cache_affinity=true','model_provider="audit"','model_providers.audit.name="Offline audit"',f'model_providers.audit.base_url="http://127.0.0.1:{server.server_port}/v1"','model_providers.audit.wire_api="responses"','model_providers.audit.supports_websockets=false','model_providers.audit.requires_openai_auth=false','features.multi_agent=false','web_search="disabled"','project_doc_max_bytes=0'))
  async def run(t,marker,model='gpt-6.2-sol'):
   handle=await t.turn(marker,model=model,effort=ReasoningEffort.high if model=='gpt-6.2-sol' else ReasoningEffort.max,approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.read_only)
   observed=[]
   async def drain():
    async for note in handle.stream():
     if any(key in note.method.lower() for key in ('usage','response','turn/completed','reasoning')):
      payload=note.payload.model_dump(mode='json',by_alias=True)
      observed.append(dict(method=note.method,keys=list(payload),response_id=payload.get('responseId'),usage=payload.get('usage')))
   await asyncio.wait_for(drain(),45)
   emit('stream_evidence',marker=marker,events=observed)
   return handle.id
  async with AsyncCodex(config) as owner:
   r=await owner.thread_start(cwd=str(cwd),model='gpt-6.2-sol',base_instructions='Reply with only the AUDIT marker. Never use tools.',approval_mode=ApprovalMode.deny_all,sandbox=Sandbox.read_only)
   await run(r,'ROOT_SEED');rid=r.id
  async with AsyncCodex(config) as a,AsyncCodex(config) as b:
   ta=await a.thread_fork(rid,include_turns=False);tb=await b.thread_fork(rid,include_turns=False)
   await asyncio.gather(run(ta,'AUDIT_A'),run(tb,'AUDIT_B'))
   ra=next(v for v in requests if v['thread']==ta.id);rb=next(v for v in requests if v['thread']==tb.id)
   assert ra['markers']==['AUDIT_A'] and rb['markers']==['AUDIT_B']
   assert ra['key']==rb['key']==ra['session']==rb['session']==rid
   assert ra['thread']!=rb['thread'] and ra['metadata_session']!=rb['metadata_session']
   assert ra['turn_state'] is None and rb['turn_state'] is None
   emit('check',name='parallel_separate_sdk_shared_route_no_sibling_context',passed=True)
   await run(ta,'AUDIT_A_OPERATIONS','gpt-6-luna')
   op=requests[-1];assert op['thread']==ta.id and op['session']==rid and op['model']=='gpt-6-luna'
   assert op['turn_state'] is None
   emit('check',name='same_persistent_trade_to_operations_context_and_identity',passed=True)
   read = await b._client.thread_read(ta.id,False)
   assert read.thread.id == ta.id
   emit('check',name='persistent_child_readable_from_helper',passed=True)
   tc=await a.thread_fork(rid,include_turns=False);await run(tc,'AUDIT_C');cid=tc.id;aid=ta.id
  off = replace(config, config_overrides=tuple(v for v in config.config_overrides if not v.startswith("experimental_inherit_fork_cache_affinity=")))
  async with AsyncCodex(off) as cold:
   tc=await cold.thread_resume(cid,include_turns=False);cut=await run(tc,'AUDIT_C_RESUME')
   req=requests[-1];assert req['key']==req['session']==rid and req['metadata_session']==cid
   assert req['markers']==['AUDIT_C']
   emit('check',name='persistent_resume_restores_cache_anchor_and_own_history',passed=True)
   from openai_codex.generated.v2_all import ThreadRevertResponse
   reverted=await cold._client.request('thread/revert',dict(threadId=cid,beforeTurnId=cut),response_model=ThreadRevertResponse)
   assert reverted.thread.id==cid
   await run(tc,'AUDIT_C_AFTER_REVERT')
   assert requests[-1]['key']==rid and requests[-1]['metadata_session']==cid
   emit('check',name='revert_header_rewrite_preserves_root_anchor_and_child_identity',passed=True)
   restored=await cold.thread_resume(aid,include_turns=False)
   await run(restored,'AUDIT_A_RESTORED')
   assert requests[-1]['key']==rid and requests[-1]['metadata_session']==aid
   child=await cold.thread_fork(aid,include_turns=False,config={"experimental_inherit_fork_cache_affinity": True})
   await run(child,'AUDIT_A_GRANDCHILD')
   assert requests[-1]['key']==rid and requests[-1]['metadata_session']==child.id
   emit('check',name='cold_resume_and_fork_chain_keep_root_anchor',passed=True)
  async with AsyncCodex(off) as control:
   plain=await control.thread_fork(rid,include_turns=False)
   await run(plain,'AUDIT_C_CONTROL')
   assert requests[-1]['key']==requests[-1]['session']==plain.id
   emit('check',name='disabled_fork_keeps_independent_routing',passed=True)
  ws_config = replace(config, config_overrides=tuple(v.replace('supports_websockets=false','supports_websockets=true') for v in config.config_overrides))
  async with AsyncCodex(ws_config) as ws:
   fallback=await ws.thread_fork(rid,include_turns=False)
   await run(fallback,'AUDIT_C_WS_FALLBACK')
   assert ws_handshakes and all(h['session']==rid for h in ws_handshakes)
   assert requests[-1]['key']==requests[-1]['session']==rid
   assert requests[-1]['metadata_session']==fallback.id
   emit('check',name='websocket_handshake_and_http_fallback_keep_root_route',passed=True)
  server.accept_ws=True
  before=len(ws_handshakes)
  async with AsyncCodex(ws_config) as ws:
   child=await ws.thread_fork(rid,include_turns=False)
   await run(child,'AUDIT_B_WS')
   await run(child,'AUDIT_B_WS_RECONNECT')
   assert len(ws_handshakes)>=before+2
   assert all(h['session']==rid for h in ws_handshakes[before:])
   assert all(r['transport']=='ws' and r['key']==r['session']==rid
              and r['metadata_session']==child.id for r in requests[-2:])
   emit('check',name='websocket_body_and_reconnect_keep_root_route_and_child_identity',passed=True)
  db=sqlite3.connect('file:'+str(home/'state_5.sqlite')+'?mode=ro',uri=True)
  ids=[x[0] for x in db.execute('select id from threads')];assert aid in ids and cid in ids and rid in ids
  for tid in (rid,cid):
   path=db.execute('select rollout_path from threads where id=?',(tid,)).fetchone()[0];meta=json.loads(pathlib.Path(path).open().readline())['payload']
   assert meta['session_id']==tid
   if tid==cid:assert meta['cache_affinity_session_id']==rid
   emit('canonical_meta',thread_id=tid,session_id=meta['session_id'],forked_from_id=meta.get('forked_from_id'),history_mode=meta.get('history_mode'),history_base=meta.get('history_base'))
  emit('requests',data=requests);emit('ws_handshakes',data=ws_handshakes)
  emit('done',passed=True,model_calls=0,synthetic_requests=len(requests));db.close();server.shutdown()
asyncio.run(main())
