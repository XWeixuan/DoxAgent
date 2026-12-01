"""Narrow control-plane repair; preserve enabled sets, custom URLs and cadence."""
import argparse
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.message_bus_v2.market_locators import VERIFIED_TICKER_PAGES


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    bus = MessageBusV2Service(repo)
    patches = {}
    for variant, pages in VERIFIED_TICKER_PAGES.items():
        source = repo.get_source(variant + '_ticker_news')
        parameters = source.default_parameters
        merged = {**pages, **parameters.get('ticker_pages', {})}
        if merged != parameters.get('ticker_pages', {}):
            patches[source.source_id] = {'default_parameters': {**parameters, 'ticker_pages': merged}}
    source = repo.get_source('benzinga_news')
    constraints = source.scheduler_constraints.model_dump(mode='json')
    # Live authenticated response reports 250 req/s and 4000 req/min. Keep a
    # conservative 4 req/s ceiling and serial transport; 1 req/s was below the
    # current 19-ticker / 15-second schedule even before empty-query fallback.
    if constraints['minimum_request_gap_seconds'] == 1:
        patches[source.source_id] = {'scheduler_constraints': {**constraints, 'minimum_request_gap_seconds': .25}}
    source = repo.get_source('ibkr_news')
    constraints = source.scheduler_constraints.model_dump(mode='json')
    if constraints == {'capacity_mode': 'fixed', 'minimum_request_gap_seconds': 1.0, 'max_concurrency': 1}:
        # Keep the existing one-send-per-second ceiling. Permit bounded pending
        # SDK requests so one slow ticker does not hold the entire roster.
        patches[source.source_id] = {'scheduler_constraints': {**constraints, 'capacity_mode': 'adaptive', 'max_concurrency': 4}}
    if args.apply:
        os.umask(0o077)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        if args.receipt.exists():
            raise RuntimeError('Receipt exists; inspect before rerunning')
        args.receipt.write_text(json.dumps({sid: repo.get_source(sid).model_dump(mode='json') for sid in patches}, indent=2))
        for sid, patch in patches.items():
            old = repo.get_source(sid)
            new = bus.update_source(sid, patch, actor=UpdateActor.AGENT,
                reason='Restore verified new-ticker locators and align Benzinga pacing with authenticated limits')
            assert old.default_polling_config == new.default_polling_config
    print(json.dumps({'apply': args.apply, 'patches': patches}))


if __name__ == '__main__':
    main()
