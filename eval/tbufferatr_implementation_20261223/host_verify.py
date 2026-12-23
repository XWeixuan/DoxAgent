import json,subprocess,hashlib
from pathlib import Path
from datetime import datetime,UTC
commit='b0ab76ed16b4627d2fc3174f08a1eaece69d5eba';root=Path('/var/lib/doxagent/releases');state=json.loads((root/'state.json').read_text());manifest=json.loads((root/('dynamic-ownership-'+commit[:12])/'manifest.private.json').read_text());out=dict(at=datetime.now(UTC).isoformat(),commit=commit,roles={})
followup='0cb321cb67849e37c9474d791bc68b8e426bd83e'
extra=json.loads((root/('dynamic-ownership-'+followup[:12])/'manifest.private.json').read_text())
manifest['components'].update(extra['components']);manifest['hashes'].update(extra['hashes']);out['executor_followup_commit']=followup
for role,component in manifest['components'].items():
 container='doxagent-v2-'+role+'-1';info=json.loads(subprocess.check_output(['docker','inspect',container]))[0];expected=manifest['hashes'][role]
 if role=='v2-web':
  ok=all(hashlib.sha256(subprocess.check_output(['docker','exec',container,'cat','/usr/share/nginx/html/'+p])).hexdigest()==h for p,h in expected.items())
 else:
  code='import hashlib,json;expected='+repr(expected)+';print(json.dumps({p:hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items()}))'
  checks=json.loads(subprocess.check_output(['docker','exec',container,'python','-c',code]));ok=all(checks.values())
 out['roles'][role]=dict(running=info['State']['Running'],health=info['State'].get('Health',{}).get('Status'),restart_count=info['RestartCount'],image_matches_owner=info['Image']==state['components'][role]['current']['image'],files_verified=len(expected),hashes_ok=ok)
assert all(x['running']and x['hashes_ok']and x['image_matches_owner']for x in out['roles'].values())
print(json.dumps(out))
