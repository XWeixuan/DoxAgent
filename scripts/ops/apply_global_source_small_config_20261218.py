"""Preview or idempotently apply the verified Nautilus/market locator corrections."""
import argparse
import json
import sqlite3
from pathlib import Path

LOCATORS = {'ORKA':'arca-biopharma-news', 'BIOA':'bioage-labs-inc-news'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from doxagent.settings import DoxAgentSettings
    path = Path(DoxAgentSettings().message_bus_v2_sqlite_path).resolve()
    db = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=2)
    rows = {}
    for bid in ['IONQ:ionq_nautilus_rss', *(t+':investing_ticker_news' for t in LOCATORS)]:
        rows[bid] = json.loads(db.execute('select data_json from ticker_source_bindings where binding_id=?', (bid,)).fetchone()[0])
    db.close()
    expected = {'IONQ:ionq_nautilus_rss': {'http_routes':['de-standard-1']}, **{
        t+':investing_ticker_news': {'listing_url':'https://www.investing.com/equities/'+slug} for t, slug in LOCATORS.items()}}
    print(json.dumps({'apply':args.apply, 'bindings':{bid:{'version':row['version'], 'desired':expected[bid]} for bid,row in rows.items()}}))
    if not args.apply:
        return
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.schema import UpdateActor
    repo = MessageBusV2Repository(path, initialize=False)
    service = MessageBusV2Service(repo, enrichment_queue_enabled=True)
    with repo.atomic_intake():
        for bid, patch in expected.items():
            current = repo.get_binding(bid)
            if current.version != rows[bid]['version']:
                raise RuntimeError('Binding changed during preview: '+bid)
            parameters = dict(current.source_parameters)
            if all(parameters.get(k) == v for k,v in patch.items()):
                continue
            parameters.update(patch)
            service.update_binding(bid, {'source_parameters':parameters}, actor=UpdateActor.AGENT,
                reason='2026-12-18 verified original official entry/egress; retain cadence, body and admission')
        source = service.require_source('ionq_nautilus_rss')
        if source.default_parameters.get('http_routes') != ['de-standard-1']:
            service.update_source(source.source_id, {'default_parameters':{**source.default_parameters, 'http_routes':['de-standard-1']}},
                actor=UpdateActor.AGENT, reason='2026-12-18 align Nautilus default with verified binding egress')


if __name__ == '__main__':
    main()
