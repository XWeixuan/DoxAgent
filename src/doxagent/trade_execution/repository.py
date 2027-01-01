"""Local execution ledger. Successful intake and every fill are durable before ACK."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from decimal import Decimal
from contextlib import contextmanager, nullcontext
from typing import Any

from doxagent.persistent_runtime_v2.journal import RuntimeJournal, digest, encode

from . import groups
from .capital import CapitalLedger
from .schema import ExecutionProfile, historical_profile, legacy_entry_profile
from .strategy import decimal

TERMINAL_ORDERS = {"Filled", "Cancelled", "ApiCancelled", "Inactive", "Rejected"}


class ActionChanged(Exception):
    """Abort an action transaction before the external call."""


class ExecutionRepository:
    def __init__(self, journal: RuntimeJournal, *, initialize=True) -> None:
        self.journal = journal
        self.sampling_ready = None
        self._ready = {}
        self.event_heads = {}
        self.appending = set()
        self.pending_fills = {}
        self.fill_wake = False
        self.spill = None
        self.wallets = {}
        self.verified_positions = {}
        self.charges = {}
        self.changed_legs = {}
        self.fast_loop = None
        from .sessions import Sessions

        self.sessions = Sessions(journal)
        if not initialize:
            return
        with journal.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS te_meta (key TEXT PRIMARY KEY,value TEXT)")
            version = db.execute("SELECT value FROM te_meta WHERE key='version'").fetchone()
            if version and version[0] not in {"1", "2"}:
                raise ValueError("unsupported Trade Executor database version")
            db.execute("INSERT OR IGNORE INTO te_meta VALUES('version','2')")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS te_profiles (
                    revision TEXT PRIMARY KEY, profile_id TEXT, account TEXT, environment TEXT,
                    payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS te_executions (
                    id TEXT PRIMARY KEY, account TEXT, ticker TEXT, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS te_jobs (
                    id TEXT PRIMARY KEY, execution_id TEXT, account TEXT, ticker TEXT, leg TEXT,
                    state TEXT, due_at TEXT, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS te_executions_scope ON te_executions(account,ticker);
                CREATE INDEX IF NOT EXISTS te_jobs_execution ON te_jobs(execution_id);
                CREATE INDEX IF NOT EXISTS te_jobs_due ON te_jobs(state,due_at);
                CREATE INDEX IF NOT EXISTS te_jobs_scope ON te_jobs(account,ticker,state);
                CREATE TABLE IF NOT EXISTS te_attempts (
                    id TEXT PRIMARY KEY, job_id TEXT, account TEXT, order_ref TEXT UNIQUE,
                    order_id INTEGER, client_id INTEGER, state TEXT, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS te_attempts_job ON te_attempts(job_id);
                CREATE INDEX IF NOT EXISTS te_attempts_order
                    ON te_attempts(account,client_id,order_id);
                CREATE TABLE IF NOT EXISTS te_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, kind TEXT,
                    payload TEXT, created_at TEXT);
                CREATE TABLE IF NOT EXISTS te_fills (
                    account TEXT, exec_id TEXT, family TEXT, correction INTEGER,
                    attempt_id TEXT, con_id INTEGER, payload TEXT,
                    PRIMARY KEY(account,exec_id));
                CREATE INDEX IF NOT EXISTS te_fills_scope ON te_fills(account,con_id);
                CREATE TABLE IF NOT EXISTS te_lots (
                    id TEXT PRIMARY KEY, account TEXT, con_id INTEGER, payload TEXT);
                CREATE TABLE IF NOT EXISTS te_allocations (
                    account TEXT, con_id INTEGER, fill_id TEXT, lot_id TEXT, qty TEXT, kind TEXT);
                CREATE TABLE IF NOT EXISTS te_lot_adjustments (
                    id TEXT PRIMARY KEY, account TEXT, con_id INTEGER, payload TEXT);
                CREATE TABLE IF NOT EXISTS te_sync_state (
                    account TEXT PRIMARY KEY, payload TEXT);
                CREATE TABLE IF NOT EXISTS te_acceptance_runs (
                    id TEXT PRIMARY KEY, state TEXT, due_at TEXT, payload TEXT);
                CREATE TABLE IF NOT EXISTS te_account_cycles (
                    account TEXT NOT NULL, environment TEXT NOT NULL, cycle_id TEXT NOT NULL,
                    status TEXT NOT NULL, equity TEXT NOT NULL, captured_at TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY(account,environment,cycle_id));
                CREATE UNIQUE INDEX IF NOT EXISTS te_account_cycles_active
                    ON te_account_cycles(account,environment) WHERE status='ACTIVE';
            """)
            if version and version[0] == "1":
                db.execute("UPDATE te_meta SET value='2' WHERE key='version'")
            from .exit_guard import initialize as initialize_exit_guard

            initialize_exit_guard(db)
            db.execute("CREATE INDEX IF NOT EXISTS te_attempts_contract ON te_attempts(account,json_extract(payload,'$.contract.con_id'))")
            from doxagent.exit_strategy.repository import initialize

            initialize(db)
            from .capital import initialize as initialize_capital

            initialize_capital(db)
            if not db.in_transaction:  # executescript ends the outer transaction
                db.execute("BEGIN IMMEDIATE")
            self._migrate_targets(db)
            # Maintenance and exit checks scale with active responsibility,
            # including upgrades of databases that already have targets_schema.
            for sql in (
                "te_unfinished_jobs ON te_jobs(account,execution_id) WHERE state NOT IN ('DONE','FAILED')",
                "te_unsettled ON te_attempts(account,job_id) WHERE state NOT IN ('SETTLED','NOT_SENT')",
                "te_prepared ON te_attempts(job_id) WHERE state='PREPARED'",
                "te_adjusted_leg ON te_lot_adjustments(account,json_extract(payload,'$.lot_id'))",
                "te_nonzero_lots ON te_lots(account) WHERE CAST(json_extract(payload,'$.remaining_qty') AS REAL)>0",
            ):
                db.execute("CREATE INDEX IF NOT EXISTS " + sql)

    @staticmethod
    def _migrate_targets(db):
        if db.execute("SELECT 1 FROM te_meta WHERE key='targets_schema'").fetchone():
            return
        for table, cols in (
            ("fills", "attempt_id"),
            ("fills", "account,family,correction"),
            ("allocations", "lot_id,fill_id"),
            ("lots", "account,con_id"),
            ("lot_adjustments", "account,con_id"),
            ("events", "account,id"),
        ):
            db.execute(
                f"CREATE INDEX IF NOT EXISTS te_{table}_{cols.split(',')[-1]} ON te_{table}({cols})"
            )
        db.execute(
            "CREATE INDEX IF NOT EXISTS te_live_orders ON te_attempts(account,"
            "json_extract(payload,'$.contract.con_id')) WHERE state NOT IN ('PREPARED','SETTLED','NOT_SENT')"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS te_recent ON te_executions(account,"
            "COALESCE(json_extract(payload,'$.intent.released_at'),json_extract(payload,'$.created_at')) DESC)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS te_active_groups(account TEXT,ticker TEXT,execution_id TEXT,"
            "PRIMARY KEY(account,ticker,execution_id)) WITHOUT ROWID"
        )
        # The same truth predicate is used for migration and for repairing a CLOSED
        # group revived by a late fill, manual action, or unknown order.
        from .groups import ACTIVE

        projection = "SELECT e.account,e.ticker,e.id FROM te_executions e WHERE "
        for table, owner, columns in (
            ("executions", "NEW.id", "payload"),
            ("jobs", "NEW.execution_id", "state"),
            ("attempts", "(SELECT execution_id FROM te_jobs WHERE id=NEW.job_id)", "state"),
            ("lots", "COALESCE(json_extract(NEW.payload,'$.group_id'),NEW.id)", "payload"),
        ):
            for action in ("INSERT", f"UPDATE OF {columns}"):
                when = ""
                if action != "INSERT":
                    when = (
                        " WHEN json_extract(NEW.payload,'$.group_state') IS NOT json_extract(OLD.payload,'$.group_state')"
                        if table == "executions"
                        else " WHEN NEW.state!=OLD.state"
                        if columns == "state"
                        else ""
                    )
                if table != "executions":
                    # Non-CLOSED owners are indexed unconditionally. Only a
                    # CLOSED owner can change membership on a child mutation.
                    when += (
                        (" AND " if when else " WHEN ")
                        + f"""EXISTS(SELECT 1 FROM te_executions e WHERE e.id={owner}
                        AND COALESCE(json_extract(e.payload,'$.group_state'),'CLOSED')='CLOSED')"""
                    )
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS target_{table}_{action.split()[0]}
                    AFTER {action} ON te_{table}{when} BEGIN
                    INSERT OR IGNORE INTO te_active_groups {projection} e.id={owner} AND {ACTIVE}
                    ON CONFLICT DO NOTHING;
                    DELETE FROM te_active_groups WHERE account=NEW.account AND execution_id={owner}
                    AND NOT EXISTS(SELECT 1 FROM te_executions e WHERE e.id={owner} AND {ACTIVE});
                    END""")
        db.execute("CREATE INDEX IF NOT EXISTS te_active_by_id ON te_active_groups(execution_id)")
        db.execute("INSERT OR IGNORE INTO te_active_groups " + projection + ACTIVE)
        for table, action, account in (
            ("capital_events", "INSERT", "NEW.account"),
            ("lot_adjustments", "INSERT", "NEW.account"),
            ("lot_adjustments", "UPDATE", "NEW.account"),
            ("fills", "INSERT", "NEW.account"),
            ("account_cycles", "INSERT", "NEW.account"),
            ("account_cycles", "UPDATE", "NEW.account"),
        ):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS risk_{table}_{action}
                AFTER {action} ON te_{table} BEGIN
                INSERT INTO te_meta VALUES('risk_rev/'||{account},'1')
                ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1;
                END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS risk_close AFTER UPDATE OF payload ON te_executions
            WHEN (json_extract(OLD.payload,'$.group_state')='CLOSED') IS NOT
                 (json_extract(NEW.payload,'$.group_state')='CLOSED')
            BEGIN
              INSERT INTO te_meta VALUES('risk_rev/'||NEW.account,'1')
              ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1;
            END""")
        db.execute("INSERT INTO te_meta VALUES('targets_schema','1'),('active_index','1')")

    def select_version(
        self,
        revision,
        version,
        reason,
        *,
        modify=None,
        fast_settle=None,
        bid_ask_streams=None,
        observation_gap=None,
    ):
        from .capital import get, put

        p = self.profile(revision)
        account = p.expected_account_id
        import math

        # Resolve once at selection. Frozen options (including explicit empty ones)
        # are never upgraded by a later writer or by a service restart.
        routes = ("SMART/RTH", "SMART/EXTENDED") if version == 2 else ()
        if modify is None:
            modify = routes
        if fast_settle is None:
            fast_settle = routes
        if bid_ask_streams is None:
            bid_ask_streams = 2 if version == 2 else 0
        if observation_gap is None and version == 2:
            observation_gap = {"SMART/EXTENDED": 2.0}
        gaps = {key: float(value) for key, value in (observation_gap or {}).items()}
        if (
            type(version) is not int
            or version not in (1, 2)
            or not reason.strip()
            or bid_ask_streams < 0
            or any(n <= 0 or not math.isfinite(n) for n in gaps.values())
        ):
            raise ValueError("INVALID_EXECUTION_SELECTION")
        with self.transaction() as db:
            if (
                version == 2
                and p.account_type == "CASH"
                and not get(db, "execution_account_limits", account, {}).get("main_limit_usd")
            ):
                raise ValueError("CASH_MAIN_LIMIT_REQUIRED")
            key = p.environment + "/" + account
            value = dict(
                version=version,
                reason=reason,
                at=self.journal.clock().isoformat(),
                options=dict(
                    modify=list(modify),
                    fast_settle=list(fast_settle),
                    bid_ask_streams=bid_ask_streams,
                    observation_gap=gaps,
                ),
            )
            put(db, "execution_version", key, value)
            return value

    @staticmethod
    def risk_revision(db, account):
        row = db.execute(
            "SELECT value FROM te_meta WHERE key=?", ("risk_rev/" + account,)
        ).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def touch(db, account):
        db.execute(
            "INSERT INTO te_meta VALUES(?,'1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1",
            ("risk_rev/" + account,),
        )

    def transaction(self, *, write=True, timeout=0.2, operation="transaction"):
        if self.fast_loop is not None:
            import threading

            if threading.get_ident() == self.fast_loop:
                timeout = 0
        # A contended Runtime writer must defer, not block the shared loop for 30s.
        txn = self.journal.transaction(write=write, timeout=timeout, hot=True, operation=operation)
        return self._notify_after_commit(txn) if write and self.sampling_ready else txn

    @contextmanager
    def _notify_after_commit(self, txn):
        # finish may run inside the fill watermark transaction. Never notify on rollback.
        with txn as db:
            try:
                yield db
            finally:
                ready = self._ready.pop(id(db), ())
        if ready and self.sampling_ready:
            for snapshot in ready:
                try:
                    self.sampling_ready(snapshot)
                except Exception:
                    # A committed fill must never be retried because notification failed.
                    logging.getLogger(__name__).exception("HOLD_NOTIFY_FAILED")

    def import_profile(self, profile: ExecutionProfile) -> str:
        payload = profile.model_dump(mode="json")
        revision = "ep_" + digest(payload)[:24]
        with self.transaction() as db:
            if (
                profile.quote_profile_revision
                and not db.execute(
                    "SELECT 1 FROM te_profiles WHERE revision=?", (profile.quote_profile_revision,)
                ).fetchone()
            ):
                raise ValueError("unknown quote profile revision")
            conflict = db.execute(
                "SELECT 1 FROM te_profiles WHERE account=? AND environment!=?",
                (profile.expected_account_id, profile.environment),
            ).fetchone()
            if conflict:
                raise ValueError("ACCOUNT_ENVIRONMENT_CONFLICT")
            for row in db.execute(
                "SELECT payload FROM te_profiles WHERE account=?", (profile.expected_account_id,)
            ):
                prior = json.loads(row[0])
                if prior["client_id"] != profile.client_id:
                    raise ValueError("ACCOUNT_CLIENT_ID_IS_IMMUTABLE")
            db.execute(
                "INSERT OR IGNORE INTO te_profiles VALUES(?,?,?,?,?)",
                (
                    revision,
                    profile.profile_id,
                    profile.expected_account_id,
                    profile.environment,
                    encode(payload),
                ),
            )
            from .capital import put

            put(db, "execution_account_profiles", profile.environment, revision)
        return revision

    def profile(self, revision: str) -> ExecutionProfile:
        with self.transaction(write=False) as db:
            row = db.execute(
                "SELECT payload FROM te_profiles WHERE revision=?", (revision,)
            ).fetchone()
        if row is None:
            raise ValueError("unknown execution profile revision")
        return historical_profile(json.loads(row[0]))

    def profile_payload(self, revision: str) -> dict[str, Any]:
        with self.transaction(write=False) as db:
            row = db.execute(
                "SELECT payload FROM te_profiles WHERE revision=?", (revision,)
            ).fetchone()
        if row is None:
            raise ValueError("unknown execution profile revision")
        return json.loads(row[0])

    def activate(self, revision: str, reason: str) -> None:
        self.profile(revision)
        if not reason.strip():
            raise ValueError("reason required")
        # Same runtime_values table and transaction boundary used by TradeOutputService.record.
        self.journal.set(
            "trade_execution",
            "active",
            {
                "revision": revision,
                "profile": self.profile_payload(revision),
                "reason": reason,
                "activated_at": self.journal.clock().isoformat(),
            },
        )

    def prepare_admission(self, intent: dict[str, Any]):
        if intent.get("strategy_id") == "NWD" or str(intent.get("case_id", "")).startswith("nwd:"):
            raise ValueError("NWD_INTENTS_ONLY")
        if intent.get("trade", {}).get("decision") not in {"LONG", "SHORT"}:
            raise ValueError("invalid trade direction")
        if datetime.fromisoformat(intent["expires_at"]).tzinfo is None:
            raise ValueError("execution expiry must include timezone")
        pin = intent.get("execution_pin")
        if not pin or intent["status"] not in {"READY", "UNKNOWN", "EXECUTION_ACCEPTED"}:
            raise ValueError("intent not eligible for broker execution")
        payload = self.profile_payload(pin["revision"])
        profile = historical_profile(payload)
        if payload != pin["profile"]:
            raise ValueError("profile pin mismatch")
        configured_environment = intent.get("trading_config", {}).get(
            "environment", profile.environment
        )
        if configured_environment != profile.environment:
            raise ValueError("ACCOUNT_ENVIRONMENT_MISMATCH")
        if legacy_entry_profile(pin["profile"]):
            raise ValueError("LEGACY_ENTRY_REMOVED")
        identity = intent["intent_id"]
        account = profile.expected_account_id
        value = {
            "id": identity,
            "execution_version": intent.get("execution_version", 1),
            "intent": intent,
            "profile_revision": pin["revision"],
            "account": account,
            "ticker": intent["ticker"],
            "account_type": profile.account_type,
            "entry_result": None,
            "created_at": self.journal.clock().isoformat(),
        }
        origin = datetime.fromisoformat(intent.get("released_at") or value["created_at"])
        if origin.tzinfo is None:
            raise ValueError("execution release must include timezone")
        value["signal_cycle"] = self.sessions.signal_cycle(
            origin, profile.strategy.exit_offset_minutes
        )
        value["exit_policy_revision"] = None
        policy = None
        selection = intent.get('trading_config', {}).get('exit_strategy')
        enabled = (selection != 'NONE' if selection is not None else
                   intent.get('trading_config', {}).get('trailing_profit_enabled'))
        if enabled:
            from doxagent.exit_strategy.schema import ExitPolicy, DynamicExitPolicy

            if selection in {"TBUFFERATR_V1", "TBUFFERATR_V2", "HOLD_FREEZE2"}:
                model = DynamicExitPolicy(policy_id=selection.lower())
                if selection == "HOLD_FREEZE2":
                    if value["execution_version"] != 2:
                        raise ValueError("HOLD_REQUIRES_CURRENT_EXECUTION")
                    value["hold_freeze2"] = True
            elif selection in {None, "LEGACY_TRAILING"}:
                model = ExitPolicy()
            else:
                raise ValueError("UNKNOWN_EXIT_STRATEGY")
            policy = model.model_dump(mode="json")
        return profile, value, policy

    def admit(self, intent, *, db=None, prepared=None, banned=None, accepted_row=None):
        profile, initial, policy = prepared or self.prepare_admission(intent)
        value = dict(initial, intent=intent)
        identity, account = intent["intent_id"], profile.expected_account_id
        pin = intent["execution_pin"]
        with self.transaction() if db is None else nullcontext(db) as db:
            if accepted_row is None:
                accepted_row = db.execute("SELECT payload FROM te_executions WHERE id=?", (identity,)).fetchone()
            old = accepted_row and accepted_row[0]
            if old:
                previous = json.loads(old)
                if (
                    previous["account"] != account
                    or previous["profile_revision"] != pin["revision"]
                    or previous["ticker"] != intent["ticker"]
                    or previous["intent"]["trade"]["decision"] != intent["trade"]["decision"]
                ):
                    raise ValueError("immutable execution identity conflict")
                return self.receipt(previous)
            version = value["execution_version"]
            if type(version) is not int or version not in (1, 2):
                raise ValueError("UNSUPPORTED_EXECUTION_VERSION")
            from .configuration import banned_in

            if banned is None:
                banned = banned_in(db, intent["ticker"], self.journal.clock(),
                                   trade_day=intent.get('market_trade_date'))
            if not old and banned:
                return dict(intent_id=identity, status="BANNED_TRADE_DAY", **banned)

            blockers = groups.active_executions(db, account, ticker=intent["ticker"], limit=2)
            blocker = blockers[0] if blockers else None
            from .opposite_exit import disposition

            if disposition(self, db, value, blockers, self.journal.clock()):
                db.execute(
                    "INSERT INTO te_executions VALUES(?,?,?,?)",
                    (identity, account, intent["ticker"], encode(value)),
                )
                return self.receipt(value)

            try:
                groups.initialize_execution(value, profile)
            except ValueError as exc:
                if str(exc) not in {
                    "CASH_SHORT_SUBSTITUTE_DISABLED", "CASH_SHORT_SUBSTITUTE_MISSING"
                }:
                    raise
                value.update(
                    ownership_version=2, group_state="CLOSED", legs=[],
                    entry_result="DIRECTION_DISABLED", entry_reason=str(exc),
                )

            from doxagent.exit_strategy.repository import policy_pin

            if policy is not None:
                selection = value.get('trading_config', {}).get('exit_strategy')
                revision = "xp_" + digest(policy)[:24]
                db.execute("INSERT OR IGNORE INTO ts_policies VALUES(?,?)", (revision, encode(policy)))
                value["exit_policy_revision"] = revision if selection is not None else (
                    policy_pin(db, account, profile.environment, intent["ticker"]) or revision
                )
            if not old:
                value["single_ticker_group"] = True
                if blocker and value.get("legs"):
                    value.update(
                        group_state="CLOSED", entry_result="FAILED",
                        entry_reason="TICKER_ACTIVE_GROUP", blocked_by_group=blocker["id"],
                    )
                if version == 2:
                    from .capital import get
                    from .target_entry import window

                    limits = get(db, "execution_account_limits", account, {})
                    limit = limits.get("main_limit_usd") or (
                        limits.get("margin_main_limit_usd", "1500")
                        if profile.account_type == "MARGIN"
                        else None
                    )
                    if not limit or decimal(limit) <= 0:
                        raise ValueError("INVALID_MAIN_LIMIT")
                    value.update(
                        allocation_policy_version=4,
                        main_limit_usd=str(limit),
                        hedge_hard_cap_usd=str(decimal(limit) * Decimal("1.5")),
                        risk_policy=dict(mode=profile.account_type, U=str(limit), revision=4),
                    )
                    if (
                        not blocker
                        and value.get("legs")
                        and self.journal.clock() >= window(intent)[1]
                    ):
                        value.update(
                            group_state="CLOSED",
                            entry_result="FAILED",
                            entry_reason="ENTRY_WINDOW_ENDED",
                        )
                        blocker = value
                    if blocker or not value.get("legs"):
                        value.update(
                            main_finished_at=self.journal.clock().isoformat(),
                            finish_reason=value["entry_reason"],
                        )
                else:
                    value["budget_ticker_limit"] = CapitalLedger.ticker_limit(db, value)
                if version == 1 and profile.account_type == "MARGIN":
                    from .capital import get
                    limits = get(db, "execution_account_limits", account, {})
                    limit = limits.get("margin_main_limit_usd", "1500")
                    if intent["trade"]["decision"] == "SHORT":
                        threshold = decimal(limits.get("short_margin_threshold_usd", "2000"))
                        cap = decimal(limits.get("short_margin_cap_usd", "700"))
                        if min(threshold, cap) <= 0:
                            raise ValueError("INVALID_SHORT_MARGIN_LIMIT")
                        value.update(short_margin_threshold_usd=str(threshold),
                                     short_margin_cap_usd=str(cap))
                    if decimal(limit) <= 0:
                        raise ValueError("INVALID_MAIN_LIMIT")
                    value.update(
                        allocation_policy_version=3, main_limit_usd=str(decimal(limit)),
                        hedge_hard_cap_usd=str(decimal(limit) * Decimal("1.5")),
                    )
                db.execute(
                    "INSERT INTO te_executions VALUES(?,?,?,?)", (identity, account, intent["ticker"], encode(value))
                )
                for leg in value.get("legs", []):
                    self._put_job(
                        db,
                        {
                            "id": leg["id"] + ":entry",
                            "execution_version": version,
                            "execution_id": identity,
                            "leg_id": leg["id"],
                            "role": leg["role"],
                            "traded_ticker": leg["traded_ticker"],
                            "side": leg["side"],
                            "account": account,
                            "ticker": intent["ticker"],
                            "leg": "ENTRY",
                            "state": (
                                "DONE"
                                if blocker
                                else "READY"
                                if leg["role"] == "MAIN"
                                else "WAIT_MAIN"
                            ),
                            **(
                                {"result": "FAILED", "reason": value["entry_reason"]}
                                if blocker
                                else {}
                            ),
                            "due_at": self.journal.clock().isoformat(),
                            "generation": 0,
                            "failures": 0,
                        },
                    )
        return self.receipt(value)

    @staticmethod
    def receipt(execution):
        value = dict(intent_id=execution["id"], status="EXECUTION_ACCEPTED")
        if execution.get("intent_action"):
            value["intent_action"] = execution["intent_action"]
        return value

    @staticmethod
    def _put_job(db: Any, value: Any) -> Any:
        db.execute(
            "INSERT OR IGNORE INTO te_jobs VALUES(?,?,?,?,?,?,?,?)",
            (
                value["id"],
                value["execution_id"],
                value["account"],
                value["ticker"],
                value["leg"],
                value["state"],
                value["due_at"],
                encode(value),
            ),
        )

    def get(self, table: str, identity: str, *, db=None) -> dict[str, Any] | None:
        if table not in {"executions", "jobs", "attempts", "lots", "acceptance_runs"}:
            raise ValueError("invalid execution table")
        with self.transaction(write=False) if db is None else nullcontext(db) as db:
            row = db.execute(f"SELECT payload FROM te_{table} WHERE id=?", (identity,)).fetchone()
        return json.loads(row[0]) if row else None

    def require(self, table: str, identity: str, *, db=None) -> dict[str, Any]:
        value = self.get(table, identity, db=db)
        if value is None:
            raise ValueError(f"execution record missing: {table}/{identity}")
        return value

    def jobs(self) -> list[dict[str, Any]]:
        with self.transaction(write=False) as db:
            rows = db.execute(
                "SELECT payload FROM te_jobs WHERE state IN "
                "('READY','WAIT_SESSION','WAIT_QUOTE','ACTIVE','RECONCILE_REQUIRED') "
                "AND NOT EXISTS (SELECT 1 FROM runtime_values v WHERE v.namespace='execution_exit_locks' AND v.key=te_jobs.id) "
                "AND due_at<=? ORDER BY CASE WHEN state IN ('ACTIVE','RECONCILE_REQUIRED') "
                "THEN 0 ELSE 1 END,CASE leg WHEN 'EXIT' THEN 0 ELSE 1 END,due_at,id",
                (self.journal.clock().isoformat(),),
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def update_job(self, job: dict[str, Any], *, delay: float = 0, db=None, **updates: Any) -> Any:
        job = {
            **job,
            **updates,
            "due_at": (self.journal.clock() + timedelta(seconds=delay)).isoformat(),
        }
        with self.transaction(operation="job.update") if db is None else nullcontext(db) as db:
            from .exit_guard import locked
            if job['leg'] == 'EXIT' and locked(db, job['id']) and job['state'] != 'DONE':
                job['state'] = 'FAILED'
            db.execute(
                "UPDATE te_jobs SET state=?,due_at=?,payload=? WHERE id=?",
                (job["state"], job["due_at"], encode(job), job["id"]),
            )
        return job

    def attempts(self, job_id: str) -> list[dict[str, Any]]:
        with self.transaction(write=False) as db:
            rows = db.execute(
                "SELECT payload FROM te_attempts WHERE job_id=? ORDER BY id", (job_id,)
            )
            return [json.loads(row[0]) for row in rows]

    def wait_session(self, job):
        now = self.journal.clock()
        with self.transaction() as db:
            current = json.loads(db.execute('SELECT payload FROM te_jobs WHERE id=?', (job['id'],)).fetchone()[0])
            if current['state'] in {'DONE', 'FAILED'}:
                return current
            current.update(state='WAIT_SESSION', due_at=(now + timedelta(seconds=30)).isoformat())
            from .groups import save_job
            save_job(db, current)
        return current

    def prepare_attempt(
        self, job: Any, data: dict[str, Any], broker_next_id: int, client_id: int
    ) -> dict[str, Any]:
        with self.transaction() as db:
            return self._prepare_attempt_in(db, job, data, broker_next_id, client_id)

    def _prepare_attempt_in(
        self,
        db: Any,
        job: Any,
        data: dict[str, Any],
        broker_next_id: int,
        client_id: int,
        *,
        allocated=False,
    ) -> dict[str, Any]:
        maximum = (
            0
            if allocated
            else (
                db.execute(
                    "SELECT MAX(order_id) FROM te_attempts WHERE account=? AND client_id=?",
                    (job["account"], client_id),
                ).fetchone()[0]
                or 0
            )
        )
        number = max(broker_next_id, maximum + 1)
        serial = db.execute(
            "SELECT COUNT(*) FROM te_attempts WHERE job_id=?", (job["id"],)
        ).fetchone()[0]
        identity = f"{job['id']}:{serial:08d}"
        value = {
            **data,
            "id": identity,
            "job_id": job["id"],
            "account": job["account"],
            "client_id": client_id,
            "order_id": number,
            "order_ref": "DA-" + digest(identity)[:28],
            "state": "PREPARED",
            "prepared_at": self.journal.clock().isoformat(),
        }
        if allocated:
            return value
        db.execute(
            "INSERT INTO te_attempts VALUES(?,?,?,?,?,?,?,?)",
            (
                identity,
                job["id"],
                job["account"],
                value["order_ref"],
                number,
                client_id,
                value["state"],
                encode(value),
            ),
        )
        return value

    def cycle_for_entry_read(
        self,
        account: str,
        environment: str,
        cycle_id: str,
        snapshot: dict[str, Any],
        min_ratio: Decimal,
        *,
        profile_revision: str | None = None,
    ) -> dict[str, Any] | None:
        # A cycle captures our realized capital, never personal broker equity.
        with self.transaction(write=False) as db:
            row = None if profile_revision else db.execute(
                "SELECT payload FROM te_profiles WHERE account=? AND environment=? ORDER BY "
                "rowid DESC LIMIT 1",
                (account, environment),
            ).fetchone()
            if profile_revision:
                row = db.execute(
                    "SELECT payload FROM te_profiles WHERE revision=?", (profile_revision,)
                ).fetchone()
            profile = historical_profile(json.loads(row[0]))
            ledger = CapitalLedger(self)
            wallet = ledger.book(account, db=db)
            equity = (
                wallet["equity"]
                if profile.account_type == "MARGIN"
                else ledger.equity(account, profile.account_type, db=db)
            )
            row = db.execute(
                "SELECT payload FROM te_account_cycles WHERE account=? AND environment=? AND "
                "cycle_id=? AND status='ACTIVE'",
                (account, environment, cycle_id),
            ).fetchone()
            if row:
                value = json.loads(row[0])
                # Explicit allocation changes take effect for subsequent grants.
                principal = wallet["principal"]
                if profile.account_type == "MARGIN" or "principal" not in value:
                    value["equity"] = str(equity)
                else:
                    value["equity"] = str(
                        decimal(value["equity"]) + principal - decimal(value["principal"])
                    )
                value["principal"] = str(principal)
                if value == json.loads(row[0]):
                    return value
        return None

    def cycle_for_entry(
        self,
        account: str,
        environment: str,
        cycle_id: str,
        snapshot: dict[str, Any],
        min_ratio: Decimal,
        *,
        profile_revision: str | None = None,
    ) -> dict[str, Any] | None:
        value = self.cycle_for_entry_read(account, environment, cycle_id, snapshot, min_ratio,
                                          profile_revision=profile_revision)
        if value is not None:
            return value
        with self.transaction(write=False) as db:
            basis = self.risk_revision(db, account)
            row = None if profile_revision else db.execute(
                "SELECT payload FROM te_profiles WHERE account=? AND environment=? ORDER BY "
                "rowid DESC LIMIT 1",
                (account, environment),
            ).fetchone()
            if profile_revision:
                row = db.execute(
                    "SELECT payload FROM te_profiles WHERE revision=?", (profile_revision,)
                ).fetchone()
            profile = historical_profile(json.loads(row[0]))
            ledger = CapitalLedger(self)
            wallet = ledger.book(account, db=db)
            equity = (
                wallet["equity"]
                if profile.account_type == "MARGIN"
                else ledger.equity(account, profile.account_type, db=db)
            )
        with self.transaction() as db:
            if self.risk_revision(db, account) != basis:
                return None
            row = db.execute(
                "SELECT payload FROM te_account_cycles WHERE account=? AND environment=? AND "
                "cycle_id=? AND status='ACTIVE'",
                (account, environment, cycle_id),
            ).fetchone()
            if row:
                value = json.loads(row[0])
                # Explicit allocation changes take effect for subsequent grants.
                principal = wallet["principal"]
                if profile.account_type == "MARGIN" or "principal" not in value:
                    value["equity"] = str(equity)
                else:
                    value["equity"] = str(
                        decimal(value["equity"]) + principal - decimal(value["principal"])
                    )
                value["principal"] = str(principal)
                if value == json.loads(row[0]):
                    return value
                db.execute(
                    "UPDATE te_account_cycles SET equity=?,payload=? WHERE account=? AND "
                    "environment=? AND cycle_id=?",
                    (value["equity"], encode(value), account, environment, cycle_id),
                )
                return value
            if profile.account_type == "MARGIN":
                if (
                    CapitalLedger.groups(db, account)
                    or db.execute(
                        "SELECT 1 FROM te_attempts WHERE account=? AND state NOT IN "
                        "('SETTLED','NOT_SENT') LIMIT 1",
                        (account,),
                    ).fetchone()
                ):
                    return None
            db.execute(
                "UPDATE te_account_cycles SET status='CLOSED' WHERE account=? AND environment=?"
                " AND status='ACTIVE'",
                (account, environment),
            )
            value = dict(
                account=account,
                environment=environment,
                cycle_id=cycle_id,
                equity=str(equity),
                principal=str(wallet["principal"]),
                min_entry_notional_ratio=str(min_ratio),
                captured_at=self.journal.clock().isoformat(),
                broker_snapshot_at=snapshot["at"],
                status="ACTIVE",
            )
            db.execute(
                "INSERT OR REPLACE INTO te_account_cycles VALUES(?,?,?,?,?,?,?)",
                (
                    account,
                    environment,
                    cycle_id,
                    "ACTIVE",
                    str(equity),
                    value["captured_at"],
                    encode(value),
                ),
            )
            return value

    def reserve_attempt(self, job, data, cycle, broker_next_id, client_id, snapshot_at, *, allocate_preview=False):
        from .planning import hedge_quantity, integer_pair, ratio_bounds

        with self.transaction() as db:
            self.touch(db, job["account"])
            current = json.loads(
                db.execute("SELECT payload FROM te_jobs WHERE id=?", (job["id"],)).fetchone()[0]
            )
            execution = json.loads(
                db.execute(
                    "SELECT payload FROM te_executions WHERE id=?", (job["execution_id"],)
                ).fetchone()[0]
            )
            profile = historical_profile(
                json.loads(
                    db.execute(
                        "SELECT payload FROM te_profiles WHERE revision=?",
                        (execution["profile_revision"],),
                    ).fetchone()[0]
                )
            )
            snap = db.execute(
                "SELECT payload FROM te_sync_state WHERE account=?", (job["account"],)
            ).fetchone()
            if not snap or json.loads(snap[0])["at"] != snapshot_at:
                return None, "BROKER_PORTFOLIO_STALE"
            if current["state"] in {"WAIT_MAIN", "DONE", "FAILED"}:
                return None, "DEPENDENCY_NOT_READY"
            from .opposite_exit import LOCKED, entry_lock

            if entry_lock(db, execution):
                return None, LOCKED
            from .configuration import active_in

            active = active_in(db, job["ticker"])
            if groups.entry_block_reason(
                execution,
                current,
                self.journal.clock(),
                active["configuration"] if active else None,
            ):
                return None, "POSITION_EXIT_REQUESTED"
            if (
                current.get("role", "MAIN") == "MAIN" or execution.get("single_ticker_group")
            ) and groups.ticker_blocker(db, execution):
                return None, "TICKER_ACTIVE_GROUP"
            sizing = decimal(data["sizing_price"])
            attempt_ids = {r[0] for r in db.execute(
                "SELECT id FROM te_attempts WHERE job_id=?", (job["id"],))}
            account_fills = self._effective_fills(db, job["account"])
            fills = [f for f in account_fills if f["attempt_id"] in attempt_ids]
            spent = sum((decimal(f["quantity"]) * decimal(f["price"]) for f in fills), Decimal(0))
            filled_qty = sum(int(decimal(f["quantity"])) for f in fills)
            policy_version = execution.get("allocation_policy_version", 1)
            role = current.get("role", "MAIN")

            def save_diagnostic(reason=None, **detail):
                quote = data.get("quote") or {}
                field = "ask" if data.get("side") == "BUY" else "bid"
                summary = dict(
                    allocation_policy_version=policy_version,
                    at=self.journal.clock().isoformat(),
                    role=role,
                    price=str(sizing),
                    reference_source="LIVE_QUOTE",
                    reference_at=quote.get(field + "_received_at", quote.get(field + "_at")),
                    reason=reason,
                    **detail,
                )
                current["planning_diagnostic"] = summary
                execution.setdefault("allocation_diagnostics", {})[role] = summary
                groups.save_job(db, current)
                db.execute(
                    "UPDATE te_executions SET payload=? WHERE id=?",
                    (encode(execution), execution["id"]),
                )

            if policy_version == 3:
                from .independent_budget import prepare
                try:
                    prepared, reason = prepare(self, db, execution, current, data, cycle, fills=account_fills, profile=profile)
                except ValueError as exc:
                    save_diagnostic(str(exc))
                    return None, str(exc)
                if prepared is None:
                    return None, reason
                preview_id = self._allocate_order_id_in(db, job["account"], client_id, broker_next_id) if allocate_preview else None
                attempt = self._prepare_attempt_in(db, current, prepared, preview_id + 1 if preview_id is not None else broker_next_id, client_id)
                if preview_id is not None:
                    attempt["_preview_id"] = preview_id
                if role == "MAIN" and execution.get("short_margin_cap_usd") and (
                    decimal(execution["plan"]["main_cap"]) > decimal(execution["short_margin_cap_usd"])
                ):
                    # Transient inputs only. Do not persist or send the context.
                    attempt["_short_context"] = (execution, filled_qty, spent)
                return attempt, None

            if not execution.get("budget_usd"):
                slot_equity = decimal(cycle["equity"]) / CapitalLedger.ticker_limit(db, execution)
                budget = CapitalLedger(self).capacity(
                    db, execution, profile, decimal(cycle["equity"]), json.loads(snap[0])
                )
                hedge = next((leg for leg in execution["legs"] if leg["role"] == "HEDGE"), None)
                # Commission allowance stays inside the slot/group grant.
                fee_reserve = max(Decimal(2 if hedge else 1), budget * Decimal(".001"))
                usable = max(Decimal(0), budget - fee_reserve)
                if (
                    profile.account_type == "MARGIN"
                    and usable
                    < slot_equity * profile.strategy.min_entry_notional_ratio
                ):
                    return None, "PORTFOLIO_CAPACITY_EXHAUSTED"
                if hedge:
                    try:
                        plan = integer_pair(
                            usable,
                            decimal(execution["trading_config"]["hedge_ratio"]),
                            sizing,
                            decimal(data["hedge_plan"]["sizing_price"]),
                            policy_version=policy_version,
                        )
                    except ValueError as exc:
                        detail = dict(getattr(exc, "diagnostic", {}))
                        detail.pop("reason", None)
                        save_diagnostic(
                            str(exc),
                            grant_budget_usd=str(budget),
                            fee_reserve_usd=str(fee_reserve),
                            hedge_reference=data.get("hedge_plan"),
                            **detail,
                        )
                        CapitalLedger(self).release_slots(db, job["account"])
                        return None, str(exc)
                else:
                    plan = dict(main_quantity=int(usable // sizing), main_cap=str(usable))
                    if policy_version < 2:
                        plan["hedge_cap"] = "0"
                if not plan["main_quantity"]:
                    CapitalLedger(self).release_slots(db, job["account"])
                    return None, "PORTFOLIO_CAPACITY_EXHAUSTED"
                effective = decimal(plan["main_quantity"]) * sizing + decimal(
                    plan.get("hedge_quantity", 0)
                ) * decimal(data.get("hedge_plan", {}).get("sizing_price", 0))
                if (
                    profile.account_type == "MARGIN"
                    and effective
                    < slot_equity * profile.strategy.min_entry_notional_ratio
                ):
                    return None, "PORTFOLIO_CAPACITY_EXHAUSTED"
                if policy_version >= 2:
                    execution.update(
                        grant_budget_usd=str(budget),
                        fee_reserve_usd=str(fee_reserve),
                        nominal_budget_usd=str(usable),
                        hedge_tolerance_pp=10,
                    )
                execution.update(
                    budget_usd=str(budget),
                    plan=plan,
                    hedge_plan=data.get("hedge_plan"),
                    group_state="OPENING",
                )
                db.execute(
                    "UPDATE te_executions SET payload=? WHERE id=?",
                    (encode(execution), execution["id"]),
                )
            plan = execution["plan"]
            if role == "MAIN":
                cap, target = decimal(plan["main_cap"]), plan["main_quantity"]
                save_diagnostic(
                    plan=plan,
                    grant_budget_usd=execution["budget_usd"],
                    fee_reserve_usd=execution.get("fee_reserve_usd"),
                    nominal_budget_usd=execution.get("nominal_budget_usd"),
                    hedge_reference=execution.get("hedge_plan"),
                )
            else:
                current["main_notional_usd"] = str(
                    groups.main_notional(self, db, job["execution_id"], job["account"])
                )
                main_notional = decimal(current["main_notional_usd"])
                cap = (
                    decimal(execution["nominal_budget_usd"]) - main_notional
                    if policy_version >= 2
                    else decimal(plan["hedge_cap"])
                )
                ratio = decimal(execution["trading_config"]["hedge_ratio"])
                lower, upper = ratio_bounds(ratio, policy_version)
                detail = dict(
                    main_notional_usd=str(main_notional),
                    hedge_spent_usd=str(spent),
                    hedge_available_usd=str(cap - spent),
                    nominal_budget_usd=execution.get("nominal_budget_usd"),
                    target_ratio=str(ratio),
                    ratio_lower=str(lower),
                    ratio_upper=str(upper),
                    actual_ratio=str(spent / main_notional) if main_notional else None,
                )
                try:
                    additional = hedge_quantity(
                        decimal(current["main_notional_usd"]),
                        cap,
                        decimal(execution["trading_config"]["hedge_ratio"]),
                        sizing,
                        spent,
                        policy_version=policy_version,
                    )
                except ValueError as exc:
                    failure = dict(getattr(exc, "diagnostic", {}))
                    failure.pop("reason", None)
                    save_diagnostic(str(exc), **{**detail, **failure})
                    return None, str(exc)
                save_diagnostic(
                    "HEDGE_TARGET_SATISFIED" if additional == 0 else None,
                    additional_quantity=additional,
                    **detail,
                )
                if additional == 0:
                    return None, "HEDGE_TARGET_SATISFIED"
                current["target_quantity"] = filled_qty + additional
                target = current["target_quantity"]
            quantity = min(target - filled_qty, int(max(Decimal(0), cap - spent) // sizing))
            if quantity < 1:
                return None, "PORTFOLIO_CAPACITY_EXHAUSTED"
            current.update(
                grant_usd=str(cap),
                reserved_open_usd=str(max(Decimal(0), cap - spent)),
                cycle_id=cycle["cycle_id"],
            )
            db.execute("UPDATE te_jobs SET payload=? WHERE id=?", (encode(current), current["id"]))
            attempt = self._prepare_attempt_in(
                db,
                current,
                {
                    **data,
                    "quantity": quantity,
                    "cycle_id": cycle["cycle_id"],
                    "main_notional_usd": current.get("main_notional_usd"),
                },
                broker_next_id,
                client_id,
            )
            return attempt, None

    def _job_open_notional(self, db: Any, job: dict[str, Any]) -> Decimal:
        fill_prices = {
            fill["exec_id"]: decimal(fill["price"])
            for fill in self._effective_fills(db, job["account"])
        }
        return sum(
            (
                decimal(quantity) * fill_prices[fill_id]
                for fill_id, quantity in db.execute(
                    "SELECT fill_id,qty FROM te_allocations WHERE lot_id=? AND kind='ENTRY'",
                    (job.get("leg_id", job["execution_id"]),),
                )
                if fill_id in fill_prices
            ),
            Decimal(0),
        )

    def _entry_position_notional(self, db: Any, job: dict[str, Any]) -> Decimal:
        row = db.execute(
            "SELECT payload FROM te_lots WHERE id=?", (job["execution_id"],)
        ).fetchone()
        if not row:
            return Decimal(0)
        lot = json.loads(row[0])
        if not lot["remaining_qty"]:
            return Decimal(0)
        entry_qty = sum(
            (
                decimal(qty)
                for (qty,) in db.execute(
                    "SELECT qty FROM te_allocations WHERE lot_id=? AND kind='ENTRY'",
                    (job.get("leg_id", job["execution_id"]),),
                )
            ),
            Decimal(0),
        )
        return (
            self._job_open_notional(db, job) * decimal(lot["remaining_qty"]) / entry_qty
            if entry_qty
            else Decimal(0)
        )

    def void_prepared_attempt(
        self, attempt: dict[str, Any], *, if_prepared: bool = False, terminal_only: bool = False, db=None
    ) -> bool:
        with self.transaction() if db is None else nullcontext(db) as db:
            row = db.execute(
                "SELECT payload FROM te_attempts WHERE id=?", (attempt["id"],)
            ).fetchone()
            current = json.loads(row[0])
            if current["state"] != "PREPARED":
                if if_prepared:
                    return False
                raise ValueError("attempt is not safe to release")
            job = json.loads(
                db.execute(
                    "SELECT payload FROM te_jobs WHERE id=?", (current["job_id"],)
                ).fetchone()[0]
            )
            if terminal_only and job["state"] not in {"DONE", "FAILED"}:
                return False
            current["state"] = "NOT_SENT"
            db.execute(
                "UPDATE te_attempts SET state='NOT_SENT',payload=? WHERE id=?",
                (encode(current), current["id"]),
            )
            job["reserved_open_usd"] = "0"
            db.execute("UPDATE te_jobs SET payload=? WHERE id=?", (encode(job), job["id"]))
            return True

    def prepared_candidates(self):
        with self.transaction(write=False) as db:
            return [
                {"id": r[0]}
                for r in db.execute(
                    "SELECT a.id FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id "
                    "WHERE a.state='PREPARED' AND j.state IN ('DONE','FAILED')"
                )
            ]

    def cleanup_prepared(self, candidates=None):
        if candidates is None:
            candidates = self.prepared_candidates()
        return sum(
            self.void_prepared_attempt(attempt, if_prepared=True, terminal_only=True)
            for attempt in candidates
        )

    def mark_submitting(
        self, attempt: dict[str, Any], *, wait_seconds: float, db=None, target_job=None
    ) -> dict | None:
        """Final atomic entry admission before the external broker call."""
        from .recovery import ENTRY_FAILURE_LIMIT

        with self.transaction() if db is None else nullcontext(db) as db:
            value = attempt if target_job else self.require("attempts", attempt["id"], db=db)
            job = target_job or self.require("jobs", value["job_id"], db=db)
            if value["state"] != "PREPARED" or job["state"] in {"DONE", "FAILED"}:
                return None
            competing = db.execute(
                "SELECT 1 FROM te_attempts WHERE account=? AND id!=? AND state NOT IN "
                "('PREPARED','SETTLED','NOT_SENT') AND "
                "json_extract(payload,'$.contract.con_id')=? LIMIT 1",
                (job["account"], value["id"], value["contract"]["con_id"]),
            ).fetchone()
            if competing:
                return None
            if job["leg"] == "EXIT":
                from .exit_safety import eligible
                if not eligible(self, db, job, value):
                    return None
            if job["leg"] == "ENTRY":
                from doxagent.exit_strategy.repository import entry_blocked

                from .recovery import entry_queue_expired

                execution = json.loads(
                    db.execute(
                        "SELECT payload FROM te_executions WHERE id=?", (job["execution_id"],)
                    ).fetchone()[0]
                )
                from .opposite_exit import entry_lock

                if entry_lock(db, execution):
                    return None
                if (
                    job.get("role", "MAIN") == "MAIN" or execution.get("single_ticker_group")
                ) and groups.ticker_blocker(db, execution):
                    return None
                if job.get("role") == "HEDGE":
                    main = db.execute(
                        "SELECT state FROM te_jobs WHERE id=?", (job["execution_id"] + ":entry",)
                    ).fetchone()
                    actual = groups.main_notional(self, db, job["execution_id"], job["account"])
                    if (
                        not main
                        or main[0] not in {"DONE", "FAILED"}
                        or not actual
                        or actual != decimal(value.get("main_notional_usd", 0))
                    ):
                        return None
                if execution.get("allocation_policy_version") == 3:
                    from .independent_budget import submit_allowed
                    if not submit_allowed(self, db, execution, job, value,
                                          profile=historical_profile(json.loads(db.execute(
                                              'SELECT payload FROM te_profiles WHERE revision=?',
                                              (execution['profile_revision'],)).fetchone()[0]))):
                        return None
                from .configuration import active_in

                active = active_in(db, job["ticker"])
                from .configuration import intent_trade_day

                if active and intent_trade_day(execution.get('intent', {}), self.journal.clock()) in active[
                    "configuration"
                ].get("banned_semantic_dates", []):
                    job.update(
                        entry_abandoned_at=self.journal.clock().isoformat(),
                        entry_abandon_reason="BANNED_TRADE_DAY",
                    )
                    groups.save_job(db, job)
                    return None
                if groups.entry_block_reason(
                    execution,
                    job,
                    self.journal.clock(),
                    active["configuration"] if active else None,
                ) or entry_queue_expired(execution, self.journal.clock()):
                    return None
                if job.get("exit_requested_at") or entry_blocked(db, job["account"], job["ticker"]):
                    return None
                recovery = db.execute(
                    "SELECT payload FROM runtime_values "
                    "WHERE namespace='execution_recovery' AND key=?",
                    (job["account"],),
                ).fetchone()
                recovery_state = json.loads(recovery[0]) if recovery else {}
                retry_at = recovery_state.get("retry_at")
                if retry_at and datetime.fromisoformat(retry_at) > self.journal.clock():
                    return None  # A new account failure raced the pre-submit checks.
                if (
                    job.get("entry_abandoned_at")
                    or (job.get('role', 'MAIN') == 'MAIN' and job.get('entry_session_end')
                        and self.journal.clock() >= datetime.fromisoformat(job['entry_session_end']))
                    or max(job.get("entry_failures", 0), job.get("failures", 0))
                    >= ENTRY_FAILURE_LIMIT
                ):
                    return None
            value.update(state="SUBMITTING", sent_at=self.journal.clock().isoformat())
            if target_job:
                return value
            job.update(
                state="ACTIVE",
                failures=0,
                due_at=(self.journal.clock() + timedelta(seconds=wait_seconds)).isoformat(),
            )
            db.execute(
                "UPDATE te_attempts SET state=?,payload=? WHERE id=?",
                (value["state"], encode(value), value["id"]),
            )
            db.execute(
                "UPDATE te_jobs SET state=?,due_at=?,payload=? WHERE id=?",
                (job["state"], job["due_at"], encode(job), job["id"]),
            )
        return value

    def update_attempt(self, attempt: dict[str, Any], **updates: Any) -> dict[str, Any]:
        operation = "cancel.persist" if "cancel_intent" in updates else "attempt.update"
        with self.transaction(operation=operation) as db:
            row = db.execute(
                "SELECT payload FROM te_attempts WHERE id=?", (attempt["id"],)
            ).fetchone()
            value = {**json.loads(row[0]), **updates}
            db.execute(
                "UPDATE te_attempts SET state=?,payload=? WHERE id=?",
                (value["state"], encode(value), value["id"]),
            )
        return value

    def event(self, account: str, kind: str, payload: dict[str, Any]) -> None:
        from doxagent.persistent_runtime_v2.journal import is_sqlite_contention
        raw = encode(payload)
        stamp = self.journal.clock().isoformat()
        material = kind in {"order", "error", "fill", "fees"}
        # A decoder may have the write lock before its committed head is
        # published. Avoid preparing a doomed outbound call in that interval.
        ticket = (account, id(payload))
        if material:
            self.appending.add(ticket)
        # Temporary references only, until the matching cursor commit. A fill
        # can trigger a withdrawal here, never an allocation or a settlement.
        fill = kind == "fill" and self.spill and payload.get("exec_id")
        if fill:
            self.pending_fills.setdefault((account, fill), payload)
        try:
            row = account, kind, raw, stamp
            if self.spill and self.spill.pending:
                self.spill.append(row)
            else:
                try:
                    with self.journal.transaction(
                        hot=True, operation="repository.event", timeout=.012 if self.spill else None
                    ) as db:
                        head = db.execute(
                            "INSERT INTO te_events(account,kind,payload,created_at) "
                            "VALUES(?,?,?,?)",
                            row,
                        ).lastrowid
                except Exception as exc:
                    if not self.spill or not is_sqlite_contention(exc):
                        raise
                    self.spill.append(row)
                else:
                    if material:
                        self.event_heads[account] = max(head, self.event_heads.get(account, 0))
        except Exception:
            if fill:
                self.pending_fills.pop((account, fill), None)
            raise
        finally:
            if material:
                self.appending.discard(ticket)
        if fill:
            self.fill_wake = True
        if wake := getattr(self, "wake_events", None):
            wake()

    def _event_in(self, db, account, kind, payload):
        db.execute(
            "INSERT INTO te_events(account,kind,payload,created_at) VALUES(?,?,?,?)",
            (account, kind, encode(payload), self.journal.clock().isoformat()),
        )

    def apply_short_margin(self, attempt, context, updates, decision, *, db=None):
        """Commit the reduced grant and order together with the existing decision."""
        owns_transaction = db is None
        original, filled, used = context
        denied = bool(decision.get("reason"))
        with self.transaction() if db is None else nullcontext(db) as db:
            row = db.execute(
                "SELECT a.payload,j.payload,e.payload FROM te_attempts a "
                "JOIN te_jobs j ON j.id=a.job_id JOIN te_executions e ON e.id=j.execution_id "
                "WHERE a.id=? AND a.state='PREPARED' AND j.state NOT IN ('DONE','FAILED')",
                (attempt["id"],),
            ).fetchone()
            if not row:
                self._event_in(db, attempt["account"], "margin_decision",
                               dict(decision, short_margin_applied=False))
                return None
            current, job, execution = map(json.loads, row)
            if (current["quantity"] != attempt["quantity"]
                    or execution["plan"]["main_cap"] != original["plan"]["main_cap"]):
                self._event_in(db, attempt["account"], "margin_decision",
                               dict(decision, short_margin_applied=False))
                return None
            if denied:
                current["state"] = "NOT_SENT"
                job["reserved_open_usd"] = "0"
                updates["plan"]["main_quantity"] = filled
                updates["plan"].pop("hedge_quantity", None)
            else:
                current["quantity"] = decision["proposed_quantity"]
            if not denied or filled:
                execution.update(updates)
                job["grant_usd"] = updates["plan"]["main_cap"]
                if not denied:
                    job["reserved_open_usd"] = str(decimal(job["grant_usd"]) - used)
                db.execute("UPDATE te_executions SET payload=? WHERE id=?",
                           (encode(execution), execution["id"]))
            groups.save_job(db, job)
            db.execute("UPDATE te_attempts SET state=?,payload=? WHERE id=?",
                       (current["state"], encode(current), current["id"]))
            self._event_in(db, current["account"], "margin_decision", decision)
        if owns_transaction and (wake := getattr(self, "wake_events", None)):
            wake()
        return current

    @staticmethod
    def _merge_order(value, event):
        status = event.get("status", "")
        old = value.get("broker_status")
        # Late Submitted must not reopen a broker terminal order.
        if old not in TERMINAL_ORDERS or status in TERMINAL_ORDERS:
            value["broker_status"] = status
        if "filled" in event and (old not in TERMINAL_ORDERS or status in TERMINAL_ORDERS):
            value["broker_filled"] = str(decimal(event["filled"]))
        value["perm_id"] = event.get("perm_id") or value.get("perm_id")
        if (status in TERMINAL_ORDERS and value.get("job_id", "").endswith(":exit")
                and event.get("source") in {"completed", "status"} and event.get("perm_id")):
            value["terminal_evidence"] = dict(
                status=status, source=event["source"], perm_id=event["perm_id"],
                filled=event.get("filled"), generation=event.get("connection_generation"))
        value["broker_seen"] = True
        if event.get("error"):
            value["broker_error"] = event["error"]
        if status == "Rejected" or (status == "Inactive" and event.get("error")):
            value["rejection"] = value.get("rejection") or {
                "status": status,
                "error": event.get("error") or value.get("broker_error"),
            }
        return value

    @staticmethod
    def owner(db, account, event):
        rows = db.execute(
            "SELECT payload FROM te_attempts WHERE account=? AND client_id=? AND order_id=? "
            "UNION ALL SELECT payload FROM te_attempts WHERE account=? AND order_ref=? LIMIT 2",
            (
                account,
                event.get("client_id", -1),
                event.get("order_id", -1),
                account,
                event.get("order_ref", ""),
            ),
        ).fetchall()
        if not rows:
            return None
        if len(rows) > 1 and rows[0][0] != rows[1][0]:
            raise ValueError("ORDER_IDENTITY_CONFLICT")
        value = json.loads(rows[0][0])
        from .order_control import compatible

        compatible(value, event)
        return value

    def apply_order(self, account, event, *, db=None, projected=None):
        if db is None:
            with self.transaction(write=False) as read:
                old = self.owner(read, account, event)
                if not old or (
                    old.get("execution_version") != 2
                    and self._merge_order(old.copy(), event) == old
                ):
                    return False
        with self.transaction() if db is None else nullcontext(db) as db:
            previous = self.owner(db, account, event)
            if not previous:
                return False
            if previous.get("execution_version") == 2:
                pending = previous.get("pending")
                from .order_control import reduce_order

                value = reduce_order(previous.copy(), event)
                if pending and not value.get("pending") and not value.get("cancel_intent"):
                    change = (
                        pending.get("rollback")
                        if value.get("refused") == pending
                        else pending.get("accepted")
                    )
                    if change:
                        job = self.require("jobs", value["job_id"], db=db)
                        group = self.require("executions", job["execution_id"], db=db)
                        group["commitments"][job["role"]] = change["amounts"]
                        if group["account_type"] == "MARGIN":
                            value["approved_pressure"] = change["amounts"]
                        if job["role"] == "MAIN":
                            group.update(
                                main_exposure=change["nominal"], budget_usd=change["budget"]
                            )
                        db.execute(
                            "UPDATE te_executions SET payload=? WHERE id=?",
                            (encode(group), group["id"]),
                        )
                        self.touch(db, account)
            else:
                value = self._merge_order(previous.copy(), event)
            if value == previous:
                return False
            if (projected is not None and value["job_id"].endswith(":exit")
                    and not previous.get("broker_seen") and value.get("broker_seen")):
                projected["exit_group"] = self.require("jobs", value["job_id"], db=db)["execution_id"]
            if projected is not None and value.get("execution_version") == 2:
                projected["job_id"] = value["job_id"]
                if (
                    previous.get("price_cap") or value.get("price_cap") or previous.get("cap_hint")
                ):
                    projected["mask_order"] = value
                if value.get("terminal_evidence"):
                    projected["terminal_id"] = value["id"]
            if value.get("contract"):
                self.verified_positions.pop((account, value["contract"]["con_id"]), None)
            db.execute(
                "UPDATE te_attempts SET state=?,payload=? WHERE id=?",
                (value["state"], encode(value), value["id"]),
            )
            return True

    def apply_fee(self, account, value, *, refresh_unchanged=False, db=None):
        from doxagent.exit_strategy.repository import refresh_books

        key = account + ":" + value["exec_id"]
        if (
            db is None
            and not refresh_unchanged
            and self.journal.get("execution_fees", key) == value
        ):
            return False
        with self.transaction() if db is None else nullcontext(db) as db:
            changed = db.execute(
                "INSERT INTO runtime_values VALUES('execution_fees',?,?) ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload WHERE runtime_values.payload IS NOT excluded.payload",
                (key, encode(value)),
            ).rowcount
            if changed or refresh_unchanged:
                row = db.execute(
                    "SELECT f.con_id,j.execution_id FROM te_fills f JOIN te_attempts a "
                    "ON a.id=f.attempt_id JOIN te_jobs j ON j.id=a.job_id WHERE f.account=? AND f.exec_id=?",
                    (account, value["exec_id"]),
                ).fetchone()
                if row:
                    refresh_books(db, account, row[0], self.journal.clock, row[1])
                    self.touch(db, account)
                    self.changed_legs.setdefault(account, set()).update((row[1], row[1] + ":hedge"))
            return bool(changed)

    def apply_error(self, account: str, event: dict[str, Any], *, event_id: int, db=None):
        with self.transaction() if db is None else nullcontext(db) as db:
            row = db.execute(
                "SELECT payload FROM te_attempts WHERE account=? AND client_id=? AND order_id=?",
                (account, event.get("client_id"), event.get("order_id")),
            ).fetchone()
            if not row:
                return
            value = json.loads(row[0])
            # The ordered consumer may replay a batch after cursor contention.
            if event_id <= value.get("last_broker_error_id", 0):
                return
            value["last_broker_error_id"] = event_id
            value.setdefault("broker_errors", []).append(event)
            if event.get("code") == 202 and value.get("execution_version") == 2:
                # A plain 202 is routine. Only an explicit rejection boundary
                # applies to the next order of this same intent and side.
                import re

                match = re.search(
                    r"limit price at or more aggressive than ([0-9]+(?:\.[0-9]+)?)",
                    event.get("message") or "",
                    re.IGNORECASE,
                )
                if match and decimal(match[1]) > 0:
                    job = self.require("jobs", value["job_id"], db=db)
                    if job["state"] not in {"DONE", "FAILED"}:
                        job.setdefault("entry", {})["rejected_edge"] = match[1]
                        groups.save_job(db, job)
            if event.get("code") == 2161 and value.get("execution_version") == 2:
                # The warning is an *initial* bound, never an acknowledgement.
                # Only mask its possible price until actual status evidence.
                import re

                match = re.search(
                    r"Limit Order\s+to\s+(\d+(?:\.\d+)?)\s+or\b",
                    event.get("message") or "",
                    re.IGNORECASE,
                )
                if match and not value.get("price_cap") and not value.get("terminal_evidence"):
                    value["cap_hint"] = match[1]
            if (
                value.get("execution_version") == 2
                and value.get("pending")
                and event.get("code")
                in {201, 203, 321, 387, 10052, 10329, 105, 109, 110, 135, 161, 10147, 10148}
            ):
                value["pending"]["error"] = event_id
            if value.get("cancel_intent") and event.get("code") in {10147, 10148, 135, 136}:
                value["cancel_rejected"] = True
            if event.get("code") == 10329:
                value["precaution_rejection"] = event
            db.execute("UPDATE te_attempts SET payload=? WHERE id=?", (encode(value), value["id"]))
            if value.get("cap_hint"):
                return value

    def fill_head(self, db, account, exec_id):
        # One existing indexed lookup for both identity and reverse delivery.
        family, revision = self.fill_revision(exec_id)
        prior = db.execute(
            "SELECT attempt_id,correction,exec_id FROM te_fills WHERE account=? AND family=? "
            "ORDER BY correction DESC LIMIT 1", (account, family)
        ).fetchone()
        return family, revision, prior

    def apply_fill(self, fill: dict[str, Any], exit_at: str, *, db=None, head=None) -> bool:
        qty = decimal(fill["quantity"])
        if qty < 0 or qty != int(qty):
            raise ValueError("NON_INTEGER_FILL")
        with self.transaction() if db is None else nullcontext(db) as db:
            exec_id = fill["exec_id"]
            family, revision, prior = head or self.fill_head(db, fill["account"], exec_id)
            if prior and prior[2] == exec_id:
                return False
            attempt = self.owner(db, fill["account"], fill)
            if not attempt:
                return False
            if fill["con_id"] != attempt["contract"]["con_id"] or fill["side"] != attempt["side"]:
                raise ValueError("FILL_IDENTITY_MISMATCH")
            if prior and prior[0] != attempt["id"]:
                raise ValueError("CORRECTION_OWNER_CONFLICT")
            value = {**fill, "attempt_id": attempt["id"], "exit_at": exit_at}
            inserted = db.execute(
                "INSERT OR IGNORE INTO te_fills VALUES(?,?,?,?,?,?,?)",
                (
                    fill["account"],
                    exec_id,
                    family,
                    int(revision),
                    attempt["id"],
                    fill["con_id"],
                    encode(value),
                ),
            ).rowcount
            if inserted:
                if prior and revision < prior[1]:
                    return False  # Retain the old packet without undoing the current economics.
                if prior or revision > 1 or attempt.get("revision_row") or attempt["state"] == "SETTLED":
                    attempt["revision_row"] = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    attempt.pop("fill_reconciliation", None)
                attempt["broker_seen"] = True
                attempt["perm_id"] = fill.get("perm_id") or attempt.get("perm_id")
                if fill.get("cum_qty") is not None:
                    attempt["exec_cumulative"] = fill["cum_qty"]
                    if attempt.get("execution_version") != 2 and not prior:
                        attempt["broker_filled"] = fill["cum_qty"]
                db.execute(
                    "UPDATE te_attempts SET payload=? WHERE id=?", (encode(attempt), attempt["id"])
                )
                job = json.loads(
                    db.execute(
                        "SELECT payload FROM te_jobs WHERE id=?", (attempt["job_id"],)
                    ).fetchone()[0]
                )
                owner = self.require("executions", job["execution_id"], db=db)
                leg = (
                    job.get("leg_id", job["execution_id"])
                    if owner.get("ownership_version") == 2
                    else None
                )
                self._rebuild_lots(db, fill["account"], fill["con_id"], leg=leg)
                self.changed_legs.setdefault(fill["account"], set()).add(leg)
                if job["leg"] == "ENTRY" and job.get("execution_version") == 2:
                    effective = self.fills(job["id"], db=db)
                    job.setdefault("entry", {}).update(
                        effective_qty=sum(int(decimal(f["quantity"])) for f in effective),
                        entry_cost=str(
                            sum(
                                (decimal(f["quantity"]) * decimal(f["price"]) for f in effective),
                                Decimal(0),
                            )
                        ),
                    )
                    groups.save_job(db, job)
                if job["leg"] == "ENTRY" and job.get("grant_usd"):
                    used = self._job_open_notional(db, job)
                    job["reserved_open_usd"] = (
                        "0"
                        if job["state"] == "DONE"
                        else str(max(Decimal(0), decimal(job["grant_usd"]) - used))
                    )
                    db.execute("UPDATE te_jobs SET payload=? WHERE id=?", (encode(job), job["id"]))
                if (job["leg"] == "ENTRY" and job["state"] == "DONE"
                        and job.get("execution_version") == 2):
                    execution = self.require("executions", job["execution_id"], db=db)
                    groups.restate_entry(self, db, execution, job, attempt, effective)
                    db.execute("UPDATE te_executions SET payload=? WHERE id=?",
                               (encode(execution), execution["id"]))
                elif (
                    job["leg"] == "ENTRY"
                    and job["state"] == "DONE"
                    and job.get("role", "MAIN") == "MAIN"
                ):
                    fills = self.fills(job["id"], db=db)
                    execution = json.loads(
                        db.execute(
                            "SELECT payload FROM te_executions WHERE id=?", (job["execution_id"],)
                        ).fetchone()[0]
                    )
                    execution["filled_qty"] = sum(int(decimal(f["quantity"])) for f in fills)
                    execution["filled_notional"] = str(
                        sum(
                            (decimal(f["quantity"]) * decimal(f["price"]) for f in fills),
                            Decimal(0),
                        )
                    )
                    if not execution["filled_qty"]:
                        execution.update(entry_result="FAILED", entry_reason="CORRECTED_NO_FILL")
                        job.update(result="FAILED", reason="CORRECTED_NO_FILL")
                        db.execute(
                            "UPDATE te_jobs SET payload=? WHERE id=?", (encode(job), job["id"])
                        )
                    elif execution.get("ownership_version") == 2:
                        target = execution.get("plan", {}).get("main_quantity", 0)
                        result = (
                            "FILLED"
                            if target and execution["filled_qty"] >= target
                            else "PARTIAL_FILLED"
                        )
                        execution.update(
                            entry_result=result, entry_reason="EFFECTIVE_FILL_RECONCILED"
                        )
                        job.update(result=result, reason=execution["entry_reason"])
                        db.execute(
                            "UPDATE te_jobs SET payload=? WHERE id=?", (encode(job), job["id"])
                        )
                    elif job.get("cycle_id"):
                        cycle_row = db.execute(
                            "SELECT equity,payload FROM te_account_cycles "
                            "WHERE account=? AND cycle_id=?",
                            (job["account"], job["cycle_id"]),
                        ).fetchone()
                        if cycle_row:
                            minimum = decimal(cycle_row[0]) * decimal(
                                json.loads(cycle_row[1])["min_entry_notional_ratio"]
                            )
                            opened = self._entry_position_notional(db, job)
                            execution["entry_result"] = (
                                "FILLED" if opened >= minimum else "PARTIAL_FILLED"
                            )
                            execution["entry_reason"] = (
                                "LATE_FILL_RECONCILED"
                                if opened >= minimum
                                else "BELOW_MIN_AFTER_FILL"
                                if opened
                                else "OFFSET_ONLY"
                            )
                    elif execution["filled_qty"] and execution.get("entry_result") == "FAILED":
                        execution["entry_result"] = "PARTIAL_FILLED"
                        execution["entry_reason"] = "LATE_FILL_RECONCILED"
                    db.execute(
                        "UPDATE te_executions SET payload=? WHERE id=?",
                        (encode(execution), execution["id"]),
                    )
        return bool(inserted)

    @staticmethod
    def _effective_fills(db: Any, account: Any, con_id: Any = None) -> Any:
        rows = db.execute(
            "SELECT * FROM te_fills WHERE account=?"
            + (" AND con_id=?" if con_id is not None else ""),
            (account, con_id) if con_id is not None else (account,),
        ).fetchall()
        latest: dict[str, Any] = {}
        for row in rows:
            if (
                row["family"] not in latest
                or row["correction"] > latest[row["family"]]["correction"]
            ):
                latest[row["family"]] = row
        return sorted(
            (json.loads(r["payload"]) for r in latest.values()),
            key=lambda f: (f["time"], f["exec_id"]),
        )

    @staticmethod
    def fill_revision(exec_id):
        family, sep, revision = exec_id.rpartition(".")
        return (family, int(revision)) if sep and revision.isdigit() else (exec_id, 0)

    def withdrawal_fills(self, db, job, active):
        """Cancel-only snapshot. Do not project callbacks or scan either raw queue."""
        from .order_control import compatible

        fills = self.fills(job["id"], db=db)
        tentative = False
        latest = {self.fill_revision(f["exec_id"])[0]: f for f in fills}
        for (account, eid), f in tuple(self.pending_fills.items()):
            if (
                account != job["account"] or f.get("account") != account
                or f.get("con_id") != active["contract"]["con_id"]
                or f.get("side") != job["side"]
            ):
                continue
            try:
                family, revision = self.fill_revision(eid)
                old = latest.get(family)
                if old and self.fill_revision(old["exec_id"])[1] >= revision:
                    continue
                qty = decimal(f["quantity"])
                if qty < 0 or qty != int(qty) or (qty and decimal(f["price"]) <= 0):
                    continue
                if (
                    datetime.fromisoformat(f["time"]).tzinfo is None
                    or f.get("precision_s", 0) < 0
                ):
                    continue
                if (
                    f.get("client_id") == active["client_id"]
                    and f.get("order_id") == active["order_id"]
                ):
                    compatible(active, f)
                    owner = active
                else:
                    # An earlier attempt of this job can fill during replacement.
                    owner = self.owner(db, account, f)
                if owner and owner["job_id"] == job["id"]:
                    latest[family] = dict(f, attempt_id=owner["id"])
                    tentative = True
            except (KeyError, ValueError, TypeError, ArithmeticError):
                # Leave invalid or ambiguous evidence to the normal gap handler.
                continue
        return list(latest.values()), tentative

    def fills(self, job_id: str, *, db=None) -> list[dict[str, Any]]:
        with self.transaction(write=False) if db is None else nullcontext(db) as db:
            return self.leg_fills(db, (job_id,))

    @staticmethod
    def leg_fills(db, jobs):
        rows = db.execute(
            "SELECT f.family,f.correction,f.payload FROM te_attempts a CROSS JOIN te_fills f "
            "ON f.attempt_id=a.id WHERE a.job_id IN (" + ",".join("?" for _ in jobs) + ")",
            jobs,
        )
        latest = {}
        for family, revision, payload in rows:
            if family not in latest or latest[family][0] < revision:
                latest[family] = (revision, payload)
        return sorted(
            (json.loads(v[1]) for v in latest.values()), key=lambda f: (f["time"], f["exec_id"])
        )

    def _rebuild_lots(self, db, account, con_id, *, leg=None):
        lots = {}
        allocations = []
        history = (
            self.leg_fills(db, (leg + ":entry", leg + ":exit"))
            if leg
            else self._effective_fills(db, account, con_id)
        )
        history += [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM te_lot_adjustments WHERE account=? AND con_id=?"
                + (" AND json_extract(payload,'$.lot_id')=?" if leg else ""),
                (account, con_id, leg) if leg else (account, con_id),
            )
        ]
        for fill in sorted(
            history, key=lambda item: (item["time"], item.get("exec_id", item.get("id")))
        ):
            if fill.get("kind") == "OWNED_ADJUSTMENT":
                lot = lots.get(fill["lot_id"])
                if lot is None or lot["remaining_qty"] + fill["quantity_delta"] < 0:
                    raise ValueError("LOT_ADJUSTMENT_OUT_OF_RANGE")
                lot["remaining_qty"] += fill["quantity_delta"]
                allocations.append(
                    (fill["id"], lot["id"], str(fill["quantity_delta"]), "ADJUSTMENT")
                )
                continue
            attempt = json.loads(
                db.execute(
                    "SELECT payload FROM te_attempts WHERE id=?", (fill["attempt_id"],)
                ).fetchone()[0]
            )
            job = json.loads(
                db.execute(
                    "SELECT payload FROM te_jobs WHERE id=?", (attempt["job_id"],)
                ).fetchone()[0]
            )
            execution = json.loads(
                db.execute(
                    "SELECT payload FROM te_executions WHERE id=?", (job["execution_id"],)
                ).fetchone()[0]
            )
            virtual = execution.get("ownership_version") == 2
            leg_id = job.get("leg_id", job["execution_id"])
            if job.get("role") == "HEDGE":
                main_row = db.execute(
                    "SELECT payload FROM te_lots WHERE id=?", (job["execution_id"],)
                ).fetchone()
                if main_row:
                    fill = {**fill, "exit_at": json.loads(main_row[0])["scheduled_exit"]}
            quantity = int(decimal(fill["quantity"]))
            if quantity == 0:
                if job["leg"] == "ENTRY":
                    lots.setdefault(
                        leg_id,
                        dict(
                            id=leg_id,
                            account=account,
                            con_id=con_id,
                            ticker=job.get("traded_ticker", job["ticker"]),
                            origin_ticker=job["ticker"],
                            group_id=job["execution_id"],
                            role=job.get("role", "MAIN"),
                            ownership_version=2 if virtual else 1,
                            sign=1 if fill["side"] == "BUY" else -1,
                            remaining_qty=0,
                            first_fill_at=fill["time"],
                            scheduled_exit=fill["exit_at"],
                        ),
                    )
                continue
            sign = 1 if fill["side"] == "BUY" else -1
            if job["leg"] == "EXIT":
                lot = lots.get(leg_id)
                if not lot or sign == lot["sign"]:
                    raise ValueError("LOT_ALLOCATION_GAP")
                used = min(quantity, lot["remaining_qty"])
                lot["remaining_qty"] -= used
                allocations.append((fill["exec_id"], lot["id"], str(used), "EXIT"))
                if quantity > used:
                    lot["unattributed_qty"] = lot.get("unattributed_qty", 0) + quantity - used
                    from .capital import put

                    put(
                        db,
                        "execution_event_gaps",
                        "excess:" + fill["exec_id"],
                        dict(
                            account=account,
                            con_id=con_id,
                            error="EXIT_OVERFILL_AFTER_CORRECTION",
                            group=job["execution_id"], leg=leg_id,
                            attempt_id=attempt["id"], order_id=attempt["order_id"],
                            side=fill["side"], signed_quantity=sign * (quantity - used),
                            quantity=quantity - used, action="REVIEW_BROKER_POSITION",
                        ),
                    )
                continue
            for lot in sorted(lots.values(), key=lambda v: (v["first_fill_at"], v["id"])):
                if (
                    virtual
                    or lot.get("ownership_version") == 2
                    or lot["sign"] == sign
                    or quantity == 0
                ):
                    continue
                used = min(quantity, lot["remaining_qty"])
                lot["remaining_qty"] -= used
                quantity -= used
                if used:
                    allocations.append((fill["exec_id"], lot["id"], str(used), "FIFO_OFFSET"))
            if quantity:
                identity = leg_id
                lot = lots.setdefault(
                    identity,
                    {
                        "id": identity,
                        "account": account,
                        "con_id": con_id,
                        "ticker": job.get("traded_ticker", job["ticker"]),
                        "origin_ticker": job["ticker"],
                        "group_id": job["execution_id"],
                        "role": job.get("role", "MAIN"),
                        "ownership_version": 2 if virtual else 1,
                        "sign": sign,
                        "remaining_qty": 0,
                        "first_fill_at": fill["time"],
                        "scheduled_exit": fill["exit_at"],
                    },
                )
                if lot["sign"] != sign:
                    raise ValueError("LOT_DIRECTION_CONFLICT")
                lot["remaining_qty"] += quantity
                allocations.append((fill["exec_id"], identity, str(quantity), "ENTRY"))
        # Keep zero projections for corrected-away lots and close their pending schedules.
        for row in db.execute(
            "SELECT payload FROM te_lots WHERE id=?"
            if leg
            else "SELECT payload FROM te_lots WHERE account=? AND con_id=?",
            (leg,) if leg else (account, con_id),
        ):
            old = json.loads(row[0])
            lots.setdefault(old["id"], {**old, "remaining_qty": 0})
            if old.get("unattributed_qty") and not lots[old["id"]].get("unattributed_qty"):
                # Only this derived gap can be removed by a further correction.
                # Keep unrelated, historical and identity-conflict gaps intact.
                db.execute(
                    "DELETE FROM runtime_values WHERE namespace='execution_event_gaps' "
                    "AND json_extract(payload,'$.error')='EXIT_OVERFILL_AFTER_CORRECTION' "
                    "AND json_extract(payload,'$.account')=? AND json_extract(payload,'$.leg')=?",
                    (account, old["id"]),
                )
        existing = {
            tuple(r[1:]): r[0]
            for r in db.execute(
                "SELECT rowid,fill_id,lot_id,qty,kind FROM te_allocations WHERE "
                + ("lot_id=?" if leg else "account=? AND con_id=?"),
                (leg,) if leg else (account, con_id),
            )
        }
        expected = set(allocations)
        for key in existing.keys() - expected:
            db.execute("DELETE FROM te_allocations WHERE rowid=?", (existing[key],))
        for allocation in allocations:
            if allocation in existing:
                continue
            db.execute(
                "INSERT INTO te_allocations VALUES(?,?,?,?,?,?)", (account, con_id, *allocation)
            )
        for lot in lots.values():
            override = db.execute(
                "SELECT payload FROM runtime_values "
                "WHERE namespace='execution_exit_overrides' AND key=?",
                (lot["id"],),
            ).fetchone()
            if override:
                lot["scheduled_exit"] = json.loads(override[0])["due_at"]
            db.execute(
                "INSERT OR REPLACE INTO te_lots VALUES(?,?,?,?)",
                (lot["id"], account, con_id, encode(lot)),
            )
            identity = lot["id"] + ":exit"
            row = db.execute("SELECT payload FROM te_jobs WHERE id=?", (identity,)).fetchone()
            if row:
                job = json.loads(row[0])
                from .exit_guard import locked
                if locked(db, identity):
                    job["state"] = "FAILED"
                    groups.save_job(db, job)
                    continue
                # An active exit must reconcile its live order even if a correction reduced the lot.
                if job["state"] in {"ACTIVE", "RECONCILE_REQUIRED"}:
                    job["due_at"] = self.journal.clock().isoformat()
                    groups.save_job(db, job)
                else:
                    if lot["remaining_qty"] == 0:
                        job["state"] = "DONE"
                    elif job["state"] == "DONE":
                        job["state"] = "READY"
                    db.execute(
                        "UPDATE te_jobs SET state=?,payload=? WHERE id=?",
                        (job["state"], encode(job), identity),
                    )
            elif lot["remaining_qty"]:
                self._put_job(
                    db,
                    {
                        "id": identity,
                        "execution_id": lot.get("group_id", lot["id"]),
                        "leg_id": lot["id"],
                        "role": lot.get("role", "MAIN"),
                        "traded_ticker": lot["ticker"],
                        "account": account,
                        "ticker": lot.get("origin_ticker", lot["ticker"]),
                        "leg": "EXIT",
                        "state": "WAIT_MAIN" if lot.get("role") == "HEDGE" else "READY",
                        "due_at": lot["scheduled_exit"],
                        "generation": 0,
                        "failures": 0,
                    },
                )

        from doxagent.exit_strategy.repository import refresh_books

        refresh_books(db, account, con_id, self.journal.clock, identity=leg)
        for identity in {lot.get("group_id", lot["id"]) for lot in lots.values()}:
            groups.advance(self, identity, db=db)

    def adjust_lot(
        self,
        identity: str,
        *,
        adjustment_id: str,
        quantity_delta: int,
        effective_at: str,
        reason: str,
    ) -> None:
        lot = self.require("lots", identity)
        if not reason.strip() or datetime.fromisoformat(effective_at).tzinfo is None:
            raise ValueError("dated adjustment and reason required")
        if datetime.fromisoformat(effective_at) > self.journal.clock():
            raise ValueError("future position adjustments cannot be applied")
        value = {
            "id": adjustment_id,
            "lot_id": identity,
            "kind": "OWNED_ADJUSTMENT",
            "quantity_delta": quantity_delta,
            "sign": lot["sign"],
            "time": effective_at,
            "reason": reason,
        }
        with self.transaction() as db:
            busy = db.execute(
                "SELECT 1 FROM te_attempts WHERE account=? AND state NOT IN ('SETTLED','NOT_SENT')",
                (lot["account"],),
            ).fetchone()
            if busy:
                raise ValueError("reconcile active orders before position adjustment")
            old = db.execute(
                "SELECT payload FROM te_lot_adjustments WHERE id=?", (adjustment_id,)
            ).fetchone()
            if old and old[0] != encode(value):
                raise ValueError("immutable adjustment identity conflict")
            db.execute(
                "INSERT OR IGNORE INTO te_lot_adjustments VALUES(?,?,?,?)",
                (adjustment_id, lot["account"], lot["con_id"], encode(value)),
            )
            self._rebuild_lots(db, lot["account"], lot["con_id"])

    def finish(self, job, reason, *, complete=False, disabled=False, db=None, settlement_fills=None):
        if db is None and job["leg"] == "EXIT":
            with self.transaction(operation="exit.finish") as db:
                current = self.require("jobs", job["id"], db=db)
                if current.get("generation") != job.get("generation"):
                    return current
                return self.finish(current, reason, complete=complete, db=db)
        fills = settlement_fills if settlement_fills is not None else self.fills(job["id"], db=db)
        quantity = sum(int(decimal(f["quantity"])) for f in fills)
        if job["leg"] == "ENTRY":
            result = (
                "DIRECTION_DISABLED"
                if disabled
                else "FILLED"
                if quantity and complete
                else "PARTIAL_FILLED"
                if quantity
                else "FAILED"
            )
            with self.transaction() if db is None else nullcontext(db) as db:
                value = json.loads(
                    db.execute(
                        "SELECT payload FROM te_executions WHERE id=?", (job["execution_id"],)
                    ).fetchone()[0]
                )
                prefix = "" if job.get("role", "MAIN") == "MAIN" else "hedge_"
                if value.get("execution_version") == 2:
                    role = job["role"]
                    holds = value.setdefault("commitments", {})
                    if role in holds:
                        if quantity and value["account_type"] == "MARGIN":
                            holds[role].update(
                                cid=fills[0]["con_id"],
                                closed=self.journal.clock().isoformat(),
                                watermark=db.execute(
                                    "SELECT COALESCE(MAX(rowid),0) FROM te_fills"
                                ).fetchone()[0],
                            )
                        else:
                            holds.pop(role)
                    if prefix or not quantity:
                        holds.pop("HOLD", None)
                    if not prefix:
                        value["main_exposure"] = str(
                            sum(
                                (decimal(f["quantity"]) * decimal(f["price"]) for f in fills),
                                Decimal(0),
                            )
                        )
                        if value.get("budget_usd"):
                            value["budget_usd"] = str(
                                decimal(value["main_exposure"]) + decimal(value["fee_reserve_usd"])
                            )
                        value.setdefault("main_finished_at", self.journal.clock().isoformat())
                        value["finish_reason"] = reason
                    self.touch(db, job["account"])
                if prefix:
                    value["hedge_status"] = "COMPLETE" if result == "FILLED" else "HEDGE_INCOMPLETE"

                value.update(
                    {
                        prefix + "entry_result": result,
                        prefix + "entry_reason": reason,
                        prefix + "filled_qty": quantity,
                        prefix + "filled_notional": str(
                            sum(
                                (decimal(f["quantity"]) * decimal(f["price"]) for f in fills),
                                Decimal(0),
                            )
                        ),
                    }
                )
                if prefix and value.get("execution_version") == 2 and quantity:
                    groups.hedge_coverage(value)
                    result = value["hedge_entry_result"] = (
                        "FILLED" if value["hedge_status"] == "COMPLETE" else "PARTIAL_FILLED")
                # In V2 settlement the exact job and fills were just verified
                # by the same writer. Let group advancement publish once.
                fused = settlement_fills is not None and value.get("ownership_version") == 2
                if fused:
                    current = job
                else:
                    db.execute(
                        "UPDATE te_executions SET payload=? WHERE id=?", (encode(value), value["id"])
                    )
                    current = self.require("jobs", job["id"], db=db)
                current.update(state="DONE", result=result, reason=reason, reserved_open_usd="0")
                groups.save_job(db, current)
                groups.advance(self, job["execution_id"], db=db, execution=value if fused else None)
                if not prefix and value.get("execution_version") == 2 and quantity:
                    from doxagent.exit_strategy.repository import start_sampling

                    snapshot = start_sampling(db, value)
                    if snapshot and value.get("hold_freeze2") and self.sampling_ready:
                        self._ready.setdefault(id(db), []).append(snapshot)
            return current
        lot = self.get("lots", job.get("leg_id", job["execution_id"]), db=db)
        remaining = lot["remaining_qty"] if lot else 0
        result = "EXIT_FILLED" if not remaining else "EXIT_PARTIAL" if quantity else "EXIT_FAILED"
        if remaining:
            self.gap(job, result, reason, db=db)
        current = self.update_job(
            job, state="DONE" if not remaining else "FAILED", result=result, reason=reason, db=db
        )
        groups.advance(self, job["execution_id"], db=db)
        return current

    def settle_exit(self, job, attempt, reason, now):
        # A failed EXIT job and its trigger-created latch must become visible
        # in the same commit that removes the last outstanding attempt.
        with self.transaction(operation="exit.settle") as db:
            current = self.require("jobs", job["id"], db=db)
            if (current != job or self.require("attempts", attempt["id"], db=db) != attempt
                    or attempt["generation"] != job.get("generation", 0)):
                return False
            if attempt["state"] != "SETTLED":
                settled = dict(attempt, state="SETTLED", settled_at=now.isoformat())
                db.execute("UPDATE te_attempts SET state='SETTLED',payload=? WHERE id=?",
                           (encode(settled), attempt["id"]))
            if reason:
                self.finish(current, reason, db=db)
            else:
                self.update_job(current, state="READY", failures=0, db=db)
        return True

    def gap(self, job: Any, code: str, detail: str, *, db=None) -> Any:
        from .capital import put
        if db is None:
            with self.transaction(operation="execution.gap") as db:
                return self.gap(job, code, detail, db=db)
        put(
            db, "execution_gaps",
            job["id"] + ":" + code,
            {
                "job_id": job["id"],
                "ticker": job["ticker"],
                "code": code,
                "detail": detail,
                "at": self.journal.clock().isoformat(),
            },
        )

    def resume_exit(self, identity: str, reason: str) -> Any:
        raise ValueError("FAILED_EXIT_REQUIRES_VERIFIED_GROUP_REQUEST")

    def recover_failed_exits(self) -> int:
        # Terminal failures require a verified group request. Never restart trades here.
        return 0

    def commit_action(
        self, job, group, data, previous, entry, view, cycle, client_id, suggested, gen, now, *, timing=None
    ):
        from .capital import put
        from .opposite_exit import entry_lock
        from .configuration import active_in
        from .order_control import terms
        from .target_entry import window

        account = job["account"]
        with self.transaction(timeout=0, operation="action.commit") as db:
            if timing is not None:
                timing["begin"] = time.monotonic()
            j = self.require("jobs", job["id"], db=db)
            live = self.require("executions", group["id"], db=db)
            if (
                j != job
                or live.get("exit_requested_at")
                or j.get("entry_abandoned_at")
                or j.get("exit_requested_at")
                or self.risk_revision(db, account) != view.revision
                or entry_lock(db, live)
            ):
                return None
            if not db.execute(
                "SELECT 1 FROM te_account_cycles WHERE account=? AND environment=? "
                "AND cycle_id=? AND status='ACTIVE'",
                (account, cycle["environment"], cycle["cycle_id"]),
            ).fetchone():
                return None
            stamp = self.journal.clock()
            if job["role"] == "MAIN":
                cut, end = window(group["intent"])
                if stamp >= end or (stamp >= cut) != (now >= cut):
                    return None
            if db.execute(
                "SELECT 1 FROM runtime_values WHERE namespace='execution_event_gaps' AND json_extract(payload,'$.account')=? AND (json_extract(payload,'$.con_id') IS NULL OR json_extract(payload,'$.con_id')=?) LIMIT 1",
                (account, data["contract"]["con_id"]),
            ).fetchone():
                return None
            if previous:
                if self.require("attempts", previous["id"], db=db) != previous:
                    return None
                cfg = active_in(db, job["ticker"])
                from doxagent.exit_strategy.repository import entry_blocked

                if groups.entry_block_reason(
                    live, j, stamp, cfg["configuration"] if cfg else None
                ) or entry_blocked(db, account, job["ticker"]):
                    return None
                a = previous.copy()
                t = terms(dict(a, limit_price=data["limit_price"]))
            else:
                if db.execute(
                    "SELECT 1 FROM te_attempts WHERE job_id=? AND state NOT IN ('SETTLED','NOT_SENT') LIMIT 1",
                    (job["id"],),
                ).fetchone():
                    return None
                number = self._allocate_order_id_in(db, account, client_id, suggested)
                a = self._prepare_attempt_in(db, j, data, number, client_id, allocated=True)
                a = self.mark_submitting(a, wait_seconds=0, db=db, target_job=j)
                if a is None:
                    raise ActionChanged()
                t = terms(a)
                a["terms_initial"] = t
            history = a["changes"] = list(a.get("changes", ()))
            seq = max(len(history), a.get("action_seq", 0), a.get("not_called", 0)) + 1
            a["action_seq"] = seq
            a["pending"] = dict(
                kind="REPRICE" if previous else "NEW",
                terms=t,
                seq=seq,
                requested_at=stamp.isoformat(),
                requested_ts=stamp.timestamp(),
                generation=gen,
                base_fill=entry.get("effective_qty", 0),
                ambiguous=any(h[0] == t["price"] for h in history),
            )
            if previous:
                a["pending"].update(
                    accepted=data["accepted"],
                    rollback=dict(
                        amounts=live["commitments"][j["role"]],
                        nominal=live.get("main_exposure"),
                        budget=live.get("budget_usd"),
                    ),
                )
            if not previous and live["account_type"] == "MARGIN":
                a["approved_pressure"] = group["commitments"][j["role"]]
            history.append([t["price"], stamp.isoformat()])
            if previous:
                db.execute("UPDATE te_attempts SET payload=? WHERE id=?", (encode(a), a["id"]))
            else:
                db.execute(
                    "INSERT INTO te_attempts VALUES(?,?,?,?,?,?,?,?)",
                    (
                        a["id"],
                        j["id"],
                        account,
                        a["order_ref"],
                        a["order_id"],
                        client_id,
                        a["state"],
                        encode(a),
                    ),
                )
            entry["active_attempt_id"] = a["id"]
            j.update(
                state="ACTIVE",
                entry=entry,
                cycle_id=cycle["cycle_id"],
                failures=0,
                due_at=stamp.isoformat(),
            )
            groups.save_job(db, j)
            live.update(
                {
                    k: group[k]
                    for k in (
                        "plan",
                        "fee_reserve_usd",
                        "budget_usd",
                        "commitments",
                        "main_exposure",
                        "hedge_grant_usd",
                        "risk_policy",
                    )
                    if k in group
                }
            )
            db.execute("UPDATE te_executions SET payload=? WHERE id=?", (encode(live), live["id"]))
            if view.anchor:
                put(db, "execution_cash_anchors", account, view.anchor)
            if entry.get("auth") and entry["auth"] != (job.get("entry") or {}).get("auth"):
                self._event_in(
                    db, account, "margin_decision", dict(attempt_id=a["id"], auth=entry["auth"])
                )
            self.touch(db, account)
            if timing is not None:
                timing["written"] = time.monotonic()
        if timing is not None:
            timing["commit_return"] = time.monotonic()
        # Publish a delta only after COMMIT. A race or a non-ordinary update
        # invalidates the cache via risk_rev and is rebuilt outside the lock.
        cache = self.charges.get(account)
        if (
            cache and cache[0][0] == view.revision and job["role"] == "MAIN"
            and "MAIN_PRIOR" not in live.get("commitments", {})
        ):
            from .risk_budget import contribution, Charge

            (_, basis), total, shares = cache
            new = contribution(live, self.wallets[account][2], lambda c: False)
            old = shares.get(live["id"], Charge())
            shares[live["id"]] = new
            self.charges[account] = ((view.revision + 1, basis), total - old + new, shares)
        return a

    def send_allowed(self, a, revision):
        with self.transaction(write=False, timeout=0) as db:
            return bool(
                db.execute(
                    """SELECT 1 FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id
                JOIN te_executions e ON e.id=j.execution_id JOIN te_meta m ON m.key='risk_rev/'||j.account
                WHERE a.id=? AND m.value=? AND a.state IN ('SUBMITTING','WORKING')
                AND j.state='ACTIVE' AND json_extract(a.payload,'$.pending.seq')=?
                AND json_extract(e.payload,'$.exit_requested_at') IS NULL
                AND json_extract(j.payload,'$.exit_requested_at') IS NULL
                AND json_extract(j.payload,'$.entry_abandoned_at') IS NULL""",
                    (a["id"], str(revision), a["pending"]["seq"]),
                ).fetchone()
            )

    def unsent(self, a, job, group, proposed=None):
        with self.transaction(timeout=0, operation="action.unsent") as db:
            current = self.require("attempts", a["id"], db=db)
            if (current.get("pending") or {}).get("seq") != a["pending"]["seq"]:
                return current
            pending = current.pop("pending")
            # The reserved sequence is never reused. A fenced-off price is not
            # broker history; remove this occurrence only, including for A→B→A.
            if current.get("changes") and current["changes"][-1] == [
                pending["terms"]["price"], pending["requested_at"]
            ]:
                current["changes"].pop()
            j = self.require("jobs", job["id"], db=db)
            if pending["kind"] == "NEW":
                current["state"] = "NOT_SENT"
                j["state"] = "READY"
            current["not_called"] = pending["seq"]
            db.execute(
                "UPDATE te_attempts SET state=?,payload=? WHERE id=?",
                (current["state"], encode(current), a["id"]),
            )
            original = job.get("entry", {}).copy()
            for field in ("effective_qty", "entry_cost", "anchor", "stopped_reason", "rejected_edge"):
                if field in j.get("entry", {}):
                    original[field] = j["entry"][field]
            j["entry"] = original
            groups.save_job(db, j)
            live = self.require("executions", group["id"], db=db)
            for k in (
                "plan",
                "fee_reserve_usd",
                "budget_usd",
                "commitments",
                "main_exposure",
                "hedge_grant_usd",
                "risk_policy",
            ):
                if k == "commitments" and proposed is not None:
                    holds = live.setdefault(k, {})
                    before, after = group.get(k, {}), proposed.get(k, {})
                    for role in before.keys() | after.keys():
                        if before.get(role) != after.get(role) and holds.get(role) == after.get(role):
                            if role in before:
                                holds[role] = before[role]
                            else:
                                holds.pop(role, None)
                elif proposed is None or live.get(k) == proposed.get(k):
                    if k in group:
                        live[k] = group[k]
                    else:
                        live.pop(k, None)
            db.execute("UPDATE te_executions SET payload=? WHERE id=?", (encode(live), live["id"]))
            self.touch(db, job["account"])
            return current

    @staticmethod
    def other_pressure(db, account, exclude):
        return sum(
            (
                decimal(c["funds"])
                for g in groups.active_executions(db, account, exclude=exclude)
                for c in g.get("commitments", {}).values()
            ),
            Decimal(0),
        )

    @staticmethod
    def coverage(db, account, snapshot):
        """At full-sync boundaries, attribute only verified position changes."""
        from .capital import get

        through = snapshot.get("ownership_fill_start", -1)
        if not snapshot.get("complete") or through < 0 or snapshot.get("source") == "STREAM":
            return None
        positions = snapshot.get("positions", {})
        portfolio = {
            r["con_id"]: r.get("quantity") for r in snapshot.get("portfolio", []) if r.get("con_id")
        }
        proved = []
        if not portfolio:
            return None
        for cid, quantity in portfolio.items():
            actual = decimal(positions.get(cid, positions.get(str(cid), 0)))
            if quantity is None or decimal(quantity) != actual:
                continue
            base = get(db, "execution_position_baselines", f"{account}:{cid}")
            if base is None:
                continue
            lots = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM te_lots WHERE account=? AND con_id=?", (account, cid)
                )
            ]
            if any(l.get("unattributed_qty") for l in lots):
                continue
            if actual != decimal(base["quantity"]) + sum(
                l["sign"] * l["remaining_qty"] for l in lots
            ):
                continue
            if db.execute(
                "SELECT 1 FROM te_fills WHERE rowid>? AND account=? AND con_id=? LIMIT 1",
                (through, account, cid),
            ).fetchone():
                continue
            proved.append(cid)
        values = snapshot["account_values"]
        def asof(key):
            stamp = values.get(key, {}).get("asof")
            if not stamp:
                return snapshot["at"]
            at = datetime.fromisoformat(snapshot["at"])
            return min(at, datetime.fromtimestamp(stamp, tz=at.tzinfo)).isoformat()

        af, laaf = asof("AvailableFunds"), asof("LookAheadAvailableFunds")
        return dict(through=through, contracts=proved, at=min(af, laaf), af=af, laaf=laaf)

    def risk_view(self, db, group, job, snapshot, cycle, fee):
        from .risk_budget import RiskView, ZERO, Charge, contribution
        from .portfolio import account_funds
        from .capital import get

        account = job["account"]
        wallet, parts = self.wallet(db, account)
        cash = group["account_type"] == "CASH"
        equity = decimal(cycle["equity"])
        nominal = equity if cash else min(equity, wallet["equity"]) * Decimal("1.5")
        anchor = liquidity = None
        if cash:
            settled = snapshot["account_values"].get("SettledCash") or {}
            if settled.get("currency") != "USD":
                raise ValueError("SETTLED_USD_CASH_UNAVAILABLE")
            balance = decimal(settled["value"])
            anchor = get(db, "execution_cash_anchors", account)
            if not anchor or balance != decimal(anchor["balance"]):
                anchor = dict(
                    balance=str(balance),
                    debits=str(wallet["cash_debits"]),
                    used="0",
                    at=snapshot["at"],
                )
            used = max(
                ZERO,
                decimal(anchor["used"]),
                wallet["cash_debits"] - decimal(anchor.get("debits", anchor.get("buys", 0))),
            )
            anchor["used"] = str(used)
            funds = min(wallet["cash"], balance - used)
        else:
            values = account_funds(snapshot)
            af = values["AvailableFunds"] - equity / 5
            laaf = values["LookAheadAvailableFunds"] - equity / 5
            funds = min(af, laaf)
            for key in ("ExcessLiquidity", "LookAheadExcessLiquidity"):
                item = snapshot["account_values"].get(key, {})
                if item.get("currency") == "USD":
                    n = decimal(item["value"])
                    liquidity = n if liquidity is None else min(n, liquidity)
        revision = self.risk_revision(db, account)
        # Only a completed synchronization spanning the relevant executions
        # and positions proves coverage. An arbitrary AF update cannot do so.
        proof = snapshot.get("coverage") or {}

        def covered(c):
            if proof.get("through", -1) < c["watermark"] or c.get("cid") not in proof.get("contracts", ()):
                return False
            return (
                proof.get("af", proof["at"]) >= c["closed"],
                proof.get("laaf", proof["at"]) >= c["closed"],
            )

        key = (revision, (proof.get("at"), proof.get("af"), proof.get("laaf"), proof.get("through"),
                          tuple(proof.get("contracts", ()))))
        cache = self.charges.get(account)
        if not cache or cache[0] != key:
            total = Charge()
            shares = {}
            for other in CapitalLedger.groups(db, account):
                identity = other["id"]
                if other.get("execution_version") == 2:
                    charge = contribution(other, parts, covered)
                else:
                    locked = decimal(other["budget_usd"])
                    debit = locked
                    if cash:
                        debit -= sum(
                            (
                                decimal(f["quantity"]) * decimal(f["price"])
                                for suffix in (":entry", ":hedge:entry")
                                for f in self.fills(identity + suffix, db=db)
                            ),
                            ZERO,
                        )
                    else:
                        debit = max(locked, decimal(other.get("pending_margin", 0)))
                    charge = Charge(locked, max(ZERO, debit), ZERO, max(ZERO, debit))
                shares[identity] = charge
                total += charge
            self.charges[account] = (key, total, shares)
        else:
            _, total, shares = cache
        identity = group["id"]
        others = total - shares.get(identity, Charge())
        if group.get("budget_usd"):
            others += contribution(group, parts, covered, replacing=job["role"])
        fee = max(
            ZERO,
            fee
            - sum((parts.get(k, (ZERO,) * 4)[3] for k in (identity, identity + ":hedge")), ZERO),
        )
        high = funds - others.certain - fee
        return RiskView(
            revision,
            max(ZERO, nominal - others.nominal - fee),
            high - others.unresolved if cash else
            min(af - others.unresolved, laaf - others.lookahead_unresolved) - others.certain - fee,
            None if liquidity is None else liquidity - others.maintenance - fee,
            high,
            anchor,
        )

    def wallet(self, db, account):
        # The executor is the sole cache owner. Rebase on out-of-process capital
        # and adjustment changes. Normal fill/fee work only replays the affected leg.
        ledger = CapitalLedger(self)
        marker = tuple(
            db.execute(
                "SELECT (SELECT MAX(rowid) FROM te_capital_events),"
                "(SELECT MAX(rowid) FROM te_lot_adjustments),"
                "(SELECT value FROM te_meta WHERE key='repair/'||?)",
                (account,),
            ).fetchone()
        )
        dirty = self.changed_legs.pop(account, set())
        old = self.wallets.get(account)
        if not old or marker != old[0] or None in dirty:
            parts = {}
            wallet = ledger.book(account, db=db, components=parts)
            self.wallets[account] = (marker, wallet, parts)
        else:
            _, wallet, parts = old
            if dirty:
                updated = {}
                try:
                    for leg in dirty:
                        ledger.book(account, db=db, leg_id=leg, components=updated)
                except BaseException:
                    self.wallets.pop(account, None)
                    raise
                for leg in dirty:
                    new = updated.get(leg, [Decimal(0)] * 4)
                    prior = parts.get(leg, [Decimal(0)] * 4)
                    for i, key in enumerate(("realized", "cash", "cash_debits")):
                        wallet[key] += new[i] - prior[i]
                    parts[leg] = new
                wallet["equity"] = max(Decimal(0), wallet["principal"] + wallet["realized"])
        return wallet, parts

    def allocate_order_id(self, account, client_id, suggested):
        with self.transaction(operation="preview.allocate") as db:
            return self._allocate_order_id_in(db, account, client_id, suggested)

    @staticmethod
    def _allocate_order_id_in(db, account, client_id, suggested):
        key = f"{account}:{client_id}"
        row = db.execute(
            "SELECT payload FROM runtime_values WHERE namespace='execution_ids' AND key=?",
            (key,),
        ).fetchone()
        order_id = max(suggested, int(json.loads(row[0])) + 1 if row else suggested)
        maximum = db.execute(
            "SELECT MAX(order_id) FROM te_attempts WHERE account=? AND client_id=?",
            (account, client_id),
        ).fetchone()[0]
        order_id = max(order_id, (maximum or 0) + 1)
        db.execute(
            "INSERT OR REPLACE INTO runtime_values VALUES('execution_ids',?,?)",
            (key, encode(order_id)),
        )
        return order_id
