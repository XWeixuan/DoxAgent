"""Fence exactly three malformed upstream test records using existing admission exclusions."""
import json,sqlite3,sys
from pathlib import Path
from datetime import datetime,timezone
from doxagent.settings import DoxAgentSettings
IDS=['std_live_245a53fd8ed543f3386d1e5a7d29e493','std_live_d2ca8707c27835575f2a1a5638b445d3','std_live_83d8d6a1780d91e7c79d0788233a003c']
def connect(path):
 db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2);db.row_factory=sqlite3.Row;db.execute('pragma query_only=on');return db
def main():
 s=DoxAgentSettings();bus=connect(s.message_bus_v2_sqlite_path);runtime=connect(s.persistent_runtime_v2_sqlite_path);messages=[];cases=[]
 for identity in IDS:
  row=bus.execute('SELECT ticker,source_id,data_json FROM standard_messages WHERE standard_message_id=?',(identity,)).fetchone();assert row and row['ticker']=='AUR'and row['source_id']=='corporate_ir_press_releases';m=json.loads(row['data_json']);assert m['url'] in ['https://aurora.tech/newsroom/'+v for v in ['i341-xss-probe-news','i341-xss-probe-news-2','i341-xss-probe-news-3']];messages.append({'id':identity,'url':m['url']})
  c=runtime.execute('SELECT case_id,status,technical_status,created_at FROM runtime_v2_cases WHERE source_message_id=?',(identity,)).fetchone()
  if c:cases.append(dict(c))
 executions=[]
 for row in runtime.execute("SELECT id,payload FROM te_executions WHERE ticker='AUR'"):
  if any(c['case_id'] in row['payload']for c in cases):executions.append(row['id'])
 result={'at':datetime.now(timezone.utc).isoformat(),'messages':messages,'cases':cases,'matching_execution_ids':executions,'applied':False}
 if '--apply'in sys.argv:
  from doxagent.persistent_runtime_v2.journal import RuntimeJournal
  journal=RuntimeJournal(s.persistent_runtime_v2_sqlite_path,initialize=False,busy_timeout_seconds=2)
  for identity in IDS:
   value={'reason':'UPSTREAM_MALFORMED_IR_TEST_RECORD','stage':'SOURCE_REPAIR','ticker':'AUR','source_id':'corporate_ir_press_releases'}
   journal.set('invalid_admissions',identity,value);assert journal.get('invalid_admissions',identity)==value
  result['applied']=True
 print(json.dumps(result))

if __name__=='__main__':main()
