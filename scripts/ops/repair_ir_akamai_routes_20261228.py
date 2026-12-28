"""Narrow, CAS-protected fixed-route repair for verified IR Akamai refusals."""
import copy
import json
import os
from pathlib import Path

SOURCE_ID = 'corporate_ir_press_releases'
ROUTES = {
    **dict.fromkeys(['cohr.corporate', 'cohr.financial', 'rklb.ir', 'rgnx.press',
                     'prax.press', 'cgem.press', 'usar.press', 'gpcr.press'], 'tr-standard-1'),
    **dict.fromkeys(['fly.press', 'mnov.press', 'bioa.press', 'bhvn.press',
                     'tara.press', 'tgtx.press', 'ocs.press'], 'jp-standard-6'),
}


def parameters(source):
    params = copy.deepcopy(source.default_parameters)
    changes = []
    found = set()
    for entry in params['endpoints']:
        route = ROUTES.get(entry['endpoint_id'])
        if not route:
            continue
        found.add(entry['endpoint_id'])
        old = entry['parser_parameters'].get('http_route', 'direct')
        if old == route:
            continue
        entry['parser_parameters']['http_route'] = route
        entry['revision'] = entry.get('revision', 1) + 1
        changes.append({'id': entry['endpoint_id'], 'before': old, 'after': route})
    if found != set(ROUTES):
        raise ValueError('Missing IR endpoints: ' + ','.join(sorted(set(ROUTES) - found)))
    return params, changes


def apply(bus, *, expected_version):
    from doxagent.message_bus_v2.schema import UpdateActor

    with bus.repository.atomic_intake():
        source = bus.require_source(SOURCE_ID)
        if source.version != expected_version:
            raise RuntimeError('IR source version changed; reread the current configuration')
        params, changes = parameters(source)
        if not changes:
            return {'changed': False, 'version': source.version}
        updated = bus.update_source(SOURCE_ID, {'default_parameters': params}, actor=UpdateActor.USER,
            reason='Repair verified IR Akamai refusals using fixed TR/JP routes; preserve cadence and contracts')
        return {'changed': True, 'before_version': source.version, 'version': updated.version, 'changes': changes}


def main():
    import argparse
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-version', type=int, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        bus = MessageBusV2Service(repo)
        before = bus.require_source(SOURCE_ID)
        if not args.receipt.exists():
            with args.receipt.open('x') as file:
                file.write(before.model_dump_json())
        print(json.dumps(apply(bus, expected_version=args.expected_version)))
    finally:
        repo.close()


if __name__ == '__main__':
    main()
