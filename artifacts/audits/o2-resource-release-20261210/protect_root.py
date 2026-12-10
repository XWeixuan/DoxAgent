"""Preserve user edits before a fast-forward; does not mutate the primary checkout."""
import hashlib,json,subprocess
from pathlib import Path
root=Path('C:/Users/WEIXUANXIE/Desktop/DoxAgent')
out=Path('D:/DoxAgentBacktest/o2-resource-release-20261210/root-protection');out.mkdir(exist_ok=True)
def git(*args):return subprocess.check_output(['git',*args],cwd=root)
status=git('status','--porcelain=v1','-z');(out/'status.before').write_bytes(status)
head=git('rev-parse','HEAD').decode().strip()
records=[];backups={}
for raw in status.split(b'\0'):
    if not raw:continue
    state=raw[:2].decode();name=raw[3:].decode('utf-8');path=root/name
    if path.is_file() and state!='??':
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        records.append(dict(path=name,state=state,sha256=digest))
    else:records.append(dict(path=name,state=state))
for name in ['changelog','docs/o2-maintenance-resource-release-lean-repair-plan-20261210.md']:
    path=root/name
    if path.is_file():
        backup=out/name;backup.parent.mkdir(parents=True,exist_ok=True);backup.write_bytes(path.read_bytes())
        backups[name]=hashlib.sha256(path.read_bytes()).hexdigest()
manifest=dict(head=head,records=records,backups=backups)
(out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
print(json.dumps(dict(head=head,status_entries=len(records),hashed=sum('sha256' in r for r in records),backups=backups)))
