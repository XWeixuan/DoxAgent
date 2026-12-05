import collections,hashlib,json,pathlib,re,sqlite3,subprocess
DATA=pathlib.Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')
def db(p):
 c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=.2);c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');c.execute('PRAGMA cache_size=-2048');return c
w=db(DATA/'workspaces/worker-jobs.sqlite3');n=db(DATA/'codex-home/state_5.sqlite')
ready=[dict(r) for r in w.execute("SELECT id,thread_id,json_extract(config,'$.parent_thread_id') parent,json_extract(config,'$.w3_harness_profile') harness FROM w3_ready_slots WHERE state='READY'")]
ids={r['thread_id'] for r in ready};ids.update(r['parent'] for r in ready)
for r in w.execute("SELECT json_extract(payload,'$.thread_id') FROM jobs WHERE sequence>885697 AND json_extract(payload,'$.resource_receipt.w3_case_phase') IS NOT NULL"):
 if r[0]:ids.add(r[0])
result=dict(ready=ready,threads=[])
for tid in ids:
 row=n.execute('SELECT rollout_path FROM threads WHERE id=?',(tid,)).fetchone()
 if not row:continue
 p=pathlib.Path(row[0]);p=DATA/p.relative_to('/data') if p.is_relative_to('/data') else p
 if not p.is_relative_to(DATA) or not p.is_file() or p.stat().st_size>2_000_000:continue
 value=dict(thread_id=tid,bytes=p.stat().st_size,items=[],world_states=[],counts={});counts=collections.Counter()
 for line in p.open():
  r=json.loads(line);kind=r['type'];q=r.get('payload',{});counts[kind]+=1
  if kind=='session_meta':value['meta']={k:q.get(k) for k in ['id','session_id','cache_affinity_session_id','forked_from_id','history_mode','forked_from_rollout_path','forked_from_rollout_len','forked_from_rollout_bytes']}
  elif kind=='world_state':
   value['world_states'].append(dict(keys=list(q),agents_md_empty=not bool(q.get('agents_md'))))
  elif kind=='response_item':
   typ=q.get('type');item=dict(type=typ,id=q.get('id'),role=q.get('role'))
   if typ=='message':
    text=''.join(c.get('text','') for c in q.get('content',[]) if isinstance(c,dict))
    item.update(chars=len(text),sha256=hashlib.sha256(text.encode()).hexdigest(),business=text.startswith('# W3'),time_awareness='<w3_time_awareness>' in text,environment=text.startswith('<environment_context>'))
   elif typ=='additional_tools':
    item['namespaces']=[t.get('name') for t in q['tools']]
    item['tools_hash']=hashlib.sha256(json.dumps(q['tools'],sort_keys=True).encode()).hexdigest()
    item['definitions']=[dict(name=t.get('name'),description_chars=len(t.get('description',''))) for ns in q['tools'] for t in ns.get('tools',[])]
   elif typ in ['custom_tool_call','function_call']:
    item['name']=q.get('name');code=q.get('input',q.get('arguments',''))
    item['nested_names']=sorted(set(re.findall(r'tools\.([A-Za-z_][A-Za-z0-9_]*)',code))) if isinstance(code,str) else []
   elif typ=='configuration_update':item['reasoning']=q.get('reasoning')
   elif typ=='reasoning':item['summary_entries']=len(q.get('summary') or [])
   value['items'].append(item)
 value['counts']=dict(counts);result['threads'].append(value)
w.close();n.close();print(json.dumps(result))
