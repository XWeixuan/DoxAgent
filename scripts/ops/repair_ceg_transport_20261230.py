"""Use the verified existing curl/direct path for CEG; preserve every other IR setting."""
import copy
import json
from pathlib import Path


def apply(bus, expected_version):
    from doxagent.message_bus_v2.schema import UpdateActor
    with bus.repository.atomic_intake():
        source = bus.require_source('corporate_ir_press_releases')
        if source.version != expected_version:
            raise RuntimeError('IR configuration changed')
        params = copy.deepcopy(source.default_parameters)
        entry = next(x for x in params['endpoints'] if x['endpoint_id'] == 'ceg.press')
        if entry['parser_parameters'].get('http_route') == 'direct':
            return {'changed': False, 'version': source.version}
        assert entry['owner_ticker'] == 'CEG' and entry['entry_url'].startswith('https://www.constellationenergy.com/content/')
        assert not entry['parser_parameters'].get('http_route')
        entry['parser_parameters']['http_route'] = 'direct'
        entry['revision'] += 1
        updated = bus.update_source(source.source_id, {'default_parameters': params}, actor=UpdateActor.USER,
            reason='CEG existing HTTPX path denied; use verified curl/direct transport with unchanged endpoint and cadence')
        return {'changed': True, 'before_version': source.version, 'version': updated.version}


if __name__ == '__main__':
    import os,sys
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        bus = MessageBusV2Service(repo)
        backup = Path('/data/bus/ceg-before-20261230.private.json')
        if not backup.exists():backup.write_text(bus.require_source('corporate_ir_press_releases').model_dump_json())
        print(json.dumps(apply(bus, int(sys.argv[1]))))
    finally:repo.close()
