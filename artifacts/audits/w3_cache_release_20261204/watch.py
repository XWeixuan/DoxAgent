import datetime,json,pathlib,subprocess,time
root=pathlib.Path(__file__).parent
start=time.monotonic();stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
(root/'observation-window.json').write_text(json.dumps(dict(start=stamp,seconds=900)),encoding='utf-8')
i=0
while True:
 r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ProxyCommand=none','doxagent-sg','sudo -n python3 /home/ubuntu/w3-cache-candidate-20261204/observe.py --after 878443'],capture_output=True)
 if r.returncode:
  (root/('snapshot-%02d.error.txt'%i)).write_bytes(r.stderr);print(json.dumps(dict(index=i,error='snapshot failed',returncode=r.returncode)),flush=True)
 else:
  p=json.loads(r.stdout);(root/('snapshot-%02d.json'%i)).write_bytes(r.stdout)
  jobs=p['jobs'];new=[j for j in jobs if j.get('created_at','')>=stamp]
  first=[x for j in new if j['phase']=='trade_decision' for x in (j.get('response_usage') or {}).get('responses',[]) if x.get('first_request')]
  print(json.dumps(dict(index=i,elapsed_s=round(time.monotonic()-start),at=p['at'],ready=p['readiness'].get('profiles'),jobs=[dict(phase=j['phase'],status=j['status'],model=j['model'],tier=j['tier'],case=j.get('case_id')) for j in new],first_cached=[x['cached_input_tokens'] for x in first],failed=[j['id'] for j in new if j['status'] in ('failed','cancelled')])),flush=True)
 i+=1
 elapsed=time.monotonic()-start
 if elapsed>=900:break
 time.sleep(min(30,900-elapsed))
end=datetime.datetime.now(datetime.timezone.utc).isoformat();(root/'observation-window.json').write_text(json.dumps(dict(start=stamp,end=end,elapsed_s=time.monotonic()-start,snapshots=i)),encoding='utf-8')
print('OBSERVATION_COMPLETE',flush=True)
