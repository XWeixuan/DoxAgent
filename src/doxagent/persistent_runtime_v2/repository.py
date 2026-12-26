"""Hot-path repositories for Persistent Runtime V2.

SQLite is the authoritative journal. Remote Postgres receives only compact
terminal projections through a transactional outbox implemented separately.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel

from doxagent.control_io import write_lock
from doxagent.w3_timing import observed

from .fencing import FencedConnection
from .schema import (
    ArchiveRecord,
    BadcaseRecord,
    DailyCloseRun,
    DailyRecordStatus,
    PolicyActivationRecord,
    ProvisionalFactDetail,
    RuntimeCase,
    RuntimeEffect,
    RuntimeEffectStatus,
    RuntimeFactCandidate,
    RuntimeModelTurn,
    RuntimeSideEffect,
    SourceMessageEnvelope,
    TradeRecord,
    W3CoverageGapRecord,
    W3RouteCase,
    W3ThreadKind,
    W3ThreadSlot,
    utc_now,
)

T = TypeVar("T", bound=BaseModel)
DailyT = TypeVar("DailyT", TradeRecord, BadcaseRecord, W3CoverageGapRecord)


_write_timeout = ContextVar("runtime_short_write_timeout", default=30)


def retry_sqlite_write(method):
    @wraps(method)
    def run(*args, **kwargs):
        from .journal import retry_write

        token = _write_timeout.set(0.1)
        try:
            return retry_write(lambda: method(*args, **kwargs))
        finally:
            _write_timeout.reset(token)

    return run


class _ClosingSQLiteConnection(FencedConnection):
    """Commit or roll back a context, then release the Windows file handle."""

    def __exit__(
        self,
        exc_type: Any,
        exc_value: Any,
        traceback: Any,
    ) -> Literal[False]:
        try:
            super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()
        return False


class PersistentRuntimeV2Repository(Protocol):
    def list_cases(self, ticker: str) -> list[RuntimeCase]: ...

    def save_case(self, case: RuntimeCase) -> RuntimeCase: ...

    def save_case_with_effects(
        self,
        case: RuntimeCase,
        effects: list[RuntimeEffect],
        w3_case: W3RouteCase | None = None,
    ) -> RuntimeCase: ...

    def get_case(self, case_id: str) -> RuntimeCase | None: ...

    def get_case_by_source(self, source_message_id: str) -> RuntimeCase | None: ...

    def append_turn(self, turn: RuntimeModelTurn) -> RuntimeModelTurn: ...

    def list_turns(self, case_id: str) -> list[RuntimeModelTurn]: ...

    def enqueue_effect(self, effect: RuntimeEffect) -> RuntimeEffect: ...

    def claim_effects(
        self, *, limit: int = 20, exclude_ids: tuple[str, ...] = (), lane: str | None = None
    ) -> list[RuntimeEffect]: ...

    def save_effect(self, effect: RuntimeEffect) -> RuntimeEffect: ...

    def list_effects(self, case_id: str) -> list[RuntimeEffect]: ...

    def allocate_provisional(
        self,
        *,
        ticker: str,
        trading_date: date,
        source_message_id: str,
        candidate_index: int,
        candidate: RuntimeFactCandidate,
        published_max_event_numeric_id: int,
        case_id: str | None = None,
        originating_node: Literal["W1_R3", "W3"] | None = None,
        already_published: bool = False,
    ) -> ProvisionalFactDetail: ...

    def daily_known_index(self, ticker: str, day: date, candidate=None): ...

    def provisional_snapshot_version(self, ticker: str, trading_date: date) -> int: ...

    def list_provisional(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]: ...

    def get_provisional(
        self, ticker: str, trading_date: date, event_ids: list[str]
    ) -> list[ProvisionalFactDetail]: ...

    def save_archive(self, value: ArchiveRecord) -> ArchiveRecord: ...

    def has_trade_for_case(self, case_id: str) -> bool: ...

    def save_trade(self, value: TradeRecord) -> TradeRecord: ...

    def claim_policy_activation(self, value: PolicyActivationRecord) -> bool: ...

    def list_consumed_policy_revisions(self, ticker: str) -> set[tuple[str, str]]: ...

    def save_badcase(self, value: BadcaseRecord) -> BadcaseRecord: ...

    def save_w3_case(self, value: W3RouteCase) -> W3RouteCase: ...

    def get_w3_case(self, case_id: str) -> W3RouteCase | None: ...

    def acquire_w3_slot(
        self,
        *,
        ticker: str,
        case_id: str,
        max_concurrency: int = 5,
        lease_seconds: int = 1200,
    ) -> W3ThreadSlot | None: ...

    def release_w3_slot(
        self,
        slot: W3ThreadSlot,
        *,
        thread_id: str | None = None,
        clear_main_thread: bool = False,
    ) -> None: ...

    def save_w3_coverage_gap(self, value: W3CoverageGapRecord) -> W3CoverageGapRecord: ...

    def list_daily_candidates(
        self, ticker: str, trading_date: date
    ) -> list[ProvisionalFactDetail]: ...

    def list_daily_trades(self, ticker: str, trading_date: date) -> list[TradeRecord]: ...

    def list_daily_badcases(self, ticker: str, trading_date: date) -> list[BadcaseRecord]: ...

    def list_daily_w3_coverage_gaps(
        self, ticker: str, trading_date: date
    ) -> list[W3CoverageGapRecord]: ...

    def get_daily_close(self, ticker: str, trading_date: date) -> DailyCloseRun | None: ...

    def save_daily_close(self, value: DailyCloseRun) -> DailyCloseRun: ...

    def mark_daily_records_processed(
        self,
        *,
        candidate_keys: list[str],
        trade_record_ids: list[str],
        badcase_ids: list[str],
        w3_coverage_gap_ids: list[str],
    ) -> None: ...


class InMemoryPersistentRuntimeV2Repository:
    def __init__(self) -> None:
        self._cases: dict[str, RuntimeCase] = {}
        self._source_cases: dict[str, str] = {}
        self._turns: dict[str, list[RuntimeModelTurn]] = {}
        self._effects: dict[str, RuntimeEffect] = {}
        self._effect_keys: dict[str, str] = {}
        self._provisional: dict[tuple[str, date], list[ProvisionalFactDetail]] = {}
        self._daily_indexes: dict[tuple[str, str], dict] = {}
        self._candidate_keys: dict[str, ProvisionalFactDetail] = {}
        self._counters: dict[tuple[str, date], tuple[int, int]] = {}
        self._archives: dict[str, ArchiveRecord] = {}
        self._trades: dict[str, TradeRecord] = {}
        self._policy_activations: dict[tuple[str, str, str], PolicyActivationRecord] = {}
        self._direction_usage: dict[tuple[str, str, str], dict] = {}
        self._badcases: dict[str, BadcaseRecord] = {}
        self._w3_cases: dict[str, W3RouteCase] = {}
        self._w3_main_threads: dict[str, str] = {}
        self._w3_main_cases: dict[str, str] = {}
        self._w3_slots: dict[str, W3ThreadSlot] = {}
        self._w3_coverage_gaps: dict[str, W3CoverageGapRecord] = {}
        self._daily_closes: dict[tuple[str, date], DailyCloseRun] = {}
        self._processed_candidate_keys: set[str] = set()
        self._lock = threading.RLock()

    def list_cases(self, ticker: str) -> list[RuntimeCase]:
        return [case for case in self._cases.values() if case.ticker == ticker]

    def save_case(self, case: RuntimeCase) -> RuntimeCase:
        with self._lock:
            existing_id = self._source_cases.get(case.source.source_message_id)
            if existing_id is not None and existing_id != case.case_id:
                return self._cases[existing_id]
            self._cases[case.case_id] = case
            self._source_cases[case.source.source_message_id] = case.case_id
            return case

    def save_case_with_effects(
        self,
        case: RuntimeCase,
        effects: list[RuntimeEffect],
        w3_case: W3RouteCase | None = None,
    ) -> RuntimeCase:
        with self._lock:
            saved = self.save_case(case)
            for effect in effects:
                self.enqueue_effect(effect)
            if w3_case is not None:
                self.save_w3_case(w3_case)
            return saved

    def get_case(self, case_id: str) -> RuntimeCase | None:
        with self._lock:
            return self._cases.get(case_id)

    def get_case_by_source(self, source_message_id: str) -> RuntimeCase | None:
        with self._lock:
            case_id = self._source_cases.get(source_message_id)
            return self._cases.get(case_id) if case_id else None

    def append_turn(self, turn: RuntimeModelTurn) -> RuntimeModelTurn:
        with self._lock:
            self._turns.setdefault(turn.case_id, []).append(turn)
        return turn

    def list_turns(self, case_id: str) -> list[RuntimeModelTurn]:
        with self._lock:
            return list(self._turns.get(case_id, []))

    def enqueue_effect(self, effect: RuntimeEffect) -> RuntimeEffect:
        with self._lock:
            existing_id = self._effect_keys.get(effect.idempotency_key)
            if existing_id:
                return self._effects[existing_id]
            self._effects[effect.effect_id] = effect
            self._effect_keys[effect.idempotency_key] = effect.effect_id
            return effect

    def claim_effects(
        self, *, limit: int = 20, exclude_ids: tuple[str, ...] = (), lane: str | None = None
    ) -> list[RuntimeEffect]:
        now = utc_now()
        claimed: list[RuntimeEffect] = []
        with self._lock:
            for effect in sorted(self._effects.values(), key=lambda item: item.created_at):
                case = self._cases.get(effect.case_id)
                realtime = (effect.effect_type in {RuntimeSideEffect.ROUTE_TO_W3,
                            RuntimeSideEffect.W3_POST_DECISION}
                            and (case is None or case.runtime_mode != 'CLOSED'))
                if lane is not None and (lane == 'realtime_w3') != realtime:
                    continue
                if len(claimed) >= limit:
                    break
                if (
                    effect.effect_id in exclude_ids
                    or effect.status
                    not in {
                        RuntimeEffectStatus.PENDING,
                        RuntimeEffectStatus.PENDING_RETRY,
                    }
                    or effect.available_at > now
                ):
                    continue
                running = effect.model_copy(
                    update={"status": RuntimeEffectStatus.RUNNING, "updated_at": now}
                )
                self._effects[effect.effect_id] = running
                claimed.append(running)
        return claimed

    def save_effect(self, effect: RuntimeEffect) -> RuntimeEffect:
        with self._lock:
            self._effects[effect.effect_id] = effect
            self._effect_keys[effect.idempotency_key] = effect.effect_id
        return effect

    def list_effects(self, case_id: str) -> list[RuntimeEffect]:
        with self._lock:
            return [item for item in self._effects.values() if item.case_id == case_id]

    def allocate_provisional(
        self,
        *,
        ticker: str,
        trading_date: date,
        source_message_id: str,
        candidate_index: int,
        candidate: RuntimeFactCandidate,
        published_max_event_numeric_id: int,
        case_id: str | None = None,
        originating_node: Literal["W1_R3", "W3"] | None = None,
        already_published: bool = False,
    ) -> ProvisionalFactDetail:
        identity = _candidate_identity(source_message_id, candidate_index)
        key = (ticker.upper(), trading_date)
        with self._lock:
            existing = self._candidate_keys.get(identity)
            if existing is not None:
                return existing
            next_numeric, snapshot_version = self._counters.get(
                key, (published_max_event_numeric_id + 1, 0)
            )
            snapshot_version += 1
            value = ProvisionalFactDetail(
                provisional_event_id=f"E{next_numeric}",
                case_id=case_id,
                originating_node=originating_node,
                ticker=key[0],
                trading_date=trading_date,
                source_message_id=source_message_id,
                candidate_index=candidate_index,
                candidate=candidate,
                runtime_signature=candidate.signature,
                snapshot_version=snapshot_version,
            )
            self._counters[key] = (next_numeric + 1, snapshot_version)
            self._candidate_keys[identity] = value
            self._provisional.setdefault(key, []).append(value)
            if already_published:
                self._processed_candidate_keys.add(identity)
            return value

    def daily_known_index(self, ticker, day, candidate=None):
        import copy
        key = (ticker.upper(), day.isoformat())
        with self._lock:
            if candidate is not None:
                self._daily_indexes.setdefault(key, copy.deepcopy(candidate))
            return copy.deepcopy(self._daily_indexes.get(key))

    def provisional_snapshot_version(self, ticker: str, trading_date: date) -> int:
        with self._lock:
            return self._counters.get((ticker.upper(), trading_date), (0, 0))[1]

    def list_provisional(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]:
        with self._lock:
            return list(self._provisional.get((ticker.upper(), trading_date), []))

    def get_provisional(
        self, ticker: str, trading_date: date, event_ids: list[str]
    ) -> list[ProvisionalFactDetail]:
        wanted = set(event_ids)
        return [
            item
            for item in self.list_provisional(ticker, trading_date)
            if item.provisional_event_id in wanted
        ]

    def save_archive(self, value: ArchiveRecord) -> ArchiveRecord:
        with self._lock:
            return self._archives.setdefault(value.case_id, value)

    def has_trade_for_case(self, case_id: str) -> bool:
        return case_id in self._trades

    def save_trade(self, value: TradeRecord) -> TradeRecord:
        with self._lock:
            return self._trades.setdefault(value.case_id, value)

    def direction_usage(self, ticker, policy_id, direction):
        with self._lock:
            return dict(
                self._direction_usage.get(
                    (ticker, policy_id, direction),
                    dict(
                        direction=direction, usage_generation=1, consumed=False, consumption_id=None
                    ),
                )
            )

    def save_direction_trade(self, value):
        key = (value.ticker, value.executed_policy_id, value.decision.value)
        with self._lock:
            if value.case_id in self._trades:
                return True
            state = self.direction_usage(*key)
            if state["consumed"] or state["usage_generation"] != value.usage_generation:
                return False
            self._direction_usage[key] = dict(
                state, consumed=True, consumption_id=value.trade_record_id
            )
            self._trades[value.case_id] = value
            return True

    def claim_policy_activation(self, value: PolicyActivationRecord) -> bool:
        key = (value.ticker.upper(), value.policy_id, value.activation_revision)
        with self._lock:
            existing = self._policy_activations.get(key)
            if existing is not None:
                return existing.case_id == value.case_id
            self._policy_activations[key] = value
            return True

    def list_consumed_policy_revisions(self, ticker: str) -> set[tuple[str, str]]:
        key = ticker.upper()
        with self._lock:
            return {
                (policy_id, revision)
                for (record_ticker, policy_id, revision) in self._policy_activations
                if record_ticker == key
            }

    def save_badcase(self, value: BadcaseRecord) -> BadcaseRecord:
        with self._lock:
            return self._badcases.setdefault(value.case_id, value)

    def save_w3_case(self, value: W3RouteCase) -> W3RouteCase:
        with self._lock:
            self._w3_cases[value.case_id] = value
            return value

    def get_w3_case(self, case_id: str) -> W3RouteCase | None:
        with self._lock:
            return self._w3_cases.get(case_id)

    def acquire_w3_slot(
        self,
        *,
        ticker: str,
        case_id: str,
        max_concurrency: int = 5,
        lease_seconds: int = 1200,
    ) -> W3ThreadSlot | None:
        del max_concurrency
        del lease_seconds
        normalized = ticker.upper()
        with self._lock:
            existing = self._w3_slots.get(case_id)
            if existing is not None:
                return existing
            if normalized not in self._w3_main_cases:
                kind = W3ThreadKind.MAIN
                self._w3_main_cases[normalized] = case_id
                thread_id = self._w3_main_threads.get(normalized)
            else:
                kind = W3ThreadKind.FALLBACK
                thread_id = None
            slot = W3ThreadSlot(
                ticker=normalized,
                case_id=case_id,
                kind=kind,
                thread_id=thread_id,
            )
            self._w3_slots[case_id] = slot
            return slot

    def release_w3_slot(
        self,
        slot: W3ThreadSlot,
        *,
        thread_id: str | None = None,
        clear_main_thread: bool = False,
    ) -> None:
        with self._lock:
            self._w3_slots.pop(slot.case_id, None)
            if slot.kind is W3ThreadKind.MAIN:
                self._w3_main_cases.pop(slot.ticker, None)
                if clear_main_thread:
                    self._w3_main_threads.pop(slot.ticker, None)
                elif thread_id:
                    self._w3_main_threads[slot.ticker] = thread_id

    def save_w3_coverage_gap(self, value: W3CoverageGapRecord) -> W3CoverageGapRecord:
        with self._lock:
            return self._w3_coverage_gaps.setdefault(value.case_id, value)

    def list_daily_candidates(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]:
        return [
            item
            for item in self.list_provisional(ticker, trading_date)
            if _candidate_identity(item.source_message_id, item.candidate_index)
            not in self._processed_candidate_keys
        ]

    def list_daily_trades(self, ticker: str, trading_date: date) -> list[TradeRecord]:
        return [
            item
            for item in self._trades.values()
            if item.ticker == ticker.upper()
            and item.trading_date == trading_date
            and item.daily_status is DailyRecordStatus.PENDING
        ]

    def list_daily_badcases(self, ticker: str, trading_date: date) -> list[BadcaseRecord]:
        return [
            item
            for item in self._badcases.values()
            if item.ticker == ticker.upper()
            and item.trading_date == trading_date
            and item.daily_status is DailyRecordStatus.PENDING
        ]

    def list_daily_w3_coverage_gaps(
        self, ticker: str, trading_date: date
    ) -> list[W3CoverageGapRecord]:
        return [
            item
            for item in self._w3_coverage_gaps.values()
            if item.ticker == ticker.upper()
            and item.trading_date == trading_date
            and item.daily_status is DailyRecordStatus.PENDING
        ]

    def get_daily_close(self, ticker: str, trading_date: date) -> DailyCloseRun | None:
        with self._lock:
            return self._daily_closes.get((ticker.upper(), trading_date))

    def save_daily_close(self, value: DailyCloseRun) -> DailyCloseRun:
        with self._lock:
            self._daily_closes[(value.ticker.upper(), value.trading_date)] = value
        return value

    def mark_daily_records_processed(
        self,
        *,
        candidate_keys: list[str],
        trade_record_ids: list[str],
        badcase_ids: list[str],
        w3_coverage_gap_ids: list[str],
    ) -> None:
        with self._lock:
            self._processed_candidate_keys.update(candidate_keys)
            trade_ids = set(trade_record_ids)
            badcase_set = set(badcase_ids)
            self._trades = {
                key: (
                    value.model_copy(update={"daily_status": DailyRecordStatus.PROCESSED})
                    if value.trade_record_id in trade_ids
                    else value
                )
                for key, value in self._trades.items()
            }
            self._badcases = {
                key: (
                    value.model_copy(update={"daily_status": DailyRecordStatus.PROCESSED})
                    if value.badcase_id in badcase_set
                    else value
                )
                for key, value in self._badcases.items()
            }
            gap_ids = set(w3_coverage_gap_ids)
            self._w3_coverage_gaps = {
                key: (
                    value.model_copy(update={"daily_status": DailyRecordStatus.PROCESSED})
                    if value.coverage_gap_id in gap_ids
                    else value
                )
                for key, value in self._w3_coverage_gaps.items()
            }


class SQLitePersistentRuntimeV2Repository:
    @observed('case.pending_fact_read')
    def pending_provisional(self, ticker, *, visible_since=None, visible_at=None):
        # Filter membership in SQL, before NativeContent or model decoding.
        ticker = ticker.upper()
        scope, args = '', [ticker]
        if visible_since is not None:
            from doxagent.semantic_clock import semantic_day
            if visible_at is None:
                raise ValueError('visible_at required with visible_since')
            scope = (' AND c.created_at>=? AND c.created_at<=? '
                     'AND (c.maintenance_period_id IS NOT NULL OR c.trading_date>=?) ')
            args += [visible_since.isoformat(), visible_at.isoformat(), str(semantic_day(visible_since))]
        return self._read_models(
            ProvisionalFactDetail,
            "SELECT payload_json FROM runtime_v2_candidates c "
            "WHERE ticker=? AND daily_status='PENDING' " + scope + "AND NOT EXISTS "
            "(SELECT 1 FROM runtime_v2_admission_exclusions e WHERE e.source_message_id=c.source_message_id) "
            "ORDER BY created_at,candidate_identity", tuple(args))

    def visible_provisional(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]:
        items = self._read_models(
            ProvisionalFactDetail,
            "SELECT payload_json FROM runtime_v2_candidates WHERE ticker=? "
            "AND NOT EXISTS (SELECT 1 FROM runtime_v2_admission_exclusions e WHERE "
            "e.source_message_id=runtime_v2_candidates.source_message_id) "
            "AND trading_date=? "
            "ORDER BY trading_date,created_at,candidate_identity",
            (ticker.upper(), trading_date.isoformat()),
        )
        maximum = max((int(item.provisional_event_id[1:]) for item in items), default=0)
        seen: set[str] = set()
        result = []
        for item in items:
            alias = item.provisional_event_id
            if alias in seen:
                maximum += 1
                alias = f"E{maximum}"
            seen.add(alias)
            result.append(item.model_copy(update={"provisional_event_id": alias}))
        return result

    def list_cases(self, ticker: str) -> list[RuntimeCase]:
        return self._read_models(
            RuntimeCase,
            "SELECT payload_json FROM runtime_v2_cases WHERE ticker=? ORDER BY created_at",
            (ticker.upper(),),
        )

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        from doxagent.v2_read.native_content import NativeContent

        self.content = NativeContent(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=_write_timeout.get(),
            factory=_ClosingSQLiteConnection,
        )
        connection.row_factory = self.content.row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(f"PRAGMA busy_timeout={int(_write_timeout.get() * 1000)}")
        return connection

    @contextmanager
    def _case_writer(self):
        # Open and configure the per-call connection outside the FIFO.
        connection = self._connect()
        with write_lock(self.path), connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runtime_v2_cases (
                    case_id TEXT PRIMARY KEY,
                    source_message_id TEXT NOT NULL UNIQUE,
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    status TEXT NOT NULL,
                    technical_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_cases_status
                    ON runtime_v2_cases(status, updated_at);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_cases_ticker_date
                    ON runtime_v2_cases(ticker, trading_date, created_at);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_cases_maintenance
                    ON runtime_v2_cases(ticker,trading_date,json_extract(payload_json,'$.sweep_id'),case_id);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_cases_sweep
                    ON runtime_v2_cases(ticker,json_extract(payload_json,'$.sweep_id'),case_id);

                CREATE TABLE IF NOT EXISTS runtime_v2_turns (
                    turn_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES runtime_v2_cases(case_id),
                    lane TEXT NOT NULL,
                    round_name TEXT NOT NULL,
                    attempt_number INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    response_id TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(case_id, lane, round_name, attempt_number)
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_turns_case
                    ON runtime_v2_turns(case_id, lane, round_name, attempt_number);

                CREATE TABLE IF NOT EXISTS runtime_v2_effects (
                    effect_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES runtime_v2_cases(case_id),
                    effect_type TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL,
                    available_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_effects_pending
                    ON runtime_v2_effects(status, available_at)
                    WHERE status IN ('PENDING', 'PENDING_RETRY');
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_effects_case_state
                    ON runtime_v2_effects(case_id,status,effect_id);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_effects_running
                    ON runtime_v2_effects(effect_id) WHERE status='RUNNING';

                CREATE TABLE IF NOT EXISTS runtime_v2_w1_daily_indexes (
                    ticker TEXT NOT NULL,
                    semantic_day TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(ticker,semantic_day)
                );
                CREATE TABLE IF NOT EXISTS runtime_v2_provisional_counters (
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    base_max_numeric_id INTEGER NOT NULL,
                    next_numeric_id INTEGER NOT NULL,
                    snapshot_version INTEGER NOT NULL,
                    PRIMARY KEY(ticker, trading_date)
                );
                CREATE TABLE IF NOT EXISTS runtime_v2_candidates (
                    candidate_identity TEXT PRIMARY KEY,
                    provisional_event_id TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    source_message_id TEXT NOT NULL,
                    candidate_index INTEGER NOT NULL,
                    runtime_signature TEXT NOT NULL,
                    daily_status TEXT NOT NULL DEFAULT 'PENDING',
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(ticker, trading_date, provisional_event_id)
                );
                CREATE TABLE IF NOT EXISTS runtime_v2_admission_exclusions (
                    source_message_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_candidates_daily
                    ON runtime_v2_candidates(ticker, trading_date, daily_status, candidate_index);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_candidates_source_daily
                    ON runtime_v2_candidates(source_message_id,daily_status,candidate_identity);

                CREATE TABLE IF NOT EXISTS runtime_v2_archives (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_v2_trade_records (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    daily_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_trade_daily
                    ON runtime_v2_trade_records(ticker, trading_date, daily_status, created_at);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_trade_record_identity
                    ON runtime_v2_trade_records(json_extract(payload_json,'$.trade_record_id'),daily_status);
                CREATE TABLE IF NOT EXISTS runtime_v2_policy_activations (
                    ticker TEXT NOT NULL,
                    policy_id TEXT NOT NULL,
                    activation_revision TEXT NOT NULL,
                    case_id TEXT NOT NULL UNIQUE REFERENCES runtime_v2_cases(case_id),
                    source_message_id TEXT NOT NULL,
                    policy_set_version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    activated_at TEXT NOT NULL,
                    PRIMARY KEY(ticker, policy_id, activation_revision)
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_policy_activation_case
                    ON runtime_v2_policy_activations(case_id);
                CREATE TABLE IF NOT EXISTS runtime_v2_badcases (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    daily_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_badcase_daily
                    ON runtime_v2_badcases(ticker, trading_date, daily_status, created_at);
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_badcase_record_identity
                    ON runtime_v2_badcases(json_extract(payload_json,'$.badcase_id'),daily_status);
                CREATE TABLE IF NOT EXISTS runtime_v2_w3_cases (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    ticker TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_w3_cases_status
                    ON runtime_v2_w3_cases(ticker, status, created_at);
                CREATE TABLE IF NOT EXISTS runtime_v2_w3_thread_bindings (
                    ticker TEXT PRIMARY KEY,
                    main_thread_id TEXT,
                    main_case_id TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_v2_w3_thread_slots (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    ticker TEXT NOT NULL,
                    slot_kind TEXT NOT NULL,
                    acquired_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_w3_slots_ticker
                    ON runtime_v2_w3_thread_slots(ticker, acquired_at);
                CREATE TABLE IF NOT EXISTS runtime_v2_w3_coverage_gaps (
                    case_id TEXT PRIMARY KEY REFERENCES runtime_v2_cases(case_id),
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    daily_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_w3_gap_daily
                    ON runtime_v2_w3_coverage_gaps(
                        ticker, trading_date, daily_status, created_at
                    );
                CREATE INDEX IF NOT EXISTS idx_runtime_v2_gap_record_identity
                    ON runtime_v2_w3_coverage_gaps(json_extract(payload_json,'$.coverage_gap_id'),daily_status);
                CREATE TABLE IF NOT EXISTS runtime_v2_daily_close_runs (
                    ticker TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(ticker, trading_date)
                );
                """
            )
            columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(runtime_v2_w3_cases)")
            }
            if "updated_at" not in columns:
                connection.execute("ALTER TABLE runtime_v2_w3_cases ADD COLUMN updated_at TEXT")
            from .resource_refs import migrate as migrate_resource_refs
            migrate_resource_refs(connection)
            # The standalone/offline repository also allocates Case facts.
            # It shares the existing journal namespace for closing markers.
            connection.execute("CREATE TABLE IF NOT EXISTS runtime_values("
                               "namespace TEXT NOT NULL,key TEXT NOT NULL,payload TEXT NOT NULL,"
                               "PRIMARY KEY(namespace,key))")
            columns = {r[1] for r in connection.execute('PRAGMA table_info(runtime_v2_candidates)')}
            for field in ('maintenance_period_id', 'maintenance_end', 'o2_disposition', 'o2_retry_period_id'):
                if field not in columns:
                    connection.execute(f'ALTER TABLE runtime_v2_candidates ADD COLUMN {field} TEXT')
            connection.execute("CREATE INDEX IF NOT EXISTS runtime_v2_candidates_pending_order "
                               "ON runtime_v2_candidates(ticker,created_at,candidate_identity) "
                               "WHERE daily_status='PENDING'")
            connection.execute("CREATE INDEX IF NOT EXISTS runtime_o2_fresh ON runtime_v2_candidates "
                               "(ticker,maintenance_period_id,created_at,candidate_identity) "
                               "WHERE daily_status='PENDING' AND o2_disposition IS NULL")
            connection.execute("CREATE INDEX IF NOT EXISTS runtime_o2_retry ON runtime_v2_candidates "
                               "(ticker,o2_retry_period_id,created_at,candidate_identity) "
                               "WHERE daily_status='PENDING' AND o2_disposition='RETRY_PENDING'")

    def o2_bridge_headers(self, ticker, *, limit=100):
        with self._connect() as db:
            return [(r[0],r[1]) for r in db.execute(
                "SELECT candidate_identity,o2_disposition FROM runtime_v2_candidates "
                "WHERE ticker=? AND daily_status='PENDING' AND o2_disposition IN ('PUBLISHED_FACT','DUPLICATE_FACT') "
                "ORDER BY created_at,candidate_identity LIMIT ?",(ticker,limit))]

    def expired_o2_candidates(self, ticker, before, *, limit=100):
        with self._connect() as db:
            fresh=db.execute("SELECT candidate_identity FROM runtime_v2_candidates INDEXED BY runtime_o2_fresh "
                             "WHERE ticker=? AND daily_status='PENDING' AND o2_disposition IS NULL "
                             "AND maintenance_period_id<? LIMIT ?",(ticker,before,limit)).fetchall()
            legacy=db.execute("SELECT candidate_identity FROM runtime_v2_candidates INDEXED BY runtime_o2_fresh "
                              "WHERE ticker=? AND daily_status='PENDING' AND o2_disposition IS NULL "
                              "AND maintenance_period_id IS NULL AND created_at<? LIMIT ?",(ticker,before,limit)).fetchall()
            retries=db.execute("SELECT candidate_identity FROM runtime_v2_candidates INDEXED BY runtime_o2_retry "
                               "WHERE ticker=? AND daily_status='PENDING' AND o2_disposition='RETRY_PENDING' "
                               "AND o2_retry_period_id<? LIMIT ?",(ticker,before,limit)).fetchall()
        return [r[0] for r in fresh+retries+legacy][:limit]

    def settle_o2_outcomes(self, outcomes, *, retry_period=None, activate=False):
        """Small scalar batches; published facts remain a bridge until activation."""
        if not outcomes:return
        with write_lock(self.path), self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for identity, disposition in outcomes.items():
                if disposition not in {'PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID','RETRY_PENDING'}:
                    raise ValueError('invalid O2 disposition')
                processed = disposition == 'DROP_INVALID' or (activate and disposition != 'RETRY_PENDING')
                db.execute("UPDATE runtime_v2_candidates SET o2_disposition=?,o2_retry_period_id=?,"
                           "daily_status=? WHERE candidate_identity=? AND daily_status='PENDING' "
                           "AND (o2_disposition IS NULL OR o2_disposition='RETRY_PENDING' OR o2_disposition=?)",
                           (disposition, retry_period if disposition=='RETRY_PENDING' else None,
                            'PROCESSED' if processed else 'PENDING',identity,disposition))

    def save_admitted_case(self, case, control):
        return self.save_case(case, admission=lambda db: control.admit_in_transaction(
            db, case.case_id, case.ticker,
            case.source.eligibility_at or case.source.message_bus_event_time,
            origin_identity=f"inbox:{case.ticker}:{case.source.source_message_id}"))

    @retry_sqlite_write
    def save_case(self, case: RuntimeCase, *, admission=None) -> RuntimeCase:
        # v6 R3 commits its immutable extraction independently of W3. Completion
        # and recovery may save an older snapshot; preserve already stored facts
        # in SQL rather than read/merge a second time outside the transaction.
        payload = self.content.encode(case.model_dump(mode="json"), split=("frozen_inputs",))
        with self._case_writer() as connection:
            existing = connection.execute(
                "SELECT case_id FROM runtime_v2_cases WHERE source_message_id = ?",
                (case.source.source_message_id,),
            ).fetchone()
            conflicting = existing is not None and existing[0] != case.case_id
            if not conflicting:
                if admission is not None:
                    admission(connection)
                connection.execute(
                    """
                    INSERT INTO runtime_v2_cases
                        (case_id, source_message_id, ticker, trading_date, status,
                         technical_status, payload_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO UPDATE SET
                        status=excluded.status,
                        technical_status=excluded.technical_status,
                        payload_json=CASE
                            WHEN json_extract(excluded.payload_json,'$.w3_contract_version')='persistent-runtime.w3.v6'
                            AND json_extract(runtime_v2_cases.payload_json,'$.w1_extraction') IS NOT NULL
                            THEN json_set(excluded.payload_json,'$.w1_extraction',
                                json_extract(runtime_v2_cases.payload_json,'$.w1_extraction'))
                            ELSE excluded.payload_json END,
                        updated_at=excluded.updated_at
                    """,
                    (
                        case.case_id,
                        case.source.source_message_id,
                        case.ticker,
                        case.trading_date.isoformat(),
                        case.status.value,
                        case.technical_status.value,
                        payload,
                        case.created_at.isoformat(),
                        case.updated_at.isoformat(),
                    ),
                )
                from .resource_refs import save_reader
                save_reader(connection, case)
        if conflicting:
            return self.get_case(existing[0])
        return case

    @retry_sqlite_write
    def save_case_with_effects(
        self,
        case: RuntimeCase,
        effects: list[RuntimeEffect],
        w3_case: W3RouteCase | None = None,
    ) -> RuntimeCase:
        payload = self.content.encode(case.model_dump(mode="json"), split=("frozen_inputs",))
        effect_payloads = {
            e.effect_id: self.content.encode(e.model_dump(mode="json")) for e in effects
        }
        w3_payload = (
            self.content.encode(w3_case.model_dump(mode="json")) if w3_case is not None else None
        )
        with self._case_writer() as connection:
            connection.execute(
                """
                INSERT INTO runtime_v2_cases
                    (case_id,source_message_id,ticker,trading_date,status,technical_status,
                     payload_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(case_id) DO UPDATE SET
                    status=excluded.status,
                    technical_status=excluded.technical_status,
                    payload_json=CASE
                        WHEN json_extract(excluded.payload_json,'$.w3_contract_version')='persistent-runtime.w3.v6'
                        AND json_extract(runtime_v2_cases.payload_json,'$.w1_extraction') IS NOT NULL
                        THEN json_set(excluded.payload_json,'$.w1_extraction',
                            json_extract(runtime_v2_cases.payload_json,'$.w1_extraction'))
                        ELSE excluded.payload_json END,
                    updated_at=excluded.updated_at
                """,
                (
                    case.case_id,
                    case.source.source_message_id,
                    case.ticker,
                    case.trading_date.isoformat(),
                    case.status.value,
                    case.technical_status.value,
                    payload,
                    case.created_at.isoformat(),
                    case.updated_at.isoformat(),
                ),
            )
            for effect in effects:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO runtime_v2_effects
                        (effect_id,case_id,effect_type,idempotency_key,status,attempt_count,
                         available_at,payload_json,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        effect.effect_id,
                        effect.case_id,
                        effect.effect_type.value,
                        effect.idempotency_key,
                        effect.status.value,
                        effect.attempt_count,
                        effect.available_at.isoformat(),
                        effect_payloads[effect.effect_id],
                        effect.updated_at.isoformat(),
                    ),
                )
            if w3_case is not None:
                connection.execute(
                    """
                    INSERT INTO runtime_v2_w3_cases
                        (case_id,ticker,status,payload_json,created_at,updated_at)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(case_id) DO NOTHING
                    """,
                    (
                        w3_case.case_id,
                        w3_case.ticker,
                        w3_case.status.value,
                        w3_payload,
                        w3_case.created_at.isoformat(),
                        w3_case.updated_at.isoformat(),
                    ),
                )
            from .resource_refs import save_reader
            save_reader(connection, case)
        return case

    @observed('case.read')
    def get_case(self, case_id: str) -> RuntimeCase | None:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT payload_json FROM runtime_v2_cases WHERE case_id = ?", (case_id,)).fetchone()
        if not row:
            return None
        raw = row[0]
        if '$doxagent_content_v1' in raw or '$doxagent_definition_v4' in raw:
            # Native expansion already produces a JSON-shaped Python value.
            # Avoid serializing all frozen research only to parse it again.
            return RuntimeCase.model_validate(self.content.decode(json.loads(raw)))
        return RuntimeCase.model_validate_json(raw)

    def get_case_by_source(self, source_message_id: str) -> RuntimeCase | None:
        return self._read_model(
            RuntimeCase,
            "SELECT payload_json FROM runtime_v2_cases WHERE source_message_id = ?",
            (source_message_id,),
        )

    def completed_w3_projection_payload(self, case_id: str):
        """Only terminal view fields; do not hydrate frozen research to notify."""
        from .w3_contracts import TWO_PHASE_CONTRACTS
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT c.case_id,c.ticker,c.trading_date,c.status case_status,c.technical_status,"
                "coalesce(json_extract(c.payload_json,'$.resolved_route.primary_route'),"
                "json_extract(c.payload_json,'$.route.primary_route')) primary_route,"
                "json_extract(c.payload_json,'$.route.primary_route') initial_route,"
                "json_extract(c.payload_json,'$.resolved_route.primary_route') resolved_route,"
                "(json_extract(c.payload_json,'$.w3_result') IS NOT NULL OR "
                "json_extract(c.payload_json,'$.w3_trade_decision') IS NOT NULL) w3_resolved,"
                "json_extract(c.payload_json,'$.version_pin.event_library_version') event_library_version,"
                "json_extract(c.payload_json,'$.version_pin.policy_set_version') policy_set_version,"
                "json_extract(c.payload_json,'$.hot_path_latency_ms') hot_path_latency_ms,"
                "coalesce(json_extract(c.payload_json,'$.updated_at'),c.updated_at) updated_at,"
                "(SELECT count(*) FROM runtime_v2_turns t WHERE t.case_id=c.case_id) model_turn_count "
                "FROM runtime_v2_cases c WHERE c.case_id=? AND c.status='COMPLETED' "
                "AND c.technical_status='OK' AND json_extract(c.payload_json,'$.completed_at') IS NOT NULL "
                "AND json_extract(c.payload_json,'$.decision_completed_at') IS NOT NULL "
                "AND json_extract(c.payload_json,'$.w3_contract_version') IN ("+
                ','.join('?' for _ in TWO_PHASE_CONTRACTS)+')',
                (case_id,*TWO_PHASE_CONTRACTS),
            ).fetchone()
        return dict(row) if row else None

    def get_case_source(self, source_message_id: str) -> SourceMessageEnvelope | None:
        # O2 needs publication time/source identity, never the frozen research pack.
        return self._read_model(
            SourceMessageEnvelope,
            "SELECT json_extract(payload_json,'$.source') AS payload_json "
            "FROM runtime_v2_cases WHERE source_message_id=?",
            (source_message_id,),
        )

    def get_case_sweep_id(self, case_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT json_extract(payload_json,'$.sweep_id') FROM runtime_v2_cases "
                "WHERE case_id=?", (case_id,),
            ).fetchone()
        return row[0] if row else None

    @retry_sqlite_write
    def append_turn(self, turn: RuntimeModelTurn) -> RuntimeModelTurn:
        encoded_payload = self.content.encode(turn.model_dump(mode="json"))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO runtime_v2_turns
                    (turn_id, case_id, lane, round_name, attempt_number, status,
                     response_id, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, lane, round_name, attempt_number) DO UPDATE SET
                    status=excluded.status,
                    response_id=excluded.response_id,
                    payload_json=excluded.payload_json
                """,
                (
                    turn.turn_id,
                    turn.case_id,
                    turn.lane,
                    turn.round_name,
                    turn.attempt_number,
                    turn.status.value,
                    turn.response_id,
                    encoded_payload,
                    turn.created_at.isoformat(),
                ),
            )
        return turn

    def list_round_turns(self, case_id, lane, round_name):
        return self._read_models(RuntimeModelTurn,
            "SELECT payload_json FROM runtime_v2_turns WHERE case_id=? AND lane=? AND round_name=? "
            "ORDER BY created_at,attempt_number", (case_id,lane,round_name))

    def list_turns(self, case_id: str) -> list[RuntimeModelTurn]:
        return self._read_models(
            RuntimeModelTurn,
            "SELECT payload_json FROM runtime_v2_turns "
            "WHERE case_id = ? ORDER BY created_at, lane, round_name, attempt_number",
            (case_id,),
        )

    def enqueue_effect(self, effect: RuntimeEffect) -> RuntimeEffect:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM runtime_v2_effects WHERE idempotency_key = ?",
                (effect.idempotency_key,),
            ).fetchone()
            if row is not None:
                return RuntimeEffect.model_validate_json(row[0])
            connection.execute(
                """
                INSERT INTO runtime_v2_effects
                    (effect_id, case_id, effect_type, idempotency_key, status,
                     attempt_count, available_at, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    effect.effect_id,
                    effect.case_id,
                    effect.effect_type.value,
                    effect.idempotency_key,
                    effect.status.value,
                    effect.attempt_count,
                    effect.available_at.isoformat(),
                    self.content.encode(effect.model_dump(mode="json")),
                    effect.updated_at.isoformat(),
                ),
            )
        return effect

    @retry_sqlite_write
    def claim_effects(
        self, *, limit: int = 20, exclude_ids: tuple[str, ...] = (), lane: str | None = None
    ) -> list[RuntimeEffect]:
        if limit < 1:
            return []
        now = utc_now()
        exclusions = (
            " AND effect_id NOT IN (" + ",".join("?" for _ in exclude_ids) + ")"
            if exclude_ids else ""
        )
        if lane is not None:
            realtime = ("(effect_type IN ('route_to_w3','w3_post_decision') AND "
                        "coalesce((SELECT json_extract(c.payload_json,'$.runtime_mode') "
                        "FROM runtime_v2_cases c WHERE c.case_id=runtime_v2_effects.case_id),'REALTIME')!='CLOSED')")
            exclusions += ' AND ' + (realtime if lane == 'realtime_w3' else 'NOT ' + realtime)
        def select_due(db):
            switch_filter = ""
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='v2_operations'").fetchone():
                switch_filter = " AND NOT EXISTS (SELECT 1 FROM v2_operations o JOIN runtime_v2_cases c ON c.ticker=o.ticker WHERE c.case_id=runtime_v2_effects.case_id AND o.state IN ('ACCEPTED','RUNNING') AND json_extract(o.payload,'$.kind')='RESTART' AND json_extract(o.payload,'$.body.running_mode')='LIGHTWEIGHT')"
            pending = db.execute(
                "SELECT effect_id,available_at,rowid AS sequence FROM runtime_v2_effects "
                "INDEXED BY idx_runtime_v2_effects_pending "
                "WHERE status IN ('PENDING','PENDING_RETRY') AND available_at<=? "
                + exclusions + switch_filter + " ORDER BY available_at,rowid LIMIT ?",
                (now.isoformat(), *exclude_ids, limit),
            ).fetchall()
            expired = db.execute(
                "SELECT effect_id,available_at,rowid AS sequence FROM runtime_v2_effects "
                "INDEXED BY idx_runtime_v2_effects_running "
                "WHERE status='RUNNING' AND (json_extract(payload_json,'$.lease_until')<=? "
                "OR (json_extract(payload_json,'$.lease_until') IS NULL AND updated_at<=?)) "
                + exclusions + switch_filter + " ORDER BY available_at,rowid LIMIT ?",
                (
                    now.isoformat(),
                    (now - timedelta(seconds=120)).isoformat(),
                    *exclude_ids,
                    limit,
                ),
            ).fetchall()
            return pending, expired
        with self._connect() as probe:
            pending, expired = select_due(probe)
        if not pending and not expired:
            return []
        with write_lock(self.path), self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            pending, expired = select_due(db)
            # The top N of each disjoint active set contains the global top N.
            # Never scan terminal history while holding the business writer.
            rows = sorted(
                [*pending, *expired], key=lambda row: (row["available_at"], row["sequence"])
            )[:limit]
            payloads = []
            for row in rows:
                db.execute(
                    "UPDATE runtime_v2_effects SET status='RUNNING',updated_at=?,"
                    "payload_json=json_set(payload_json,'$.status','RUNNING','$.updated_at',?,"
                    "'$.lease_token',coalesce(json_extract(payload_json,'$.lease_token'),0)+1,"
                    "'$.lease_until',?) WHERE effect_id=?",
                    (
                        now.isoformat(),
                        now.isoformat(),
                        (now + timedelta(seconds=120)).isoformat(),
                        row[0],
                    ),
                )
                payloads.append(
                    db.execute(
                        "SELECT payload_json AS raw_json FROM runtime_v2_effects WHERE effect_id=?",
                        (row[0],),
                    ).fetchone()[0]
                )
        return [RuntimeEffect.model_validate_json(self.content.text(raw)) for raw in payloads]

    @retry_sqlite_write
    def reconcile_provider_waits(self, *, limit=100):
        """Clear only obsolete provider deadlines, using existing pending indexes."""
        now = utc_now().isoformat()
        # Healthy pumps never acquire the writer for an empty reconciliation.
        with self._connect() as db:
            pending = db.execute(
                "SELECT 1 FROM runtime_v2_effects INDEXED BY idx_runtime_v2_effects_pending "
                "WHERE status IN ('PENDING','PENDING_RETRY') AND status='PENDING_RETRY' "
                "AND available_at>? AND effect_type IN ('route_to_w3','w3_post_decision') "
                "AND (json_extract(payload_json,'$.payload.provider_wait.reason')='usage_limit' "
                "OR json_extract(payload_json,'$.last_error') LIKE 'Codex provider paused%' "
                "OR json_extract(payload_json,'$.last_error') LIKE 'Codex quota recovery probe%') LIMIT 1",
                (now,)).fetchone()
        if not pending:
            return 0
        with write_lock(self.path), self._connect() as db:
            row = db.execute("SELECT payload FROM runtime_values WHERE namespace='w3_provider_pause' "
                             "AND key='codex'").fetchone()
            pause = json.loads(row[0]) if row else {}
            active = (pause.get('code') != 'provider_rate_limited'
                      and (pause.get('probe_until') or pause.get('until') or '') > now)
            rows = db.execute(
                "SELECT effect_id,payload_json FROM runtime_v2_effects INDEXED BY idx_runtime_v2_effects_pending "
                "WHERE status IN ('PENDING','PENDING_RETRY') AND status='PENDING_RETRY' AND available_at>? "
                "AND effect_type IN ('route_to_w3','w3_post_decision') AND ("
                "json_extract(payload_json,'$.payload.provider_wait.reason')='usage_limit' "
                "OR (json_extract(payload_json,'$.payload.provider_wait') IS NULL AND "
                "(json_extract(payload_json,'$.last_error') LIKE 'Codex provider paused%' "
                "OR json_extract(payload_json,'$.last_error') LIKE 'Codex quota recovery probe%'))) "
                "AND (json_extract(payload_json,'$.payload.provider_wait') IS NULL OR ?=0 "
                "OR coalesce(json_extract(payload_json,'$.payload.provider_wait.pause_job_id'),'')<>?) "
                "LIMIT ?", (now,int(active),pause.get('job_id',''),limit)).fetchall()
            changed = 0
            for identity, raw in rows:
                value = json.loads(raw)
                waiting = value.get('payload',{}).get('provider_wait')
                if waiting and active and waiting.get('pause_job_id') == pause.get('job_id'):
                    continue
                db.execute("UPDATE runtime_v2_effects SET available_at=?,payload_json="
                           "json_set(payload_json,'$.available_at',?) WHERE effect_id=? "
                           "AND status='PENDING_RETRY'",(now,now,identity))
                changed += 1
            return changed

    @retry_sqlite_write
    def renew_effects(self, effects: tuple[RuntimeEffect, ...]) -> tuple[str, ...]:
        if not effects:
            return ()
        now = utc_now()
        until = (now + timedelta(seconds=120)).isoformat()
        lost = []
        with write_lock(self.path), self._connect() as db:
            for effect in effects:
                changed = db.execute(
                    "UPDATE runtime_v2_effects SET updated_at=?,payload_json=json_set(payload_json,"
                    "'$.updated_at',?,'$.lease_until',?) WHERE effect_id=? AND status='RUNNING' "
                    "AND json_extract(payload_json,'$.lease_token')=? "
                    "AND json_extract(payload_json,'$.lease_until')>?",
                    (now.isoformat(), now.isoformat(), until, effect.effect_id,
                     effect.lease_token, now.isoformat()),
                ).rowcount
                if not changed:
                    lost.append(effect.effect_id)
        return tuple(lost)

    @retry_sqlite_write
    def renew_effect(self, effect: RuntimeEffect) -> None:
        from .journal import LeaseLost

        now = utc_now()
        with write_lock(self.path), self._connect() as db:
            changed = db.execute(
                "UPDATE runtime_v2_effects SET updated_at=?,payload_json=json_set(payload_json,"
                "'$.updated_at',?,'$.lease_until',?) WHERE effect_id=? AND status='RUNNING' "
                "AND json_extract(payload_json,'$.lease_token')=? AND json_extract(payload_json,'$.lease_until')>?",
                (
                    now.isoformat(),
                    now.isoformat(),
                    (now + timedelta(seconds=120)).isoformat(),
                    effect.effect_id,
                    effect.lease_token,
                    now.isoformat(),
                ),
            ).rowcount
            if not changed:
                raise LeaseLost("effect lease lost")

    @observed('effect.save')
    @retry_sqlite_write
    def save_effect(self, effect: RuntimeEffect) -> RuntimeEffect:
        encoded_payload = self.content.encode(effect.model_dump(mode="json"))
        with self._case_writer() as connection:
            old = connection.execute(
                "SELECT status,json_extract(payload_json,'$.lease_token'),json_extract(payload_json,'$.lease_until') "
                "FROM runtime_v2_effects WHERE effect_id=?",
                (effect.effect_id,),
            ).fetchone()
            if old and (
                old[1] != effect.lease_token
                or (
                    effect.lease_token
                    and (
                        old[0] != "RUNNING"
                        or not old[2]
                        or datetime.fromisoformat(old[2]) <= utc_now()
                    )
                )
            ):
                from .journal import LeaseLost

                raise LeaseLost("effect lease lost")
            connection.execute(
                """
                UPDATE runtime_v2_effects SET
                    status=?, attempt_count=?, available_at=?, payload_json=?, updated_at=?
                WHERE effect_id=?
                """,
                (
                    effect.status.value,
                    effect.attempt_count,
                    effect.available_at.isoformat(),
                    encoded_payload,
                    effect.updated_at.isoformat(),
                    effect.effect_id,
                ),
            )
            if effect.status is RuntimeEffectStatus.COMPLETED and effect.effect_type in {
                RuntimeSideEffect.ROUTE_TO_W3, RuntimeSideEffect.W3_POST_DECISION
            }:
                from .w3_contracts import TWO_PHASE_CONTRACTS
                # Same completion rule as Service, in the Effect's existing
                # transaction. Patch current scalar fields; never rewrite an
                # expanded stale Case over a concurrent Operations result.
                connection.execute(
                    "UPDATE runtime_v2_cases SET status='COMPLETED',technical_status='OK',"
                    "payload_json=json_set(payload_json,'$.status','COMPLETED','$.technical_status','OK',"
                    "'$.completed_at',coalesce(json_extract(payload_json,'$.completed_at'),"
                    "json_extract(payload_json,'$.decision_completed_at'))) "
                    "WHERE case_id=? AND json_extract(payload_json,'$.w3_contract_version') IN ("+
                    ','.join('?' for _ in TWO_PHASE_CONTRACTS)+") "
                    "AND json_extract(payload_json,'$.decision_completed_at') IS NOT NULL "
                    "AND (status!='COMPLETED' OR technical_status!='OK' "
                    "OR json_extract(payload_json,'$.completed_at') IS NULL)",
                    (effect.case_id, *TWO_PHASE_CONTRACTS),
                )
        return effect

    def list_effects(self, case_id: str) -> list[RuntimeEffect]:
        return self._read_models(
            RuntimeEffect,
            "SELECT payload_json FROM runtime_v2_effects WHERE case_id=? ORDER BY rowid",
            (case_id,),
        )

    def allocate_provisional(
        self,
        *,
        ticker: str,
        trading_date: date,
        source_message_id: str,
        candidate_index: int,
        candidate: RuntimeFactCandidate,
        published_max_event_numeric_id: int,
        case_id: str | None = None,
        originating_node: Literal["W1_R3", "W3"] | None = None,
        already_published: bool = False,
    ) -> ProvisionalFactDetail:
        prepared = self.prepare_provisional(
            ticker=ticker, trading_date=trading_date, source_message_id=source_message_id,
            candidate_index=candidate_index, candidate=candidate,
            published_max_event_numeric_id=published_max_event_numeric_id,
            case_id=case_id, originating_node=originating_node,
            already_published=already_published,
        )
        with write_lock(self.path), self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            payload = self.allocate_provisional_in_transaction(connection, prepared)
        # Native expansion and model validation never occupy the SQL writer.
        return ProvisionalFactDetail.model_validate(self.content.decode(payload))

    def prepared_known_index(self, identity, candidate=None):
        payload = self.content.encode(candidate) if candidate is not None else None
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='runtime_values'").fetchone()
            if not exists and payload is None:
                return None
            if payload is not None:
                db.execute("CREATE TABLE IF NOT EXISTS runtime_values(namespace TEXT,key TEXT,payload TEXT NOT NULL,PRIMARY KEY(namespace,key))")
                db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w1_prepared_index',?,?)", (identity, payload))
            row = db.execute("SELECT payload FROM runtime_values WHERE namespace='w1_prepared_index' AND key=?", (identity,)).fetchone()
        return json.loads(self.content.text(row[0])) if row else None

    def library_bridge_applied(self, identity):
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='runtime_values'").fetchone():
                return False
            return db.execute("SELECT 1 FROM runtime_values WHERE namespace='w1_library_bridge' AND key=?",
                              (identity,)).fetchone() is not None

    def apply_library_bridge(self, identity, items):
        prepared = [self.prepare_provisional(**item) for item in items]
        with write_lock(self.path), self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS runtime_values(namespace TEXT NOT NULL,key TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(namespace,key))")
            if db.execute("SELECT 1 FROM runtime_values WHERE namespace='w1_library_bridge' AND key=?", (identity,)).fetchone():
                return
            for item in prepared:
                self.allocate_provisional_in_transaction(db, item)
            db.execute("INSERT INTO runtime_values VALUES('w1_library_bridge',?,'true')", (identity,))

    def prepare_provisional(
        self, *, ticker, trading_date, source_message_id, candidate_index, candidate,
        published_max_event_numeric_id, case_id=None, originating_node=None,
        already_published=False,
    ):
        from .fact_periods import warm, period
        warm(utc_now().year)  # Calendar construction stays outside the fenced writer.
        with self._connect() as db:
            maintenance_period = period(db, utc_now())
        value = ProvisionalFactDetail(
            provisional_event_id="E1", snapshot_version=1, ticker=ticker.upper(),
            trading_date=trading_date, source_message_id=source_message_id,
            candidate_index=candidate_index, candidate=candidate,
            runtime_signature=candidate.signature, case_id=case_id,
            originating_node=originating_node,
        )
        return dict(
            maintenance_period=maintenance_period,
            maximum=published_max_event_numeric_id,
            identity=_candidate_identity(source_message_id, candidate_index),
            daily_status="PROCESSED" if already_published else "PENDING",
            payload=json.loads(self.content.encode(value.model_dump(mode="json"))),
        )

    def allocate_provisional_in_transaction(self, connection, prepared):
        """Caller owns the fenced transaction; only scalar metadata/SQL here."""
        payload = dict(prepared['payload'])
        key, day, identity = payload['ticker'], payload['trading_date'], prepared['identity']
        existing = connection.execute(
            "SELECT payload_json AS raw_candidate_json FROM runtime_v2_candidates WHERE candidate_identity=?",
            (identity,),
        ).fetchone()
        if existing is not None:
            return json.loads(existing[0])
        from .normal_o2 import provisional_day
        inserted_at = utc_now()
        from .fact_periods import period
        start, end = prepared.get('maintenance_period') or period(connection, inserted_at)
        if not start <= inserted_at < end:
            start, end = period(connection, inserted_at)
        payload.update(maintenance_period_id=start.isoformat(), maintenance_end=end.isoformat())
        day, boundary_ref = provisional_day(connection, payload, prepared, inserted_at)
        if boundary_ref:
            payload.update(origin_trading_date=payload['trading_date'], boundary_ref=boundary_ref,
                           trading_date=day)
        counter = connection.execute(
            "SELECT next_numeric_id,snapshot_version FROM runtime_v2_provisional_counters "
            "WHERE ticker=? AND trading_date=?", (key, day),
        ).fetchone()
        if counter is None:
            number, version = prepared['maximum'] + 1, 1
            connection.execute(
                "INSERT INTO runtime_v2_provisional_counters "
                "(ticker,trading_date,base_max_numeric_id,next_numeric_id,snapshot_version) VALUES(?,?,?,?,?)",
                (key, day, prepared['maximum'], number + 1, version),
            )
        else:
            number, version = int(counter[0]), int(counter[1]) + 1
            connection.execute(
                "UPDATE runtime_v2_provisional_counters SET next_numeric_id=?,snapshot_version=? "
                "WHERE ticker=? AND trading_date=?", (number + 1, version, key, day),
            )
        payload.update(provisional_event_id=f'E{number}', snapshot_version=version,
                       created_at=inserted_at.isoformat())
        connection.execute(
            "INSERT INTO runtime_v2_candidates "
            "(candidate_identity,provisional_event_id,ticker,trading_date,source_message_id,"
            "candidate_index,runtime_signature,daily_status,payload_json,created_at,"
            "maintenance_period_id,maintenance_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (identity, payload['provisional_event_id'], key, day, payload['source_message_id'],
             payload['candidate_index'], payload['runtime_signature'], prepared['daily_status'],
             json.dumps(payload,ensure_ascii=False,separators=(',',':'),sort_keys=True), payload['created_at'],
             payload['maintenance_period_id'], payload['maintenance_end']),
        )
        return payload

    @retry_sqlite_write
    def daily_known_index(self, ticker, day, candidate=None):
        day_key = day.isoformat() if hasattr(day, 'isoformat') else str(day)
        # Compile and encode before the short insert-if-absent transaction.
        payload = self.content.encode(candidate) if candidate is not None else None
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            if payload is not None:
                db.execute("INSERT OR IGNORE INTO runtime_v2_w1_daily_indexes "
                           "(ticker,semantic_day,payload_json) VALUES(?,?,?)",
                           (ticker.upper(), day_key, payload))
            row = db.execute("SELECT payload_json FROM runtime_v2_w1_daily_indexes "
                             "WHERE ticker=? AND semantic_day=?",
                             (ticker.upper(), day_key)).fetchone()
        return json.loads(self.content.text(row[0])) if row else None

    def provisional_snapshot_version(self, ticker: str, trading_date: date) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT snapshot_version FROM runtime_v2_provisional_counters "
                "WHERE ticker=? AND trading_date=?",
                (ticker.upper(), trading_date.isoformat()),
            ).fetchone()
        return int(row[0]) if row else 0

    def list_provisional(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]:
        return self._read_models(
            ProvisionalFactDetail,
            "SELECT payload_json FROM runtime_v2_candidates "
            "WHERE ticker=? AND trading_date=? "
            "AND NOT EXISTS (SELECT 1 FROM runtime_v2_admission_exclusions e WHERE "
            "e.source_message_id=runtime_v2_candidates.source_message_id) "
            "ORDER BY CAST(SUBSTR(provisional_event_id, 2) AS INTEGER)",
            (ticker.upper(), trading_date.isoformat()),
        )

    def get_provisional(
        self, ticker: str, trading_date: date, event_ids: list[str]
    ) -> list[ProvisionalFactDetail]:
        wanted = set(event_ids)
        return [
            item
            for item in self.list_provisional(ticker, trading_date)
            if item.provisional_event_id in wanted
        ]

    def save_archive_in_transaction(self, db, value: ArchiveRecord, prepared: str):
        """Caller owns fencing/commit; encode NativeContent before entering its write lock."""
        db.execute(
            "INSERT OR IGNORE INTO runtime_v2_archives(case_id,payload_json,created_at) VALUES(?,?,?)",
            (value.case_id, prepared, value.created_at.isoformat()),
        )

    def save_archive(self, value: ArchiveRecord) -> ArchiveRecord:
        return self._insert_case_record("runtime_v2_archives", value, value.case_id)

    def has_trade_for_case(self, case_id: str) -> bool:
        with self._connect() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM runtime_v2_trade_records WHERE case_id=? LIMIT 1", (case_id,)
                ).fetchone()
                is not None
            )

    def save_trade(self, value: TradeRecord) -> TradeRecord:
        return self._insert_daily_record("runtime_v2_trade_records", value)

    def claim_policy_activation(self, value: PolicyActivationRecord) -> bool:
        encoded = self.content.encode(value.model_dump(mode="json"))
        with write_lock(self.path), self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT OR IGNORE INTO runtime_v2_policy_activations(
                    ticker,policy_id,activation_revision,case_id,source_message_id,
                    policy_set_version,payload_json,activated_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    value.ticker.upper(),
                    value.policy_id,
                    value.activation_revision,
                    value.case_id,
                    value.source_message_id,
                    value.policy_set_version,
                    encoded,
                    value.activated_at.isoformat(),
                ),
            )
            row = connection.execute(
                "SELECT case_id FROM runtime_v2_policy_activations "
                "WHERE ticker=? AND policy_id=? AND activation_revision=?",
                (value.ticker.upper(), value.policy_id, value.activation_revision),
            ).fetchone()
            connection.commit()
        return row is not None and str(row[0]) == value.case_id

    def list_consumed_policy_revisions(self, ticker: str) -> set[tuple[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT policy_id,activation_revision FROM runtime_v2_policy_activations "
                "WHERE ticker=?",
                (ticker.upper(),),
            ).fetchall()
        return {(str(row[0]), str(row[1])) for row in rows}

    def save_badcase(self, value: BadcaseRecord) -> BadcaseRecord:
        return self._insert_daily_record("runtime_v2_badcases", value)

    @retry_sqlite_write
    def save_w3_case(self, value: W3RouteCase) -> W3RouteCase:
        encoded_payload = self.content.encode(value.model_dump(mode="json"))
        with write_lock(self.path), self._connect() as connection:
            self.save_w3_case_in_transaction(connection, value, encoded_payload)
        return value

    def save_w3_case_in_transaction(self, connection, value, encoded_payload):
        connection.execute(
                """
                INSERT INTO runtime_v2_w3_cases
                    (case_id,ticker,status,payload_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(case_id) DO UPDATE SET
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    value.case_id,
                    value.ticker,
                    value.status.value,
                    encoded_payload,
                    value.created_at.isoformat(),
                    value.updated_at.isoformat(),
                ),
        )

    def get_w3_case(self, case_id: str) -> W3RouteCase | None:
        return self._read_model(
            W3RouteCase,
            "SELECT payload_json FROM runtime_v2_w3_cases WHERE case_id=?",
            (case_id,),
        )

    def acquire_w3_slot(
        self,
        *,
        ticker: str,
        case_id: str,
        max_concurrency: int = 5,
        lease_seconds: int = 1200,
    ) -> W3ThreadSlot | None:
        del max_concurrency
        normalized = ticker.upper()
        cutoff = utc_now() - timedelta(seconds=lease_seconds)
        with write_lock(self.path), self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            stale = connection.execute(
                "SELECT case_id FROM runtime_v2_w3_thread_slots WHERE acquired_at < ?",
                (cutoff.isoformat(),),
            ).fetchall()
            stale_ids = {str(row[0]) for row in stale}
            if stale_ids:
                connection.execute(
                    "DELETE FROM runtime_v2_w3_thread_slots WHERE acquired_at < ?",
                    (cutoff.isoformat(),),
                )
                row = connection.execute(
                    "SELECT main_case_id FROM runtime_v2_w3_thread_bindings WHERE ticker=?",
                    (normalized,),
                ).fetchone()
                if row and row[0] in stale_ids:
                    connection.execute(
                        "UPDATE runtime_v2_w3_thread_bindings "
                        "SET main_case_id=NULL,updated_at=? WHERE ticker=?",
                        (utc_now().isoformat(), normalized),
                    )
            existing = connection.execute(
                "SELECT slot_kind,acquired_at FROM runtime_v2_w3_thread_slots WHERE case_id=?",
                (case_id,),
            ).fetchone()
            binding = connection.execute(
                "SELECT main_thread_id,main_case_id FROM runtime_v2_w3_thread_bindings "
                "WHERE ticker=?",
                (normalized,),
            ).fetchone()
            if existing is not None:
                return W3ThreadSlot(
                    ticker=normalized,
                    case_id=case_id,
                    kind=W3ThreadKind(str(existing[0])),
                    thread_id=(str(binding[0]) if binding and binding[0] else None),
                    acquired_at=datetime.fromisoformat(str(existing[1])),
                )
            now = utc_now()
            if binding is None:
                connection.execute(
                    "INSERT INTO runtime_v2_w3_thread_bindings"
                    "(ticker,main_thread_id,main_case_id,updated_at) VALUES (?,?,?,?)",
                    (normalized, None, case_id, now.isoformat()),
                )
                kind = W3ThreadKind.MAIN
                thread_id = None
            elif binding[1] is None:
                connection.execute(
                    "UPDATE runtime_v2_w3_thread_bindings "
                    "SET main_case_id=?,updated_at=? WHERE ticker=?",
                    (case_id, now.isoformat(), normalized),
                )
                kind = W3ThreadKind.MAIN
                thread_id = str(binding[0]) if binding[0] else None
            else:
                kind = W3ThreadKind.FALLBACK
                thread_id = None
            connection.execute(
                "INSERT INTO runtime_v2_w3_thread_slots"
                "(case_id,ticker,slot_kind,acquired_at) VALUES (?,?,?,?)",
                (case_id, normalized, kind.value, now.isoformat()),
            )
            return W3ThreadSlot(
                ticker=normalized,
                case_id=case_id,
                kind=kind,
                thread_id=thread_id,
                acquired_at=now,
            )

    def release_w3_slot(
        self,
        slot: W3ThreadSlot,
        *,
        thread_id: str | None = None,
        clear_main_thread: bool = False,
    ) -> None:
        with write_lock(self.path), self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM runtime_v2_w3_thread_slots WHERE case_id=?",
                (slot.case_id,),
            )
            if slot.kind is not W3ThreadKind.MAIN:
                return
            if clear_main_thread:
                connection.execute(
                    "UPDATE runtime_v2_w3_thread_bindings "
                    "SET main_thread_id=NULL,main_case_id=NULL,updated_at=? WHERE ticker=?",
                    (utc_now().isoformat(), slot.ticker),
                )
            else:
                connection.execute(
                    "UPDATE runtime_v2_w3_thread_bindings "
                    "SET main_thread_id=COALESCE(?,main_thread_id),main_case_id=NULL,updated_at=? "
                    "WHERE ticker=?",
                    (thread_id, utc_now().isoformat(), slot.ticker),
                )

    def save_w3_coverage_gap(self, value: W3CoverageGapRecord) -> W3CoverageGapRecord:
        return self._insert_daily_record("runtime_v2_w3_coverage_gaps", value)

    def list_daily_candidates(self, ticker: str, trading_date: date) -> list[ProvisionalFactDetail]:
        return self._read_models(
            ProvisionalFactDetail,
            "SELECT payload_json FROM runtime_v2_candidates "
            "WHERE ticker=? AND trading_date=? AND daily_status='PENDING' "
            "AND NOT EXISTS (SELECT 1 FROM runtime_v2_admission_exclusions e WHERE "
            "e.source_message_id=runtime_v2_candidates.source_message_id) "
            "ORDER BY candidate_index, created_at",
            (ticker.upper(), trading_date.isoformat()),
        )

    def list_daily_trades(self, ticker: str, trading_date: date) -> list[TradeRecord]:
        return self._read_models(
            TradeRecord,
            "SELECT payload_json FROM runtime_v2_trade_records "
            "WHERE ticker=? AND trading_date=? AND daily_status='PENDING' ORDER BY created_at",
            (ticker.upper(), trading_date.isoformat()),
        )

    def list_daily_badcases(self, ticker: str, trading_date: date) -> list[BadcaseRecord]:
        return self._read_models(
            BadcaseRecord,
            "SELECT payload_json FROM runtime_v2_badcases "
            "WHERE ticker=? AND trading_date=? AND daily_status='PENDING' ORDER BY created_at",
            (ticker.upper(), trading_date.isoformat()),
        )

    def list_daily_w3_coverage_gaps(
        self, ticker: str, trading_date: date
    ) -> list[W3CoverageGapRecord]:
        return self._read_models(
            W3CoverageGapRecord,
            "SELECT payload_json FROM runtime_v2_w3_coverage_gaps "
            "WHERE ticker=? AND trading_date=? AND daily_status='PENDING' ORDER BY created_at",
            (ticker.upper(), trading_date.isoformat()),
        )

    def get_daily_close(self, ticker: str, trading_date: date) -> DailyCloseRun | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM runtime_v2_daily_close_runs "
                "WHERE ticker=? AND trading_date=?",
                (ticker.upper(), trading_date.isoformat()),
            ).fetchone()
        return None if row is None else DailyCloseRun.model_validate_json(row[0])

    def save_daily_close(self, value: DailyCloseRun) -> DailyCloseRun:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO runtime_v2_daily_close_runs(
                    ticker,trading_date,stage,payload_json,updated_at
                ) VALUES (?,?,?,?,?)
                ON CONFLICT(ticker,trading_date) DO UPDATE SET
                    stage=excluded.stage,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    value.ticker.upper(),
                    value.trading_date.isoformat(),
                    value.stage.value,
                    self.content.encode(value.model_dump(mode="json")),
                    value.updated_at.isoformat(),
                ),
            )
        return value

    def mark_daily_records_processed(
        self,
        *,
        candidate_keys: list[str],
        trade_record_ids: list[str],
        badcase_ids: list[str],
        w3_coverage_gap_ids: list[str],
    ) -> None:
        with write_lock(self.path), self._connect() as connection:
            for key in candidate_keys:
                connection.execute(
                    "UPDATE runtime_v2_candidates SET daily_status='PROCESSED' "
                    "WHERE candidate_identity=?",
                    (key,),
                )
            self._mark_daily_payloads(
                connection,
                "runtime_v2_trade_records",
                "trade_record_id",
                trade_record_ids,
                TradeRecord,
            )
            self._mark_daily_payloads(
                connection,
                "runtime_v2_badcases",
                "badcase_id",
                badcase_ids,
                BadcaseRecord,
            )
            self._mark_daily_payloads(
                connection,
                "runtime_v2_w3_coverage_gaps",
                "coverage_gap_id",
                w3_coverage_gap_ids,
                W3CoverageGapRecord,
            )

    def _mark_daily_payloads(
        self,
        connection: sqlite3.Connection,
        table: str,
        id_field: str,
        record_ids: list[str],
        model: type[DailyT],
    ) -> None:
        wanted = set(record_ids)
        if not wanted:
            return
        ordered = sorted(wanted)
        for offset in range(0, len(ordered), 100):
            ids = ordered[offset : offset + 100]
            rows = connection.execute(
                f"SELECT case_id,payload_json FROM {table} WHERE daily_status='PENDING' "
                f"AND json_extract(payload_json,'$.{id_field}') IN ("
                + ",".join("?" for _ in ids)
                + ")",
                ids,
            ).fetchall()
            for row in rows:
                connection.execute(
                    f"UPDATE {table} SET daily_status='PROCESSED',"
                    "payload_json=json_set(payload_json,'$.daily_status','PROCESSED') "
                    "WHERE case_id=? AND daily_status='PENDING'", (row['case_id'],)
                )

    def _insert_case_record(self, table: str, value: T, case_id: str) -> T:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT payload_json FROM {table} WHERE case_id=?", (case_id,)
            ).fetchone()
            if row:
                return type(value).model_validate_json(row[0])
            connection.execute(
                f"INSERT INTO {table} (case_id, payload_json, created_at) VALUES (?, ?, ?)",
                (
                    case_id,
                    self.content.encode(value.model_dump(mode="json")),
                    _created_at(value).isoformat(),
                ),
            )
        return value

    def _insert_daily_record(self, table: str, value: DailyT) -> DailyT:
        case_id = value.case_id
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT payload_json FROM {table} WHERE case_id=?", (case_id,)
            ).fetchone()
            if row:
                return type(value).model_validate_json(row[0])
            connection.execute(
                f"INSERT INTO {table} "
                "(case_id, ticker, trading_date, daily_status, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    case_id,
                    value.ticker,
                    value.trading_date.isoformat(),
                    value.daily_status.value,
                    self.content.encode(value.model_dump(mode="json")),
                    _created_at(value).isoformat(),
                ),
            )
        return value

    def save_daily_record_in_transaction(self, db, table, value, prepared):
        if table not in {'runtime_v2_badcases', 'runtime_v2_w3_coverage_gaps'}:
            raise ValueError('unsupported W3 daily record table')
        db.execute(
            f"INSERT OR IGNORE INTO {table} "
            "(case_id,ticker,trading_date,daily_status,payload_json,created_at) VALUES(?,?,?,?,?,?)",
            (value.case_id,value.ticker,value.trading_date.isoformat(),value.daily_status.value,
             prepared,_created_at(value).isoformat()),
        )

    def _read_model(
        self,
        model: type[T],
        query: str,
        args: tuple[Any, ...],
    ) -> T | None:
        with self._connect() as connection:
            row = connection.execute(query, args).fetchone()
        return model.model_validate_json(row[0]) if row else None

    def _read_models(
        self,
        model: type[T],
        query: str,
        args: tuple[Any, ...],
    ) -> list[T]:
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [model.model_validate_json(row[0]) for row in rows]


def _candidate_identity(source_message_id: str, candidate_index: int) -> str:
    return f"runtime-v2-msg:{source_message_id}:{candidate_index}"


def _created_at(value: BaseModel) -> datetime:
    created_at = getattr(value, "created_at", None)
    return created_at if isinstance(created_at, datetime) else datetime.now(UTC)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def dedupe_candidates(
    candidates: Iterable[ProvisionalFactDetail],
) -> list[ProvisionalFactDetail]:
    """Deterministically retain the first exact canonical candidate signature."""

    by_signature: dict[str, ProvisionalFactDetail] = {}
    for candidate in sorted(
        candidates,
        key=lambda item: (
            item.created_at,
            item.source_message_id,
            item.candidate_index,
        ),
    ):
        by_signature.setdefault(candidate.runtime_signature, candidate)
    return list(by_signature.values())
