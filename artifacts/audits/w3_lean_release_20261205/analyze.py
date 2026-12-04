import collections,json,pathlib
from datetime import datetime
ROOT=pathlib.Path(__file__).parent
snapshots=[json.loads(p.read_bytes()) for p in sorted(ROOT.glob('snapshot-*.json'))]
latest=snapshots[-1];window=json.loads((ROOT/'window.json').read_bytes());context=json.loads((ROOT/'live-context-final.json').read_bytes())
settled=json.loads((ROOT/'after-finish.json').read_bytes())
latest=dict(latest);latest['jobs']=[j for j in settled['jobs'] if j['sequence']<=latest['max_sequence']]
root_ids={r['parent'] for r in context['ready']}
business_ids={i['id'] for t in context['threads'] if t['thread_id'] in root_ids for i in t['items'] if i.get('business')}
records=[];seen=set();cases={};attributions=[]
for job in latest['jobs']:
 if job.get('case_id'):cases[job['case_id']]=dict(ticker=job.get('ticker') or job.get('case',{}).get('ticker'),status=job.get('case'),stages=job.get('stages'))
 for a in job.get('cache_attribution',[]):
  for identity,fields in a.get('items',{}).items():
   if identity in business_ids:attributions.append(dict(case_id=job.get('case_id'),response_id=a['response_id'],**fields))
 for u in job.get('response_usage',{}).get('responses',[]):
  assert u['response_id'] not in seen;seen.add(u['response_id'])
  assert 0<=u['cached_input_tokens']<=u['input_tokens'];assert 0<=u['reasoning_output_tokens']<=u['output_tokens']
  records.append(dict(case_id=job.get('case_id'),ticker=job.get('ticker'),phase=job['phase'],model=job['model'],tier=job.get('tier'),effort=job.get('effort'),scope='window' if job['created_at']>=window['started_at'] else 'settling',**u))
groups={}
for r in records:
 k=(r['phase'],r['model'],r['tier'],r['first_request']);name='|'.join(map(str,k))
 g=groups.setdefault(name,dict(phase=r['phase'],model=r['model'],tier=r['tier'],first_request=r['first_request'],responses=0,input_tokens=0,cached_input_tokens=0,output_tokens=0,reasoning_output_tokens=0))
 g['responses']+=1
 for key in ['input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens']:g[key]+=r[key]
for g in groups.values():
 g['uncached_input_tokens']=g['input_tokens']-g['cached_input_tokens'];g['cache_rate']=g['cached_input_tokens']/g['input_tokens'] if g['input_tokens'] else None
health=[]
for s in snapshots:
 d=s.get('readiness',{}).get('dispatcher',{})
 health.append(dict(at=s['at'],elapsed=s['elapsed_seconds'],ready=s.get('readiness',{}).get('ready'),profiles=s.get('readiness',{}).get('profiles'),dispatcher_ready=d.get('ready'),settlements_pending=d.get('settlements_pending'),roles=s['roles']))
summary=dict(settled_at=settled['at'],settled_active_jobs=settled['active_jobs'],start=window['started_at'],last=latest['at'],elapsed_seconds=latest['elapsed_seconds'],snapshots=len(snapshots),cases=cases,records=records,groups=list(groups.values()),business_attributions=attributions,health=health,new_failed_jobs=[dict(id=j['id'],phase=j['phase'],error=j.get('error_code')) for j in latest['jobs'] if j['status'] in ['failed','cancelled']],active_jobs=latest['active_jobs'],roots=sorted(root_ids),stats=[dict(at=s['at'],stats=s['stats']) for s in snapshots])
(ROOT/'acceptance-summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
print(json.dumps(dict(cases=len(cases),requests=len(records),groups=summary['groups'],snapshots=len(snapshots),elapsed=summary['elapsed_seconds'],failed=summary['new_failed_jobs']),ensure_ascii=False))
