"""One FCC source slot for healthy APIs alongside its two long search connections."""
import argparse
import json


def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.schema import UpdateActor
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--expected-version', type=int, required=True)
    args = p.parse_args()
    sid = 'fcc_space_filings'
    class Repo(MessageBusV2Repository):
        def _save_source_tx(self, db, source):
            row = db.execute('SELECT version FROM source_definitions WHERE source_id=?', (sid,)).fetchone()
            if source.source_id != sid or row[0] != args.expected_version:
                raise RuntimeError('FCC configuration changed')
            return super()._save_source_tx(db, source)
    repo = Repo(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    source = repo.get_source(sid)
    if source.version != args.expected_version or source.scheduler_constraints.max_concurrency != 2:
        raise RuntimeError('inspect current FCC capacity before applying')
    constraints = source.scheduler_constraints.model_copy(update={'max_concurrency': 3})
    if args.apply:
        source = MessageBusV2Service(repo).update_source(sid, {'scheduler_constraints': constraints.model_dump()},
            actor=UpdateActor.AGENT,
            reason='12 FCC queries after ASTS activation: measured 7-23s admission for 0.2-1.7s APIs; allow one API slot beside two existing search connections; preserve cadence, host connection cap and global HTTP budget')
    print(json.dumps({'applied': args.apply, 'source': sid, 'version': source.version,
        'before': 2, 'after': 3, 'minimum_gap_seconds': constraints.minimum_request_gap_seconds,
        'tickers': [b.ticker for b in repo.list_bindings(source_id=sid) if b.enabled]}))


if __name__ == '__main__':
    main()
