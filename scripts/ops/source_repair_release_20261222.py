"""Reviewed source deltas on accepted role bytes; canonical Owner remains unchanged."""
import hashlib,subprocess,tempfile,sys
from pathlib import Path
import dynamic_ownership_release as release
OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
BASE='c60b2bed1'
FILES={'site':('v2-site-access',{'src/doxagent/site_strategy/service.py':'35e9e29a8da690b48f906863295dd42c17ec5bce9b26bf2a4875d86aa168790f','src/doxagent/site_strategy/investing_standby.py':'19560f4db4001374bbabd26a288b2def5c59f26985a4f972a03c48436db44751'}),'collector':('v2-message-collector',{'src/doxagent/message_bus_v2/mobility_datacenter_parsers.py':'d5f35ff1993a5a09d38c2d6dd97197d43121c8a4b3f054b7274fa90ebae14025'})}
def transform(role,path,desired):
 raw=subprocess.check_output(['docker','exec','doxagent-v2-'+role+'-1','cat','/app/'+path]);assert hashlib.sha256(raw).hexdigest()==expected[path],path
 if raw.replace(b'\r\n',b'\n')==desired.replace(b'\r\n',b'\n'):return raw
 patch=subprocess.check_output(['sudo','-u','ubuntu','git','-C',str(release.REPO),'diff',BASE,COMMIT,'--',path]);assert patch
 with tempfile.TemporaryDirectory(dir=release.ROOT,prefix='source-repair-20261222-')as folder:
  crlf=b'\r\n'in raw and raw.count(b'\r\n')==raw.count(b'\n');p=Path(folder)/path;p.parent.mkdir(parents=True);p.write_bytes(raw.replace(b'\r\n',b'\n')if crlf else raw)
  subprocess.run(['git','apply','--check','-'],input=patch,cwd=folder,check=True);subprocess.run(['git','apply','--whitespace=nowarn','-'],input=patch,cwd=folder,check=True)
  result=p.read_bytes();return result.replace(b'\n',b'\r\n')if crlf else result
if __name__=='__main__':
 role=sys.argv.pop(1);name,expected=FILES[role];BASE='2ca897ee873f43d19ccb57a82454bb8dbe7dd247'if role=='site'else '880a2ddfabd30e05b7b35881a8d8049850c43376';COMMIT=sys.argv[sys.argv.index('--commit')+1]
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
 original=release.git;release.git=lambda c,p:OWNER.read_bytes()if p=='scripts/ops/storage_release.py'else original(c,p)
 release.ROLES=[name];release.FILES_BY_ROLE={name:list(expected)};release.SOURCE_TRANSFORM=transform
 release.COPY_ROOTS=('src/doxagent',);release.main()
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
