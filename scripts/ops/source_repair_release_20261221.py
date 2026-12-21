"""One-file Site Access overlay over its actual accepted image."""
import hashlib,subprocess
from pathlib import Path
import dynamic_ownership_release as release
OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
if __name__=='__main__':
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
 # Stop if a concurrent Site Access release changed this reviewed baseline.
 if 'build' in __import__('sys').argv:
  expected='sha256:ea6586da27ee9201b249f56b46a7dc0870d83fb010c5dcbdbd4848889496e2a1'
  current=subprocess.check_output(['docker','inspect','--format','{{.Image}}','doxagent-v2-v2-site-access-1'],text=True).strip()
  assert current==expected
  path='src/doxagent/site_strategy/service.py'
  raw=subprocess.check_output(['docker','exec','doxagent-v2-v2-site-access-1','cat','/app/'+path])
  base=release.git('17dec4663',path)
  assert raw==base
 original=release.git
 release.git=lambda commit,path:OWNER.read_bytes()if path=='scripts/ops/storage_release.py'else original(commit,path)
 release.ROLES=['v2-site-access'];release.FILES_BY_ROLE={'v2-site-access':['src/doxagent/site_strategy/service.py']}
 release.main()
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
