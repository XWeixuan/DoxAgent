"""Trade-first W3 execution using the existing effects and output transaction."""

from __future__ import annotations

import json
import logging
import time
from threading import Lock
from doxagent.running_mode import RunningMode

from datetime import UTC, datetime

from doxagent.codex_worker.schema import ThreadForkRequest
from doxagent.w3_timing import observed
from doxagent.workflows.codex_document3.schema import PolicyDecision

from . import policy_consumption
from .fencing import assert_write_lease
from .journal import digest, encode
from .message_pin import apply_pin_actions, message_content
from .policy_watch import apply_v4_actions
from .schema import (
    ArchiveRecord,
    ArchiveResultBasis,
    BadcaseRecord,
    ProvisionalFactDetail,
    RuntimeEffect,
    RuntimePrimaryRoute,
    RuntimeRouteDecision,
    RuntimeSideEffect,
    TradeDecisionOrigin,
    TradeRecord,
    W3CoverageGapRecord,
)
from .trade_output import TradeOutputService
from .w3 import W3Error
from .w3_assets import instruction_assets, research_assets
from .w3_context import (
    build_case_payload,
    case_labels,
    event_matches,
    freeze_history,
    global_snapshot,
    history_payload,
    policy_associations,
    resolve_event_subjects,
)
from .w3_contracts import (
    OPERATIONS_PHASE,
    TRADE_PHASE,
    W3_LEGACY_CONTRACT,
    contract_models,
    is_unified_contract,
    is_pin_watch_contract,
)
from .w3_models import preparation_profile
from .w3_research_store import ENTRY
from .w3_threads import W3ThreadRegistry


