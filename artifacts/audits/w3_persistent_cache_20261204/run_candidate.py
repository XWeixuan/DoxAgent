import pathlib,subprocess,sys
root=pathlib.Path(__file__).parent
live='--live' in sys.argv
code=(root/'candidate_live_probe.py').read_text() if live else pathlib.Path('scripts/verify_w3_persistent_cache.py').read_text()
host="""import subprocess,json
info=json.loads(subprocess.check_output(['docker','inspect','doxagent-v2-codex-worker-1']))[0]
volume=next(m['Source'] for m in info['Mounts'] if m['Destination']=='/data')
network=next(iter(info['NetworkSettings']['Networks']))
args=['docker','run','--rm','-i','--cpus=.5','--memory=1536m','--network',network if LIVE else 'none','--read-only','--tmpfs','/tmp:rw,exec,size=384m','--mount','type=bind,src='+volume+'/codex-home/models_cache.json,dst=/audit-models.json,readonly','--mount','type=bind,src=/home/ubuntu/w3-cache-candidate-20261204/runtime,dst=/opt/doxagent/codex-runtime,readonly','--env','AUDIT_LIVE='+str(int(LIVE))]
if LIVE:
 args+=['--mount','type=bind,src='+volume+'/codex-home/auth.json,dst=/audit-auth.json,readonly']
 for e in info['Config']['Env']:
  if e.split('=',1)[0] in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','http_proxy','https_proxy','all_proxy','no_proxy'):args+=['--env',e]
args+=['--entrypoint','python',info['Image'],'-']
result=subprocess.run(args,input=CODE.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
print(result.stdout.decode(),end='')
if result.returncode:print('CONTAINER_EXIT',result.returncode,result.stderr.decode()[-2000:])
raise SystemExit(result.returncode)
"""
payload='LIVE='+repr(live)+'\nCODE='+repr(code)+'\n'+host
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ProxyCommand=none','doxagent-sg','sudo -n python3 -'],input=payload.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
(root/('candidate_live.jsonl' if live else 'candidate_offline.jsonl')).write_bytes(r.stdout)
(root/('candidate_live.stderr.txt' if live else 'candidate_offline.stderr.txt')).write_bytes(r.stderr)
print(r.stdout.decode(errors='replace')[-9000:]);print('SSH_EXIT',r.returncode)
raise SystemExit(r.returncode)
