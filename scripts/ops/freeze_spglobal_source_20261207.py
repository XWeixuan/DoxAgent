"""Explicit owner-requested freeze/unbind. Preserve source and message history."""
import argparse
import json
import os
from pathlib import Path

SID = 'spglobal_metals_mining'


def freeze(repo, service, *, expected_version, receipt):
    source = repo.get_source(SID)
    bindings = repo.list_bindings(source_id=SID)
    if not source.enabled and not bindings:
        return {'already_frozen': True, 'source_version': source.version, 'unbound': []}
    if source.version != expected_version:
        raise RuntimeError('Source version changed; reread before applying')
    if any(repo.list_buffer(b.binding_id) for b in bindings):
        raise RuntimeError('Buffered messages exist; do not force-publish old messages while removing subscriptions')
    before = {'source': source.model_dump(mode='json'),
              'bindings': [b.model_dump(mode='json') for b in bindings]}
    receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with receipt.open('x', encoding='utf-8') as f:
        json.dump(before, f, indent=2)
    from doxagent.message_bus_v2.schema import UpdateActor
    reason = 'Owner requested freeze after persistent S&P access failure; preserve history'
    if source.enabled:
        source = service.disable_source(SID, actor=UpdateActor.USER, reason=reason)
    removed = []
    for binding in bindings:
        service.delete_binding(binding.binding_id, actor=UpdateActor.USER, reason=reason)
        removed.append(binding.ticker)
    assert not repo.get_source(SID).enabled and not repo.list_bindings(source_id=SID)
    return {'source_id': SID, 'source_version': source.version, 'enabled': False, 'unbound': removed}


def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-version', type=int, required=True)
    parser.add_argument('--receipt', type=Path)
    args = parser.parse_args()
    os.umask(0o077)

    class GuardedRepository(MessageBusV2Repository):
        def _save_source_tx(self, connection, source):
            row = connection.execute('SELECT version FROM source_definitions WHERE source_id=?', (SID,)).fetchone()
            if source.source_id != SID or not row or row[0] != args.expected_version:
                raise RuntimeError('Source changed while preparing the freeze')
            super()._save_source_tx(connection, source)

    repo = GuardedRepository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    if not args.apply:
        print(json.dumps({'apply': False, 'source_id': SID, 'version': repo.get_source(SID).version,
                          'bindings': [b.ticker for b in repo.list_bindings(source_id=SID)]}))
        return
    if not args.receipt:
        raise ValueError('--receipt required for mutation')
    print(json.dumps(freeze(repo, MessageBusV2Service(repo),
                           expected_version=args.expected_version, receipt=args.receipt)))


if __name__ == '__main__':
    main()
