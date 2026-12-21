"""One physical checkpoint and pending inputs, without per-poll proof records."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from ..schema import canonical_json, new_id, sha256_text, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collector_work(
 work_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,unit TEXT NOT NULL,plan_id TEXT NOT NULL,
 state_json TEXT NOT NULL,progress_version INTEGER NOT NULL DEFAULT 0,health_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS collector_plan(
 plan_id TEXT PRIMARY KEY,work_id TEXT NOT NULL,generation TEXT NOT NULL,members_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS collector_plan_work ON collector_plan(work_id);
CREATE TABLE IF NOT EXISTS capture_inbox(
 capture_id TEXT PRIMARY KEY,run_id TEXT NOT NULL,work_id TEXT,plan_id TEXT,source_id TEXT NOT NULL,
 binding_id TEXT NOT NULL,ticker TEXT NOT NULL,unit TEXT NOT NULL,observed_at TEXT NOT NULL,
 committed_at TEXT NOT NULL,request_started_at TEXT,poll_due_at TEXT,source_version INTEGER,
 binding_version INTEGER,targets_json TEXT NOT NULL,payload TEXT NOT NULL,
 not_before TEXT NOT NULL,last_error TEXT);
CREATE INDEX IF NOT EXISTS inbox_ready ON capture_inbox(not_before,source_id,observed_at);
CREATE INDEX IF NOT EXISTS inbox_source_ready ON capture_inbox(source_id,not_before,observed_at);
CREATE TABLE IF NOT EXISTS input_seen(input_key TEXT PRIMARY KEY,observed_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS input_seen_time ON input_seen(observed_at);
CREATE TABLE IF NOT EXISTS first_seen(identity TEXT PRIMARY KEY,observed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collector_hour(
 work_id TEXT NOT NULL,plan_id TEXT NOT NULL,hour TEXT NOT NULL,seq INTEGER NOT NULL,
 requests INTEGER NOT NULL,refreshes INTEGER NOT NULL,failures INTEGER NOT NULL,
 deferred INTEGER NOT NULL,latency_ms INTEGER NOT NULL,
 PRIMARY KEY(work_id,plan_id,hour));
CREATE INDEX IF NOT EXISTS collector_hour_time ON collector_hour(hour);
CREATE INDEX IF NOT EXISTS collector_work_plan ON collector_work(plan_id);
CREATE INDEX IF NOT EXISTS inbox_plan ON capture_inbox(plan_id);
CREATE INDEX IF NOT EXISTS collector_hour_plan ON collector_hour(plan_id);
"""

# Volatile scheduling/telemetry does not force a durable unchanged poll commit.
OBSERVATION = frozenset(
    {
        "last_attempt_at",
        "last_latency_ms",
        "last_capture_at",
        "last_success_at",
        "status",
        "last_error_code",
        "last_error_message",
        "next_dispatch_at",
        "race_observation",
        "ibkr_observation",
        "barrons_observation",
        "wire_observation",
        "http_timing",
        "window_coverage",
        "parser_rejections",
    }
)


