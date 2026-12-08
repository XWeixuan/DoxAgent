"""Install maintenance reference indexes in the Owner-fenced Collector window."""
from pathlib import Path
import sqlite3

INDEXES={
    'collector_work_plan':'collector_work(plan_id)',
    'inbox_plan':'capture_inbox(plan_id)',
    'collector_hour_plan':'collector_hour(plan_id)',
}


def install(path, *, apply=False):
    path=Path(path).resolve()
    with sqlite3.connect(path.as_uri()+'?mode='+('rw' if apply else 'ro'),uri=True,timeout=1) as db:
        before={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        missing=sorted(set(INDEXES)-before)
        if apply and missing:
            db.execute('BEGIN IMMEDIATE')
            for name in missing:
                db.execute('CREATE INDEX IF NOT EXISTS '+name+' ON '+INDEXES[name])
        return {'missing_before':missing,'applied':bool(apply and missing)}


def main():
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    print(json.dumps(install(args.database,apply=args.apply)))


if __name__=='__main__':
    main()
