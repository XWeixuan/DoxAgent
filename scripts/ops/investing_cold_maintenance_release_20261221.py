"""Two-file cold-maintenance overlay, fenced to the reviewed live Site image."""
import hashlib,subprocess,sys
from pathlib import Path
import dynamic_ownership_release as release
OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
FILES=['src/doxagent/site_strategy/'+p for p in ['maintenance.py','investing_standby.py']]
if __name__=='__main__':
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
 if 'build'in sys.argv:
  image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','doxagent-v2-v2-site-access-1'],text=True).strip()
  assert image=='sha256:296c72b9f956ba3bf38a9ce54324b5ecc2c4d118252d7acf0041528a17fbace4'
  for path in FILES:
   actual=subprocess.check_output(['docker','exec','doxagent-v2-v2-site-access-1','cat','/app/'+path])
   assert actual==release.git('0ace2de8f9f6168b58e22734ebf2f11299ae85d0',path),path
 original=release.git
 release.git=lambda c,p:OWNER.read_bytes()if p=='scripts/ops/storage_release.py'else original(c,p)
 release.ROLES=['v2-site-access'];release.FILES_BY_ROLE={'v2-site-access':FILES}
 release.COPY_ROOTS=('src/doxagent/site_strategy',)
 release.main()
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
