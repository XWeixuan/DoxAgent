import json,sqlite3
from pathlib import Path
from datetime import UTC,datetime
p=Path('/data');read=Path(json.loads((p/'read/active.json').read_text())['path'])
with sqlite3.connect(read.as_uri()+'?mode=ro',uri=True,timeout=1) as db:checkpoint=db.execute("SELECT position FROM checkpoints WHERE source='runtime'").fetchone()[0]
with sqlite3.connect((p/'runtime/runtime.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=1) as db:
    head=db.execute("SELECT head FROM v2_source_state WHERE source='runtime'").fetchone()[0]
    oldest=db.execute('SELECT recorded_at FROM v2_source_outbox WHERE seq>? ORDER BY seq LIMIT 1',(checkpoint,)).fetchone()
print(json.dumps(dict(at=datetime.now(UTC).isoformat(),checkpoint=checkpoint,head=head,remaining=head-checkpoint,oldest=oldest[0] if oldest else None)))
