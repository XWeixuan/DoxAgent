"""One-time, bounded old Fact cleanup. Invoke under the existing release lock."""
import json
from datetime import datetime
import sqlite3
from contextlib import closing
from pathlib import Path

from doxagent.event_library.repository import EventLibraryRepository
from doxagent.ticker_initialization.repository import InitializationRepository
from .fact_periods import period
from .journal import RuntimeJournal
from .repository import SQLitePersistentRuntimeV2Repository
from doxagent.v2_read.native_content import NativeContent


def cleanup(data_root, at, *, apply=False, highwater=None):
    root=Path(data_root);path=root/'runtime/runtime.sqlite3'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        start,end=period(db,at)
        highwater=highwater if highwater is not None else db.execute('SELECT coalesce(max(rowid),0) FROM runtime_v2_candidates').fetchone()[0]
        tickers=[r[0] for r in db.execute('SELECT DISTINCT ticker FROM runtime_v2_candidates')]
        if apply:
            columns={r[1] for r in db.execute('PRAGMA table_info(runtime_v2_candidates)')}
            if not {'o2_disposition','o2_retry_period_id'} <= columns:
                raise ValueError('deploy finite-lifecycle schema before applying cleanup')
        if apply and db.execute("SELECT 1 FROM runtime_tasks INDEXED BY runtime_tasks_recovery_active WHERE status IN ('PENDING','RUNNING') AND status='RUNNING' AND kind IN ('MAINTENANCE','SWEEP') LIMIT 1").fetchone():
            raise ValueError('drain maintenance before cleanup')
    control=InitializationRepository(root/'initialization/control.sqlite3',initialize=False)
    runtime=object.__new__(SQLitePersistentRuntimeV2Repository);runtime.path=path;runtime.content=NativeContent(path)
    report=dict(at=at.isoformat(),highwater=highwater,apply=apply,tickers=[])
    for ticker in tickers:
        revision=control.active_revision(ticker)
        if revision is None:raise ValueError('missing active revision: '+ticker)
        event_path=Path(revision['artifacts']['event_library']['root'])/'US'/ticker/'event_library.sqlite3'
        library=EventLibraryRepository(event_path,read_only=not apply)
        stats=dict(ticker=ticker,drop=0,fresh=0,terminal=0,legacy_final_ids=[])
        after=''
        while True:
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                rows=db.execute("SELECT candidate_identity,created_at FROM runtime_v2_candidates WHERE ticker=? "
                                "AND daily_status='PENDING' AND rowid<=? AND candidate_identity>? "
                                "ORDER BY candidate_identity LIMIT 100",(ticker,highwater,after)).fetchall()
            if not rows:break
            ids=[r[0] for r in rows];marks=','.join('?' for _ in ids);scope='runtime-v2:'+ticker
            with library._read() as db:
                mapped={r['runtime_atomic_id']:r for r in db.execute('SELECT * FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',(scope,*ids))}
                seen={r[0] for r in db.execute('SELECT runtime_atomic_id FROM delta_items WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',(scope,*ids))}
            drops=[];terminals={}
            for identity,created in rows:
                disposition=mapped[identity]['disposition'] if identity in mapped else None
                if disposition in {'PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID'}:
                    terminals[identity]=disposition;stats['terminal']+=1
                elif disposition=='KEEP_PENDING':
                    drops.append(identity)
                elif datetime.fromisoformat(created)>=start:stats['fresh']+=1
                elif identity in seen:stats['legacy_final_ids'].append(identity)
                else:drops.append(identity)
            stats['drop']+=len(drops)
            if apply:
                outcomes=library.drop_unpublished(scope,drops)
                outcomes.update(terminals)
                runtime.settle_o2_outcomes(outcomes)
                # Only ACK published results when the active reference already covers the head.
                if revision['artifacts']['event_library']['version']>=library.published_version(ticker):
                    runtime.settle_o2_outcomes(terminals,activate=True)
            after=rows[-1][0]
        report['tickers'].append(stats)
    return report
