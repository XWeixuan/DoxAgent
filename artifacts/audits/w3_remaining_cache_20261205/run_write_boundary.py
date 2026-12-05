import pathlib,subprocess,sys
root=pathlib.Path(__file__).parent
live=True
mode='candidate'
code=(root/'write_boundary_probe.py').read_text(encoding='utf8')
host="""import subprocess,json
info=json.loads(subprocess.check_output(['docker','inspect','doxagent-v2-codex-worker-1']))[0]
volume=next(m['Source'] for m in info['Mounts'] if m['Destination']=='/data')
network=next(iter(info['NetworkSettings']['Networks']))
args=['docker','run','--rm','-i','--cpus=.5','--memory=1536m','--network',network if LIVE else 'none','--read-only','--tmpfs','/tmp:rw,exec,size=384m','--mount','type=bind,src='+volume+'/codex-home/models_cache.json,dst=/audit-models.json,readonly','--mount','type=bind,src=/home/ubuntu/w3-lean-build-20261204/runtime,dst=/opt/doxagent/codex-runtime,readonly','--mount','type=bind,src=/home/ubuntu/w3-remaining-cache-20261205/coin-fixtures.json,dst=/audit-coins.json,readonly','--mount','type=bind,src=/home/ubuntu/w3-context-audit-20261204/research_stdio.py,dst=/audit-research-server.py,readonly','--mount','type=bind,src=/home/ubuntu/w3-lean-build-20261204/trade.md,dst=/audit-trade.md,readonly','--mount','type=bind,src=/home/ubuntu/w3-lean-build-20261204/operations.md,dst=/audit-operations.md,readonly','--mount','type=bind,src=/home/ubuntu/w3-lean-build-20261204/w3_harness.py,dst=/audit-harness.py,readonly','--env','AUDIT_LIVE=1','--env','PROBE_MODE='+MODE]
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
payload='MODE='+repr(mode)+'\nLIVE='+repr(live)+'\nCODE='+repr(code)+'\n'+host
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ProxyCommand=none','doxagent-sg','sudo -n python3 -'],input=payload.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
(root/'write-boundary.jsonl').write_bytes(r.stdout)
(root/'write-boundary.stderr.txt').write_bytes(r.stderr)
print('stdout bytes',len(r.stdout));print('SSH_EXIT',r.returncode)
raise SystemExit(r.returncode)
