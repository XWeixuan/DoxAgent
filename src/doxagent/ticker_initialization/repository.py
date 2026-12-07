"""SQLite truth, short transactions, fencing, immutable executions and outbox."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from .schema import (
    BudgetExhausted,
    InitializationError,
    Lease,
    LeaseLost,
    NodeRecord,
    NodeResult,
    NodeSpec,
    RunRecord,
    RunStatus,
    progress_phase,
    semantic_day,
    utc_now,
)
from .targets import historical_failed_node_keys


class InitializationRepository:
    def __init__(self, path: str | Path, *, initialize: bool = True) -> None:
        self.path = Path(path).resolve()
        self.busy_timeout_seconds = 30 if initialize else 0.1
        from doxagent.v2_read.native_content import NativeContent

        self.content = NativeContent(self.path)
        if not initialize:
            if not self.path.is_file():
                raise ValueError("Initialization database has not been migrated")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS initialization_runs (
                    id TEXT PRIMARY KEY, ticker TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS maintenance_control (
                    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 1, reason TEXT NOT NULL
                );
                INSERT OR IGNORE INTO maintenance_control(id,enabled,revision,reason)
                    VALUES(1,0,1,'Storage lifecycle governance: O3 remains disabled');
                CREATE TABLE IF NOT EXISTS v2_consumer_control (
                    ticker TEXT PRIMARY KEY, epoch INTEGER NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ticker_operations (
                    ticker TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
                    owner TEXT, token INTEGER NOT NULL DEFAULT 0,
                    lease_until REAL NOT NULL DEFAULT 0,
                    execution_lane TEXT NOT NULL DEFAULT 'normal',
                    repair_incident_id TEXT,
                    repair_round_id TEXT
                );
                CREATE TABLE IF NOT EXISTS initialization_nodes (
                    run_id TEXT NOT NULL, node_key TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(run_id,node_key)
                );
                CREATE TABLE IF NOT EXISTS initialization_attempts (
                    execution_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    node_key TEXT NOT NULL, generation INTEGER NOT NULL,
                    ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 1 AND 2),
                    payload TEXT NOT NULL,
                    UNIQUE(run_id,node_key,generation,ordinal)
                );
                CREATE TABLE IF NOT EXISTS initialization_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v2_model_invocations (
                    id TEXT PRIMARY KEY,ticker TEXT,run_id TEXT,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS initialization_outbox (
                    run_id TEXT PRIMARY KEY, state_seq INTEGER NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS activation_revisions (
                    revision_id TEXT PRIMARY KEY, ticker TEXT NOT NULL,
                    base_revision TEXT, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ticker_active_revision (
                    ticker TEXT PRIMARY KEY, revision_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS activation_worker_ack (
                    ticker TEXT NOT NULL, worker TEXT NOT NULL,
                    revision_id TEXT NOT NULL, heartbeat REAL NOT NULL,
                    PRIMARY KEY(ticker, worker)
                );
                CREATE TABLE IF NOT EXISTS initialization_repair_incidents (
                    id TEXT PRIMARY KEY,
                    initialization_id TEXT NOT NULL UNIQUE,
                    ticker TEXT NOT NULL,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS initialization_repair_rounds (
                    id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    UNIQUE(incident_id,seq)
                );
                CREATE TABLE IF NOT EXISTS initialization_repair_node_budgets (
                    incident_id TEXT NOT NULL,
                    node_key TEXT NOT NULL,
                    rounds_started INTEGER NOT NULL CHECK(rounds_started BETWEEN 0 AND 3),
                    payload TEXT NOT NULL,
                    PRIMARY KEY(incident_id,node_key)
                );
                CREATE TABLE IF NOT EXISTS initialization_repair_issue_entries (
                    entry_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    round_id TEXT,
                    kind TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cdecr_dispatches (
                    dispatch_id TEXT PRIMARY KEY,
                    initialization_id TEXT NOT NULL,
                    node_key TEXT NOT NULL,
                    execution_id TEXT NOT NULL,
                    execution_identity TEXT NOT NULL,
                    execution_version TEXT NOT NULL,
                    input_ref TEXT,
                    input_hash TEXT,
                    status TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 0,
                    owner TEXT,
                    lease_until REAL NOT NULL DEFAULT 0,
                    heartbeat REAL,
                    result_ref TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(initialization_id,node_key,execution_id)
                );
                CREATE INDEX IF NOT EXISTS initialization_repair_incident_status
                    ON initialization_repair_incidents(status,updated_at);
                CREATE INDEX IF NOT EXISTS initialization_repair_round_incident
                    ON initialization_repair_rounds(incident_id,seq);
                CREATE INDEX IF NOT EXISTS initialization_repair_issue_incident
                    ON initialization_repair_issue_entries(incident_id,created_at);
                CREATE INDEX IF NOT EXISTS cdecr_dispatch_claim
                    ON cdecr_dispatches(execution_identity,status,lease_until,created_at);
            """)
            from .maintenance_control import install
            install(db)
            columns = {row[1] for row in db.execute("PRAGMA table_info(ticker_operations)")}
            if "execution_lane" not in columns:
                db.execute(
                    "ALTER TABLE ticker_operations ADD COLUMN "
                    "execution_lane TEXT NOT NULL DEFAULT 'normal'"
                )
            if "repair_incident_id" not in columns:
                db.execute("ALTER TABLE ticker_operations ADD COLUMN repair_incident_id TEXT")
            if "repair_round_id" not in columns:
                db.execute("ALTER TABLE ticker_operations ADD COLUMN repair_round_id TEXT")
            dispatch_columns = {row[1] for row in db.execute("PRAGMA table_info(cdecr_dispatches)")}
            if "input_ref" not in dispatch_columns:
                db.execute("ALTER TABLE cdecr_dispatches ADD COLUMN input_ref TEXT")
            if "input_hash" not in dispatch_columns:
                db.execute("ALTER TABLE cdecr_dispatches ADD COLUMN input_hash TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS ticker_operations_lane_lease "
                "ON ticker_operations(execution_lane,lease_until)"
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=self.busy_timeout_seconds)
        db.row_factory = self.content.row
        db.execute(f"PRAGMA busy_timeout={round(self.busy_timeout_seconds * 1000)}")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def submit(
        self,
        ticker: str,
        cutoff: datetime,
        plan: list[NodeSpec],
        *,
        reinitialize: bool = False,
        running_mode="FULL",
        operation_kind: str | None = None,
        expected_base_revision: str | None = None,
        control_operation_id: str | None = None,
        control_epoch: int | None = None,
    ) -> RunRecord:
        ticker = ticker.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", ticker):
            raise ValueError("US ticker required")
        if cutoff.tzinfo is None:
            raise ValueError("research cutoff must include timezone")
        self._validate_plan(plan)
        with self._write() as db:
            if control_operation_id:
                prior = db.execute(
                    "SELECT payload FROM initialization_runs WHERE "
                    "json_extract(payload,'$.control_operation_id')=?",
                    (control_operation_id,),
                ).fetchone()
                if prior:
                    return RunRecord.model_validate_json(prior[0])
            if db.execute("SELECT 1 FROM ticker_operations WHERE ticker=?", (ticker,)).fetchone():
                raise InitializationError("DUPLICATE_ACTIVE_INITIALIZATION")
            active = db.execute(
                "SELECT revision_id FROM ticker_active_revision WHERE ticker=?", (ticker,)
            ).fetchone()
            if expected_base_revision is not None and (
                active is None or active[0] != expected_base_revision
            ):
                raise InitializationError("active revision changed before operator submission")
            if active:
                prior_revision = json.loads(db.execute("SELECT payload FROM activation_revisions WHERE revision_id=?", (active[0],)).fetchone()[0])
                if prior_revision.get("running_mode", "FULL") == "FULL" and running_mode == "LIGHTWEIGHT" and operation_kind != "SWITCH_RUNNING_MODE":
                    raise InitializationError("MODE_SWITCH_REQUIRES_CONTROL_OPERATION")
                if prior_revision.get("running_mode", "FULL") == "LIGHTWEIGHT" and running_mode != "LIGHTWEIGHT":
                    raise InitializationError("REVERSE_MODE_UNSUPPORTED")
            previous = [
                RunRecord.model_validate_json(row[0])
                for row in db.execute(
                    "SELECT payload FROM initialization_runs WHERE ticker=?", (ticker,)
                )
            ]
            if not reinitialize and (
                active
                or any(
                    run.status == RunStatus.SUCCEEDED
                    and run.operation_kind in {"INITIALIZE", "REINITIALIZE"}
                    for run in previous
                )
            ):
                raise InitializationError("ALREADY_INITIALIZED")
            run = RunRecord(
                running_mode=running_mode,
                document2_schema_version="document2.v2.1",
                document3_orchestration_version="v2.1",
                initialization_id=f"init-{ticker.lower()}-{uuid4().hex}",
                ticker=ticker,
                research_cutoff_at=cutoff,
                semantic_day=semantic_day(cutoff),
                base_revision=active[0] if active else None,
                control_epoch=control_epoch,
                control_operation_id=control_operation_id,
                operation_kind=operation_kind or ("REINITIALIZE" if reinitialize else "INITIALIZE"),
            )
            db.execute(
                "INSERT INTO initialization_runs VALUES (?,?,?)",
                (
                    run.initialization_id,
                    ticker,
                    self.content.encode(run.model_dump(mode="json")),
                ),
            )
            db.execute(
                "INSERT INTO ticker_operations(ticker,run_id) VALUES (?,?)",
                (
                    ticker,
                    run.initialization_id,
                ),
            )
            for spec in plan:
                self._save_node(db, run.initialization_id, NodeRecord(**spec.model_dump()))
            reason = plan[0].inputs.get("operator_reason") or plan[0].inputs.get("_operator_reason")
            self._event(
                db,
                run,
                "submitted",
                {"reason": reason, "actor": "local_operator"} if reason else {},
            )
            return run

    @staticmethod
    def _validate_plan(plan: list[NodeSpec]) -> None:
        keys = {node.key for node in plan}
        if not plan or len(keys) != len(plan):
            raise ValueError("plan must contain unique nodes")
        done: set[str] = set()
        while len(done) < len(keys):
            ready = {n.key for n in plan if set(n.dependencies) <= done} - done
            if not ready:
                raise ValueError("cyclic or missing node dependencies")
            done |= ready

    def get(self, run_id: str) -> RunRecord:
        with self._connection() as db:
            return self._run(db, run_id)

    def by_control_operation(self, operation_id: str) -> RunRecord | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT payload FROM initialization_runs WHERE "
                "json_extract(payload,'$.control_operation_id')=?",
                (operation_id,),
            ).fetchone()
        return None if row is None else RunRecord.model_validate_json(row[0])

    @staticmethod
    def _run(db: sqlite3.Connection, run_id: str) -> RunRecord:
        row = db.execute("SELECT payload FROM initialization_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return RunRecord.model_validate_json(row[0])

    def nodes(self, run_id: str, *, top_level_only: bool = False) -> list[NodeRecord]:
        query = "SELECT payload FROM initialization_nodes WHERE run_id=?"
        if top_level_only:
            # Filter before the native-content row factory hydrates receipts.
            # Scheduling roots must not materialize every historical child.
            query += " AND COALESCE(json_extract(payload,'$.inputs.managed_by'),'')=''"
        query += " ORDER BY rowid"
        with self._connection() as db:
            nodes = [NodeRecord.model_validate_json(row[0]) for row in db.execute(query, (run_id,))]
        # Large inputs may themselves be native-content references. Keep the
        # original ownership semantics after hydrating those rare candidates.
        return [n for n in nodes if not n.inputs.get("managed_by")] if top_level_only else nodes

    def node(self, run_id: str, key: str) -> NodeRecord:
        """Read one durable node without hydrating unrelated execution history."""
        with self._connection() as db:
            return self._node(db, run_id, key)

    @staticmethod
    def _node(db: sqlite3.Connection, run_id: str, key: str) -> NodeRecord:
        row = db.execute(
            "SELECT payload FROM initialization_nodes WHERE run_id=? AND node_key=?", (run_id, key)
        ).fetchone()
        if row is None:
            raise KeyError(key)
        return NodeRecord.model_validate_json(row[0])

    def _save_node(self, db: sqlite3.Connection, run_id: str, node: NodeRecord) -> None:
        db.execute(
            """INSERT INTO initialization_nodes VALUES (?,?,?)
            ON CONFLICT(run_id,node_key) DO UPDATE SET payload=excluded.payload
            WHERE initialization_nodes.payload IS NOT excluded.payload""",
            (
                run_id,
                node.key,
                self.content.encode(node.model_dump(mode="json")),
            ),
        )
        if node.execution_id:
            db.execute(
                """INSERT INTO initialization_attempts VALUES (?,?,?,?,?,?)
                ON CONFLICT(execution_id) DO UPDATE SET payload=excluded.payload""",
                (
                    node.execution_id,
                    run_id,
                    node.key,
                    node.generation,
                    node.ordinal,
                    self.content.encode(node.model_dump(mode="json")),
                ),
            )

    def _event(
        self,
        db: sqlite3.Connection,
        run: RunRecord,
        kind: str,
        payload: dict[str, Any],
    ) -> None:
        run.state_seq += 1
        run.updated_at = utc_now()
        db.execute(
            "UPDATE initialization_runs SET payload=? WHERE id=?",
            (
                self.content.encode(run.model_dump(mode="json")),
                run.initialization_id,
            ),
        )
        db.execute(
            "INSERT INTO initialization_events(run_id,kind,payload,created_at) VALUES(?,?,?,?)",
            (run.initialization_id, kind, self.content.encode(payload), run.updated_at.isoformat()),
        )
        # Explicit allowlist: never mirror frozen inputs, node receipts, or model text.
        summary = run.model_dump(mode="json", exclude={"error"})
        summary["has_error"] = run.error is not None
        failed = db.execute(
            "SELECT node_key FROM initialization_nodes WHERE run_id=? "
            "AND json_extract(payload,'$.status')='FAILED' ORDER BY rowid LIMIT 10",
            (run.initialization_id,),
        ).fetchall()
        summary["failed_nodes"] = [str(row[0])[:96] for row in failed]
        summary["diagnostics_count"] = db.execute(
            "SELECT COALESCE(SUM(COALESCE("
            "json_array_length(payload,'$.result.quality_annotations'),0)"
            "+CASE WHEN json_extract(payload,'$.status')='FAILED' THEN 1 ELSE 0 END),0) "
            "FROM initialization_nodes WHERE run_id=?",
            (run.initialization_id,),
        ).fetchone()[0]
        revision_row = db.execute(
            "SELECT payload FROM activation_revisions WHERE revision_id=?",
            (run.initialization_id + "-activation",),
        ).fetchone()
        summary["activation_manifest"] = {}
        if revision_row:
            revision = json.loads(revision_row[0])
            summary["activation_manifest"] = {
                "revision_id": revision["revision_id"],
                "base_revision": revision["base_revision"],
                "artifacts": {
                    role: {
                        key: (value[:160] if isinstance(value, str) else value)
                        for key, value in reference.items()
                        if key in {"run_id", "initialization_id", "version", "sha256"}
                        and isinstance(value, (str, int))
                    }
                    for role, reference in revision["artifacts"].items()
                    if role
                    in {
                        "document1",
                        "document2",
                        "document3",
                        "event_library",
                        "monitoring_configuration",
                    }
                    and isinstance(reference, dict)
                },
            }
        action = db.execute(
            "SELECT kind,payload,created_at FROM initialization_events WHERE run_id=? "
            "AND (kind LIKE 'manual.%' OR (kind='submitted' "
            "AND json_extract(payload,'$.reason') IS NOT NULL)) "
            "ORDER BY rowid DESC LIMIT 1",
            (run.initialization_id,),
        ).fetchone()
        summary["last_operator_action"] = {}
        if action:
            operation = json.loads(action[1])
            summary["last_operator_action"] = {
                "kind": action[0],
                "actor": "local_operator",
                "at": action[2],
                "reason_sha256": hashlib.sha256(
                    str(operation.get("reason", "")).encode()
                ).hexdigest(),
            }
        db.execute(
            """INSERT INTO initialization_outbox VALUES(?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET state_seq=excluded.state_seq,
            payload=excluded.payload""",
            (
                run.initialization_id,
                run.state_seq,
                json.dumps(summary),
            ),
        )

    def claim(
        self, owner: str, *, lease_seconds: float = 60, permit: Callable[[str], bool] | None = None
    ) -> Lease | None:
        with self._write() as db:
            row = db.execute(
                """SELECT o.* FROM ticker_operations o
                JOIN initialization_runs r ON r.id=o.run_id
                LEFT JOIN v2_consumer_control c ON c.ticker=o.ticker
                WHERE o.execution_lane='normal' AND o.lease_until<=? AND (c.ticker IS NULL OR
                    json_extract(c.payload,'$.initialization_allowed')=1)
                AND NOT EXISTS (
                    SELECT 1 FROM cdecr_dispatches d
                    JOIN initialization_nodes n
                      ON n.run_id=d.initialization_id AND n.node_key=d.node_key
                    WHERE d.initialization_id=o.run_id
                      AND d.status IN ('QUEUED','RUNNING')
                      AND json_extract(n.payload,'$.status')='RUNNING'
                      AND json_extract(n.payload,'$.execution_id')=d.execution_id
                )
                ORDER BY r.rowid LIMIT 1""",
                (time.time(),),
            ).fetchone()
            if row is None:
                return None
            run = self._run(db, row["run_id"])
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
                return None
            if permit is not None and not permit(run.initialization_id):
                return None  # No dispatch, attempt charge, or run status transition.
            token = row["token"] + 1
            db.execute(
                "UPDATE ticker_operations SET owner=?,token=?,lease_until=? WHERE ticker=?",
                (owner, token, time.time() + lease_seconds, run.ticker),
            )
            run.status = RunStatus.RUNNING
            self._event(db, run, "claimed", {"token": token})
            return Lease(initialization_id=run.initialization_id, owner=owner, token=token)

    def claim_repair(
        self,
        run_id: str,
        incident_id: str,
        round_id: str,
        owner: str,
        *,
        lease_seconds: float = 60,
    ) -> Lease | None:
        """Claim exactly one routed repair execution; no queue fallback is permitted."""

        with self._write() as db:
            from doxagent.v2_control.mirror import migrate

            migrate(db)
            row = db.execute(
                """SELECT o.* FROM ticker_operations o
                JOIN initialization_runs r ON r.id=o.run_id
                LEFT JOIN v2_consumer_control c ON c.ticker=o.ticker
                WHERE o.run_id=? AND o.execution_lane='repair'
                AND o.repair_incident_id=? AND o.repair_round_id=?
                AND o.lease_until<=? AND (c.ticker IS NULL OR
                    (json_extract(c.payload,'$.initialization_allowed')=1 AND
                     json_extract(c.payload,'$.epoch')=
                     json_extract(r.payload,'$.control_epoch')))
                AND NOT EXISTS (
                    SELECT 1 FROM cdecr_dispatches d
                    JOIN initialization_nodes n
                      ON n.run_id=d.initialization_id AND n.node_key=d.node_key
                    WHERE d.initialization_id=o.run_id
                      AND d.status IN ('QUEUED','RUNNING')
                      AND json_extract(n.payload,'$.status')='RUNNING'
                      AND json_extract(n.payload,'$.execution_id')=d.execution_id
                )""",
                (run_id, incident_id, round_id, time.time()),
            ).fetchone()
            if row is None:
                return None
            run = self._run(db, run_id)
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
                return None
            token = row["token"] + 1
            db.execute(
                "UPDATE ticker_operations SET owner=?,token=?,lease_until=? WHERE run_id=?",
                (owner, token, time.time() + lease_seconds, run_id),
            )
            run.status = RunStatus.RUNNING
            self._event(
                db,
                run,
                "repair.claimed",
                {"token": token, "incident_id": incident_id, "round_id": round_id},
            )
            return Lease(initialization_id=run_id, owner=owner, token=token)

    def repair_route(self, run_id: str) -> dict[str, str] | None:
        """Return the active immutable prompt/execution routing identity."""

        with self._connection() as db:
            row = db.execute(
                "SELECT execution_lane,repair_incident_id,repair_round_id "
                "FROM ticker_operations WHERE run_id=?",
                (run_id,),
            ).fetchone()
        if row is None or row[0] != "repair" or not row[1] or not row[2]:
            return None
        return {"incident_id": str(row[1]), "round_id": str(row[2])}

    @staticmethod
    def _fence(db: sqlite3.Connection, lease: Lease) -> None:
        row = db.execute(
            "SELECT * FROM ticker_operations WHERE run_id=?", (lease.initialization_id,)
        ).fetchone()
        if (
            row is None
            or row["owner"] != lease.owner
            or row["token"] != lease.token
            or (row["lease_until"] <= time.time())
        ):
            raise LeaseLost("initialization lease expired or superseded")

    def heartbeat(self, lease: Lease, *, lease_seconds: float = 60) -> None:
        with self._write() as db:
            self._fence(db, lease)
            db.execute(
                "UPDATE ticker_operations SET lease_until=? WHERE run_id=?",
                (
                    time.time() + lease_seconds,
                    lease.initialization_id,
                ),
            )

    def assert_lease(self, lease: Lease) -> None:
        """Read-only fencing check for owned local execution processes."""
        with self._connection() as db:
            self._fence(db, lease)

    def release_lease(self, lease: Lease) -> None:
        """Release workflow ownership while keeping its durable ticker operation active."""

        with self._write() as db:
            self._fence(db, lease)
            db.execute(
                "UPDATE ticker_operations SET owner=NULL,lease_until=0 WHERE run_id=?",
                (lease.initialization_id,),
            )

    def enqueue_cdecr_dispatch(
        self,
        lease: Lease,
        key: str,
        *,
        execution_identity: str,
    ) -> str:
        """Persist one dispatch per immutable node execution."""

        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.status != "RUNNING" or not node.execution_id:
                raise InitializationError("CDECR dispatch requires a running node execution")
            digest = hashlib.sha256(
                f"{lease.initialization_id}:{key}:{node.execution_id}".encode()
            ).hexdigest()[:24]
            dispatch_id = f"cdecr-dispatch:{digest}"
            now = utc_now().isoformat()
            run = self._run(db, lease.initialization_id)
            input_ref, input_hash = self._cdecr_input_identity(run, node)
            db.execute(
                """INSERT INTO cdecr_dispatches(
                    dispatch_id,initialization_id,node_key,execution_id,
                    execution_identity,execution_version,input_ref,input_hash,
                    status,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,'QUEUED',?,?)
                ON CONFLICT(initialization_id,node_key,execution_id) DO NOTHING""",
                (
                    dispatch_id,
                    lease.initialization_id,
                    key,
                    node.execution_id,
                    execution_identity,
                    self.content.encode(node.execution_version),
                    input_ref,
                    input_hash,
                    now,
                    now,
                ),
            )
            row = db.execute(
                "SELECT dispatch_id,status FROM cdecr_dispatches "
                "WHERE initialization_id=? AND node_key=? AND execution_id=?",
                (lease.initialization_id, key, node.execution_id),
            ).fetchone()
            assert row is not None
            if row[1] in {"FAILED", "CANCELLED"}:
                raise InitializationError(f"CDECR dispatch is terminal: {row[1]}")
            dispatch_id = str(row[0])
            node.receipt.update(
                {"cdecr_dispatch_id": dispatch_id, "cdecr_dispatch_status": str(row[1])}
            )
            self._save_node(db, lease.initialization_id, node)
            return dispatch_id

    @staticmethod
    def _cdecr_input_identity(run: RunRecord, node: NodeRecord) -> tuple[str, str]:
        input_ref = f"initialization-node:{run.initialization_id}:{node.key}:{node.execution_id}"
        payload = {
            "initialization_id": run.initialization_id,
            "ticker": run.ticker,
            "research_cutoff_at": run.research_cutoff_at.isoformat(),
            "node_key": node.key,
            "execution_id": node.execution_id,
            "execution_version": node.execution_version,
            "inputs": node.inputs,
        }
        digest = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
        ).hexdigest()
        return input_ref, digest

    def cdecr_dispatch_input_matches(self, dispatch: dict[str, Any], node: NodeRecord) -> bool:
        run = self.get(str(dispatch["initialization_id"]))
        expected_ref, expected_hash = self._cdecr_input_identity(run, node)
        return (
            dispatch.get("input_ref") == expected_ref
            and dispatch.get("input_hash") == expected_hash
        )

    def cdecr_dispatch(self, dispatch_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM cdecr_dispatches WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
        return None if row is None else dict(row)

    def claim_cdecr_dispatch(
        self,
        owner: str,
        execution_identity: str,
        *,
        lease_seconds: float = 60,
    ) -> tuple[dict[str, Any], Lease] | None:
        """Claim one routed dispatch and its workflow fence in the same transaction.

        The producer's execution version is retained on the dispatch for audit only. A
        rolling deployment must not make already-persisted work unclaimable.
        """

        now = time.time()
        with self._write() as db:
            repair_round = (
                execution_identity.removeprefix("repair:")
                if execution_identity.startswith("repair:")
                else None
            )
            lane_filter = (
                "o.execution_lane='repair' AND o.repair_round_id=?"
                if repair_round is not None
                else "o.execution_lane='normal'"
            )
            route_params: list[object] = [execution_identity]
            if repair_round is not None:
                route_params.append(repair_round)
            # Cancel dispatches that can no longer represent the active node execution or
            # the executor lane. Leaving one QUEUED would otherwise exclude the ordinary
            # initialization worker forever.
            db.execute(
                f"""UPDATE cdecr_dispatches AS d
                SET status='CANCELLED',lease_until=0,owner=NULL,
                    error='CDECR dispatch no longer matches the active execution route',
                    updated_at=?
                WHERE d.status IN ('QUEUED','RUNNING')
                  AND EXISTS (
                    SELECT 1 FROM ticker_operations o
                    WHERE o.run_id=d.initialization_id AND {lane_filter}
                  )
                  AND (
                    d.execution_identity<>?
                    OR NOT EXISTS (
                      SELECT 1 FROM initialization_nodes n
                      WHERE n.run_id=d.initialization_id AND n.node_key=d.node_key
                        AND json_extract(n.payload,'$.status')='RUNNING'
                        AND json_extract(n.payload,'$.execution_id')=d.execution_id
                    )
                  )""",
                [utc_now().isoformat(), *route_params[1:], route_params[0]],
            )
            params: list[object] = [execution_identity]
            if repair_round is not None:
                params.append(repair_round)
            params.extend([now, now])
            row = db.execute(
                f"""SELECT d.* FROM cdecr_dispatches d
                JOIN ticker_operations o ON o.run_id=d.initialization_id
                WHERE d.execution_identity=?
                AND {lane_filter}
                AND (d.status='QUEUED' OR (d.status='RUNNING' AND d.lease_until<=?))
                AND o.lease_until<=?
                ORDER BY d.created_at LIMIT 1""",
                params,
            ).fetchone()
            if row is None:
                return None
            operation = db.execute(
                "SELECT token FROM ticker_operations WHERE run_id=?",
                (row["initialization_id"],),
            ).fetchone()
            assert operation is not None
            token = int(operation[0]) + 1
            generation = int(row["generation"]) + 1
            expires = now + lease_seconds
            db.execute(
                "UPDATE ticker_operations SET owner=?,token=?,lease_until=? WHERE run_id=?",
                (owner, token, expires, row["initialization_id"]),
            )
            db.execute(
                """UPDATE cdecr_dispatches SET status='RUNNING',generation=?,owner=?,
                lease_until=?,heartbeat=?,updated_at=?,error=NULL WHERE dispatch_id=?""",
                (
                    generation,
                    owner,
                    expires,
                    now,
                    utc_now().isoformat(),
                    row["dispatch_id"],
                ),
            )
            claimed = dict(row)
            claimed.update(
                {
                    "status": "RUNNING",
                    "generation": generation,
                    "owner": owner,
                    "lease_until": expires,
                    "heartbeat": now,
                }
            )
            return claimed, Lease(
                initialization_id=str(row["initialization_id"]), owner=owner, token=token
            )

    def heartbeat_cdecr_dispatch(
        self,
        lease: Lease,
        dispatch_id: str,
        generation: int,
        *,
        lease_seconds: float = 60,
    ) -> None:
        now = time.time()
        with self._write() as db:
            self._fence(db, lease)
            row = db.execute(
                "SELECT owner,generation,status FROM cdecr_dispatches WHERE dispatch_id=?",
                (dispatch_id,),
            ).fetchone()
            if (
                row is None
                or row[0] != lease.owner
                or int(row[1]) != generation
                or row[2] != "RUNNING"
            ):
                raise LeaseLost("CDECR dispatch lease expired or superseded")
            expires = now + lease_seconds
            db.execute(
                "UPDATE ticker_operations SET lease_until=? WHERE run_id=?",
                (expires, lease.initialization_id),
            )
            db.execute(
                "UPDATE cdecr_dispatches SET lease_until=?,heartbeat=?,updated_at=? "
                "WHERE dispatch_id=?",
                (expires, now, utc_now().isoformat(), dispatch_id),
            )

    def settle_cdecr_dispatch(
        self,
        lease: Lease,
        dispatch_id: str,
        generation: int,
        *,
        status: str,
        result_ref: str | None = None,
        error: str | None = None,
    ) -> None:
        if status not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            raise ValueError("invalid CDECR dispatch terminal status")
        with self._write() as db:
            self._fence(db, lease)
            row = db.execute(
                "SELECT owner,generation,status,node_key FROM cdecr_dispatches WHERE dispatch_id=?",
                (dispatch_id,),
            ).fetchone()
            if (
                row is None
                or row[0] != lease.owner
                or int(row[1]) != generation
                or row[2] != "RUNNING"
            ):
                raise LeaseLost("CDECR dispatch settlement lost its fence")
            db.execute(
                """UPDATE cdecr_dispatches SET status=?,lease_until=0,
                result_ref=?,error=?,updated_at=? WHERE dispatch_id=?""",
                (status, result_ref, error, utc_now().isoformat(), dispatch_id),
            )
            node = self._node(db, lease.initialization_id, str(row[3]))
            node.receipt.update({"cdecr_dispatch_id": dispatch_id, "cdecr_dispatch_status": status})
            self._save_node(db, lease.initialization_id, node)
            db.execute(
                "UPDATE ticker_operations SET owner=NULL,lease_until=0 WHERE run_id=?",
                (lease.initialization_id,),
            )

    def release_cdecr_dispatch(
        self,
        lease: Lease,
        dispatch_id: str,
        generation: int,
        *,
        reason: str,
    ) -> None:
        """Return a gracefully interrupted dispatch to its durable queue."""

        with self._write() as db:
            self._fence(db, lease)
            row = db.execute(
                "SELECT owner,generation,status,node_key FROM cdecr_dispatches WHERE dispatch_id=?",
                (dispatch_id,),
            ).fetchone()
            if (
                row is None
                or row[0] != lease.owner
                or int(row[1]) != generation
                or row[2] != "RUNNING"
            ):
                raise LeaseLost("CDECR dispatch release lost its fence")
            db.execute(
                """UPDATE cdecr_dispatches SET status='QUEUED',owner=NULL,lease_until=0,
                heartbeat=0,error=?,updated_at=? WHERE dispatch_id=?""",
                (reason[:2000], utc_now().isoformat(), dispatch_id),
            )
            node = self._node(db, lease.initialization_id, str(row[3]))
            node.receipt.update(
                {"cdecr_dispatch_id": dispatch_id, "cdecr_dispatch_status": "QUEUED"}
            )
            self._save_node(db, lease.initialization_id, node)
            db.execute(
                "UPDATE ticker_operations SET owner=NULL,lease_until=0 WHERE run_id=?",
                (lease.initialization_id,),
            )
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "cdecr.dispatch_interrupted",
                {"dispatch_id": dispatch_id, "reason": reason[:500]},
            )

    def begin(
        self,
        lease: Lease,
        key: str,
        execution_version: dict[str, str],
    ) -> NodeRecord:
        with self._write() as db:
            self._fence(db, lease)
            from doxagent.v2_control.mirror import permit

            run = self._run(db, lease.initialization_id)
            permit(db, run.ticker, epoch=run.control_epoch, initialization=True)
            node = self._node(db, lease.initialization_id, key)
            if node.status in {"SUCCEEDED", "RUNNING"}:
                return node
            if node.status == "INTERRUPTED":
                if not node.execution_id:
                    raise InitializationError("interrupted node has no execution identity")
                node.status = "RUNNING"
                node.error = None
                self._save_node(db, lease.initialization_id, node)
                self._event(
                    db,
                    run,
                    "node.recovering",
                    {"node": key, "execution": node.execution_id},
                )
                return node
            if node.ordinal >= 2:
                raise BudgetExhausted(key)
            for dependency in node.dependencies:
                if self._node(db, lease.initialization_id, dependency).status != "SUCCEEDED":
                    raise InitializationError(f"dependency not complete: {dependency}")
            node.ordinal += 1
            node.execution_id = uuid4().hex
            node.execution_version = execution_version
            node.status = "RUNNING"
            node.error = None
            node.receipt = {}
            frozen_dependencies = {}
            for dependency in node.dependencies:
                result = self._node(db, lease.initialization_id, dependency).result
                if result is not None:
                    frozen_dependencies[dependency] = result.model_dump(mode="json")
            node.receipt["dependency_results"] = frozen_dependencies
            self._save_node(db, lease.initialization_id, node)
            run = self._run(db, lease.initialization_id)
            run.phase = progress_phase(node)
            self._event(db, run, "node.started", {"node": key, "execution": node.execution_id})
            return node

    def receipt(self, lease: Lease, key: str, values: dict[str, Any]) -> None:
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.status != "RUNNING":
                raise InitializationError("receipt requires running node")
            node.receipt.update(values)
            self._save_node(db, lease.initialization_id, node)

    def complete(self, lease: Lease, key: str, result: NodeResult) -> None:
        self._settle(lease, key, result=result)

    def recovered_receipt(self, lease: Lease, key: str, payload: Any) -> None:
        """Attach a decoded view without replacing the immutable original return."""
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            node.receipt["decoded_return_v1"] = payload
            self._save_node(db, lease.initialization_id, node)

    def reject_receipt(self, lease: Lease, key: str, error: str) -> None:
        """Invalidate only the unreadable child; retain output and spent budget."""
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            node.status = "FAILED"
            node.error = error
            node.receipt.pop("validated_return", None)
            self._save_node(db, lease.initialization_id, node)

    def post_complete_warning(self, lease: Lease, key: str, warning: str) -> None:
        """Retain a post-commit filesystem warning without invalidating usable output."""

        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.status != "SUCCEEDED":
                raise InitializationError("post-complete warning requires succeeded node")
            node.receipt["post_complete_warning"] = warning
            self._save_node(db, lease.initialization_id, node)
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "node.post_complete_warning",
                {"node": key, "warning": warning},
            )

    def clear_post_complete_warning(self, lease: Lease, key: str) -> None:
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if "post_complete_warning" not in node.receipt:
                return
            node.receipt.pop("post_complete_warning")
            self._save_node(db, lease.initialization_id, node)
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "node.post_complete_recovered",
                {"node": key},
            )

    def reconcile_native_success(self, lease: Lease, key: str) -> None:
        """Recognize a committed native task, including a usable degraded result."""
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.inputs.get("kind") != "cdecr_native":
                raise InitializationError("native reconciliation requires a native task")
            if node.status == "SUCCEEDED":
                return
            node.status = "SUCCEEDED"
            node.error = None
            node.result = NodeResult(artifacts={"native_committed": True})
            self._save_node(db, lease.initialization_id, node)
            self._event(
                db, self._run(db, lease.initialization_id), "native.reconciled", {"node": key}
            )

    def fail(
        self,
        lease: Lease,
        key: str,
        error: str,
        *,
        native_failure_status: str | None = None,
    ) -> None:
        self._settle(
            lease,
            key,
            error=error,
            native_failure_status=native_failure_status,
        )

    def interrupt(self, lease: Lease, key: str, reason: str) -> None:
        """Persist an infrastructure interruption without spending another attempt."""

        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.status in {"SUCCEEDED", "INTERRUPTED"}:
                return
            if node.status != "RUNNING":
                raise InitializationError("node interruption requires RUNNING")
            node.status = "INTERRUPTED"
            node.error = reason[:4000]
            node.receipt["interruption"] = {
                "reason": reason[:1000],
                "at": utc_now().isoformat(),
            }
            self._save_node(db, lease.initialization_id, node)
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "node.interrupted",
                {"node": key, "execution": node.execution_id, "reason": reason[:500]},
            )

    def _settle(
        self,
        lease: Lease,
        key: str,
        *,
        result: NodeResult | None = None,
        error: str | None = None,
        native_failure_status: str | None = None,
    ) -> None:
        with self._write() as db:
            self._fence(db, lease)
            node = self._node(db, lease.initialization_id, key)
            if node.status != "RUNNING":
                raise InitializationError("node settlement requires RUNNING")
            node.status = "SUCCEEDED" if result is not None else "FAILED"
            node.result = result
            node.error = error
            if native_failure_status is not None:
                node.receipt["native_failure_status"] = native_failure_status
            self._save_node(db, lease.initialization_id, node)
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "node.settled",
                {
                    "node": key,
                    "status": node.status,
                },
            )

    def finish(self, lease: Lease, *, error: str | None = None) -> RunRecord:
        with self._write() as db:
            self._fence(db, lease)
            nodes = [
                NodeRecord.model_validate_json(row[0])
                for row in db.execute(
                    "SELECT payload FROM initialization_nodes WHERE run_id=?",
                    (lease.initialization_id,),
                )
            ]
            if any(
                n.status in {"RUNNING", "INTERRUPTED"} and not n.inputs.get("managed_by")
                for n in nodes
            ):
                raise InitializationError("cannot release ticker with running nodes")
            for node in nodes:
                if node.status in {"RUNNING", "INTERRUPTED"}:
                    # A failed parent can leave a locally interrupted child. Preserve
                    # its receipt for reattachment but never release a RUNNING ledger.
                    if error is None:
                        raise InitializationError("unsettled internal execution")
                    node.status = "FAILED"
                    node.error = "parent stopped before internal stage settlement"
                    self._save_node(db, lease.initialization_id, node)
            if error is None and any(
                n.status != "SUCCEEDED" and not n.inputs.get("managed_by") for n in nodes
            ):
                raise InitializationError("unfinished workflow cannot succeed")
            run = self._run(db, lease.initialization_id)
            run.status = RunStatus.FAILED if error else RunStatus.SUCCEEDED
            if error is None and any(n.key == "runtime.ready" for n in nodes):
                run.phase = "VERIFY_READY"
            run.error = error
            run.manual_resume_required = bool(error)
            self._event(db, run, "finished", {"status": run.status})
            db.execute("DELETE FROM ticker_operations WHERE run_id=?", (lease.initialization_id,))
            return run

    def resume(
        self,
        run_id: str,
        *,
        reason: str,
        node_key: str | None = None,
        control_epoch: int | None = None,
        control_operation_id: str | None = None,
    ) -> RunRecord:
        if not reason.strip():
            raise ValueError("operator reason required")
        with self._write() as db:
            incident = db.execute(
                "SELECT id,status FROM initialization_repair_incidents "
                "WHERE initialization_id=? AND status IN ('ACTIVE','HUMAN_REQUIRED')",
                (run_id,),
            ).fetchone()
            if incident is not None:
                raise InitializationError(f"REPAIR_OWNS_INITIALIZATION:{incident[0]}")
            return self._resume_in_transaction(
                db,
                run_id,
                reason=reason,
                node_key=node_key,
                control_epoch=control_epoch,
                control_operation_id=control_operation_id,
            )

    def resume_for_repair(
        self,
        run_id: str,
        *,
        incident_id: str,
        round_id: str,
        control_epoch: int,
        control_operation_id: str,
    ) -> RunRecord:
        with self._write() as db:
            incident = db.execute(
                "SELECT status,payload FROM initialization_repair_incidents "
                "WHERE id=? AND initialization_id=?",
                (incident_id, run_id),
            ).fetchone()
            repair_round = db.execute(
                "SELECT status,payload FROM initialization_repair_rounds "
                "WHERE id=? AND incident_id=?",
                (round_id, incident_id),
            ).fetchone()
            if incident is None or incident[0] != "ACTIVE":
                raise InitializationError("REPAIR_INCIDENT_NOT_ACTIVE")
            if repair_round is None or repair_round[0] not in {"VERIFIED", "QUEUED"}:
                raise InitializationError("REPAIR_ROUND_NOT_VERIFIED")
            run = self._resume_in_transaction(
                db,
                run_id,
                reason=f"automatic repair {incident_id}/{round_id}",
                node_key=None,
                control_epoch=control_epoch,
                control_operation_id=control_operation_id,
                execution_lane="repair",
                repair_incident_id=incident_id,
                repair_round_id=round_id,
                event_kind="repair.resume",
            )
            return run

    def _resume_in_transaction(
        self,
        db: sqlite3.Connection,
        run_id: str,
        *,
        reason: str,
        node_key: str | None,
        control_epoch: int | None,
        control_operation_id: str | None,
        execution_lane: str = "normal",
        repair_incident_id: str | None = None,
        repair_round_id: str | None = None,
        event_kind: str = "manual.resume",
    ) -> RunRecord:
        run = self._run(db, run_id)
        if control_operation_id and run.control_operation_id == control_operation_id:
            return run
        if run.error == "OPERATOR_STOPPED":
            raise InitializationError("removed initialization cannot be resumed")
        if run.status != RunStatus.FAILED:
            raise InitializationError("resume requires FAILED initialization")
        if db.execute("SELECT 1 FROM ticker_operations WHERE ticker=?", (run.ticker,)).fetchone():
            raise InitializationError("DUPLICATE_ACTIVE_INITIALIZATION")
        nodes = [
            NodeRecord.model_validate_json(row[0])
            for row in db.execute(
                "SELECT payload FROM initialization_nodes WHERE run_id=?", (run_id,)
            )
        ]
        historical = historical_failed_node_keys(nodes)
        targets = [
            n for n in nodes
            if n.status == "FAILED" and n.key not in historical
            and (node_key is None or n.key == node_key)
        ]
        if not targets:
            raise InitializationError("no selected failed node")
        if any(n.inputs.get("_invalidated") for n in targets):
            raise InitializationError("invalidated handoffs require adopt or isolated rerun")
        parents = {n.inputs.get("managed_by") for n in targets}
        targets.extend(
            n for n in nodes
            if n.key in parents and n.status != "SUCCEEDED" and n not in targets
        )
        commit = next((n for n in nodes if n.key == "activation.commit"), None)
        active = db.execute(
            "SELECT revision_id FROM ticker_active_revision WHERE ticker=?", (run.ticker,)
        ).fetchone()
        if (
            commit
            and commit.status == "SUCCEEDED"
            and (active is None or active[0] != run_id + "-activation")
        ):
            targets.extend(
                n
                for n in nodes
                if n.key in {"activation.commit", "bus.ready", "runtime.ready"} and n not in targets
            )
        for node in targets:
            db.execute(
                """UPDATE cdecr_dispatches SET status='CANCELLED',lease_until=0,
                error='node generation replaced by resume',updated_at=?
                WHERE initialization_id=? AND node_key=?
                AND status IN ('QUEUED','RUNNING')""",
                (utc_now().isoformat(), run_id, node.key),
            )
            node.generation += 1
            node.ordinal = 0
            node.execution_id = None
            node.status = "PENDING"
            node.error = None
            self._save_node(db, run_id, node)
        run.status = RunStatus.QUEUED
        if control_operation_id:
            from doxagent.v2_control.mirror import permit

            permit(db, run.ticker, epoch=control_epoch, initialization=True)
            run.control_epoch = control_epoch
            run.control_operation_id = control_operation_id
        run.manual_resume_required = False
        run.error = None
        db.execute(
            "INSERT INTO ticker_operations"
            "(ticker,run_id,execution_lane,repair_incident_id,repair_round_id) "
            "VALUES (?,?,?,?,?)",
            (run.ticker, run_id, execution_lane, repair_incident_id, repair_round_id),
        )
        self._event(
            db,
            run,
            event_kind,
            {
                "reason": reason,
                "nodes": [n.key for n in targets],
                "incident_id": repair_incident_id,
                "round_id": repair_round_id,
            },
        )
        return run

    def attempts(self, run_id: str, key: str) -> list[NodeRecord]:
        with self._connection() as db:
            return [
                NodeRecord.model_validate_json(row[0])
                for row in db.execute(
                    """SELECT payload FROM initialization_attempts WHERE run_id=? AND node_key=?
                ORDER BY generation,ordinal""",
                    (run_id, key),
                )
            ]

    def adopt(self, run_id: str, key: str, result: NodeResult, *, reason: str) -> RunRecord:
        """Replace an inactive initialization result and continue only unfinished work."""
        if not reason.strip():
            raise ValueError("operator reason required")
        with self._write() as db:
            run = self._run(db, run_id)
            if db.execute(
                "SELECT 1 FROM ticker_operations WHERE ticker=?", (run.ticker,)
            ).fetchone():
                raise InitializationError("DUPLICATE_ACTIVE_INITIALIZATION")
            node = self._node(db, run_id, key)
            if node.inputs.get("managed_by"):
                raise ValueError(
                    "adopt requires a published block handoff, not an internal turn result"
                )
            node.generation += 1
            node.ordinal = 1
            node.execution_id = uuid4().hex
            node.status = "SUCCEEDED"
            node.result = result
            node.error = None
            node.receipt = {"operator_reason": reason, "adopted": True}
            node.inputs.pop("_invalidated", None)
            self._save_node(db, run_id, node)
            # A previously completed ticker keeps serving its active revision.
            # Adoption does not implicitly create an activation or clear successors.
            if run.status == RunStatus.FAILED:
                run.status = RunStatus.QUEUED
                run.manual_resume_required = False
                run.error = None
                db.execute(
                    "INSERT INTO ticker_operations(ticker,run_id) VALUES(?,?)", (run.ticker, run_id)
                )
            self._event(db, run, "manual.adopt", {"node": key, "reason": reason})
            return run

    def invalidate(self, run_id: str, keys: list[str], *, reason: str) -> RunRecord:
        """Invalidate exactly the operator-selected handoffs without executing any node."""
        if not keys or not reason.strip() or len(set(keys)) != len(keys):
            raise ValueError("unique explicit node keys and operator reason required")
        with self._write() as db:
            run = self._run(db, run_id)
            if db.execute(
                "SELECT 1 FROM ticker_operations WHERE ticker=?", (run.ticker,)
            ).fetchone():
                raise InitializationError("DUPLICATE_ACTIVE_INITIALIZATION")
            nodes = [self._node(db, run_id, key) for key in keys]
            for node in nodes:
                node.generation += 1
                node.ordinal = 0
                node.execution_id = None
                node.status = "FAILED"
                node.error = "operator invalidated this handoff; adopt or isolated rerun required"
                node.result = None
                node.inputs["_invalidated"] = True
                self._save_node(db, run_id, node)
            run.status = RunStatus.FAILED
            run.manual_resume_required = True
            self._event(db, run, "manual.invalidate", {"nodes": keys, "reason": reason})
            return run

    def rerun(
        self,
        run_id: str,
        *,
        reason: str,
        node_key: str | None = None,
        block: str | None = None,
    ) -> RunRecord:
        """Create an isolated selected-node plan; successors are never included implicitly."""
        if not reason.strip() or (node_key is None) == (block is None):
            raise ValueError("reason and exactly one node/block selector required")
        source = self.get(run_id)
        originals = self.nodes(run_id)
        selected = [n for n in originals if n.key == node_key or (block and n.block == block)]
        if not selected:
            raise ValueError("no matching nodes")
        if node_key and selected[0].inputs.get("managed_by"):
            receipts = [
                n.receipt
                for n in self.attempts(run_id, node_key)
                if n.receipt.get("invocation") and n.receipt.get("snapshot")
            ]
            if not receipts:
                raise InitializationError("selected node predates durable invocation snapshots")
            return self.submit(
                source.ticker,
                source.research_cutoff_at,
                [
                    NodeSpec(
                        key="internal.rerun",
                        block=selected[0].block,
                        inputs={
                            "_selected_invocation": receipts[0]["invocation"],
                            "_snapshot": receipts[0]["snapshot"],
                            "_source_initialization": run_id,
                            "_source_node": node_key,
                            "_operator_reason": reason,
                        },
                    )
                ],
                reinitialize=True,
                operation_kind="RERUN_NODE",
                running_mode=source.running_mode,
            )
        selected = [n for n in selected if not n.inputs.get("managed_by")]
        if not selected:
            raise InitializationError("selected block has no registered workflow container")
        selected_keys = {n.key for n in selected}
        plan = []
        for node in selected:
            # Freeze dependencies outside the selected scope in this new execution.
            external: dict[str, Any] = {}
            for dependency in node.dependencies:
                if dependency in selected_keys:
                    continue
                upstream = next(n for n in originals if n.key == dependency)
                if upstream.result is None:
                    raise InitializationError(f"missing completed dependency: {dependency}")
                external[dependency] = upstream.result.model_dump(mode="json")
            plan.append(
                NodeSpec(
                    key=node.key,
                    block=node.block,
                    dependencies=[key for key in node.dependencies if key in selected_keys],
                    inputs={
                        **node.inputs,
                        "_replay_dependencies": external,
                        "_source_initialization": run_id,
                        "_operator_reason": reason,
                    },
                )
            )
        return self.submit(
            source.ticker,
            source.research_cutoff_at,
            plan,
            reinitialize=True,
            operation_kind="RERUN_NODE" if node_key else "RERUN_BLOCK",
            running_mode=source.running_mode,
        )

    def expand(self, lease: Lease, plan: list[NodeSpec]) -> None:
        """Register discovered wave/shell nodes once, preserving any completed work."""
        with self._write() as db:
            self._fence(db, lease)
            existing = [
                NodeSpec.model_validate_json(row[0])
                for row in db.execute(
                    "SELECT json_object('key',node_key,"
                    "'block',json_extract(payload,'$.block'),"
                    "'dependencies',json_extract(payload,'$.dependencies'),"
                    "'inputs',json_extract(payload,'$.inputs')) AS payload "
                    "FROM initialization_nodes WHERE run_id=?",
                    (lease.initialization_id,),
                )
            ]
            by_key = {n.key: n for n in existing}
            for spec in plan:
                old = by_key.get(spec.key)
                if old is not None:
                    if old != spec:
                        raise InitializationError(f"frozen node plan conflict: {spec.key}")
                else:
                    by_key[spec.key] = spec
            self._validate_plan(list(by_key.values()))
            added = [node for key, node in by_key.items() if key not in {n.key for n in existing}]
            if not added:
                return
            for node in added:
                self._save_node(db, lease.initialization_id, NodeRecord(**node.model_dump()))
            self._event(
                db,
                self._run(db, lease.initialization_id),
                "plan.expanded",
                {
                    "keys": [n.key for n in plan],
                },
            )

    def outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connection() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM initialization_outbox ORDER BY rowid LIMIT ?", (limit,)
                )
            ]

    def acknowledge_summary(self, run_id: str, state_seq: int) -> None:
        with self._write() as db:
            db.execute(
                "DELETE FROM initialization_outbox WHERE run_id=? AND state_seq=?",
                (run_id, state_seq),
            )

    def active_revision(self, ticker: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                """SELECT r.payload FROM activation_revisions r
                JOIN ticker_active_revision a ON a.revision_id=r.revision_id
                WHERE a.ticker=?""",
                (ticker.upper(),),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def control_reconciliation_snapshot(self, run_ids: list[str]):
        """Read only scalar run/head metadata and small control mirrors in one connection."""
        from doxagent.v2_control.mirror import states_in

        with self._connection() as db:
            runs = {
                row[0]: dict(status=row[1], control_epoch=row[2], control_operation_id=row[3])
                for row in db.execute(
                    "SELECT id,json_extract(payload,'$.status'),"
                    "json_extract(payload,'$.control_epoch'),"
                    "json_extract(payload,'$.control_operation_id') FROM initialization_runs "
                    "WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(run_ids),),
                )
            }
            heads = dict(db.execute("SELECT ticker,revision_id FROM ticker_active_revision"))
            return runs, heads, states_in(db)

    def active_revisions(self) -> list[dict[str, Any]]:
        with self._connection() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT r.payload FROM activation_revisions r JOIN ticker_active_revision a "
                    "ON a.revision_id=r.revision_id ORDER BY a.ticker"
                )
            ]

    def runtime_admission_snapshot(self):
        """One short read of current heads and both consumers; never installs."""
        with self._connection() as db:
            rows = db.execute(
                "SELECT r.payload,b.revision_id bus_revision,u.revision_id runtime_revision,u.heartbeat "
                "FROM activation_revisions r JOIN ticker_active_revision a ON a.revision_id=r.revision_id "
                "LEFT JOIN activation_worker_ack b ON b.ticker=a.ticker AND b.worker='bus' "
                "LEFT JOIN activation_worker_ack u ON u.ticker=a.ticker AND u.worker='runtime' ORDER BY a.ticker"
            ).fetchall()
        return [(json.loads(r['payload']), r['bus_revision'], r['runtime_revision'], r['heartbeat']) for r in rows]

    def revision(self, revision_id: str) -> dict[str, Any]:
        with self._connection() as db:
            row = db.execute(
                "SELECT payload FROM activation_revisions WHERE revision_id=?", (revision_id,)
            ).fetchone()
            if row is None:
                raise KeyError(revision_id)
            value: dict[str, Any] = json.loads(row[0])
            return value

    def acknowledge_revision(self, ticker: str, revision_id: str, worker: str) -> bool:
        if worker not in {"bus", "runtime"}:
            raise ValueError("unknown activation consumer")
        with self._write() as db:
            row = db.execute(
                "SELECT revision_id FROM ticker_active_revision WHERE ticker=?", (ticker.upper(),)
            ).fetchone()
            if row is None or row[0] != revision_id:
                return False
            db.execute(
                "INSERT INTO activation_worker_ack VALUES(?,?,?,?) "
                "ON CONFLICT(ticker,worker) DO UPDATE SET revision_id=excluded.revision_id, "
                "heartbeat=excluded.heartbeat",
                (ticker.upper(), worker, revision_id, time.time()),
            )
            return True

    def heartbeat_bus_revisions(self, installed: dict[str, str]) -> None:
        """Renew known installed revisions in one short batch, never admit a pointer."""
        if not installed:
            return
        from contextlib import closing
        # This auxiliary pulse cannot wait behind long initialization operations.
        with closing(sqlite3.connect(self.path, timeout=.1, isolation_level=None)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            try:
                db.executemany(
                    "UPDATE activation_worker_ack SET heartbeat=? WHERE ticker=? AND worker='bus' "
                    "AND revision_id=? AND EXISTS (SELECT 1 FROM ticker_active_revision r "
                    "WHERE r.ticker=activation_worker_ack.ticker AND r.revision_id=activation_worker_ack.revision_id)",
                    [(time.time(), ticker, identity) for ticker, identity in installed.items()])
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def current_revision_admitted(self, ticker: str, revision_id: str, worker: str) -> bool:
        """Latest installed revision only; never a historical Case recovery gate."""
        with self._connection() as db:
            return (
                db.execute(
                    "SELECT 1 FROM activation_worker_ack a JOIN ticker_active_revision r "
                    "ON r.ticker=a.ticker AND r.revision_id=a.revision_id "
                    "WHERE a.ticker=? AND a.worker=? AND a.revision_id=?",
                    (ticker.upper(), worker, revision_id),
                ).fetchone()
                is not None
            )

    def revision_acknowledged(
        self,
        ticker: str,
        revision_id: str,
        worker: str,
        *,
        max_age: float = 60,
    ) -> bool:
        with self._connection() as db:
            return (
                db.execute(
                    "SELECT 1 FROM activation_worker_ack WHERE ticker=? AND worker=? "
                    "AND revision_id=? AND heartbeat>=?",
                    (ticker.upper(), worker, revision_id, time.time() - max_age),
                ).fetchone()
                is not None
            )

    def admission_error(self, ticker: str, revision_id: str, worker: str, error: Exception) -> None:
        from doxagent.codex_runtime.recovery import bounded_text

        with self._write() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS activation_admission_errors "
                "(ticker TEXT, revision_id TEXT, worker TEXT, error TEXT, updated REAL, "
                "PRIMARY KEY(ticker,revision_id,worker))"
            )
            db.execute(
                "INSERT OR REPLACE INTO activation_admission_errors VALUES(?,?,?,?,?)",
                (
                    ticker,
                    revision_id,
                    worker,
                    bounded_text(f"{type(error).__name__}: {error}"),
                    time.time(),
                ),
            )

    def admission_failure(self, ticker: str, revision_id: str, worker: str) -> str | None:
        with self._connection() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='activation_admission_errors'"
            ).fetchone():
                return None
            row = db.execute(
                "SELECT error FROM activation_admission_errors "
                "WHERE ticker=? AND revision_id=? AND worker=?",
                (ticker, revision_id, worker),
            ).fetchone()
            return row[0] if row else None

    def rollback_revision(self, lease: Lease, revision_id: str) -> bool:
        with self._write() as db:
            self._fence(db, lease)
            run = self._run(db, lease.initialization_id)
            row = db.execute(
                "SELECT base_revision FROM activation_revisions WHERE revision_id=? AND ticker=?",
                (revision_id, run.ticker),
            ).fetchone()
            if row is None or row[0] is None:
                return False  # First initialization remains failed/not-ready for exact resume.
            current = db.execute(
                "SELECT revision_id FROM ticker_active_revision WHERE ticker=?", (run.ticker,)
            ).fetchone()
            if current and current[0] == row[0]:
                return True
            if current is None or current[0] != revision_id:
                return False
            db.execute(
                "UPDATE ticker_active_revision SET revision_id=? WHERE ticker=?",
                (row[0], run.ticker),
            )
            self._event(db, run, "revision.rolled_back", {"revision_id": revision_id})
            return True

    def stage_revision(
        self,
        lease: Lease,
        revision_id: str,
        artifacts: dict[str, Any],
    ) -> dict[str, Any]:
        with self._write() as db:
            self._fence(db, lease)
            run = self._run(db, lease.initialization_id)
            if run.running_mode == "LIGHTWEIGHT" and {"document2", "document3"}.intersection(artifacts):
                raise InitializationError("LIGHTWEIGHT revision forbids D2/Policy references")
            payload = {
                "revision_id": revision_id,
                "ticker": run.ticker,
                "base_revision": run.base_revision,
                "research_cutoff_at": run.research_cutoff_at.isoformat(),
                "artifacts": artifacts,
                "running_mode": run.running_mode,
            }
            encoded = json.dumps(payload, sort_keys=True)
            old = db.execute(
                "SELECT payload FROM activation_revisions WHERE revision_id=?", (revision_id,)
            ).fetchone()
            if old:
                original = json.loads(old[0])
                if {**original, "running_mode": original.get("running_mode", "FULL")} != payload:
                    raise InitializationError("immutable revision conflict")
                return original  # Preserve the exact legacy FULL revision, including missing mode.

            db.execute(
                "INSERT OR IGNORE INTO activation_revisions VALUES(?,?,?,?)",
                (
                    revision_id,
                    run.ticker,
                    run.base_revision,
                    encoded,
                ),
            )
            return payload

    def activate_runtime_bundle(
        self,
        *,
        ticker: str,
        identity: str,
        base: dict[str, Any],
        event_ref: dict[str, Any],
        policy_ref: dict[str, Any] | None,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        """Short dependency CAS. Runtime never acquires an initialization-wide lease."""
        with self._write() as db:
            from doxagent.v2_control.mirror import permit

            permit(db, ticker, epoch=metadata.get("control_epoch"))
            prior = db.execute(
                "SELECT payload FROM activation_revisions WHERE revision_id=?", (identity,)
            ).fetchone()
            if prior:
                return cast(dict[str, Any], json.loads(prior[0]))
            if metadata.get("o3_outcome") == "APPLIED" and not db.execute(
                "SELECT enabled FROM maintenance_control WHERE id=1"
            ).fetchone()[0]:
                raise InitializationError("O3 maintenance disabled before activation")
            row = db.execute(
                "SELECT a.payload FROM ticker_active_revision t "
                "JOIN activation_revisions a ON a.revision_id=t.revision_id "
                "WHERE t.ticker=?",
                (ticker,),
            ).fetchone()
            if row is None:
                raise InitializationError("runtime activation requires initialized ticker")
            current = json.loads(row[0])
            if current.get("running_mode", "FULL") != base.get("running_mode", "FULL"):
                raise InitializationError("runtime maintenance mode changed")
            light = current.get("running_mode", "FULL") == "LIGHTWEIGHT"
            if (policy_ref is None) != light:
                raise InitializationError("Policy reference incompatible with running mode")
            for role in (("document1", "event_library") if light else ("document1", "document2", "event_library", "document3")):
                if current["artifacts"][role] != base["artifacts"][role]:
                    raise InitializationError("runtime maintenance superseded by activation")
            value = {
                **current,
                "revision_id": identity,
                "base_revision": current["revision_id"],
                "artifacts": {
                    **current["artifacts"],
                    "event_library": event_ref,
                    **({"document3": policy_ref} if not light else {}),
                },
                "runtime_metadata": metadata,
            }
            db.execute(
                "INSERT INTO activation_revisions VALUES(?,?,?,?)",
                (identity, ticker, current["revision_id"], json.dumps(value, sort_keys=True)),
            )
            db.execute(
                "UPDATE ticker_active_revision SET revision_id=? WHERE ticker=?", (identity, ticker)
            )
            return value

    def o3_maintenance_enabled(self) -> bool:
        """Read only at maintenance boundaries, never on a W3 dispatch path."""
        with self._connection() as db:
            row = db.execute("SELECT enabled FROM maintenance_control WHERE id=1").fetchone()
            return bool(row and row[0])

    def activate(self, lease: Lease, revision_id: str) -> None:
        with self._write() as db:
            self._fence(db, lease)
            run = self._run(db, lease.initialization_id)
            from doxagent.v2_control.mirror import permit

            permit(db, run.ticker, epoch=run.control_epoch, initialization=True)
            revision = db.execute(
                "SELECT * FROM activation_revisions WHERE revision_id=?", (revision_id,)
            ).fetchone()
            if revision is None or revision["ticker"] != run.ticker:
                raise InitializationError("unknown ticker revision")
            current = db.execute(
                "SELECT revision_id FROM ticker_active_revision WHERE ticker=?", (run.ticker,)
            ).fetchone()
            current_id = current[0] if current else None
            if current_id == revision_id:
                return
            if current_id != revision["base_revision"]:
                raise InitializationError("active revision changed")
            target_mode = json.loads(revision["payload"]).get("running_mode", "FULL")
            if target_mode != run.running_mode:
                raise InitializationError("activation mode differs from frozen run")
            if current_id:
                previous = json.loads(db.execute("SELECT payload FROM activation_revisions WHERE revision_id=?", (current_id,)).fetchone()[0])
                if previous.get("running_mode", "FULL") == "LIGHTWEIGHT" and target_mode != "LIGHTWEIGHT":
                    raise InitializationError("REVERSE_MODE_UNSUPPORTED")
            db.execute(
                """INSERT INTO ticker_active_revision VALUES(?,?)
                ON CONFLICT(ticker) DO UPDATE SET revision_id=excluded.revision_id""",
                (run.ticker, revision_id),
            )
            self._event(db, run, "revision.activated", {"revision_id": revision_id})
