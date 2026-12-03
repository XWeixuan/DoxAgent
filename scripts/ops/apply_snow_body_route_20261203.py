"""Apply the verified SNOW BODY-only route without changing polling or bindings."""
import argparse
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.message_bus_v2.service import MessageBusV2Service

def configure(bus):
    old = bus.repository.get_source('corporate_ir_press_releases')
    params = dict(old.default_parameters)
    endpoints = [dict(e) for e in params['endpoints']]
    entry = next(e for e in endpoints if e['endpoint_id'] == 'snow.press')
    parser = dict(entry.get('parser_parameters', {}))
    if parser.get('body_http_route') == 'us-standard-5':
        return old
    parser['body_http_route'] = 'us-standard-5'
    entry.update(parser_parameters=parser, revision=entry['revision'] + 1)
    params['endpoints'] = endpoints
    return bus.update_source(old.source_id, {'default_parameters': params},
        actor=UpdateActor.AGENT, reason='SNOW official financial release verified FULL on existing US BODY route')

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt', type=Path, required=True)
    a = p.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        a.receipt.parent.mkdir(parents=True, exist_ok=True)
        with a.receipt.open('x', encoding='utf-8') as f:
            json.dump(repo.get_source('corporate_ir_press_releases').model_dump(mode='json'), f)
        new = configure(MessageBusV2Service(repo))
        print(json.dumps({'source': new.source_id, 'version': new.version}))
    finally:
        repo.close()
