"""Bounded temporary-scene cleanup. No viewer lease or new recovery queue."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

from .governance_models import OwnedBrowserTarget
from .governance_repository import GovernanceRepository
from .schema import BrowserRuntimeKind, utc_now
from .storage import registry_io

log = logging.getLogger(__name__)


def scene_deadline(raw, owner_raw=None):
    if raw.get("temporary_deadline_at"):
        return datetime.fromisoformat(raw["temporary_deadline_at"])
    evidence = owner_raw or {}
    stamp = evidence.get("opened_at") or evidence.get("created_at") or raw.get("created_at")
    # A known legacy temporary allocation without an original clock has already
    # exhausted its grace; model default now() is not historical evidence.
    return (
        datetime.fromisoformat(stamp) + timedelta(hours=24)
        if stamp
        else datetime(1970, 1, 1, tzinfo=UTC)
    )


def candidates(store, *, limit=16, now=None):
    now = now or utc_now()
    result = []
    with store.repository.transaction() as db:
        rows = db.execute(
            "SELECT data_json FROM owned_browser_targets WHERE owner_kind<>'BUSINESS' "
            "AND state<>'LOST' AND (json_extract(data_json,'$.temporary_deadline_at') IS NULL "
            "OR json_extract(data_json,'$.temporary_deadline_at')<=? OR state IN ('CLOSED','CLOSE_PENDING') "
            "OR (owner_kind='CHALLENGE' AND NOT EXISTS(SELECT 1 FROM challenge_tasks c WHERE c.task_id=json_extract(owned_browser_targets.data_json,'$.owner_ref') AND c.state IN ('WAITING_HUMAN','VERIFYING'))) "
            "OR (owner_kind='LOGIN' AND NOT EXISTS(SELECT 1 FROM maintenance_sessions s WHERE s.session_id=json_extract(owned_browser_targets.data_json,'$.owner_ref') AND s.state<>'CLOSED')) "
            "OR (owner_kind='RECOVERY' AND NOT EXISTS(SELECT 1 FROM browser_recoveries r WHERE r.identity_id=json_extract(owned_browser_targets.data_json,'$.identity_id') AND json_extract(r.data_json,'$.recovery_id')=json_extract(owned_browser_targets.data_json,'$.owner_ref') AND r.phase<>'RESOLVED'))) "
            "ORDER BY json_extract(data_json,'$.temporary_deadline_at'),updated_at LIMIT ?",
            (now.isoformat(), limit),
        ).fetchall()
        for row in rows:
            raw = json.loads(row[0])
            owner = None
            table, key = {
                "CHALLENGE": ("challenge_tasks", "task_id"),
                "LOGIN": ("maintenance_sessions", "session_id"),
                "RECOVERY": ("browser_recoveries", "identity_id"),
            }[raw["owner_kind"]]
            owner_row = db.execute(
                "SELECT data_json FROM " + table + " WHERE " + key + "=?",
                (raw.get("identity_id") if raw['owner_kind']=='RECOVERY' else raw.get("owner_ref"),)
            ).fetchone()
            if owner_row:
                owner = json.loads(owner_row[0])
                if raw['owner_kind']=='RECOVERY' and owner.get('recovery_id')!=raw.get('owner_ref'):
                    owner = None
            deadline = scene_deadline(raw, owner)
            target = OwnedBrowserTarget.model_validate(raw).model_copy(
                update={"temporary_deadline_at": deadline}
            )
            if not raw.get("temporary_deadline_at"):
                store._write_target(db, target)
            invalid = (
                target.state in {"CLOSED", "CLOSE_PENDING"}
                or owner is None
                or owner.get("state") in {"CLOSED", "RESOLVED", "TARGET_LOST"}
                or owner.get("phase") == "RESOLVED"
            )
            if invalid or deadline <= now:
                store._write_target(db, target.model_copy(update={"state": "CLOSE_PENDING"}))
                result.append(target)
    return result


async def _finish_scene(service, store, target, *, lost=False):
    current = await registry_io(store.get_target, target.allocation_id)
    if current and current.browser_instance_id == target.browser_instance_id:
        await registry_io(store.save_target, current.model_copy(update={"state": "LOST"}))
    for session in await registry_io(store.list_sessions):
        if session.allocation_id != target.allocation_id:
            continue
        profile = await registry_io(
            service.repository.get_profile,
            (await registry_io(service.repository.get_identity, target.identity_id)).profile_id,
        )
        if profile and profile.maintenance_session_id == session.control_token:
            await service.profile_use.end_maintenance(profile.profile_id, session.control_token)
        await registry_io(store.save_session, session.model_copy(update={"state": "CLOSED"}))
    task = await registry_io(store.current_challenge, target.identity_id)
    if task and task.allocation_id == target.allocation_id:
        await registry_io(store.save_challenge, task.model_copy(update={"state": "TARGET_LOST"}))
    recovery = await registry_io(store.get_recovery, target.identity_id)
    if recovery and recovery.original_allocation_id == target.allocation_id:
        await registry_io(
            store.save_recovery,
            recovery.model_copy(
                update={
                    "page_status": "LOST",
                    "cleanup_pending": False,
                    "original_allocation_id": None,
                    "original_target_id": None,
                    "original_instance_id": None,
                }
            ),
            expected_generation=recovery.generation,
        )


async def expire_targets(service):
    """Existing low-frequency resource owner calls this; no permanent extra pump."""
    runtime = service.runtime
    if not hasattr(runtime, "workers"):
        return 0
    store = GovernanceRepository(service.repository)
    selected = await registry_io(candidates, store)
    restarted = set()
    closed = 0
    for target in selected:
        identity = await registry_io(service.repository.get_identity, target.identity_id)
        if identity is None:
            log.error("temporary target missing identity allocation=%s", target.allocation_id)
            continue
        instance = (target.identity_id, target.browser_instance_id)
        try:
            if instance in restarted:
                await _finish_scene(service, store, target, lost=True)
                closed += 1
                continue
            try:
                if identity.runtime_kind is BrowserRuntimeKind.EXTERNAL_CHROME:
                    from .maintenance_document import close_original_document
                    from .supervisor_client import ChromeSupervisorClient

                    client = ChromeSupervisorClient(
                        runtime.supervisor_socket, owner_id=runtime.controller_id
                    )
                    native = await client.status(identity.identity_id)
                    if not native.get("running") and native.get("known_missing"):
                        raise RuntimeError("original_native_instance_missing")
                    await close_original_document(
                        client,
                        identity,
                        SimpleNamespace(
                            target_id=target.target_id,
                            browser_instance_id=target.browser_instance_id,
                        ),
                        target,
                    )
                else:
                    await runtime.workers.command(
                        identity,
                        await registry_io(service.repository.get_egress, identity.egress_id),
                        "close_owned_target",
                        dict(
                            token=target.owner_ref,
                            allocation_id=target.allocation_id,
                            target_id=target.target_id,
                            expected_instance_id=target.browser_instance_id,
                        ),
                        timeout=8,
                    )
                await _finish_scene(service, store, target)
            except Exception:
                stopped = await runtime.browser_runtimes.stop_identity(
                    identity,
                    reason="temporary_scene_cleanup",
                    expected_instance_id=target.browser_instance_id,
                    force=True,
                )
                if not stopped:
                    # A replacement instance is not this allocation's resource.
                    current = await registry_io(
                        service.repository.get_identity_runtime, identity.identity_id
                    )
                    if current.instance_id == target.browser_instance_id:
                        raise RuntimeError("temporary_scene_native_shutdown_unconfirmed")
                restarted.add(instance)
                await _finish_scene(service, store, target, lost=True)
                await runtime.browser_runtimes.restore_normal(identity)
            closed += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(
                "temporary scene cleanup failed allocation=%s instance=%s",
                target.allocation_id,
                target.browser_instance_id,
            )
    return closed
