"""One immutable closed-cycle selection per ticker with nonblocking old-bundle fallback."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from doxagent.codex_runtime.client import HttpCodexWorkerClient
from doxagent.codex_runtime.schema import (
    CODEX_PERSISTENT_RUNTIME_W3_WORKFLOW_VERSION,
    CodexPersistentRuntimeAgentRole,
    CodexPersistentRuntimeNode,
    ResearchLane,
)
from doxagent.codex_worker.schema import WorkerRunRequest
from doxagent.semantic_clock import semantic_day

from .journal import RuntimeJournal, digest, encode
from doxagent.running_mode import RunningMode
from .schema import RuntimeVersionPin, TradeRecord, strict_json_schema
from .trade_output import TradeOutputService
from .worker_receipts import ReceiptWorker
from .selection_clock import SelectionDeferred, deadline as selection_deadline, expired as selection_expired


class SelectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection_id: str
    candidate_id: str | None
    reason: str


class WeekendSelection:
    def __init__(
        self, settings: Any, runtime: Any, journal: RuntimeJournal, *, judge: Any = None
    ) -> None:
        self.settings, self.runtime, self.journal, self.judge = settings, runtime, journal, judge

    def _realtime_outputs(self,ticker,day):
        import json
        with self.journal.transaction(write=False) as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM runtime_values INDEXED BY runtime_values_output_cohort "
                "WHERE namespace='trade_intents' AND json_extract(payload,'$.ticker')=? "
                "AND COALESCE(json_extract(payload,'$.market_trade_date'),json_extract(payload,'$.release_semantic_day'))=? ORDER BY key",(ticker,day))]

    async def __call__(self, task: dict[str, Any]) -> dict[str, Any]:
        snapshot = self.journal.get("selection_snapshot", task["id"])
        if snapshot is None:
            raise ValueError("selection snapshot not frozen")
        candidates = [
            self.journal.get("candidates", identity) for identity in snapshot["candidate_ids"]
        ]
        candidates = [
            item for item in candidates if item and item.get("origin_trade_eligible", True)
        ]
        released = self.journal.get("trade_intents", f"trade:{task['id']}")
        if released and released["status"] in {"READY", "OUTPUT_RECORDED", "UNKNOWN"}:
            prior = task["receipt"].get("selection_result")
            if prior and prior.get("candidate_id"):
                candidate = self.journal.get("candidates", prior["candidate_id"])
                candidate["status"] = "RELEASED"
                self.journal.set("candidates", prior["candidate_id"], candidate)
                return dict(prior)
        if candidates and self.runtime.input_snapshot_loader:
            loader=self.runtime.input_snapshot_loader
            current = getattr(loader,"public_pin",loader)(task["ticker"])
            if current and any(c.get("trade", {}).get("running_mode", "FULL") != current.running_mode for c in candidates):
                raise ValueError("selection running mode changed")
        day = date.fromisoformat(task["inputs"]["day"])
        expired = (selection_expired(task, self.journal.clock()) if selection_deadline(task)
                   else semantic_day(self.journal.clock()) != day)
        result = task["receipt"].get("selection_result")
        if not result and (expired or not candidates):
            result = SelectionResult(
                selection_id=task["id"], candidate_id=None, reason="EXPIRED" if expired else "EMPTY"
            ).model_dump()
        if result is None:
            payload = task["receipt"].get("judgment_inputs")
            if payload is None:
                loader = self.runtime.input_snapshot_loader
                active = None
                if snapshot.get('active'):
                    from doxagent.event_library.provider import KnownEventIndexSnapshot
                    from .providers import RuntimeInputSnapshot
                    from doxagent.workflows.codex_document3.consumer_contracts import parse_runtime_projection
                    data = dict(snapshot['active'])
                    data['index'] = KnownEventIndexSnapshot.model_validate(data['index'])
                    data['projection'] = parse_runtime_projection(data['projection']) if data.get('projection') else None
                    active = RuntimeInputSnapshot(**data)
                else:
                    active = loader(task["ticker"])
                if active is None or active.index is None or (active.running_mode is RunningMode.FULL and active.projection is None):
                    raise ValueError("no usable bundle for final selection")
                case = self.runtime.repository.get_case(candidates[0]["case_id"])
                current_case = case.model_copy(
                    update={
                        "version_pin": RuntimeVersionPin(
                            running_mode=active.running_mode,
                            activation_revision_id=active.activation_revision_id,
                            document1_run_id=active.document1_run_id,
                            document2_run_id=active.document2_run_id,
                            event_library_root=active.event_library_root,
                            event_library_version=active.index.version,
                            policy_set_version=active.projection.policy_set_version if active.projection else None,
                            runtime_projection_version=active.projection.policy_set_version if active.projection else None,
                            provisional_snapshot_version=0,
                        )
                    }
                )
                if self.judge:
                    context = {"projection": active.projection.model_dump(mode="json") if active.projection else None}
                else:
                    prepared = await self.runtime._w3_agent._context.load(current_case)
                    context = {
                        "document1": prepared.document1,
                        "document2": prepared.document2.model_dump(mode="json") if prepared.document2 else None,
                        "policy_set": prepared.policy_set.model_dump(mode="json") if prepared.policy_set else None,
                        "reference_view": prepared.reference_view,
                    }
                sweep_id = task['inputs'].get('sweep_id')
                maintenance = self.journal.get_task(f"maintain:{sweep_id}") if sweep_id else None
                payload = {
                    "selection_id": task["id"],
                    "candidates": [{**c, "trade": {k: v for k, v in c["trade"].items() if k != "running_mode"}} for c in candidates],
                    "context": context,
                    "active_revision": active.activation_revision_id,
                    "projection": active.projection.model_dump(mode="json") if active.projection else None,
                    "fallback": not maintenance or maintenance["status"] != "SUCCEEDED",
                    "realtime_outputs": [
                        {**item, "trade": {k: v for k, v in item["trade"].items() if k != "running_mode"}}
                        for item in (snapshot['realtime_outputs'] if 'realtime_outputs' in snapshot
                                     else self._realtime_outputs(task['ticker'],day.isoformat()))
                        if item["ticker"] == task["ticker"]
                        and item.get('market_trade_date', item["release_semantic_day"]) == day.isoformat()
                        and item["status"]
                        not in {
                            "EXPIRED_SEMANTIC_DAY",
                            "RUNTIME_DELAY_EXCEEDED",
                            "BANNED_TRADE_DAY",
                            "EXECUTION_CONFIGURATION_NOT_APPLIED",
                            "DUPLICATE_POLICY",
                            "DUPLICATE_REALTIME_OUTPUT",
                            "DUPLICATE_EVENT_TRADE",
                            "SELECTED_CONDITION_INVALID",
                            "POLICY_MIGRATION_UNRESOLVED",
                        }
                    ],
                }
                if active.running_mode is RunningMode.LIGHTWEIGHT:
                    payload.pop("projection", None)
                    payload["context"] = {"document1": prepared.document1,
                                          "reference_view": prepared.reference_view} if not self.judge else {}
                    if task['inputs'].get('closed235'):
                        payload.pop('fallback', None)
                    if snapshot.get('provisional'):
                        payload['context']['provisional_facts'] = snapshot['provisional']
                    payload["candidates"] = [{k: v for k, v in c.items() if k != "trade"} | {"trade": {k: v for k, v in c["trade"].items() if k in {"decision", "source", "w1_result", "w3_trade_decision", "created_at"}}} for c in candidates]
                self.journal.checkpoint(task, judgment_inputs=payload)
            if self.judge:
                result = (await self.judge(payload)).model_dump()
            else:
                result = (await self._judge(task, payload)).model_dump()
        if selection_expired(task, self.journal.clock()):
            expired = True
            result = SelectionResult(selection_id=task["id"], candidate_id=None, reason="EXPIRED").model_dump()
        parsed = SelectionResult.model_validate(result)
        if parsed.selection_id != task["id"] or (
            parsed.candidate_id is not None
            and parsed.candidate_id not in {item["candidate_id"] for item in candidates}
        ):
            raise ValueError("selection returned an out-of-snapshot identity")
        self.journal.checkpoint(task, selection_result=result)
        # Freeze the business decision and close all non-selected candidates together.
        with self.journal.transaction() as db:
            self.journal.fence(db, task)
            for candidate in candidates:
                candidate["selection_id"] = task["id"]
                candidate["status"] = (
                    "EXPIRED"
                    if expired
                    else "SELECTED"
                    if candidate["candidate_id"] == parsed.candidate_id
                    else "NOT_SELECTED"
                )
                db.execute(
                    "UPDATE runtime_values SET payload=? WHERE namespace='candidates' AND key=?",
                    (encode(candidate), candidate["candidate_id"]),
                )
        if not expired and parsed.candidate_id:
            release_at = task['inputs'].get('release_at')
            if release_at and self.journal.clock() < datetime.fromisoformat(release_at):
                raise SelectionDeferred(datetime.fromisoformat(release_at))
            candidate = next(
                item for item in candidates if item["candidate_id"] == parsed.candidate_id
            )
            case = self.runtime.repository.get_case(candidate["case_id"])
            trade = TradeRecord.model_validate(candidate["trade"])
            active = self.runtime.input_snapshot_loader(task["ticker"])
            valid = active and active.running_mode is trade.running_mode and active.index and (active.projection or (not trade.executed_policy_id and active.running_mode is RunningMode.LIGHTWEIGHT))
            if trade.executed_condition_id and valid:
                from .policy_consumption import prepare_output_guard

                valid = prepare_output_guard(case, trade, active)
            elif trade.executed_policy_id and valid:
                valid = any(
                    policy.policy_id == trade.executed_policy_id
                    and policy.activation_revision == trade.activation_revision
                    for policy in active.projection.policies
                )
            if valid:
                from .fencing import write_scope

                with write_scope("task", task, self.journal.clock):
                    outcome = TradeOutputService(self.journal).record(
                        case, trade, release_day=day, selection_id=task["id"]
                    )
                    if outcome == "POLICY_AUTHORIZATION_NOT_ADMITTED":
                        active = self.runtime.input_snapshot_loader(task["ticker"])
                        if prepare_output_guard(case, trade, active):
                            outcome = TradeOutputService(self.journal).record(
                                case, trade, release_day=day, selection_id=task["id"]
                            )
                        else:
                            outcome = "RELEASE_REJECTED"
                        if outcome == "POLICY_AUTHORIZATION_NOT_ADMITTED":
                            raise RuntimeError(
                                "Policy authorization pending; retry frozen selection"
                            )
            else:
                outcome = "RELEASE_REJECTED"
            candidate["status"] = "RELEASED" if outcome in {"READY", "OUTPUT_RECORDED"} else outcome
            self.journal.set("candidates", parsed.candidate_id, candidate)
        return dict(result)

    async def _judge(self, task: dict[str, Any], payload: dict[str, Any]) -> SelectionResult:
        run_id = "weekend-selection-" + digest(task["id"])[:24]
        prompt = task["receipt"].get("skill")
        trade_prompt = task['receipt'].get('trade_prompt')
        assets = {}
        if prompt is None or trade_prompt is None:
            snapshot = self.journal.get('selection_snapshot', task['id'], {})
            execution = task['receipt'].get('selection_execution') or snapshot.get('execution') or self.journal.get('execution', 'active')
            self.journal.checkpoint(task, selection_execution=execution)
            assets = self.runtime.execution_bundles.get(execution)['assets'] if execution else {}
        if prompt is None:
            prompt = assets.get('w3/weekend_sweep.md', assets.get("w3/skills/weekend_sweep.md"))
            if prompt is None:
                prompt = (
                    Path(self.settings.persistent_runtime_v2_w3_prompt_root)
                    / ('weekend_sweep.md' if (Path(self.settings.persistent_runtime_v2_w3_prompt_root) / 'trade.md').is_file() else "skills/weekend_sweep.md")
                ).read_text(encoding="utf-8")
            self.journal.checkpoint(task, skill=prompt)
        if trade_prompt is None:
            trade_prompt = assets.get("w3/trade.md")
            if not trade_prompt:
                raise ValueError("Selection requires frozen production trade.md")
            self.journal.checkpoint(task, trade_prompt=trade_prompt)
        worker = HttpCodexWorkerClient(
            self.settings.codex_worker_base_url,
            self.settings.codex_worker_bearer_token,
            capability_secret=self.settings.codex_capability_secret,
        )
        from .w3_models import lightweight_profile
        profile = lightweight_profile(self.settings.codex_model_provider)
        try:
            await worker.write_text(run_id, "AGENTS.md", "")
            await worker.write_text(run_id, "context/selection.json", encode(payload))
            job = await ReceiptWorker(
                worker, self.journal, task["id"], control_epoch=task["inputs"].get("control_epoch")
            ).run(
                WorkerRunRequest(
                    workflow_version=CODEX_PERSISTENT_RUNTIME_W3_WORKFLOW_VERSION,
                    research_lane=ResearchLane.PERSISTENT_RUNTIME,
                    run_id=run_id,
                    ticker=task["ticker"],
                    node=CodexPersistentRuntimeNode.W3,
                    agent_role=CodexPersistentRuntimeAgentRole.W3,
                    attempt_id="selection",
                    cutoff_at=datetime.fromisoformat(task['inputs'].get('freeze_at', task["due_at"])),
                    prompt=(f"{prompt}\n\n{trade_prompt}\n\n"
                            "Selection phase: evaluate only the supplied frozen candidates. "
                            "Return the SelectionResult schema, not a new trade decision. "
                            "Do not invent a candidate or change a direction. "
                            f"Frozen input: {encode(payload)}"),
                    output_schema=strict_json_schema(SelectionResult.model_json_schema()),
                    model=profile['model'],
                    model_provider=profile['provider'],
                    effort=profile['effort'],
                    w3_service_tier=profile['service_tier'],
                    task_phase="selection",
                    w3_harness_profile="w3-lean-v2",
                    web_search_mode="live",
                    read_only=True,
                    data_mcp_enabled=False,
                    allow_subagents=False,
                    max_subagents=0,
                    timeout_seconds=self.settings.persistent_runtime_v2_w3_timeout_seconds,
                    deadline_at=selection_deadline(task),
                )
            )
            if job.status != "succeeded" or not job.final_response:
                raise RuntimeError(job.error_code or "weekend selection failed")
            return SelectionResult.model_validate_json(job.final_response)
        finally:
            await worker.aclose()
