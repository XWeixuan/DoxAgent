"""Runtime-owned durable tasks, inbox and snapshots; no initialization-wide lock.

Each mutation is a short SQLite transaction. Payloads are local-only and immutable
inputs are separate from mutable receipts. A reclaimed lease fences late writers.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


class LeaseLost(RuntimeError):
    pass


class RuntimeStopping(RuntimeError):
    """Admission stopped without a business failure."""


class AdmissionClockChanged(RuntimeError):
    """Recompute day/first-minute ownership outside the writer."""


class AdmissionPlanChanged(RuntimeError):
    """Another consumer completed an older admission plan first."""


def retry_write(call, *, seconds=30):
    """Replay a short, rollback-safe SQL transaction, never an external call."""
    from doxagent.control_io import SHORT_WRITE

    if SHORT_WRITE.get():
        return call()  # The async caller retries outside the database owner.
    deadline = time.monotonic() + seconds
    delay = 0.05
    while True:
        try:
            return call()
        except sqlite3.OperationalError as exc:
            if not is_sqlite_contention(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(min(delay * random.uniform(0.8, 1.2), max(0, deadline - time.monotonic())))
            delay = min(0.5, delay * 2)


def is_sqlite_contention(exc: BaseException) -> bool:
    from doxagent.message_bus_v2.storage_lane import WriteAdmissionBusy

    if isinstance(exc, WriteAdmissionBusy):
        return True
    return (
        isinstance(exc, sqlite3.OperationalError)
        and (getattr(exc, "sqlite_errorcode", 0) & 255)
        in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
        or isinstance(exc, sqlite3.OperationalError)
        and str(exc) in {"database is locked", "database table is locked"}
    )


class MaintenancePhaseFailure(RuntimeError):
    """A confirmed maintenance phase failure with a bounded recovery scope."""

    def __init__(
        self, message: str, *, phase: str, code: str, scope: str = "phase", retryable: bool = True
    ) -> None:
        super().__init__(message)
        self.phase, self.code, self.scope, self.retryable = phase, code, scope, retryable


class RuntimeJournal:
    VERSION = 1
    CASE_CONCURRENCY_PER_TICKER = 6

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
        initialize: bool = True,
        busy_timeout_seconds: float = 30,
    ) -> None:
        self.path = Path(path)
        self.busy_timeout_seconds = max(0, busy_timeout_seconds)
        self._reads = threading.local()
        from doxagent.v2_read.native_content import NativeContent

        self.content = NativeContent(self.path)
        self.clock = clock or (lambda: datetime.now(UTC))
        if not initialize:
            if not self.path.is_file():
                raise ValueError("Runtime database has not been migrated")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=self.busy_timeout_seconds)) as db:
            db.execute("PRAGMA journal_mode=WAL")
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS orchestration_meta (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS runtime_tasks (
                    id TEXT PRIMARY KEY, ticker TEXT NOT NULL, kind TEXT NOT NULL,
                    status TEXT NOT NULL, inputs TEXT NOT NULL, receipt TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 1, failures INTEGER NOT NULL DEFAULT 0,
                    max_failures INTEGER NOT NULL DEFAULT 2, owner TEXT, token INTEGER DEFAULT 0,
                    lease_until TEXT, due_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS runtime_task_stream_head ON runtime_tasks(ticker,kind,coalesce(json_extract(inputs,'$.stream_offset'),0) DESC);
                CREATE INDEX IF NOT EXISTS runtime_tasks_due ON runtime_tasks(kind,status,due_at);
                CREATE INDEX IF NOT EXISTS runtime_tasks_ticker_status
                    ON runtime_tasks(ticker,status,kind);
                CREATE INDEX IF NOT EXISTS runtime_tasks_recovery_active ON runtime_tasks(ticker)
                    WHERE status IN ('PENDING','RUNNING');
                CREATE INDEX IF NOT EXISTS runtime_tasks_sweep
                    ON runtime_tasks(json_extract(inputs,'$.sweep_id'),kind);
                CREATE INDEX IF NOT EXISTS runtime_tasks_wait_scope
                    ON runtime_tasks(ticker,kind,status,json_extract(inputs,'$.sweep_id'),
                                     json_extract(inputs,'$.admitted_at'));
                CREATE TABLE IF NOT EXISTS runtime_gaps (
                    id TEXT PRIMARY KEY, task_id TEXT, ticker TEXT, code TEXT, detail TEXT,
                    closed INTEGER DEFAULT 0, created_at TEXT);
                CREATE INDEX IF NOT EXISTS runtime_gaps_task ON runtime_gaps(task_id);
                CREATE TABLE IF NOT EXISTS runtime_values (
                    namespace TEXT, key TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(namespace,key));
                CREATE TABLE IF NOT EXISTS runtime_snapshots (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS runtime_values_case_member
                    ON runtime_values(namespace,json_extract(payload,'$.case_id'),key);
                CREATE INDEX IF NOT EXISTS runtime_values_delivery
                    ON runtime_values(namespace,json_extract(payload,'$.status'),key)
                    WHERE namespace='trade_intents';
                CREATE INDEX IF NOT EXISTS runtime_values_output_cohort
                    ON runtime_values(namespace,json_extract(payload,'$.ticker'),
                        json_extract(payload,'$.release_semantic_day'),
                        json_extract(payload,'$.trade.decision'))
                    WHERE namespace='trade_intents';
                CREATE INDEX IF NOT EXISTS runtime_trade_history_window
                    ON runtime_values(json_extract(payload,'$.ticker'),
                        julianday(json_extract(payload,'$.released_at')),key)
                    WHERE namespace='trade_intents';
                CREATE INDEX IF NOT EXISTS runtime_analysis_history_window
                    ON runtime_values(json_extract(payload,'$.ticker'),
                        julianday(json_extract(payload,'$.recorded_at')),key)
                    WHERE namespace='analysis_trade_decisions';
            """)
            columns = {r[1] for r in db.execute("PRAGMA table_info(runtime_tasks)")}
            if 'phase' not in columns:
                db.execute("ALTER TABLE runtime_tasks ADD COLUMN phase TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS runtime_tasks_phase ON "
                       "runtime_tasks(ticker,phase,status,lease_until)")
            from .owner_exit import migrate
            migrate(db)
            row = db.execute("SELECT value FROM orchestration_meta WHERE key='version'").fetchone()
            if row and int(row[0]) != self.VERSION:
                raise ValueError("unsupported orchestration schema; migration required")
            db.execute(
                "INSERT OR IGNORE INTO orchestration_meta VALUES('version',?)", (str(self.VERSION),)
            )

    @contextmanager
    def transaction(
        self,
        *,
        write: bool = True,
        operation: str = "transaction",
        timeout: float | None = None,
        expand: bool = True,
        hot: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        from doxagent.control_io import SHORT_WRITE

        if write and SHORT_WRITE.get():
            timeout = min(0.1, timeout if timeout is not None else self.busy_timeout_seconds)
        started = time.monotonic()
        acquired = None
        primary_code = None
        failure_stage = None
        commit_started = None
        if operation == "transaction":
            import sys

            caller = sys._getframe(2)
            operation = (
                f"{Path(caller.f_code.co_filename).stem}.{caller.f_code.co_name}:{caller.f_lineno}"
            )
        from doxagent.w3_timing import span

        with span("journal.connect"):
            # Calendar/history/stage scalar reads share the current short
            # thread's connection, not its snapshot. Reopening the production
            # schema on every scalar lookup is expensive under a Case burst.
            slot = "hot_write" if write else "hot_read" if hot else "connection"
            reusable = hot or (not write and timeout is None)
            cached = getattr(self._reads, slot, None) if reusable else None
            if cached is not None and cached.in_transaction:
                reusable, cached = False, None
            db = cached or sqlite3.connect(
                self.path, timeout=self.busy_timeout_seconds if timeout is None else timeout
            )
            if hot and not write:
                if cached is not None and self._reads.hot_timeout != timeout:
                    seconds = self.busy_timeout_seconds if timeout is None else timeout
                    db.execute("PRAGMA busy_timeout=" + str(int(seconds * 1000)))
                if reusable:
                    self._reads.hot_timeout = timeout
            if reusable and cached is None:
                setattr(self._reads, slot, db)
        db.row_factory = self.content.row if expand else sqlite3.Row
        from doxagent.control_io import write_lock

        gate = write_lock(self.path) if write else None
        held = False
        try:
            with span("journal.begin", write=write):
                if write:
                    db.execute("PRAGMA synchronous=FULL")
                if write:
                    deadline = started + (self.busy_timeout_seconds if timeout is None else timeout)
                    db.execute("PRAGMA busy_timeout=" + str(min(100, max(0, int((self.busy_timeout_seconds if timeout is None else timeout) * 1000)))))
                    while True:
                        with span('journal.gate', operation=operation):
                            held = gate.acquire(timeout=max(0, deadline - time.monotonic()))
                        if held:
                            try:
                                with span('journal.sqlite_begin', operation=operation):
                                    db.execute("BEGIN IMMEDIATE")
                                break
                            except sqlite3.OperationalError as exc:
                                gate.release()
                                held = False
                                if not is_sqlite_contention(exc) or time.monotonic() >= deadline:
                                    raise
                        if time.monotonic() >= deadline:
                            raise sqlite3.OperationalError("database is locked")
                        with span('journal.retry_wait', operation=operation):
                            time.sleep(0.025)
                else:
                    db.execute("BEGIN")
            acquired = time.monotonic()
            yield db
            commit_started = time.monotonic()
            with span("journal.commit", write=write):
                db.commit()
        except BaseException as exc:
            primary_code = getattr(exc, "sqlite_errorcode", 0) & 255
            failure_stage = ("commit" if commit_started else "body" if acquired else
                             "sqlite_begin" if primary_code else "local_gate" if write and not held
                             else "prepare")
            if isinstance(exc, sqlite3.OperationalError):
                exc.execution_op = operation
            # A lost zero-wait BEGIN has no body or snapshot to discard.
            # Keep the thread-local schema and statement cache on that path only.
            if reusable and hot and not (
                write and timeout == 0 and acquired is None and not db.in_transaction
                and is_sqlite_contention(exc)
            ):
                setattr(self._reads, slot, None)
                reusable = False
            db.rollback()
            raise
        finally:
            if not reusable:
                db.close()
            if held:
                gate.release()
            elapsed = time.monotonic() - started
            # Same-host monotonic intervals allow attribution without logging SQL or payloads.
            if (elapsed >= 0.25 or primary_code
                    or (failure_stage == "local_gate" and (timeout == 0 or operation.startswith("w3.")))
                    or (write and acquired and started + elapsed - acquired >= .05)
                    or operation == "w3.post_decision"):
                from doxagent.control_io import diagnostic_warning
                from doxagent.w3_timing import current_identity
                identity = current_identity()

                diagnostic_warning(
                    __name__,
                    "runtime_transaction pid=%s operation=%s write=%s elapsed_ms=%s wait_ms=%s sqlite_code=%s hold_ms=%s commit_ms=%s db=%s case_id=%s effect_id=%s phase=%s start_mono=%.6f acquired_mono=%.6f end_mono=%.6f",
                    os.getpid(),
                    operation,
                    write,
                    round(elapsed * 1000),
                    round(((acquired or time.monotonic()) - started) * 1000),
                    primary_code,
                    round(
                        ((commit_started or time.monotonic()) - (acquired or time.monotonic()))
                        * 1000
                    )
                    if acquired
                    else 0,
                    round((time.monotonic() - commit_started) * 1000) if commit_started else 0,
                    self.path.name,
                    identity.get('case_id'),
                    identity.get('effect_id'),
                    failure_stage or "done", started, acquired or 0, started + elapsed,
                )

    @staticmethod
    def _task(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["inputs"] = json.loads(result["inputs"])
        result["receipt"] = json.loads(result["receipt"])
        return result

    def put_task(
        self,
        identity: str,
        ticker: str,
        kind: str,
        inputs: dict[str, Any],
        *,
        due_at: datetime | None = None,
        max_failures: int = 2,
        phase: str | None = None,
    ) -> dict[str, Any]:
        now = self.clock().isoformat()
        prepared_inputs = self.content.encode(inputs)
        with self.transaction() as db:
            old = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            if old:
                if (
                    old["ticker"] != ticker
                    or old["kind"] != kind
                    or old["inputs"] != encode(inputs)
                ):
                    raise ValueError("immutable task identity conflict")
                return self._task(old)
            from doxagent.v2_control.running_mode_switch import active_switch
            from doxagent.v2_control.repository import ControlError
            if active_switch(db, ticker):
                raise ControlError("MODE_SWITCH_IN_PROGRESS")
            db.execute(
                "INSERT INTO runtime_tasks(id,ticker,kind,status,inputs,receipt,max_failures,"
                "due_at,updated_at) VALUES(?,?,?,'PENDING',?,'{}',?,?,?)",
                (
                    identity,
                    ticker,
                    kind,
                    prepared_inputs,
                    max_failures,
                    (due_at or self.clock()).isoformat(),
                    now,
                ),
            )
            if phase:
                db.execute("UPDATE runtime_tasks SET phase=? WHERE id=?", (phase, identity))
            return self._task(
                db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            )

    def stream_admission_plan(self, key):
        with self.transaction(write=False, expand=False, operation='stream.receipt') as db:
            rows = db.execute("SELECT namespace,payload FROM runtime_values WHERE key=? "
                              "AND namespace IN ('stream_admission_receipts','stream_admission_plans')", (key,)).fetchall()
        values = {r['namespace']: r['payload'] for r in rows}
        raw = values.get('stream_admission_receipts', values.get('stream_admission_plans'))
        return (json.loads(self.content.text(raw)) if raw is not None else None,
                values.get('stream_admission_plans'))

    def register_stream_admission(self, ticker, stream_id, offset, candidates, skips,
                                  prepared_at, *, legacy_plan_raw=None):
        """One Runtime commit; Bus cursor remains an independent replayable ACK.

        candidates contain already-encoded inputs. Never open Native files here.
        Existing tasks retain their original inputs and authorization identity.
        """
        from doxagent.semantic_clock import boundary, semantic_day
        from doxagent.v2_control.repository import ControlRepository

        key = f"{ticker}:{stream_id}"
        expected = legacy_plan_raw
        skipped = [(identity, encode(value)) for identity, value in skips]
        ids = list(dict.fromkeys(c['id'] for c in candidates))
        receipt = encode(dict(version=2, stream_id=stream_id, stream_offset=offset, tasks=ids))

        def period(at):
            day = semantic_day(at)
            return day, at < boundary(day, minute=1)

        with self.transaction(operation="stream.register", expand=False) as db:
            old = db.execute("SELECT payload FROM runtime_values WHERE namespace="
                             "'stream_admission_receipts' AND key=?", (key,)).fetchone()
            if old:
                saved = json.loads(old[0])
                if (saved.get('version'), saved.get('stream_id'), saved.get('stream_offset')) != (2, stream_id, offset):
                    raise ValueError('invalid stream admission receipt')
                tasks = saved.get('tasks')
                if not isinstance(tasks, list) or any(not isinstance(i, str) for i in tasks):
                    raise ValueError('invalid stream admission receipt')
                if tasks:
                    found = db.execute('SELECT id,ticker,kind FROM runtime_tasks WHERE id IN ('
                                       + ','.join('?' for _ in tasks) + ')', tasks).fetchall()
                    if ({r['id'] for r in found} != set(tasks)
                        or any(r['ticker'] != ticker or r['kind'] != 'CASE' for r in found)):
                        raise ValueError('missing original stream task')
                return tasks
            legacy = db.execute("SELECT payload FROM runtime_values WHERE namespace="
                                "'stream_admission_plans' AND key=?", (key,)).fetchone()
            if legacy and legacy[0] != expected:
                raise AdmissionPlanChanged(key)
            if period(self.clock()) != period(prepared_at):
                raise AdmissionClockChanged(key)
            control = ControlRepository(self)
            for candidate in candidates:
                identity = candidate['id']
                task = db.execute('SELECT ticker,kind FROM runtime_tasks WHERE id=?', (identity,)).fetchone()
                if task:
                    if task['ticker'] != ticker or task['kind'] != 'CASE':
                        raise ValueError('immutable task identity conflict')
                    continue
                if candidate['inputs'] is None:
                    raise ValueError('missing original stream task')
                control.admit_in_transaction(db, identity, ticker, candidate['eligibility_at'])
                # Actual admission is captured after writer/auth admission, not
                # before queueing for it. prepared_at only selects business mode.
                now = self.clock()
                if period(now) != period(prepared_at):
                    raise AdmissionClockChanged(key)
                at = now.isoformat()
                db.execute("INSERT INTO runtime_tasks(id,ticker,kind,status,inputs,receipt,max_failures,"
                           "due_at,updated_at) VALUES(?,?,'CASE','PENDING',"
                           "json_set(?,'$.admitted_at',?),'{}',1,?,?)",
                           (identity, ticker, candidate['inputs'], at, at, at))
                if candidate.get('phase'):
                    db.execute('UPDATE runtime_tasks SET phase=? WHERE id=?',
                               (candidate['phase'], identity))
            for identity, payload in skipped:
                db.execute("INSERT INTO runtime_values VALUES('message_admission_skips',?,?) "
                           "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload "
                           "WHERE runtime_values.payload IS NOT excluded.payload", (identity, payload))
            db.execute("INSERT INTO runtime_values VALUES('stream_admission_receipts',?,?) "
                       "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload", (key, receipt))
            self.advance_inbox_in_transaction(db, ticker, offset)
        return ids

    @staticmethod
    def advance_inbox_in_transaction(db, ticker, offset):
        db.execute("INSERT INTO runtime_values VALUES('inbox_highwater',?,?) "
                   "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload "
                   "WHERE CAST(runtime_values.payload AS INTEGER)<CAST(excluded.payload AS INTEGER)",
                   (ticker, str(offset)))

    def reconcile_interrupted(self, repository, ticker: str) -> int:
        """Repair only proven control/storage failures with an unfinished original Case."""
        with self.transaction(write=False) as db:
            rows = db.execute(
                "SELECT t.* FROM runtime_tasks t JOIN runtime_gaps g ON g.task_id=t.id "
                "WHERE t.ticker=? AND t.kind='CASE' AND t.status='FAILED' AND "
                "((g.code='RuntimeError' AND g.detail LIKE '%service is closed%') OR "
                "(g.code='OperationalError' AND g.detail IN "
                "('database is locked','database table is locked')))",
                (ticker,),
            ).fetchall()
        recovered = 0
        for raw in rows:
            task = self._task(raw)
            source_id = task["inputs"].get("source", {}).get("source_message_id")
            case = repository.get_case_by_source(source_id) if source_id else None
            if case is None or str(case.status) != "RUNNING":
                continue
            receipt = {
                **task["receipt"],
                "case_id": case.case_id,
                "infrastructure_recovery": {
                    "previous_failures": task["failures"],
                    "at": self.clock().isoformat(),
                },
            }
            payload = self.content.encode(receipt)
            with self.transaction(operation="task.reconcile_interrupted") as db:
                changed = db.execute(
                    "UPDATE runtime_tasks SET status='PENDING',failures=0,generation=generation+1,"
                    "owner=NULL,lease_until=NULL,receipt=?,due_at=?,updated_at=? "
                    "WHERE id=? AND status='FAILED' AND generation=?",
                    (
                        payload,
                        self.clock().isoformat(),
                        self.clock().isoformat(),
                        task["id"],
                        task["generation"],
                    ),
                ).rowcount
                if changed:
                    db.execute("UPDATE runtime_gaps SET closed=1 WHERE task_id=?", (task["id"],))
            recovered += changed
        return recovered

    def get_task(self, identity: str) -> dict[str, Any] | None:
        with self.transaction(write=False, expand=False, operation="task.get") as db:
            row = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
        return self._task(self.content.source_row(dict(row))) if row else None

    def tasks(
        self,
        *,
        ticker: str | None = None,
        kind: str | None = None,
        active_only: bool = False,
        sweep_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses, parameters = [], []
        for column, value in (("ticker", ticker), ("kind", kind)):
            if value is not None:
                clauses.append(column + "=?")
                parameters.append(value)
        if active_only:
            clauses.append("status IN ('PENDING','RUNNING')")
        if sweep_id is not None:
            clauses.append("json_extract(inputs,'$.sweep_id')=?")
            parameters.append(sweep_id)
        with self.transaction(write=False, expand=False, operation="task.list") as db:
            rows = db.execute(
                "SELECT * FROM runtime_tasks"
                + (" WHERE " + " AND ".join(clauses) if clauses else "")
                + " ORDER BY due_at,id",
                parameters,
            ).fetchall()
        return [self._task(self.content.source_row(dict(row))) for row in rows]

    def task_controls(self, ticker):
        """Dispatch candidates without dereferencing frozen bodies or receipts."""
        with self.transaction(write=False, expand=False, operation="task.controls") as db:
            rows = db.execute(
                "SELECT id,ticker,kind,status,due_at,lease_until,phase,"
                "json_extract(inputs,'$.mode') AS mode,json_extract(inputs,'$.sweep_id') AS sweep_id,"
                "json_extract(receipt,'$.infrastructure_recovery') IS NOT NULL AS recovering "
                "FROM runtime_tasks WHERE ticker=? AND status IN ('PENDING','RUNNING') ORDER BY due_at,id",
                (ticker,),
            ).fetchall()
        return [
            {
                **dict(r),
                "inputs": {"mode": r["mode"], "sweep_id": r["sweep_id"]},
                "receipt": {"infrastructure_recovery": r["recovering"]},
            }
            for r in rows
        ]

    def task_controls_by_id(self, identities):
        if not identities:
            return []
        with self.transaction(write=False, expand=False, operation="task.targeted") as db:
            rows = db.execute(
                "SELECT id,ticker,kind,status,due_at,phase,json_extract(inputs,'$.mode') mode "
                "FROM runtime_tasks WHERE id IN (" + ','.join('?' for _ in identities) + ')',
                identities).fetchall()
        by_id = {r['id']: {**dict(r), 'inputs': {'mode': r['mode']}} for r in rows}
        return [by_id[i] for i in identities if i in by_id]

    def task_highwater(self, ticker: str) -> int:
        with self.transaction(write=False) as db:
            row = db.execute(
                "SELECT coalesce(json_extract(inputs,'$.stream_offset'),0) FROM runtime_tasks "
                "WHERE ticker=? AND kind='CASE' ORDER BY coalesce(json_extract(inputs,'$.stream_offset'),0) DESC LIMIT 1",
                (ticker,),
            ).fetchone()
            return int(row[0]) if row else 0

    def claim_delivery(self, identity, ticker, intent_id, *, db=None):
        from doxagent.v2_control.running_mode_switch import active_switch
        now = self.clock()
        with self.transaction(operation="delivery.claim", expand=False) if db is None else nullcontext(db) as db:
            if active_switch(db, ticker):
                return None
            row = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            inputs = encode({"intent_id": intent_id})
            if row:
                if row["ticker"] != ticker or row["kind"] != "DELIVERY" or row["inputs"] != inputs:
                    raise ValueError("immutable task identity conflict")
                if row["status"] in {"SUCCEEDED","FAILED","HELD"} or row["due_at"] > now.isoformat() or (row["status"] == "RUNNING" and row["lease_until"] > now.isoformat()):
                    return None
            else:
                db.execute("INSERT INTO runtime_tasks(id,ticker,kind,status,inputs,receipt,max_failures,due_at,updated_at) VALUES(?,?,'DELIVERY','PENDING',?,'{}',2,?,?)", (identity,ticker,inputs,now.isoformat(),now.isoformat()))
            db.execute("UPDATE runtime_tasks SET status='RUNNING',owner=?,token=token+1,lease_until=?,updated_at=? WHERE id=?", (uuid4().hex,(now+timedelta(seconds=60)).isoformat(),now.isoformat(),identity))
            row = dict(db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone())
        return self._task(self.content.source_row(row))

    def prepare_delivery(self, task, identity, *, db=None):
        with self.transaction(operation="delivery.prepare", expand=False) if db is None else nullcontext(db) as db:
            self.fence(db, task)
            row = db.execute("SELECT payload FROM runtime_values WHERE namespace='trade_intents' AND key=?", (identity,)).fetchone()
            value = json.loads(row[0])
            if value["status"] not in {"READY", "UNKNOWN"}:
                raise ValueError("intent no longer eligible for delivery")
            value.update(submitted=True, status="UNKNOWN")
            db.execute("UPDATE runtime_values SET payload=? WHERE namespace='trade_intents' AND key=?", (encode(value), identity))
        return value

    def complete_delivery(self, task, intent, receipt, *, db=None):
        local = db is not None
        with self.transaction(operation="delivery.complete", expand=False) if db is None else nullcontext(db) as db:
            row = self.fence(db, task)
            identity = intent["intent_id"]
            if local:
                # Local intake already compared the complete intent under this writer.
                value = dict(intent)
            else:
                current = db.execute("SELECT payload FROM runtime_values WHERE namespace='trade_intents' AND key=?", (identity,)).fetchone()
                value = json.loads(current[0])
            value["status"] = receipt["status"]
            if intent.get("submitted"):
                value["submitted"] = True
            db.execute("INSERT OR REPLACE INTO runtime_values VALUES('trade_receipts',?,?)", (identity,encode(receipt)))
            db.execute("UPDATE runtime_values SET payload=? WHERE namespace='trade_intents' AND key=?", (encode(value),identity))
            saved = {**json.loads(row["receipt"]), "receipt":receipt}
            db.execute("UPDATE runtime_tasks SET receipt=?,status='SUCCEEDED',updated_at=? WHERE id=?", (encode(saved),self.clock().isoformat(),task["id"]))
            db.execute("UPDATE runtime_gaps SET closed=1 WHERE task_id=?", (task["id"],))
        task["receipt"] = saved

    def claim(
        self,
        identity: str,
        *,
        seconds: float = 1800,
        prepare_inputs: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        dispatch=None,
    ) -> dict[str, Any] | None:
        now = self.clock()
        with self.transaction(operation="task.claim", expand=False) as db:
            row = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            if not row or row["status"] in {"SUCCEEDED", "FAILED", "HELD"}:
                return None
            from doxagent.v2_control.running_mode_switch import active_switch

            if active_switch(db, row["ticker"]):
                return None
            if row["due_at"] > now.isoformat():
                return None
            if row["status"] == "RUNNING" and row["lease_until"] > now.isoformat():
                return None
            if row['kind'] == 'CASE' and row['phase'] == 'W1' and db.execute(
                "SELECT 1 FROM runtime_tasks WHERE ticker=? AND phase='W1' AND status='RUNNING' "
                "AND lease_until>? AND id<>? LIMIT 1", (row['ticker'], now.isoformat(), identity)
            ).fetchone():
                return None
            cap = {
                "SWEEP": 1,
                "MAINTENANCE": 1,
                "SELECTION": 1,
                "CASE": self.CASE_CONCURRENCY_PER_TICKER,
            }.get(row["kind"])
            if (
                cap
                and db.execute(
                    "SELECT COUNT(*) FROM runtime_tasks WHERE ticker=? AND kind=? "
                    "AND status='RUNNING' AND lease_until>? AND id<>?",
                    (row["ticker"], row["kind"], now.isoformat(), identity),
                ).fetchone()[0]
                >= cap
            ):
                return None
            receipt = row["receipt"]
            if row["kind"] == "CASE" and row["token"] == 0:
                receipt = encode({**json.loads(self.content.text(receipt)), "inputs_preparing": True})
            db.execute(
                "UPDATE runtime_tasks SET status='RUNNING',owner=?,token=token+1,"
                "lease_until=?,updated_at=?,receipt=? WHERE id=?",
                (uuid4().hex, (now + timedelta(seconds=seconds)).isoformat(),
                 now.isoformat(), receipt, identity),
            )
            claimed = dict(
                db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            )
            if dispatch is not None:
                dispatch(db, claimed)
        task = self._task(self.content.source_row(claimed))
        if task["receipt"].get("inputs_preparing") and not task["receipt"].get("inputs_ready"):
            task["_claimed_inputs"] = claimed["inputs"]
        task["_dispatch_ticket_saved"] = dispatch is not None
        return self.prepare_claimed(task, prepare_inputs) if prepare_inputs is not None else task

    def prepare_claimed(self, task, prepare_inputs, *, renewing=False):
        if (
            task["kind"] != "CASE"
            or task["receipt"].get("inputs_ready")
            or not task["receipt"].get("inputs_preparing")
        ):
            return task  # Includes legacy tasks frozen before this migration.
        raw_inputs = task.get("_claimed_inputs")
        if raw_inputs is None:
            with self.transaction(write=False, expand=False, operation="task.frozen_ref") as db:
                raw_inputs = db.execute(
                    "SELECT inputs FROM runtime_tasks WHERE id=?", (task["id"],)
                ).fetchone()[0]
        # Keep the raw frozen reference as the CAS comparison; never refreeze a
        # reclaimed task that already published its original inputs.
        from .heartbeat import heartbeat

        with nullcontext() if renewing else heartbeat(lambda: self.renew(task)):
            inputs = prepare_inputs(task["inputs"])
            prepared = self.content.encode(inputs)
            ready_at = self.clock().isoformat()
            receipt = self.content.encode({**task["receipt"], "inputs_ready": ready_at})
            with self.transaction(operation="task.inputs_ready", expand=False) as db:
                self.fence(db, task)
                changed = db.execute(
                    "UPDATE runtime_tasks SET inputs=?,receipt=? WHERE id=? AND inputs=?",
                    (prepared, receipt, task["id"], raw_inputs),
                ).rowcount
                if not changed:
                    raise LeaseLost(task["id"])
            task.pop("_claimed_inputs", None)
            task["inputs"] = inputs
            task["receipt"]["inputs_ready"] = ready_at
        return task

    def fence(self, db: sqlite3.Connection, task: dict[str, Any]) -> sqlite3.Row:
        row = db.execute(
            "SELECT id,kind,status,owner,token,lease_until,receipt,failures,max_failures FROM runtime_tasks WHERE id=?",
            (task["id"],),
        ).fetchone()
        if (
            not row
            or row["status"] != "RUNNING"
            or row["token"] != task["token"]
            or row["owner"] != task["owner"]
            or row["lease_until"] <= self.clock().isoformat()
        ):
            raise LeaseLost(task["id"])
        return cast(sqlite3.Row, row)

    def advance_case(self, task, phase):
        with self.transaction(operation='case.advance') as db:
            self.fence(db, task)
            db.execute("UPDATE runtime_tasks SET phase=?,status='PENDING',due_at=?,"
                       "owner=NULL,lease_until=NULL WHERE id=?",
                       (phase, self.clock().isoformat(), task['id']))
        task['phase'] = phase

    def renew(self, task: dict[str, Any], seconds: float = 120) -> None:
        with self.transaction(operation="task.renew", expand=False, timeout=0.1) as db:
            self.fence(db, task)
            db.execute(
                "UPDATE runtime_tasks SET lease_until=?,updated_at=? WHERE id=?",
                (
                    (self.clock() + timedelta(seconds=seconds)).isoformat(),
                    self.clock().isoformat(),
                    task["id"],
                ),
            )

    def _save_receipt(self, task, receipt, *, finish=False):
        def save():
            with self.transaction(write=False, expand=False) as db:
                raw = db.execute('SELECT receipt FROM runtime_tasks WHERE id=?', (task['id'],)).fetchone()[0]
            # Preserve unchanged Native references verbatim. A ticker-wide O2
            # frame can be large; page/heartbeat progress must not expand and
            # republish its entire immutable candidate set.
            base = json.loads(raw)
            value = {**task['receipt'], **receipt}
            owner = dict(base.get('_gc_owner') or {})
            frame = receipt.get('frame')
            if isinstance(frame, dict):
                ref = ((frame.get('base') or {}).get('artifacts') or {}).get('event_library') or {}
                owner = dict(run_id=frame.get('run_id'), event_library_root=ref.get('root'),
                             event_library_version=ref.get('version'))
            patch = dict(receipt)
            if owner:
                owner['event_versions'] = sorted({int(v) for v in (
                    owner.get('event_library_version'),
                    (value.get('o2_page_input') or {}).get('base_version'),
                    (value.get('o2') or {}).get('version')) if v is not None})
                patch['_gc_owner'] = value['_gc_owner'] = owner
            encoded_patch = json.loads(self.content.encode(patch))
            prepared = encode({**base, **encoded_patch})
            with self.transaction(expand=False) as db:
                row = self.fence(db, task)
                if row['receipt'] != raw:
                    raise sqlite3.OperationalError('database is locked')
                db.execute('UPDATE runtime_tasks SET receipt=?,updated_at=?' +
                           (",status='SUCCEEDED'" if finish else '') + ' WHERE id=?',
                           (prepared, self.clock().isoformat(), task['id']))
                if finish:
                    db.execute('UPDATE runtime_gaps SET closed=1 WHERE task_id=?', (task['id'],))
                    if row['kind'] == 'MAINTENANCE':
                        from .owner_exit import enqueue
                        enqueue(db,task['id'],value,self.clock())
            task['receipt'] = value
        retry_write(save)

    def checkpoint(self, task: dict[str, Any], **receipt: Any) -> None:
        self._save_receipt(task, receipt)

    def finish(self, task: dict[str, Any], **receipt: Any) -> None:
        self._save_receipt(task, receipt, finish=True)

    def fail(self, task: dict[str, Any], error: Exception, *, retryable: bool = True) -> None:
        def save():
            with self.transaction(write=False, expand=False) as db:
                row = dict(self.fence(db, task))
            raw = row["receipt"]
            can_retry = retryable
            count = row["failures"] + 1
            failures, maximum, delay = count, row["max_failures"], 5
            receipt = json.loads(self.content.text(raw))
            if row["kind"] == "MAINTENANCE" and isinstance(error, MaintenancePhaseFailure):
                # O2 map/edit/review and O3 each get their own bounded budget.
                # Startup outages must not spend the later semantic phase's retries.
                key = f"{error.scope}:{error.phase}"
                counters = dict(receipt.get("phase_failures", {}))
                failures = counters.get(key, 0) + 1
                counters[key] = failures
                maximum = 3 if error.scope == "infrastructure" else row["max_failures"]
                delay = (60, 300, 900)[min(failures - 1, 2)]
                can_retry = can_retry and error.retryable
                receipt.update(
                    phase_failures=counters,
                    last_phase_failure={
                        "phase": error.phase,
                        "scope": error.scope,
                        "code": error.code,
                        "count": failures,
                        "maximum": maximum,
                        "retryable": error.retryable,
                    },
                )
            status = "PENDING" if can_retry and failures < maximum else "FAILED"
            if row["kind"] in {"MAINTENANCE", "SWEEP"}:
                from .maintenance_recovery import transient_failure

                if transient_failure(getattr(error, "code", type(error).__name__), str(error)):
                    # Keep phase counts/checkpoints; a settled infrastructure outage
                    # cools down instead of requiring a human to reopen the task.
                    status = "PENDING"
                    delay = (60, 300, 900, 3600)[min(failures - 1, 3)]
            if row['kind']=='MAINTENANCE' and task.get('inputs',{}).get('period235'):
                # Bounded original-task engineering recovery; no automatic resurrection.
                until=receipt.get('o2_local_until') or (receipt.get('o2_recovery') or {}).get('until')
                if not until:
                    until=(self.clock()+timedelta(seconds=300)).isoformat()
                receipt['o2_local_until']=until
                if self.clock() < datetime.fromisoformat(until):
                    status='PENDING'
                    delay=min(delay,60)
                else:
                    status='FAILED'
                    receipt['maintenance_retired']=self.clock().isoformat()
                    receipt['administrative_reason']='O2_RECOVERY_DEADLINE_EXCEEDED'
            prepared = self.content.encode(receipt)
            with self.transaction(expand=False) as db:
                current = self.fence(db, task)
                if current['receipt'] != raw or current['failures'] != row['failures']:
                    raise sqlite3.OperationalError('database is locked')
                db.execute(
                        "UPDATE runtime_tasks SET status=?,failures=?,due_at=?,updated_at=?,receipt=? "
                    "WHERE id=?",
                    (
                        status,
                        count,
                        (self.clock() + timedelta(seconds=delay)).isoformat(),
                        self.clock().isoformat(),
                        prepared,
                        task["id"],
                    ),
                )
                self._gap(db, task["id"], task["ticker"], type(error).__name__, str(error)[:1000])
        retry_write(save)

    def _gap(
        self, db: sqlite3.Connection, identity: str, ticker: str, code: str, detail: str
    ) -> None:
        db.execute(
            "INSERT INTO runtime_gaps VALUES(?,?,?,?,?,0,?) ON CONFLICT(id) DO UPDATE "
            "SET code=excluded.code,detail=excluded.detail,closed=0",
            (identity, identity, ticker, code, detail, self.clock().isoformat()),
        )

    def gap(self, identity: str, ticker: str, code: str, detail: str = "") -> None:
        with self.transaction() as db:
            self._gap(db, identity, ticker, code, detail)

    def gaps(self, ticker: str | None = None) -> list[dict[str, Any]]:
        with self.transaction(write=False) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM runtime_gaps WHERE (? IS NULL OR ticker=?)", (ticker, ticker)
                )
            ]

    def resume(self, identity: str, reason: str) -> None:
        if not reason.strip():
            raise ValueError("resume reason required")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (identity,)).fetchone()
            if not row or row["status"] != "FAILED":
                raise ValueError("only failed tasks may be resumed")
            receipt = {**json.loads(row["receipt"]), "resume_reason": reason}
            receipt.pop("phase_failures", None)
            receipt.pop("last_phase_failure", None)
            db.execute(
                "UPDATE runtime_tasks SET status='PENDING',generation=generation+1,"
                "failures=0,receipt=?,due_at=? WHERE id=?",
                (self.content.encode(receipt), self.clock().isoformat(), identity),
            )

    def get(self, namespace: str, key: str, default: Any = None) -> Any:
        with self.transaction(write=False, expand=False, operation="value.read." + namespace) as db:
            row = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace=? AND key=?", (namespace, key)
            ).fetchone()
        return json.loads(self.content.text(row[0])) if row else default

    def set(self, namespace: str, key: str, value: Any, *, release_event_body=False) -> None:
        payload = self.prepare_value(namespace, value)
        self.set_prepared(namespace, key, payload, release_event_body=release_event_body)

    def prepare_value(self, namespace, value):
        if namespace == 'sweep_bundle' and value.get('inputs'):
            inputs = value['inputs']
            value = {**value, 'event_body_ref': dict(root=inputs.get('event_library_root'),
                version=(inputs.get('index') or {}).get('version'))}
        keep = {'reference_deliveries': ('before', 'after'),
                'w3_citation_scope': ('events',)}.get(namespace, ())
        payload = (
            self.content.encode(value, keep=keep)
            if namespace
            in {
                "worker_requests",
                "worker_receipts",
                "round_inputs",
                "worker_invocations",
                "sweep_bundle",
                "reference_baselines",
                "reference_deliveries",
                "w3_citation_scope",
            }
            else encode(value)
        )

        return payload

    def set_prepared(self, namespace, key, payload, *, release_event_body=False):
        def save():
            with self.transaction(
                operation="value." + namespace, timeout=min(2, self.busy_timeout_seconds)
            ) as db:
                db.execute(
                    "INSERT INTO runtime_values VALUES(?,?,?) ON CONFLICT(namespace,key) "
                    "DO UPDATE SET payload=excluded.payload WHERE runtime_values.payload IS NOT excluded.payload",
                    (namespace, key, payload),
                )
                if release_event_body and namespace == 'round_inputs' and key.endswith(':W1:R2'):
                    field = 'event_version'
                    db.execute(f'UPDATE runtime_case_resource_refs SET {field}=NULL WHERE case_id=? AND EXISTS ('
                               "SELECT 1 FROM runtime_v2_cases WHERE case_id=runtime_case_resource_refs.case_id "
                               "AND json_extract(payload_json,'$.w3_contract_version')='persistent-runtime.w3.v6')",
                               (key[:-len(':W1:R2')],))

        retry_write(save, seconds=self.busy_timeout_seconds)

    def delete(self, namespace: str, key: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM runtime_values WHERE namespace=? AND key=?", (namespace, key))

    def values(self, namespace: str) -> list[Any]:
        with self.transaction(write=False) as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM runtime_values WHERE namespace=? ORDER BY key",
                    (namespace,),
                )
            ]

    def freeze(self, value: Any) -> str:
        identity = digest(value)
        payload = self.content.encode(value)

        def save():
            with self.transaction(
                operation="snapshot.freeze", timeout=min(2, self.busy_timeout_seconds)
            ) as db:
                db.execute(
                    "INSERT OR IGNORE INTO runtime_snapshots VALUES(?,?)", (identity, payload)
                )

        retry_write(save, seconds=self.busy_timeout_seconds)
        return identity

    def snapshot(self, identity: str) -> Any:
        with self.transaction(write=False) as db:
            row = db.execute(
                "SELECT payload FROM runtime_snapshots WHERE id=?", (identity,)
            ).fetchone()
            if row is None or digest(json.loads(row[0])) != identity:
                raise ValueError("immutable runtime snapshot unavailable or corrupted")
            return json.loads(row[0])
