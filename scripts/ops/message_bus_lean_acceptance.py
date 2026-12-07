"""Bounded, read-only acceptance sample for the lean Bus/Collector backend.

No raw proof scans, Native history scan, new worker, configuration change or
model/network request. Program labels do not prove publisher-body correctness.
"""
from __future__ import annotations
import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC,datetime,timedelta
from pathlib import Path


def sample(bus_path,minutes=30,now=None):
    from doxagent.message_bus_v2.collection_plane.store import path_for
    from doxagent.message_bus_v2.dispatch_store import DispatchStore
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    now=now or datetime.now(UTC);since=now-timedelta(minutes=minutes)
    database=Path(bus_path).resolve();acquisition=path_for(database)
    report=dict(format='doxagent.bus-lean-acceptance.3',at=now.isoformat(),since=since.isoformat(),
        limits=['First-seen cohort is bounded to 128 articles, not all historical/frozen work.',
                'At most 32 selected result documents are inspected for B/T diagnostics.',
                'No upstream coverage, publisher FULL quality or production CPU saving is inferred.',
                'Exact raw polling-slot statistics have retired; no fabricated zero.'])
    with closing(sqlite3.connect(acquisition.as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
        db.row_factory=sqlite3.Row
        row=db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        version=json.loads(row[0]).get('version') if row else 2
        report['collector_schema']=version
        if version==3:
            report['physical_hours']=[dict(r) for r in db.execute('SELECT h.*,w.source_id FROM collector_hour h '
                'JOIN collector_work w USING(work_id) WHERE hour>=? ORDER BY hour,work_id LIMIT 512',
                (since.replace(minute=0,second=0,microsecond=0).isoformat(),))]
            report['unacked_sample']=[dict(r) for r in db.execute('SELECT capture_id,source_id,observed_at,not_before '
                'FROM capture_inbox ORDER BY not_before,source_id,observed_at LIMIT 32')]
        else:
            report['physical_hours']=None
            report['collector_note']='Original schema-2 owner still active; raw proof probe retired.'
    repo=MessageBusV2Repository(database,initialize=False)
    try:
        with repo._connect() as db:
            rows=[dict(r) for r in db.execute('SELECT article_key,source_id,first_seen_at,state,outcome,last_error,'
                'initial_outcome,initial_request_at,initial_result_at,execution_spent_ms,first_task_at,result_ref '
                'FROM live_articles WHERE first_seen_at>=? AND first_seen_at<? '
                "AND state!='MERGED' ORDER BY first_seen_at,article_key LIMIT 129",(since.isoformat(),now.isoformat()))]
            report['cohort_partial']=len(rows)>128;rows=rows[:128]
            sources=defaultdict(lambda:dict(articles=0,initial_full=0,initial_pending=0,deadline_result=0))
            targets=defaultdict(int)
            for row in rows:
                source=sources[row['source_id']];source['articles']+=1
                source['initial_full']+=row['initial_outcome'] in {'FULL','SHORT_FULL'}
                source['initial_pending']+=row['initial_result_at'] is None
                source['deadline_result']+=row['last_error']=='deadline_exceeded'
                for target in DispatchStore.article(db,row['article_key']).values():
                    targets[target['state']]+=1
            report['sources']=dict(sources);report['target_states']=dict(targets)
        from doxagent.v2_read.native_content import MARKER
        def shallow(value):
            if isinstance(value,dict) and MARKER in value:
                if int(value.get('bytes',65537)) > 65536:
                    return {}
                return json.loads(repo.content.files.read_all(value[MARKER]))
            return value if isinstance(value,dict) else {}
        diagnostics=[]
        failures=[r for r in rows if r['initial_result_at'] and r['initial_outcome'] not in ('FULL','SHORT_FULL','NOT_APPLICABLE') and r['result_ref']]
        report['budget_diagnostics_partial']=len(failures)>32
        for row in failures[:32]:
            value=shallow(json.loads(row['result_ref']))
            metadata=shallow(value.get('metadata',{}));meta=shallow(metadata.get('media_enrichment',{}))
            diagnostics.append(dict(article_key=row['article_key'],source_id=row['source_id'],
                budget_limit=meta.get('budget_limit') or shallow(meta.get('diagnostics',{})).get('budget_limit') or 'UNCONFIRMED',
                execution_spent_ms=row['execution_spent_ms'],first_task_at=row['first_task_at']))
        report['deadline_samples']=diagnostics
        report['articles']=[{k:v for k,v in r.items() if k!='result_ref'} for r in rows]
    finally:repo.close()
    report['files']={str(p):p.stat().st_size if p.exists() else 0 for path in (database,acquisition)
        for p in (path,Path(str(path)+'-wal'))}
    report['cgroup']={}
    for name in ('cpu.stat','memory.current','io.stat'):
        path=Path('/sys/fs/cgroup')/name
        if path.is_file():report['cgroup'][name]=path.read_text(encoding='utf-8')[:4096]
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--bus-path')
    parser.add_argument('--minutes',type=int,choices=range(1,121),default=30);args=parser.parse_args()
    if not args.bus_path:
        from doxagent.settings import DoxAgentSettings
        args.bus_path=DoxAgentSettings().message_bus_v2_sqlite_path
    print(json.dumps(sample(args.bus_path,args.minutes),ensure_ascii=True))


if __name__=='__main__':main()
