"""On-demand replacement of one of Investing's two existing browser slots.

Uses the existing failover tasks/lock, runtime CAS, Profile owner and budgets.
Cooling Profiles stay on disk; a due business request is their recovery probe.
"""
import asyncio
from contextlib import AsyncExitStack
import json
import logging
import time

from .governance_models import investing_cold_pool, scope_active_identity_ids, scope_identity_ids
from .governance_repository import GovernanceRepository
from .schema import AccessEvent, CombinationRuntime, ProfileOperationalState, SiteRuntimeState, utc_now
from .storage import registry_io

logger = logging.getLogger(__name__)


def migrate_legacy_runtime(repo):
    """One bounded format normalization under the existing Registry owner.

    Old strict readers accept the existing capabilities JSON without knowing
    about the cold pool. No schema/table change or recurring migration task.
    """
    with repo._lock:
        rows = repo._connection.execute("select data_json from site_runtime "
            "where json_type(data_json,'$.active_pool_identity_ids') is not null").fetchall()
    for row in rows:
        raw = json.loads(row[0])
        members = raw.pop('active_pool_identity_ids')
        state = SiteRuntimeState.model_validate(raw)
        if members:
            scope = GovernanceRepository(repo).get_scope(state.runtime_key.removeprefix('scope:'))
            if not investing_cold_pool(scope) or not set(members) <= set(scope_identity_ids(scope)):
                raise ValueError('legacy active pair does not belong to configured cold pool')
            anchor = state.combinations.setdefault(scope.primary_identity_id, CombinationRuntime())
            anchor.capabilities['POOL_ROUTING'] = {'active_identity_ids':members}
        repo.save_runtime(state, expected_generation=state.generation)
    return len(rows)


def replacement(service, scope, *, maintenance_identity_id=None):
    repo = service.repository
    state = repo.get_runtime('scope:' + scope.scope_id)
    active = scope_active_identity_ids(scope, state)
    store = GovernanceRepository(repo)
    sessions = {s.identity_id for s in store.list_sessions() if s.state == 'OPEN'}
    if maintenance_identity_id:
        if maintenance_identity_id not in scope_identity_ids(scope):
            raise ValueError('maintenance_identity_not_in_scope')
        if maintenance_identity_id in active:
            return None
        member = state.combinations.get(maintenance_identity_id)
        if member and member.cooldown_until and member.cooldown_until > utc_now():
            raise RuntimeError('maintenance_identity_still_cooling_down')
        # Explicit human maintenance may need a challenged cold Profile. Lend
        # one existing slot, retaining the primary and any owned human scene.
        for retired in reversed(active):
            old = repo.get_identity(retired)
            profile = repo.get_profile(old.profile_id)
            recovery = store.get_recovery(retired)
            if (retired in sessions or profile.maintenance_session_id
                    or profile.operational_state is not ProfileOperationalState.AVAILABLE
                    or store.current_challenge(retired)
                    or recovery and recovery.phase != 'RESOLVED'):
                continue
            return retired, maintenance_identity_id
        raise RuntimeError('maintenance_active_slot_unavailable')
    for retired in active:
        health = state.combinations.get(retired)
        if not (health and health.state == 'COOLDOWN'
                and health.last_failure == 'http_429' and health.cooldown_until
                and health.cooldown_until > utc_now()):
            continue
        old = repo.get_identity(retired)
        profile = repo.get_profile(old.profile_id)
        recovery = store.get_recovery(retired)
        if (retired in sessions or profile.maintenance_session_id or store.current_challenge(retired)
                or recovery and recovery.phase != 'RESOLVED' and recovery.original_target_id):
            continue
        active_ips = {repo.get_egress(repo.get_identity(i).egress_id).observed_ip for i in active}
        for candidate in scope_identity_ids(scope):
            if candidate in active or candidate in sessions:
                continue
            identity = repo.get_identity(candidate)
            profile = repo.get_profile(identity.profile_id)
            egress = repo.get_egress(identity.egress_id)
            member = state.combinations.get(candidate)
            recovery = store.get_recovery(candidate)
            if (not identity.enabled or profile.operational_state is not ProfileOperationalState.AVAILABLE
                    or profile.maintenance_session_id or store.current_challenge(candidate)
                    or (recovery and recovery.phase != 'RESOLVED')
                    or (member and (member.manual_attention_required or member.probe_in_flight
                        or (member.cooldown_until and member.cooldown_until > utc_now())))
                    or not egress.enabled or egress.status != 'READY'
                    or not egress.observed_ip or egress.observed_ip in active_ips):
                continue
            return retired, candidate
    return None


def schedule(service, scope):
    if not investing_cold_pool(scope) or not scope.enabled or not replacement(service, scope):
        return None
    key = (scope.scope_id, 'COLD_STANDBY')
    previous = service.failover.tasks.get(key)
    if previous:
        if not previous.done():
            return previous
        if not previous.cancelled() and previous.exception() is None:
            if previous.result().get('retry_at', 0) > time.monotonic():
                return None
    task = asyncio.create_task(_replace(service, scope), name='investing-cold-standby')
    service.failover.tasks[key] = task
    return task


