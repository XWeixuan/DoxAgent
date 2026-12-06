"""CAS-protected narrow IR config patches. Preview unless --apply is given."""
import argparse
import copy
import json
from datetime import datetime, timezone
from pathlib import Path

GROUPS = {
    'snow': ['snow.press'],
    'cohr-rklb': ['cohr.corporate', 'cohr.financial', 'rklb.ir'],
    'nir-old': ['xene.press', 'prax.press', 'rgnx.press', 'cgem.press', 'usar.press'],
    'nir-new': ['gpcr.press', 'kod.press', 'absi.press'],
}
SOURCE_ID = 'corporate_ir_press_releases'


def parameters(source, group):
    from doxagent.message_bus_v2.corporate_ir.snowflake import LISTING_URL
    result = copy.deepcopy(source.default_parameters)
    selected = set(GROUPS[group]); changes = []
    for entry in result['endpoints']:
        if entry['endpoint_id'] not in selected:
            continue
        selected.remove(entry['endpoint_id'])
        before = copy.deepcopy(entry)
        if group == 'snow':
            entry['entry_url'] = LISTING_URL
            entry['revision'] = max(4, entry['revision'])
        else:
            entry['parser_parameters']['http_route'] = 'sg-standard-1'
            if entry != before:
                entry['revision'] += 1
        if before != entry:
            changes.append({'endpoint_id': entry['endpoint_id'], 'before': before, 'after': copy.deepcopy(entry)})
    if selected:
        raise ValueError('Missing configured endpoints: ' + ','.join(sorted(selected)))
    return result, changes


def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=GROUPS)
    parser.add_argument('--expected-version', type=int, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--receipt', type=Path)
    args = parser.parse_args()

    class GuardedRepository(MessageBusV2Repository):
        def _save_source_tx(self, connection, source):
            actual = connection.execute('SELECT version FROM source_definitions WHERE source_id=?', (source.source_id,)).fetchone()
            if not actual or actual[0] != args.expected_version:
                raise RuntimeError('Source version changed; reread and rebuild the narrow patch')
            super()._save_source_tx(connection, source)

    repo = GuardedRepository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    source = repo.get_source(SOURCE_ID)
    if source.version != args.expected_version:
        raise RuntimeError('Expected source v' + str(args.expected_version) + ', actual v' + str(source.version))
    params, changes = parameters(source, args.group)
    receipt = {'at': datetime.now(timezone.utc).isoformat(),
               'group': args.group, 'before_version': source.version, 'changes': changes, 'applied': False}
    if args.apply and changes:
        if not args.receipt:
            raise ValueError('--receipt is required for an applied patch')
        args.receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Preserve field prevalues before the authorized control-plane mutation.
        args.receipt.write_text(json.dumps(receipt, indent=2), encoding='utf-8')
        updated = MessageBusV2Service(repo, enrichment_queue_enabled=True).update_source(
            SOURCE_ID, {'default_parameters': params}, actor=UpdateActor.USER,
            reason='IR reliability 20261206: ' + args.group)
        receipt.update(applied=True, after_version=updated.version)
        args.receipt.write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in receipt.items() if k != 'changes'} |
                     {'changed_endpoints': [x['endpoint_id'] for x in changes]}))


if __name__ == '__main__':
    main()
