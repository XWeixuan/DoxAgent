"""Bounded empty Fork inventory using the existing durable lifecycle protocol."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from doxagent.control_io import read_io, write_io
from doxagent.w3_timing import observed
from doxagent.persistent_runtime_v2.w3_research_store import ENTRY, compact, sha

from .schema import W3PrepareRequest, WorkerRunRequest
from .startup_admission import startup_scope


class ReadySlotError(ValueError):
    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.code, self.retryable = code, retryable


class W3ReadySlots:
    def __init__(self, jobs, workspaces, settings, mcp):
        self.jobs, self.workspaces, self.settings, self.mcp = jobs, workspaces, settings, mcp
        self.lock = asyncio.Lock()
        self.configs, self.tasks = {}, {}
        self.closed = False
        self._retire_cursor = ""
        self.retirement_status = {}
        with closing(jobs.store.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS w3_ready_slots (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, config TEXT NOT NULL,
                state TEXT NOT NULL, run_id TEXT NOT NULL, thread_id TEXT,
                case_id TEXT, record_id TEXT, error TEXT)""")
            columns = {r[1] for r in db.execute("PRAGMA table_info(w3_ready_slots)")}
            for column in (
                "created_at",
                "ready_at",
                "bound_at",
                "capsule_id",
                "generation",
                "claim_kind",
                "failed_at",
                "ready_recovery_count",
                "recovery_error",
                "prepare_deadline_at",
                "execution_lane",
                "retire_next_at",
                "retire_checked_at",
                "retire_error",
            ):
                if column not in columns:
                    db.execute(f"ALTER TABLE w3_ready_slots ADD COLUMN {column} TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS w3_ready_state_scope ON "
                       "w3_ready_slots(state,scope,id,thread_id,case_id)")
            db.execute("CREATE INDEX IF NOT EXISTS w3_ready_run ON w3_ready_slots(run_id)")
            db.execute("CREATE INDEX IF NOT EXISTS w3_ready_case ON w3_ready_slots(case_id,record_id)")
            db.execute("CREATE INDEX IF NOT EXISTS w3_ready_scope_times ON "
                       "w3_ready_slots(scope,failed_at DESC,ready_at)")
            db.execute("CREATE INDEX IF NOT EXISTS w3_ready_success ON w3_ready_slots(scope,ready_at DESC)")
            # Old unclaimed slots lost their resident SDK on Worker restart.
            db.execute(
                "UPDATE w3_ready_slots SET state='RETIRING' WHERE state IN ('READY','BUILDING')"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS w3_ready_retirement ON w3_ready_slots(id) "
                "WHERE (state='RETIRING' AND case_id IS NULL) OR state='ABANDONED'"
            )

    async def configure(self, config):
        key = sha(compact([config["parent_thread_id"], config["profile"], config.get("w3_entry_version",ENTRY)]))
        if not config.get("active_public", True) and key in self.configs:
            return key
        for old, previous in list(self.configs.items()):
            if (
                config.get("active_public", True)
                and old != key
                and previous['profile'].get('inventory_group', 'ordinary') == config['profile'].get('inventory_group', 'ordinary')
                and previous.get("active_public", True)
                and previous.get("w3_entry_version", ENTRY) == config.get("w3_entry_version", ENTRY)
            ):
                self.configs.pop(old)

                def retire_superseded():
                    with closing(self.jobs.store.connect()) as db, db:
                        db.execute(
                            "UPDATE w3_ready_slots SET state='RETIRING' "
                            "WHERE scope=? AND case_id IS NULL",
                            (old,),
                        )

                await write_io(self.jobs.store.path, retire_superseded, retry=True)
        self.configs[key] = config
        # Count these as the existing warm inventory, not in addition to it.
        self.jobs._runtime.w3_warm_target = 0
        self.jobs._runtime.w3_ready_targets = {scope: self.target(value) for scope, value in self.configs.items() if value.get("active_public", True)}
        await self.fill(key)
        return key

    async def fill(self, key):
        config = self.configs.get(key)
        if config and config['profile'].get('inventory_group') in {'fast_sol', 'fast_deepseek'}:
            # Only speculative stock waits. Claim/build for a live Case remains
            # independent. The existing prepare_assets loop retries this refill.
            if 'realtime' in getattr(self.jobs, '_active_lanes', {}).values():
                return
        admission = getattr(self.jobs._runtime, "admission", None)
        if admission is not None and not admission.allow_baseline():
            return
        async with self.lock:
            await write_io(self.jobs.store.path, self.reconcile_residents, retry=True)
            config = self.configs.get(key)
            if config is None:
                return
            identity = await write_io(self.jobs.store.path, self._fill, key, config, retry=True)
            if identity:
                self._start_build(identity, config)

    def _start_build(self, identity, config):
        # Publish the physical owner only after the slot transaction has committed.
        if identity not in self.tasks and not self.closed:
            self.tasks[identity] = asyncio.create_task(self.build(identity, config))

    def _schedule_fill(self, key):
        identity = 'refill:' + key
        if self.closed or key not in self.configs or identity in self.tasks:
            return

        async def replenish():
            try:
                await self.fill(key)
            except Exception as exc:
                from doxagent.control_io import diagnostic_warning
                diagnostic_warning(__name__, 'W3 public refill will retry: %s', type(exc).__name__)
            finally:
                self.tasks.pop(identity, None)

        self.tasks[identity] = asyncio.create_task(replenish())

    def target(self, config):
        if config['profile'].get('inventory_group') in {'fast_sol', 'fast_deepseek'}:
            return 1
        return (self.settings.w3_ready_sol if config["profile"]["model"] in
                {"gpt-6-sol", "gpt-6.1-sol", "gpt-6.2-sol"} else self.settings.w3_ready_luna)

    def _fill(self, key, config):
        if not config.get("active_public", True):
            return
        target = self.target(config)
        group = config['profile'].get('inventory_group', 'ordinary')
        with closing(self.jobs.store.connect()) as db, db:
            count, building = db.execute(
                "SELECT count(*),coalesce(max(state='BUILDING' AND case_id IS NULL),0) "
                "FROM w3_ready_slots "
                "WHERE scope=? AND state IN ('BUILDING','READY')",
                (key,),
            ).fetchone()
            # Retiring public residents still consume capacity during a model switch.
            public_count = db.execute(
                "SELECT count(*) FROM w3_ready_slots WHERE case_id IS NULL "
                "AND state IN ('READY','BUILDING') AND coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary')=?", (group,)
            ).fetchone()[0]
            retiring = db.execute(
                "SELECT id,thread_id FROM w3_ready_slots WHERE case_id IS NULL AND state='RETIRING' "
                "AND coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary')=?", (group,)
            ).fetchall()
            pool = getattr(self.jobs._runtime, "pool", None)
            if pool is None:
                public_count += len(retiring)
            else:
                live = {c.thread_id for c in tuple(pool)
                        if c.thread_id is not None and c.process is not None and c.process.returncode is None}
                public_count += sum(thread in live or (identity in self.tasks and not self.tasks[identity].done())
                                    for identity, thread in retiring)
            if public_count >= max((self.target(c) for c in self.configs.values()
                                    if c.get("active_public", True) and c['profile'].get('inventory_group', 'ordinary') == group), default=target):
                return
            if count >= target or building:
                return
            failures = db.execute(
                "SELECT error,failed_at FROM w3_ready_slots "
                "WHERE scope=? AND error IS NOT NULL AND failed_at IS NOT NULL "
                "AND failed_at > COALESCE((SELECT ready_at FROM w3_ready_slots "
                "WHERE scope=? AND ready_at IS NOT NULL ORDER BY ready_at DESC LIMIT 1), '') ORDER BY failed_at DESC LIMIT 2",
                (key, key),
            ).fetchall()
            if failures:
                error, failed_at = failures[0]
                if any(
                    word in error.lower()
                    for word in (
                        "invalid transport",
                        "invalid configuration",
                        "authentication",
                        "unauthorized",
                    )
                ):
                    # A changed configuration has a different scope.
                    return
                cooldown = 60 if len(failures) > 1 else 30
                if datetime.now(UTC) < datetime.fromisoformat(failed_at) + timedelta(
                    seconds=cooldown
                ):
                    return
            if count < target and not building:
                return self._insert(db, key, config)

    def reconcile_residents(self):
        """Resource safety may reap an unused SDK; never advertise that slot ready."""
        pool = getattr(self.jobs._runtime, "pool", None)
        if pool is None:
            return
        live = {
            c.thread_id
            for c in pool
            if c.healthy and c.process is not None and c.process.returncode is None
        }
        with closing(self.jobs.store.connect()) as db, db:
            for identity, thread in db.execute(
                "SELECT id,thread_id FROM w3_ready_slots WHERE state='READY'"
            ).fetchall():
                if thread not in live:
                    db.execute(
                        "UPDATE w3_ready_slots SET state='RETIRING',error='resident reaped' "
                        "WHERE id=?",
                        (identity,),
                    )

    def _insert(self, db, key, config):
        identity = uuid4().hex
        db.execute(
            "INSERT INTO w3_ready_slots(id,scope,config,state,run_id,created_at,generation) "
            "VALUES(?,?,?,'BUILDING',?,?,?)",
            (
                identity,
                key,
                compact(config),
                "w3-ready-" + identity,
                datetime.now(UTC).isoformat(),
                getattr(self.jobs, "generation", None),
            ),
        )
        return identity

    async def build(self, identity, config):
        retry = False
        run_id = "w3-ready-" + identity
        try:
            await asyncio.to_thread(
                self.workspaces.materialize_case, run_id, {}, config["instructions"]
            )
            profile = config["profile"] | {
                "ticker": "GLOBAL",
                "data_mcp_enabled": "false",
                "research_assets_mcp_enabled": config["profile"].get("research_assets_mcp_enabled", "true"),
                **({"w3_harness_profile": config["w3_harness_profile"]} if config.get("w3_harness_profile") else {}),
                "w3_entry_version": config.get("w3_entry_version",ENTRY),
                "web_search_mode": config.get("web_search_mode", "live"),
            }
            request = W3PrepareRequest(
                operation_key="w3-slot-fork:" + identity,
                record_id=identity,
                source_case_id=None,
                parent_thread_id=config["parent_thread_id"],
                run_id=run_id,
                attempt_id="prepared",
                research_pack_id="",
                reference_pack_id="",
                case_overlay_sha=sha(compact(config["instructions"])),
                profile=profile,
                capability_contract_version=profile["w3_entry_version"],
                cutoff_at=datetime.now(UTC),
            )

            def original_prepare():
                with closing(self.jobs.store.connect()) as db:
                    original = db.execute(
                        "SELECT request FROM w3_thread_operations WHERE operation_key=?",
                        (request.operation_key,),
                    ).fetchone()
                return original

            original = await read_io(original_prepare)
            if original:
                # Includes the original cutoff and profile. Never regenerate an
                # operation payload after restart or a lost binding response.
                request = W3PrepareRequest.model_validate_json(original[0])
            operation = await self.jobs.thread_lifecycle.prepare(request)
            while not self.closed and operation["status"] not in {"COMPLETED", "FAILED"}:
                preparation = self.jobs.thread_lifecycle.preparations.get(request.operation_key)
                if preparation is not None and not preparation.done():
                    await asyncio.wait({preparation})
                else:
                    await asyncio.sleep(0.1)
                operation = await read_io(
                    self.jobs.thread_lifecycle.operation, request.operation_key
                )
                if operation.get("step") == "RECONCILING":

                    def read_binding():
                        with closing(self.jobs.store.connect()) as db:
                            bound = db.execute(
                                "SELECT case_id FROM w3_ready_slots WHERE id=?", (identity,)
                            ).fetchone()
                        return bound

                    bound = await read_io(read_binding)
                    if not bound or not bound[0]:
                        raise RuntimeError(
                            operation.get("last_error") or "speculative prepare failed"
                        )
                    operation = await self.jobs.thread_lifecycle.prepare(request)
            if operation["status"] != "COMPLETED":
                raise RuntimeError(operation.get("error_message") or "prepared Fork failed")
            thread_id = operation["thread_id"]
            capsule = next(
                (c for c in getattr(self.jobs._runtime, "pool", []) if c.thread_id == thread_id),
                None,
            )
            runtime = self.jobs._runtime
            if capsule is None and hasattr(runtime, "pool"):
                # The durable Fork survived a lost owner/receipt. Prepare that
                # exact child; never Fork another child for this operation.
                async def resume():
                    return await runtime.prepare_resume(
                        WorkerRunRequest(
                            workflow_version="persistent_runtime_w3_v1",
                            research_lane="persistent_runtime",
                            ticker="GLOBAL",
                            node="persistent_runtime_w3",
                            agent_role="w3_duty_trading_expert",
                            run_id=run_id,
                            attempt_id="prepared",
                            allow_subagents=False,
                            max_subagents=0,
                            task_phase="trade_decision",
                            cutoff_at=request.cutoff_at,
                            prompt="",
                            output_schema={},
                            thread_id=thread_id,
                            model=profile["model"],
                            model_provider=profile.get("provider"),
                            effort=profile["effort"],
                            read_only=True,
                            data_mcp_enabled=False,
                            research_assets_mcp_enabled=profile.get("research_assets_mcp_enabled") == "true",
                            w3_harness_profile=profile.get("w3_harness_profile"),
                            w3_entry_version=profile["w3_entry_version"],
                            web_search_mode=profile["web_search_mode"],
                        ),
                        self.workspaces.ensure_run(run_id),
                    )

                op_key = request.operation_key

                def resume_binding():
                    with closing(self.jobs.store.connect()) as db:
                        bound = db.execute(
                            "SELECT prepare_deadline_at,case_id,execution_lane FROM w3_ready_slots WHERE id=?",
                            (identity,),
                        ).fetchone()
                    return bound

                bound = await read_io(resume_binding)
                deadline = float(bound[0]) if bound and bound[0] else time.time() + 150
                work_deadline = deadline - 15
                previous_owner = (await read_io(self.jobs.thread_lifecycle.operation, op_key)).get(
                    "owner_token"
                )
                owner = uuid4().hex
                (
                    await write_io(
                        self.jobs.store.path,
                        self.jobs.thread_lifecycle._operation_update,
                        op_key,
                        owner=previous_owner,
                        owner_token=owner,
                        execution_generation=getattr(self.jobs, "generation", None),
                        retry=True,
                    )
                )

                async def resume_progress(stage, **values):
                    operation = await read_io(self.jobs.thread_lifecycle.operation, op_key)
                    if operation.get("owner_token") != owner:
                        raise asyncio.CancelledError("resume owner replaced")
                    update = {"step": stage}
                    if stage == "BOOT_ATTEMPT":
                        count = int(operation.get("startup_attempts") or 0)
                        if count >= 2:
                            raise ValueError("prepare exhausted two physical boot attempts")
                        update["startup_attempts"] = str(count + 1)
                    (
                        await write_io(
                            self.jobs.store.path,
                            self.jobs.thread_lifecycle._operation_update,
                            op_key,
                            owner=owner,
                            **update,
                            retry=True,
                        )
                    )

                with startup_scope(
                    key=op_key,
                    priority=0 if bound and bound[1] else 1,
                    deadline=work_deadline,
                    progress=resume_progress,
                    realtime=bool(bound and bound[1] and bound[2] != 'background'),
                ):
                    async with asyncio.timeout(max(0.001, work_deadline - time.time())):
                        await resume()
                capsule = next(c for c in runtime.pool if c.thread_id == thread_id)
            if capsule:
                if profile.get('research_assets_mcp_enabled') == 'true':
                    # tools/list must come from this resident SDK, not a second client.
                    def bound_deadline():
                        with closing(self.jobs.store.connect()) as db:
                            bound_deadline = db.execute(
                                "SELECT prepare_deadline_at FROM w3_ready_slots WHERE id=?", (identity,)
                            ).fetchone()[0]
                        return bound_deadline

                    bound_deadline = await read_io(bound_deadline)
                    wait_ready = getattr(self.mcp, "wait_ready", None)
                    if wait_ready:
                        timeout = min(5, max(0, float(bound_deadline) - time.time() - 15)) if bound_deadline else 5
                        await wait_ready(capsule.identity, timeout)
                    for _ in range(1 if wait_ready else 100):
                        if capsule.identity in self.mcp.ready:
                            break
                        if bound_deadline and time.time() >= float(bound_deadline) - 15:
                            raise TimeoutError("bound MCP readiness budget exhausted")
                        await asyncio.sleep(0.05)
                    else:
                        raise RuntimeError("research MCP tools not ready in prepared capsule")
                capsule.ready_slot = True
                capsule.ready_profile = profile["model"]
                capsule.ready_scope = sha(compact([config["parent_thread_id"], config["profile"], config.get("w3_entry_version", ENTRY)]))

            def publish_ready():
                with closing(self.jobs.store.connect()) as db, db:
                    db.execute(
                        "UPDATE w3_ready_slots SET ready_at=?,capsule_id=? WHERE id=?",
                        (
                            datetime.now(UTC).isoformat(),
                            capsule.identity if capsule else None,
                            identity,
                        ),
                    )
                    db.execute(
                        "UPDATE w3_ready_slots SET thread_id=?,state=CASE "
                        "WHEN state IN ('RETIRING','ABANDONED') THEN state "
                        "WHEN case_id IS NULL THEN 'READY' "
                        "ELSE 'BOUND' END WHERE id=?",
                        (thread_id, identity),
                    )
                    db.execute(
                        "UPDATE w3_thread_registry SET kind='CASE' WHERE thread_id=? "
                        "AND kind!='CASE' AND EXISTS (SELECT 1 FROM w3_ready_slots "
                        "WHERE id=? AND case_id IS NOT NULL)", (thread_id, identity),
                    )

            await write_io(self.jobs.store.path, publish_ready, retry=True)
            await self._handoff_private(identity)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            operation = await read_io(
                self.jobs.thread_lifecycle.operation, "w3-slot-fork:" + identity
            )

            def record_build_failure(exc=exc):
                with closing(self.jobs.store.connect()) as db, db:
                    bound = db.execute(
                        "SELECT case_id,prepare_deadline_at FROM w3_ready_slots WHERE id=?",
                        (identity,),
                    ).fetchone()
                    retry = bool(
                        bound
                        and bound[0]
                        and operation
                        and operation["status"] != "FAILED"
                        and not isinstance(exc, ValueError)
                        and int(operation.get("startup_attempts") or 0) < 2
                        and float(bound[1] or 0) > time.time() + 15
                        and getattr(exc, "code", None) != "CAPSULE_CLEANUP_QUARANTINED"
                    )
                    db.execute(
                        "UPDATE w3_ready_slots SET state=?,error=?,recovery_error=?,failed_at=? "
                        "WHERE id=?",
                        (
                            "BOUND" if retry else "RETIRING",
                            None if retry else str(exc),
                            str(exc),
                            datetime.now(UTC).isoformat(),
                            identity,
                        ),
                    )
                return bound, retry

            bound, retry = await write_io(self.jobs.store.path, record_build_failure, retry=True)
            if (
                operation
                and not retry
                and (bound and bound[0] or operation.get("fork_dispatched_at") == "")
            ):
                (
                    await write_io(
                        self.jobs.store.path,
                        self.jobs.thread_lifecycle._operation_update,
                        "w3-slot-fork:" + identity,
                        owner=operation.get("owner_token"),
                        status="FAILED",
                        last_error=str(exc),
                        error_message=str(exc),
                        retry=True,
                    )
                )
        finally:
            self.tasks.pop(identity, None)
            if retry and not self.closed:

                async def resume_build():
                    await asyncio.sleep(1)
                    await self.build(identity, config)

                self.tasks[identity] = asyncio.create_task(resume_build())
            elif not self.closed:
                key = sha(compact([config["parent_thread_id"], config["profile"], config.get("w3_entry_version",ENTRY)]))
                if config['profile'].get('inventory_group') not in {'fast_sol', 'fast_deepseek'}:
                    self._schedule_fill(key)

    async def retire(self, *, dry_run=False):
        if not getattr(self.jobs, "_processes_recovered", True):
            return []

        def retirement_candidates():
            with closing(self.jobs.store.connect()) as db:
                db.row_factory = __import__("sqlite3").Row
                rows = db.execute(
                    "SELECT id,run_id,thread_id,case_id,retire_next_at FROM w3_ready_slots "
                    "WHERE ((state='RETIRING' AND case_id IS NULL) OR state='ABANDONED') "
                    "AND id>? ORDER BY id LIMIT 4",
                    (self._retire_cursor,),
                ).fetchall()
                if not rows and self._retire_cursor:
                    self._retire_cursor = ""
                    rows = db.execute(
                        "SELECT id,run_id,thread_id,case_id,retire_next_at FROM w3_ready_slots "
                        "WHERE (state='RETIRING' AND case_id IS NULL) OR state='ABANDONED' "
                        "ORDER BY id LIMIT 4"
                    ).fetchall()
            return rows

        rows = await read_io(retirement_candidates)
        preview = [dict(row) for row in rows]
        for value in preview:
            key = "w3-slot-fork:" + value["id"]
            op = (await read_io(self.jobs.thread_lifecycle.operation, key)) or {}
            task = self.jobs.thread_lifecycle.preparations.get(key)
            build = self.tasks.get(value["id"])
            value.update(
                operation_status=op.get("status"),
                original_child=op.get("thread_id"),
                fork_dispatched_at=op.get("fork_dispatched_at"),
                owner_alive=(task is not None and not task.done())
                or (build is not None and not build.done()),
            )
        if dry_run:
            return preview
        # A bounded preview precedes each batch; no prompt/research bodies retained.
        if preview:
            await write_io(
                self.jobs.store.path,
                self.jobs.store.metadata,
                "w3_retirement_preview",
                preview,
                retry=True,
            )
        retired = deferred = 0
        for row in rows:
            identity, thread_id = row["id"], row["thread_id"]
            self._retire_cursor = identity
            task = self.tasks.get(identity)
            if (task is not None and not task.done()) or float(
                row["retire_next_at"] or 0
            ) > time.time():
                deferred += 1
                continue
            key = "w3-slot-fork:" + identity
            operation = await read_io(self.jobs.thread_lifecycle.operation, key)
            owner = self.jobs.thread_lifecycle.preparations.get(key)
            if owner is not None and not owner.done():
                deferred += 1
                continue
            try:
                if operation and not (
                    operation.get("fork_dispatched_at") == ""
                    and not operation.get("thread_id")
                    and not thread_id
                ):
                    with startup_scope(
                        key="retire:" + identity, priority=2, deadline=time.time() + 15
                    ):
                        async with asyncio.timeout(15):
                            thread_id = await self.jobs.thread_lifecycle.retiring_child(
                                key, row["run_id"], thread_id, case=bool(row["case_id"])
                            )
                            await self.jobs.thread_lifecycle.delete(thread_id)
                elif thread_id:
                    await self.jobs.thread_lifecycle.delete(thread_id)
                else:
                    if operation:
                        (
                            await write_io(
                                self.jobs.store.path,
                                self.jobs.thread_lifecycle._operation_update,
                                key,
                                owner=operation.get("owner_token"),
                                status="FAILED",
                                step="RETIRED",
                                error_code="W3_RETIRED_BEFORE_FORK",
                                error_message="Unowned inventory retired before Fork dispatch",
                                retry=True,
                            )
                        )
                    await asyncio.to_thread(
                        self.workspaces.retire_w3_ready_workspace,
                        row["run_id"],
                        preserve_evidence=bool(row["case_id"]),
                    )
            except Exception as exc:

                def defer_retirement(exc=exc):
                    with closing(self.jobs.store.connect()) as db, db:
                        db.execute(
                            "UPDATE w3_ready_slots SET retire_next_at=?,retire_checked_at=?,"
                            "retire_error=? WHERE id=?",
                            (
                                str(time.time() + 60),
                                datetime.now(UTC).isoformat(),
                                str(exc)[:500],
                                identity,
                            ),
                        )

                await write_io(self.jobs.store.path, defer_retirement, retry=True)
                deferred += 1
                continue

            def mark_retired():
                with closing(self.jobs.store.connect()) as db, db:
                    db.execute(
                        "UPDATE w3_ready_slots SET state='RETIRED',thread_id=?,retire_checked_at=?,"
                        "retire_error=NULL,retire_next_at=NULL WHERE id=?",
                        (thread_id, datetime.now(UTC).isoformat(), identity),
                    )

            await write_io(self.jobs.store.path, mark_retired, retry=True)
            retired += 1

        def retirement_totals():
            with closing(self.jobs.store.connect()) as db:
                count, oldest = db.execute(
                    "SELECT count(*),min(created_at) FROM w3_ready_slots "
                    "WHERE (state='RETIRING' AND case_id IS NULL) OR state='ABANDONED'"
                ).fetchone()
            return count, oldest

        count, oldest = await read_io(retirement_totals)
        self.retirement_status = dict(
            pending=count,
            oldest_created_at=oldest,
            scanned=len(rows),
            retired=retired,
            deferred=deferred,
            scanned_unowned_creating=sum(
                value["operation_status"] == "CREATING" and not value["owner_alive"]
                for value in preview
            ),
            scanned_needs_confirmation=sum(
                not value["owner_alive"]
                and not value["original_child"]
                and not value["thread_id"]
                and value["fork_dispatched_at"] != ""
                for value in preview
            ),
        )
        return preview

    async def claim(self, request, *, wait=False):
        key = sha(compact([
            request["parent_thread_id"], request["profile"], request.get("w3_entry_version", ENTRY)
        ]))
        result = await read_io(self._completed_binding, request, key)
        if result is not None:
            await self._handoff_private(result['slot_id'])
            return result
        # SQLite already arbitrates the claim. A background fill holding the
        # inventory mutex must not become a second real-time admission queue.
        result, config = await write_io(
            self.jobs.store.path, self._claim, request, key,
            priority=0 if request.get('execution_lane') != 'background' else 1, retry=True
        )
        if not result["thread_id"]:
            self._start_build(result["slot_id"], config)  # no await; loop-owned de-dup
        # Join the existing preparation owner; repeated claims must not create
        # a 100ms write/reconcile loop ahead of an already-ready live Case.
        # Public replenishment remains in build.finally / prepare_assets.
        if config['profile'].get('inventory_group') not in {'fast_sol', 'fast_deepseek'}:
            self._schedule_fill(key)
        task = self.tasks.get(result['slot_id'])
        if wait and not result['thread_id'] and task is not None:
            await asyncio.wait({task}, timeout=20)
            completed = await read_io(self._completed_binding, request, key)
            if completed is not None:
                result = completed
        await self._handoff_private(result['slot_id'])
        return result

    def _completed_binding(self, request, key):
        with closing(self.jobs.store.connect()) as db:
            db.row_factory = __import__('sqlite3').Row
            row = db.execute(
                "SELECT s.* FROM w3_ready_slots s JOIN w3_thread_registry t "
                "ON t.thread_id=s.thread_id WHERE s.case_id=? AND s.record_id=? "
                "AND s.state='BOUND' AND s.error IS NULL AND t.kind='CASE'",
                (request['case_id'], request['record_id']),
            ).fetchone()
        if row is None:
            return None
        if row['scope'] != key:
            raise ReadySlotError('w3_ready_identity_conflict', 'ready-slot claim parameters changed')
        return dict(
            status='COMPLETED', thread_id=row['thread_id'], run_id=row['run_id'],
            slot_id=row['id'], error=None, capsule_id=row['capsule_id'],
            claim_kind=row['claim_kind'],
            bind_operation_key='w3-slot-bind:' + request['case_id'] + ':' + request['record_id'],
        )

    @observed("ready.private_handoff")
    async def _handoff_private(self, identity):
        def binding():
            with closing(self.jobs.store.connect()) as db:
                return db.execute(
                    'SELECT thread_id,case_id,prepare_deadline_at FROM w3_ready_slots WHERE id=?',
                    (identity,),
                ).fetchone()
        row = await read_io(binding)
        if row and row[1] and row[0]:
            runtime = self.jobs._runtime
            if not hasattr(runtime, "_lock"):
                return
            async with runtime._lock:
                for capsule in runtime.pool:
                    if capsule.thread_id == row[0] and capsule.ready_slot:
                        capsule.ready_slot = False
                        capsule.handoff_until = time.monotonic() + max(
                            0, float(row[2] or 0) - time.time()
                        )

    async def release_unused_case(self, case_id, record_id):
        """Fence late submissions, then release only an unused physical resident."""
        def abandon():
            with closing(self.jobs.store.connect()) as db, db:
                db.row_factory = __import__("sqlite3").Row
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT * FROM w3_ready_slots WHERE case_id=? AND record_id=?",
                    (case_id, record_id),
                ).fetchone()
                if row is None:
                    return None
                accepted = db.execute(
                    "SELECT 1 FROM jobs INDEXED BY jobs_run_owner "
                    "WHERE json_extract(payload,'$.run_id')=? "
                    "AND json_extract(payload,'$.attempt_id') LIKE ? LIMIT 1",
                    (row['run_id'], case_id[-24:] + '-%'),
                ).fetchone()
                if accepted:
                    return {"accepted": True}
                operation = db.execute(
                    "SELECT status FROM w3_thread_operations WHERE operation_key=?",
                    ('w3-slot-fork:' + row['id'],),
                ).fetchone()
                if operation and operation[0] == 'CREATING':
                    return {"preparing": True}
                db.execute(
                    "UPDATE w3_ready_slots SET state='USED',error='CASE_PREPARATION_RELEASED' "
                    "WHERE id=?", (row['id'],),
                )
                return dict(row)
        row = await write_io(self.jobs.store.path, abandon, retry=True)
        if row is None:
            return {"released": True}
        if row.get('accepted'):
            return {"released": True, "accepted_job": True}
        if row.get('preparing'):
            return {"released": False}
        if row['thread_id']:
            await self.jobs._runtime.release_thread(row['thread_id'])
        return {"released": True}

    def _claim(self, request, key):
        with closing(self.jobs.store.connect()) as db, db:
            db.row_factory = __import__("sqlite3").Row
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM w3_ready_slots WHERE case_id=? AND record_id=?",
                (request["case_id"], request["record_id"]),
            ).fetchone()
            if row and row["scope"] != key:
                raise ReadySlotError(
                    "w3_ready_identity_conflict", "ready-slot claim parameters changed"
                )
            if row and row["error"]:
                if row["error"] == 'CASE_PREPARATION_RELEASED':
                    raise ReadySlotError('w3_ready_case_released', 'Terminal Case preparation released')
                operation = self.jobs.thread_lifecycle.operation("w3-slot-fork:" + row["id"])
                if not operation or operation["status"] == "FAILED":
                    raise ReadySlotError(
                        "w3_ready_prepare_failed",
                        "ready-slot preparation failed: " + row["error"],
                    )
                # Transient operations retain their identity and physical startup budget.
                db.execute(
                    "UPDATE w3_ready_slots SET state='BOUND',error=NULL WHERE id=?",
                    (row["id"],),
                )
                row = db.execute("SELECT * FROM w3_ready_slots WHERE id=?", (row["id"],)).fetchone()
            if row is None:
                while True:
                    row = db.execute(
                        "SELECT * FROM w3_ready_slots WHERE scope=? "
                        "AND state IN ('READY','BUILDING') AND case_id IS NULL "
                        "ORDER BY state DESC LIMIT 1", (key,),
                    ).fetchone()
                    pool = getattr(self.jobs._runtime,'pool',None)
                    if row is None or row['state'] != 'READY' or pool is None:
                        break
                    if any(c.thread_id == row['thread_id'] and c.healthy and c.process is not None
                           and c.process.returncode is None for c in pool):
                        break
                    db.execute("UPDATE w3_ready_slots SET state='RETIRING',error='resident reaped' "
                               "WHERE id=? AND state='READY'",(row['id'],))
                if row is None:
                    config = self.configs.get(key)
                    if config is None:
                        raise ReadySlotError(
                            "w3_ready_unconfigured",
                            "public Template has not configured this profile",
                        )
                    identity = self._insert(db, key, config)
                else:
                    identity = row["id"]
                db.execute(
                    "UPDATE w3_ready_slots SET state='BOUND',case_id=?,record_id=?,"
                    "bound_at=?,claim_kind=?,execution_lane=? WHERE id=?",
                    (
                        request["case_id"],
                        request["record_id"],
                        datetime.now(UTC).isoformat(),
                        "POOL_HIT" if row and row["state"] == "READY" else "POOL_MISS",
                        request.get('execution_lane', 'realtime'),
                        identity,
                    ),
                )
                row = db.execute("SELECT * FROM w3_ready_slots WHERE id=?", (identity,)).fetchone()
            if row['execution_lane'] is None:
                db.execute('UPDATE w3_ready_slots SET execution_lane=? WHERE id=?',
                           (request.get('execution_lane', 'realtime'), row['id']))
            if not row["prepare_deadline_at"]:
                db.execute(
                    "UPDATE w3_ready_slots SET prepare_deadline_at=? WHERE id=?",
                    (
                        str(
                            time.time() + getattr(self.settings, "w3_prepare_timeout_seconds", 180)
                        ),
                        row["id"],
                    ),
                )
            if row["thread_id"]:
                db.execute(
                    "UPDATE w3_thread_registry SET kind='CASE' WHERE thread_id=?",
                    (row["thread_id"],),
                )
            result = dict(
                status="COMPLETED" if row["thread_id"] else "CREATING",
                thread_id=row["thread_id"],
                run_id=row["run_id"],
                slot_id=row["id"],
                error=row["error"],
                capsule_id=row["capsule_id"],
                claim_kind=row["claim_kind"],
                bind_operation_key="w3-slot-bind:"
                + request["case_id"]
                + ":"
                + request["record_id"],
            )
        return result, json.loads(row["config"])

    async def close(self):
        self.closed = True
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
