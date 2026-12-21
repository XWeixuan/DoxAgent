"""One-shot control-plane policy update; no scheduler, history reset, or IR mutation."""
import argparse
import hashlib
import json

from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings

POLICIES = {
    'power_magazine_energy': ('rss_only', ['parallel', 'rss_only']),
    'wccftech_hardware': ('http_only', ['parallel', 'http_only']),
    'quantum_insider': ('http_only', ['parallel', 'http_only']),
    'register_software_cloud_security': ('http_primary', ['parallel', 'http_primary']),
}


def ir_digest(repo):
    values = [repo.get_source('corporate_ir_press_releases').model_dump(mode='json')]
    values += [b.model_dump(mode='json') for b in sorted(
        repo.list_bindings(source_id='corporate_ir_press_releases'), key=lambda b: b.binding_id)]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--rollback', action='store_true')
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    service = MessageBusV2Service(repo)
    before_ir = ir_digest(repo)
    changes = []
    for sid, (policy, allowed) in POLICIES.items():
        source = service.require_source(sid)
        desired = 'parallel' if args.rollback else policy
        assert source.default_parameters.get('discovery_mode') == 'http_rss_race', sid
        patch = {
            'parameter_schema': {**source.parameter_schema, 'properties': {
                **source.parameter_schema.get('properties', {}),
                'rss_http_policy': {'type': 'string', 'enum': allowed}}},
            'default_parameters': {**source.default_parameters, 'rss_http_policy': desired},
        }
        change = {'source_id': sid, 'version_before': source.version,
                  'policy_before': source.default_parameters.get('rss_http_policy', 'parallel'),
                  'policy_after': desired}
        if args.apply and source.default_parameters.get('rss_http_policy') != desired:
            updated = service.update_source(sid, patch, actor=UpdateActor.USER,
                reason='2026-12-21 approved proxy bandwidth policies' + (' rollback' if args.rollback else ''))
            change['version_after'] = updated.version
        changes.append(change)
    assert ir_digest(repo) == before_ir, 'IR configuration changed'
    print(json.dumps({'applied': args.apply, 'changes': changes, 'ir_unchanged': True,
                      'ir_digest': before_ir}, sort_keys=True))


if __name__ == '__main__':
    main()
