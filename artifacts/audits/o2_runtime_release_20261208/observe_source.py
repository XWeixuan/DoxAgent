"""Selected Cases, indexed source reads and the unchanged dashboard reducer in RAM."""
import json,sqlite3,sys
from contextlib import closing
from pathlib import Path
from datetime import UTC,datetime
from doxagent.v2_read.native_content import NativeContent
from doxagent.v2_read.runtime import turn_records,worker_records
from doxagent.v2_read.decision_metrics import project
root=Path('/data');path=root/'runtime/runtime.sqlite3';content=NativeContent(path)
read=Path(json.loads((root/'read/active.json').read_text())['path'])
memory=sqlite3.connect(':memory:');memory.execute('CREATE TABLE object_current(kind,ticker,id,parent,payload)')
class Borrowed:
    def __enter__(self):return memory
    def __exit__(self,*_):pass
class Store:
    def connect(self):return Borrowed()
    def get(self,kind,ticker,identity):
        row=memory.execute('SELECT payload FROM object_current WHERE kind=? AND ticker=? AND id=?',(kind,ticker,identity)).fetchone()
        return json.loads(row[0]) if row else None
result=dict(at=datetime.now(UTC).isoformat(),cases=[])
with closing(sqlite3.connect(read.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
    checkpoint=db.execute("SELECT position FROM checkpoints WHERE source='runtime'").fetchone()[0]
with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
    head=db.execute("SELECT head FROM v2_source_state WHERE source='runtime'").fetchone()[0]
    result['projection']=dict(checkpoint=checkpoint,head=head,remaining=head-checkpoint)
    cases=[r for r in db.execute('SELECT ticker,case_id,created_at FROM runtime_v2_cases ORDER BY rowid DESC LIMIT 100') if r[2]>=sys.argv[1]]
    for ticker,cid,created in cases:
        raw=db.execute('SELECT payload_json FROM runtime_v2_cases WHERE case_id=?',(cid,)).fetchone()[0]
        native=content.decode(json.loads(raw));records=[]
        for row in db.execute('SELECT payload_json FROM runtime_v2_turns WHERE case_id=?',(cid,)):
            records.extend(turn_records(content.decode(json.loads(row[0])),native)[0])
        for row in db.execute("SELECT payload FROM runtime_values INDEXED BY runtime_values_case_member WHERE namespace='worker_invocations' AND json_extract(payload,'$.case_id')=?",(cid,)):
            records.extend(worker_records(content.decode(json.loads(row[0])))[0])
        for row in db.execute('SELECT effect_id,payload_json FROM runtime_v2_effects WHERE case_id=?',(cid,)):
            records.append(dict(kind='native:runtime_v2_effects',ticker=ticker,id=row[0],parent=cid,data=content.decode(json.loads(row[1]))))
        memory.execute('INSERT INTO object_current VALUES(?,?,?,?,?)',('native:runtime_v2_cases',ticker,cid,None,json.dumps(native)))
        for record in records:
            memory.execute('INSERT INTO object_current VALUES(?,?,?,?,?)',(record['kind'],ticker,record['id'],record.get('parent'),json.dumps(record['data'])))
        summary,_,_=project(Store(),ticker,dict(case_id=cid,semantic_day=native['trading_date'],received_at=created),[])
        result['cases'].append(dict(ticker=ticker,case_id=cid,status=native['status'],w4=native.get('w4_status'),has_trade_decision=bool(native.get('w3_trade_decision')),non_model_seconds=summary['non_model_seconds']))
print(json.dumps(result))
