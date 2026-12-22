import hashlib
import json
import sqlite3
import subprocess
from pathlib import Path

root=Path('/var/lib/doxagent/releases')
directory=root/'dynamic-ownership-8391a357eb6a'
manifest=json.loads((directory/'manifest.private.json').read_text())
web=json.loads((root/'dynamic-ownership-69abdd97bad1/manifest.private.json').read_text())
manifest['components']['v2-web']=web['components']['v2-web']
manifest['hashes']['v2-web']=web['hashes']['v2-web']
before=json.loads((directory/'compose.current.json.before.private').read_text())
after=json.loads((root/'compose.current.json').read_text())
state=json.loads((root/'state.json').read_text())
out={'api_commit':manifest['commit'],'web_commit':web['commit'],'roles':{},'unchanged_roles':{}}
for role,config in before['services'].items():
    if role not in manifest['components']:assert after['services'][role]==config,role
for role in manifest['components']:
    name='doxagent-v2-'+role+'-1'
    info=json.loads(subprocess.check_output(['docker','inspect',name]))[0]
    assert info['Image']==manifest['components'][role]['image']==state['components'][role]['current']['image']
    assert {k:v for k,v in before['services'][role].items() if k!='image'}=={k:v for k,v in after['services'][role].items() if k!='image'}
    hashes=manifest['hashes'][role]
    if role=='v2-api':
        code='import hashlib,json; e='+repr(hashes)+';print(json.dumps([p for p,h in e.items() if hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()!=h]))'
        bad=json.loads(subprocess.check_output(['docker','exec',name,'python','-c',code]))
    else:
        bad=[]
        for p,h in hashes.items():
            if hashlib.sha256(subprocess.check_output(['docker','exec',name,'cat','/usr/share/nginx/html/'+p])).hexdigest()!=h:bad.append(p)
    assert not bad,bad
    out['roles'][role]={'image':info['Image'],'health':info['State'].get('Health',{}).get('Status'),
        'restart_count':info['RestartCount'],'hash_checked':len(hashes),'hash_mismatches':bad}
for role in ['v2-scheduler','codex-worker','v2-message-bus']:
    info=json.loads(subprocess.check_output(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
    out['unchanged_roles'][role]={'image':info['Image'],'started_at':info['State']['StartedAt']}
d=sqlite3.connect('file:/var/lib/docker/volumes/doxagent-v2_v2-data/_data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=1)
out['nwd_config']={key:{k:json.loads(v)[k] for k in ['enabled','test_mode','service_tier','revision','epoch']} for key,v in d.execute("select key,payload from runtime_values where namespace='nwd_control' and key in ('active','applied')")}
out['owner_sha256']=hashlib.sha256((root/'storage_release.py').read_bytes()).hexdigest()
out['stats']=subprocess.check_output(['docker','stats','--no-stream','--format','{{.Name}} {{.CPUPerc}} {{.MemUsage}}'],text=True).splitlines()
print(json.dumps(out,indent=2))
