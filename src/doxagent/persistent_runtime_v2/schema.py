"""Strict contracts for the isolated Persistent Runtime V2 workflow."""

from __future__ import annotations

import hashlib
import json
from doxagent.running_mode import RunningMode

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Final, Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
    model_serializer,
)

from doxagent.event_library.contracts import (
    CanonicalAssertionState,
    CanonicalEvent,
    ReferenceViewDeltaSnapshot,
)
from doxagent.message_bus_v2.admission import AdmissionContext
from doxagent.message_bus_v2.compiler import compile_stream_item
from doxagent.message_bus_v2.schema import MaterializedStreamItem, PublicationMode
from doxagent.workflows.codex_document3.schema import PolicyDecision

JsonObject = dict[str, Any]
RUNTIME_V2_CONTRACT_VERSION: Final[Literal["persistent-runtime.v2"]] = "persistent-runtime.v2"


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_runtime_v2_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class RuntimeV2Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuntimeConfidence(StrEnum):
    NORMAL = "normal"
    LOW = "low"


class W1NoveltyVerdict(StrEnum):
    NEW = "NEW"
    OLD = "OLD"


class W1CaptureMode(StrEnum):
    NEW_CAPTURE = "NEW_CAPTURE"
    AMBIGUOUS_CAPTURE = "AMBIGUOUS_CAPTURE"


class RuntimePrimaryRoute(StrEnum):
    ARCHIVE = "ARCHIVE"
    TRADE = "TRADE"
    ADD_TO_DELTA = "ADD_TO_DELTA"
    W3 = "W3"


class W3Mode(StrEnum):
    UNCOVERED_NEW = "UNCOVERED_NEW"
    REVALIDATE_THEN_EVALUATE = "REVALIDATE_THEN_EVALUATE"


class W3CaseStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RESOLVED = "RESOLVED"
    FAILED_RETRYABLE = "FAILED_RETRYABLE"
    FAILED = "FAILED"


class W3ThreadKind(StrEnum):
    CASE = "CASE"
    MAIN = "MAIN"
    FALLBACK = "FALLBACK"


class TradeDecisionOrigin(StrEnum):
    POLICY = "POLICY"
    W3 = "W3"


class RuntimeSideEffect(StrEnum):
    ARCHIVE_MESSAGE = "archive_message"
    EMIT_DELTA = "emit_delta"
    CREATE_TRADE_RECORD = "create_trade_record"
    MARK_BADCASE = "mark_badcase"
    ROUTE_TO_W3 = "route_to_w3"
    W3_POST_DECISION = "w3_post_decision"


class RuntimeCaseStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    ADJUDICATED = "ADJUDICATED"
    COMPLETED = "COMPLETED"
    PENDING_W3 = "PENDING_W3"
    PENDING_RETRY = "PENDING_RETRY"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


class RuntimeEffectStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    PENDING_RETRY = "PENDING_RETRY"
    FAILED = "FAILED"


class RuntimeTechnicalStatus(StrEnum):
    OK = "OK"
    PENDING_RETRY = "PENDING_RETRY"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


class DailyRecordStatus(StrEnum):
    PENDING = "PENDING"
    CLAIMED = "CLAIMED"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


class DailyCloseStage(StrEnum):
    PREPARED = "PREPARED"
    O2_COMPLETED = "O2_COMPLETED"
    FEED_ASSEMBLED = "FEED_ASSEMBLED"
    O3_COMPLETED = "O3_COMPLETED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class SourceMessageSnapshot(RuntimeV2Model):
    """Only business fields made visible to W1/W2.

    URL, timestamps, source identifiers, hashes and message identifiers are
    deliberately held in :class:`SourceMessageEnvelope` and never serialized
    into this LLM snapshot.
    """

    ticker: str = Field(min_length=1)
    source_name: str | None = None
    title: str | None = None
    body: str | None = None

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, value: str) -> str:
        return value.strip().upper()

    @model_validator(mode="after")
    def has_business_content(self) -> SourceMessageSnapshot:
        if not (self.title and self.title.strip()) and not (self.body and self.body.strip()):
            raise ValueError("SourceMessageSnapshot requires title or body")
        return self


