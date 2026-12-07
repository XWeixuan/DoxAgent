"""SQLite copy-on-write repository for the Canonical Event Library."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from doxagent.event_library.contracts import (
    CanonicalEvent,
    CanonicalEventRevision,
    CanonicalObjectStatus,
    CanonicalRevisionBundle,
    DeltaBatch,
    DeltaBatchStatus,
    DeltaResolution,
    LibraryVersionStatus,
    PublicationResult,
    ReferenceReviewCandidate,
    ReferenceReviewDecision,
    ReferenceReviewMode,
    ReferenceReviewReason,
    ReferenceViewBasis,
    ReferenceViewDeltaSnapshot,
)
from doxagent.event_library.identities import migrate as migrate_birth_identities
from doxagent.event_library.reference_review import classify_review, event_review_anchor

EVENT_LIBRARY_SCHEMA_VERSION = 6


class EventLibraryError(RuntimeError):
    """Base error for deterministic Event Library operations."""


class StaleLibraryBaseError(EventLibraryError):
    """Raised when a Bundle targets an older Published head."""


class UnknownLibraryObjectError(EventLibraryError):
    """Raised when a requested Event, Fact, version, or Delta does not exist."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _bundle_hash(bundle: CanonicalRevisionBundle) -> str:
    return hashlib.sha256(_json(bundle.model_dump(mode="json")).encode("utf-8")).hexdigest()


def _numeric_id(value: str) -> int:
    digits = "".join(character for character in value if character.isdigit())
    return int(digits)


