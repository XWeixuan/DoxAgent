import hashlib
import json
import subprocess
from pathlib import Path

root=Path('/var/lib/doxagent/releases')
directory=root/'dynamic-ownership-4d3100d2a961'
state=json.loads((root/'state.json').read_text())
manifest=json.loads((directory/'manifest.private.json').read_text())
patch=json.loads((root/'dynamic-ownership-594f892834b9/manifest.private.json').read_text())
for role,value in patch['components'].items():
    manifest['components'][role]=value
    manifest['hashes'][role].update(patch['hashes'][role])
before=json.loads((directory/'compose.current.json.before.private').read_text())
after=json.loads((root/'compose.current.json').read_text())
out={'initial_commit':manifest['commit'],'startup_fix_commit':patch['commit'],'roles':{},'unrelated_compose_unchanged':True}
for role in after['services']:
    if role not in manifest['components']:
        assert before['services'][role]==after['services'][role],role
for role,candidate in manifest['components'].items():
    name='doxagent-v2-'+role+'-1'
    info=json.loads(subprocess.check_output(['docker','inspect',name]))[0]
    assert info['Image']==candidate['image']==state['components'][role]['current']['image'],role
    hashes=manifest['hashes'][role]
    target='/usr/share/nginx/html/' if role=='v2-web' else '/app/'
    if role=='v2-web':
        # Verify deployed index plus all archived chunks without starting a browser.
        bad=[]
        for p,h in hashes.items():
            raw=subprocess.check_output(['docker','exec',name,'cat',target+p])
            if hashlib.sha256(raw).hexdigest()!=h:bad.append(p)
    else:
        code='import json,hashlib; e='+repr(hashes)+'; print(json.dumps([p for p,h in e.items() if hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()!=h]))'
        bad=json.loads(subprocess.check_output(['docker','exec',name,'python','-c',code]))
    assert not bad,(role,bad)
    env0=before['services'][role].get('environment',{})
    env1=after['services'][role].get('environment',{})
    keys=set(env0)|set(env1)
    changed=sorted(k for k in keys if env0.get(k)!=env1.get(k))
    assert changed==(['DOXAGENT_NWD_INSTALLED'] if role in {'v2-api','v2-scheduler'} else []),(role,changed)
    out['roles'][role]={'image':info['Image'],'state':info['State']['Status'],
        'health':info['State'].get('Health',{}).get('Status'),'restart_count':info['RestartCount'],
        'files_checked':len(hashes),'hash_mismatches':bad,'environment_changed_keys':changed}
out['owner_sha256']=hashlib.sha256((root/'storage_release.py').read_bytes()).hexdigest()
assert out['owner_sha256']=='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
print(json.dumps(out,indent=2))