class SourceMessageEnvelope(RuntimeV2Model):
    admission_context: AdmissionContext | None = None
    publication_time_basis: str = "EXACT"
    """Operational/audit fields kept outside the model-visible snapshot."""

    source_message_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    binding_id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    published_at: datetime
    collected_at: datetime
    normalized_at: datetime | None = None
    message_bus_event_time: datetime
    stream_item_id: str = Field(min_length=1)
    member_count: int = Field(ge=1)
    member_message_ids: list[str] = Field(default_factory=list)
    logical_message_id: str | None = None
    business_version: int | None = None
    update_kind: str | None = None
    previous_raw_message_id: str | None = None
    eligibility_at: datetime | None = None
    snapshot: SourceMessageSnapshot

    @classmethod
    def from_stream_item(cls, value: MaterializedStreamItem) -> SourceMessageEnvelope:
        compiled = compile_stream_item(value)
        latest = compiled.latest
        is_buffered = value.item.publication_mode is PublicationMode.BUFFERED
        return cls(
            admission_context=latest.admission_context,
            publication_time_basis=latest.publication_time_basis,
            source_message_id=latest.standard_message_id,
            source_id=latest.source_id,
            binding_id=latest.binding_id,
            url=latest.url,
            published_at=latest.published_at,
            collected_at=value.item.published_at,
            message_bus_event_time=value.item.published_at,
            stream_item_id=value.item.stream_item_id,
            member_count=value.item.member_count,
            member_message_ids=[member.standard_message_id for member in value.members],
            logical_message_id=latest.metadata.get("message_version", {}).get("logical_message_id"),
            business_version=latest.metadata.get("message_version", {}).get("business_version"),
            update_kind=latest.metadata.get("message_version", {}).get("classification"),
            previous_raw_message_id=latest.metadata.get("message_version", {}).get(
                "previous_raw_message_id"
            ),
            eligibility_at=min(
                member.normalized_at or value.item.published_at for member in value.members
            ),
            snapshot=SourceMessageSnapshot(
                ticker=value.item.ticker,
                source_name=(
                    latest.source_name
                    if not is_buffered or len({m.source_name for m in value.members}) == 1
                    else None
                ),
                title=latest.title if not is_buffered else None,
                body=compiled.body if is_buffered else latest.body,
            ),
        )

    @property
    def occurrence_source_time(self) -> datetime:
        return self.published_at


class RuntimeVersionPin(RuntimeV2Model):
    running_mode: RunningMode = RunningMode.FULL
    event_library_root: str | None = None
    activation_revision_id: str | None = None
    document1_run_id: str | None = None
    document2_run_id: str | None = None
    event_library_version: int = Field(ge=1)
    provisional_snapshot_version: int = Field(ge=0)
    policy_set_version: int | None = Field(default=None, ge=1)
    runtime_projection_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def mode_assets(self):
        if self.running_mode is RunningMode.FULL:
            if self.policy_set_version is None or self.runtime_projection_version is None:
                raise ValueError("FULL requires Policy/Projection versions")
        elif (
            self.document2_run_id is not None
            or self.policy_set_version is not None
            or self.runtime_projection_version is not None
            or not self.document1_run_id
        ):
            raise ValueError("LIGHTWEIGHT requires D1 and forbids D2/Policy/Projection")
        return self


class W1Round1Result(RuntimeV2Model):
    event_ids: list[str] = Field(default_factory=list)

    @field_validator("event_ids")
    @classmethod
    def normalized_event_ids(cls, value: list[str]) -> list[str]:
        normalized = [item.strip().upper() for item in value if item.strip()]
        if any(not item.startswith("E") or not item[1:].isdigit() for item in normalized):
            raise ValueError("event_ids must contain E# identifiers")
        return list(dict.fromkeys(normalized))


