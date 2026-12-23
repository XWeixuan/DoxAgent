"""Attach the reviewable report/evidence to the task branch, preserving the shared index."""
import os,subprocess,tempfile,json,hashlib,re
from pathlib import Path
R=Path(__file__).resolve().parent;repo=R.parent.parent
def git(*args,**kwargs):return subprocess.check_output(['git',*args],cwd=repo,**kwargs).decode().strip()
parent=(R/'release-commit.txt').read_text().splitlines()[0];doc=repo/'docs/tbufferatr-v2-development-and-acceptance-20261223.md'
for target in re.findall(r'\]\(([^)]+)\)',doc.read_text(encoding='utf-8')):
 if not target.startswith(('http:','https:')):assert (doc.parent/target).exists(),target
deployment=json.loads((R/'deployment-final.json').read_text(encoding='utf-8-sig'));prod=json.loads((R/'production-final.json').read_text(encoding='utf-8-sig'))
assert prod['fully_applied']and len(prod['configs'])==44 and not prod['config_errors']
assert sum(x['files_verified']for x in deployment['roles'].values())==85
assert all(x['hashes_ok']and x['image_matches_owner']for x in deployment['roles'].values())
assert all(x['same']for x in json.loads((R/'parity.json').read_text()))
freeze=json.loads((repo/'eval/event_exit_oos_20261222/freeze.json').read_text())
for f,h in freeze['files'].items():assert hashlib.sha256((repo/f).read_bytes()).hexdigest()==h
logs={'backend-tests.log':'dynamic_acceptance.log','browser-tests.log':'dynamic_browser.log','frontend-build.log':'dynamic_frontend_build.log'}
for dest,source in logs.items():(R/dest).write_bytes((Path('D:/DoxAgentResearch')/source).read_bytes())
paths=[p for p in R.iterdir()if p.suffix in {'.py','.json','.csv','.log','.txt'}and p.name not in {'evidence-sha256.json'}]
paths += [doc,repo/'tests/test_dynamic_exit.py']
manifest={str(p.relative_to(repo)):hashlib.sha256(p.read_bytes()).hexdigest()for p in paths}
(R/'evidence-sha256.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8');paths.append(R/'evidence-sha256.json')
with tempfile.TemporaryDirectory(dir='D:/DoxAgentResearch')as tmp:
 env=dict(os.environ,GIT_INDEX_FILE=str(Path(tmp)/'index'));git('read-tree',parent,env=env)
 for p in paths:
  f=p.relative_to(repo).as_posix();blob=git('hash-object','-w','--',f);git('update-index','--add','--cacheinfo','100644',blob,f,env=env)
 tree=git('write-tree',env=env);commit=git('commit-tree',tree,'-p',parent,input=b'Record V2 paired replay, production rollout and 44-ticker acceptance\n')
 git('update-ref','refs/heads/codex/tbufferatr-v2-complete-20261223',commit,parent)
 print(json.dumps(dict(commit=commit,configs=44,files=85,parity=71,frozen_files_unchanged=len(freeze['files']),production_code_parent=parent)))
