"""Bounded maintenance window; restore the exact source version in finally."""
import json
import subprocess
import time
from datetime import datetime, timezone

CONTAINER='doxagent-v2-v2-message-collector-1'

def change(enabled, expected):
    code='''
import json
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor
class Repo(MessageBusV2Repository):
 def _save_source_tx(self,db,source):
  row=db.execute("SELECT version FROM source_definitions WHERE source_id=?",(source.source_id,)).fetchone()
  if source.source_id!='barrons_ticker_news' or row[0]!=EXPECTED:raise RuntimeError('source changed during maintenance')
  return super()._save_source_tx(db,source)
r=Repo(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False);s=r.get_source('barrons_ticker_news')
if s.version!=EXPECTED:raise RuntimeError('source changed; do not overwrite owner changes')
before=s.model_dump(mode='json')
s=MessageBusV2Service(r).update_source(s.source_id,{'enabled':ENABLED},actor=UpdateActor.AGENT,
 reason='Finite Barrons quiet-window experiment; normal period and all bindings preserved')
print(json.dumps({'before':before,'enabled':s.enabled,'version':s.version}))
'''.replace('EXPECTED',str(expected)).replace('ENABLED',repr(enabled))
    return json.loads(subprocess.check_output(['sudo','docker','exec','-i',CONTAINER,'python','-'],input=code,text=True))

started=False
try:
    result=change(False,9);started=True
    path='/var/lib/doxagent/releases/source-reliability-20261207/barrons-before-quiet.private.json'
    subprocess.run(['sudo','tee',path],input=json.dumps(result.pop('before')),text=True,stdout=subprocess.DEVNULL,check=True)
    subprocess.run(['sudo','chmod','600',path],check=True)
    print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),'action':'paused',**result}),flush=True)
    time.sleep(300)
finally:
    if started:
        result=change(True,10);result.pop('before')
        print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),'action':'resumed',**result}),flush=True)