class W3Execution:
    def __init__(self, service):
        if service.journal is None:
            raise ValueError("W3 v4 requires the durable Runtime journal")
        self.service = service
        self.journal = service.journal
        self.registry = W3ThreadRegistry(self.journal)
        self._public_lock = Lock()
        self._public_ready = {}
        self._public_pending = set()
        bind = getattr(self.agent, 'bind_recovery_notifier', None)
        if bind:
            bind(self.service._wake_effects)

    @property
    def agent(self):
        return self.service._w3_agent

    def prepare_public(self, ticker, *, fast_branch=None):
        """Publication/startup preparation, never a business Case or trade turn."""
        from types import SimpleNamespace

        from .schema import RuntimeVersionPin

        active = self.journal.get("w3_entry", "pending") or self.journal.get("execution", "active")
        if not active or not self.service.input_snapshot_loader:
            return
        bundle = self.service.execution_bundles.get(active)
        assets = instruction_assets(bundle["assets"])
        if "w3/AGENTS.md" not in assets and 'w3/trade.md' not in assets:
            return
        load_pin = getattr(self.service.input_snapshot_loader, 'public_pin', None)
        if load_pin:
            pin = load_pin(ticker)
            if pin is None:
                return
        else:
            snapshot = self.service.input_snapshot_loader(ticker)
            if fast_branch and str(snapshot.running_mode) != 'LIGHTWEIGHT':
                return
            pin = RuntimeVersionPin(
                running_mode=snapshot.running_mode,
                event_library_root=snapshot.event_library_root,
                document1_run_id=snapshot.document1_run_id,
                document2_run_id=snapshot.document2_run_id,
                event_library_version=snapshot.index.version,
                policy_set_version=snapshot.projection.policy_set_version if snapshot.projection else None,
                runtime_projection_version=snapshot.projection.policy_set_version if snapshot.projection else None,
                provisional_snapshot_version=0,
            )
        if fast_branch and str(pin.running_mode) != 'LIGHTWEIGHT':
            return
        identity = digest([active, pin.model_dump(mode="json"), "instructions-only-v1"])
        new_public = bundle.get("contracts", {}).get("w3_entry_version") in {ENTRY, "w3-entry-v6"}
        business_contract = (
            bundle.get("contracts", {}).get("w3_contract_version") or W3_LEGACY_CONTRACT
        )
        if self.journal.get("w3_public_preparation", ticker) == identity and not new_public:
            return
        asset_case = SimpleNamespace(
            ticker=ticker,
            w3_contract_version=business_contract,
            version_pin=pin,
            frozen_inputs=dict(w3_assets=assets, w3_contracts=bundle.get("contracts", {})),
        )
        from .w3 import research_pin_key

        if fast_branch != "B" and (not new_public or not self.journal.get("w3_research_v2", research_pin_key(asset_case))):
            self.agent.prepare_public_assets(asset_case)
        args = ticker, bundle, assets, pin, business_contract, new_public, {}
        initializing = self._prepare_public_profile(*args, fast_branch)
        if not initializing and not fast_branch:
            if self.journal.get("w3_public_preparation", ticker) != identity:
                self.journal.set("w3_public_preparation", ticker, identity)
            if new_public and self.journal.get("w3_entry_active", ticker) != active:
                self.journal.set("w3_entry_active", ticker, active)
        config = getattr(self.service, "fast_lane_config", None)
        if (not fast_branch and config and config.enabled and ticker in config.tickers
                and str(pin.running_mode) == "LIGHTWEIGHT"):
            for branch in ("A", "B"):
                try:
                    self._prepare_public_profile(*args, branch)
                except Exception as exc:
                    self.journal.gap("fast-public-prepare", ticker, type(exc).__name__, str(exc)[:1000])

    def _prepare_public_profile(self, ticker, bundle, assets, pin, business_contract, new_public, templates, fast_branch):
        from types import SimpleNamespace

        initializing = False
        for model, effort in (("gpt-6.2-sol", "high"),):
            profile = dict(
                model=model, effort=effort, provider=getattr(self.agent, "_model_provider", None),
                service_tier="default"
            )
            case = SimpleNamespace(
                ticker=ticker,
                w3_contract_version=business_contract,
                case_id="public-" + ticker + "-" + digest(profile)[:16],
                version_pin=pin,
                source=SimpleNamespace(message_bus_event_time=self.journal.clock()),
                frozen_inputs=dict(
                    w3_assets=assets,
                    w3_contracts=bundle.get("contracts", {}),
                    w3_execution_profile=profile,
                ),
            )
            if fast_branch:
                from .fast_lane import branch_case
                # Public templates use the same branch projection and capability identity as Cases.
                case = branch_case(case, fast_branch, getattr(self.agent, '_model_provider', None))
                profile = preparation_profile(case)
                assets = instruction_assets(case.frozen_inputs['w3_assets'])
            environment = self.agent.environment
            capabilities = (
                [environment.web_search_mode, environment.compatibility()]
                if environment.mode != "PRODUCTION"
                else [
                    "live",
                    {"read_only": True, "data_mcp_enabled": True, "allow_subagents": False},
                ]
            )
            layout = ENTRY if new_public else "instructions-only-v1"
            compatibility = digest(
                [
                    assets,
                    *([bundle["contracts"]["w3_harness_profile"]] if bundle.get("contracts", {}).get("w3_harness_profile") else []),
                    profile,
                    *capabilities,
                    business_contract,
                    *(
                        [
                            bundle["contracts"].get("w3_trade_schema_hash"),
                            bundle["contracts"].get("w3_operations_schema_hash"),
                        ]
                        if is_unified_contract(business_contract)
                        else []
                    ),
                    layout,
                ]
            )
            key = digest([None if new_public else ticker, compatibility, layout])
            if key in templates:
                template, acquired = templates[key], False
            else:
                template, acquired = self.registry.template(ticker, key, compatibility)
                if new_public and template["status"] == "READY":
                    templates[key] = template
            if template["status"] != "READY":
                if not acquired:
                    initializing = True
                    continue
                if self.service.coordinator is not None:
                    self.service.coordinator._background.submit(
                        self._initialize_template, case, template
                    )
                    initializing = True
                else:
                    self._initialize_template(case, template)
            elif new_public and hasattr(self.agent, "configure_ready"):
                # Only background prepares share a success within this refresh
                # period. Cases and the Worker refill path never wait on this lock.
                token = (fast_branch, key, template["thread_id"],
                         getattr(environment, "web_search_mode", None))
                with self._public_lock:
                    recent = self._public_ready.get(fast_branch)
                    if recent and token == recent[0] and time.monotonic() - recent[1] < 29:
                        continue
                    if token in self._public_pending:
                        return True
                    self._public_pending.add(token)
                try:
                    prepared = self.agent.configure_ready(case, template)
                    if prepared and not prepared.get("ready"):
                        initializing = True
                    else:
                        with self._public_lock:
                            self._public_ready[fast_branch] = (token, time.monotonic())
                finally:
                    with self._public_lock:
                        self._public_pending.discard(token)
        return initializing

    @observed("case.events")
    def _events(self, case):
        from .service import _w1_canonical_event_business_payload, _w1_provisional_business_payload

        frozen = self.journal.get("round_inputs", f"{case.case_id}:W1:R2", {})
        from .w1_r2_context import frozen_event_details

        details = frozen_event_details(frozen)
        events = details.get("canonical_events", []) + details.get("provisional_events", [])
        if not events and case.w1_final.reference_ids:
            loaded = self.service._known_for_case(case).details(
                case.ticker, case.version_pin.event_library_version, case.w1_final.reference_ids
            )
            events = (
                [_w1_canonical_event_business_payload(e) for e in loaded.events] if loaded else []
            )
            provisional = (
                [ProvisionalFactDetail.model_validate(p) for p in case.frozen_inputs.get('provisional', [])]
                if case.frozen_inputs.get('fact_context235') else self.service._visible_provisional(case)
            )
            events.extend(_w1_provisional_business_payload(p) for p in provisional)
        selected = []
        for eid in case.w1_final.reference_ids:
            row = next(
                (e for e in events if e.get("event_id", e.get("provisional_event_id")) == eid), None
            )
            if row is None:
                raise W3Error("w3_event_evidence_missing", f"Referenced Event {eid} is unavailable")
            selected.append(row)
        return selected

    def _initialize_template(self, case, template):
        try:
            _, job = self.agent.run_phase(
                case=case,
                record=template,
                phase="w3_template",
                payload=dict(
                    template_format="instructions-only-v1",
                )
                if not getattr(self.agent, "entry_enabled", lambda c: False)(case)
                else dict(template_format=ENTRY),
                context=None,
                research=None,
            )
            self.agent.register_template(job.job_id)
            self.registry.ready_template(
                template["record_id"], job.thread_id, template["lease_token"]
            )
            template["thread_id"] = job.thread_id
            if hasattr(self.agent, "configure_ready"):
                self.agent.configure_ready(
                    case, template, active_public=case.case_id.startswith("public-")
                )
        except BaseException as exc:
            exc.w3_step = "TEMPLATE_INIT"
            with self.journal.transaction() as db:
                db.execute(
                    "UPDATE runtime_v2_w3_threads SET status='FAILED',lease_until=NULL "
                    "WHERE record_id=? AND lease_token=?",
                    (template["record_id"], template["lease_token"]),
                )
            raise
        return template

    def _thread_signature(self, case):
        profile = preparation_profile(
            case,
            model=getattr(self.agent, "_model", "gpt-6-luna"),
            effort=getattr(self.agent, "_effort", "max"),
            provider=getattr(self.agent, "_model_provider", None),
            override=getattr(self.agent, "_execution_model_override", None),
        )
        new_entry = getattr(self.agent, "entry_enabled", lambda c: False)(case)
        layout = ENTRY if new_entry else "instructions-only-v1"
        environment = getattr(self.agent, "environment", None)
        capabilities = (
            [environment.web_search_mode, environment.compatibility()]
            if environment and environment.mode != "PRODUCTION"
            else ["live", {"read_only": True, "data_mcp_enabled": True, "allow_subagents": False}]
        )
        compatibility = digest(
            [
                instruction_assets(case.frozen_inputs["w3_assets"]),
                *([case.frozen_inputs["w3_contracts"]["w3_harness_profile"]] if case.frozen_inputs.get("w3_contracts", {}).get("w3_harness_profile") else []),
                profile,
                *capabilities,
                case.w3_contract_version or W3_LEGACY_CONTRACT,
                *(
                    [
                        case.frozen_inputs.get("w3_contracts", {}).get("w3_trade_schema_hash"),
                        case.frozen_inputs.get("w3_contracts", {}).get("w3_operations_schema_hash"),
                    ]
                    if is_unified_contract(case.w3_contract_version)
                    else []
                ),
                layout,
            ]
        )
        return profile, new_entry, compatibility, layout

    @observed("case.thread_prepare")
    def _thread(self, case, context, research, event_keys=None, stage_key=TRADE_PHASE):
        owned = self.registry.bound(case.case_id, stage_key)
        stage = self.registry.stage(case.case_id, stage_key)
        record_id = (stage.get("input_refs") or {}).get("record_id")
        if owned is None and record_id:
            with self.journal.transaction() as db:
                row = db.execute(
                    "SELECT * FROM runtime_v2_w3_threads WHERE record_id=?", (record_id,)
                ).fetchone()
                if row is None or row["owner_case_id"] not in {None, case.case_id}:
                    raise W3Error(
                        "w3_prepare_identity_conflict", "Original Case record unavailable"
                    )
                db.execute(
                    "UPDATE runtime_v2_w3_threads SET owner_case_id=? WHERE record_id=?",
                    (case.case_id, record_id),
                )
                owned = dict(row)
                owned["owner_case_id"] = case.case_id
        accepted_at = datetime.fromisoformat(
            self.registry.stage(case.case_id, stage_key)["accepted_at"]
        )
        profile, new_entry, compatibility, layout = self._thread_signature(case)
        if owned is None:
            template_key = digest([None if new_entry else case.ticker, compatibility, layout])
            template, acquired = self.registry.template(case.ticker, template_key, compatibility)
            if template["status"] != "READY":
                if not acquired:
                    raise W3Error(
                        "w3_template_initializing", "W3 template initialization is active"
                    )
                coordinator = self.service.coordinator
                if coordinator is not None and getattr(self.agent, "supports_prepare", False):
                    coordinator._background.submit(self._initialize_template, case, template)
                    raise W3Error("w3_template_initializing", "Public Template is being prepared")
                self._initialize_template(case, template)
            owned = self.registry.create_case(
                ticker=case.ticker,
                case_id=case.case_id,
                compatibility=compatibility,
                parent_id=template["thread_id"],
                accepted_at=accepted_at, stage_key=stage_key,
            )
        refs = self.registry.stage(case.case_id, stage_key).get("input_refs") or {}
        wanted = dict(refs, record_id=owned["record_id"], operation_key="w3-fork:" + owned["record_id"])
        if refs != wanted:
            with self.journal.transaction() as db:
                db.execute(
                    "UPDATE runtime_v2_w3_stages SET input_refs=? WHERE case_id=? AND phase=?",
                    (encode(wanted), case.case_id, stage_key),
                )
        return self._prepared_thread(case, owned, profile, stage_key)

    def _prepared_thread(self, case, owned, profile, stage_key):
        if not owned["thread_id"] and not getattr(self.agent, "supports_prepare", False):
            child = self.agent.fork_thread(
                ThreadForkRequest(
                    parent_thread_id=owned["parent_id"],
                    run_id=owned["workspace"],
                    idempotency_key="w3-fork:" + owned["record_id"],
                    model=profile["model"],
                    model_provider=profile["provider"],
                )
            )
            owned["thread_id"] = child["thread_id"]
            self.registry.set_thread(owned["record_id"], owned["thread_id"])
        if getattr(self.agent, "entry_enabled", lambda c: False)(case) and not owned["thread_id"] and not getattr(self.agent, "late_ready_claim", False):
            self.agent.claim_ready(case, owned, profile)
        owned["stage_key"] = stage_key
        return owned

    def _register_entry(self, case):
        stages, records, frozen = self.registry.registration(case.case_id)
        main = stages.get(TRADE_PHASE)
        if main and main['status'] == 'COMMITTED':
            return stages, records, frozen
        phases = (TRADE_PHASE+':A', TRADE_PHASE+':B') if case.frozen_inputs.get('w3_trade_mode') == 'dual_consensus' else (TRADE_PHASE,)
        # Missing optional timing alone must not reopen the registration writer.
        needed = {'w3_recent_filled_snapshot', 'w3_global_input'}
        if main and all(p in stages and p in records and records[p]['owner_case_id'] == case.case_id for p in phases) and needed <= frozen.keys():
            return stages, records, frozen
        origin = dict(case_id=case.case_id, started_at_utc=datetime.now(UTC).isoformat())
        accepted_at = self.journal.clock()
        if 'w3_recent_filled_snapshot' not in frozen:
            from .w3_v6 import prepare_recent_trade
            frozen['w3_recent_filled_snapshot'] = prepare_recent_trade(self.journal, self.service.repository, case)
        if 'w3_global_input' not in frozen:
            replay = case.frozen_inputs.get('w3_replay') or {}
            with self.journal.transaction(write=False, operation='case.global_input.read') as db:
                frozen['w3_global_input'] = replay.get('global_state') or global_snapshot(db, case.ticker, self.journal.clock())
        frozen.setdefault('w3_time_awareness', origin)
        profile, new_entry, compatibility, layout = self._thread_signature(case)
        key = digest([None if new_entry else case.ticker, compatibility, layout])
        template = self.registry.find_ready_template(key, compatibility)
        # Cold public preparation keeps a main/frozen anchor; normal READY
        # registration creates all missing identities in this same transaction.
        registered = self.registry.register_trade_bundle(
            case_id=case.case_id, ticker=case.ticker, phases=phases if template else (),
            template=template, compatibility=compatibility, frozen=frozen, accepted_at=accepted_at,
        )
        return registered if template else (registered[0], None, registered[2])

    def _switch_dispatch_guard(self, case):
        from doxagent.v2_control.running_mode_switch import active_switch
        from doxagent.v2_control.repository import ControlError
        with self.journal.transaction(write=False) as db:
            if active_switch(db, case.ticker):
                raise ControlError("MODE_SWITCH_BUSY")

    @observed("case.trade")
    def trade(self, case):
        if case.frozen_inputs.get("fast_lane"):
            from .fast_execution import FastW3Execution
            return FastW3Execution(self).trade(case)
        pending = None
        bundle = self._register_entry(case) if (is_pin_watch_contract(case.w3_contract_version)
                  and getattr(self.agent, 'entry_enabled', lambda c: False)(case)) else None
        stage = bundle[0][TRADE_PHASE] if bundle else self.registry.begin_stage(case.case_id, TRADE_PHASE)
        if bundle and bundle[2].get('w3_time_awareness') is not None:
            # The registration already loaded the authoritative origin. Carry it
            # with the Case to both branches instead of querying SQLite again.
            case.frozen_inputs['w3_time_awareness'] = bundle[2]['w3_time_awareness']
        if stage["status"] == "COMMITTED":
            self._restore_trade(case, stage)
            self._sync_route_case(case, {"thread_id": stage["thread_id"]})
            return
        if stage["result_json"] is None:
            if is_pin_watch_contract(case.w3_contract_version) and not bundle:
                from .w3_v6 import freeze_recent_trade
                freeze_recent_trade(self.journal, self.service.repository, case)
            record = (bundle[1] or {}).get(TRADE_PHASE) if bundle else self.registry.owned(case.case_id)
            recovered = None if case.frozen_inputs.get("w3_trade_mode") == "dual_consensus" else self._recover_result(case, TRADE_PHASE, record)
            if recovered is not None:
                return self._commit_trade(case,record,recovered)
            if ((not bundle or not case.frozen_inputs.get('w3_time_awareness'))
                    and hasattr(self.agent, "begin_trade_timing")):
                origin = self.agent.begin_trade_timing(case.case_id)
                if origin is not None:
                    case.frozen_inputs.setdefault(
                        'w3_time_awareness', origin.model_dump(mode='json'),
                    )
            if hasattr(self.agent, "queue_market"):
                self.agent.queue_market(case)
            elif hasattr(self.agent, "start_market"):
                self.agent.start_market(case)
            replay = case.frozen_inputs.get("w3_replay")
            membership = None if is_pin_watch_contract(case.w3_contract_version) else freeze_history(
                self.journal, case, datetime.fromisoformat(stage["accepted_at"])
            )
            saved_state = bundle[2]['w3_global_input'] if bundle else self.journal.get("w3_global_input", case.case_id)
            if saved_state is None:
                with self.journal.transaction(
                    write=False, operation="case.global_input.read"
                ) as db:
                    saved_state = (replay or {}).get("global_state") or global_snapshot(
                        db, case.ticker, self.journal.clock()
                    )
                self.journal.set("w3_global_input", case.case_id, saved_state)
            self._switch_dispatch_guard(case)
            context = self.agent.prepare_case(case)
            new_entry = getattr(self.agent, "entry_enabled", lambda c: False)(case)
            research = None if new_entry else research_assets(context, self.journal)
            event_keys = resolve_event_subjects(
                self.journal, case, event_matches(case.model_dump(mode="json"))
            )
            if is_pin_watch_contract(case.w3_contract_version):
                from .w3_v6 import history_matches
                history, matches = [], (bundle[2]['w3_recent_filled_snapshot']['matches'] if bundle
                                       else history_matches(self.journal, self.service.repository, case))
            else:
                history, matches = history_payload(self.journal, self.service.repository, case, membership)
            if replay is not None and not is_pin_watch_contract(case.w3_contract_version):
                history = replay.get("recent_trade_intents", history)
                matches = replay.get("history_matches", matches)
            labels = case_labels(
                case,
                history_matches=matches,
                event_keys=event_keys
                if event_keys is not None
                else resolve_event_subjects(
                    self.journal, case, event_matches(case.model_dump(mode="json"))
                ),
                watch_followup=bool(case.frozen_inputs.get("policy_watch_followup")),
            )
            payload = build_case_payload(
                case,
                context,
                events=self._events(case),
                history=history,
                labels=labels,
                state=saved_state,
                journal=self.journal,
            )
            if research:
                payload["research_path"] = "context/research/" + research[0]
                self.journal.set("w3_case_research", case.case_id, payload["research_path"])
            if case.frozen_inputs.get('w3_trade_mode') == 'dual_consensus':
                return self._trade_pair(case, payload, context, research, event_keys, registration=bundle)
            record = (self._prepared_thread(case, bundle[1][TRADE_PHASE], self._thread_signature(case)[0], TRADE_PHASE)
                      if bundle and bundle[1] else self._thread(case, context, research, event_keys))
            try:
                decision, job = self.agent.run_phase(
                    case=case, record=record, phase=TRADE_PHASE,
                    payload=payload, context=context, research=research,
                )
            except W3Error as exc:
                reader = getattr(exc, "phase_result", None)
                if reader:
                    from functools import partial
                    exc.effect_continuation = partial(
                        self._resume_result, case.case_id, TRADE_PHASE, record["record_id"], reader
                    )
                raise
            if is_pin_watch_contract(case.w3_contract_version):
                pending = self._prepare_result(TRADE_PHASE, decision, job, record['thread_id'])
            else:
                self._write_result(lambda: self.registry.save_result(
                    case.case_id, TRADE_PHASE, decision, thread_id=record["thread_id"], worker_job_id=job.job_id))
        else:
            if case.frozen_inputs.get('w3_trade_mode') == 'dual_consensus':
                return self._commit_pair(case)
            decision = contract_models(case.w3_contract_version)[0].model_validate(
                stage["result_json"]
            )
            record = self.registry.bound(case.case_id) or self.registry.owned(case.case_id) or {"thread_id": stage["thread_id"]}
        return self._commit_trade(case, record, decision, pending=pending)

    def _trade_pair(self, case, payload, context, research, event_keys, registration=None):
        records = {}
        for label in ("A", "B"):
            key = TRADE_PHASE + ":" + label
            stage = registration[0][key] if registration and registration[1] else self.registry.begin_stage(case.case_id, key)
            if stage["result_json"] is None:
                records[label] = (self._prepared_thread(case, registration[1][key], self._thread_signature(case)[0], key)
                                  if registration and registration[1]
                                  else self._thread(case, context, research, event_keys, stage_key=key))
        if not records:
            return self._commit_pair(case)

        def prepare_save(label, result, job):
            key = TRADE_PHASE + ":" + label
            stage = self.registry.stage(case.case_id, key)
            refs = dict(stage.get("input_refs") or {})
            refs.update(
                duration_ms=(job.finished_at - job.started_at).total_seconds() * 1000
                if job.finished_at and job.started_at
                else None,
                raw_output=job.final_response,
                job_id=job.job_id,
                started_at=job.started_at.isoformat() if job.started_at else None,
                finished_at=job.finished_at.isoformat() if job.finished_at else None,
            )
            telemetry = getattr(job, "telemetry", None)
            refs["telemetry"] = telemetry.model_dump(mode="json") if telemetry else None
            workspace = records[label]["workspace"]
            identity = f"runtime-worker:{case.case_id}:{workspace}:persistent_runtime_w3:trade_decision:{case.case_id}"
            request = self.journal.get("worker_requests", identity) or {}
            refs["request"] = {
                k: request.get(k)
                for k in (
                    "model",
                    "effort",
                    "model_provider",
                    "task_phase",
                    "w3_entry_version",
                    "web_search_mode",
                )
            }
            refs["input_sha"] = digest([request.get("prompt"), request.get("output_schema")])
            refs["workspace"] = workspace
            # Native reads, request hashing and large telemetry encoding stay on
            # the current owner, outside BOTH the short writer and SQL transaction.
            payload=result.model_dump(mode='json') if hasattr(result,'model_dump') else result
            return key, job, payload, encode(payload), encode(refs)

        pending = []

        def save_batch(results):
            prepared = [prepare_save(*result) for result in results]
            if len(results) == len(records):
                pending.extend(prepared)
                return
            ack = encode({"case_id": case.case_id})

            def persist():
                saved_jobs = []
                with self.journal.transaction() as db:
                    for key, job, payload, result_json, refs_json in prepared:
                        old = db.execute(
                            "SELECT worker_job_id, result_json FROM runtime_v2_w3_stages "
                            "WHERE case_id=? AND phase=?", (case.case_id, key),
                        ).fetchone()
                        if old and old[1] is not None:
                            if old[0] != job.job_id or json.loads(old[1]) != payload:
                                raise ValueError("a saved W3 branch result and Job are immutable")
                            continue
                        self.registry.save_result_in_transaction(
                            db, case.case_id, key, payload, result_json,
                            thread_id=job.thread_id, worker_job_id=job.job_id,
                        )
                        db.execute(
                            "UPDATE runtime_v2_w3_stages SET input_refs=? WHERE case_id=? AND phase=?",
                            (refs_json, case.case_id, key),
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO runtime_values VALUES('w3_ack_pending',?,?)",
                            (job.job_id, ack),
                        )
                        saved_jobs.append(job.job_id)
                return saved_jobs

            for job_id in self._write_result(persist):
                self.service._effect_executor.submit(self._ack, job_id)

        def save(label, result, job):
            save_batch([(label, result, job)])

        try:
            self.agent.run_trade_pair(
                case=case,
                records=records,
                payload=payload,
                context=context,
                research=research,
                save=save,
                save_batch=save_batch,
            )
        except W3Error as exc:
            reader = getattr(exc, "phase_result", None)
            if reader:
                from functools import partial

                exc.effect_continuation = partial(self._resume_pair, case.case_id, reader, pending)
            raise
        return self._commit_pair(case, pending=pending)

    def _resume_pair(self, case_id, reader, pending=None):
        reader()
        return self._commit_pair(self.service.repository.get_case(case_id), pending=pending)

    def _commit_pair(self, case, pending=None):
        from .w3_consensus import aggregate
        from .w3_contracts import W3DirectionDecision

        stages = self.registry.trade_stages(case.case_id)
        for key, job, payload, encoded, refs in pending or ():
            stages[key] = dict(stages[key], result_json=payload, worker_job_id=job.job_id,
                               thread_id=job.thread_id, input_refs=json.loads(refs))
        main = stages[TRADE_PHASE]
        if main["status"] == "COMMITTED":
            self._restore_trade(case, main)
            return
        branches = {}
        for label in ("A", "B"):
            stage = stages.get(TRADE_PHASE + ":" + label)
            if not stage or stage["result_json"] is None:
                raise W3Error("CONSENSUS_INCOMPLETE", "Two valid Trade results are required")
            branches[label] = dict(
                result=stage["result_json"],
                duration_ms=(stage.get("input_refs") or {}).get("duration_ms"),
            )
        result, summary = aggregate(branches)
        selected = stages[TRADE_PHASE + ":" + summary["selected_branch"]]
        record = self.registry.bound(case.case_id, TRADE_PHASE + ":" + summary["selected_branch"])
        summary.update(
            record_id=record["record_id"],
            operation_key="w3-fork:" + record["record_id"],
            branches={k: dict(stage_key=TRADE_PHASE + ":" + k) for k in branches},
        )
        case.w3_consensus = dict(
            summary,
            branches={
                k: dict(
                    v,
                    worker_job_id=stages[TRADE_PHASE + ":" + k][
                        "worker_job_id"
                    ],
                    thread_id=stages[TRADE_PHASE + ":" + k]["thread_id"],
                )
                for k, v in branches.items()
            },
        )
        # Immutable paid A/B receipts already form the recovery anchor. The
        # derived representative is published with the business decision.
        representative = (encode(summary), encode(result), record['thread_id'],
                          selected['worker_job_id'] if summary['result_source'] == 'MODEL_BRANCH' else None)
        return self._commit_trade(case, record, W3DirectionDecision.model_validate(result),
                                  consensus=(representative, stages), pending=pending)

    def _resume_result(self, case_id, phase, record_id, reader):
        from doxagent.w3_timing import mark
        mark('phase.continuation_started', task_phase=phase)
        case = self.service.repository.get_case(case_id)
        stage = self.registry.stage(case_id, phase)
        if stage["result_json"] is None:
            result, job = reader()
            if is_pin_watch_contract(case.w3_contract_version):
                with self.journal.transaction(write=False, expand=False) as db:
                    row = db.execute("SELECT * FROM runtime_v2_w3_threads WHERE record_id=?", (record_id,)).fetchone()
                if row is None:
                    raise W3Error('w3_case_thread_missing', 'Frozen Case thread is unavailable')
                record = dict(row)
                pending = self._prepare_result(phase, result, job, job.thread_id or record['thread_id'])
                if phase == TRADE_PHASE:
                    return self._commit_trade(case, record, result, pending=pending)
                trade_stage = self.registry.stage(case_id, TRADE_PHASE)
                state = self.journal.get('w3_operations_input', case_id)
                if state is None:
                    raise W3Error('w3_frozen_input_missing', 'Frozen Operations input is unavailable')
                return self._commit_operations(case, record, result, trade_stage, state, pending=pending)

            self._write_result(lambda: self.registry.save_result(case_id, phase, result,
                                      thread_id=job.thread_id, worker_job_id=job.job_id))
            mark('phase.result_saved', task_phase=phase, job_id=job.job_id)
        # Resume the durable result, never prepare context or invoke the model again.
        return self.trade(case) if phase == TRADE_PHASE else self.operations(case)

    def _write_result(self, callback):
        writer = getattr(self.agent, 'write_result', None)
        return writer(callback) if writer else callback()

    def _recover_result(self, case, phase, record):
        recover = getattr(self.agent, 'recover_phase_result', None)
        recovered = recover(case,phase,record) if recover else None
        if recovered is None:
            precheck = getattr(self.agent, 'precheck_phase', None)
            if precheck:
                precheck(case,phase,record)
            return None
        result, job = recovered
        self._write_result(lambda: self.registry.save_result(case.case_id,phase,result,
                           thread_id=job.thread_id,worker_job_id=job.job_id))
        return result

    @observed('case.ack_intent')
    def _queue_ack(self, job_ids):
        # Durable intents already committed with the stage; no reread or new
        # write transaction belongs on the business owner's completion path.
        for job_id in job_ids or ():
            self.service._effect_executor.submit(self._ack, job_id)

    def _prepare_result(self, phase, result, job, thread_id):
        from types import SimpleNamespace
        payload = result.model_dump(mode='json') if hasattr(result, 'model_dump') else result
        return [(phase, SimpleNamespace(job_id=job.job_id, thread_id=thread_id), payload, encode(payload), None)]

    def _save_pending_results(self, db, case_id, pending, *, release_fast_resident=False):
        for key, job, payload, encoded, refs in pending or ():
            self.registry.save_result_in_transaction(
                db, case_id, key, payload, encoded, thread_id=job.thread_id,
                worker_job_id=job.job_id, check_job=True,
            )
            if refs is not None:
                db.execute("UPDATE runtime_v2_w3_stages SET input_refs=? WHERE case_id=? AND phase=?", (refs,case_id,key))
            if release_fast_resident and key == TRADE_PHASE + ':B':
                db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w3_resident_release',?,'true')", (job.job_id,))
                db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w3_ack_pending',?,?)", (job.job_id, encode({'case_id': case_id})))

    def _commit_trade(self, case, record, decision, *, consensus=None, pending=None):
        case.w3_trade_decision = decision.model_dump(mode="json")
        trade, override = self._trade_record(case, decision)
        operations = RuntimeEffect(
            case_id=case.case_id,
            effect_type=RuntimeSideEffect.W3_POST_DECISION,
            idempotency_key=f"{case.case_id}:W3:{OPERATIONS_PHASE}",
        )
        # The output transaction never waits for the operations model or delivery network.
        prepared_case = self._prepare_case_payload(case)
        v6_records = self._v6_records(case, decision) if is_pin_watch_contract(case.w3_contract_version) else []
        encoded_records = [(table, value, self.service.repository.content.encode(value.model_dump(mode='json')) if hasattr(self.service.repository,'content') else None) for table,value in v6_records]
        repository = self.service.repository
        atomic_route = hasattr(repository, 'save_w3_case_in_transaction')
        route_case = self._route_case_update(case, record) if atomic_route else None
        route_payload = json.loads(repository.content.encode(route_case.model_dump(mode='json'))) if route_case else None
        def commit():
            with self.journal.transaction() as db:
                assert_write_lease(db)
                self._save_pending_results(db, case.case_id, pending,
                                           release_fast_resident=bool(case.frozen_inputs.get('fast_lane')))
                if consensus is not None:
                    representative, expected = consensus
                    rows = db.execute('SELECT phase,result_json,worker_job_id,thread_id FROM runtime_v2_w3_stages WHERE case_id=?', (case.case_id,)).fetchall()
                    actual = {r['phase']: r for r in rows}
                    for phase in (TRADE_PHASE+':A', TRADE_PHASE+':B'):
                        row = actual.get(phase)
                        if row is None or json.loads(row['result_json']) != expected[phase]['result_json'] or any(row[k] != expected[phase][k] for k in ('thread_id', 'worker_job_id')):
                            raise ValueError('paid consensus branch changed before commit')
                    old = actual[TRADE_PHASE]['result_json']
                    if old is not None and json.loads(old) != case.w3_trade_decision:
                        raise ValueError('saved consensus is immutable')
                    db.execute("UPDATE runtime_v2_w3_stages SET input_refs=?,result_json=?,thread_id=?,worker_job_id=?,status='RESULT_SAVED' WHERE case_id=? AND phase=? AND status!='COMMITTED'",
                               (*representative, case.case_id, TRADE_PHASE))
                outcome = (
                    TradeOutputService(self.journal).record_in_transaction(
                        db, case, trade, disposition_override=override
                    )
                    if trade
                    else "NO_TRADE"
                )
                if outcome == "POLICY_AUTHORIZATION_NOT_ADMITTED":
                    raise W3Error(
                        "policy_authorization_pending", "Retry the saved decision after admission"
                    )
                for table,value,encoded in encoded_records:
                    if hasattr(self.service.repository, 'content'):
                        if table == 'runtime_v2_archives':
                            self.service.repository.save_archive_in_transaction(db, value, encoded)
                        else:
                            self.service.repository.save_daily_record_in_transaction(db,table,value,encoded)
                    else:
                        getattr(self.service.repository, {'runtime_v2_archives':'save_archive','runtime_v2_badcases':'save_badcase','runtime_v2_w3_coverage_gaps':'save_w3_coverage_gap'}[table])(value)
                acknowledgements = (self.registry.commit_stage(db, case.case_id, TRADE_PHASE, outcome, release_others=False) if case.frozen_inputs.get("fast_lane") else self.registry.commit_stage(db, case.case_id, TRADE_PHASE, outcome))
                if case.frozen_inputs.get('w3_trade_mode') == 'dual_consensus':
                    db.execute('UPDATE runtime_v2_w3_threads SET owner_case_id=NULL,lease_until=NULL WHERE owner_case_id=? AND record_id!=?',
                               (case.case_id,record['record_id']))
                self._restore_trade(
                    case,
                    dict(
                        result_json=case.w3_trade_decision,
                        committed_at=self.journal.clock().isoformat(),
                        disposition=outcome,
                    ),
                    persist=False,
                )
                self._save_case_in_transaction(db, case, prepared_case)
                if route_case:
                    route = route_case.model_copy(update={'resolved_route': case.resolved_route,
                                                          'operations_status': case.w3_operations_status})
                    payload = dict(route_payload, resolved_route=case.resolved_route.model_dump(mode='json'),
                                   operations_status=case.w3_operations_status)
                    repository.save_w3_case_in_transaction(db, route, encode(payload))
                if not case.frozen_inputs.get("fast_lane"):
                    self._enqueue_in_transaction(db, operations)
                elif decision.decision in {"LONG", "SHORT"}:
                    from .fast_lane import expired
                    if expired(case, self.journal.clock()):
                        raise TimeoutError("fast_decision_deadline")
                return acknowledgements, outcome
        acknowledgements, outcome = self._write_result(commit)
        if outcome == "READY":
            from doxagent.execution_wake import notify
            notify(self.journal, "delivery")
        from doxagent.w3_timing import identify
        identify(decision_effective_at=datetime.now(UTC).isoformat())
        from doxagent.w3_timing import mark
        mark('phase.business_committed',task_phase=TRADE_PHASE)
        if not hasattr(self.service.repository, "path"):
            self.service.repository.save_case(case)
        if not atomic_route:
            self._sync_route_case(case, record)
        self.service._wake_effects()
        self._queue_ack(acknowledgements)
        if not case.frozen_inputs.get("fast_lane") and getattr(self.agent, "entry_enabled", lambda c: False)(case):
            # This is resource cleanup after the durable decision, not a barrier
            # for consuming it or launching Operations. The prepared deadline
            # already bounds cleanup if the best-effort notification is lost.
            self.service._effect_executor.submit(self._stop_market, case.case_id, case.ticker)

    def _stop_market(self, case_id, ticker):
        try:
            self.agent.stop_market(case_id)
        except Exception as exc:
            self.journal.gap("w3-market-stop", ticker, type(exc).__name__, str(exc))

    def _v6_records(self, case, decision):
        records = []
        if case.running_mode is RunningMode.LIGHTWEIGHT:
            if decision.decision == "NO_TRADE":
                records.append(("runtime_v2_archives", ArchiveRecord(case_id=case.case_id, ticker=case.ticker, source_message_id=case.source.source_message_id, reason=decision.reason)))
            return records
        w1, w2 = case.w1_final, case.w2_final
        if decision.decision == "NO_TRADE":
            records.append(
                (
                    "runtime_v2_archives",
                    ArchiveRecord(
                        case_id=case.case_id,
                        ticker=case.ticker,
                        source_message_id=case.source.source_message_id,
                        reason=decision.reason,
                        result_basis=ArchiveResultBasis(
                            novelty=w1.result,
                            novelty_source="W1",
                            policy_hit=w2.policy_hit,
                            policy_related=w2.policy_related,
                            w3_decision="NO_TRADE",
                        ),
                    ),
                )
            )
        if w1.result.value == "NEW" and not w2.policy_hit:
            records.append(
                (
                    "runtime_v2_w3_coverage_gaps",
                    W3CoverageGapRecord(
                        case_id=case.case_id,
                        w3_case_id="w3:" + case.case_id,
                        ticker=case.ticker,
                        trading_date=case.trading_date,
                        source=case.source,
                        policy_set_version=case.version_pin.policy_set_version,
                        result=dict(
                            result_contract_version=case.w3_contract_version,
                            w1_assessment=w1.model_dump(mode="json"),
                            w2_assessment=w2.model_dump(mode="json"),
                            trade_decision=decision.model_dump(mode="json"),
                        ),
                    ),
                )
            )
        if w1.result.value == "OLD" and w2.policy_hit:
            records.append(
                (
                    "runtime_v2_badcases",
                    BadcaseRecord(
                        case_id=case.case_id,
                        ticker=case.ticker,
                        trading_date=case.trading_date,
                        source=case.source,
                        matched_known_event_ids=w1.reference_ids,
                        hit_policy_ids=w2.policy_ids,
                        event_library_version=case.version_pin.event_library_version,
                        policy_set_version=case.version_pin.policy_set_version,
                        w1_reason=w1.reason,
                        w2_reason=w2.reason,
                    ),
                )
            )
        return records

    def _trade_record(self, case, decision):
        if decision.decision == "NO_TRADE":
            return None, None
        common = dict(
            running_mode=case.running_mode,
            case_id=case.case_id,
            ticker=case.ticker,
            trading_date=case.trading_date,
            source=case.source,
            policy_set_version=case.version_pin.policy_set_version,
            w1_result=case.w1_final,
            w2_result=case.w2_final,
            w3_trade_decision=decision.model_dump(mode="json"),
        )
        if is_unified_contract(case.w3_contract_version) or decision.decision == "EXPERT_TRADE":
            return TradeRecord(
                **common,
                decision_origin=TradeDecisionOrigin.W3,
                w3_case_id="w3:" + case.case_id,
                decision=PolicyDecision(
                    decision.decision
                    if is_unified_contract(case.w3_contract_version)
                    else decision.expert_trade.direction
                ),
            ), None
        selected = decision.policy_trade
        policy = next(
            (
                p
                for p in case.frozen_inputs["projection"]["policies"]
                if p["policy_id"] == selected.policy_id
            ),
            None,
        )
        condition = (
            next(
                (
                    c
                    for c in policy["activation_conditions"]
                    if c["condition_id"] == selected.condition_id
                ),
                None,
            )
            if policy
            else None
        )
        if not condition:
            raise W3Error(
                "selected_condition_invalid", "Selected Condition is outside frozen PolicySet"
            )
        state = next(
            d
            for p in case.frozen_inputs["policy_usage"]
            if p["policy_id"] == selected.policy_id
            for d in p["directions"]
            if d["direction"] == condition["decision"]
        )
        trade = TradeRecord(
            **common,
            decision_origin=TradeDecisionOrigin.POLICY,
            executed_policy_id=selected.policy_id,
            executed_condition_id=selected.condition_id,
            executed_condition_revision=condition["condition_revision"],
            usage_generation=state["usage_generation"],
            matched_condition_ids=[selected.condition_id],
            candidate_policy_ids=case.w2_final.policy_ids,
            decision=PolicyDecision(condition["decision"]),
        )
        override = None
        if self.service.input_snapshot_loader and not policy_consumption.prepare_output_guard(
            case, trade, self.service.input_snapshot_loader(case.ticker)
        ):
            override = "SELECTED_CONDITION_INVALID"
        return trade, override

    @observed("case.operations")
    def operations(self, case):
        pending = None
        trade_stage = self.registry.stage(case.case_id, TRADE_PHASE)
        if not trade_stage or trade_stage["status"] != "COMMITTED":
            raise W3Error("w3_trade_not_committed", "Operations require a committed trade decision")
        fast = bool(case.frozen_inputs.get("fast_lane"))
        sol_record = self.registry.bound(case.case_id, TRADE_PHASE + ":A") if fast else None
        operations_thread = sol_record["thread_id"] if sol_record else trade_stage["thread_id"]
        stage = self.registry.begin_stage(
            case.case_id, OPERATIONS_PHASE, thread_id=operations_thread
        )
        if stage["status"] == "COMMITTED":
            case.w3_operations_result = stage["result_json"]
            case.w3_operations_status = "COMMITTED"
            self.service.repository.save_case(case)
            self._sync_route_case(case, {"thread_id": stage["thread_id"]})
            self.registry.release(case.case_id)
            return
        record = sol_record if fast else (self.registry.bound(case.case_id) or self.registry.owned(case.case_id))
        if not record or record["thread_id"] != operations_thread:
            raise W3Error("w3_case_thread_missing", "Cannot replace the Case thread for operations")
        if stage["result_json"] is None:
            self._recover_result(case, OPERATIONS_PHASE, record)
            stage = self.registry.stage(case.case_id, OPERATIONS_PHASE)
        if stage["result_json"] is None and self.journal.clock() >= datetime.fromisoformat(
            record["expires_at"]
        ):
            raise W3Error("w3_operations_expired", "Operations retry window has expired")
        state = self.journal.get("w3_operations_input", case.case_id)
        if state is None:
            with self.journal.transaction(operation="operations.freeze") as db:
                assert_write_lease(db)
                state = policy_consumption.get_value(db, "w3_operations_input", case.case_id)
                if state is None:
                    state = case.frozen_inputs.get("w3_replay", {}).get(
                        "global_state"
                    ) or global_snapshot(db, case.ticker, self.journal.clock())
                    policy_consumption.put_value(db, "w3_operations_input", case.case_id, state)
        if stage["result_json"] is None:
            self._switch_dispatch_guard(case)
            context = self.agent.prepare_case(case)
            candidate = self.journal.get("candidates", "candidate:" + case.case_id)
            phase_arguments = dict(
                case=case,
                record=record,
                phase=OPERATIONS_PHASE,
                payload=dict(
                    research_path=self.journal.get("w3_case_research", case.case_id) or "",
                    submitted_decision=trade_stage["result_json"],
                    output_disposition=trade_stage["disposition"],
                    candidate_eligibility={
                        "origin_trade_eligible": candidate["origin_trade_eligible"],
                        "trade_disposition": candidate["trade_disposition"],
                    }
                    if candidate
                    else None,
                    watch=state["watch"],
                    pins=state["pins"],
                ),
                context=context,
            )
            try:
                result, job = self.agent.run_phase(**phase_arguments)
            except W3Error as exc:
                reader = getattr(exc, "phase_result", None)
                if reader:
                    from functools import partial
                    exc.effect_continuation = partial(
                        self._resume_result, case.case_id, OPERATIONS_PHASE, record["record_id"], reader
                    )
                raise
            if is_pin_watch_contract(case.w3_contract_version):
                pending = self._prepare_result(OPERATIONS_PHASE, result, job, record['thread_id'])
            else:
                self._write_result(lambda: self.registry.save_result(
                    case.case_id, OPERATIONS_PHASE, result, thread_id=record["thread_id"], worker_job_id=job.job_id))
        else:
            result = contract_models(case.w3_contract_version)[1].model_validate(
                stage["result_json"]
            )
        try:
            return self._commit_operations(case, record, result, trade_stage, state, pending=pending)
        except Exception as exc:
            exc.w3_step = 'COMMIT'
            raise

    def _commit_operations(self, case, record, result, trade_stage, state, *, pending=None):
        if is_pin_watch_contract(case.w3_contract_version):
            return self._commit_pin_watch(case, record, result, state, pending=pending)
        repository = self.service.repository
        atomic = hasattr(repository, 'allocate_provisional_in_transaction')
        provisionals = []
        keys = []
        if getattr(result, 'delta_candidates', []):
            maximum = case.frozen_inputs.get('event_id_watermark')
            if maximum is None:
                maximum = self.service._known_for_case(case).max_event_numeric_id(
                    case.ticker, case.version_pin.event_library_version)
            if maximum is None:
                raise W3Error(
                    "event_library_max_id_unavailable", "Published Event maximum is unavailable"
                )
            for index, candidate in enumerate(result.delta_candidates):
                allocate = repository.prepare_provisional if atomic else repository.allocate_provisional
                prepared = allocate(
                    case_id=case.case_id,
                    originating_node="W3",
                    ticker=case.ticker,
                    trading_date=case.trading_date,
                    source_message_id=case.source.source_message_id,
                    candidate_index=index,
                    candidate=candidate,
                    published_max_event_numeric_id=maximum,
                )
                if atomic:
                    provisionals.append(prepared)
                keys.append(
                    encode(
                        [
                            case.version_pin.event_library_root,
                            "atomic",
                            case.source.source_message_id,
                            index,
                        ]
                    )
                )
        unified = is_unified_contract(case.w3_contract_version)
        hit_ids = (
            (case.w2_final.policy_ids if case.w2_final.policy_hit else [])
            if unified
            else result.policy.policy_ids
        )
        policy_reason = case.w2_final.reason if unified else result.policy.reason
        daily_record = None
        daily_table = None
        if result.novelty.result.value == "NEW" and not hit_ids:
            daily_table = 'runtime_v2_w3_coverage_gaps'
            daily_record = W3CoverageGapRecord(
                    case_id=case.case_id,
                    w3_case_id="w3:" + case.case_id,
                    ticker=case.ticker,
                    trading_date=case.trading_date,
                    source=case.source,
                    policy_set_version=case.version_pin.policy_set_version,
                    result={
                        **result.model_dump(mode="json"),
                        "trade_decision": trade_stage["result_json"],
                        **(
                            dict(
                                w2_assessment=case.w2_final.model_dump(mode="json"),
                                result_contract_version=case.w3_contract_version,
                            )
                            if unified
                            else {}
                        ),
                    },
            )
        if result.novelty.result.value == "OLD" and hit_ids:
            daily_table = 'runtime_v2_badcases'
            daily_record = BadcaseRecord(
                    case_id=case.case_id,
                    ticker=case.ticker,
                    trading_date=case.trading_date,
                    source=case.source,
                    matched_known_event_ids=result.novelty.reference_ids,
                    hit_policy_ids=hit_ids,
                    event_library_version=case.version_pin.event_library_version,
                    policy_set_version=case.version_pin.policy_set_version,
                    w1_reason=result.novelty.reason,
                    w2_reason=policy_reason,
            )
        if daily_record is not None and not atomic:
            save = repository.save_badcase if daily_table == 'runtime_v2_badcases' else repository.save_w3_coverage_gap
            save(daily_record)
        daily_payload = repository.content.encode(daily_record.model_dump(mode='json')) if atomic and daily_record else None
        case.w3_operations_result = result.model_dump(mode="json")
        prepared_case = self._prepare_case_payload(case)
        archive = self._fallback_archive(case, result, trade_stage)
        archive_payload = (
            self.service.repository.content.encode(archive.model_dump(mode="json"))
            if archive and hasattr(self.service.repository, "content")
            else None
        )
        event_subjects = event_matches(
            case.model_dump(mode="json") | {"w3_operations_status": "COMMITTED"}
        )
        route_case = self._route_case_update(case, record, operations_status='COMMITTED') if atomic else None
        route_payload = repository.content.encode(route_case.model_dump(mode='json')) if route_case else None
        def commit():
            with self.journal.transaction() as db:
                assert_write_lease(db)
                for provisional in provisionals:
                    repository.allocate_provisional_in_transaction(db, provisional)
                if daily_record is not None and atomic:
                    repository.save_daily_record_in_transaction(db, daily_table, daily_record, daily_payload)
                if policy_consumption.get_value(db, "w3_operations_applied", case.case_id) is None:
                    watch = apply_v4_actions(
                        db, case=case, result=result, frozen=state, now=self.journal.clock()
                    )
                    pins = apply_pin_actions(
                        db,
                        case=case,
                        actions=result.pin_actions,
                        frozen=state["pins"],
                        now=self.journal.clock(),
                    )
                    policy_consumption.put_value(
                        db,
                        "w3_operations_applied",
                        case.case_id,
                        dict(
                            ticker=case.ticker,
                            case_id=case.case_id,
                            watch=watch,
                            pins=pins,
                            validation_issues=policy_consumption.get_value(
                                db, "w3_action_parse_issues", case.case_id
                            )
                            or [],
                        ),
                    )
                if archive is not None and hasattr(self.service.repository, "path"):
                    self.service.repository.save_archive_in_transaction(db, archive, archive_payload)
                acknowledgements = self.registry.commit_stage(db, case.case_id, OPERATIONS_PHASE)
                case.w3_operations_status = "COMMITTED"
                case.w3_operations_error = None
                self._save_case_in_transaction(db, case, prepared_case)
                if atomic:
                    if route_case:
                        repository.save_w3_case_in_transaction(db, route_case, route_payload)
                    db.execute('UPDATE runtime_v2_w3_threads SET owner_case_id=NULL,lease_until=NULL WHERE owner_case_id=?',
                               (case.case_id,))
                return acknowledgements
        acknowledgements = self._write_result(commit)
        from doxagent.w3_timing import mark
        mark('phase.business_committed',task_phase=OPERATIONS_PHASE)
        if archive is not None and not hasattr(self.service.repository, "path"):
            self.service.repository.save_archive(archive)
        case.w3_operations_status = "COMMITTED"
        case.w3_operations_error = None
        if not hasattr(self.service.repository, 'path'):
            self.service.repository.save_case(case)
        if not atomic:
            self._sync_route_case(case, record)
            self.registry.release(case.case_id)

        self._queue_ack(acknowledgements)

    def _commit_pin_watch(self, case, record, result, state, *, pending=None):
        from .w3_contracts import has_legacy_pin_watch_schema

        repo = self.service.repository
        atomic = hasattr(repo, "allocate_provisional_in_transaction")
        provisionals = []
        # Preserve already successful pre-upgrade W1R3 compilation (including
        # an empty result); fresh W3 Cases never dispatch that sibling effect.
        if (result.delta_candidates and not has_legacy_pin_watch_schema(case)
                and not self.service._w1_compilation_recorded(case)):
            maximum = case.frozen_inputs.get('event_id_watermark')
            if maximum is None:
                maximum = self.service._known_for_case(case).max_event_numeric_id(
                    case.ticker, case.version_pin.event_library_version)
            if maximum is None:
                raise W3Error("event_library_max_id_unavailable", "Published Event maximum is unavailable")
            for index, candidate in enumerate(result.delta_candidates):
                allocate = repo.prepare_provisional if atomic else repo.allocate_provisional
                prepared_fact = allocate(
                    case_id=case.case_id, originating_node="W3", ticker=case.ticker,
                    trading_date=case.trading_date, source_message_id=case.source.source_message_id,
                    candidate_index=index, candidate=candidate,
                    published_max_event_numeric_id=maximum,
                )
                if atomic:
                    provisionals.append(prepared_fact)
        case.w3_operations_result = result.model_dump(mode="json")
        case.w3_operations_status = "COMMITTED"
        case.w3_operations_error = None
        prepared = self._prepare_case_payload(case)
        route = self._route_case_update(case, record, operations_status="COMMITTED")
        route_payload = (
            repo.content.encode(route.model_dump(mode="json"))
            if route and hasattr(repo, "content")
            else None
        )

        pin_message = message_content(case.source) if result.pin_actions else None
        from doxagent.w3_timing import span

        def commit():
            with self.journal.transaction() as db:
                with span('operations.sql.fence'):
                    assert_write_lease(db)
                with span('operations.sql.stage_result'):
                    self._save_pending_results(db, case.case_id, pending)
                with span('operations.sql.idempotency'):
                    applied = policy_consumption.get_value(db, 'w3_operations_applied', case.case_id)
                if applied is None:
                    with span('operations.sql.provisionals', count=len(provisionals)):
                        for provisional in provisionals:
                            repo.allocate_provisional_in_transaction(db, provisional)
                    with span('operations.sql.watch', count=len(result.watch_actions)):
                        if case.running_mode is RunningMode.LIGHTWEIGHT:
                            watch = [dict(policy_id=a.policy_id, action=a.action,
                                          status="IGNORED_LIGHTWEIGHT") for a in result.watch_actions]
                        else:
                            watch = apply_v4_actions(
                                db, case=case, result=result, frozen=state, now=self.journal.clock()
                            )
                    with span('operations.sql.pin', count=len(result.pin_actions)):
                        pins = apply_pin_actions(
                            db,
                            case=case,
                            actions=result.pin_actions,
                            prepared_message=pin_message,
                            frozen=state["pins"],
                            now=self.journal.clock(),
                        )
                    policy_consumption.put_value(
                        db,
                        "w3_operations_applied",
                        case.case_id,
                        dict(
                            ticker=case.ticker,
                            case_id=case.case_id,
                            watch=watch,
                            pins=pins,
                            validation_issues=policy_consumption.get_value(
                                db, "w3_action_parse_issues", case.case_id
                            )
                            or [],
                        ),
                    )
                with span('operations.sql.business'):
                    acknowledgements = self.registry.commit_stage(db, case.case_id, OPERATIONS_PHASE)
                    self._save_case_in_transaction(db, case, prepared)
                    if route and hasattr(repo, "save_w3_case_in_transaction"):
                        repo.save_w3_case_in_transaction(db, route, route_payload)
                    db.execute(
                        "UPDATE runtime_v2_w3_threads SET owner_case_id=NULL,lease_until=NULL WHERE owner_case_id=?",
                        (case.case_id,),
                    )
                return acknowledgements

        acknowledgements = self._write_result(commit)
        from doxagent.w3_timing import mark

        mark("phase.business_committed", task_phase=OPERATIONS_PHASE)
        if not hasattr(repo, "path"):
            repo.save_case(case)
            self._sync_route_case(case, record)
        self._queue_ack(acknowledgements)

    def _fallback_archive(self, case, result, trade_stage):
        if not is_unified_contract(case.w3_contract_version):
            return None
        if (
            trade_stage["result_json"]["decision"] != "NO_TRADE"
            or result.novelty.result.value != "OLD"
            or case.w2_final.policy_hit
        ):
            return None
        with self.journal.transaction(write=False) as db:
            for namespace, key in (
                ("trade_intents", "trade:" + case.case_id),
                ("analysis_trade_decisions", "trade:" + case.case_id),
                ("candidates", "candidate:" + case.case_id),
            ):
                if policy_consumption.get_value(db, namespace, key) is not None:
                    return None
            if hasattr(self.service.repository, "path"):
                for table in (
                    "runtime_v2_archives",
                    "runtime_v2_badcases",
                    "runtime_v2_trade_records",
                    "runtime_v2_w3_coverage_gaps",
                ):
                    if db.execute(
                        "SELECT 1 FROM " + table + " WHERE case_id=?", (case.case_id,)
                    ).fetchone():
                        return None
                if db.execute(
                    "SELECT 1 FROM runtime_v2_candidates WHERE source_message_id=? LIMIT 1",
                    (case.source.source_message_id,),
                ).fetchone():
                    return None
        return ArchiveRecord(
            case_id=case.case_id,
            ticker=case.ticker,
            source_message_id=case.source.source_message_id,
            reason=trade_stage["result_json"]["reason"] + "\n" + result.novelty.reason,
            result_basis=ArchiveResultBasis(
                novelty=result.novelty.result,
                novelty_source="W3_OPERATIONS",
                policy_hit=case.w2_final.policy_hit,
                policy_related=case.w2_final.policy_related,
                w3_decision="NO_TRADE",
            ),
        )

    def _route_case_update(self, case, record, **updates):
        from .schema import W3CaseStatus, W3ThreadKind

        route_case = self.service.repository.get_w3_case(case.case_id)
        if route_case:
            return route_case.model_copy(
                    update=dict(
                        status=W3CaseStatus.RESOLVED,
                        thread_id=record["thread_id"],
                        thread_kind=W3ThreadKind.CASE,
                        trade_decision=case.w3_trade_decision,
                        operations_result=case.w3_operations_result,
                        operations_status=case.w3_operations_status,
                        resolved_route=case.resolved_route,
                    ) | updates
            )

    @observed('case.route_projection')
    def _sync_route_case(self, case, record):
        route_case = self._route_case_update(case, record)
        if route_case:
            self.service.repository.save_w3_case(route_case)

    def _restore_trade(self, case, stage, *, persist=True):
        case.w3_trade_decision = stage["result_json"]
        case.decision_completed_at = datetime.fromisoformat(stage["committed_at"])
        case.error_code = None
        case.error_message = None
        case.w3_operations_status = case.w3_operations_status or "PENDING"
        trading = stage["result_json"]["decision"] != "NO_TRADE"
        case.resolved_route = RuntimeRouteDecision(
            primary_route=RuntimePrimaryRoute.TRADE if trading else RuntimePrimaryRoute.ARCHIVE,
            side_effects=[],
            reason=f"w3_decision={stage['result_json']['decision']};output={stage['disposition']}",
        )
        if persist:
            self.service.repository.save_case(case)

    def _prepare_case_payload(self, case):
        if hasattr(self.service.repository, "content"):
            # These are the only large result fields changed by the two commits.
            # Frozen research/source/W1/W2 already have durable Native references.
            prepared = json.loads(self.service.repository.content.encode(case.model_dump(
                mode="json", include={"w3_trade_decision", "w3_operations_result", "w3_consensus"}
            )))
            return prepared
        return None

    def _save_case_in_transaction(self, db, case, prepared=None):
        if hasattr(self.service.repository, "path"):
            # The explicit recovery helper still persists its whole modified Case,
            # including execution state. Normal phase commits patch their fields
            # onto the current row, retaining immutable Native refs and concurrent
            # completion fields instead of encoding the frozen context again.
            payload = (dict(prepared) if prepared is not None else json.loads(
                self.service.repository.content.encode(case.model_dump(mode="json"))))
            payload.update(
                case.model_dump(
                    mode="json",
                    include={
                        "status",
                        "technical_status",
                        "resolved_route",
                        "decision_completed_at",
                        "error_code",
                        "error_message",
                        "w3_operations_status",
                        "w3_operations_error",
                        "updated_at",
                    },
                )
            )
            if prepared is None:
                expression = "?"
                parameters = [encode(payload)]
            else:
                expression = "json_set(payload_json," + ",".join("?,json(?)" for _ in payload) + ")"
                parameters = [part for key, value in payload.items() for part in ("$." + key, encode(value))]
            db.execute(
                "UPDATE runtime_v2_cases SET payload_json=" + expression + ",status=?,technical_status=?,"
                "updated_at=? WHERE case_id=?",
                (*parameters,
                    case.status.value,
                    case.technical_status.value,
                    self.journal.clock().isoformat(),
                    case.case_id,
                ),
            )

    def _enqueue_in_transaction(self, db, effect):
        if hasattr(self.service.repository, "path"):
            db.execute(
                "INSERT OR IGNORE INTO runtime_v2_effects(effect_id,case_id,effect_type,"
                "idempotency_key,status,attempt_count,available_at,payload_json,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    effect.effect_id,
                    effect.case_id,
                    effect.effect_type.value,
                    effect.idempotency_key,
                    effect.status.value,
                    0,
                    effect.available_at.isoformat(),
                    effect.model_dump_json(),
                    effect.updated_at.isoformat(),
                ),
            )
        else:
            self.service.repository.enqueue_effect(effect)

    def _ack(self, job_id):
        # An ACK failure is recoverable housekeeping, never a reason to repeat a valid decision.
        try:
            release_requested = bool(self.journal.get("w3_resident_release", job_id)) and hasattr(self.agent, "release_completed_job")
            if release_requested:
                self.agent.release_completed_job(job_id)
            else:
                self.agent.acknowledge_job(job_id)
            # Exact keys only. Decode/compact outside the global writer, including NativeContent.
            with self.journal.transaction(write=False, expand=False) as db:
                invocation_row = db.execute(
                    "SELECT payload FROM runtime_values WHERE namespace='worker_invocations' AND key=?",
                    (job_id,),
                ).fetchone()
            invocation = (
                json.loads(self.journal.content.text(invocation_row[0])) if invocation_row else None
            )
            receipt_key = invocation.get("receipt_key") if invocation else None
            if not receipt_key and invocation and invocation.get("case_id"):
                # Existing W3 case receipts have a deterministic identity; no history scan.
                case_id = invocation["case_id"]
                phase = invocation.get("task_phase")
                receipt_key = (
                    f"runtime-worker:{case_id}:{invocation['run_id']}:{invocation['node']}:"
                    f"{phase or 'case'}" + (f":{case_id}" if phase is not None else "")
                )
            keys = []
            if receipt_key:
                keys.append(("worker_receipts", receipt_key))
            with self.journal.transaction(write=False, expand=False) as db:
                rows = [
                    (ns, key, row[0])
                    for ns, key in keys
                    if (
                        row := db.execute(
                            "SELECT payload FROM runtime_values WHERE namespace=? AND key=?",
                            (ns, key),
                        ).fetchone()
                    )
                ]
            if invocation_row:
                rows.insert(0, ("worker_invocations", job_id, invocation_row[0]))
            updates = []
            receipt_matches = False
            for ns, key, raw in rows:
                small = (
                    invocation
                    if ns == "worker_invocations"
                    else json.loads(self.journal.content.text(raw))
                )
                job = small["job"] if ns == "worker_invocations" else small
                if job.get("job_id") != job_id:
                    continue  # A newer generation owns this receipt and request.
                job["final_response"] = None
                if job.get("telemetry"):
                    job["telemetry"]["events"] = []
                updates.append((self.journal.content.encode(small), ns, key, raw))
                receipt_matches |= ns == "worker_receipts"
            with self.journal.transaction(expand=False, operation="w3.ack.commit") as db:
                for payload, ns, key, raw in updates:
                    changed = db.execute(
                        "UPDATE runtime_values SET payload=? WHERE namespace=? AND key=? AND payload=?",
                        (payload, ns, key, raw),
                    ).rowcount
                    if not changed:
                        raise RuntimeError("Worker receipt changed during ACK; retry housekeeping")
                if receipt_matches:
                    db.execute(
                        "DELETE FROM runtime_values WHERE namespace='worker_requests' AND key=?",
                        (receipt_key,),
                    )
                outstanding_release = db.execute(
                    "SELECT 1 FROM runtime_values WHERE namespace='w3_resident_release' AND key=?",
                    (job_id,),
                ).fetchone()
                if release_requested or not outstanding_release:
                    db.execute("DELETE FROM runtime_values WHERE namespace='w3_ack_pending' AND key=?", (job_id,))
                if release_requested:
                    db.execute("DELETE FROM runtime_values WHERE namespace='w3_resident_release' AND key=?", (job_id,))
        except Exception as exc:
            self.journal.set("w3_ack_pending", job_id, str(exc)[:500])

    def _maintain_legacy(self, now):
        """Bound the input scan first; registered threads never read Worker receipts."""
        from datetime import timedelta

        with self.journal.transaction(write=False) as db:
            markers = {
                r[0]: json.loads(r[1])
                for r in db.execute(
                    "SELECT key,payload FROM runtime_values WHERE namespace='w3_housekeeping'"
                )
            }
            cursor = markers.get("legacy_case_cursor", "")
            receipt_cursor = markers.get("legacy_receipt_cursor", {})
            failed = markers.get("legacy_cycle_failed", False)
            batch = [
                dict(r)
                for r in db.execute(
                    "WITH batch AS MATERIALIZED (SELECT case_id,ticker,"
                    "json_extract(payload_json,'$.thread_id') AS thread_id "
                    "FROM runtime_v2_w3_cases WHERE case_id>? ORDER BY case_id LIMIT 64) "
                    "SELECT b.*,EXISTS(SELECT 1 FROM runtime_v2_w3_threads t "
                    "WHERE t.thread_id=b.thread_id) AS registered FROM batch b ORDER BY case_id",
                    (cursor,),
                )
            ]
        report = dict(scanned=len(batch), lookups=0, attempts=0, more=len(batch) == 64)
        seen = set()
        for case in batch:
            thread_id = case["thread_id"]
            if not thread_id or case["registered"] or thread_id in seen:
                cursor, receipt_cursor = case["case_id"], {}
                continue
            if report["attempts"] == 20:
                report["more"] = True
                break
            resume = receipt_cursor if receipt_cursor.get("case_id") == case["case_id"] else {}
            with self.journal.transaction(write=False) as db:
                preferred = [
                    r[0]
                    for r in db.execute(
                        "SELECT worker_job_id FROM runtime_v2_w3_stages "
                        "WHERE case_id=? AND worker_job_id IS NOT NULL",
                        (case["case_id"],),
                    )
                ]
                receipts = [
                    dict(r)
                    for r in db.execute(
                        "SELECT key,json_extract(payload,'$.job.job_id') AS job_id,"
                        "json_extract(payload,'$.run_id') AS workspace,"
                        "CASE WHEN key IN (SELECT value FROM json_each(?)) "
                        "THEN 0 ELSE 1 END AS priority "
                        "FROM runtime_values WHERE namespace='worker_invocations' "
                        "AND json_extract(payload,'$.node')='persistent_runtime_w3' "
                        "AND json_extract(payload,'$.job.thread_id')=? "
                        "AND (priority>? OR (priority=? AND key>?)) "
                        "ORDER BY priority,key LIMIT ?",
                        (
                            json.dumps(preferred),
                            thread_id,
                            resume.get("priority", -1),
                            resume.get("priority", -1),
                            resume.get("key", ""),
                            21 - report["attempts"],
                        ),
                    )
                ]
            report["lookups"] += 1
            registered = False
            consumed = 0
            for receipt in receipts:
                if report["attempts"] == 20:
                    break
                report["attempts"] += 1
                consumed += 1
                receipt_cursor = dict(
                    case_id=case["case_id"], priority=receipt["priority"], key=receipt["key"]
                )
                try:
                    self.agent.register_legacy_thread(receipt["job_id"])
                    with self.journal.transaction() as db:
                        db.execute(
                            "INSERT OR IGNORE INTO runtime_v2_w3_threads"
                            "(record_id,thread_id,ticker,kind,compatibility_key,workspace,status,"
                            "last_received_at,expires_at) "
                            "VALUES(?,?,?,'LEGACY_CASE','legacy',?,'ACTIVE',?,?)",
                            (
                                digest(["legacy", thread_id]),
                                thread_id,
                                case["ticker"],
                                receipt["workspace"],
                                now.isoformat(),
                                (now + timedelta(hours=48)).isoformat(),
                            ),
                        )
                        db.execute(
                            "DELETE FROM runtime_values WHERE "
                            "namespace='w3_legacy_registration_errors' AND key=?",
                            (thread_id,),
                        )
                    registered = True
                    seen.add(thread_id)
                    break
                except Exception as exc:
                    failed = True
                    self.journal.set("w3_legacy_registration_errors", thread_id, str(exc)[:500])
            if not registered and consumed < len(receipts):
                report["more"] = True
                break  # Retain this Case and its last receipt coordinate.
            if not registered:
                failed = True  # Missing proof is revisited, never fabricated.
            seen.add(thread_id)
            cursor, receipt_cursor = case["case_id"], {}
        progress = dict(legacy_case_cursor=cursor if report["more"] else "",
                        legacy_receipt_cursor=receipt_cursor if report["more"] else {},
                        legacy_cycle_failed=failed if report["more"] else False)
        if not report["more"]:
            report["next_at"] = progress["legacy_next_at"] = (
                now + timedelta(hours=1 if failed else 24)).isoformat()
        with self.journal.transaction() as db:
            for key, value in progress.items():
                if value != markers.get(key):
                    policy_consumption.put_value(db, "w3_housekeeping", key, value)
        report["failed"] = failed
        return report

    def maintain(self):
        """Daily bounded housekeeping; SDK errors leave durable retryable records."""
        now = self.journal.clock()
        with self.journal.transaction(write=False) as db:
            markers = {
                r[0]: json.loads(r[1])
                for r in db.execute(
                    "SELECT key,payload FROM runtime_values WHERE namespace='w3_housekeeping'"
                )
            }
        marker = markers.get("next_at")
        if marker and marker > now.isoformat():
            return
        from datetime import timedelta

        started = time.monotonic()
        cpu_started = time.thread_time()
        legacy_next = markers.get("legacy_next_at", "")
        thread_next = markers.get("thread_next_at", "")
        thread_failed = markers.get("thread_failed", markers.get("cycle_failed", False))
        failed = markers.get("cycle_failed", False)
        cursor = markers.get("cursor", "")
        skip_thread = markers.get("thread_phase_done") or (not cursor and thread_next > now.isoformat())
        skip_legacy = markers.get("legacy_phase_done") or legacy_next > now.isoformat()
        try:
            legacy = (
                dict(scanned=0, lookups=0, attempts=0, more=False, failed=False)
                if skip_legacy
                else self._maintain_legacy(now)
            )
            legacy_next = legacy.get("next_at", legacy_next)
            failed |= legacy["failed"]
        except Exception as exc:
            failed = True
            legacy_next = (now + timedelta(hours=1)).isoformat()
            legacy = dict(scanned=0, lookups=0, attempts=0, more=False)
            self.journal.set("w3_legacy_registration_errors", "scan", str(exc)[:500])
        with self.journal.transaction(write=False) as db:
            rows = (
                []
                if skip_thread
                else [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM runtime_v2_w3_threads WHERE kind IN ('CASE','LEGACY_CASE') "
                        "AND status IN ('ACTIVE','DELETING') "
                        "AND (expires_at<=? OR owner_case_id IS NOT NULL) "
                        "AND record_id>? ORDER BY record_id LIMIT 20",
                        (now.isoformat(), cursor),
                    )
                ]
            )
            acknowledgements = [
                r[0]
                for r in db.execute(
                    "SELECT key FROM runtime_values WHERE namespace='w3_ack_pending' LIMIT 20"
                )
            ]
        for job_id in acknowledgements:
            self._ack(job_id)
        with self.journal.transaction(write=False, expand=False) as db:
            releases = db.execute("SELECT key,payload FROM runtime_values WHERE namespace='w3_release_pending' LIMIT 20").fetchall()
        for case_id, raw in releases:
            self._release_unused(case_id, json.loads(raw))
        for record in rows:
            stage = "status"
            try:
                if not record["thread_id"]:
                    continue
                state = self.agent.thread_status(record["thread_id"])
                if state["active"]:
                    continue
                owner = record["owner_case_id"]
                expired = record["expires_at"] <= now.isoformat()
                if owner:
                    effects = self.service.repository.list_effects(case_id=owner)
                    if not expired and any(
                        e.status.value in {"PENDING", "PENDING_RETRY", "RUNNING"} for e in effects
                    ):
                        continue
                    if expired:
                        # A pending retry must terminate on its original thread, never fork anew.
                        case = self.service.repository.get_case(owner)
                        if case and case.w3_operations_status != "COMMITTED":
                            case.w3_operations_status = "FAILED"
                            case.w3_operations_error = "w3_operations_expired"
                            self.service.repository.save_case(case)
                    stage = "release"
                    self.registry.release(owner)
                if expired:
                    stage = "delete"
                    if record["status"] == "DELETING" and not owner:
                        # This record was already claimed by a prior maintenance pass.
                        changed = True
                    else:
                        with self.journal.transaction() as db:
                            changed = db.execute(
                                "UPDATE runtime_v2_w3_threads SET status='DELETING' "
                                "WHERE record_id=? AND owner_case_id IS NULL AND expires_at<=?",
                                (record["record_id"], now.isoformat()),
                            ).rowcount
                    if not changed:
                        continue
                    self.agent.delete_thread(record["thread_id"])
                    with self.journal.transaction() as db:
                        db.execute(
                            "UPDATE runtime_v2_w3_threads SET status='DELETED',error=NULL "
                            "WHERE record_id=? AND owner_case_id IS NULL",
                            (record["record_id"],),
                        )
                        db.execute(
                            "DELETE FROM runtime_v2_w3_thread_links WHERE record_id=?",
                            (record["record_id"],),
                        )
            except Exception as exc:
                if not thread_failed:
                    logging.getLogger(__name__).warning(
                        "w3_housekeeping failure stage=%s record=%s status=%s class=%s http=%s",
                        stage, record["record_id"][:16], record["status"], type(exc).__name__,
                        getattr(getattr(exc, "response", None), "status_code", None))
                thread_failed = failed = True
                message = str(exc)[:1000]
                if record.get("error") != message:
                    with self.journal.transaction() as db:
                        db.execute(
                            "UPDATE runtime_v2_w3_threads SET error=? WHERE record_id=? AND thread_id=? "
                            "AND status!='DELETED'",
                            (message, record["record_id"], record["thread_id"]),
                        )
        thread_done = bool(markers.get("thread_phase_done")) or len(rows) < 20
        legacy_done = not legacy["more"]
        with self.journal.transaction(write=False, expand=False) as db:
            pending_release = db.execute("SELECT 1 FROM runtime_values WHERE namespace='w3_release_pending' LIMIT 1").fetchone()
        more = not thread_done or not legacy_done or len(acknowledgements) == 20 or bool(pending_release)
        if not more and thread_next <= now.isoformat():
            thread_next = (now + timedelta(hours=1 if thread_failed else 24)).isoformat()
        next_at = ((now + timedelta(seconds=5)).isoformat() if more else
                   min(legacy_next or thread_next, thread_next))
        progress = dict(cursor=rows[-1]["record_id"] if len(rows) == 20 else "",
                        legacy_phase_done=legacy_done and more,
                        thread_phase_done=thread_done and more,
                        cycle_failed=failed and more, thread_failed=thread_failed and more,
                        thread_next_at=thread_next, next_at=next_at)
        if legacy_next and not legacy.get("next_at"):
            progress["legacy_next_at"] = legacy_next
        with self.journal.transaction() as db:
            for key, value in progress.items():
                if value != markers.get(key):
                    policy_consumption.put_value(db, "w3_housekeeping", key, value)
        logging.getLogger(__name__).info(
            "w3_housekeeping scanned=%s lookups=%s registration_attempts=%s more=%s "
            "failed=%s elapsed_ms=%.1f cpu_ms=%.1f",
            legacy["scanned"],
            legacy["lookups"],
            legacy["attempts"],
            more,
            failed,
            (time.monotonic() - started) * 1000,
            (time.thread_time() - cpu_started) * 1000,
        )

    def _release_unused(self, case_id, record_id):
        try:
            if self.agent.release_unused_case(case_id, record_id).get("released"):
                with self.journal.transaction() as db:
                    db.execute("DELETE FROM runtime_values WHERE namespace='w3_release_pending' AND key=?", (case_id,))
        except Exception as exc:
            from .journal import LeaseLost, RuntimeStopping
            if isinstance(exc, (LeaseLost, RuntimeStopping)):
                raise
            logging.getLogger(__name__).warning("Unused W3 release pending: %s", type(exc).__name__)

    def record_failure(self, case_id, phase, exc, *, retryable):
        case = self.service.repository.get_case(case_id)
        code = getattr(exc, "code", type(exc).__name__)
        step = getattr(exc, "w3_step", None) or "DISPATCH"
        message = f"{phase}/{step}: {str(exc) or type(exc).__name__}"[:1000]
        with self.journal.transaction() as db:
            db.execute(
                "UPDATE runtime_v2_w3_stages SET status=CASE "
                "WHEN ?=0 THEN 'FAILED' WHEN result_json IS NULL THEN 'PENDING' "
                "ELSE 'RESULT_SAVED' END,error=? WHERE case_id=? AND phase=?",
                (int(retryable), message, case_id, phase),
            )
        if case:
            case.updated_at = self.journal.clock()
        if case and phase == TRADE_PHASE:
            case.error_code, case.error_message = code, message
            case.frozen_inputs["w3_execution_state"] = dict(
                status="FAILED_RETRYABLE" if retryable else "FAILED",
                phase=phase,
                step=step,
                operation=(self.registry.stage(case_id, phase) or {}).get("input_refs"),
            )
            self.service.repository.save_case(case)
            self.service._project_terminal(case)
        if phase == OPERATIONS_PHASE and case:
            case.w3_operations_status = "PENDING_RETRY" if retryable else "FAILED"
            case.w3_operations_error = message
            self.service.repository.save_case(case)
            self.service._project_terminal(case)
            owned = self.registry.owned(case_id)
            if owned:
                self._sync_route_case(case, owned)
        if not retryable:
            if phase == TRADE_PHASE and hasattr(self.agent, "release_unused_case"):
                stage = self.registry.stage(case_id, phase) or {}
                record_id = (stage.get("input_refs") or {}).get("record_id")
                if record_id:
                    self.journal.set("w3_release_pending", case_id, record_id)
                    self.journal.set("w3_housekeeping", "next_at", self.journal.clock().isoformat())
                    self._release_unused(case_id, record_id)
            if phase == TRADE_PHASE and hasattr(self.agent, "stop_market"):
                try:
                    self.agent.stop_market(case_id)
                except Exception as stop_error:
                    self.journal.gap(
                        "w3-market-stop",
                        case.ticker if case else "",
                        type(stop_error).__name__,
                        str(stop_error),
                    )
            owned = self.registry.owned(case_id)
            if owned:
                try:
                    active = bool(
                        owned["thread_id"]
                        and self.agent.thread_status(owned["thread_id"])["active"]
                    )
                except Exception:
                    active = True
                if not active:
                    self.registry.release(case_id)
