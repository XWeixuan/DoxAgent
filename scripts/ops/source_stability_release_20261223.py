import sys,hashlib,subprocess,tempfile
from pathlib import Path
import dynamic_ownership_release as release
BASE='a85177a4b7d05a198ef91b0d0cb03bff52e18206'
EXPECTED={'collector': {'src/doxagent/message_bus_v2/benzinga_batch.py': '4d4c564b5c78949f63f91256e3b3e7443ffe07c35ef1f72985e20de1a0191ec5', 'src/doxagent/message_bus_v2/collection_plane/worker.py': '7a017e7aa15c577e0a02c496cf6af97c76c068c360e2142da896e1a0a7013138', 'src/doxagent/message_bus_v2/premium_publishers.py': '08bee334841026a50a40cc5dd366b1aec1d62fc79bc4e56962ce08bd22632892'}, 'site': {'src/doxagent/site_strategy/service.py': '23ce2afaddd2edd23e80d06b15703de9154c9936647f04a76b43030571656bfc', 'src/doxagent/site_strategy/governance_models.py': 'a6b5bda8c6b6137602b335fda807a3f68689c27ce93257cac6d2e9de2592732c'}}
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
