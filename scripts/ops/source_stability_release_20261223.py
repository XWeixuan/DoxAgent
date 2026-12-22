import sys,hashlib,subprocess,tempfile
from pathlib import Path
import dynamic_ownership_release as release
BASE='8d943d2c548a4c7caf68a524d4b9ad98489705a1'
EXPECTED={'site':{'src/doxagent/site_strategy/governance_repository.py':'5711cf0628ce965c4b51c86d8fb1a4dc022e72f921c9b69088022ec0b832d34e'}}
ROLE={'site':'v2-site-access'}
OWNER=Path('/var/lib/doxagent/releases/storage_release.py');OWNER_SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
def transform(role,path,desired):
 raw=subprocess.check_output(['docker','exec','doxagent-v2-'+role+'-1','cat','/app/'+path]);norm=raw.replace(b'\r\n',b'\n');assert hashlib.sha256(norm).hexdigest()==expected[path],path
 if norm==desired.replace(b'\r\n',b'\n'):return raw
 patch=subprocess.check_output(['sudo','-u','ubuntu','git','-C',str(release.REPO),'diff',BASE,COMMIT,'--',path]);assert patch
 with tempfile.TemporaryDirectory(dir=release.ROOT,prefix='stability-20261223-')as tmp:
  p=Path(tmp)/path;p.parent.mkdir(parents=True);p.write_bytes(norm)
  subprocess.run(['git','apply','--check','-'],input=patch,cwd=tmp,check=True);subprocess.run(['git','apply','--whitespace=nowarn','-'],input=patch,cwd=tmp,check=True)
  result=p.read_bytes();return result.replace(b'\n',b'\r\n')if raw.count(b'\r\n')==raw.count(b'\n')and b'\r\n'in raw else result
if __name__=='__main__':
 key=sys.argv.pop(1);role=ROLE[key];expected=EXPECTED[key];COMMIT=sys.argv[sys.argv.index('--commit')+1]
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
 original=release.git;release.git=lambda c,p:OWNER.read_bytes()if p=='scripts/ops/storage_release.py'else original(c,p)
 release.ROLES=[role];release.FILES_BY_ROLE={role:list(expected)};release.SOURCE_TRANSFORM=transform;release.COPY_ROOTS=('src/doxagent',);release.main()
