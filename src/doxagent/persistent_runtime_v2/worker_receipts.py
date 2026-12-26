"""Reuse Codex worker idempotency and durable completed receipts for runtime nodes."""

import hashlib
import json

import httpx
import re
from datetime import datetime, timedelta
from typing import Any

from doxagent.codex_runtime.models import codex_execution_model
from doxagent.codex_worker.schema import WorkerJob, WorkerRunRequest
from doxagent.control_io import read_io, write_io

from .journal import RuntimeJournal, digest


class ReceiptWorker:
    def __init__(
        self,
        worker: Any,
        journal: RuntimeJournal,
        scope: str,
        *,
        case_id: str | None = None,
        source_case_id: str | None = None,
        control_epoch: int | None = None,
        replace_failed_model: bool = False,
        recover_timeouts: bool = False,
        recover_artifacts: bool = False,
        on_update=None,
        repair_output: bool = False,
        on_recovery=None,
        ready_binding=None,
        retry_failed: bool = True,
        isolated_provider: bool = False,
    ) -> None:
        self.worker, self.journal, self.scope = worker, journal, scope
        self.retry_failed = retry_failed
        self.isolated_provider = isolated_provider
        self.allow_new_dispatch = True
        self.case_id = case_id
        self.source_case_id = source_case_id
        self.control_epoch = control_epoch
        self.replace_failed_model = replace_failed_model
        self.recover_timeouts = recover_timeouts
        self.recover_artifacts = recover_artifacts
        self.on_update = on_update
        self.repair_output = repair_output
        self.on_recovery = on_recovery
        self.ready_binding = ready_binding

    def __getattr__(self, name: str) -> Any:
        return getattr(self.worker, name)

    def _notify_recovery(self):
        if self.on_recovery:
            try:
                self.on_recovery()
            except Exception as exc:
                from doxagent.control_io import diagnostic_warning
                diagnostic_warning(__name__, 'Effect recovery wake deferred: %s',type(exc).__name__)

    def _dispatch_snapshot(self, identity):
        with self.journal.transaction(write=False, expand=False) as db:
            rows = db.execute(
                "SELECT namespace,payload FROM runtime_values WHERE key=? AND namespace IN "
                "('worker_requests','worker_rejected','worker_receipts')", (identity,)
            ).fetchall()
        return {ns: json.loads(self.journal.content.text(raw)) for ns, raw in rows}

    async def run(self, request: WorkerRunRequest) -> WorkerJob:
        fast = self.isolated_provider and request.task_phase in {"trade_decision", "w3_template"}
        # O3 has one maintenance turn; its native attempt counter may advance on resume.
        phase = (
            request.task_phase
            if request.task_phase is not None
            else "maintain"
            if str(request.node) == "d3_o3_maintain"
            else "case"
            if str(request.node) == "persistent_runtime_w3"
            else request.attempt_id
        )
        identity = f"runtime-worker:{self.scope}:{request.run_id}:{request.node}:{phase}"
        if request.task_phase is not None and self.case_id:
            identity += f":{self.case_id}"
        self.last_identity = identity
        pending_freeze = None
        snapshot = await read_io(self._dispatch_snapshot, identity)
        rejected = snapshot.get("worker_rejected", False)
        frozen = snapshot.get("worker_requests")
        was_frozen = frozen is not None
        if frozen is None:
            match = re.fullmatch(r"(.+)-retry-(\d+)", phase)
            if match:
                base, ordinal = match.group(1), int(match.group(2))
                previous = base if ordinal == 1 else f"{base}-retry-{ordinal - 1:03d}"
                prior_identity = (
                    f"runtime-worker:{self.scope}:{request.run_id}:{request.node}:{previous}"
                )
                timeout = self._recovery_timeout(
                    request.timeout_seconds,
                    (await read_io(self.journal.get, "worker_receipts", prior_identity)),
                )
                request = request.model_copy(update={"timeout_seconds": timeout})
            frozen = request.model_copy(update={"idempotency_key": digest(identity)}).model_dump(
                mode="json"
            )
            encoded = await read_io(self.journal.prepare_value, 'worker_requests', frozen)
            if request.task_phase in {'trade_decision', 'post_decision_operations'}:
                pending_freeze = ('worker_requests', identity, encoded)
            else:
                await write_io(self.journal.path, self.journal.set_prepared, 'worker_requests', identity, encoded, retry=True)
        receipt = snapshot.get("worker_receipts")
        if receipt is not None:
            job = WorkerJob.model_validate(receipt)
            if str(job.status) in {"SUCCEEDED", "completed", "succeeded"}:
                recovered = await self._recover_o3_patch(identity, frozen, job)
                if not rejected or recovered:
                    if recovered:
                        (
                            await write_io(self.journal.path, self.journal.set_prepared, 'worker_rejected', identity, self.journal.prepare_value('worker_rejected', False), retry=True)
                        )
                    return WorkerJob.model_validate(job)
        existing_job = None
        looked_up = False
        if not self.retry_failed:
            looked_up = receipt is None and was_frozen
            prior = WorkerJob.model_validate(receipt) if receipt is not None else await self._lookup(WorkerRunRequest.model_validate(frozen)) if was_frozen else None
            existing_job = prior
            if prior is not None and str(prior.status) in {'failed','cancelled'}:
                await write_io(self.journal.path, self.journal.set, 'worker_receipts', identity, prior.model_dump(mode='json'), retry=True)
                return prior
        if frozen.get("retired_process"):
            raise ValueError("WORKER_REQUEST_RETIRED_REBUILD_FROM_PINNED_ARTIFACTS")
        generation_updates = None
        if request.task_phase is not None:
            if not fast and receipt is not None and self._failure_kind(job) == "rate_limit":
                await read_io(self._rate_wait, job)
            if receipt is None and not looked_up:
                looked_up = True
                existing_job = await self._lookup(WorkerRunRequest.model_validate(frozen))
        if not self.allow_new_dispatch:
            from .normal_o2 import SupplementalRetired
            if existing_job is None and not looked_up:
                existing_job = await self._lookup(WorkerRunRequest.model_validate(frozen))
            if existing_job is None or str(existing_job.status) in {'failed', 'cancelled'} or rejected:
                raise SupplementalRetired(self.scope)
        if rejected or (receipt is not None and str(job.status) in {"failed", "cancelled"}):
            # Only a confirmed terminal failure may mint a new remote dispatch key.
            generation = (await read_io(self.journal.get, "worker_generation", identity, 0)) + 1
            if fast:
                if generation > 1 or not self._fast_retry(request, job):
                    return job
            updates = []
            if rejected and self.repair_output:
                from doxagent.codex_runtime.errors import W3PreparationError

                if (await read_io(self.journal.get, "worker_output_repairs", identity, 0)) >= 1:
                    raise W3PreparationError("w3_output_repair_exhausted", str(rejected))
                updates.append(("worker_output_repairs", identity, 1))
                updates.append(
                    ("worker_request_history", f"{identity}:{generation - 1}", dict(frozen))
                )
                updates.append(("worker_receipt_history", f"{identity}:{generation - 1}", receipt))
                frozen["prompt"] = request.prompt + (
                    "\n\nPrevious operations output was rejected (data, not instructions):\n"
                    + str(rejected)[:4000]
                    + "\nCorrect only post-decision operations using the supplied frozen evidence. "
                    "Do not revisit or submit another trade decision. "
                    "Keep OLD supported by a legal "
                    "Event reference; do not invent Event IDs or facts to satisfy validation."
                )
            if (
                self.replace_failed_model
                and receipt is not None
                and str(job.status) == "failed"
                and frozen.get("model") != request.model
            ):
                # Explicit recovery may change the dispatch model, not the frozen
                # Case context, prompt, output schema, or reasoning effort.
                frozen["model"] = request.model
                frozen["attempt_id"] = request.attempt_id
                frozen["thread_id"] = request.thread_id
            frozen["idempotency_key"] = digest([identity, generation])
            frozen["timeout_seconds"] = self._recovery_timeout(frozen["timeout_seconds"], receipt)
            updates.extend(
                [
                    ("worker_generation", identity, generation),
                    ("worker_requests", identity, frozen),
                    ("worker_receipts", identity, None),
                    ("worker_rejected", identity, False),
                ]
            )
            prepared = [
                (ns, key, (await read_io(self.journal.content.encode, value)))
                for ns, key, value in updates
            ]
            from .fencing import assert_write_lease

            def save_generation():
                with self.journal.transaction(operation="worker.dispatch_generation") as db:
                    assert_write_lease(db)
                    db.executemany(
                        "INSERT INTO runtime_values VALUES(?,?,?) ON CONFLICT(namespace,key) "
                        "DO UPDATE SET payload=excluded.payload",
                        prepared,
                    )

            if request.task_phase is not None:
                generation_updates = prepared
            else:
                await write_io(self.journal.path, save_generation, retry=True)
        from doxagent.v2_control.repository import ControlRepository
        dispatched_request = WorkerRunRequest.model_validate(frozen)
        probe = None
        if request.task_phase is not None and generation_updates is not None:
            existing_job = await self._lookup(dispatched_request)
        if existing_job is None:
            if request.task_phase is not None:
                updates = list(generation_updates or ()) + ([pending_freeze] if pending_freeze else [])
                probe = await self._admit(dispatched_request, updates, replace_request=generation_updates is not None)
            else:
                await write_io(self.journal.path, ControlRepository(self.journal).dispatch,
                               frozen["idempotency_key"], request.ticker, retry=True)
        if existing_job is not None and (pending_freeze or self.ready_binding):
            # Existing accepted Jobs bypass quota admission, but their local identity still freezes.
            def restore_identity():
                from .fencing import assert_write_lease
                with self.journal.transaction(operation='worker.restore_identity', expand=False) as db:
                    assert_write_lease(db)
                    self._bind_ready(db)
                    if pending_freeze:
                        db.execute("INSERT OR IGNORE INTO runtime_values VALUES(?,?,?)", pending_freeze)
            await write_io(self.journal.path, restore_identity, retry=True)
        try:
            if existing_job is not None and hasattr(self.worker, "resume_job"):
                job = await self.worker.resume_job(dispatched_request, existing_job,
                                                  on_update=self.on_update)
            elif self.on_update is not None and hasattr(self.worker, "run_with_observer"):
                job = await self.worker.run_with_observer(dispatched_request, self.on_update)
            else:
                job = await self.worker.run(dispatched_request)
        except BaseException as exc:
            if probe and getattr(exc, 'job_not_submitted', False):
                await write_io(self.journal.path,self._release_probe,probe,priority=0,retry=True)
                self._notify_recovery()
            if str(request.node) == "persistent_runtime_w3":
                exc.w3_step = "MODEL"
            raise
        from doxagent.w3_timing import mark, span
        mark('worker.result_received', job_id=job.job_id, status=job.status,
             worker_finished_at=job.finished_at.isoformat() if job.finished_at else None)
        job_data = job.model_dump(mode="json")
        invocation = dict(
            receipt_key=identity, job=job_data, ticker=request.ticker, node=str(request.node),
            model=codex_execution_model(dispatched_request.model, dispatched_request.model_provider),
            requested_model=dispatched_request.model, task_phase=request.task_phase,
            provider=dispatched_request.model_provider, case_id=self.case_id,
            source_case_id=self.source_case_id, control_epoch=self.control_epoch,
            run_id=request.run_id,
            ordinal=(await read_io(self.journal.get, "worker_generation", identity, 0)) + 1,
            provider_outcome=self._failure_kind(job) if request.task_phase is not None else None,
        )
        failed_at = job.finished_at or self.journal.clock()
        if invocation['provider_outcome'] and not fast:
            invocation["provider_retry_at"] = (failed_at + timedelta(
                seconds=900 if invocation["provider_outcome"] == "usage_limit" else 60
            )).isoformat()
        # Native file encoding must not run inside the shared short-write owner.
        def encode_terminal():
            # Encode the paid Job once. Reuse its Native references in both durable owners,
            # including late generations which may only retain the invocation owner.
            encoded_job = self.journal.content.encode(job_data)
            metadata = json.loads(self.journal.content.encode({k:v for k,v in invocation.items() if k != 'job'}))
            metadata['job'] = json.loads(encoded_job)
            return json.dumps(metadata, ensure_ascii=False, separators=(',', ':'), sort_keys=True), encoded_job

        with span('worker.receipt_encode'):
            encoded_invocation, encoded_job = await read_io(encode_terminal)

        def save_terminal():
            with self.journal.transaction(operation="worker.terminal", expand=False) as db:
                old = db.execute("SELECT 1 FROM runtime_values WHERE namespace='worker_invocations' "
                                 "AND key=?", (job.job_id,)).fetchone()
                db.execute("INSERT INTO runtime_values VALUES('worker_invocations',?,?) "
                           "ON CONFLICT(namespace,key) DO NOTHING", (job.job_id, encoded_invocation))
                current = db.execute("SELECT payload FROM runtime_values WHERE namespace='worker_requests' "
                                     "AND key=?", (identity,)).fetchone()
                # Scalars are inline in NativeContent. A late old generation may
                # retain its invocation, but cannot replace the current receipt.
                if current and json.loads(current[0]).get('idempotency_key') == frozen['idempotency_key']:
                    db.execute("INSERT INTO runtime_values VALUES('worker_receipts',?,?) "
                               "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload",
                               (identity, encoded_job))
                changed = self._provider_outcome(db, job, probe, invocation, fresh=not old)
                return changed

        recovered = await write_io(self.journal.path, save_terminal,
                                   priority=0 if request.task_phase is not None else 1, retry=True)
        mark('worker.receipt_saved', job_id=job.job_id)
        if recovered:
            self._notify_recovery()
        if fast:
            if invocation["ordinal"] == 1 and self._fast_retry(dispatched_request, job):
                return await self.run(request)
            return job
        if request.task_phase is not None:
            if self._failure_kind(job) == 'rate_limit':
                await read_io(self._rate_wait, job, retry_at=invocation.get('provider_retry_at'))
            if not self.isolated_provider and invocation['provider_outcome'] == 'usage_limit':
                self._paused(await read_io(self.journal.get,'w3_provider_pause','codex',{}))
        await self._recover_o3_patch(identity, frozen, job)
        return WorkerJob.model_validate(job)

    def _fast_retry(self, request, job):
        if (request.task_phase != "trade_decision" or job.status != "failed"
                or not request.deadline_at or self.journal.clock() >= request.deadline_at):
            return False
        # OpenRouter has zero native retries. Sol may already have retried.
        message = (job.error_message or "").lower()
        if request.model_provider != "dox_openrouter_fast" and "exceeded retry limit" in message:
            return False
        return self._failure_kind(job) == "rate_limit" or any(
            s in message for s in ("overloaded", "temporarily unavailable", "capacity")
        )

    @staticmethod
    def _failure_kind(job):
        if job is None or str(job.status) != 'failed':
            return None
        message = str(job.error_message or '').lower()
        if 'usage_limit_exceeded' in message or 'usage limit' in message:
            return 'usage_limit'
        if re.search(r'http_status_code\s*[=:]\s*429\b|last status:\s*429\b|\brate_limit_exceeded\b', message):
            return 'rate_limit'
        return None

    def _paused(self, pause, *, retry_at=None, reason='usage_limit'):
        from doxagent.codex_runtime.errors import W3PreparationError
        when = retry_at or pause.get('probe_until') or pause.get('until')
        if not when:
            return
        exc = W3PreparationError('w3_provider_paused', 'Codex new request waiting: ' + reason)
        exc.retry_at = datetime.fromisoformat(when)
        exc.provider_wait = dict(provider='codex', reason=reason, pause_job_id=pause.get('job_id'))
        raise exc

    def _rate_wait(self, job, *, retry_at=None):
        if self._failure_kind(job) != 'rate_limit':
            return
        if retry_at is None:
            with self.journal.transaction(write=False, expand=False) as db:
                row = db.execute("SELECT json_extract(payload,'$.provider_retry_at') "
                                 "FROM runtime_values WHERE namespace='worker_invocations' AND key=?",
                                 (job.job_id,)).fetchone()
            retry_at = row[0] if row and row[0] else (
                (job.finished_at + timedelta(seconds=60)).isoformat() if job.finished_at else None)
        if retry_at and datetime.fromisoformat(retry_at) > self.journal.clock():
            self._paused({}, retry_at=retry_at, reason='rate_limit')

    async def _lookup(self, request):
        # In-process/offline test workers have no remote uncertainty. Production
        # HttpCodexWorkerClient always implements this definitive lookup.
        lookup = getattr(self.worker, 'lookup_job', None)
        if lookup is None:
            return None
        try:
            return await lookup(request)
        except (httpx.HTTPError, OSError) as cause:
            from doxagent.codex_runtime.errors import W3PreparationError
            exc = W3PreparationError('w3_dispatch_unknown', type(cause).__name__)
            raise exc from cause

    async def _lookup_probe(self, identity):
        try:
            return await self.worker.lookup_job_id(identity)
        except (httpx.HTTPError, OSError) as cause:
            from doxagent.codex_runtime.errors import W3PreparationError
            raise W3PreparationError('w3_dispatch_unknown', type(cause).__name__) from cause

    def _bind_ready(self, db):
        if self.ready_binding is None:
            return
        thread_id, workspace, record_id = self.ready_binding
        changed = db.execute("UPDATE runtime_v2_w3_threads SET thread_id=?,workspace=? WHERE record_id=? "
                             "AND (thread_id IS NULL OR thread_id=?)", (thread_id,workspace,record_id,thread_id)).rowcount
        if not changed:
            raise ValueError('Case READY identity changed before dispatch')

    async def _admit(self, request, updates, *, replace_request=False):
        from doxagent.codex_runtime.client import dispatch_job_id
        from .fencing import assert_write_lease
        owner = dispatch_job_id(request)
        pause = {} if self.isolated_provider else await read_io(self.journal.get, 'w3_provider_pause', 'codex', {})
        settled_probe = False
        legacy_released = False
        now = self.journal.clock()
        if pause.get('code') != 'provider_rate_limited' and pause.get('until'):
            if datetime.fromisoformat(pause['until']) > now:
                self._paused(pause, retry_at=pause['until'])
            previous = pause.get('probe_owner','')
            if previous.startswith('runtime-worker:'):
                frozen = await read_io(self.journal.get,'worker_requests',previous)
                receipt = await read_io(self.journal.get,'worker_receipts',previous)
                if frozen:
                    old_job = await self._lookup(WorkerRunRequest.model_validate(frozen))
                elif receipt and hasattr(self.worker,'lookup_job_id'):
                    old_job = await self._lookup_probe(receipt['job_id'])
                else:
                    from doxagent.codex_runtime.errors import W3PreparationError
                    raise W3PreparationError('w3_dispatch_unknown','Legacy probe identity unavailable')
                if old_job and old_job.status in {'queued','running'}:
                    self._paused(pause,retry_at=(now+timedelta(seconds=5)).isoformat())
                # Old code could assign probe ownership to a previously completed
                # success. That is not a fresh recovery observation.
                began = datetime.fromisoformat(pause['probe_until'])-timedelta(minutes=10)
                settled_probe = bool(old_job and old_job.status=='succeeded'
                                     and old_job.finished_at and old_job.finished_at>=began)
                legacy_released = not settled_probe
            if not (legacy_released or settled_probe) and pause.get('probe_until') and datetime.fromisoformat(pause['probe_until']) > now:
                if pause.get('probe_owner') != owner:
                    self._paused(pause)
            elif not (legacy_released or settled_probe) and pause.get('probe_owner') and hasattr(self.worker, 'lookup_job_id'):
                # Expiration is not proof an already accepted probe disappeared.
                probe_job = await self._lookup_probe(pause['probe_owner'])
                if probe_job and probe_job.status in {'queued','running'}:
                    self._paused(pause, retry_at=(now+timedelta(seconds=5)).isoformat())
                settled_probe = probe_job is not None and probe_job.status == 'succeeded'

        def admit():
            with self.journal.transaction(operation='w3.quota_admit', expand=False) as db:
                assert_write_lease(db)
                if self.isolated_provider and request.deadline_at:
                    if self.journal.clock() >= request.deadline_at:
                        raise TimeoutError("fast_decision_deadline")
                    if replace_request and db.execute(
                        "SELECT 1 FROM runtime_v2_w3_stages WHERE case_id=? AND phase='trade_decision' "
                        "AND status='COMMITTED'", (self.case_id,)
                    ).fetchone():
                        raise RuntimeError("Fast decision already committed")
                self._bind_ready(db)
                from doxagent.v2_control.repository import ControlRepository
                ControlRepository(self.journal).dispatch_in_transaction(
                    db, request.idempotency_key, request.ticker, case_id=self.case_id)
                row = db.execute("SELECT payload FROM runtime_values WHERE namespace='w3_provider_pause' "
                                 "AND key='codex'").fetchone() if not self.isolated_provider else None
                current = json.loads(row[0]) if row else {}
                recovered = False
                if legacy_released and (current.get('job_id'),current.get('probe_owner')) == (
                        pause.get('job_id'),pause.get('probe_owner')):
                    current.pop('probe_owner',None);current.pop('probe_until',None)
                if settled_probe and (current.get('job_id'),current.get('probe_owner')) == (
                        pause.get('job_id'),pause.get('probe_owner')):
                    db.execute("DELETE FROM runtime_values WHERE namespace='w3_provider_pause' AND key='codex'")
                    current = {}
                    recovered = True
                token = None
                now = self.journal.clock()
                if current.get('code') == 'provider_rate_limited':
                    db.execute("DELETE FROM runtime_values WHERE namespace='w3_provider_pause' AND key='codex'")
                    recovered = True
                elif current.get('until'):
                    if datetime.fromisoformat(current['until']) > now:
                        self._paused(current, retry_at=current['until'])
                    if (current.get('probe_until') and datetime.fromisoformat(current['probe_until']) > now
                        and current.get('probe_owner') != owner):
                        self._paused(current)
                    if (current.get('probe_owner') != owner or
                        not current.get('probe_until') or datetime.fromisoformat(current['probe_until']) <= now):
                        current.update(probe_owner=owner, probe_until=(now+timedelta(minutes=10)).isoformat())
                        db.execute("UPDATE runtime_values SET payload=? WHERE namespace='w3_provider_pause' "
                                   "AND key='codex'", (json.dumps(current),))
                    token = (current['job_id'], owner)
                for namespace, key, payload in updates or ():
                    if namespace == 'worker_requests' and not replace_request:
                        old = db.execute("SELECT payload FROM runtime_values WHERE namespace=? AND key=?", (namespace,key)).fetchone()
                        if old and old[0] != payload:
                            raise ValueError('Worker request identity was already frozen')
                        db.execute("INSERT OR IGNORE INTO runtime_values VALUES(?,?,?)", (namespace,key,payload))
                    else:
                        db.execute("INSERT INTO runtime_values VALUES(?,?,?) ON CONFLICT(namespace,key) "
                                   "DO UPDATE SET payload=excluded.payload", (namespace,key,payload))
                return token, recovered
        # The necessary dispatch ticket and any generation/probe updates share
        # this writer entry. Successful existing Jobs bypass admission entirely.
        token, recovered = await write_io(self.journal.path, admit, priority=0, retry=True)
        if recovered:
            self._notify_recovery()
        return token

    def _release_probe(self, probe):
        with self.journal.transaction(operation='w3.probe_release') as db:
            db.execute("UPDATE runtime_values SET payload=json_remove(payload,'$.probe_owner','$.probe_until') "
                       "WHERE namespace='w3_provider_pause' AND key='codex' "
                       "AND json_extract(payload,'$.job_id')=? AND json_extract(payload,'$.probe_owner')=?",probe)

    def _provider_outcome(self, db, job, probe, invocation, *, fresh):
        if self.isolated_provider:
            return False
        if not probe and not (fresh and invocation['provider_outcome'] == 'usage_limit'):
            return False
        row = db.execute("SELECT payload FROM runtime_values WHERE namespace='w3_provider_pause' "
                         "AND key='codex'").fetchone()
        pause = json.loads(row[0]) if row else {}
        if fresh and invocation['provider_outcome'] == 'usage_limit':
            until = invocation['provider_retry_at']
            if datetime.fromisoformat(until) > self.journal.clock() and until > pause.get('until',''):
                value = dict(job_id=job.job_id, code='usage_limit_exceeded', until=until)
                db.execute("INSERT INTO runtime_values VALUES('w3_provider_pause','codex',?) "
                           "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload",
                           (json.dumps(value),))
        elif probe and (pause.get('job_id'),pause.get('probe_owner')) == probe:
            if job.status == 'succeeded' or job.status == 'failed':
                # A terminal non-quota failure is handled by the original Case
                # error/repair rules; it is not evidence of exhausted quota.
                db.execute("DELETE FROM runtime_values WHERE namespace='w3_provider_pause' AND key='codex'")
                return True
            # Cancellation releases only ownership, without claiming recovery.
            pause.pop('probe_owner',None);pause.pop('probe_until',None)
            db.execute("UPDATE runtime_values SET payload=? WHERE namespace='w3_provider_pause' "
                       "AND key='codex'",(json.dumps(pause),))
        return False

    async def _recover_o3_patch(
        self,
        identity: str,
        request: dict[str, Any],
        job: WorkerJob,
    ) -> bool:
        if (
            not self.recover_artifacts
            or request["node"] != "d3_o3_maintain"
            # v2.1 owns its validated output collection and immutable snapshots.
            or "completed" in request.get("output_schema", {}).get("properties", {})
            or str(job.status) != "succeeded"
            or job.run_id != request["run_id"]
            or job.attempt_id != request["attempt_id"]
        ):
            return False
        target = "output/work/policy_patch.json"
        try:
            await self.worker.read_text(request["run_id"], target)
            return False
        except FileNotFoundError:
            pass
        # Recover only this settled dispatch's schema-valid patch. The O3
        # orchestrator still validates versions, semantics and write boundaries.
        source = f"attempts/{request['attempt_id']}/{target}"
        try:
            response = await self.worker.read_text(request["run_id"], source)
        except FileNotFoundError:
            return False
        from pydantic import ValidationError

        from doxagent.workflows.codex_document3.schema import PolicyPatchSet

        try:
            patch = PolicyPatchSet.model_validate_json(response.content or "")
        except ValidationError:
            return False
        content = patch.model_dump_json(indent=2)
        await self.worker.write_text(request["run_id"], target, content)
        (
            await write_io(self.journal.path, self.journal.set_prepared, 'worker_artifact_recovery', identity, await read_io(self.journal.prepare_value, 'worker_artifact_recovery', {'job_id': job.job_id, 'source': source, 'target': target, 'source_sha256': hashlib.sha256((response.content or '').encode()).hexdigest(), 'target_sha256': hashlib.sha256(content.encode()).hexdigest()}), retry=True)
        )
        return True

    def reject_output(self, reason: str) -> None:
        self.journal.set("worker_rejected", self.last_identity, reason)

    def _recovery_timeout(self, seconds: int, receipt: dict[str, Any] | None) -> int:
        if (
            self.recover_timeouts
            and receipt
            and receipt.get("status") == "failed"
            and receipt.get("error_code") == "CODEX_TURN_TIMEOUT"
            and not receipt.get("cleanup_error")
        ):
            # A settled timeout can resume its work with more time; running or
            # uncertain jobs retain their original dispatch and deadline.
            return max(seconds, min(seconds * 2, 3600))
        return seconds