async def _replace(service, scope, *, maintenance_identity_id=None):
    key = 'scope:' + scope.scope_id
    lock = service.failover._locks.setdefault(scope.scope_id, asyncio.Lock())
    async with lock:
        service._switching_scopes.add(key)
        try:
            # Stop new work using the existing switch gate; let both old slots
            # finish before retiring one. Never kill a live business request.
            if not maintenance_identity_id:
                async with asyncio.timeout(35):
                    while service._scope_inflight.get(key, 0):
                        await asyncio.sleep(.05)
            for _ in range(2):
                current = await registry_io(GovernanceRepository(service.repository).get_scope, scope.scope_id)
                if not investing_cold_pool(current) or not current.enabled or current.revision != scope.revision:
                    return {'reason': 'scope_changed', 'retry_at': time.monotonic() + 30}
                pair = await registry_io(replacement, service, current,
                                        maintenance_identity_id=maintenance_identity_id)
                if not pair:
                    break
                retired, candidate = pair
                identity = await registry_io(service.repository.get_identity, retired)
                async with AsyncExitStack() as controls:
                    await controls.enter_async_context(service.profile_use.control(
                        identity.profile_id, retired))
                    reserved = None
                    try:
                        async with service.profile_use._condition:
                            profile = await registry_io(service.repository.get_profile, identity.profile_id)
                            store = GovernanceRepository(service.repository)
                            recovery = await registry_io(store.get_recovery, retired)
                            if (profile.maintenance_session_id
                                    or await registry_io(store.current_challenge, retired)
                                    or recovery and recovery.phase != 'RESOLVED' and recovery.original_target_id):
                                return {'reason': 'profile_retained', 'retry_at': time.monotonic() + 30}
                            reserved = profile.operational_revision + 1
                            await registry_io(service.repository.save_profile, profile.model_copy(update={
                                'operational_state': ProfileOperationalState.DRAINING_FOR_MAINTENANCE,
                                'operational_revision': reserved}))
                        async with asyncio.timeout(20):
                            stopped = await service.runtime.browser_runtimes.stop_identity(
                                identity, reason=('investing_manual_maintenance_replacement'
                                    if maintenance_identity_id else 'investing_rate_limit_cold_replacement'))
                        if not stopped:
                            return {'reason': 'retirement_unconfirmed', 'retry_at': time.monotonic() + 30}
                        async with service.health._locks[key]:
                            state = await registry_io(service.repository.get_runtime, key)
                            active = scope_active_identity_ids(current, state)
                            if retired not in active or candidate in active:
                                return {'reason': 'active_pair_changed', 'retry_at': time.monotonic() + 30}
                            active = [candidate if i == retired else i for i in active]
                            anchor = state.combinations.setdefault(current.primary_identity_id, CombinationRuntime())
                            anchor.capabilities['POOL_ROUTING'] = {'active_identity_ids':active}
                            if state.active_combination_id == retired:
                                state.active_combination_id = candidate
                            prior = state.generation
                            state.generation += 1
                            await registry_io(service.repository.save_runtime, state, expected_generation=prior)
                        await registry_io(service.repository.append_event, AccessEvent(
                            operation_id=f'cold-switch:{retired}:{state.generation}', site_id='investing',
                            category='INVESTING_COLD_SWITCH', payload={'scope_id':scope.scope_id,
                                'retired_identity_id':retired, 'replacement_identity_id':candidate,
                                'retired_stopped':True, 'active_identity_ids':active,
                                'cooldown_until':(state.combinations[retired].cooldown_until.isoformat()
                                    if retired in state.combinations and state.combinations[retired].cooldown_until else None),
                                'verification':('explicit_human_maintenance' if maintenance_identity_id
                                    else 'next_budgeted_business_request')}))
                        # Allocation opens no publisher URL. The first ordinary,
                        # budgeted CRAWLER/BODY request supplies actual proof.
                        new = await registry_io(service.repository.get_identity, candidate)
                        await service.runtime.browser_runtimes.prewarm(
                            new, await registry_io(service.repository.get_egress, new.egress_id))
                    finally:
                        if reserved is not None:
                            async with service.profile_use._condition:
                                profile = await registry_io(service.repository.get_profile, identity.profile_id)
                                if profile.operational_revision == reserved and not profile.maintenance_session_id:
                                    await registry_io(service.repository.save_profile, profile.model_copy(update={
                                        'operational_state':ProfileOperationalState.AVAILABLE,
                                        'operational_revision':reserved + 1}))
                                    service.profile_use._condition.notify_all()
            return {'reason': 'completed'}
        except Exception:
            logger.exception('Investing cold replacement deferred; no extra Chrome admitted')
            return {'reason': 'replacement_deferred', 'retry_at': time.monotonic() + 30}
        finally:
            service._switching_scopes.discard(key)