class EventLibraryRepository:
    """One local SQLite database with per-ticker Published heads and atomic writers."""

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = Path(path)
        self.read_only = read_only
        self._lock = threading.RLock()
        if read_only:
            if not self.path.is_file():
                raise FileNotFoundError(self.path)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = (
            sqlite3.connect(
                f"{self.path.resolve().as_uri()}?mode=ro",
                timeout=30,
                uri=True,
            )
            if self.read_only
            else sqlite3.connect(self.path, timeout=30)
        )
        connection.row_factory = sqlite3.Row
        if not self.read_only:
            connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            raise PermissionError("Event Library repository is read-only")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def _initialize(self) -> None:
        with self._write() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > EVENT_LIBRARY_SCHEMA_VERSION:
                raise EventLibraryError(f"unsupported Event Library schema version {version}")
            from .admission_evidence import migrate as migrate_admissions
            migrate_admissions(connection)
            from .lifecycle import migrate as migrate_lifecycle
            migrate_lifecycle(connection)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS library_heads (
                    ticker TEXT PRIMARY KEY,
                    published_version INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS library_versions (
                    ticker TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    base_version INTEGER NOT NULL,
                    source_delta_batches_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    published_at TEXT,
                    PRIMARY KEY (ticker, version)
                );
                CREATE TABLE IF NOT EXISTS id_counters (
                    ticker TEXT PRIMARY KEY,
                    next_event_no INTEGER NOT NULL DEFAULT 1,
                    next_fact_no INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS canonical_events (
                    ticker TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    created_version INTEGER NOT NULL,
                    PRIMARY KEY (ticker, event_no)
                );
                CREATE TABLE IF NOT EXISTS canonical_event_revisions (
                    ticker TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    revision_no INTEGER NOT NULL,
                    library_version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (ticker, event_no, revision_no),
                    UNIQUE (ticker, event_no, library_version)
                );
                CREATE TABLE IF NOT EXISTS canonical_event_states (
                    ticker TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    library_version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    redirect_to_event_no INTEGER,
                    PRIMARY KEY (ticker, event_no, library_version)
                );
                CREATE TABLE IF NOT EXISTS canonical_facts (
                    ticker TEXT NOT NULL,
                    fact_no INTEGER NOT NULL,
                    created_version INTEGER NOT NULL,
                    PRIMARY KEY (ticker, fact_no)
                );
                CREATE TABLE IF NOT EXISTS canonical_fact_revisions (
                    ticker TEXT NOT NULL,
                    fact_no INTEGER NOT NULL,
                    revision_no INTEGER NOT NULL,
                    library_version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (ticker, fact_no, revision_no),
                    UNIQUE (ticker, fact_no, library_version)
                );
                CREATE TABLE IF NOT EXISTS canonical_fact_states (
                    ticker TEXT NOT NULL,
                    fact_no INTEGER NOT NULL,
                    library_version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    redirect_to_fact_no INTEGER,
                    PRIMARY KEY (ticker, fact_no, library_version)
                );
                CREATE TABLE IF NOT EXISTS event_fact_memberships (
                    ticker TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    fact_no INTEGER NOT NULL,
                    valid_from_version INTEGER NOT NULL,
                    valid_to_version INTEGER,
                    PRIMARY KEY (ticker, event_no, fact_no, valid_from_version)
                );
                CREATE TABLE IF NOT EXISTS event_relations (
                    ticker TEXT NOT NULL,
                    source_event_no INTEGER NOT NULL,
                    relation_type TEXT NOT NULL,
                    target_event_no INTEGER NOT NULL,
                    valid_from_version INTEGER NOT NULL,
                    valid_to_version INTEGER,
                    PRIMARY KEY (
                        ticker, source_event_no, relation_type, target_event_no, valid_from_version
                    )
                );
                CREATE TABLE IF NOT EXISTS delta_batches (
                    batch_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    runtime_scope TEXT NOT NULL,
                    source_snapshot_id TEXT NOT NULL,
                    source_epoch_id TEXT NOT NULL,
                    base_version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    bundle_run_id TEXT,
                    bundle_hash TEXT,
                    source_bundle_hash TEXT,
                    published_version INTEGER,
                    publication_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS delta_items (
                    batch_id TEXT NOT NULL,
                    delta_id TEXT NOT NULL,
                    runtime_scope TEXT NOT NULL,
                    runtime_atomic_id TEXT NOT NULL,
                    runtime_atomic_version INTEGER NOT NULL,
                    runtime_signature TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resolution TEXT,
                    target_event_no INTEGER,
                    target_fact_no INTEGER,
                    PRIMARY KEY (batch_id, delta_id)
                );
                CREATE TABLE IF NOT EXISTS bundle_import_diagnostics (
                    batch_id TEXT NOT NULL,
                    published_version INTEGER NOT NULL,
                    raw_bundle_hash TEXT NOT NULL,
                    diagnostics_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (batch_id, published_version)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_delta_runtime_identity
                    ON delta_items (
                        runtime_scope, runtime_atomic_id, runtime_atomic_version, runtime_signature
                    );
                CREATE TABLE IF NOT EXISTS runtime_atomic_mappings (
                    runtime_scope TEXT NOT NULL,
                    runtime_atomic_id TEXT NOT NULL,
                    runtime_atomic_version INTEGER NOT NULL,
                    runtime_signature TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    canonical_event_no INTEGER,
                    canonical_fact_no INTEGER,
                    last_delta_batch TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (runtime_scope, runtime_atomic_id)
                );
                CREATE TABLE IF NOT EXISTS maintenance_runs (
                    run_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    thread_id TEXT,
                    frozen_view_id TEXT NOT NULL,
                    base_version INTEGER NOT NULL,
                    bundle_path TEXT,
                    bundle_hash TEXT,
                    validator_status TEXT,
                    metadata_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reference_review_schedule (
                    ticker TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    occurrence_anchor TEXT,
                    last_reviewed_at TEXT,
                    next_review_at TEXT,
                    review_mode TEXT NOT NULL,
                    candidate_reason TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (ticker,event_no)
                );
                CREATE TABLE IF NOT EXISTS reference_review_history (
                    ticker TEXT NOT NULL,
                    review_run_id TEXT NOT NULL,
                    event_no INTEGER NOT NULL,
                    reviewed_at TEXT NOT NULL,
                    review_mode TEXT NOT NULL,
                    candidate_reason TEXT NOT NULL,
                    changed INTEGER NOT NULL,
                    include_in_reference_view INTEGER NOT NULL,
                    decision_json TEXT NOT NULL,
                    PRIMARY KEY (ticker,review_run_id,event_no)
                );
                CREATE TABLE IF NOT EXISTS reference_view_deltas (
                    ticker TEXT NOT NULL,
                    from_library_version INTEGER NOT NULL,
                    to_library_version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (ticker,from_library_version,to_library_version)
                );
                CREATE INDEX IF NOT EXISTS idx_event_revision_version
                    ON canonical_event_revisions (ticker, library_version, event_no);
                CREATE INDEX IF NOT EXISTS idx_fact_revision_version
                    ON canonical_fact_revisions (ticker, library_version, fact_no);
                CREATE INDEX IF NOT EXISTS idx_membership_version
                    ON event_fact_memberships (
                        ticker, valid_from_version, valid_to_version, event_no, fact_no
                    );
                CREATE INDEX IF NOT EXISTS idx_reference_review_due
                    ON reference_review_schedule (ticker,next_review_at,event_no);
                """
            )
            from .lifecycle import migrate_history
            migrate_history(connection)
            migrate_birth_identities(connection)
            if not connection.in_transaction:connection.execute('BEGIN IMMEDIATE')
            columns = {r[1] for r in connection.execute('PRAGMA table_info(delta_items)')}
            if 'attempt_no' not in columns:
                connection.execute('ALTER TABLE delta_items ADD COLUMN attempt_no INTEGER NOT NULL DEFAULT 1')
            identity_index=connection.execute("SELECT sql FROM sqlite_master WHERE name='idx_delta_runtime_identity'").fetchone()
            if 'attempt_no' not in identity_index[0]:
                connection.execute('DROP INDEX idx_delta_runtime_identity')
                connection.execute('CREATE UNIQUE INDEX idx_delta_runtime_identity ON delta_items '
                                   '(runtime_scope,runtime_atomic_id,runtime_atomic_version,runtime_signature,attempt_no)')
            connection.execute(f"PRAGMA user_version={EVENT_LIBRARY_SCHEMA_VERSION}")

    def save_reference_view_delta(self, payload: ReferenceViewDeltaSnapshot) -> None:
        snapshot = ReferenceViewDeltaSnapshot.model_validate(payload)
        with self._write() as connection:
            connection.execute(
                """
                INSERT INTO reference_view_deltas(
                    ticker,from_library_version,to_library_version,payload_json,created_at
                ) VALUES (?,?,?,?,?)
                ON CONFLICT(ticker,from_library_version,to_library_version)
                DO UPDATE SET payload_json=excluded.payload_json
                """,
                (
                    self._ticker(snapshot.ticker),
                    snapshot.from_library_version,
                    snapshot.to_library_version,
                    _json(snapshot.model_dump(mode="json")),
                    _now(),
                ),
            )

    def get_reference_view_delta(
        self, ticker: str, from_version: int, to_version: int
    ) -> ReferenceViewDeltaSnapshot | None:
        with self._read() as connection:
            row = connection.execute(
                """
                SELECT payload_json FROM reference_view_deltas
                WHERE ticker=? AND from_library_version=? AND to_library_version=?
                """,
                (self._ticker(ticker), from_version, to_version),
            ).fetchone()
        return (
            None
            if row is None
            else ReferenceViewDeltaSnapshot.model_validate_json(row["payload_json"])
        )

    def pragma_state(self) -> dict[str, int | str]:
        with self._read() as connection:
            return {
                "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
                "foreign_keys": int(connection.execute("PRAGMA foreign_keys").fetchone()[0]),
                "journal_mode": str(connection.execute("PRAGMA journal_mode").fetchone()[0]),
            }

    @staticmethod
    def _ticker(ticker: str) -> str:
        normalized = ticker.strip().upper()
        if not normalized:
            raise ValueError("ticker must not be empty")
        return normalized

    @staticmethod
    def _require_native_version(connection, ticker, version):
        row=connection.execute('SELECT status FROM library_versions WHERE ticker=? AND version=?',(ticker,version)).fetchone() if version else None
        if version and (not row or row[0]=='HISTORY_RETIRED'):
            raise UnknownLibraryObjectError(f'HISTORY_RETIRED: library version {version} is not retained for {ticker}')

    def published_version(self, ticker: str) -> int:
        normalized = self._ticker(ticker)
        with self._read() as connection:
            row = connection.execute(
                "SELECT published_version FROM library_heads WHERE ticker=?", (normalized,)
            ).fetchone()
        return 0 if row is None else int(row["published_version"])

    def ensure_empty_publication(self, ticker: str) -> int:
        """Give an initialization NOOP a real, readable empty V1; never reset a head."""
        ticker = self._ticker(ticker)
        with self._write() as connection:
            head = self._head_in_connection(connection, ticker)
            if head:
                return head
            now = _now()
            connection.execute(
                "INSERT INTO library_versions(ticker,version,base_version,"
                "source_delta_batches_json,status,created_at,published_at) "
                "VALUES(?,1,0,'[]',?,?,?)",
                (ticker, LibraryVersionStatus.PUBLISHED.value, now, now),
            )
            connection.execute(
                "INSERT INTO library_heads(ticker,published_version,updated_at) VALUES(?,1,?) "
                "ON CONFLICT(ticker) DO UPDATE SET published_version=1,"
                "updated_at=excluded.updated_at",
                (ticker, now),
            )
            return 1

    def library_base_version(self, ticker: str, version: int) -> int | None:
        with self._read() as connection:
            row = connection.execute(
                "SELECT base_version FROM library_versions WHERE ticker=? AND version=?",
                (self._ticker(ticker), version),
            ).fetchone()
        return None if row is None else int(row["base_version"])

    def max_published_event_numeric_id(self, ticker: str, version: int | None = None) -> int:
        """Return the highest stable Event number allocated by a Published version."""

        normalized = self._ticker(ticker)
        current = self.published_version(normalized)
        selected = current if version is None else version
        if selected < 0 or selected > current:
            raise UnknownLibraryObjectError(
                f"library version {selected} is not Published for {normalized}"
            )
        if selected == 0:
            return 0
        with self._read() as connection:
            header = connection.execute(
                "SELECT status,published_at FROM library_versions WHERE ticker=? AND version=?",
                (normalized, selected),
            ).fetchone()
            if not header or header['status'] not in ('PUBLISHED', 'HISTORY_RETIRED') or not header['published_at']:
                raise UnknownLibraryObjectError(f"library version {selected} was not Published for {normalized}")
            row = connection.execute(
                "SELECT MAX(event_no) AS max_event_no FROM canonical_events "
                "WHERE ticker=? AND created_version<=?",
                (normalized, selected),
            ).fetchone()
        return int(row["max_event_no"] or 0)

    def published_metadata(
        self, ticker: str, version: int | None = None
    ) -> tuple[int, datetime | None]:
        normalized = self._ticker(ticker)
        selected = self.published_version(normalized) if version is None else version
        if selected == 0:
            return 0, None
        with self._read() as connection:
            row = connection.execute(
                "SELECT published_at FROM library_versions "
                "WHERE ticker=? AND version=? AND status='PUBLISHED'",
                (normalized, selected),
            ).fetchone()
        if row is None:
            return 0, None
        if row["published_at"] is None:
            return selected, None
        return selected, datetime.fromisoformat(str(row["published_at"]))

    def operational_quality_counts(self, ticker: str) -> dict[str, int]:
        """Return deterministic Delta/O2 counters without exposing row payloads."""

        normalized = self._ticker(ticker)
        with self._read() as connection:
            delta = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN i.status='PENDING' THEN 1 ELSE 0 END) AS pending
                FROM delta_items i
                JOIN delta_batches b ON b.batch_id=i.batch_id
                WHERE b.ticker=?
                """,
                (normalized,),
            ).fetchone()
            runs = connection.execute(
                "SELECT validator_status,metadata_json FROM maintenance_runs WHERE ticker=?",
                (normalized,),
            ).fetchall()
            review_due = connection.execute(
                "SELECT COUNT(*) AS count FROM reference_review_schedule "
                "WHERE ticker=? AND next_review_at IS NOT NULL",
                (normalized,),
            ).fetchone()
            review_history = connection.execute(
                "SELECT COUNT(*) AS count FROM reference_review_history WHERE ticker=?",
                (normalized,),
            ).fetchone()
        repair_runs = 0
        for row in runs:
            metadata = json.loads(str(row["metadata_json"]))
            completed = metadata.get("completed_attempt_ids", [])
            if isinstance(completed, list) and any(
                str(item).startswith("o2-repair-") for item in completed
            ):
                repair_runs += 1
        return {
            "delta_total": int(delta["total"] or 0),
            "delta_pending": int(delta["pending"] or 0),
            "o2_run_total": len(runs),
            "o2_invalid_bundle_runs": sum(str(row["validator_status"]) == "FAIL" for row in runs),
            "o2_repair_runs": repair_runs,
            "o2_partial_bundle_runs": sum(
                str(row["validator_status"]) == "PARTIAL" for row in runs
            ),
            "reference_review_scheduled": int(review_due["count"] or 0),
            "reference_review_history": int(review_history["count"] or 0),
        }

    def save_delta_batch(self, batch: DeltaBatch) -> bool:
        ticker = self._ticker(batch.ticker)
        payload = batch.model_dump(mode="json")
        now = _now()
        encoded = _json(payload)
        with self._write() as connection:
            existing = connection.execute(
                "SELECT payload_json FROM delta_batches WHERE batch_id=?", (batch.batch_id,)
            ).fetchone()
            if existing is not None:
                retired=connection.execute('SELECT input_sha256 FROM event_batch_retirements WHERE batch_id=?',(batch.batch_id,)).fetchone()
                if retired and retired[0]==hashlib.sha256(encoded.encode()).hexdigest():return False
                if str(existing["payload_json"]) != encoded:
                    raise EventLibraryError(f"Delta batch {batch.batch_id!r} is immutable")
                return False
            connection.execute(
                """
                INSERT INTO delta_batches(
                    batch_id,ticker,runtime_scope,source_snapshot_id,source_epoch_id,
                    base_version,status,payload_json,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    batch.batch_id,
                    ticker,
                    batch.runtime_scope,
                    batch.source_snapshot_id,
                    batch.source_epoch_id,
                    batch.base_library_version,
                    batch.status.value,
                    encoded,
                    now,
                    now,
                ),
            )
            for item in batch.items:
                connection.execute(
                    """
                    INSERT INTO delta_items(
                        batch_id,delta_id,runtime_scope,runtime_atomic_id,
                        runtime_atomic_version,runtime_signature,payload_json,attempt_no,status
                    ) VALUES (?,?,?,?,?,?,?,?,'PENDING')
                    """,
                    (
                        batch.batch_id,
                        item.delta_id,
                        batch.runtime_scope,
                        item.runtime_atomic_id,
                        item.runtime_atomic_version,
                        item.runtime_signature,
                        _json(item.model_dump(mode="json")),
                        item.attempt_no,
                    ),
                )
        return True

    def get_delta_batch(self, batch_id: str) -> DeltaBatch | None:
        with self._read() as connection:
            row = connection.execute(
                "SELECT payload_json,status FROM delta_batches WHERE batch_id=?", (batch_id,)
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(str(row["payload_json"]))
        if payload.get('process_retired'):
            raise EventLibraryError('PROCESS_INPUT_RETIRED_NEW_BATCH_REQUIRED')
        payload["status"] = str(row["status"])
        return DeltaBatch.model_validate(payload)

    def get_delta_batch_for_snapshot(
        self, runtime_scope: str, source_snapshot_id: str
    ) -> DeltaBatch | None:
        with self._read() as connection:
            row = connection.execute(
                """
                SELECT batch_id FROM delta_batches
                WHERE runtime_scope=? AND source_snapshot_id=?
                ORDER BY created_at LIMIT 1
                """,
                (runtime_scope, source_snapshot_id),
            ).fetchone()
        return None if row is None else self.get_delta_batch(str(row["batch_id"]))

    def runtime_target_suggestion(
        self, runtime_scope: str, runtime_atomic_id: str
    ) -> tuple[str | None, str | None]:
        with self._read() as connection:
            row = connection.execute(
                """
                SELECT canonical_event_no,canonical_fact_no
                FROM runtime_atomic_mappings
                WHERE runtime_scope=? AND runtime_atomic_id=?
                """,
                (runtime_scope, runtime_atomic_id),
            ).fetchone()
        if row is None:
            return None, None
        event_no = row["canonical_event_no"]
        fact_no = row["canonical_fact_no"]
        return (
            None if event_no is None else f"E{int(event_no)}",
            None if fact_no is None else f"F{int(fact_no)}",
        )

    def completed_batch_outcomes(self, batch):
        with self._read() as db:
            pending=db.execute("SELECT 1 FROM delta_items i WHERE i.batch_id=? AND NOT EXISTS("
                               "SELECT 1 FROM runtime_atomic_mappings m WHERE m.runtime_scope=i.runtime_scope "
                               "AND m.runtime_atomic_id=i.runtime_atomic_id AND m.runtime_atomic_version=i.runtime_atomic_version "
                               "AND m.runtime_signature=i.runtime_signature AND (m.disposition IN "
                               "('PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID') OR "
                               "(m.disposition='RETRY_PENDING' AND m.last_delta_batch=i.batch_id))) LIMIT 1",
                               (batch.batch_id,)).fetchone()
            row=db.execute('SELECT publication_json FROM delta_batches WHERE batch_id=?',(batch.batch_id,)).fetchone()
        return pending is None, PublicationResult.model_validate_json(row[0]) if row and row[0] else None

    def drop_unpublished(self, scope, identities):
        """Close a bounded set without reading Delta payloads or inventing facts."""
        outcomes={}
        if not identities:return outcomes
        with self._write() as db:
            for identity in identities:
                head=db.execute('SELECT * FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id=?',
                                (scope,identity)).fetchone()
                if head and head['disposition'] in {'PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID'}:
                    outcomes[identity]=head['disposition'];continue
                if head is None:
                    last=db.execute('SELECT * FROM delta_items WHERE runtime_scope=? AND runtime_atomic_id=? '
                                    'ORDER BY rowid DESC LIMIT 1',(scope,identity)).fetchone()
                    if last:
                        db.execute("INSERT INTO runtime_atomic_mappings(runtime_scope,runtime_atomic_id,runtime_atomic_version,"
                                   "runtime_signature,disposition,last_delta_batch,updated_at) VALUES(?,?,?,?,'DROP_INVALID',?,?)",
                                   (scope,identity,last['runtime_atomic_version'],last['runtime_signature'],last['batch_id'],_now()))
                db.execute("UPDATE delta_items SET status='RESOLVED',resolution='DROP_INVALID',target_event_no=NULL,target_fact_no=NULL "
                           "WHERE runtime_scope=? AND runtime_atomic_id=? AND status='PENDING'",(scope,identity))
                if head:
                    db.execute("UPDATE runtime_atomic_mappings SET disposition='DROP_INVALID',canonical_event_no=NULL,canonical_fact_no=NULL,updated_at=? "
                               "WHERE runtime_scope=? AND runtime_atomic_id=?",(_now(),scope,identity))
                outcomes[identity]='DROP_INVALID'
            self._close_settled_batches(db,scope,identities)
        return outcomes

    def settle_failed_attempt(self, batch, *, retry):
        """Record an executed model failure without inventing a publication."""
        outcomes={}
        with self._write() as db:
            for item in batch.items:
                prior=db.execute('SELECT disposition FROM runtime_atomic_mappings WHERE runtime_scope=? '
                                 'AND runtime_atomic_id=? AND runtime_atomic_version=? AND runtime_signature=?',
                                 (batch.runtime_scope,item.runtime_atomic_id,item.runtime_atomic_version,item.runtime_signature)).fetchone()
                if prior and prior[0] in {'PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID'}:
                    outcomes[item.runtime_atomic_id]=prior[0];continue
                result='RETRY_PENDING' if retry and item.attempt_no==1 else 'DROP_INVALID'
                db.execute("UPDATE delta_items SET status=?,resolution=? WHERE batch_id=? AND delta_id=?",
                           ('PENDING' if result=='RETRY_PENDING' else 'RESOLVED',result,batch.batch_id,item.delta_id))
                db.execute('INSERT INTO runtime_atomic_mappings(runtime_scope,runtime_atomic_id,runtime_atomic_version,'
                           'runtime_signature,disposition,last_delta_batch,updated_at) VALUES(?,?,?,?,?,?,?) '
                           'ON CONFLICT(runtime_scope,runtime_atomic_id) DO UPDATE SET '
                           'runtime_atomic_version=excluded.runtime_atomic_version,runtime_signature=excluded.runtime_signature,'
                           'disposition=excluded.disposition,canonical_event_no=NULL,canonical_fact_no=NULL,last_delta_batch=excluded.last_delta_batch,updated_at=excluded.updated_at',
                           (batch.runtime_scope,item.runtime_atomic_id,item.runtime_atomic_version,item.runtime_signature,result,batch.batch_id,_now()))
                if result=='DROP_INVALID':
                    db.execute("UPDATE delta_items SET status='RESOLVED',resolution=? WHERE runtime_scope=? "
                               "AND runtime_atomic_id=? AND runtime_atomic_version=? AND runtime_signature=? AND status='PENDING'",
                               (result,batch.runtime_scope,item.runtime_atomic_id,item.runtime_atomic_version,item.runtime_signature))
                outcomes[item.runtime_atomic_id]=result
            self._close_settled_batches(db,batch.runtime_scope,list(outcomes))
        return outcomes

    @staticmethod
    def _close_settled_batches(db,scope,identities):
        if not identities:return
        marks=','.join('?' for _ in identities)
        batches=[r[0] for r in db.execute('SELECT DISTINCT batch_id FROM delta_items WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',(scope,*identities))]
        closed=[]
        for identity in batches:
            changed=db.execute("UPDATE delta_batches SET status=CASE WHEN published_version IS NULL THEN 'FINALIZED_NOOP' ELSE 'PUBLISHED' END WHERE batch_id=? AND status NOT IN ('PUBLISHED','FINALIZED_NOOP') AND NOT EXISTS(SELECT 1 FROM delta_items WHERE batch_id=? AND status='PENDING')",(identity,identity)).rowcount
            if changed:closed.append(identity)
        if closed:
            from .lifecycle import enqueue
            enqueue(db,closed,now=datetime.now(UTC))

    def atomic_progress(self, scope, identities):
        """Two indexed header reads per page, no per-Fact connections/decoding."""
        identities=list(identities)
        if not identities:return {},{}
        marks=','.join('?' for _ in identities)
        with self._read() as db:
            delta=db.execute('SELECT runtime_atomic_id,runtime_atomic_version,runtime_signature,attempt_no FROM delta_items '
                             'WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+') ORDER BY rowid DESC',
                             (scope,*identities)).fetchall()
            mappings=db.execute('SELECT runtime_atomic_id,runtime_atomic_version,runtime_signature,disposition '
                                'FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id IN ('+marks+')',
                                (scope,*identities)).fetchall()
        prior={};outcomes={r[0]:tuple(r)[1:] for r in mappings}
        for r in delta:prior.setdefault(r[0],(r[1],r[2],r[3]))
        for key,value in outcomes.items():prior.setdefault(key,(*value[:2],0))
        return prior,outcomes

    def atomic_outcome(self, scope, identity):
        with self._read() as db:
            row=db.execute('SELECT runtime_atomic_version,runtime_signature,disposition '
                           'FROM runtime_atomic_mappings WHERE runtime_scope=? AND runtime_atomic_id=?',
                           (scope,identity)).fetchone()
        return tuple(row) if row else None

    def runtime_atomic_signature(
        self, runtime_scope: str, runtime_atomic_id: str
    ) -> tuple[int, str] | None:
        with self._read() as connection:
            row = connection.execute(
                """
                SELECT runtime_atomic_version,runtime_signature
                FROM delta_items
                WHERE runtime_scope=? AND runtime_atomic_id=?
                ORDER BY rowid DESC LIMIT 1
                """,
                (runtime_scope, runtime_atomic_id),
            ).fetchone()
            if row is None:
                # Minimal branches retain the committed identity map instead of
                # every old published Delta payload. Pending rows still win.
                row = connection.execute(
                    "SELECT runtime_atomic_version,runtime_signature FROM runtime_atomic_mappings "
                    "WHERE runtime_scope=? AND runtime_atomic_id=?",
                    (runtime_scope, runtime_atomic_id),
                ).fetchone()
        if row is None:
            return None
        return int(row["runtime_atomic_version"]), str(row["runtime_signature"])

    def published_events(self, ticker: str, version: int | None = None) -> list[CanonicalEvent]:
        normalized = self._ticker(ticker)
        selected_version = self.published_version(normalized) if version is None else version
        if selected_version < 0 or selected_version > self.published_version(normalized):
            raise UnknownLibraryObjectError(
                f"library version {selected_version} is not Published for {normalized}"
            )
        if selected_version == 0:
            return []
        with self._read() as connection:
            self._require_native_version(connection,normalized,selected_version)
            rows = connection.execute(
                """
                SELECT e.event_no,r.payload_json
                FROM canonical_events e
                JOIN canonical_event_states s
                  ON s.ticker=e.ticker AND s.event_no=e.event_no
                 AND s.library_version=(
                    SELECT MAX(s2.library_version) FROM canonical_event_states s2
                    WHERE s2.ticker=e.ticker AND s2.event_no=e.event_no
                      AND s2.library_version<=?
                 )
                LEFT JOIN canonical_event_revisions r
                  ON r.ticker=e.ticker AND r.event_no=e.event_no
                 AND r.library_version=(
                    SELECT MAX(r2.library_version) FROM canonical_event_revisions r2
                    WHERE r2.ticker=e.ticker AND r2.event_no=e.event_no
                      AND r2.library_version<=?
                 )
                WHERE e.ticker=? AND e.created_version<=? AND s.status='ACTIVE'
                ORDER BY e.event_no
                """,
                (selected_version, selected_version, normalized, selected_version),
            ).fetchall()
            facts = {int(row['event_no']): [] for row in rows}
            numbers=list(facts)
            for offset in range(0,len(numbers),400):
                batch=numbers[offset:offset+400]
                marks=','.join('?' for _ in batch)
                members=connection.execute(
                    "SELECT m.event_no,m.fact_no,r.payload_json FROM event_fact_memberships m "
                    "LEFT JOIN canonical_fact_revisions r ON r.ticker=m.ticker AND r.fact_no=m.fact_no "
                    "AND r.library_version=(SELECT MAX(r2.library_version) FROM canonical_fact_revisions r2 "
                    "WHERE r2.ticker=m.ticker AND r2.fact_no=m.fact_no AND r2.library_version<=?) "
                    "WHERE m.ticker=? AND m.event_no IN ("+marks+") AND m.valid_from_version<=? "
                    "AND (m.valid_to_version IS NULL OR m.valid_to_version>=?) ORDER BY m.event_no,m.fact_no",
                    (selected_version,normalized,*batch,selected_version,selected_version)).fetchall()
                for member in members:
                    if member['payload_json'] is None:
                        raise EventLibraryError(f"Fact F{member['fact_no']} is missing its active revision")
                    payload=json.loads(member['payload_json'])
                    payload.pop('entities',None)  # Preserve historical V1 compatibility.
                    facts[int(member['event_no'])].append(payload)
        result=[]
        for row in rows:
            if row['payload_json'] is None:
                raise EventLibraryError(f"Event E{row['event_no']} has incomplete revision state")
            payload=json.loads(row['payload_json'])
            payload.update(status='ACTIVE',facts=facts[int(row['event_no'])])
            result.append(CanonicalEvent.model_validate(payload))
        return result

    def known_index_entries(self, ticker: str, version: int | None = None):
        """The index's four scalar fields, without loading Fact memberships."""
        normalized=self._ticker(ticker)
        head=self.published_version(normalized)
        selected=head if version is None else version
        if selected<0 or selected>head:
            raise UnknownLibraryObjectError(f"library version {selected} is not Published for {normalized}")
        if selected==0:
            return []
        with self._read() as db:
            self._require_native_version(db,normalized,selected)
            rows=db.execute("""
                SELECT 'E'||e.event_no event_id,r.payload_json IS NULL missing,
                       json_extract(r.payload_json,'$.occurred_at') occurred_at,
                       json_extract(r.payload_json,'$.occurrence_time_precision') occurrence_time_precision,
                       json_extract(r.payload_json,'$.known_event_summary') known_event_summary
                FROM canonical_events e
                JOIN canonical_event_states s ON s.ticker=e.ticker AND s.event_no=e.event_no
                 AND s.library_version=(SELECT max(x.library_version) FROM canonical_event_states x
                    WHERE x.ticker=e.ticker AND x.event_no=e.event_no AND x.library_version<=?)
                LEFT JOIN canonical_event_revisions r ON r.ticker=e.ticker AND r.event_no=e.event_no
                 AND r.library_version=(SELECT max(x.library_version) FROM canonical_event_revisions x
                    WHERE x.ticker=e.ticker AND x.event_no=e.event_no AND x.library_version<=?)
                WHERE e.ticker=? AND e.created_version<=? AND s.status='ACTIVE'
                ORDER BY e.event_no
                """,(selected,selected,normalized,selected)).fetchall()
        if any(row['missing'] for row in rows):
            raise EventLibraryError('Known Event Index has an incomplete Event revision')
        return [{key:row[key] for key in ('event_id','occurred_at','occurrence_time_precision','known_event_summary')}
                for row in rows]

    def _admission_history(self, ticker: str, version: int, *, fact_nos=None):
        """Read publication history through the existing minimal-branch lineage.

        A minimal branch retains only its base snapshot and subsequent changes.
        Its sidecar identifies the immutable source of all earlier revisions.
        Read only changes after each branch base, avoiding copied snapshots.
        """
        versions, rows, visited = {}, [], set()
        path, ceiling = self.path, version
        while True:
            resolved = path.resolve()
            if resolved in visited:
                raise EventLibraryError("Cyclic Event Library branch lineage")
            visited.add(resolved)
            sidecar = Path(str(path) + ".branch.json")
            branch = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else None
            base = int(branch["base_version"]) if branch else -1
            # This snapshot contains no publication in our requested interval.
            # Its compact sidecar is sufficient to continue through cold-retired
            # no-change branches; actual publication history is still mandatory.
            if branch is not None and ceiling <= base:
                path = Path(branch["source"])
                continue
            repository = EventLibraryRepository(path, read_only=True)
            with repository._read() as db:
                for r in db.execute(
                    "SELECT version,published_at,created_at FROM library_versions "
                    "WHERE ticker=? AND version<=? AND status='PUBLISHED'", (ticker, ceiling)
                ):
                    versions.setdefault(int(r["version"]), datetime.fromisoformat(
                        (r["published_at"] or r["created_at"]).replace("Z", "+00:00")))
                if fact_nos is None:
                    rows.extend(db.execute(
                        "SELECT fact_no,library_version,revision_no,payload_json "
                        "FROM canonical_fact_revisions WHERE ticker=? AND library_version>? "
                        "AND library_version<=?", (ticker, base, ceiling)).fetchall())
                else:
                    # The bridge needs provenance only for facts absent from its
                    # frozen/visible content. Use the existing per-Fact index;
                    # never deserialize unrelated Library history on admission.
                    for offset in range(0,len(fact_nos),400):
                        batch=fact_nos[offset:offset+400]
                        marks=','.join('?' for _ in batch)
                        rows.extend(db.execute(
                            "SELECT fact_no,library_version,revision_no,payload_json "
                            "FROM canonical_fact_revisions WHERE ticker=? AND fact_no IN ("+marks+") "
                            "AND library_version>? AND library_version<=?",
                            (ticker,*batch,base,ceiling)).fetchall())
            if branch is None:
                break
            path, ceiling = Path(branch["source"]), min(ceiling, base)
        rows.sort(key=lambda r: (r["library_version"], r["revision_no"]))
        return versions, rows

    def fact_admissions(self, ticker: str, version: int, *, fact_ids=None):
        """First publication of each current Fact's business content, by stable ID.

        Repeated Event/reference maintenance cannot move this timestamp. A new
        proposition/assertion/subject or occurrence is a new factual revision;
        changing references, review clocks or other metadata is not.
        """
        normalized = self._ticker(ticker)
        from .admission_evidence import ready, facts
        with self._read() as db:
            if ready(db,normalized):
                self._require_native_version(db,normalized,version)
                return facts(db,normalized,version,None if fact_ids is None else sorted({_numeric_id(i) for i in fact_ids}))
        if fact_ids is None:
            return self._fact_admission_map(*self._admission_history(normalized, version))
        numbers=sorted({_numeric_id(identity) for identity in fact_ids})
        if not numbers:
            return {}
        return self._fact_admission_map(*self._admission_history(normalized, version,fact_nos=numbers))

    @staticmethod
    def _fact_admission_map(versions, rows):
        seen, current = {}, {}
        for row in rows:
            fact_no, admitted = int(row["fact_no"]), int(row["library_version"])
            value = json.loads(row["payload_json"])
            # Compare business content within each stable Fact; whitespace-only
            # reformatting and maintenance metadata do not create new admissions.
            for field in ("proposition", "subject_time"):
                if isinstance(value.get(field), str):
                    value[field] = " ".join(value[field].split())
            key = (fact_no, tuple(json.dumps(value.get(k), sort_keys=True, ensure_ascii=False)
                for k in ("proposition", "assertion_state", "subject_time",
                          "fact_occurred_at", "fact_occurrence_time_precision")))
            # Retained historical snapshots may have retired older publication
            # clocks. Keep that uncertainty instead of inventing a timestamp.
            seen.setdefault(key, (admitted, versions.get(admitted)))
            current[f"F{fact_no}"] = seen[key]
        return current

    def runtime_known_events(self, ticker: str, version: int, day: date):
        from doxagent.semantic_clock import semantic_day

        events = self.published_events(ticker, version)
        normalized=self._ticker(ticker)
        from .admission_evidence import ready
        with self._read() as db:
            independent=ready(db,normalized)
            versions={int(r[0]):datetime.fromisoformat(r[1].replace('Z','+00:00')) for r in db.execute(
                'SELECT version,published_at FROM event_publication_clocks WHERE ticker=? AND published_at IS NOT NULL', (normalized,))} if independent else {}
        history = None if independent else self._admission_history(normalized, version)
        if history is not None:versions=history[0]
        ordered_versions = sorted(versions)

        def recent(admission, days):
            admitted, at = admission
            lower = day-timedelta(days=days-1)
            if at is not None:
                return lower <= semantic_day(at) <= day
            # Version ordering gives an upper bound even after old clocks were
            # retired. Exclude only when it proves the whole window has passed;
            # overlapping uncertainty retains the Event as the legacy index did.
            upper = next((versions[v] for v in ordered_versions if v >= admitted), None)
            return upper is None or semantic_day(upper) >= lower

        with self._read() as db:
            births = {f"E{r['event_no']}": (int(r["created_version"]),
                       versions.get(int(r["created_version"])))
                for r in db.execute(
                    "SELECT event_no,created_version FROM canonical_events "
                    "WHERE ticker=? AND created_version<=?", (self._ticker(ticker), version))}
        facts = self.fact_admissions(normalized,version) if independent else self._fact_admission_map(*history)
        return [event for event in events if event.include_in_reference_view
                or (event.event_id in births and recent(births[event.event_id], 14))
                or any(f.fact_id in facts and recent(facts[f.fact_id], 7) for f in event.facts)]

    def get_event(
        self, ticker: str, event_id: str, version: int | None = None
    ) -> CanonicalEvent | None:
        normalized = self._ticker(ticker)
        if not event_id.startswith("E"):
            return None
        selected_version = self.published_version(normalized) if version is None else version
        with self._read() as connection:
            self._require_native_version(connection,normalized,selected_version)
            exists = connection.execute(
                "SELECT 1 FROM canonical_events "
                "WHERE ticker=? AND event_no=? AND created_version<=?",
                (normalized, _numeric_id(event_id), selected_version),
            ).fetchone()
            if exists is None:
                return None
            return self._event_from_connection(
                connection, normalized, _numeric_id(event_id), selected_version
            )

    def event_status(
        self, ticker: str, event_id: str, version: int | None = None
    ) -> tuple[CanonicalObjectStatus, str | None] | None:
        normalized = self._ticker(ticker)
        selected_version = self.published_version(normalized) if version is None else version
        with self._read() as connection:
            self._require_native_version(connection,normalized,selected_version)
            row = connection.execute(
                """
                SELECT status,redirect_to_event_no FROM canonical_event_states
                WHERE ticker=? AND event_no=? AND library_version<=?
                ORDER BY library_version DESC LIMIT 1
                """,
                (normalized, _numeric_id(event_id), selected_version),
            ).fetchone()
        if row is None:
            return None
        redirect = row["redirect_to_event_no"]
        return CanonicalObjectStatus(str(row["status"])), (
            None if redirect is None else f"E{int(redirect)}"
        )

    def active_fact_ids(self, ticker: str, version: int | None = None) -> set[str]:
        return {
            fact.fact_id for event in self.published_events(ticker, version) for fact in event.facts
        }

    def fact_status(
        self, ticker: str, fact_id: str, version: int | None = None
    ) -> tuple[CanonicalObjectStatus, str | None] | None:
        normalized = self._ticker(ticker)
        selected_version = self.published_version(normalized) if version is None else version
        with self._read() as connection:
            self._require_native_version(connection,normalized,selected_version)
            row = connection.execute(
                """
                SELECT status,redirect_to_fact_no FROM canonical_fact_states
                WHERE ticker=? AND fact_no=? AND library_version<=?
                ORDER BY library_version DESC LIMIT 1
                """,
                (normalized, _numeric_id(fact_id), selected_version),
            ).fetchone()
        if row is None:
            return None
        redirect = row["redirect_to_fact_no"]
        return CanonicalObjectStatus(str(row["status"])), (
            None if redirect is None else f"F{int(redirect)}"
        )

    def _event_from_connection(
        self,
        connection: sqlite3.Connection,
        ticker: str,
        event_no: int,
        version: int,
    ) -> CanonicalEvent:
        event_row = connection.execute(
            """
            SELECT payload_json FROM canonical_event_revisions
            WHERE ticker=? AND event_no=? AND library_version<=?
            ORDER BY library_version DESC LIMIT 1
            """,
            (ticker, event_no, version),
        ).fetchone()
        state_row = connection.execute(
            """
            SELECT status FROM canonical_event_states
            WHERE ticker=? AND event_no=? AND library_version<=?
            ORDER BY library_version DESC LIMIT 1
            """,
            (ticker, event_no, version),
        ).fetchone()
        if event_row is None or state_row is None:
            raise EventLibraryError(f"Event E{event_no} has incomplete revision state")
        fact_rows = connection.execute(
            """
            SELECT fact_no FROM event_fact_memberships
            WHERE ticker=? AND event_no=? AND valid_from_version<=?
              AND (valid_to_version IS NULL OR valid_to_version>=?)
            ORDER BY fact_no
            """,
            (ticker, event_no, version, version),
        ).fetchall()
        facts: list[dict[str, Any]] = []
        for row in fact_rows:
            fact_no = int(row["fact_no"])
            fact_row = connection.execute(
                """
                SELECT payload_json FROM canonical_fact_revisions
                WHERE ticker=? AND fact_no=? AND library_version<=?
                ORDER BY library_version DESC LIMIT 1
                """,
                (ticker, fact_no, version),
            ).fetchone()
            if fact_row is None:
                raise EventLibraryError(f"Fact F{fact_no} is missing its active revision")
            fact_payload = json.loads(str(fact_row["payload_json"]))
            # V1 persisted Fact revisions may contain the retired, ineffective
            # Canonical `entities` field. Read them through the current schema
            # without mutating immutable historical rows.
            fact_payload.pop("entities", None)
            facts.append(fact_payload)
        payload = json.loads(str(event_row["payload_json"]))
        payload["status"] = str(state_row["status"])
        payload["facts"] = facts
        return CanonicalEvent.model_validate(payload)

    def save_maintenance_run(
        self,
        *,
        run_id: str,
        ticker: str,
        stage: str,
        frozen_view_id: str,
        base_version: int,
        thread_id: str | None = None,
        bundle_path: str | None = None,
        bundle_hash: str | None = None,
        validator_status: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._write() as connection:
            connection.execute(
                """
                INSERT INTO maintenance_runs(
                    run_id,ticker,stage,thread_id,frozen_view_id,base_version,
                    bundle_path,bundle_hash,validator_status,metadata_json,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(run_id) DO UPDATE SET
                    stage=excluded.stage,thread_id=COALESCE(excluded.thread_id,thread_id),
                    frozen_view_id=excluded.frozen_view_id,
                    base_version=excluded.base_version,
                    bundle_path=COALESCE(excluded.bundle_path,bundle_path),
                    bundle_hash=COALESCE(excluded.bundle_hash,bundle_hash),
                    validator_status=COALESCE(excluded.validator_status,validator_status),
                    metadata_json=excluded.metadata_json,updated_at=excluded.updated_at
                """,
                (
                    run_id,
                    self._ticker(ticker),
                    stage,
                    thread_id,
                    frozen_view_id,
                    base_version,
                    bundle_path,
                    bundle_hash,
                    validator_status,
                    _json(metadata or {}),
                    _now(),
                ),
            )

    def get_maintenance_run(self, run_id: str) -> dict[str, Any] | None:
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM maintenance_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        return {
            key: (json.loads(str(row[key])) if key == "metadata_json" else row[key])
            for key in row.keys()
        }

    def due_reference_review_candidates(
        self, *, ticker: str, as_of: datetime
    ) -> list[ReferenceReviewCandidate]:
        """Return the durable due set against one frozen as_of clock."""

        normalized = self._ticker(ticker)
        events = {item.event_id: item for item in self.published_events(normalized)}
        superseded_by: dict[str, list[str]] = {}
        for item in events.values():
            if item.supersedes_event_id is not None:
                superseded_by.setdefault(item.supersedes_event_id, []).append(item.event_id)
        with self._read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM reference_review_schedule
                WHERE ticker=? AND next_review_at IS NOT NULL AND next_review_at<=?
                ORDER BY next_review_at,event_no
                """,
                (normalized, as_of.astimezone(UTC).isoformat()),
            ).fetchall()
        candidates: list[ReferenceReviewCandidate] = []
        for row in rows:
            event_id = f"E{int(row['event_no'])}"
            event = events.get(event_id)
            if event is None:
                continue
            with self._read() as connection:
                prior_row = connection.execute(
                    """
                    SELECT decision_json FROM reference_review_history
                    WHERE ticker=? AND event_no=? ORDER BY reviewed_at DESC LIMIT 1
                    """,
                    (normalized, _numeric_id(event_id)),
                ).fetchone()
            prior_basis: ReferenceViewBasis | None = None
            if prior_row is not None:
                prior_payload = json.loads(str(prior_row["decision_json"]))
                if prior_payload.get("reference_view_basis") is not None:
                    prior_basis = ReferenceViewBasis(str(prior_payload["reference_view_basis"]))
            candidate_anchor = (
                None
                if row["occurrence_anchor"] is None
                else datetime.fromisoformat(str(row["occurrence_anchor"])).date()
            )
            last_reviewed = (
                None
                if row["last_reviewed_at"] is None
                else datetime.fromisoformat(str(row["last_reviewed_at"]))
            )
            review_mode, review_reason, _computed_next = classify_review(
                anchor=candidate_anchor,
                as_of=as_of,
                include_in_reference_view=event.include_in_reference_view,
                last_reviewed_at=last_reviewed,
            )
            candidates.append(
                ReferenceReviewCandidate(
                    event_id=event_id,
                    event_type=event.event_type,
                    occurred_at=event.occurred_at,
                    occurrence_time_precision=event.occurrence_time_precision,
                    occurrence_anchor=candidate_anchor,
                    title=event.title,
                    canonical_summary=event.canonical_summary,
                    known_event_summary=event.known_event_summary,
                    facts=list(event.facts),
                    subject_horizons=sorted(
                        {
                            str(fact.subject_time)
                            for fact in event.facts
                            if fact.subject_time not in {None, "SAME"}
                        }
                    ),
                    is_important=event.is_important,
                    include_in_reference_view=event.include_in_reference_view,
                    prior_reference_view_basis=prior_basis,
                    related_event_ids=event.related_event_ids,
                    supersedes_event_id=event.supersedes_event_id,
                    supersedes_event_ids=(
                        [] if event.supersedes_event_id is None else [event.supersedes_event_id]
                    ),
                    superseded_by_event_ids=sorted(superseded_by.get(event_id, [])),
                    frozen_as_of=as_of,
                    last_reviewed_at=last_reviewed,
                    next_review_at=datetime.fromisoformat(str(row["next_review_at"])),
                    review_mode=review_mode,
                    candidate_reason=review_reason,
                )
            )
        return candidates

    def reference_review_history_count(self, *, ticker: str, run_id: str) -> int:
        with self._read() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM reference_review_history "
                "WHERE ticker=? AND review_run_id=?",
                (self._ticker(ticker), run_id),
            ).fetchone()
        return int(row["count"] if row is not None else 0)

    def latest_reference_view_basis(self, *, ticker: str, event_id: str) -> str | None:
        """Return the last auditable basis without changing the stable Event wire."""

        with self._read() as connection:
            row = connection.execute(
                """
                SELECT decision_json FROM reference_review_history
                WHERE ticker=? AND event_no=? ORDER BY reviewed_at DESC LIMIT 1
                """,
                (self._ticker(ticker), _numeric_id(event_id)),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(str(row["decision_json"]))
        basis = payload.get("reference_view_basis")
        return None if basis is None else str(basis)

    def publish_bundle(
        self,
        bundle: CanonicalRevisionBundle,
        *,
        source_bundle: CanonicalRevisionBundle | None = None,
        import_diagnostics: dict[str, Any] | None = None,
        frozen_as_of: datetime | None = None,
    ) -> PublicationResult:
        """Import a validator-approved Bundle and switch the Published head in one transaction."""

        ticker = self._ticker(bundle.ticker)
        with self._write() as connection:
            batch_rows = self._batch_rows(connection, bundle.delta_batch_ids)
            if len(batch_rows) != len(bundle.delta_batch_ids):
                raise UnknownLibraryObjectError("one or more Delta batches do not exist")
            previous = self._reused_publication(batch_rows, source_bundle or bundle)
            if previous is not None:
                return previous
            for identity in bundle.delta_batch_ids:
                settled=connection.execute("SELECT 1 FROM delta_items i JOIN runtime_atomic_mappings m "
                    "ON m.runtime_scope=i.runtime_scope AND m.runtime_atomic_id=i.runtime_atomic_id "
                    "AND m.runtime_atomic_version=i.runtime_atomic_version AND m.runtime_signature=i.runtime_signature "
                    "WHERE i.batch_id=? AND m.disposition IN ('PUBLISHED_FACT','DUPLICATE_FACT','DROP_INVALID') LIMIT 1",
                    (identity,)).fetchone()
                if settled:
                    raise EventLibraryError('O2_COMPLETED_DELTA_REQUIRES_RESULT_RECONCILIATION')
            head = self._head_in_connection(connection, ticker)
            if head != bundle.base_library_version:
                raise StaleLibraryBaseError(
                    f"Bundle base V{bundle.base_library_version} is stale; Published is V{head}"
                )
            if any(str(row["ticker"]) != ticker for row in batch_rows):
                raise EventLibraryError("Delta batch ticker does not match Bundle ticker")
            next_version = head + 1
            event_id_map, fact_id_map = self._allocate_ids(connection, ticker, bundle)
            changed_revisions = []
            for revision in bundle.event_revisions:
                # Temporary identities necessarily introduce new content. For
                # stable IDs compare only the submitted objects, never a library.
                if revision.event_id in event_id_map or any(f.fact_id in fact_id_map for f in revision.facts):
                    changed_revisions.append(revision)
                    continue
                prior = self._event_from_connection(connection, ticker, _numeric_id(revision.event_id), head)
                value = revision.published().model_dump(mode="json")
                old = prior.model_dump(mode="json")
                value["facts"] = sorted(value["facts"], key=lambda f: f["fact_id"])
                old["facts"] = sorted(old["facts"], key=lambda f: f["fact_id"])
                if value != old:
                    changed_revisions.append(revision)
            has_library_changes = bool(changed_revisions or bundle.event_retirements)
            published_version = next_version if has_library_changes else head
            if has_library_changes:
                connection.execute(
                    """
                    INSERT INTO library_versions(
                        ticker,version,base_version,source_delta_batches_json,status,created_at
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    (
                        ticker,
                        next_version,
                        head,
                        _json(bundle.delta_batch_ids),
                        LibraryVersionStatus.WORKING.value,
                        _now(),
                    ),
                )
                self._write_event_revisions(
                    connection,
                    ticker,
                    next_version,
                    changed_revisions,
                    event_id_map,
                    fact_id_map,
                )
                self._write_retirements(connection, ticker, next_version, bundle, event_id_map)
                self._suppress_orphaned_facts(connection, ticker, next_version)
            counts = self._write_delta_dispositions(
                connection,
                ticker,
                bundle,
                event_id_map,
                fact_id_map,
                published_version,
            )
            self._write_reference_reviews(
                connection,
                ticker=ticker,
                run_id=bundle.run_id,
                decisions=bundle.reference_review_decisions,
                event_id_map=event_id_map,
                revised_events=bundle.event_revisions,
                frozen_as_of=frozen_as_of,
            )
            if has_library_changes:
                now = _now()
                from .admission_evidence import record
                connection.execute('INSERT OR IGNORE INTO event_publication_clocks VALUES(?,?,?)',(ticker,next_version,now))
                for row in connection.execute('SELECT fact_no,payload_json FROM canonical_fact_revisions WHERE ticker=? AND library_version=?',(ticker,next_version)):
                    record(connection,ticker,row['fact_no'],json.loads(row['payload_json']),next_version,now)
                connection.execute(
                    """
                    UPDATE library_versions SET status=?,published_at=?
                    WHERE ticker=? AND version=?
                    """,
                    (LibraryVersionStatus.PUBLISHED.value, now, ticker, next_version),
                )
                connection.execute(
                    """
                    INSERT INTO library_heads(ticker,published_version,updated_at) VALUES (?,?,?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        published_version=excluded.published_version,updated_at=excluded.updated_at
                    """,
                    (ticker, next_version, now),
                )
            status = (
                DeltaBatchStatus.PARTIAL_PUBLISHED
                if counts["pending"]
                else DeltaBatchStatus.PUBLISHED
            )
            result = PublicationResult(
                ticker=ticker,
                base_library_version=head,
                published_library_version=published_version,
                delta_batch_ids=bundle.delta_batch_ids,
                batch_status=status,
                event_id_map=event_id_map,
                fact_id_map=fact_id_map,
                applied_event_count=len(changed_revisions),
                pending_delta_count=counts["pending"],
                dropped_delta_count=counts["dropped"],
                duplicate_delta_count=counts["duplicate"],
            )
            if not counts['pending']:
                from .lifecycle import enqueue
                enqueue(connection,bundle.delta_batch_ids,now=datetime.now(UTC))
            for batch_id in bundle.delta_batch_ids:
                connection.execute(
                    """
                    UPDATE delta_batches SET status=?,bundle_run_id=?,bundle_hash=?,
                        source_bundle_hash=?,published_version=?,
                        publication_json=?,updated_at=? WHERE batch_id=?
                    """,
                    (
                        status.value,
                        bundle.run_id,
                        _bundle_hash(bundle),
                        _bundle_hash(source_bundle or bundle),
                        published_version,
                        _json(result.model_dump(mode="json")),
                        _now(),
                        batch_id,
                    ),
                )
                if import_diagnostics is not None:
                    raw_hash = str(import_diagnostics["raw_bundle_hash"])
                    connection.execute(
                        """
                        INSERT INTO bundle_import_diagnostics(
                            batch_id,published_version,raw_bundle_hash,diagnostics_json,created_at
                        ) VALUES (?,?,?,?,?)
                        ON CONFLICT(batch_id,published_version) DO UPDATE SET
                            raw_bundle_hash=excluded.raw_bundle_hash,
                            diagnostics_json=excluded.diagnostics_json
                        """,
                        (
                            batch_id,
                            published_version,
                            raw_hash,
                            _json(import_diagnostics),
                            _now(),
                        ),
                    )
            return result

    def _write_reference_reviews(
        self,
        connection: sqlite3.Connection,
        *,
        ticker: str,
        run_id: str,
        decisions: Sequence[ReferenceReviewDecision],
        event_id_map: dict[str, str],
        revised_events: Sequence[CanonicalEventRevision],
        frozen_as_of: datetime | None,
    ) -> None:
        decisions_by_event = {
            event_id_map.get(item.event_id, item.event_id): item for item in decisions
        }
        # Event fields written in this Bundle are the initial/current judgment. They are
        # scheduled once here and are not emitted as same-run review candidates.
        for revision in revised_events:
            stable_id = event_id_map.get(revision.event_id, revision.event_id)
            decision = decisions_by_event.get(stable_id)
            reviewed_at = (
                decision.reviewed_at
                if decision is not None
                else (frozen_as_of or datetime.now(UTC))
            )
            included = (
                decision.include_in_reference_view
                if decision is not None
                else revision.include_in_reference_view
            )
            anchor = event_review_anchor(revision.published())
            mode, reason, next_at = classify_review(
                anchor=anchor,
                as_of=reviewed_at,
                include_in_reference_view=included,
            )
            self._upsert_review_schedule(
                connection,
                ticker=ticker,
                event_no=_numeric_id(stable_id),
                anchor=anchor,
                reviewed_at=reviewed_at,
                next_at=(decision.next_review_at if decision is not None else next_at),
                mode=(decision.review_mode if decision is not None else mode),
                reason=(decision.candidate_reason if decision is not None else reason),
            )
            if decision is not None:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO reference_review_history(
                        ticker,review_run_id,event_no,reviewed_at,review_mode,
                        candidate_reason,changed,include_in_reference_view,decision_json
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        ticker,
                        run_id,
                        _numeric_id(stable_id),
                        decision.reviewed_at.isoformat(),
                        decision.review_mode.value,
                        decision.candidate_reason.value,
                        int(decision.changed),
                        int(decision.include_in_reference_view),
                        _json(decision.model_dump(mode="json")),
                    ),
                )
        for stable_id, decision in decisions_by_event.items():
            if any(
                event_id_map.get(item.event_id, item.event_id) == stable_id
                for item in revised_events
            ):
                continue
            event = self._event_from_connection(
                connection,
                ticker,
                _numeric_id(stable_id),
                self._head_in_connection(connection, ticker),
            )
            anchor = event_review_anchor(event)
            mode, reason, computed_next = classify_review(
                anchor=anchor,
                as_of=decision.reviewed_at,
                include_in_reference_view=decision.include_in_reference_view,
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO reference_review_history(
                    ticker,review_run_id,event_no,reviewed_at,review_mode,
                    candidate_reason,changed,include_in_reference_view,decision_json
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    ticker,
                    run_id,
                    _numeric_id(stable_id),
                    decision.reviewed_at.isoformat(),
                    decision.review_mode.value,
                    decision.candidate_reason.value,
                    int(decision.changed),
                    int(decision.include_in_reference_view),
                    _json(decision.model_dump(mode="json")),
                ),
            )
            self._upsert_review_schedule(
                connection,
                ticker=ticker,
                event_no=_numeric_id(stable_id),
                anchor=anchor,
                reviewed_at=decision.reviewed_at,
                next_at=(
                    decision.next_review_at
                    if decision.next_review_at is not None
                    else computed_next
                ),
                mode=decision.review_mode if decision.review_mode else mode,
                reason=decision.candidate_reason if decision.candidate_reason else reason,
            )

    @staticmethod
    def _upsert_review_schedule(
        connection: sqlite3.Connection,
        *,
        ticker: str,
        event_no: int,
        anchor: Any,
        reviewed_at: datetime,
        next_at: datetime | None,
        mode: ReferenceReviewMode,
        reason: ReferenceReviewReason,
    ) -> None:
        connection.execute(
            """
            INSERT INTO reference_review_schedule(
                ticker,event_no,occurrence_anchor,last_reviewed_at,next_review_at,
                review_mode,candidate_reason,updated_at
            ) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(ticker,event_no) DO UPDATE SET
                occurrence_anchor=excluded.occurrence_anchor,
                last_reviewed_at=excluded.last_reviewed_at,
                next_review_at=excluded.next_review_at,
                review_mode=excluded.review_mode,
                candidate_reason=excluded.candidate_reason,
                updated_at=excluded.updated_at
            """,
            (
                ticker,
                event_no,
                None if anchor is None else anchor.isoformat(),
                reviewed_at.astimezone(UTC).isoformat(),
                None if next_at is None else next_at.astimezone(UTC).isoformat(),
                mode.value,
                reason.value,
                _now(),
            ),
        )

    @staticmethod
    def _batch_rows(connection: sqlite3.Connection, batch_ids: Sequence[str]) -> list[sqlite3.Row]:
        return [
            row
            for batch_id in batch_ids
            if (
                row := connection.execute(
                    "SELECT * FROM delta_batches WHERE batch_id=?", (batch_id,)
                ).fetchone()
            )
            is not None
        ]

    @staticmethod
    def _reused_publication(
        rows: Sequence[sqlite3.Row], bundle: CanonicalRevisionBundle
    ) -> PublicationResult | None:
        if not rows or any(row["publication_json"] is None for row in rows):
            return None
        if any(str(row["bundle_run_id"]) != bundle.run_id for row in rows):
            return None
        expected_hashes={_bundle_hash(bundle)}
        if any(v._legacy_keep for v in bundle.residual_delta_resolutions):
            historical=bundle.model_dump(mode='json')
            for old,row in zip(bundle.residual_delta_resolutions,historical['residual_delta_resolutions']):
                if old._legacy_keep:row['resolution']='KEEP_PENDING'
            expected_hashes.add(hashlib.sha256(_json(historical).encode('utf-8')).hexdigest())
        if any(
            not expected_hashes.intersection({str(row["bundle_hash"]), str(row["source_bundle_hash"])})
            for row in rows
        ):
            raise EventLibraryError("published Bundle run_id was reused with different content")
        payloads = {str(row["publication_json"]) for row in rows}
        if len(payloads) != 1:
            raise EventLibraryError("Delta batches disagree on prior publication result")
        return PublicationResult.model_validate_json(next(iter(payloads)))

    def prior_publication(self, bundle: CanonicalRevisionBundle) -> PublicationResult | None:
        with self._read() as connection:
            rows = self._batch_rows(connection, bundle.delta_batch_ids)
            if len(rows) != len(bundle.delta_batch_ids):
                return None
            return self._reused_publication(rows, bundle)

    @staticmethod
    def _head_in_connection(connection: sqlite3.Connection, ticker: str) -> int:
        row = connection.execute(
            "SELECT published_version FROM library_heads WHERE ticker=?", (ticker,)
        ).fetchone()
        return 0 if row is None else int(row["published_version"])

    @staticmethod
    def _allocate_ids(
        connection: sqlite3.Connection,
        ticker: str,
        bundle: CanonicalRevisionBundle,
    ) -> tuple[dict[str, str], dict[str, str]]:
        connection.execute(
            "INSERT OR IGNORE INTO id_counters(ticker,next_event_no,next_fact_no) VALUES (?,1,1)",
            (ticker,),
        )
        row = connection.execute(
            "SELECT next_event_no,next_fact_no FROM id_counters WHERE ticker=?", (ticker,)
        ).fetchone()
        assert row is not None
        next_event = int(row["next_event_no"])
        next_fact = int(row["next_fact_no"])
        event_map: dict[str, str] = {}
        fact_map: dict[str, str] = {}
        for event in bundle.event_revisions:
            if event.event_id.startswith("T"):
                event_map[event.event_id] = f"E{next_event}"
                next_event += 1
            for fact in event.facts:
                if fact.fact_id.startswith("TF"):
                    fact_map[fact.fact_id] = f"F{next_fact}"
                    next_fact += 1
        connection.execute(
            "UPDATE id_counters SET next_event_no=?,next_fact_no=? WHERE ticker=?",
            (next_event, next_fact, ticker),
        )
        return event_map, fact_map

    def _write_event_revisions(
        self,
        connection: sqlite3.Connection,
        ticker: str,
        version: int,
        revisions: Sequence[CanonicalEventRevision],
        event_map: dict[str, str],
        fact_map: dict[str, str],
    ) -> None:
        for revision in revisions:
            stable_event_id = event_map.get(revision.event_id, revision.event_id)
            event_no = _numeric_id(stable_event_id)
            exists = connection.execute(
                "SELECT 1 FROM canonical_events WHERE ticker=? AND event_no=?",
                (ticker, event_no),
            ).fetchone()
            if exists is None:
                connection.execute(
                    "INSERT INTO canonical_events(ticker,event_no,created_version) VALUES (?,?,?)",
                    (ticker, event_no, version),
                )
            prior_state = connection.execute(
                "SELECT status FROM canonical_event_states WHERE ticker=? AND event_no=? ORDER BY library_version DESC LIMIT 1",
                (ticker, event_no),
            ).fetchone()
            if revision.status is CanonicalObjectStatus.ACTIVE and (prior_state is None or prior_state[0] != "ACTIVE"):
                connection.execute(
                    """
                    INSERT INTO canonical_event_states(
                        ticker,event_no,library_version,status,redirect_to_event_no
                    ) VALUES (?,?,?,?,NULL)
                    """,
                    (ticker, event_no, version, CanonicalObjectStatus.ACTIVE.value),
                )
            event_payload = revision.published().model_dump(mode="json", exclude={"facts"})
            event_payload["event_id"] = stable_event_id
            event_payload["related_event_ids"] = [
                event_map.get(item, item) for item in revision.related_event_ids
            ]
            event_payload["derived_from_event_ids"] = [
                event_map.get(item, item) for item in revision.derived_from_event_ids
            ]
            if revision.supersedes_event_id is not None:
                event_payload["supersedes_event_id"] = event_map.get(
                    revision.supersedes_event_id, revision.supersedes_event_id
                )
            prior_payload = connection.execute(
                "SELECT payload_json FROM canonical_event_revisions WHERE ticker=? AND event_no=? ORDER BY revision_no DESC LIMIT 1",
                (ticker, event_no),
            ).fetchone()
            if prior_payload is None or prior_payload[0] != _json(event_payload):
                revision_no = self._next_revision_no(connection, "canonical_event_revisions", "event_no", ticker, event_no)
                connection.execute("INSERT INTO canonical_event_revisions VALUES(?,?,?,?,?)",
                    (ticker, event_no, revision_no, version, _json(event_payload)))
            existing_members = {r[0] for r in connection.execute(
                "SELECT fact_no FROM event_fact_memberships WHERE ticker=? AND event_no=? AND valid_to_version IS NULL",
                (ticker, event_no))}
            wanted_members = {_numeric_id(fact_map.get(f.fact_id, f.fact_id)) for f in revision.facts} if revision.status is CanonicalObjectStatus.ACTIVE else set()
            for fact_no in existing_members - wanted_members:
                connection.execute("UPDATE event_fact_memberships SET valid_to_version=? WHERE ticker=? AND event_no=? AND fact_no=? AND valid_to_version IS NULL",
                    (version-1, ticker, event_no, fact_no))
            for fact in revision.facts:
                stable_fact_id = fact_map.get(fact.fact_id, fact.fact_id)
                fact_no = _numeric_id(stable_fact_id)
                fact_exists = connection.execute(
                    "SELECT 1 FROM canonical_facts WHERE ticker=? AND fact_no=?",
                    (ticker, fact_no),
                ).fetchone()
                if fact_exists is None:
                    connection.execute(
                        "INSERT INTO canonical_facts(ticker,fact_no,created_version) "
                        "VALUES (?,?,?)",
                        (ticker, fact_no, version),
                    )
                    if revision.status is CanonicalObjectStatus.ACTIVE:
                        connection.execute(
                            """
                            INSERT INTO canonical_fact_states(
                                ticker,fact_no,library_version,status,redirect_to_fact_no
                            ) VALUES (?,?,?,'ACTIVE',NULL)
                            """,
                            (ticker, fact_no, version),
                        )
                fact_payload = fact.published().model_dump(mode="json")
                fact_payload["fact_id"] = stable_fact_id
                latest = connection.execute(
                    """
                    SELECT payload_json FROM canonical_fact_revisions
                    WHERE ticker=? AND fact_no=? ORDER BY revision_no DESC LIMIT 1
                    """,
                    (ticker, fact_no),
                ).fetchone()
                if latest is None or str(latest["payload_json"]) != _json(fact_payload):
                    fact_revision_no = self._next_revision_no(
                        connection, "canonical_fact_revisions", "fact_no", ticker, fact_no
                    )
                    connection.execute(
                        """
                        INSERT INTO canonical_fact_revisions(
                            ticker,fact_no,revision_no,library_version,payload_json
                        ) VALUES (?,?,?,?,?)
                        """,
                        (ticker, fact_no, fact_revision_no, version, _json(fact_payload)),
                    )
                if revision.status is CanonicalObjectStatus.ACTIVE and fact_no not in existing_members:
                    connection.execute(
                        """
                        INSERT INTO event_fact_memberships(
                            ticker,event_no,fact_no,valid_from_version,valid_to_version
                        ) VALUES (?,?,?,?,NULL)
                        """,
                        (ticker, event_no, fact_no, version),
                    )
            self._replace_relations(connection, ticker, event_no, version, event_payload)

    @staticmethod
    def _next_revision_no(
        connection: sqlite3.Connection,
        table: str,
        id_column: str,
        ticker: str,
        object_no: int,
    ) -> int:
        row = connection.execute(
            f"SELECT MAX(revision_no) AS value FROM {table} WHERE ticker=? AND {id_column}=?",
            (ticker, object_no),
        ).fetchone()
        return 1 if row is None or row["value"] is None else int(row["value"]) + 1

    @staticmethod
    def _replace_relations(
        connection: sqlite3.Connection,
        ticker: str,
        event_no: int,
        version: int,
        payload: dict[str, Any],
    ) -> None:
        relations: list[tuple[str, str]] = []
        relations.extend(("RELATED", item) for item in payload["related_event_ids"])
        relations.extend(("DERIVED_FROM", item) for item in payload["derived_from_event_ids"])
        if payload.get("supersedes_event_id"):
            relations.append(("SUPERSEDES", str(payload["supersedes_event_id"])))
        wanted = {(kind, _numeric_id(target)) for kind, target in relations}
        existing = {tuple(r) for r in connection.execute(
            "SELECT relation_type,target_event_no FROM event_relations WHERE ticker=? AND source_event_no=? AND valid_to_version IS NULL",
            (ticker, event_no))}
        for kind, target in existing - wanted:
            connection.execute("UPDATE event_relations SET valid_to_version=? WHERE ticker=? AND source_event_no=? AND relation_type=? AND target_event_no=? AND valid_to_version IS NULL",
                (version-1, ticker, event_no, kind, target))
        for kind, target in wanted - existing:
            connection.execute("INSERT INTO event_relations VALUES(?,?,?,?,?,NULL)",
                (ticker, event_no, kind, target, version))

    @staticmethod
    def _write_retirements(
        connection: sqlite3.Connection,
        ticker: str,
        version: int,
        bundle: CanonicalRevisionBundle,
        event_map: dict[str, str],
    ) -> None:
        for retirement in bundle.event_retirements:
            source = event_map.get(retirement.event_id, retirement.event_id)
            target = event_map.get(retirement.redirect_to_event_id, retirement.redirect_to_event_id)
            status = (
                CanonicalObjectStatus.SUPPRESSED
                if retirement.reason == "SUPPRESSED_INVALID_OCCURRENCE"
                else CanonicalObjectStatus.MERGED
            )
            connection.execute(
                """
                INSERT INTO canonical_event_states(
                    ticker,event_no,library_version,status,redirect_to_event_no
                ) VALUES (?,?,?,?,?)
                """,
                (
                    ticker,
                    _numeric_id(source),
                    version,
                    status.value,
                    _numeric_id(target),
                ),
            )
            connection.execute(
                """
                UPDATE event_fact_memberships SET valid_to_version=?
                WHERE ticker=? AND event_no=? AND valid_to_version IS NULL
                """,
                (version - 1, ticker, _numeric_id(source)),
            )

    @staticmethod
    def _suppress_orphaned_facts(connection: sqlite3.Connection, ticker: str, version: int) -> None:
        rows = connection.execute(
            """
            SELECT facts.fact_no
            FROM canonical_facts facts
            WHERE facts.ticker=? AND facts.created_version<=?
              AND NOT EXISTS (
                SELECT 1 FROM event_fact_memberships members
                WHERE members.ticker=facts.ticker AND members.fact_no=facts.fact_no
                  AND members.valid_from_version<=?
                  AND (members.valid_to_version IS NULL OR members.valid_to_version>=?)
              )
              AND COALESCE((
                SELECT states.status FROM canonical_fact_states states
                WHERE states.ticker=facts.ticker AND states.fact_no=facts.fact_no
                  AND states.library_version<=?
                ORDER BY states.library_version DESC LIMIT 1
              ), 'ACTIVE')='ACTIVE'
            ORDER BY facts.fact_no
            """,
            (ticker, version, version, version, version),
        ).fetchall()
        for row in rows:
            connection.execute(
                """
                INSERT INTO canonical_fact_states(
                    ticker,fact_no,library_version,status,redirect_to_fact_no
                ) VALUES (?,?,?,'SUPPRESSED',NULL)
                """,
                (ticker, int(row["fact_no"]), version),
            )

    @staticmethod
    def _write_delta_dispositions(
        connection: sqlite3.Connection,
        ticker: str,
        bundle: CanonicalRevisionBundle,
        event_map: dict[str, str],
        fact_map: dict[str, str],
        published_version: int,
    ) -> dict[str, int]:
        del published_version
        closed_identities={}
        fact_placements: dict[str, list[tuple[str, str]]] = {}
        for event in bundle.event_revisions:
            stable_event = event_map.get(event.event_id, event.event_id)
            for fact in event.facts:
                stable_fact = fact_map.get(fact.fact_id, fact.fact_id)
                for delta_id in fact.consumes_delta_ids:
                    fact_placements.setdefault(delta_id, []).append((stable_event, stable_fact))
        residuals: dict[str, list[tuple[str, str | None, str | None]]] = {}
        for item in bundle.residual_delta_resolutions:
            target_event = (
                None
                if item.target_event_id is None
                else event_map.get(item.target_event_id, item.target_event_id)
            )
            target_fact = (
                None
                if item.target_fact_id is None
                else fact_map.get(item.target_fact_id, item.target_fact_id)
            )
            residuals.setdefault(item.delta_id, []).append(
                (item.resolution.value, target_event, target_fact)
            )
        counts = {"pending": 0, "dropped": 0, "duplicate": 0}
        now = _now()
        for batch_id in bundle.delta_batch_ids:
            rows = connection.execute(
                "SELECT * FROM delta_items WHERE batch_id=? ORDER BY delta_id", (batch_id,)
            ).fetchall()
            for row in rows:
                delta_id = str(row["delta_id"])
                placements = fact_placements.get(delta_id, [])
                explicit = residuals.get(delta_id, [])
                if len(placements) == 1 and not explicit:
                    target_event, target_fact = placements[0]
                    resolution = "PUBLISHED_FACT"
                elif not placements and len(explicit) == 1:
                    resolution, target_event, target_fact = explicit[0]
                    if resolution == DeltaResolution.DUPLICATE_FACT.value and (
                        target_event is None or target_fact is None
                    ):
                        resolution, target_event, target_fact = (
                            DeltaResolution.DROP_INVALID.value,
                            None,
                            None,
                        )
                else:
                    # Missing, conflicting, or multiply placed mappings never
                    # delete Canonical content and never roll back the batch.
                    resolution, target_event, target_fact = (
                        DeltaResolution.DROP_INVALID.value,
                        None,
                        None,
                    )
                status = (
                    "RESOLVED"
                )
                if resolution == DeltaResolution.DROP_INVALID.value:
                    counts["dropped"] += 1
                elif resolution == DeltaResolution.DUPLICATE_FACT.value:
                    counts["duplicate"] += 1
                event_no = None if target_event is None else _numeric_id(target_event)
                fact_no = None if target_fact is None else _numeric_id(target_fact)
                closed_identities.setdefault(row['runtime_scope'],[]).append(row['runtime_atomic_id'])
                connection.execute(
                    """
                    UPDATE delta_items SET status=?,resolution=?,target_event_no=?,target_fact_no=?
                    WHERE batch_id=? AND delta_id=?
                    """,
                    (status, resolution, event_no, fact_no, batch_id, delta_id),
                )
                connection.execute("UPDATE delta_items SET status='RESOLVED',resolution=?,target_event_no=?,target_fact_no=? "
                                   "WHERE runtime_scope=? AND runtime_atomic_id=? AND runtime_atomic_version=? "
                                   "AND runtime_signature=? AND status='PENDING'",
                                   (resolution,event_no,fact_no,row['runtime_scope'],row['runtime_atomic_id'],
                                    row['runtime_atomic_version'],row['runtime_signature']))
                connection.execute(
                    """
                    INSERT INTO runtime_atomic_mappings(
                        runtime_scope,runtime_atomic_id,runtime_atomic_version,runtime_signature,
                        disposition,canonical_event_no,canonical_fact_no,last_delta_batch,updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(runtime_scope,runtime_atomic_id) DO UPDATE SET
                        runtime_atomic_version=excluded.runtime_atomic_version,
                        runtime_signature=excluded.runtime_signature,
                        disposition=excluded.disposition,
                        canonical_event_no=excluded.canonical_event_no,
                        canonical_fact_no=excluded.canonical_fact_no,
                        last_delta_batch=excluded.last_delta_batch,
                        updated_at=excluded.updated_at
                    """,
                    (
                        str(row["runtime_scope"]),
                        str(row["runtime_atomic_id"]),
                        int(row["runtime_atomic_version"]),
                        str(row["runtime_signature"]),
                        resolution,
                        event_no,
                        fact_no,
                        batch_id,
                        now,
                    ),
                )
        for scope,identities in closed_identities.items():
            EventLibraryRepository._close_settled_batches(connection,scope,identities)
        return counts
