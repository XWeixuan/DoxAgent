"""One-time, bounded old Fact cleanup. Invoke under the existing release lock."""
import json
from datetime import datetime
from doxagent.semantic_clock import EASTERN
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
    if at.tzinfo is None:raise ValueError('cleanup at must include timezone')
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
    journal=RuntimeJournal(path,initialize=False,clock=lambda:at) if apply else None
    report=dict(at=at.isoformat(),highwater=highwater,apply=apply,tickers=[])
    for ticker in tickers:
        revision=control.active_revision(ticker)
        if revision is None:raise ValueError('missing active revision: '+ticker)
        event_path=Path(revision['artifacts']['event_library'].get('root') or root/'events')/'US'/ticker/'event_library.sqlite3'
        if not event_path.is_file():raise ValueError('missing event library: '+str(event_path))
        library=EventLibraryRepository(event_path,read_only=not apply)
        stats=dict(ticker=ticker,drop=0,fresh=0,terminal=0,legacy_final_ids=[],retired_tasks=0)
        with library._read() as db:
            stats['native_runtime_keep']=db.execute("SELECT count(*) FROM runtime_atomic_mappings WHERE runtime_scope=? AND disposition='KEEP_PENDING'",('runtime-v2:'+ticker,)).fetchone()[0]
        after=('', '')
        while True:
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                rows=db.execute("SELECT candidate_identity,created_at FROM runtime_v2_candidates WHERE ticker=? "
                                "AND daily_status='PENDING' AND rowid<=? AND (created_at,candidate_identity)>(?,?) "
                                "ORDER BY created_at,candidate_identity LIMIT 100",(ticker,highwater,*after)).fetchall()
            if not rows:break
            ids=[r[0] for r in rows];marks=','.join('?' for _ in ids);scope='runtime-v2:'+ticker
            with library._read() as db:
                mapped={r['runtime_atomic_id']:r for r in db.execute('SELECT * FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',(scope,*ids))}
                seen={r[0] for r in db.execute('SELECT runtime_atomic_id FROM delta_items WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',(scope,*ids))}
            drops=[];terminals={};fresh=[]
            for identity,created in rows:
                disposition=mapped[identity]['disposition'] if identity in mapped else None
                if disposition in {'PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID'}:
                    terminals[identity]=disposition;stats['terminal']+=1
                elif disposition=='KEEP_PENDING':
                    drops.append(identity)
                elif datetime.fromisoformat(created)>=start:
                    stats['fresh']+=1;fresh.append(identity)
                elif identity in seen:stats['legacy_final_ids'].append(identity)
                else:drops.append(identity)
            stats['drop']+=len(drops)
            if apply:
                outcomes=library.drop_unpublished(scope,drops)
                outcomes.update(terminals)
                runtime.settle_o2_outcomes(outcomes)
                if fresh:
                    with journal.transaction(operation='o2.cleanup.fresh',expand=False) as db:
                        db.executemany('UPDATE runtime_v2_candidates SET maintenance_period_id=?,maintenance_end=? WHERE candidate_identity=? AND maintenance_period_id IS NULL',[(start.isoformat(),end.isoformat(),v) for v in fresh])
                # Only ACK published results when the active reference already covers the head.
                if revision['artifacts']['event_library']['version']>=library.published_version(ticker):
                    runtime.settle_o2_outcomes(terminals,activate=True)
            after=(rows[-1][1],rows[-1][0])
        # A valid registered old result must be reconciled before selecting final attempts.
        if stats['legacy_final_ids']:
            with library._read() as db:
                reusable=db.execute("SELECT run_id,bundle_path FROM maintenance_runs WHERE ticker=? AND base_version=? AND bundle_path IS NOT NULL AND stage!='PUBLISHED'",
                                    (ticker,library.published_version(ticker))).fetchall()
            stats['possible_result_recovery']=[dict(r) for r in reusable]
            if apply and reusable:
                raise ValueError('reconcile registered current-base results before cleanup: '+ticker)
        if apply:
            drop_remaining_keeps(library,runtime,ticker)
            stats['retired_tasks']=retire_old_tasks(journal,ticker,start)
            if stats['legacy_final_ids']:
                from doxagent.v2_control.repository import ControlRepository
                from doxagent.v2_control.repository import ControlError
                control_state=ControlRepository(journal)
                try:
                    identity=f'maintain235:{ticker}:{end.isoformat()}'
                    control_state.admit(identity,ticker)
                except ControlError:
                    runtime.settle_o2_outcomes(library.drop_unpublished('runtime-v2:'+ticker,stats['legacy_final_ids']))
                    stats['drop']+=len(stats['legacy_final_ids']);stats['legacy_final_ids']=[]
                else:
                    state=control_state.get(ticker)
                    if journal.get_task(identity) is None:journal.put_task(identity,ticker,'MAINTENANCE',dict(period235=True,period_start=start.isoformat(),cutoff=end.isoformat(),day=start.astimezone(EASTERN).date().isoformat(),scope='PERIOD',control_epoch=state['epoch'] if state else None),due_at=end)
                    with journal.transaction(operation='o2.cleanup.handoff',expand=False) as db:
                        row=db.execute("SELECT status,receipt FROM runtime_tasks WHERE id=?",(identity,)).fetchone()
                        receipt=json.loads(journal.content.text(row['receipt']))
                        if row['status']!='PENDING' or receipt.get('frame'):
                            raise ValueError('normal Maintain already frozen: '+identity)
                        receipt['legacy_final_ids']=sorted(set(receipt.get('legacy_final_ids',[]))|set(stats['legacy_final_ids']))
                        db.execute('UPDATE runtime_tasks SET receipt=? WHERE id=?',(journal.content.encode(receipt),identity))
                    stats['handoff_task']=identity
        report['tickers'].append(stats)
    return report


