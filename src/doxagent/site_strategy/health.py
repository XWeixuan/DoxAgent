"""Persisted, generation-fenced Access Combination health transitions."""

from __future__ import annotations

import asyncio
from .storage import registry_io
from collections import defaultdict
from datetime import datetime, timedelta

from .repository import SiteStrategyRepository
from .schema import (
    AccessCombination,
    AccessMode,
    CombinationRuntime,
    FailureCategory,
    SitePurpose,
    SiteRuntimeState,
    utc_now,
)

RISK_FAILURES = {
    FailureCategory.ACCESS_RATE_LIMIT,
    FailureCategory.ACCESS_CHALLENGE,
    FailureCategory.ACCESS_BLOCK,
}
_UNASSIGNED = object()


class CombinationHealthManager:
    def __init__(self, repository: SiteStrategyRepository) -> None:
        self.repository = repository
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def candidates(
        self,
        runtime_key: str,
        combinations: list[AccessCombination],
        *,
        excluded: set[str],
        transport: AccessMode = AccessMode.BROWSER,
        now: datetime | None = None,
        purpose: SitePurpose | None = None,
        read_only: bool = False,
    ) -> tuple[SiteRuntimeState, list[AccessCombination], datetime | None]:
        instant = now or utc_now()
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            changed = self._ensure_entries(state, combinations, instant)
            ordered = sorted(
                (
                    item
                    for item in combinations
                    if item.enabled and item.combination_id not in excluded
                ),
                key=lambda item: (
                    item.combination_id != state.active_combination_id,
                    item.priority,
                    item.combination_id,
                ),
            )
            ready: list[AccessCombination] = []
            next_retry: datetime | None = None
            for item in ordered:
                runtime = state.combinations[item.combination_id]
                rejected_until = (
                    runtime.purpose_rejected_until.get(purpose.value) if purpose else None
                )
                if rejected_until and rejected_until > instant:
                    if next_retry is None or rejected_until < next_retry:
                        next_retry = rejected_until
                    continue
                if transport is AccessMode.HTTP_PUBLIC:
                    if runtime.http_state == "COOLDOWN":
                        if (
                            runtime.http_cooldown_until is not None
                            and runtime.http_cooldown_until <= instant
                        ):
                            runtime.http_state = "READY"
                            runtime.http_cooldown_until = None
                            changed = True
                        else:
                            if runtime.http_cooldown_until and (
                                next_retry is None or runtime.http_cooldown_until < next_retry
                            ):
                                next_retry = runtime.http_cooldown_until
                            continue
                else:
                    from .governance_repository import GovernanceRepository

                    recovery = (await registry_io(GovernanceRepository(self.repository).get_recovery, item.identity_id or item.profile_id or ""))
                    from .recovery_policy import background_recovery

                    recovering = background_recovery(recovery)
                    on_demand = runtime_key.startswith("scope:publisher:") or (
                        recovery is not None and not recovery.automation_active)
                    if recovering and (purpose is None or any(
                        c["purpose"] == purpose.value for c in recovery.affected_contexts
                    )):
                        next_retry = min(next_retry or recovery.next_due_at, recovery.next_due_at)
                        continue
                    if runtime.manual_attention_required and not recovering and not on_demand:
                        continue
                    if runtime.state in {"COOLDOWN", "HALF_OPEN"} and not recovering:
                        if runtime.cooldown_until and runtime.cooldown_until > instant:
                            next_retry = min(next_retry or runtime.cooldown_until, runtime.cooldown_until)
                            continue
                        # The due business request is the half-open attempt.
                        # Normal identity capacity still serializes maintenance.
                        if not read_only:
                            runtime.state = "READY"
                            runtime.probe_in_flight = False
                            changed = True
                ready.append(item)
            if changed and not read_only:
                prior = state.generation
                state.generation += 1
                (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state, ready, next_retry

    async def mark_unknown_denial(
        self,
        runtime_key: str,
        combination_id: str,
        purpose: SitePurpose,
        operation_id: str,
        *,
        now: datetime | None = None,
    ) -> None:
        instant = now or utc_now()
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            # Retain distinct operations only, not retry attempts. This evidence
            # is purpose-specific: a homepage probe cannot clear search denial.
            cutoff = instant - timedelta(minutes=15)
            records = [
                item
                for item in runtime.purpose_denials.get(purpose.value, [])
                if datetime.fromisoformat(item.split("|", 1)[0]) >= cutoff
            ]
            if not any(item.split("|", 1)[1] == operation_id for item in records):
                records.append(f"{instant.isoformat()}|{operation_id}")
            runtime.purpose_denials[purpose.value] = records[-3:]
            if len(records) >= 3:
                runtime.purpose_rejected_until[purpose.value] = instant + timedelta(minutes=5)
            runtime.last_failure = "http_403_unclassified"
            runtime.last_failure_at = instant
            (await registry_io(self.repository.save_runtime, state, expected_generation=state.generation))

    async def clear_purpose_denial(
        self,
        runtime_key: str,
        combination_id: str,
        purpose: SitePurpose,
    ) -> None:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            if purpose.value not in runtime.purpose_denials and purpose.value not in runtime.purpose_rejected_until:
                return
            runtime.purpose_denials.pop(purpose.value, None)
            runtime.purpose_rejected_until.pop(purpose.value, None)
            (await registry_io(self.repository.save_runtime, state, expected_generation=state.generation))

    async def claim_due_probe(
        self,
        runtime_key: str,
        combinations: list[AccessCombination],
        *,
        now: datetime | None = None,
    ) -> tuple[AccessCombination, int] | None:
        """Claim at most one expired combination for the low-priority probe lane."""
        instant = now or utc_now()
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            self._ensure_entries(state, combinations, instant)
            for item in sorted(
                combinations, key=lambda value: (value.priority, value.combination_id)
            ):
                from .governance_repository import GovernanceRepository

                recovery = (await registry_io(GovernanceRepository(self.repository).get_recovery, item.identity_id or item.profile_id or ""))
                if recovery and recovery.phase != "RESOLVED":
                    continue
                runtime = state.combinations[item.combination_id]
                if (
                    item.enabled
                    and runtime.state == "COOLDOWN"
                    and runtime.cooldown_until is not None
                    and runtime.cooldown_until <= instant
                    and not runtime.probe_in_flight
                    and not runtime.manual_attention_required
                ):
                    prior = state.generation
                    runtime.state = "HALF_OPEN"
                    runtime.probe_in_flight = True
                    state.generation += 1
                    (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
                    return item, state.generation
            return None

    async def mark_probe_uncertain(
        self,
        runtime_key: str,
        combination_id: str,
        *,
        delay_seconds: int = 60,
    ) -> SiteRuntimeState:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            prior = state.generation
            runtime.state = "COOLDOWN"
            runtime.probe_in_flight = False
            runtime.cooldown_until = utc_now() + timedelta(seconds=max(1, delay_seconds))
            state.generation += 1
            (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state

    async def mark_success(
        self,
        runtime_key: str,
        combination_id: str,
        *,
        assigned_generation: int,
        transport: AccessMode | None = None,
    ) -> SiteRuntimeState:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            runtime.last_success_at = utc_now()
            if runtime_key.startswith("scope:") and assigned_generation != state.generation:
                # A late pre-failure page cannot erase a newer challenge/cooldown
                # or reopen the primary while a successor is being activated.
                (await registry_io(self.repository.save_runtime, state, expected_generation=state.generation))
                return state
            if transport in {AccessMode.BROWSER, AccessMode.BROWSER_FETCH}:
                runtime.probe_in_flight = False
                runtime.state = "READY"
                runtime.risk_strikes = 0
                runtime.cooldown_until = None
                runtime.manual_attention_required = False
                runtime.last_browser_result = "SUCCESS"
                runtime.last_browser_at = utc_now()
            elif transport is AccessMode.HTTP_PUBLIC:
                runtime.http_state = "READY"
                runtime.http_risk_strikes = 0
                runtime.http_cooldown_until = None
                runtime.last_http_result = "SUCCESS"
                runtime.last_http_at = utc_now()
            else:
                runtime.probe_in_flight = False
                runtime.state = "READY"
                runtime.risk_strikes = 0
                runtime.cooldown_until = None
                runtime.manual_attention_required = False
            prior = state.generation
            if assigned_generation == state.generation and state.active_combination_id is None:
                state.active_combination_id = combination_id
                state.generation += 1
            (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state

    async def mark_failure(
        self,
        runtime_key: str,
        combination_id: str,
        category: FailureCategory,
        reason: str,
        *,
        assigned_generation: int,
        retry_after_seconds: float | None = None,
        transport: AccessMode | None = None,
        handling_mode: str | None = None,
        assigned_browser_at: datetime | None | object = _UNASSIGNED,
    ) -> SiteRuntimeState:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            if (runtime_key.startswith("scope:") and transport in {AccessMode.BROWSER, AccessMode.BROWSER_FETCH}
                    and assigned_generation != state.generation):
                # Two independent pool members can finish in the same generation.
                # A failure on A must not discard B's concurrent genuine 429.
                from .governance_models import investing_cold_pool, scope_active_identity_ids
                from .governance_repository import GovernanceRepository
                scope = await registry_io(GovernanceRepository(self.repository).get_scope,
                                          runtime_key.removeprefix('scope:'))
                if (assigned_browser_at is _UNASSIGNED or not investing_cold_pool(scope)
                        or combination_id not in scope_active_identity_ids(scope, state)
                        or runtime.last_browser_at != assigned_browser_at):
                    return state  # Preserve the same identity's newer proof/recovery gate.
            runtime.last_failure = reason
            runtime.last_failure_at = utc_now()
            if transport in {AccessMode.BROWSER, AccessMode.BROWSER_FETCH}:
                runtime.probe_in_flight = False
                runtime.last_browser_result = category.value
                runtime.last_browser_at = utc_now()
            elif transport is AccessMode.HTTP_PUBLIC:
                runtime.last_http_result = category.value
                runtime.last_http_at = utc_now()
            prior = state.generation
            if category in RISK_FAILURES:
                if transport is AccessMode.HTTP_PUBLIC:
                    runtime.http_risk_strikes += 1
                    base = (60, 300, 900)[min(runtime.http_risk_strikes - 1, 2)]
                    delay = max(float(base), retry_after_seconds or 0)
                    runtime.http_state = "COOLDOWN"
                    runtime.http_cooldown_until = utc_now() + timedelta(seconds=delay)
                else:
                    runtime.risk_strikes += 1
                    base = (60, 300, 900)[min(runtime.risk_strikes - 1, 2)]
                    delay = max(float(base), retry_after_seconds or 0)
                    runtime.state = "COOLDOWN"
                    if category is FailureCategory.ACCESS_RATE_LIMIT and runtime_key.startswith('scope:'):
                        from .governance_models import investing_cold_pool
                        from .governance_repository import GovernanceRepository
                        scope = await registry_io(GovernanceRepository(self.repository).get_scope,
                                                  runtime_key.removeprefix('scope:'))
                        if investing_cold_pool(scope):
                            delay = max(delay, 900)
                    runtime.cooldown_until = utc_now() + timedelta(seconds=delay)
                    if category in {
                        FailureCategory.ACCESS_CHALLENGE,
                        FailureCategory.ACCESS_BLOCK,
                    }:
                        runtime.manual_attention_required = (
                            handling_mode != "AUTO" and category is FailureCategory.ACCESS_CHALLENGE
                        )
                if (
                    transport is not AccessMode.HTTP_PUBLIC
                    and assigned_generation == state.generation
                    and state.active_combination_id == combination_id
                ):
                    if not runtime_key.startswith("scope:"):
                        state.active_combination_id = None
                    state.generation += 1
            (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state

    async def activate(
        self, runtime_key: str, combination_id: str, *, expected_generation: int | None = None
    ) -> SiteRuntimeState:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            if expected_generation is not None and state.generation != expected_generation:
                raise RuntimeError("site runtime generation conflict")
            state.combinations.setdefault(combination_id, CombinationRuntime())
            prior = state.generation
            state.active_combination_id = combination_id
            state.generation += 1
            (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state

    async def clear_manual_attention(
        self, runtime_key: str, combination_id: str
    ) -> SiteRuntimeState:
        async with self._locks[runtime_key]:
            state = (await registry_io(self.repository.get_runtime, runtime_key))
            runtime = state.combinations.setdefault(combination_id, CombinationRuntime())
            prior = state.generation
            runtime.manual_attention_required = False
            runtime.risk_strikes = 0
            runtime.state = "READY"
            runtime.cooldown_until = None
            state.generation += 1
            (await registry_io(self.repository.save_runtime, state, expected_generation=prior))
            return state

    @staticmethod
    def _ensure_entries(
        state: SiteRuntimeState,
        combinations: list[AccessCombination],
        instant: datetime,
    ) -> bool:
        changed = False
        for item in combinations:
            if item.combination_id not in state.combinations:
                state.combinations[item.combination_id] = CombinationRuntime()
                changed = True
        enabled = {item.combination_id for item in combinations if item.enabled}
        if state.active_combination_id not in enabled:
            ready: list[AccessCombination] = []
            for item in sorted(
                combinations, key=lambda value: (value.priority, value.combination_id)
            ):
                runtime = state.combinations[item.combination_id]
                if item.enabled and runtime.state == "READY":
                    ready.append(item)
            new_active = ready[0].combination_id if ready else None
            if new_active != state.active_combination_id:
                state.active_combination_id = new_active
                changed = True
        return changed


__all__ = ["CombinationHealthManager", "RISK_FAILURES"]
