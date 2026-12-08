"""One-shot, bounded first-BODY and Site capacity migration for this release.

Run with the corresponding old Writer quiesced, in the candidate image. No
article replay, cursor reset, new proof or authentication change is performed.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3


def migrate_body(path):
    db = sqlite3.connect(path, timeout=5)
    try:
        with db:
            columns = {r[1] for r in db.execute('PRAGMA table_info(live_articles)')}
            for name, definition in [('recovery_wait_started_at', 'TEXT'),
                                     ('recovery_retry_count', 'INTEGER NOT NULL DEFAULT 0')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE live_articles ADD COLUMN {name} {definition}')
            # Existing repeated recovery waits already consumed their opportunity.
            # Do not reset first_task_at, due_at, claim tokens, B/T, or Spool.
            changed = db.execute("UPDATE live_articles SET recovery_wait_started_at=coalesce(first_task_at,first_seen_at),"
                "recovery_retry_count=1 WHERE state IN ('FETCH_DUE','FETCHING') "
                "AND last_error='site_recovery_pending' AND recovery_wait_started_at IS NULL").rowcount
        return {'seeded_existing_recovery_waits': changed, 'schema': 'two additive scalar columns'}
    finally:
        db.close()


def migrate_site(repo, *, receipt=None, apply=False, restore=None):
    from doxagent.site_strategy.governance_repository import GovernanceRepository, capability_fingerprint
    from doxagent.site_strategy.governance_models import scope_identity_ids
    if apply and receipt:
        assert not Path(receipt).exists(), 'Keep the original migration receipt; use a new filename for a reviewed retry'
    g = GovernanceRepository(repo)
    wanted = {'publisher:newsfile': (4, 4), 'source:investorshub_ticker_news': (4, 8),
              'source:investing_ticker_news': (3, 6), 'source:yahoo_finance_news': (4, 6)}
    scopes = {key: g.get_scope(key) for key in wanted}
    assert all(scopes.values()), 'Expected production scopes must exist'
    identities = {key: repo.get_identity(key) for scope in scopes.values() for key in scope_identity_ids(scope)}
    sites = {scope.owner_site_id: repo.get_strategy(scope.owner_site_id) for scope in scopes.values()}
    assert all(identities.values()) and all(sites.values())
    before = {'scopes': {k: v.model_dump(mode='json') for k,v in scopes.items()},
              'identities': {k: v.model_dump(mode='json') for k,v in identities.items()},
              'sites': {k: v.model_dump(mode='json') for k,v in sites.items()}}
    summary = {'identities': {}, 'sites': {}, 'scopes': {}, 'preserved_proofs': 0, 'preserved_recoveries': 0}
    original = repo.transaction
    with original() as db:
        # Use existing CAS apply functions in ONE configuration transaction.
        # This temporary wrapper is local to the one-shot process only.
        @contextmanager
        def nested():
            yield db
        repo.transaction = nested
        try:
            fingerprints = {}
            for scope in scopes.values():
                for key in scope_identity_ids(scope):
                    identity = identities[key]
                    fingerprints[scope.scope_id,key] = capability_fingerprint(repo, scope, identity, repo.get_egress(identity.egress_id))
            for scope_id, (capacity, scope_capacity) in wanted.items():
                scope = scopes[scope_id]
                for key in scope_identity_ids(scope):
                    identity = repo.get_identity(key)
                    target = restore['identities'][key]['access']['max_concurrency'] if restore else capacity
                    if identity.access.max_concurrency != target and (restore or identity.access.max_concurrency < target):
                        summary['identities'][key] = [identity.access.max_concurrency, target]
                        repo.apply_identity(identity.model_copy(update={'access': identity.access.model_copy(update={'max_concurrency': target})}),
                            expected_revision=identity.revision, actor='source-latency-20261208')
                site = repo.get_strategy(scope.owner_site_id)
                site_target = restore['sites'][site.site_id]['access']['max_concurrency'] if restore else scope_capacity
                if site.access.max_concurrency != site_target and (restore or site.access.max_concurrency < site_target):
                    summary['sites'][site.site_id] = [site.access.max_concurrency, site_target]
                    repo.apply_strategy(site.model_copy(update={'access': site.access.model_copy(update={'max_concurrency': site_target})}),
                        expected_revision=site.revision, actor='source-latency-20261208', enabled=repo.get_head(site.site_id).enabled)
                if scope.source_id in {'investorshub_ticker_news','investing_ticker_news'}:
                    plan = {**scope.verification_plan, 'crawler_routing': 'active_pool', 'max_parallel_concurrency': scope_capacity}
                    if restore:
                        plan = dict(scope.verification_plan)
                        previous = restore['scopes'][scope_id]['verification_plan']
                        for field in ('crawler_routing','max_parallel_concurrency'):
                            if field in previous:plan[field] = previous[field]
                            else:plan.pop(field,None)
                    if plan != scope.verification_plan:
                        summary['scopes'][scope_id] = scope_capacity
                        g.apply_scope(scope.model_copy(update={'verification_plan': plan}), expected_revision=scope.revision)
            # Access capacity/revisions are part of the existing fingerprint.
            # Rebase ONLY exact previously valid fingerprints for this purely
            # capacity change; never refresh timestamps or create a capability.
            before['runtimes'] = {}
            before['recoveries'] = {}
            for scope_id, old_scope in scopes.items():
                scope = g.get_scope(scope_id)
                runtime_key = scope.verification_plan.get('legacy_runtime_key', f'scope:{scope_id}')
                state = repo.get_runtime(runtime_key)
                before['runtimes'][runtime_key] = state.model_dump(mode='json')
                changed = False
                for key in scope_identity_ids(scope):
                    identity = repo.get_identity(key)
                    new = capability_fingerprint(repo, scope, identity, repo.get_egress(identity.egress_id))
                    old = fingerprints[scope_id,key]
                    combination = key
                    if scope.verification_plan.get('legacy_runtime_key'):
                        combination = next((c.combination_id for c in repo.get_strategy(scope.owner_site_id).access.combinations
                                            if (c.identity_id or c.profile_id) == key), key)
                    member = state.combinations.get(combination)
                    if member and new != old:
                        for proof in member.capabilities.values():
                            if proof.get('fingerprint') == old:
                                proof['fingerprint'] = new
                                changed = True
                                summary['preserved_proofs'] += 1
                    recovery = g.get_recovery(key)
                    if recovery and recovery.scope_id == scope_id and recovery.fingerprint == old and new != old:
                        before['recoveries'][key] = recovery.model_dump(mode='json')
                        g._write_recovery(db, recovery.model_copy(update={'fingerprint': new, 'generation': recovery.generation+1}))
                        summary['preserved_recoveries'] += 1
                if changed:
                    generation = state.generation
                    state.generation += 1
                    repo.save_runtime(state, expected_generation=generation)
            if not apply:
                db.rollback()
            elif receipt:
                os.umask(0o077)
                target = Path(receipt)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps({'before': before, 'summary': summary}, indent=2), encoding='utf-8')
                target.chmod(0o600)
        finally:
            repo.transaction = original
    return {**summary, 'applied': apply}


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('kind', choices=['body','site','site-rollback']); p.add_argument('--apply', action='store_true')
    p.add_argument('--receipt'); a=p.parse_args()
    from doxagent.settings import DoxAgentSettings
    settings=DoxAgentSettings()
    if a.kind == 'body':
        assert a.apply, 'BODY migration requires --apply after Writer quiescence'
        result=migrate_body(settings.message_bus_v2_sqlite_path)
    else:
        from doxagent.site_strategy.repository import SiteStrategyRepository
        repo=SiteStrategyRepository(settings.site_access_sqlite_path)
        try:
            if a.kind == 'site-rollback':
                assert a.apply and a.receipt
                result=migrate_site(repo, apply=True, restore=json.loads(Path(a.receipt).read_text())['before'])
            else:result=migrate_site(repo, receipt=a.receipt, apply=a.apply)
        finally: repo.close()
    print(json.dumps(result))