def drop_remaining_keeps(library,runtime,ticker):
    # Also close legacy Native KEEP obligations already ACKed by old Runtime.
    # Walk the existing scope/identity primary key once, without Delta payloads.
    after='';scope='runtime-v2:'+ticker
    while True:
        with library._read() as db:
            ids=[r[0] for r in db.execute("SELECT runtime_atomic_id FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id>? AND disposition='KEEP_PENDING' ORDER BY runtime_atomic_id LIMIT 100",(scope,after))]
        if not ids:break
        runtime.settle_o2_outcomes(library.drop_unpublished(scope,ids))
        after=ids[-1]


def retire_old_tasks(journal,ticker,before):
    # One release-time pass; no periodic scan or automatic old-job replay.
    with journal.transaction(write=False,expand=False) as db:
        ids=[r[0] for r in db.execute("SELECT id FROM runtime_tasks WHERE ticker=? AND kind='MAINTENANCE' AND status IN ('FAILED','HELD','PENDING') AND json_extract(inputs,'$.cutoff')<? AND json_extract(receipt,'$.maintenance_retired') IS NULL",(ticker,before.isoformat()))]
    count=0
    for identity in ids:
        task=journal.get_task(identity)
        if task['receipt'].get('maintenance_retired'):continue
        receipt={**task['receipt'],'maintenance_retired':journal.clock().isoformat(),'administrative_reason':'O2_FINITE_LIFECYCLE_CUTOVER'}
        with journal.transaction(operation='o2.cleanup.retire',expand=False) as db:
            count+=db.execute("UPDATE runtime_tasks SET status='FAILED',owner=NULL,lease_until=NULL,receipt=? WHERE id=? AND status IN ('FAILED','HELD','PENDING')",(journal.content.encode(receipt),identity)).rowcount
    return count


def main():
    import argparse
    from datetime import UTC
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',default='/data')
    parser.add_argument('--at',required=True)
    parser.add_argument('--highwater',type=int)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    if args.apply and args.highwater is None:parser.error('--apply requires the dry-run highwater')
    print(json.dumps(cleanup(args.data_root,datetime.fromisoformat(args.at),apply=args.apply,highwater=args.highwater),ensure_ascii=False))


if __name__=='__main__':main()
