"""Apply one verified IR route without changing polling or bindings."""
import argparse
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.message_bus_v2.service import MessageBusV2Service

def configure(bus, endpoint_id='snow.press'):
    old = bus.repository.get_source('corporate_ir_press_releases')
    params = dict(old.default_parameters)
    endpoints = [dict(e) for e in params['endpoints']]
    entry = next(e for e in endpoints if e['endpoint_id'] == endpoint_id)
    field, route = {
        'snow.press': ('body_http_route', 'us-standard-5'),
        'rklb.updates': ('http_route', 'sg-standard-1'),
    }[endpoint_id]
    parser = dict(entry.get('parser_parameters', {}))
    if parser.get(field) == route:
        return old
    parser[field] = route
    entry.update(parser_parameters=parser, revision=entry['revision'] + 1)
    params['endpoints'] = endpoints
    return bus.update_source(old.source_id, {'default_parameters': params},
        actor=UpdateActor.AGENT, reason=endpoint_id+' listing/BODY contract verified on existing fixed route '+route)

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt', type=Path, required=True)
    p.add_argument('--endpoint', choices=['snow.press', 'rklb.updates'], default='snow.press')
    a = p.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        a.receipt.parent.mkdir(parents=True, exist_ok=True)
        with a.receipt.open('x', encoding='utf-8') as f:
            json.dump(repo.get_source('corporate_ir_press_releases').model_dump(mode='json'), f)
        new = configure(MessageBusV2Service(repo), a.endpoint)
        print(json.dumps({'source': new.source_id, 'version': new.version}))
    finally:
        repo.close()