class AcquisitionStore:
    schema_version = 3

    def __init__(self, path, *, initialize=False, keep_wal=False):
        self.path = Path(path)
        from doxagent.sqlite_handoff import assert_ready

        assert_ready(self.path)
        self._writer = threading.RLock()
        self._db = None
        self._observations = {}
        self._hours = {}
        self._members = {}
        self._runs = {}
        self._run_work = {}
        self._gc_at = 0.0
        self._gc_position = 0
        self._gc_indexes_ready = None
        if initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                legacy = db.execute("SELECT 1 FROM sqlite_master WHERE name='units'").fetchone()
                schema = (
                    db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                    if legacy
                    else None
                )
                if legacy and (not schema or json.loads(schema[0]).get("version") != 3):
                    raise RuntimeError(
                        "Collector schema 2 requires explicit lean migration before activation"
                    )
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
                db.execute(
                    "INSERT OR REPLACE INTO meta VALUES('schema',?)",
                    (canonical_json({"version": 3}),),
                )

        elif self.path.is_file():
            with closing(
                sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                schema = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                if not schema or json.loads(schema[0]).get("version") != 3:
                    raise RuntimeError(
                        "Collector schema 2 requires explicit lean migration before activation"
                    )

    @contextmanager
    def connection_scope(self):
        yield

    @contextmanager
    def connect(self, *, write=False):
        if write:
            with self._writer:
                if self._db is None:
                    self._db = sqlite3.connect(
                        self.path, isolation_level=None, timeout=1, check_same_thread=False
                    )
                    self._db.row_factory = sqlite3.Row
                    self._db.execute("PRAGMA synchronous=FULL")
                db = self._db
                try:
                    db.execute("BEGIN IMMEDIATE")
                    yield db
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
        else:
            db = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=0.2,
            )
            db.row_factory = sqlite3.Row
            try:
                yield db
            finally:
                db.close()

    @contextmanager
    def read_current(self):
        """Owner-serialized autocommit read, without a new short connection."""
        with self._writer:
            if self._db is None:
                self._db = sqlite3.connect(self.path,isolation_level=None,timeout=1,check_same_thread=False)
                self._db.row_factory = sqlite3.Row
                self._db.execute('PRAGMA synchronous=FULL')
            yield self._db

    def close(self):
        while self._hours or self._observations:
            self.flush()
        with self._writer:
            if self._db:
                self._db.close()
                self._db = None

    def get_meta(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def meta(self, key, value):
        encoded = canonical_json(value)
        with self.connect(write=True) as db:
            db.execute(
                "INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value "
                "WHERE meta.value<>excluded.value",
                (key, encoded),
            )

    def configure_work(self, source, targets, unit, generation, states, *, physical_key):
        work_id = canonical_json(physical_key)
        members = {
            b.binding_id: {
                "ticker": b.ticker,
                "binding_version": b.version,
                "required": int(states[(b.binding_id, unit)]["required"]),
                "bootstrap_complete": states[(b.binding_id, unit)]["state"].get(
                    "bootstrap_complete", False
                ),
            }
            for b in targets
        }
        encoded = canonical_json(members)
        plan_id = sha256_text(canonical_json([work_id, generation, members]))
        state = states[(targets[0].binding_id, unit)]["state"]
        critical = canonical_json({k: v for k, v in state.items() if k not in OBSERVATION})
        with self._writer:
            for b in targets:
                previous = self._members.get((b.binding_id, unit))
                if source.source_id in {'nist_news', 'ema_chmp_highlights'} and previous and previous != work_id:
                    # Retain old checkpoints/history, retire their old physical
                    # membership once when merging these public feed work units.
                    self.disable_unit(b.binding_id, unit)
                self._members[(b.binding_id, unit)] = work_id
            with self.connect() as db:
                old = db.execute(
                    "SELECT plan_id FROM collector_work WHERE work_id=?", (work_id,)
                ).fetchone()
            if old and old[0] == plan_id:
                return
            with self.connect(write=True) as db:
                db.execute(
                    "INSERT OR IGNORE INTO collector_plan VALUES(?,?,?,?)",
                    (plan_id, work_id, generation, encoded),
                )
                db.execute(
                    "INSERT INTO collector_work(work_id,source_id,unit,plan_id,state_json) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(work_id) DO UPDATE SET plan_id=excluded.plan_id,state_json=excluded.state_json, "
                    "progress_version=collector_work.progress_version+1",
                    (work_id, source.source_id, unit, plan_id, critical),
                )

    def head_rows(self, *, tickers=None):
        rows = []
        for (bid, unit), record in self.states().items():
            if tickers and record["ticker"] not in tickers:
                continue
            state = record["state"]
            head = {k: state.get(k) for k in OBSERVATION}
            head["coverage_plan"] = dict(
                epoch=state.get("target_due_at"),
                interval=state.get("schedule_interval_seconds"),
                group=state.get("coverage_group"),
            )
            if state.get("_ir_endpoint"):
                ir = state.get("checkpoint", {}).get("ir_state", {})
                head["ir_endpoint"] = dict(
                    state["_ir_endpoint"], **{k: v for k, v in ir.items() if k != "checkpoint"}
                )
                head["ir_endpoint"].update(
                    status="failed"
                    if state.get("status") == "failed"
                    else ir.get("status", "never_polled"),
                    last_attempt_at=state.get("last_attempt_at"),
                    next_due_at=state.get("next_dispatch_at"),
                    last_error_code=state.get("last_error_code"),
                    last_error_message=state.get("last_error_message"),
                    http_status=state.get("ir_http_status", ir.get("http_status")),
                    consecutive_failures=state.get(
                        "ir_consecutive_failures", ir.get("consecutive_failures", 0)
                    ),
                )
            rows.append(
                dict(
                    binding_id=bid,
                    unit=unit,
                    required=record["required"],
                    head_json=canonical_json(head),
                    epoch=state.get("target_due_at"),
                    period=state.get("schedule_interval_seconds"),
                )
            )
        return rows

    def hour_summary(self, bindings, now):
        result = {}
        with self.connect() as db:
            rows = db.execute(
                "SELECT h.*,p.members_json FROM collector_hour h JOIN collector_plan p USING(plan_id) "
                "WHERE hour>=? AND hour<?",
                (
                    (now - timedelta(hours=24))
                    .replace(minute=0, second=0, microsecond=0)
                    .isoformat(),
                    now.replace(minute=0, second=0, microsecond=0).isoformat(),
                ),
            ).fetchall()
        members = {}
        for row in rows:
            for bid in json.loads(row["members_json"]):
                members.setdefault(bid, []).append(row)
        for binding in bindings:
            selected = members.get(binding["binding_id"], [])
            total = sum(r["seq"] for r in selected)
            valid = sum(r["refreshes"] for r in selected)
            result[binding["binding_id"]] = dict(
                expected=total,
                succeeded=valid,
                ratio=valid / total if total else None,
                refresh_seconds=None,
                from_at=min((r["hour"] for r in selected), default=None),
                until_at=now.isoformat(),
                samples=total,
                basis="PHYSICAL_ATTEMPTS_HOURLY_V3",
                metric_version=3,
                partial=not bool(selected),
                failures=sum(r["failures"] for r in selected),
                deferred=sum(r["deferred"] for r in selected),
            )
        return result

    def states(self):
        result = {}
        with self.connect() as db:
            rows = db.execute(
                "SELECT w.*,p.generation,p.members_json FROM collector_work w "
                "JOIN collector_plan p USING(plan_id)"
            ).fetchall()
        for row in rows:
            state = json.loads(row["state_json"]) | json.loads(row["health_json"])
            for bid, member in json.loads(row["members_json"]).items():
                self._members[(bid, row["unit"])] = row["work_id"]
                result[(bid, row["unit"])] = dict(
                    binding_id=bid,
                    unit=row["unit"],
                    source_id=row["source_id"],
                    ticker=member["ticker"],
                    required=member["required"],
                    generation=row["generation"],
                    input_key=None,
                    state=copy.deepcopy(state)
                    | {"bootstrap_complete": member.get("bootstrap_complete", False)}
                    | (
                        {}
                        if member.get("bootstrap_complete")
                        else {"last_capture_at": None, "last_success_at": None}
                    ),
                )
        return result

    def save_unit(self, source, binding, unit, state, generation, *, required=True, **_):
        work = self._members.get((binding.binding_id, unit))
        if not work:
            records = {
                (binding.binding_id, unit): dict(
                    state=state, generation=generation, required=required
                )
            }
            key = (
                source.source_id
                if source.acquisition_mode.shared_distribution
                else binding.binding_id,
                unit,
            )
            self.configure_work(source, [binding], unit, generation, records, physical_key=key)
            return
        with self.connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM collector_work WHERE work_id=? AND "
                "plan_id IN (SELECT plan_id FROM collector_plan WHERE generation=?)",
                (work, generation),
            ).fetchone()
        critical = canonical_json({k: v for k, v in state.items() if k not in OBSERVATION})
        if row and row[0] != critical:
            with self.connect(write=True) as connection:
                self._progress(connection, work, generation, state)

    def schedule(self, *args, **kwargs):
        pass

    def disable_unit(self, binding_id, unit, *, at=None):
        work = self._members.get((binding_id, unit))
        if not work:
            return
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT p.* FROM collector_work w JOIN collector_plan p USING(plan_id) "
                "WHERE w.work_id=?",
                (work,),
            ).fetchone()
            if not row:
                return
            members = json.loads(row["members_json"])
            if binding_id not in members or members[binding_id]["required"] < 0:
                return
            members[binding_id]["required"] = -1
            plan_id = sha256_text(canonical_json([work, row["generation"], members]))
            db.execute(
                "INSERT OR IGNORE INTO collector_plan VALUES(?,?,?,?)",
                (plan_id, work, row["generation"], canonical_json(members)),
            )
            db.execute("UPDATE collector_work SET plan_id=? WHERE work_id=?", (plan_id, work))

    def start(self, source, targets, unit, run_id, due, dispatched, interval):
        self._runs[run_id] = (due.isoformat(), dispatched.isoformat())
        self._run_work[run_id] = self._members.get((targets[0].binding_id,unit))

    def _prepare_capture(self, db, source, targets, unit, payload, observed, run_id, requests):
        messages = payload["result"]["messages"]
        if not messages:
            return
        keys = payload.get("input_keys") or []
        if keys:
            known = {
                r[0]
                for r in db.execute(
                    "SELECT input_key FROM input_seen "
                    "WHERE input_key IN (SELECT value FROM json_each(?)) AND observed_at>=?",
                    (canonical_json(keys),(utc_now()-timedelta(hours=48)).isoformat()),
                )
            }
            pairs = [(m, k) for m, k in zip(messages, keys, strict=True) if k not in known]
            if not pairs:
                return
            payload = dict(
                payload,
                result=dict(payload["result"], messages=[m for m, _ in pairs]),
                input_keys=[k for _, k in pairs],
            )

        work_id = self._members.get((targets[0].binding_id, unit))
        plan = db.execute(
            "SELECT plan_id FROM collector_work WHERE work_id=?", (work_id,)
        ).fetchone()
        now = utc_now().isoformat()
        request = next((r for r in reversed(requests) if r.get("list_validated")), {})
        return (
            [(k, observed) for k in payload.get("input_keys", [])],
            (
                new_id("capture"),
                run_id,
                work_id,
                plan[0] if plan else None,
                source.source_id,
                targets[0].binding_id,
                targets[0].ticker,
                unit,
                observed,
                now,
                request.get("request_started_at"),
                self._runs.get(run_id, (None,))[0],
                source.version,
                targets[0].version,
                "[]",  # Frozen targets are already in payload; column is legacy handoff only.
                canonical_json(payload),
                now,
            ),
        )

    @staticmethod
    def _insert_capture(db, prepared):
        if prepared:
            keys, values = prepared
            db.executemany("INSERT INTO input_seen VALUES(?,?) ON CONFLICT(input_key) DO UPDATE SET observed_at=excluded.observed_at WHERE input_seen.observed_at<?", [(key,at,(utc_now()-timedelta(hours=48)).isoformat()) for key,at in keys])
            db.execute(
                "INSERT INTO capture_inbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)", values
            )

    def _capture(self, db, *args):
        self._insert_capture(db, self._prepare_capture(db, *args))

    def _progress(self, db, work, generation, state, *, encoded=None):
        encoded = (
            encoded
            if encoded is not None
            else canonical_json({k: v for k, v in state.items() if k not in OBSERVATION})
        )
        db.execute(
            "UPDATE collector_work SET state_json=?,progress_version=progress_version+1 "
            "WHERE work_id=? AND state_json<>? AND EXISTS "
            "(SELECT 1 FROM collector_plan p WHERE p.plan_id=collector_work.plan_id AND p.generation=?)",
            (encoded, work, encoded, generation),
        )

    def capture_page(
        self,
        source,
        targets,
        unit,
        payload,
        input_key,
        observed,
        run_id,
        requests,
        *,
        checkpoint=None,
        generation=None,
        _timings=None,
    ):
        if _timings is not None:
            import time
            started = time.monotonic()
        with self._writer:
            if _timings is not None:
                admitted = time.monotonic()
                _timings['lock_ms'] = (admitted-started)*1000
            work = self._members.get((targets[0].binding_id, unit))
            with self.read_current() as db:
                prepared = self._prepare_capture(
                    db, source, targets, unit, payload, observed, run_id, requests
                )
                row = db.execute(
                    "SELECT state_json FROM collector_work WHERE work_id=?", (work,)
                ).fetchone() if checkpoint is not None else None
            state = (
                json.loads(row[0]) | {"checkpoint": checkpoint}
                if row and checkpoint is not None
                else None
            )
            encoded = canonical_json(state) if state is not None else None
            if _timings is not None:
                _timings.update(prepare_ms=(time.monotonic()-admitted)*1000,
                                capture_id=prepared[1][0] if prepared else None,
                                observed_at=observed, prepared_at=prepared[1][9] if prepared else None)
            if not prepared and (encoded is None or encoded == row[0]):
                return
            if _timings is not None:
                begin = time.monotonic()
            with self.connect(write=True) as db:
                if _timings is not None:
                    _timings['begin_ms'] = (time.monotonic()-begin)*1000
                self._insert_capture(db, prepared)
                if encoded is not None and encoded != row[0]:
                    self._progress(
                        db, work, generation or payload["generation"], state, encoded=encoded
                    )
                if _timings is not None:
                    commit = time.monotonic()
            if _timings is not None:
                _timings['commit_ms'] = (time.monotonic()-commit)*1000

    def capture_stream(self, source, targets, payload, observed, session, *, _timings=None):
        # Same short transaction as polled inputs; encode before BEGIN.
        return self.capture_page(source, targets, "STREAM", payload, None, observed, session, [], _timings=_timings)

    def finish(
        self,
        source,
        targets,
        unit,
        state,
        generation,
        *,
        run_id,
        due,
        dispatched,
        requests,
        valid,
        reason=None,
        capture_payloads=(),
        page_committed=False,
    ):
        work = self._members.get((targets[0].binding_id, unit))
        critical = canonical_json({k: v for k, v in state.items() if k not in OBSERVATION})
        with self._writer:
            with self.read_current() as db:
                row = db.execute(
                    "SELECT w.*,p.generation,p.members_json FROM collector_work w "
                    "JOIN collector_plan p USING(plan_id) WHERE w.work_id=?",
                    (work,),
                ).fetchone()
            if not row or row["generation"] != generation:
                # Captured messages remain valid input, but stale progress cannot overwrite a new plan.
                if capture_payloads:
                    with self.connect(write=True) as db:
                        for payload, _, observed in capture_payloads:
                            self._capture(
                                db, source, targets, unit, payload, observed, run_id, requests
                            )
                self._runs.pop(run_id, None)
                self._run_work.pop(run_id,None)
                return
            health = {k: v for k, v in state.items() if k in OBSERVATION}
            listing = [
                r
                for r in requests
                if r.get("role", "listing") == "listing"
                and r.get("list_validated")
                and r.get("proof_basis") == "TRANSPORT_SEND"
                and not r.get("error_type")
                and (r.get("status_code") is None or 200 <= r["status_code"] < 400)
            ]
            fresh = bool(listing and (valid or page_committed))
            if fresh:
                health.update(
                    last_capture_at=listing[-1]["response_received_at"],
                    last_success_at=utc_now().isoformat(),
                )
            self._observations[work] = health
            member_state = (row['members_json'],)
            bootstrap_change = bool(
                state.get("bootstrap_complete")
                and (valid or page_committed)
                and any(
                    not m.get("bootstrap_complete") for m in json.loads(member_state[0]).values()
                )
            )
            prepared = []
            if capture_payloads:
                with self.read_current() as db:
                    prepared = [
                    self._prepare_capture(db, source, targets, unit, p, at, run_id, requests)
                    for p, _, at in capture_payloads
                ]
            if critical != row["state_json"] or any(prepared) or bootstrap_change:
                with self.connect(write=True) as db:
                    for item in prepared:
                        self._insert_capture(db, item)
                    self._progress(db, work, generation, state, encoded=critical)
                    if state.get("bootstrap_complete") and (valid or page_committed):
                        # Bootstrap is a logical member fact, not N checkpoint copies.
                        plan = db.execute(
                            "SELECT members_json FROM collector_plan WHERE plan_id=?",
                            (row["plan_id"],),
                        ).fetchone()
                        members = json.loads(plan[0])
                        if any(not m.get("bootstrap_complete") for m in members.values()):
                            for member in members.values():
                                member["bootstrap_complete"] = True
                            pid = sha256_text(canonical_json([work, generation, members]))
                            db.execute(
                                "INSERT OR IGNORE INTO collector_plan VALUES(?,?,?,?)",
                                (pid, work, generation, canonical_json(members)),
                            )
                            db.execute(
                                "UPDATE collector_work SET plan_id=? WHERE work_id=?", (pid, work)
                            )
            hour = utc_now().replace(minute=0, second=0, microsecond=0).isoformat()
            key = (work, row["plan_id"], hour)
            bucket = self._hours.get(key)
            if bucket is None:
                with self.read_current() as db:
                    prior = db.execute(
                        "SELECT seq,requests,refreshes,failures,deferred,latency_ms FROM collector_hour "
                        "WHERE work_id=? AND plan_id=? AND hour=?",
                        key,
                    ).fetchone()
                bucket = self._hours[key] = list(prior) if prior else [0, 0, 0, 0, 0, 0]
            bucket[0] += 1
            bucket[1] += sum(r.get("proof_basis") == "TRANSPORT_SEND" for r in requests)
            bucket[2] += int(fresh)
            deferred = bool(
                reason
                and (
                    "deferred" in reason.lower()
                    or "recovery" in reason.lower()
                    or reason == "identity_control_busy"
                    or reason.startswith("COLLECTION_")
                )
            )
            bucket[3] += int(bool(reason) and not deferred)
            bucket[4] += int(deferred)
            bucket[5] += state.get("last_latency_ms") or 0
            self._runs.pop(run_id, None)
            self._run_work.pop(run_id,None)

    def flush(self):
        import copy
        import time
        for _ in range(4):
            if not self._writer.acquire(timeout=0.1):return
            try:
                hours={key:tuple(value) for key,value in list(self._hours.items())[:128]}
                observations=copy.deepcopy(dict(list(self._observations.items())[:128]))
            finally:self._writer.release()
            if not hours and not observations:return
            encoded=[(canonical_json(value),key) for key,value in observations.items()]
            if not self._writer.acquire(timeout=0.1):return
            try:
                with self.connect(write=True) as db:
                    db.executemany('UPDATE collector_work SET health_json=? WHERE work_id=?',encoded)
                    db.executemany('INSERT INTO collector_hour VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(work_id,plan_id,hour) DO UPDATE SET seq=excluded.seq,requests=excluded.requests,refreshes=excluded.refreshes,failures=excluded.failures,deferred=excluded.deferred,latency_ms=excluded.latency_ms WHERE seq<excluded.seq',[(*key,*values) for key,values in hours.items()])
                for pending,selected in ((self._hours,hours),(self._observations,observations)):
                    for key,value in selected.items():
                        current=pending.pop(key,None)
                        if current is not None and (tuple(current) if pending is self._hours else current)!=value:
                            pending[key]=current
            finally:self._writer.release()
            time.sleep(0)  # Hand back the lock between naturally available chunks.

    def maintain(self):
        import time
        self.flush()
        if time.monotonic() < self._gc_at:
            return
        self._gc_at = time.monotonic() + 300
        cutoff = (utc_now()-timedelta(hours=72)).isoformat()
        with self.connect() as reader:
            if self._gc_indexes_ready is None:
                from .maintenance_upgrade import INDEXES
                present={r[0] for r in reader.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                self._gc_indexes_ready=set(INDEXES)<=present
            deadline = time.monotonic()+.1
            reader.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
            try:
                plans = reader.execute('SELECT rowid,plan_id,work_id FROM collector_plan WHERE rowid>? ORDER BY rowid LIMIT 64', (self._gc_position,)).fetchall()
            except sqlite3.OperationalError:
                return
        if not self._gc_indexes_ready:
            plans=[]  # Core polling remains live until the fenced index installation.
        self._gc_position = plans[-1][0] if len(plans)==64 else 0
        if not self._writer.acquire(blocking=False):
            return
        try:
            # Pending observations still need their plan/member mapping.
            protected = {key[1] for key in self._hours}
            with self.connect(write=True) as db:
                deadline=time.monotonic()+.02
                db.execute('PRAGMA busy_timeout=20')
                db.set_progress_handler(lambda: time.monotonic() >= deadline,1000)
                try:
                    count=db.execute('DELETE FROM collector_hour WHERE rowid IN (SELECT rowid FROM collector_hour WHERE hour<? LIMIT 64)',(cutoff,)).rowcount
                    count+=db.execute('DELETE FROM input_seen WHERE rowid IN (SELECT rowid FROM input_seen WHERE observed_at<? LIMIT 64)',((utc_now()-timedelta(hours=48)).isoformat(),)).rowcount
                    for _,key,work in plans[:64]:
                        if key in protected or work in self._run_work.values(): continue
                        db.execute('DELETE FROM collector_plan WHERE plan_id=? AND NOT EXISTS(SELECT 1 FROM collector_work WHERE plan_id=?) AND NOT EXISTS(SELECT 1 FROM capture_inbox WHERE plan_id=?) AND NOT EXISTS(SELECT 1 FROM collector_hour WHERE plan_id=?)',(key,key,key,key))
                    if count>=64: self._gc_at=time.monotonic()+30
                finally:
                    db.set_progress_handler(None,0)
                    db.execute('PRAGMA busy_timeout=1000')
        except sqlite3.OperationalError:
            self._gc_at=time.monotonic()+30
        finally:
            self._writer.release()

    def recover_previous_owner(self):
        return 0

    def pending(self, *, limit=8, exclude=()):
        exclusion = (' AND capture_id NOT IN (' + ','.join('?' for _ in exclude) + ') ') if exclude else ''
        now = utc_now().isoformat()
        with self.connect() as db:
            sources = [
                r[0]
                for r in db.execute(
                    "SELECT source_id FROM capture_inbox WHERE not_before<=? GROUP BY source_id",
                    (now,),
                )
            ]
            cursor = getattr(self, "_pending_source", "")
            sources.sort(key=lambda s: (s <= cursor, s))
            rows = []
            for source in sources:
                row = db.execute(
                    "SELECT * FROM capture_inbox WHERE source_id=? AND not_before<=? "
                    + exclusion + "ORDER BY not_before,observed_at LIMIT 1",
                    (source, now, *exclude),
                ).fetchone()
                if row:
                    rows.append(dict(row))
                    self._pending_source = source
                if len(rows) >= limit:
                    break
            return rows

    def acknowledge(self, capture_id):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM capture_inbox WHERE capture_id=?", (capture_id,))

    def retry(self, capture_id, exc):
        with self.connect(write=True) as db:
            db.execute(
                "UPDATE capture_inbox SET not_before=?,last_error=? WHERE capture_id=?",
                ((utc_now() + timedelta(seconds=2)).isoformat(), type(exc).__name__, capture_id),
            )

    def normalize_unknown(self, source_id, messages, observed):
        # This exact identity fact is independent of input-cache retention.
        from .store import LegacyAcquisitionStore

        return LegacyAcquisitionStore.normalize_unknown.__wrapped__(
            self, source_id, messages, observed
        )

    def health(self, *, now=None):
        instant = now or utc_now()
        stalled, unknown, required = [], [], 0
        for (bid, unit), row in self.states().items():
            if row["required"] != 1:
                continue
            required += 1
            state = row["state"]
            started = state.get("target_due_at")
            captured = state.get("last_capture_at")
            detail = dict(source_id=row["source_id"], binding_id=bid, unit=unit)
            if not captured:
                unknown.append(detail)
            basis = captured or started
            if basis and (instant - datetime.fromisoformat(basis)).total_seconds() > max(
                90, 3 * state.get("schedule_interval_seconds", 30)
            ):
                stalled.append(
                    detail | {"last_fresh": captured, "error": state.get("last_error_code")}
                )
        return dict(
            status="degraded" if stalled else "ok",
            required_units=required,
            unproven_units=len(unknown),
            stalled_units=stalled,
            basis="VALIDATED_TRANSPORT_LIST_PROGRESS",
        )
