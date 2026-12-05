"""Reconcile audit evidence only; no network or model calls."""
import collections,json,pathlib,tiktoken
P=pathlib.Path(__file__).parent
prod=json.loads((P/'recent-production.json').read_bytes())
summary=json.loads((P/'analysis-summary.json').read_bytes())
rows=[json.loads(s) for s in (P/'production-inputs.jsonl').read_text(encoding='utf8').splitlines()]
rows=[r for r in rows if r['kind']=='thread']
jobs=[j for j in prod['jobs'] if j['phase']=='trade_decision'];bythread={j['thread_id']:j for j in jobs}
encoder=tiktoken.get_encoding('o200k_base');ids=set();first=[];later=[]
for j in jobs:
 assert j['status']=='succeeded' and j['response_usage']['complete']
 for i,u in enumerate(j['response_usage']['responses']):
  assert u['response_id'] not in ids;ids.add(u['response_id'])
  assert 0<=u['cached_input_tokens']<=u['input_tokens'];assert 0<=u['reasoning_output_tokens']<=u['output_tokens']
  (first if i==0 else later).append(u)
assert len(rows)==len(jobs)==58 and len(first)==58 and len(later)==17
assert collections.Counter(x['cached_input_tokens'] for x in first)=={6784:49,0:5,2176:4}
assert all(x['cached_input_tokens'] for x in later)
for r in rows:
 j=bythread[r['job']['thread_id']];text=r['case_input']['text'];body=r['case_input']['payload']
 assert j['response_usage']['responses'][0]['input_tokens']==len(encoder.encode(text))+7031
 assert list(body['input'])[:4]==['ticker','pins','recent_trade','contexts']
 assert r['meta']['cache_affinity_session_id']=='01a242b1-fc75-7771-ab70-768f5bce53ba'
for f in summary['frames']:assert f['uncached']==sum(f[k] for k in ['backend_case_tokens','root_message_uncached','time_reminder','root_ack','response_boundary'])
assert sum(f['uncached'] for f in summary['frames'])/5==4956.4
assert sum(f['backend_case_tokens'] for f in summary['frames'])/5==4713.4
assert len(summary['probes'])==len({x['response_id'] for x in summary['probes']})==12
assert sum(x['usage']['input_tokens'] for x in summary['probes'])==118535
for layout in ['concat','blocks','messages']:
 selected=[x for x in summary['probes'] if x['label'].startswith(layout+'_')]
 assert len(selected)==2 and all(x['usage']['cached_input_tokens']==6784 for x in selected)
assert all(x['equal_stable']==dict(ticker=True,pins=True,recent_trade=True,contexts=True) and x['first_difference_character']==9925 for x in summary['coin_differences'])
result=dict(status='PASS',production_cases=58,trade_responses=75,first_zero_values=5,later_zero_values=0,all_prefix_accounts_reconciled=True,isolated_responses=12,no_production_mutations=True)
(P/'checks.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8');print(json.dumps(result))
