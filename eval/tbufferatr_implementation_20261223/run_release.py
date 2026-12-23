import base64,subprocess,sys
from pathlib import Path
R=Path(__file__).resolve().parent;commit=(R/'release-commit.txt').read_text().splitlines()[0]
action=sys.argv[1];assert action in {'build','deploy'}
code="import sys,subprocess;sys.path.insert(0,'/home/ubuntu/doxagent/scripts/ops');sys.argv="+repr(['tbufferatr-release',action,'--commit',commit,'--web-archive','/tmp/tbufferatr-v2-web-4cd3a76.tar.gz'])+";exec(compile(subprocess.check_output(['sudo','-u','ubuntu','git','-C','/home/ubuntu/doxagent','show',"+repr(commit+':scripts/ops/tbufferatr_release_20261223.py')+"]),'<reviewed-release>','exec'))"
enc=base64.b64encode(code.encode()).decode();cmd='sudo -n python3 -u -c "import base64;exec(base64.b64decode(\''+enc+'\'))"'
with(R/('release-'+action+'.log')).open('w',encoding='utf-8')as f:
 r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=10','-o','ProxyCommand=none','doxagent-sg',cmd],stdout=f,stderr=subprocess.STDOUT,timeout=600)
print(action,r.returncode);sys.exit(r.returncode)