class W1FactAttribution(RuntimeV2Model):
    event_id: str = Field(pattern=r"^E[0-9]+$")
    fact_ids: list[
        Annotated[
            str, Field(pattern=r"^(F[0-9]+|.*[Pp][Rr][Oo][Vv][Ii][Ss][Ii][Oo][Nn][Aa][Ll].*)$")
        ]
    ] = Field(max_length=32)

    @field_validator("fact_ids", mode="before")
    @classmethod
    def normalized_facts(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return value
        values = list(dict.fromkeys(item.strip().upper() for item in value))
        if any(
            "PROVISIONAL" not in item and (not item.startswith("F") or not item[1:].isdigit())
            for item in values
        ):
            raise ValueError("fact_ids must contain exact F# identifiers")
        return values


class W1NoveltyResult(RuntimeV2Model):
    result: W1NoveltyVerdict
    confidence: RuntimeConfidence
    reference_ids: list[str] = Field(default_factory=list, max_length=3)
    fact_attributions: list[W1FactAttribution] | None = None
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reference_ids")
    @classmethod
    def normalized_reference_ids(cls, value: list[str]) -> list[str]:
        normalized = [item.strip().upper() for item in value if item.strip()]
        if any(not item.startswith("E") or not item[1:].isdigit() for item in normalized):
            raise ValueError("reference_ids must contain E# identifiers")
        return list(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def old_requires_reference(self) -> W1NoveltyResult:
        if self.result is W1NoveltyVerdict.OLD and not self.reference_ids:
            raise ValueError("OLD requires at least one loaded reference ID")
        if self.fact_attributions is not None:
            ids = [item.event_id for item in self.fact_attributions]
            if len(ids) != len(set(ids)) or not set(ids).issubset(self.reference_ids):
                raise ValueError("Fact attribution must uniquely reference selected Events")
        return self


class RuntimeFactCandidate(RuntimeV2Model):
    proposition: str = Field(min_length=1, max_length=4000)
    assertion_state: CanonicalAssertionState
    subject_time: str | None = Field(default=None, max_length=500)
    occurrence_date: date | None = None
    entities: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("entities")
    @classmethod
    def normalize_entities(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @property
    def canonical_payload(self) -> JsonObject:
        return self.model_dump(mode="json", exclude_none=False)

    @property
    def signature(self) -> str:
        payload = json.dumps(
            self.canonical_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class W1FactExtractionResult(RuntimeV2Model):
    candidates: list[RuntimeFactCandidate] = Field(max_length=12)


class W2Round1RecallResult(RuntimeV2Model):
    """Candidate Policies recalled by W2 R1; this is never a hit verdict."""

    candidate_policy_ids: list[str] = Field(default_factory=list, max_length=3)
    reason: str | None = Field(default=None, min_length=1, max_length=1000)

    @field_validator("candidate_policy_ids", mode="before")
    @classmethod
    def unique_candidate_policy_ids(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class W2MatchedConditions(RuntimeV2Model):
    policy_id: str = Field(min_length=1)
    condition_ids: list[str] = Field(default_factory=list)

    @field_validator("condition_ids")
    @classmethod
    def unique_condition_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class W2PolicyResult(RuntimeV2Model):
    policy_ids: list[str] = Field(default_factory=list, max_length=3)
    matched_condition_ids: list[W2MatchedConditions] = Field(default_factory=list)
    confidence: RuntimeConfidence
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("policy_ids")
    @classmethod
    def unique_policy_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @model_validator(mode="after")
    def condition_attribution_is_advisory(self) -> W2PolicyResult:
        selected = set(self.policy_ids)
        # Condition-level attribution improves auditability but malformed or
        # surplus attribution must never block the Runtime decision.
        by_policy: dict[str, W2MatchedConditions] = {}
        for item in self.matched_condition_ids:
            if item.policy_id in selected:
                by_policy[item.policy_id] = item
        self.matched_condition_ids = list(by_policy.values())
        return self


class W2PolicyAssessmentResult(RuntimeV2Model):
    policy_hit: StrictBool
    policy_related: StrictBool
    policy_ids: list[str] = Field(default_factory=list, max_length=3)
    hit_condition_ids: list[W2MatchedConditions] = Field(default_factory=list)
    matched_condition_ids: list[W2MatchedConditions] = Field(default_factory=list)
    confidence: RuntimeConfidence
    reason: str = Field(min_length=1, max_length=1000)



class W2PolicyAssessmentResultV2(W2PolicyAssessmentResult):
    """Policy-level RELATED identities; v1 remains an immutable read contract."""
    matched_condition_ids: ClassVar[list[W2MatchedConditions]] = []
    related_policy_ids: list[str] = Field(max_length=3)

    @model_validator(mode="after")
    def consistent_identities(self):
        hit_ids = set(self.policy_ids)
        condition_policies = {g.policy_id for g in self.hit_condition_ids}
        if any(not g.condition_ids for g in self.hit_condition_ids):
            raise ValueError("HIT Condition groups must not be empty")
        related = set(self.related_policy_ids)
        if self.policy_hit != bool(hit_ids) or hit_ids != condition_policies:
            raise ValueError("HIT requires exactly its Policy IDs and nonempty HIT Conditions")
        if self.policy_related != bool(related):
            raise ValueError("RELATED requires related_policy_ids")
        if hit_ids & related:
            raise ValueError("A HIT Policy cannot also be a pure RELATED Policy")
        if len(hit_ids) != len(self.policy_ids) or len(related) != len(self.related_policy_ids):
            raise ValueError("Policy identities must be unique")
        return self


def normalize_w2_result(value: Any) -> Any:
    """Read v1 receipts without weakening the v2 provider output contract."""
    if isinstance(value, W2PolicyAssessmentResult) or value is None:
        return value
    if isinstance(value, W2PolicyResult):
        value = value.model_dump(mode="json")
    if isinstance(value, dict) and "policy_hit" not in value:
        return {
            **value,
            "policy_hit": bool(value.get("policy_ids")),
            "policy_related": False,
            "hit_condition_ids": value.get("matched_condition_ids", []),
            "matched_condition_ids": [],
        }
    return value


class W2ConditionNovelty(RuntimeV2Model):
    condition_ids: list[str]
    is_new: StrictBool


class W2NovelFactAlignmentResult(RuntimeV2Model):
    condition_results: list[W2ConditionNovelty]



class W2RelatedPolicyNovelty(RuntimeV2Model):
    policy_id: str = Field(min_length=1)
    is_new: StrictBool


class W2NovelFactAlignmentResultV2(W2NovelFactAlignmentResult):
    related_policy_results: list[W2RelatedPolicyNovelty]


class FirstRoundTag(StrEnum):
    FIRST_ROUND_TRADE = "FIRST_ROUND_TRADE"
    POLICY_RELATED_EVENT = "POLICY_RELATED_EVENT"
    SUSPECTED_DUPLICATE_HIT = "SUSPECTED_DUPLICATE_HIT"


class ProvisionalFactDetail(RuntimeV2Model):
    o2_disposition: Literal["PUBLISHED_FACT", "DUPLICATE_FACT", "DROP_INVALID", "RETRY_PENDING"] | None = None
    o2_retry_period_id: str | None = None
    maintenance_period_id: str | None = None
    maintenance_end: datetime | None = None
    origin_trading_date: date | None = None
    boundary_ref: str | None = None
    case_id: str | None = None
    originating_node: Literal["W1_R3", "W3"] | None = None
    provisional_event_id: str = Field(pattern=r"^E[1-9][0-9]*$")
    ticker: str
    trading_date: date
    source_message_id: str
    candidate_index: int = Field(ge=0)
    candidate: RuntimeFactCandidate
    runtime_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_version: int = Field(ge=1)
    created_at: datetime = Field(default_factory=utc_now)


class RuntimeEventDetailEnvelope(RuntimeV2Model):
    event_library_version: int = Field(ge=1)
    requested_event_ids: list[str]
    canonical_events: list[CanonicalEvent] = Field(default_factory=list)
    provisional_events: list[ProvisionalFactDetail] = Field(default_factory=list)
    missing_event_ids: list[str] = Field(default_factory=list)


class RuntimeRouteDecision(RuntimeV2Model):
    primary_route: RuntimePrimaryRoute
    side_effects: list[RuntimeSideEffect]
    reason: str = Field(min_length=1)

    @field_validator("side_effects")
    @classmethod
    def unique_side_effects(cls, value: list[RuntimeSideEffect]) -> list[RuntimeSideEffect]:
        return list(dict.fromkeys(value))


class W4Assessment(RuntimeV2Model):
    decision: Literal["PASS", "DROP"]
    reason: str = Field(min_length=1)


class RuntimeModelTurn(RuntimeV2Model):
    context_mode: Literal["EXPLICIT", "PREVIOUS_RESPONSE", "REPLAY_PARENT"] = "EXPLICIT"
    turn_id: str = Field(default_factory=lambda: new_runtime_v2_id("turn"))
    case_id: str
    lane: Literal["W1", "W2", "W4"]
    round_name: Literal["R1", "R2", "R3"]
    attempt_number: int = Field(ge=1)
    status: RuntimeTechnicalStatus
    response_id: str | None = None
    previous_response_id: str | None = None
    model: str
    provider: Literal["bailian", "openrouter", "vertex", "openai"] = "bailian"
    provider_endpoint: str | None = None
    cache_ttl: Literal["5m", "1h", "30m", "12h"] | None = None
    service_tier: Literal["default", "fast", "priority"] | None = None
    provisional_cache_batch_size: int | None = Field(default=None, ge=1)
    reasoning_effort: Literal["low", "medium", "high", "xhigh"] = "medium"
    transport: Literal["responses_json_schema", "responses_json_object", "chat_completions_json_schema", "chat_completions_json_object", "vertex_anthropic"] = "responses_json_schema"
    timeout_seconds: float | None = Field(default=None, gt=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    cache_write_input_tokens: int | None = Field(default=None, ge=0)
    provider_usage: JsonObject = Field(default_factory=dict)
    prefix_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    model_interval: JsonObject | None = None
    latency_ms: int = Field(ge=0)
    output: JsonObject | None = None
    raw_output: str | None = None
    validation_warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class RuntimeEffect(RuntimeV2Model):
    lease_token: int = 0
    lease_until: datetime | None = None
    effect_id: str = Field(default_factory=lambda: new_runtime_v2_id("effect"))
    case_id: str
    effect_type: RuntimeSideEffect
    idempotency_key: str
    status: RuntimeEffectStatus = RuntimeEffectStatus.PENDING
    attempt_count: int = Field(default=0, ge=0)
    available_at: datetime = Field(default_factory=utc_now)
    payload: JsonObject = Field(default_factory=dict)
    last_error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class RuntimeCase(RuntimeV2Model):
    w4_result: W4Assessment | None = None
    w4_status: Literal["OK", "FAILED", "SKIPPED_SOURCE"] | None = None
    w4_exemption: dict[str, str] | None = None
    w4_error: str | None = None

    @property
    def running_mode(self):
        return self.version_pin.running_mode

    w3_contract_version: str | None = None
    w3_trade_decision: JsonObject | None = None
    w3_consensus: JsonObject | None = None
    w3_operations_result: JsonObject | None = None
    w3_operations_status: str | None = None
    w3_operations_error: str | None = None
    decision_completed_at: datetime | None = None
    orchestration_revision: Literal[1, 2, 3] = 1
    w2_contract_version: Literal["persistent-runtime.w2.v2"] | None = None
    w2_alignment: W2NovelFactAlignmentResultV2 | W2NovelFactAlignmentResult | None = None
    w2_alignment_status: Literal["COMPLETE", "UNAVAILABLE"] | None = None
    w2_alignment_error: str | None = None
    first_round_tags: list[FirstRoundTag] = Field(default_factory=list)
    completed_at: datetime | None = None
    time_semantics_version: int = 1
    market_trade_date: date | None = None
    runtime_mode: Literal["REALTIME", "CLOSED"] = "REALTIME"
    sweep_id: str | None = None
    closed_cycle_id: str | None = None
    execution_bundle_id: str | None = None
    frozen_inputs: JsonObject = Field(default_factory=dict)
    trade_expired: bool = False
    w2_skipped: bool = False
    contract_version: Literal["persistent-runtime.v2"] = RUNTIME_V2_CONTRACT_VERSION
    case_id: str = Field(default_factory=lambda: new_runtime_v2_id("case"))
    trading_date: date
    source: SourceMessageEnvelope
    version_pin: RuntimeVersionPin
    status: RuntimeCaseStatus = RuntimeCaseStatus.CREATED
    technical_status: RuntimeTechnicalStatus = RuntimeTechnicalStatus.OK
    w1_round1: W1Round1Result | None = None
    w1_final: W1NoveltyResult | None = None
    w1_extraction: W1FactExtractionResult | None = None
    w2_round1: W2Round1RecallResult | None = None
    w2_final: W2PolicyAssessmentResultV2 | W2PolicyAssessmentResult | None = None
    route: RuntimeRouteDecision | None = None
    resolved_route: RuntimeRouteDecision | None = None
    w3_result: W3CaseResultV3 | W3CaseResult | None = None
    hot_path_latency_ms: int | None = Field(default=None, ge=0)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_w2_round1(cls, value: Any) -> Any:
        """Read legacy Case summaries while turns retain their original R1 output."""

        if not isinstance(value, dict):
            return value
        payload = dict(value)
        payload["w2_final"] = normalize_w2_result(payload.get("w2_final"))
        round1 = payload.get("w2_round1")
        if isinstance(round1, W2PolicyResult):
            payload["w2_round1"] = {
                "candidate_policy_ids": round1.policy_ids[:3],
            }
        elif isinstance(round1, dict) and "candidate_policy_ids" not in round1:
            policy_ids = round1.get("policy_ids")
            if isinstance(policy_ids, list):
                payload["w2_round1"] = {
                    "candidate_policy_ids": policy_ids[:3],
                }
        return payload

    @model_validator(mode="after")
    def mode_results(self):
        if self.running_mode is RunningMode.LIGHTWEIGHT and (
            self.w2_final is not None
            or self.w2_round1 is not None
            or self.w2_alignment is not None
            or self.w2_contract_version is not None
            or self.w2_skipped
            or self.first_round_tags
            or self.frozen_inputs.get("projection") is not None
        ):
            raise ValueError("LIGHTWEIGHT Case forbids W2/Policy results and tags")
        return self

    @property
    def ticker(self) -> str:
        return self.source.snapshot.ticker


class PolicyActivationRecord(RuntimeV2Model):
    activation_record_id: str = Field(default_factory=lambda: new_runtime_v2_id("activation"))
    case_id: str
    source_message_id: str
    ticker: str
    policy_id: str
    activation_revision: str = Field(pattern=r"^ar_[0-9a-f]{24}$")
    policy_set_version: int = Field(ge=1)
    matched_condition_ids: list[str] = Field(default_factory=list)
    activated_at: datetime = Field(default_factory=utc_now)

    @field_validator("ticker")
    @classmethod
    def normalize_activation_ticker(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("matched_condition_ids")
    @classmethod
    def unique_activation_condition_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class TradeRecord(RuntimeV2Model):
    running_mode: RunningMode = RunningMode.FULL
    w3_trade_decision: JsonObject | None = None
    executed_condition_id: str | None = None
    executed_condition_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    usage_generation: int | None = Field(default=None, ge=1)
    trade_record_id: str = Field(default_factory=lambda: new_runtime_v2_id("trade"))
    case_id: str
    ticker: str
    trading_date: date
    source: SourceMessageEnvelope
    decision_origin: TradeDecisionOrigin = TradeDecisionOrigin.POLICY
    executed_policy_id: str | None = None
    activation_revision: str | None = Field(default=None, pattern=r"^ar_[0-9a-f]{24}$")
    matched_condition_ids: list[str] = Field(default_factory=list)
    w3_case_id: str | None = None
    candidate_policy_ids: list[str] = Field(default_factory=list)
    policy_set_version: int | None = Field(default=None, ge=1)
    decision: PolicyDecision
    w1_result: W1NoveltyResult
    w2_result: Annotated[
        W2PolicyAssessmentResultV2 | W2PolicyAssessmentResult | None,
        BeforeValidator(normalize_w2_result),
    ] = None
    w3_result: W3CaseResultV3 | W3CaseResult | None = None
    daily_status: DailyRecordStatus = DailyRecordStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def origin_reference_is_consistent(self) -> TradeRecord:
        if self.running_mode is RunningMode.FULL and (self.w2_result is None or self.policy_set_version is None):
            raise ValueError("FULL trade requires W2 and Policy version")
        if self.running_mode is RunningMode.LIGHTWEIGHT and (self.w2_result is not None or self.policy_set_version is not None or self.decision_origin is not TradeDecisionOrigin.W3 or self.candidate_policy_ids or self.executed_policy_id):
            raise ValueError("LIGHTWEIGHT trade forbids W2 and Policy")
        if self.decision_origin is TradeDecisionOrigin.POLICY:
            if not self.executed_policy_id or self.w3_case_id is not None:
                raise ValueError("POLICY trade requires policy_id and forbids w3_case_id")
        elif self.executed_policy_id is not None or not self.w3_case_id:
            raise ValueError("W3 trade requires w3_case_id and forbids policy_id")
        return self


class BadcaseRecord(RuntimeV2Model):
    badcase_id: str = Field(default_factory=lambda: new_runtime_v2_id("badcase"))
    case_id: str
    ticker: str
    trading_date: date
    source: SourceMessageEnvelope
    matched_known_event_ids: list[str]
    hit_policy_ids: list[str]
    event_library_version: int = Field(ge=1)
    policy_set_version: int = Field(ge=1)
    w1_reason: str
    w2_reason: str
    daily_status: DailyRecordStatus = DailyRecordStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)


class O3MaintenanceFeed(RuntimeV2Model):
    trade_candidates: list[JsonObject] = Field(default_factory=list)
    contract_version: Literal["persistent-runtime.o3-maintenance-feed.v1"] = (
        "persistent-runtime.o3-maintenance-feed.v1"
    )
    ticker: str
    trading_date: date
    reference_view_delta: ReferenceViewDeltaSnapshot
    trade_records: list[TradeRecord] = Field(default_factory=list)
    badcase_records: list[BadcaseRecord] = Field(default_factory=list)
    w3_coverage_gaps: list[W3CoverageGapRecord] = Field(default_factory=list)


    @model_serializer(mode="wrap")
    def model_input(self, handler):
        # Mode is durable runtime metadata, never a new research instruction.
        payload = handler(self)
        for trade in payload.get("trade_records", []):
            trade.pop("running_mode", None)
        for candidate in payload.get("trade_candidates", []):
            candidate.get("trade", {}).pop("running_mode", None)
        return payload


class O3MaintenanceFeedV2(O3MaintenanceFeed):
    contract_version: Literal["persistent-runtime.o3-maintenance-feed.v2"] = (
        "persistent-runtime.o3-maintenance-feed.v2"
    )
    policy_consumption: list[JsonObject] = Field(default_factory=list)


def parse_maintenance_feed(value):
    model = (
        O3MaintenanceFeedV2
        if value.get("contract_version") == "persistent-runtime.o3-maintenance-feed.v2"
        else O3MaintenanceFeed
    )
    return model.model_validate(value)


class DailyCloseRun(RuntimeV2Model):
    contract_version: Literal["persistent-runtime.daily-close.v1"] = (
        "persistent-runtime.daily-close.v1"
    )
    run_id: str
    ticker: str
    trading_date: date
    stage: DailyCloseStage
    base_library_version: int = Field(ge=0)
    published_library_version: int | None = Field(default=None, ge=0)
    candidate_keys: list[str] = Field(default_factory=list)
    trade_record_ids: list[str] = Field(default_factory=list)
    badcase_ids: list[str] = Field(default_factory=list)
    w3_coverage_gap_ids: list[str] = Field(default_factory=list)
    delta_batch_id: str | None = None
    o2_run_id: str
    o3_run_id: str
    o3_result: JsonObject | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class W3NoveltyResult(RuntimeV2Model):
    result: W1NoveltyVerdict
    reference_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=4000)

    @field_validator("reference_ids")
    @classmethod
    def normalized_reference_ids(cls, value: list[str]) -> list[str]:
        normalized = [item.strip().upper() for item in value if item.strip()]
        if any(not item.startswith("E") or not item[1:].isdigit() for item in normalized):
            raise ValueError("reference_ids must contain E# identifiers")
        return list(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def old_requires_reference(self) -> W3NoveltyResult:
        if self.result is W1NoveltyVerdict.OLD and not self.reference_ids:
            raise ValueError("OLD requires at least one Reference View event ID")
        return self


class W3PolicyResult(RuntimeV2Model):
    policy_ids: list[str] = Field(default_factory=list)
    matched_condition_ids: list[W2MatchedConditions] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=4000)

    @field_validator("policy_ids")
    @classmethod
    def unique_policy_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @model_validator(mode="after")
    def condition_attribution_is_advisory(self) -> W3PolicyResult:
        selected = set(self.policy_ids)
        by_policy: dict[str, W2MatchedConditions] = {}
        for item in self.matched_condition_ids:
            if item.policy_id in selected:
                by_policy[item.policy_id] = item
        self.matched_condition_ids = list(by_policy.values())
        return self


class W3ExpertTradeResult(RuntimeV2Model):
    evaluated: bool
    trade: bool
    direction: PolicyDecision | None = None
    prior_expectation: str | None = Field(default=None, max_length=4000)
    expectation_delta: str | None = Field(default=None, max_length=4000)
    reason: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def evaluation_shape_is_consistent(self) -> W3ExpertTradeResult:
        if not self.evaluated:
            if self.trade or self.direction is not None:
                raise ValueError("non-evaluated expert_trade cannot trade or set direction")
            return self
        if not self.prior_expectation or not self.expectation_delta:
            raise ValueError("evaluated expert_trade requires prior expectation and delta")
        if self.trade != (self.direction is not None):
            raise ValueError("trade=true requires direction; trade=false forbids direction")
        return self


class W3CaseResult(RuntimeV2Model):
    w3_case_id: str = Field(min_length=1, max_length=160)
    novelty: W3NoveltyResult
    policy: W3PolicyResult
    expert_trade: W3ExpertTradeResult
    delta_candidates: list[RuntimeFactCandidate] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def final_route_shape_is_consistent(self) -> W3CaseResult:
        if self.novelty.result is W1NoveltyVerdict.OLD:
            if self.delta_candidates or self.expert_trade.evaluated:
                raise ValueError("OLD result forbids delta and expert trade evaluation")
        elif self.policy.policy_ids:
            if self.expert_trade.evaluated:
                raise ValueError("existing Policy hit forbids expert trade evaluation")
        elif not self.expert_trade.evaluated:
            raise ValueError("NEW without Policy requires expert trade evaluation")
        if self.novelty.result is W1NoveltyVerdict.NEW and not self.delta_candidates:
            raise ValueError("NEW result requires at least one RuntimeFactCandidate")
        return self


class W3SelectedCondition(RuntimeV2Model):
    policy_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)


class W3PolicyExecution(RuntimeV2Model):
    selected_condition: W3SelectedCondition | None
    reason: str = Field(min_length=1)


class PolicyWatchAction(RuntimeV2Model):
    policy_id: str = Field(min_length=1)
    action: Literal["SET", "CANCEL"]
    reason: str = Field(min_length=1)


class W3CaseResultV3(W3CaseResult):
    result_contract_version: Literal["persistent-runtime.w3-result.v3"] = (
        "persistent-runtime.w3-result.v3"
    )
    policy_execution: W3PolicyExecution | None
    watch_actions: list[PolicyWatchAction] = Field(default_factory=list)

    @model_validator(mode="after")
    def explicit_execution(self):
        if self.novelty.result is W1NoveltyVerdict.OLD or not self.policy.policy_ids:
            if self.policy_execution is not None:
                raise ValueError("OLD or no HIT forbids Policy execution")
        elif self.policy_execution is None:
            raise ValueError("NEW+HIT requires explicit Policy evaluation")
        if self.policy_execution and self.policy_execution.selected_condition:
            selected = self.policy_execution.selected_condition
            hits = {g.policy_id: g.condition_ids for g in self.policy.matched_condition_ids}
            if (
                selected.policy_id not in self.policy.policy_ids
                or selected.condition_id not in hits.get(selected.policy_id, [])
            ):
                raise ValueError("selected Condition must belong to final HIT attribution")
        return self


def parse_w3_result(value, *, revision):
    """WATCH item failures are local; core contract errors remain turn failures."""
    import json

    payload = json.loads(value) if isinstance(value, str) else dict(value)
    if revision < 3:
        return W3CaseResult.model_validate(payload), []
    accepted, issues = [], []
    actions = payload.get("watch_actions", [])
    if not isinstance(actions, list):
        issues.append({"index": None, "error": "watch_actions must be a list"})
        actions = []
    for index, raw in enumerate(actions):
        try:
            accepted.append(PolicyWatchAction.model_validate(raw))
        except ValueError as exc:
            issues.append({"index": index, "error": str(exc)})
    payload["watch_actions"] = accepted
    return W3CaseResultV3.model_validate(payload), issues


class W3ContextVersionPin(RuntimeV2Model):
    running_mode: RunningMode = RunningMode.FULL
    document1_run_id: str
    document2_run_id: str | None = None
    event_library_version: int = Field(ge=1)
    policy_set_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def mode_assets(self):
        if self.running_mode is RunningMode.FULL and (
            self.document2_run_id is None or self.policy_set_version is None
        ):
            raise ValueError("FULL research requires D2 and Policy pin")
        if self.running_mode is RunningMode.LIGHTWEIGHT and (
            self.document2_run_id is not None or self.policy_set_version is not None
        ):
            raise ValueError("LIGHTWEIGHT research forbids D2 and Policy pin")
        return self


class W3ThreadSlot(RuntimeV2Model):
    ticker: str
    case_id: str
    kind: W3ThreadKind
    thread_id: str | None = None
    acquired_at: datetime = Field(default_factory=utc_now)


class W3RouteCase(RuntimeV2Model):
    running_mode: RunningMode = RunningMode.FULL
    trade_decision: JsonObject | None = None
    operations_result: JsonObject | None = None
    operations_status: str | None = None
    orchestration_revision: Literal[1, 2, 3] = 1
    w2_contract_version: Literal["persistent-runtime.w2.v2"] | None = None
    w2_alignment: W2NovelFactAlignmentResultV2 | W2NovelFactAlignmentResult | None = None
    w2_alignment_status: Literal["COMPLETE", "UNAVAILABLE"] | None = None
    w2_alignment_error: str | None = None
    first_round_tags: list[FirstRoundTag] = Field(default_factory=list)
    w3_case_id: str = Field(default_factory=lambda: new_runtime_v2_id("w3"))
    case_id: str
    ticker: str
    source: SourceMessageEnvelope
    w1_final: W1NoveltyResult
    w2_final: Annotated[
        W2PolicyAssessmentResultV2 | W2PolicyAssessmentResult | None,
        BeforeValidator(normalize_w2_result),
    ] = None
    event_library_version: int = Field(ge=1)
    policy_set_version: int | None = Field(default=None, ge=1)
    route_reason: str
    mode: W3Mode
    status: W3CaseStatus = W3CaseStatus.PENDING
    context_version_pin: W3ContextVersionPin | None = None
    result: W3CaseResultV3 | W3CaseResult | None = None
    resolved_route: RuntimeRouteDecision | None = None
    thread_kind: W3ThreadKind | None = None
    thread_id: str | None = None
    attempt_count: int = Field(default=0, ge=0)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


    @model_validator(mode="after")
    def mode_assets(self):
        if self.running_mode is RunningMode.FULL and (self.w2_final is None or self.policy_set_version is None):
            raise ValueError("FULL W3 route requires W2 and Policy")
        if self.running_mode is RunningMode.LIGHTWEIGHT and (self.w2_final is not None or self.w2_alignment is not None or self.w2_contract_version is not None or self.policy_set_version is not None):
            raise ValueError("LIGHTWEIGHT W3 route forbids W2 and Policy")
        return self


class W3CoverageGapRecord(RuntimeV2Model):
    coverage_gap_id: str = Field(default_factory=lambda: new_runtime_v2_id("w3gap"))
    case_id: str
    w3_case_id: str
    ticker: str
    trading_date: date
    source: SourceMessageEnvelope
    policy_set_version: int = Field(ge=1)
    result: W3CaseResultV3 | W3CaseResult | JsonObject
    daily_status: DailyRecordStatus = DailyRecordStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)


class ArchiveResultBasis(RuntimeV2Model):
    novelty: W1NoveltyVerdict
    novelty_source: Literal["W1", "W3_OPERATIONS"]
    policy_hit: bool
    policy_related: bool
    w3_decision: Literal["NO_TRADE"]


class ArchiveRecord(RuntimeV2Model):
    archive_id: str = Field(default_factory=lambda: new_runtime_v2_id("archive"))
    case_id: str
    ticker: str
    source_message_id: str
    reason: str
    result_basis: ArchiveResultBasis | None = None
    created_at: datetime = Field(default_factory=utc_now)


RuntimeCase.model_rebuild()
TradeRecord.model_rebuild()
O3MaintenanceFeed.model_rebuild()


def strict_json_schema(value: Any) -> Any:
    """Close a Pydantic schema for strict Responses structured output."""

    if isinstance(value, list):
        return [strict_json_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    strict = {key: strict_json_schema(item) for key, item in value.items() if key != "default"}
    properties = strict.get("properties")
    if isinstance(properties, dict):
        strict["additionalProperties"] = False
        strict["required"] = list(properties)
    return strict
