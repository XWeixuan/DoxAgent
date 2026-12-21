"""Reviewed industry deltas; retain all unrelated role-specific code and settings."""
import hashlib,subprocess,tempfile,sys,shlex
from pathlib import Path
import dynamic_ownership_release as release
OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
BASE='0b863fc726b12a7464e7cc806efea2d1eb932c89'
def transform(role,path,desired):
 current=subprocess.check_output(['docker','exec','doxagent-v2-'+role+'-1','cat','/app/'+path])
 patch=subprocess.check_output(['sudo','-u','ubuntu','git','-C',str(release.REPO),'diff',BASE,COMMIT,'--',path])
 assert patch
 with tempfile.TemporaryDirectory(dir=release.ROOT,prefix='source-industry-')as folder:
  crlf = b'\r\n' in current and current.count(b'\r\n') == current.count(b'\n')
  target=Path(folder)/path;target.parent.mkdir(parents=True)
  target.write_bytes(current.replace(b'\r\n',b'\n') if crlf else current)
  subprocess.run(['git','apply','--check','-'],input=patch,cwd=folder,check=True)
  subprocess.run(['git','apply','--whitespace=nowarn','-'],input=patch,cwd=folder,check=True)
  result = target.read_bytes()
  return result.replace(b'\n',b'\r\n') if crlf else result
if __name__=='__main__':
 role=sys.argv.pop(1);assert role in ['body','collector'];COMMIT=sys.argv[sys.argv.index('--commit')+1]
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
 original=release.git;release.git=lambda c,p:OWNER.read_bytes()if p=='scripts/ops/storage_release.py'else original(c,p)
 name='v2-content-enrichment'if role=='body'else'v2-message-collector'
 files=['nuclear_health_sources.py']+(['collection_plane/worker.py','collection_plane/lean_store.py','adapters.py','news_adapters.py']if role=='collector'else[])
 release.ROLES=[name];release.FILES_BY_ROLE={name:['src/doxagent/message_bus_v2/'+p for p in files]}
 release.COPY_ROOTS=('src/doxagent/message_bus_v2',);release.SOURCE_TRANSFORM=transform
 if role=='collector' and 'build' in sys.argv:
  original_run=subprocess.run
  def linked_build(args,*pos,**kw):
   if list(args[:2])!=['docker','build']:
    return original_run(args,*pos,**kw)
   recipe=Path(args[-1])/'Dockerfile';text=recipe.read_text()
   commands=[line[4:].removeprefix('umask 022 && ')for line in text.splitlines()if line.startswith('RUN ')]
   assert all(command.startswith('python ')for command in commands)
   checks=[shlex.split(command)for command in commands]
   assert len(checks)==2 and text.count('COPY ')==1
   recipe.with_suffix('.checked-source').write_text(text)
   recipe.write_text('\n'.join('COPY --link '+line[5:]if line.startswith('COPY ')else line
       for line in text.splitlines()if not line.startswith('RUN '))+'\n')
   result=original_run(args,*pos,**kw)
   tag=args[args.index('-t')+1]
   for check in checks:
    original_run(['docker','run','--rm','--network','none','--entrypoint',check[0],tag,*check[1:]],check=True)
   return result
  subprocess.run=linked_build
 release.main()
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
