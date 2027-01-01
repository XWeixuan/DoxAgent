"""One bounded state transition per job; no new attempt before final fill reconciliation."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime
from decimal import Decimal
from typing import Any

from doxagent.control_io import read_io
from doxagent.persistent_runtime_v2.journal import encode
from doxagent.semantic_clock import semantic_day

from . import exit_safety, groups, target_execution
from .data_session import MarketDataUnavailable
from .ibkr_session import IbkrSession
from .ownership import PositionReconcilePending
from .portfolio import account_funds, funds_after, validated_margin_change
from .recovery import (
    ENTRY_ABANDONED,
    ENTRY_FAILURE_LIMIT,
    ENTRY_QUEUE_EXPIRED,
    AccountRecovery,
    RecoveryDeferred,
    SnapshotChanged,
    entry_queue_expired,
    storage_busy,
    transient,
)
from .repository import TERMINAL_ORDERS, ExecutionRepository
from .sessions import Sessions
from .strategy import (
    decimal,
    entry_book_ready,
    manual_exit_parameters,
    order_type,
    price_and_quantity,
    valid_quote_side,
)


class Executor:
    def __init__(
        self,
        repository: ExecutionRepository,
        *,
        broker_factory: Any = None,
        write_guard: Any = None,
    ) -> None:
        self.repository = repository
        self.journal = repository.journal
        self.sessions = Sessions(self.journal)
        self._calendar_day = None
        self._calendar_lock = asyncio.Lock()
        self.broker_factory = broker_factory or IbkrSession
        self.write_guard = write_guard
        self.brokers: dict[tuple[Any, ...], Any] = {}
        self.broker_lock = threading.Lock()
        self.data_readers = {}
        self.locks: dict[tuple[Any, ...], asyncio.Lock] = {}
        self.account_locks: dict[str, asyncio.Lock] = {}
        self.recovery = AccountRecovery(self.journal, on_failure=self.enforce_entry_failure_limits)
        self.recovery_locks: dict[str, asyncio.Lock] = {}
        self.sync_locks: dict[int, asyncio.Lock] = {}
        self.sync_cache: dict[int, tuple[Any, Any]] = {}
        self.entry_bases = {}
        self.entry_risks = {}
        self.recent_intents = {}
        self.sync_successes: dict[str, int] = {}
        self.quote_watches = {}
        self.event_page = []
        self.offset = 0
        self.cursor = self.journal.get("trade_execution", "event_cursor", 0)
        self.jobs_changed = False
        self.targets = {}
        self.waiting_events = {}
        self.issue = {}
        self.check_locks = {}
        self.cancel_rechecks = {}
        self.exit_cancels = {}
        self.uncalled_exits = {}
        self.own = {}
        self.retired = {}
        self.callback_faults = {}
        from .callback_spill import CallbackSpill

        repository.spill = CallbackSpill(self.journal.path)
        self.restoring_spill = repository.spill.pending
        self.preparing = {}
        self.preparation_tasks = {}
        with self.repository.transaction(write=False) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='te_attempts'").fetchone():
                for row in db.execute(
                    "SELECT payload FROM te_attempts WHERE state NOT IN ('PREPARED','SETTLED','NOT_SENT')"
                ):
                    a = json.loads(row[0])
                    if a.get("limit_price") and a.get("contract"):
                        self.remember_order(a)
            self.legacy_fee_watermark = db.execute("SELECT COALESCE(MAX(id),0) FROM te_events").fetchone()[0]

    def _release_watch(self, job_id):
        watch = self.quote_watches.pop(job_id, None)
        if watch:
            reader, contract, owner = watch
            reader.release_quote(contract, owner)

    async def _observe_quote(self, job, contract, side, strategy, *, both=False):
        execution = self.repository.require("executions", job["execution_id"])
        profile = self.repository.profile(execution["profile_revision"])
        owner = "execution-watch:" + job["id"]
        try:
            reader = self.market_data(profile, execution["profile_revision"])
            if hasattr(reader, "quote_snapshot") and hasattr(reader, "subscribe_quote"):
                old = self.quote_watches.get(job["id"])
                if old and (old[0] is not reader or old[1] != contract):
                    self._release_watch(job["id"])
                self.quote_watches[job["id"]] = (reader, contract, owner)
                if hasattr(reader, "watch_quote"):
                    return await asyncio.to_thread(
                        reader.watch_quote, contract, owner, side=side, strategy=strategy, both=both
                    )
                await asyncio.to_thread(reader.subscribe_quote, contract, owner)
                return reader.quote_snapshot(contract) or {}
            # Broker test doubles and existing adapters without streaming support.
            return await asyncio.to_thread(reader.quote, contract, side, strategy=strategy)
        except MarketDataUnavailable as exc:
            return {"_diagnostic": exc.diagnostic}
        except (ValueError, RuntimeError, TimeoutError) as exc:
            return {"_diagnostic": {"reason": "QUOTE_OBSERVATION_FAILED", "detail": str(exc)}}

    async def _entry_book_gate(self, job, contract, side, strategy):
        if job.get("entry_book_passed_at"):
            return True
        repo, now = self.repository, self.journal.clock()
        if not job.get('entry_book_started_at'):
            for reader, observed, _ in self.preparing.get(job['id'], ()):
                if observed['con_id'] == contract['con_id'] and observed['exchange'] == contract['exchange']:
                    snapshot = reader.pricing_snapshot(contract, side, strategy=strategy, both=True)
                    if snapshot and entry_book_ready(snapshot, strategy.quote_max_age_seconds):
                        repo.update_job(repo.require('jobs', job['id']),
                                        entry_book_started_at=now.isoformat(), entry_book_passed_at=now.isoformat())
                        return True
        if not job.get("entry_book_started_at"):
            job = repo.update_job(job, entry_book_started_at=now.isoformat())
        if (now - datetime.fromisoformat(job["entry_book_started_at"])).total_seconds() >= 30:
            self._book_timeout(job)
            return False
        quote = await self._observe_quote(job, contract, side, strategy, both=True)
        from .market_data import quote_diagnostic

        diagnostic = quote_diagnostic(quote, side, strategy.quote_max_age_seconds, both=True)
        watch = self.quote_watches.get(job["id"])
        waited = False
        if (diagnostic and diagnostic["reason"] in {"QUOTE_MISSING", "QUOTE_STALE"}
                and watch and hasattr(getattr(watch[0], "session", None), "wait_quote")):
            elapsed = (self.journal.clock() - datetime.fromisoformat(job["entry_book_started_at"])).total_seconds()
            waited = True
            await asyncio.to_thread(watch[0].session.wait_quote, contract, side,
                                    strategy.quote_max_age_seconds, True, max(0, min(.2, 30 - elapsed)))
            quote = watch[0].quote_snapshot(contract) or quote
            diagnostic = quote_diagnostic(quote, side, strategy.quote_max_age_seconds, both=True)
        if diagnostic is None and not entry_book_ready(quote, strategy.quote_max_age_seconds):
            diagnostic = {"reason": "ENTRY_BOOK_RISK_REJECTED", "scope": "contract",
                          "bid": quote.get("bid"), "ask": quote.get("ask")}
        now = self.journal.clock()
        if (now - datetime.fromisoformat(job["entry_book_started_at"])).total_seconds() >= 30:
            self._book_timeout(job, diagnostic)
            return False
        if entry_book_ready(quote, strategy.quote_max_age_seconds):
            repo.update_job(repo.require("jobs", job["id"]), entry_book_passed_at=now.isoformat())
            return True
        repo.update_job(repo.require("jobs", job["id"]), state="WAIT_QUOTE", delay=0 if waited else 0.2,
                        entry_book_diagnostic=diagnostic)
        if waited and hasattr(self, "wake_jobs"):
            self.wake_jobs()
        return False

    def _book_timeout(self, job, diagnostic=None):
        repo = self.repository
        diagnostic = (diagnostic or job.get("entry_book_diagnostic")
                      or job.get("quote_diagnostic") or {"reason": "QUOTE_MISSING"})
        job = repo.update_job(repo.require("jobs", job["id"]), entry_book_diagnostic=diagnostic)
        repo.event(job["account"], "quote_failure", dict(job_id=job["id"],
                   reason="ENTRY_BOOK_TIMEOUT", diagnostic=diagnostic))
        repo.finish(job, "ENTRY_BOOK_TIMEOUT")

    def _wait_session(self, job, now):
        if (job['leg'] == 'ENTRY' and job.get('role', 'MAIN') == 'MAIN'
                and self.sessions.venue(now) == 'EARLY'):
            job = self.repository.update_job(job, entry_abandoned_at=now.isoformat(),
                entry_abandon_reason='EARLY_ENTRY_UNAVAILABLE')
            self.abandon_entry(job)
            return self.repository.require('jobs', job['id'])
        return self.repository.wait_session(job)

    def persist_callback(self, account, kind, value):
        try:
            self.repository.event(account, kind, value)
        except Exception as exc:
            # Only a full sync can establish continuity after an append failure.
            self.callback_faults[account] = exc
            raise

    def broker(self, revision: Any) -> Any:
        profile = self.repository.profile(revision)
        endpoint = self.journal.get("execution_endpoints", profile.expected_account_id)
        if endpoint:
            profile = profile.model_copy(update=endpoint["endpoint"])
        # Different strategy revisions share the same socket/client identity.
        key = (profile.expected_account_id, profile.host, profile.port, profile.client_id)
        with self.broker_lock:
            if key not in self.brokers:
                self.brokers[key] = self.broker_factory(
                    profile,
                    event_sink=lambda kind, value: self.persist_callback(
                        profile.expected_account_id, kind, value
                    ),
                    write_guard=self.write_guard,
                )
            writer = self.brokers[key]
            if isinstance(writer, IbkrSession) and self.write_guard and profile.environment == "LIVE" and profile.account_type == "MARGIN":
                writer.resident_account = True
            if profile.account_type == "CASH":
                self.brokers[key].want_settled_cash = True
            return self.brokers[key]

    def market_data(self, profile, revision):
        import os

        if os.environ.get("IBKR_DATA_SOURCES_JSON", "[]").strip() not in {"", "[]"}:
            from .market_data import ReadOnlyQuotes

            with self.broker_lock:
                if "shared" not in self.data_readers:
                    self.data_readers["shared"] = ReadOnlyQuotes(self, profile)
                return self.data_readers["shared"]
        return self.broker(profile.quote_profile_revision or revision)

    def protect_exits(self, group):
        try:
            exit_safety.protect_group(self, group)
        except Exception:
            # Never rewind a committed cursor or lose the other event wakes.
            import logging
            logging.getLogger(__name__).exception("exit withdrawal deferred group=%s", group)
            self.jobs_changed = True

    def drain_events(self, *, single=False):
        """One reader, at most one raw page. Never advance on a failed commit."""
        from .capital import put, get

        repo = self.repository
        while True:
            if repo.spill.pending:
                repo.spill.transfer(repo)
                if self.restoring_spill and not repo.spill.pending:
                    self.legacy_fee_watermark = max(self.legacy_fee_watermark, max(repo.event_heads.values(), default=0))
                    self.restoring_spill = False
            if self.offset == len(self.event_page):
                with repo.transaction(write=False) as db:
                    self.event_page = db.execute(
                        "SELECT * FROM te_events WHERE id>? ORDER BY id LIMIT 500", (self.cursor,)
                    ).fetchall()
                self.offset = 0
                if not self.event_page:
                    return False
            rows = self.event_page[self.offset : self.offset + 16]
            prepared = []
            for row in rows:
                v = json.loads(row["payload"])
                item = dict(row)
                item["data"] = v
                if row["kind"] == "fill":
                    # Calendar cache misses may themselves write. Resolve before BEGIN.
                    try:
                        with repo.transaction(write=False) as db:
                            a = repo.owner(db, row["account"], v)
                            if a:
                                j = repo.require("jobs", a["job_id"], db=db)
                                g = repo.require("executions", j["execution_id"], db=db)
                        if a:
                            if j["leg"] == "EXIT" or j["state"] in {"DONE", "FAILED"}:
                                item["exit_group"] = j["execution_id"]
                                item["source_attempt"] = a
                            offset = repo.profile(
                                g["profile_revision"]
                            ).strategy.exit_offset_minutes
                            item["exit"] = self.sessions.exit_at(
                                datetime.fromisoformat(v["time"]), offset
                            ).isoformat()
                    except Exception as exc:
                        if transient(exc):
                            raise
                        item["bad"] = str(exc)
                prepared.append(item)
            advanced = rows[-1]["id"]
            dirty = set()
            closed = {}
            with repo.transaction(operation="events.apply") as db:
                saved = get(db, "trade_execution", "event_cursor", 0)
                if saved == self.cursor:
                    # A short page can go stale between SELECT and acquiring
                    # the writer. Append only new records within this slice.
                    # Fills still need precomputation outside the write lock.
                    space = min(16 - len(rows), 500 - len(self.event_page))
                    if (
                        space and self.offset + len(rows) == len(self.event_page)
                        and advanced < max(repo.event_heads.values(), default=0)
                    ):
                        tail = db.execute(
                            "SELECT * FROM te_events WHERE id>? ORDER BY id LIMIT ?",
                            (advanced, space),
                        ).fetchall()
                        self.event_page.extend(tail)
                        for row in tail:
                            if row["kind"] != "order":
                                break
                            rows.append(row)
                            prepared.append(dict(row, data=json.loads(row["payload"])))
                            advanced = row["id"]
                    for item in prepared:
                        db.execute("SAVEPOINT projection")
                        try:
                            item["db"] = db
                            if self.apply_event(item):
                                dirty.add(item["account"])
                        except Exception as exc:
                            if transient(exc) or storage_busy(exc):
                                raise
                            db.execute("ROLLBACK TO projection")
                            details = {}
                            if (a := item.get("source_attempt")) and str(exc) == "LOT_ALLOCATION_GAP":
                                f = item["data"]
                                family, _ = repo.fill_revision(f["exec_id"])
                                previous = db.execute(
                                    "SELECT payload FROM te_fills WHERE account=? AND family=? "
                                    "ORDER BY correction DESC LIMIT 1", (item["account"], family)
                                ).fetchone()
                                old = decimal(json.loads(previous[0])["quantity"]) if previous else 0
                                delta = int(decimal(f["quantity"]) - old)
                                details = dict(group=item["exit_group"], attempt_id=a["id"],
                                    order_id=a["order_id"], side=f["side"],
                                    signed_change=delta if f["side"]=="BUY" else -delta,
                                    action="REVIEW_FILL_TIME_AND_ALLOCATION")
                            put(
                                db,
                                "execution_event_gaps",
                                str(item["id"]),
                                dict(
                                    event_id=item["id"],
                                    account=item["account"],
                                    con_id=item["data"].get("con_id"),
                                    error=str(exc), **details,
                                ),
                            )
                            dirty.add(item["account"])
                        db.execute("RELEASE projection")
                    terminals = {
                        item["job_id"]: item["terminal_id"]
                        for item in prepared if "terminal_id" in item
                    }
                    # A terminal on the previous slice may have had a later
                    # execution pending. Validate again only at its saved watermark.
                    for identity, watermark in self.waiting_events.items():
                        if len(terminals) >= 16:
                            break
                        if watermark <= advanced:
                            hint = self.targets.get(identity, {}).get("terminal_hint")
                            if hint:
                                terminals.setdefault(identity, hint)
                    for job_id, attempt_id in terminals.items():
                        ctx = self.targets.get(job_id)
                        if not ctx or not ctx.get("cancel") or not hasattr(self, "dispatch"):
                            continue
                        db.execute("SAVEPOINT close_attempt")
                        try:
                            result = target_execution.close_at_watermark(
                                db, self, ctx, attempt_id, advanced
                            )
                            if result:
                                closed[job_id] = result
                        except Exception as exc:
                            if storage_busy(exc):
                                raise
                            # A derived settlement must never poison the raw cursor.
                            # Leave the active job to the normal recovery path.
                            db.execute("ROLLBACK TO close_attempt")
                        db.execute("RELEASE close_attempt")
                    put(db, "trade_execution", "event_cursor", advanced)
            if saved != self.cursor:
                self.event_page = []
                self.offset = 0
                self.cursor = saved
                continue
            self.cursor = advanced
            self.offset += len(rows)
            for event in prepared:
                if event["kind"] == "fill":
                    repo.pending_fills.pop((event["account"], event["data"].get("exec_id")), None)
                    if not event.get("exit"):
                        # A real, unowned execution is stronger evidence than a net position.
                        for identity, ctx in self.targets.items():
                            if (ctx["job"]["account"] == event["account"]
                                    and (ctx.get("contract") or {}).get("con_id") == event["data"].get("con_id")
                                    and ctx.get("auth")):
                                ctx["external_execution"] = True
                                self.jobs_changed = True
                if masked := event.get("mask_order"):
                    self.remember_order(masked)
                if order := event.get("visible_order"):
                    self.visible_order(event["account"], order)
            for group in {i["exit_group"] for i in prepared if "exit_group" in i}:
                self.protect_exits(group)
            for job_id, attempt in closed.items():
                self.remember_order(attempt)
                self._release_watch(job_id)
                self.release_target(job_id)
            for account in dirty:
                self.entry_risks[account] = self.entry_risks.get(account, 0) + 1
                self.sync_cache.clear()
            ready = set()
            if hasattr(self, "dispatch") and any(i["kind"] == "fill" for i in prepared):
                ready.update(i for i, ctx in self.targets.items()
                             if ctx.get("basis_pending") or ctx.get("external_execution"))
            for identity, attempt_id in terminals.items():
                if ctx := self.targets.get(identity):
                    if ctx.get("cancel") and self.cursor < repo.event_heads.get(ctx["job"]["account"], 0):
                        ctx["terminal_hint"] = attempt_id
                        self.waiting_events[identity] = repo.event_heads[ctx["job"]["account"]]
                    else:
                        ctx.pop("terminal_hint", None)
            for event in prepared:
                if event["account"] in dirty:
                    job_id = event.get("job_id")
                    if job_id in self.targets and hasattr(self, "dispatch"):
                        if not self.targets[job_id].get("terminal_hint"):
                            ready.add(job_id)
                    else:
                        self.jobs_changed = True
            # One notification per key, even if its events span multiple
            # pages. Never restart a 5 ms database poll per blocked key.
            for identity, watermark in tuple(self.waiting_events.items()):
                if self.cursor >= watermark:
                    ready.add(identity)
                    del self.waiting_events[identity]
            for identity in ready:
                if ctx := self.targets.get(identity):
                    self.dispatch(ctx["job"])
            # A full or previously busy page may be older than the wake
            # we just consumed. Do not wait for polling to fetch that tail.
            more = (
                repo.spill.pending
                or self.offset < len(self.event_page)
                or len(self.event_page) == 500
                or self.cursor < max(repo.event_heads.values(), default=0)
            )
            if single or not more:
                return more

    async def wait_watermark(self, watermark):
        delay = 0.005
        while self.cursor < watermark or self.repository.spill.pending:
            try:
                spilling = self.repository.spill.pending
                self.drain_events(single=True)
                if spilling:
                    watermark = max(watermark, max(self.repository.event_heads.values(), default=0))
            except Exception as exc:
                if not storage_busy(exc):
                    raise
                await asyncio.sleep(delay)
                delay = min(delay * 2, 0.2)
                continue
            if self.cursor < watermark:
                await asyncio.sleep(0)

    def apply_event(self, row):
        repo = self.repository
        if "db" not in row.keys():
            # CLI replays one persisted gap, outside the cursor stream.
            value = json.loads(row["payload"])
            item = dict(row, data=value)
            if row["kind"] == "fill":
                with repo.transaction(write=False) as db:
                    a = repo.owner(db, row["account"], value)
                if a:
                    job = repo.require("jobs", a["job_id"])
                    g = repo.require("executions", job["execution_id"])
                    item["exit"] = self.sessions.exit_at(
                        datetime.fromisoformat(value["time"]),
                        repo.profile(g["profile_revision"]).strategy.exit_offset_minutes,
                    ).isoformat()
            with repo.transaction() as db:
                changed = self.apply_event(dict(item, db=db))
            if changed:
                self.sync_cache.clear()
            return changed
        db, account, value = row["db"], row["account"], row["data"]
        if row.get("bad"):
            raise ValueError(row["bad"])
        if row["kind"] == "order":
            changed = repo.apply_order(account, value, db=db, projected=row)
            if not changed and not str(value.get("order_ref") or "").startswith("DA-"):
                row["visible_order"] = value
            return changed
        if row["kind"] == "error":
            if masked := repo.apply_error(account, value, event_id=row["id"], db=db):
                row["mask_order"] = masked
            return True
        if row["kind"] == "fees":
            return repo.apply_fee(
                account, value, refresh_unchanged=row["id"] <= self.legacy_fee_watermark, db=db
            )
        if row["kind"] == "fill":
            if value.get("account") != account:
                raise ValueError("FILL_ACCOUNT_CONFLICT")
            if row.get("exit"):
                eid = value["exec_id"]
                head = repo.fill_head(db, account, eid)
                _, revision, prior = head
                if prior and (prior[2] == eid or (revision < prior[1] and db.execute(
                    "SELECT 1 FROM te_fills WHERE account=? AND exec_id=?", (account, eid)
                ).fetchone())):
                    return False
                return repo.apply_fill(value, row["exit"], db=db, head=head)
            if __import__("re").fullmatch(r"DA-[0-9a-f]{28}", value.get("order_ref", "")):
                raise ValueError("UNKNOWN_STRATEGY_FILL")
        return False

    async def prepare_day(self, now):
        from .sessions import ET
        day = now.astimezone(ET).date()
        if day == self._calendar_day:
            return
        if self._calendar_lock.locked() and self.sessions.day_available(now):
            return
        async with self._calendar_lock:
            if day != self._calendar_day:
                def prepare():
                    self.sessions.market_venue(now)
                    self.sessions.signal_cycle(now)
                await asyncio.to_thread(prepare)
                self._calendar_day = day

    def abandon_entry(self, job: dict) -> bool:
        """Stop a stale entry permanently; sent orders retain their reconciliation duty."""
        repo = self.repository
        current = repo.require("jobs", job["id"])
        if current["leg"] != "ENTRY" or current["state"] in {"DONE", "FAILED"}:
            return False
        # Account failures drive shared cooldown, never a new job's lifetime budget.
        failures = max(
            current.get("entry_failures", 0),
            current.get("failures", 0),
        )
        execution = repo.require('executions', current['execution_id'])
        # Only the original MAIN entry is session-bound. Existing ownership,
        # required hedges, exits and sent-order reconciliation keep their duties.
        if current.get('role', 'MAIN') == 'MAIN' and not current.get('entry_session_end'):
            origin = datetime.fromisoformat(execution['intent'].get('released_at') or execution['created_at'])
            if self.sessions.market_venue(origin) == 'EARLY':
                from datetime import timedelta
                from doxagent.semantic_clock import boundary
                day = self.sessions.trading_date(origin)
                current = repo.update_job(current, entry_session_end=boundary(day-timedelta(days=1), hour=21).isoformat())
        session_ended = (current.get('role', 'MAIN') == 'MAIN'
                         and current.get('entry_session_end')
                         and self.journal.clock() >= datetime.fromisoformat(current['entry_session_end']))
        stale = entry_queue_expired(
            execution, self.journal.clock()
        )
        if failures < ENTRY_FAILURE_LIMIT and not stale and not session_ended and not current.get("entry_abandoned_at"):
            return False
        reason = current.get("entry_abandon_reason") or (
            ENTRY_ABANDONED if failures >= ENTRY_FAILURE_LIMIT else
            'EARLY_ENTRY_WINDOW_CLOSED' if session_ended else ENTRY_QUEUE_EXPIRED
        )
        if not current.get("entry_abandoned_at"):
            current = repo.update_job(
                current,
                entry_failures=failures,
                entry_abandon_reason=reason,
                entry_abandoned_at=self.journal.clock().isoformat(),
                error=reason,
            )
        attempts = repo.attempts(current["id"])
        for attempt in attempts:
            if attempt["state"] == "PREPARED":
                repo.void_prepared_attempt(attempt, if_prepared=True)
        outstanding = any(
            a["state"] not in {"NOT_SENT", "SETTLED"} for a in repo.attempts(current["id"])
        )
        if outstanding:
            repo.update_job(
                repo.require("jobs", current["id"]),
                state="RECONCILE_REQUIRED",
                error=reason,
                delay=self.recovery.delay(current["account"]),
            )
        else:
            repo.finish(repo.require("jobs", current["id"]), reason)
        return True

    def enforce_entry_failure_limits(self, account: str | None = None) -> None:
        # Includes jobs deferred by the shared cooldown, even when not due yet.
        with self.repository.transaction(write=False) as db:
            jobs = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload FROM te_jobs WHERE leg='ENTRY' "
                    "AND state NOT IN ('DONE','FAILED') "
                    "AND (? IS NULL OR account=?)",
                    (account, account),
                )
            ]
        for job in jobs:
            self.abandon_entry(job)

    async def step(self, job_id: Any) -> Any:
        repo = self.repository
        job = repo.get("jobs", job_id)
        if not job or job["state"] in {"DONE", "FAILED", "WAIT_MAIN"}:
            self.release_target(job_id)
            self._release_watch(job_id)
            return
        if job["leg"] == "ENTRY" and job.get("execution_version", 1) not in (1, 2):
            raise ValueError("UNSUPPORTED_EXECUTION_VERSION")
        if (
            job["account"] in self.callback_faults
            and job["leg"] == "ENTRY"
            and not job.get("entry", {}).get("active_attempt_id")
        ):
            return
        if job['leg'] == 'EXIT':
            from .exit_guard import locked
            with repo.transaction(write=False) as db:
                if locked(db, job['id']):
                    return
        scope = (job["account"], job.get("traded_ticker", job["ticker"]))
        lock = self.locks.setdefault(scope, asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            try:
                if job.get("execution_version") == 2 and job.get("entry", {}).get(
                    "active_attempt_id"
                ):
                    # Known orders must be withdrawable before ordinary writes or recovery probes.
                    await target_execution.advance_v2(self, job)
                    return
                if job["leg"] == "EXIT":
                    if prior := self.uncalled_exits.get(job_id):
                        exit_safety.void_uncalled(repo, prior)
                        self.uncalled_exits.pop(job_id)
                        return
                    if job["state"] in {"ACTIVE", "RECONCILE_REQUIRED"}:
                        for a in reversed(repo.attempts(job_id)):
                            if a["state"] not in {"NOT_SENT", "PREPARED", "SETTLED"}:
                                g = repo.require("executions", job["execution_id"])
                                exit_safety.withdraw(self, job, a, self.broker(g["profile_revision"]))
                                exit_safety.persist_cancel(self, a)
                                break
                if repo.spill.pending:
                    return
                if (
                    job.get("execution_version") != 2
                    or job["leg"] != "ENTRY"
                    or job["id"] not in self.targets
                ):
                    if (job["leg"] == "ENTRY" and job.get("role", "MAIN") == "MAIN"
                            and hasattr(self, "dispatch")):
                        await self.prepare_day(self.journal.clock())
                    self.abandon_entry(job)
                    job = repo.require("jobs", job_id)
                if job["state"] in {"DONE", "FAILED"}:
                    return
                account = job["account"]
                self.recovery.check(account)
                if self.recovery.state(account):
                    # Serialize outage probes only; healthy ticker work stays parallel.
                    async with self.recovery_locks.setdefault(account, asyncio.Lock()):
                        self.recovery.check(account)
                        await self._step(job)
                else:
                    await self._step(job)
            except PositionReconcilePending as exc:
                self.sync_cache.clear()
                current = repo.require("jobs", job_id)
                if current["state"] in {"DONE", "FAILED"}:
                    return
                if (job["leg"] == "ENTRY" and not current.get("entry", {}).get("active_attempt_id")
                        and str(exc) in {"FILL_REVISION_REVIEW_REQUIRED", "EXTERNAL_POSITION_REVIEW_REQUIRED",
                                         "LATE_FILL_MARGIN_REVIEW_REQUIRED", "POSITION_SNAPSHOT_CHANGED"}):
                    # A pinned snapshot cannot prove a subsequent repair.
                    # Retry on normal job eligibility, not on every quote.
                    self.release_target(job_id)
                repo.update_job(current, state="RECONCILE_REQUIRED", delay=5, error=str(exc))
            except SnapshotChanged as exc:
                self.sync_cache.clear()
                if ctx := self.targets.get(job_id):
                    if str(exc) == "ACCOUNT_CHANGED_DURING_SYNC":
                        ctx.pop("refreshed", None)
                        ctx.pop("snapshot", None)
                        ctx.pop("inputs", None)
                    self.schedule(ctx, 0)
                return
            except RecoveryDeferred:
                return
            except MarketDataUnavailable as exc:
                # Quote faults do not change writer identity, account recovery or
                # the entry failure budget. Existing deadlines still bound ENTRY.
                current = repo.require("jobs", job_id)
                outstanding = any(a["state"] not in {"SETTLED", "NOT_SENT"}
                                  for a in repo.attempts(job_id))
                repo.update_job(current,
                    state="RECONCILE_REQUIRED" if outstanding else "WAIT_QUOTE",
                    delay=1, error=str(exc), quote_diagnostic=exc.diagnostic)
            except Exception as exc:
                if storage_busy(exc):
                    # No broker failure happened. Preserve attempt identity/cursor for retry.
                    raise
                if (
                    isinstance(exc, TimeoutError) and str(exc) == "IBKR_PREVIEW_TIMEOUT"
                    and (ctx := self.targets.get(job_id))
                    and getattr(ctx["broker"], "healthy", True)
                    and getattr(ctx["broker"], "connection_generation", 0) == ctx["generation"]
                ):
                    # No real order was sent. The next pass still checks the
                    # original deadline and uses a fresh preview ID and quote.
                    ctx.pop("auth", None)
                    ctx["timing"]["timeouts"] = ctx["timing"].get("timeouts", 0) + 1
                    self.schedule(ctx, 0)
                    return
                current = repo.require("jobs", job_id)
                failures = current.get("failures", 0) + 1
                if current["leg"] == "ENTRY":
                    current = repo.update_job(
                        current,
                        failures=failures,
                        error=str(exc),
                        entry_last_error=str(exc),
                        entry_failures=max(
                            current.get("entry_failures", 0), current.get("failures", 0)
                        )
                        + 1,
                    )
                attempts = repo.attempts(job_id)
                outstanding = any(a["state"] not in {"SETTLED", "NOT_SENT"} for a in attempts)
                if transient(exc):
                    self.sync_cache.clear()
                    self.recovery.fail(job["account"], exc)
                    self.abandon_entry(current)
                    current = repo.require("jobs", job_id)
                    if current["state"] in {"DONE", "FAILED"}:
                        return
                    repo.update_job(
                        current,
                        state="RECONCILE_REQUIRED" if outstanding else "WAIT_QUOTE",
                        failures=failures,
                        delay=self.recovery.delay(job["account"]),
                        error=current.get("entry_abandon_reason", ENTRY_ABANDONED)
                        if current.get("entry_abandoned_at")
                        else str(exc),
                    )
                    return
                self.abandon_entry(current)
                current = repo.require("jobs", job_id)
                if current["state"] in {"DONE", "FAILED"}:
                    return
                if failures >= 3:
                    repo.gap(
                        current,
                        "RECONCILE_REQUIRED" if outstanding else "EXECUTION_UNAVAILABLE",
                        str(exc),
                    )
                if outstanding:
                    repo.update_job(
                        current,
                        state="RECONCILE_REQUIRED",
                        failures=failures,
                        delay=30 if failures >= 3 else failures,
                        error=current.get("entry_abandon_reason", ENTRY_ABANDONED)
                        if current.get("entry_abandoned_at")
                        else str(exc),
                    )
                elif failures >= 3 and current["leg"] != "ENTRY":
                    repo.finish(current, str(exc))
                else:
                    execution = repo.require("executions", current["execution_id"])
                    if current["leg"] == "ENTRY" and self.journal.clock() >= datetime.fromisoformat(
                        execution["intent"]["expires_at"]
                    ):
                        repo.finish(current, "EXPIRED_SEMANTIC_DAY")
                        return
                    repo.update_job(
                        current,
                        state="WAIT_QUOTE",
                        failures=failures,
                        delay=min(30, failures),
                        error=str(exc),
                    )

            finally:
                tasks = self.preparation_tasks.pop(job_id, ())
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                for reader, contract, owner in self.preparing.pop(job_id, ()):
                    reader.release_quote(contract, owner)
                final = repo.require("jobs", job_id)
                if final["state"] in {"DONE", "FAILED"}:
                    ctx = self.targets.get(job_id)
                    if ctx and final.get("result") == "FAILED":
                        target_execution.note(ctx, "entry_failed", leg=job.get("role"),
                                              reason=final.get("reason"), **{
                            k: v for k, v in ctx.get("timing", {}).items()
                            if k in ("count", "busy", "issued", "id_busy", "validated", "timeouts",
                                     "candidate", "floor", "initial_margin", "available", "recheck", "request_qty",
                                     "stream_probe", "refreshed", "residual_sync")
                        })
                    self._release_watch(job_id)
                    self.release_target(job_id)
                if final["state"] in {"DONE", "FAILED"} and hasattr(self, "wake_jobs"):
                    self.wake_jobs()

    async def reconcile_failed_orders(self):
        # Latch remains in force. Advance existing attempts only, never _step.
        with self.repository.transaction(write=False) as db:
            rows = db.execute("SELECT a.payload,j.payload FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id JOIN runtime_values v ON v.namespace='execution_exit_locks' AND v.key=j.id WHERE a.state NOT IN ('SETTLED','NOT_SENT') LIMIT 8").fetchall()
        for row in rows:
            attempt, job = map(json.loads, row)
            try:
                execution = self.repository.require('executions', job['execution_id'])
                broker = self.broker(execution['profile_revision'])
                exit_safety.withdraw(self, job, attempt, broker)
                exit_safety.persist_cancel(self, attempt)
                await self._sync(broker, job['account'], force=True)
                await self._advance_order(job, self.repository.require('attempts', attempt['id']), broker, True, 'FAILED_EXIT_RECONCILE_ONLY')
            except Exception as exc:
                if storage_busy(exc):
                    continue
                with self.repository.transaction(operation="locked.gap") as db:
                    from .capital import put
                    put(db, 'execution_gaps', 'locked:'+job['id'], dict(job_id=job['id'], error=str(exc)))

    async def _sync(self, broker: Any, account: Any, *, force: bool = False, maintenance=False) -> Any:
        async with self.sync_locks.setdefault(id(broker), asyncio.Lock()):
            self.recovery.check(account)
            generation = getattr(broker, "connection_generation", 0)
            if maintenance:
                # A concurrent sync temporarily sets stream_valid=False. Recheck *after*
                # taking the lock. Never coalesce explicit ownership/recovery checks.
                base = self.entry_bases.get(id(broker))
                if (base and base[0].get("connection_generation") == generation
                        and broker.healthy and broker.account_stream_valid
                        and not self.recovery.state(account) and account not in self.callback_faults):
                    return base[0]
            cached = self.sync_cache.get(id(broker))
            if (
                not force
                and cached
                and cached[0] == generation
                and cached[1].get("connection_generation", generation) == generation
                and (self.journal.clock() - datetime.fromisoformat(cached[1]["at"])).total_seconds()
                < 1
            ):
                return cached[1]
            value = await self._sync_fresh(broker, account)
            self.sync_cache[id(broker)] = (value.get("connection_generation", generation), value)
            return value

    async def _sync_fresh(self, broker: Any, account: Any) -> Any:
        with self.repository.transaction(write=False) as db:
            fill_start = db.execute('SELECT COALESCE(MAX(rowid),0) FROM te_fills').fetchone()[0]
            adjust_start = db.execute('SELECT COALESCE(MAX(rowid),0) FROM te_lot_adjustments').fetchone()[0]
        sync_started = self.journal.clock()
        recovering = self.recovery.state(account)
        value = await asyncio.to_thread(broker.sync)
        source = value.get("connection_generation", getattr(broker, "connection_generation", 0))
        value['ownership_fill_start'] = fill_start
        value['ownership_adjust_start'] = adjust_start
        with self.repository.transaction(write=False) as db:
            watermark = db.execute("SELECT COALESCE(MAX(id),0) FROM te_events").fetchone()[0]
        await self.wait_watermark(watermark)
        if source != getattr(broker, "connection_generation", 0):
            raise SnapshotChanged("SYNC_GENERATION_LOST")
        if stages := value.get("stage_seconds"):
            import logging
            logging.getLogger("doxagent.trade_execution.ibkr_session").info(
                "v2_sync gen=%s phases_s=%s", value.get("connection_generation"), stages
            )
        if fill_start and value.get("portfolio"):
            with self.repository.transaction(write=False) as db:
                value["coverage"] = self.repository.coverage(db, account, value)
        proof = value.pop("_order_proof", None)
        payload = json.dumps(value)
        if proof is not None:
            value["_order_proof"] = proof

        def save_sync():
            with self.repository.transaction(operation="sync.save") as db:
                db.execute("INSERT OR REPLACE INTO te_sync_state VALUES(?,?)", (account, payload))

        epoch = self.entry_risks.get(account, 0)
        try:
            save_sync()
        except Exception as exc:
            if not storage_busy(exc):
                raise
            # Retain the snapshot's original risk epoch across the off-loop write.
            await asyncio.to_thread(save_sync)
            if epoch != self.entry_risks.get(account, 0):
                raise SnapshotChanged("ACCOUNT_CHANGED_DURING_SYNC") from exc
        if source != getattr(broker, "connection_generation", 0):
            raise SnapshotChanged("SYNC_GENERATION_LOST")
        if (recovering and value.get("complete") and account not in self.callback_faults
                and getattr(broker, "healthy", True) and self.recovery.state(account) is recovering):
            self.recovery.success(account)
        self.entry_bases[id(broker)] = (value, epoch, sync_started)
        self.sync_successes[account] = self.sync_successes.get(account, 0) + 1
        return value

    async def entry_snapshot(self, broker, job, *, final=False):
        account = job["account"]
        if not getattr(broker, "resident_account", False):
            return await self._sync(broker, account)
        execution = self.repository.require("executions", job["execution_id"])
        hedge = (job.get("role") == "HEDGE" and job.get("execution_version") == 2
                 and execution.get("account_type") == "MARGIN" and execution.get("main_finished_at")
                 and not job.get("entry", {}).get("effective_qty") and not final)
        if (job.get("role", "MAIN") != "MAIN" and not hedge) or execution.get("allocation_policy_version") not in (
            3,
            4,
        ):
            return await self._sync(broker, account)
        recent = []
        if not hedge:
            recent = self.recent_intents.get(account)
            if recent is None:
                with self.repository.transaction(write=False) as db:
                    rows = db.execute(
                        "SELECT id,json_extract(payload,'$.intent.released_at'),json_extract(payload,'$.created_at') FROM te_executions WHERE account=? ORDER BY COALESCE(json_extract(payload,'$.intent.released_at'),json_extract(payload,'$.created_at')) DESC LIMIT 2",
                        (account,),
                    ).fetchall()
                recent = self.recent_intents[account] = sorted(
                    [(r[0], datetime.fromisoformat(r[1] or r[2])) for r in rows],
                    key=lambda x:x[1], reverse=True)[:2]
            identity = execution["id"]
            stamp = datetime.fromisoformat(execution["intent"].get("released_at") or execution["created_at"])
            recent = sorted({i:t for i,t in recent + [(identity,stamp)]}.items(), key=lambda x:x[1], reverse=True)[:2]
            self.recent_intents[account] = recent
        async with self.sync_locks.setdefault(id(broker), asyncio.Lock()):
            self.recovery.check(account)
            with self.repository.transaction(write=False) as db:
                watermark = db.execute("SELECT COALESCE(MAX(id),0) FROM te_events").fetchone()[0]
            await self.wait_watermark(watermark)
            base = self.entry_bases.get(id(broker))
            stream = broker.resident_snapshot()
            other = max((t for i,t in recent if i != identity and (self.journal.clock()-t).total_seconds() < 180), default=None)
            valid = (base and stream and not self.recovery.state(account)
                     and (not hedge or (base[0].get("complete") and account not in self.callback_faults))
                     and base[0].get("connection_generation") == stream["connection_generation"]
                     and (not final or base[1] == self.entry_risks.get(account, 0))
                     and (not final or
                          {str(k):str(v) for k,v in base[0]["positions"].items() if decimal(v)}
                          == {str(k):str(v) for k,v in stream["positions"].items() if decimal(v)})
                     and (not final or other is None or base[2] >= other))
            if valid:
                try:
                    account_funds(stream)
                except ValueError:
                    valid = False
            if not valid:
                value = await self._sync_fresh(broker, account)
                self.sync_cache[id(broker)] = (value.get("connection_generation", getattr(broker, "connection_generation", 0)), value)
                return value
            return dict(base[0], **stream, source="STREAM", base_at=base[0]["at"], history_complete=False)

    async def capture_ready_cycles(self, revisions: list[str]) -> None:
        """Record the next equity as soon as all old owned positions and orders settle."""
        accounts: set[str] = set()
        for revision in revisions:
            profile = self.repository.profile(revision)
            account = profile.expected_account_id
            if account in accounts:
                continue
            accounts.add(account)
            if self.recovery.state(account):
                continue
            cycle_id = self.cycle_id(profile)
            with self.repository.transaction(write=False) as db:
                existing = db.execute(
                    "SELECT 1 FROM te_account_cycles WHERE account=? AND environment=? "
                    "AND cycle_id=? AND status='ACTIVE'",
                    (account, profile.environment, cycle_id),
                ).fetchone()
                if existing:
                    continue
                outstanding = db.execute(
                    "SELECT 1 FROM te_attempts WHERE account=? AND state NOT IN "
                    "('SETTLED','NOT_SENT') LIMIT 1",
                    (account,),
                ).fetchone()
                open_lot = db.execute(
                    "SELECT 1 FROM te_lots WHERE account=? AND "
                    "CAST(json_extract(payload,'$.remaining_qty') AS REAL)>0 LIMIT 1", (account,)
                ).fetchone()
            if outstanding or open_lot:
                continue
            async with self.account_locks.setdefault(account, asyncio.Lock()):
                try:
                    broker = self.broker(revision)
                    await asyncio.to_thread(broker.connect)
                    sync = await self._sync(broker, account)
                    if cycle_id != self.cycle_id(profile):
                        continue
                    await self.cycle_for_entry(
                        account,
                        profile.environment,
                        cycle_id,
                        sync,
                        profile.strategy.min_entry_notional_ratio,
                        profile_revision=revision,
                    )
                except Exception as exc:
                    if transient(exc):
                        self.recovery.fail(account, exc)
                    with self.repository.transaction(operation="cycle.gap") as db:
                        from .capital import put
                        put(db, "execution_cycle_capture", account, {"cycle_id": cycle_id, "error": str(exc)})

    async def cycle_for_entry(self, *args, **kwargs):
        # Isolated reader closes its snapshot before yielding back to ledger mutation.
        value = await asyncio.to_thread(self.repository.cycle_for_entry_read, *args, **kwargs)
        if value is not None:
            return value
        return self.repository.cycle_for_entry(*args, **kwargs)

    def cycle_id(self, profile):
        if profile.account_type == "CASH":
            return "cash:" + semantic_day(self.journal.clock()).isoformat()
        return "margin:" + self.sessions.cycle_id(
            self.journal.clock(), profile.strategy.exit_offset_minutes
        )

    async def _prepare_streams(self, reader, job, execution, strategy, direction):
        """Only request L1. No early book admission, sizing or writer operations."""
        now = self.journal.clock()
        venue = self.sessions.market_venue(now)
        if venue == "CLOSED":
            return
        owner = "prepare:" + job["id"]
        leases = self.preparing[job["id"]] = []
        legs = [(job.get("traded_ticker", job["ticker"]),
                 job.get("side") or ("BUY" if direction == "LONG" else "SELL"), True)]
        if job.get("role", "MAIN") == "MAIN" and not execution.get("budget_usd"):
            legs.extend((leg["traded_ticker"], leg["side"], False)
                        for leg in execution.get("legs", []) if leg["role"] == "HEDGE")

        async def start(symbol, side, main):
            try:
                contract = await read_io(reader.contract, symbol, venue)
                session = self.sessions.classify(self.journal.clock(), contract)
                if session == "CLOSED":
                    return
                leases.append((reader, contract, owner))
                await read_io(reader.watch_quote, contract, owner, side=side,
                                        strategy=strategy, both=(main and session != "RTH"
                                                                 and not job.get("entry_book_passed_at")))
            except (ValueError, RuntimeError, TimeoutError):
                pass  # Authoritative checks and diagnostics stay at the normal call site.

        await asyncio.gather(*(start(*leg) for leg in legs))

    def visible_order(self, account, event):
        """Protect external book users from visible non-strategy orders too."""
        if not event.get("perm_id"):
            return
        key = (account, event["perm_id"])
        if event.get("status") in {"Filled", "ApiCancelled", "Cancelled"}:
            previous = self.own.pop(key, None)
            if previous:
                cid, field, prices = previous
                self.retired[cid, field] = (
                    time.time(),
                    prices | self.retired.get((cid, field), (0, set()))[1],
                )
            return
        if (
            not event.get("con_id")
            or event.get("side") not in {"BUY", "SELL"}
            or event.get("order_type") != "LMT"
        ):
            return
        try:
            price = decimal(event["price"])
        except (KeyError, ValueError, ArithmeticError):
            return
        if price > 0:
            self.own[key] = (event["con_id"], "bid" if event["side"] == "BUY" else "ask", {price})

    def external_book(self, cid, quote, *, observe_only=False):
        """Mask all possible versions, including retired prices until a new side tick."""
        if not quote:
            return {}
        result = quote.copy()
        for contract, field, prices in self.own.values():
            if contract == cid and result.get(field) and decimal(result[field]) in prices:
                result[field + "_pending"] = True
                result["masked"] = field
        for field in ("bid", "ask"):
            k = (cid, field)
            if k in self.retired:
                stamp, prices = self.retired[k]
                received = result.get(field + "_received_at", 0)
                if result.get(field + "_both_after", received) > stamp:
                    if not observe_only:
                        self.retired.pop(k)
                elif received <= stamp and result.get(field) and decimal(result[field]) in prices:
                    result[field + "_pending"] = True
                    result["masked"] = field
        return result

    def remember_order(self, a):
        from .order_control import versions

        cid = a["contract"]["con_id"]
        field = "bid" if a["side"] == "BUY" else "ask"
        if not a.get("limit_price"):
            return
        prices = set(versions(a)) or {decimal(a["limit_price"])}
        if capped := a.get("price_cap") or a.get("cap_hint"):
            prices.add(decimal(capped))
        old = self.own.pop(a["id"], (cid, field, set()))[2]
        if a["state"] not in ("SETTLED", "NOT_SENT"):
            self.own[a["id"]] = (cid, field, prices)
            old = old - prices
        if old:
            # A fresh external tick can arrive while terminal persistence is
            # waiting for SQLite. Do not require yet another change at that price.
            after = (a.get("terminal_evidence") or {}).get("received_at") or time.time()
            stamp, previous = self.retired.get((cid, field), (0, set()))
            self.retired[cid, field] = (max(after, stamp), old | previous)

    def release_target(self, identity):
        self.waiting_events.pop(identity, None)
        ctx = self.targets.pop(identity, None)
        if not ctx:
            return
        ctx["closed"] = True
        if watchers := ctx.pop("position_watch", None):
            watchers.pop(identity, None)
            if not watchers:
                ctx["broker"].position_wakes.pop(ctx["contract"]["con_id"], None)
        if timer := ctx.get("timer"):
            timer.cancel()
        for reader, c, owner in ctx["leases"]:
            reader.release_quote(c, owner)
        if task := ctx.get("task"):
            if task.done() and not task.cancelled():
                task.exception()

    def schedule(self, ctx, delay):
        if not hasattr(self, "dispatch"):
            return
        loop = asyncio.get_running_loop()
        when = loop.time() + max(0, delay)
        if timer := ctx.get("timer"):
            if timer.when() <= when and timer.when() > loop.time():
                return
            timer.cancel()
        ctx["timer"] = loop.call_at(when, self.dispatch, ctx["job"])

    async def launch(self, ctx, kind, coro):
        """A worker yields its scheduler key during all remote waits."""
        if not hasattr(self, "dispatch"):
            ctx[kind] = await coro
            return True
        task = asyncio.create_task(coro)
        ctx.update(task=task, kind=kind)

        def ready(t):
            if self.targets.get(ctx["job"]["id"]) is ctx:
                self.dispatch(ctx["job"])
            elif not t.cancelled():
                t.exception()

        task.add_done_callback(ready)
        return False

    def market_wake(self, ctx):
        ctx["notified"] = False
        if ctx.get("closed") or ctx.get("cancel") or not ctx.get("rules"):
            return
        # Tick wake-ups never read SQLite. The normal 200 ms scan also observes
        # account/lock changes that do not come from the quote stream.
        job = ctx["job"]
        quote = ctx.get("tick") or {}
        signature = tuple(
            quote.get(k)
            for k in (
                "bid",
                "ask",
                "halted",
                "error",
                "market_data_type",
                "bid_pending",
                "ask_pending",
                "unpaired",
                "generation",
            )
        )
        # A zero-to-positive size transition or the first post-cancel
        # observation matters even if the displayed prices did not change.
        signature += tuple(quote.get(k) in (None, 0, "0", "0.0") for k in ("bid_size", "ask_size"))
        if signature == ctx.get("tick_signature") and not ctx.get("observe_after"):
            return
        ctx["tick_signature"] = signature
        if (
            not ctx.get("after")
            and (ctx.get("frozen_anchor") or {}).get("status") == "NO_PRICE_AT_CUT"
            and ctx.get("reader")
            and ctx.get("contract")
        ):
            ctx["after"] = target_execution.target_quote(
                self, ctx, ctx["profile"], self.journal.clock()
            )[2]
        if ctx.get("task") or ctx.get("waiting_echo"):
            return
        self.dispatch(job)

    async def _step(self, job: Any) -> Any:
        if job.get("execution_version") == 2 and job["leg"] == "ENTRY":
            # Wait once for a busy writer before recomputing a new order. Active
            # orders (including urgent withdrawals) never join this queue.
            ctx = self.targets.get(job["id"])
            if ctx and hasattr(self, "dispatch") and not job.get("exit_requested_at"):
                watermark = self.repository.event_heads.get(job["account"], 0)
                if self.cursor < watermark:
                    self.waiting_events[job["id"]] = watermark
                    return
            if ctx and hasattr(self, "dispatch") and (
                ctx.get("auth") or ctx.get("kind") == "auth" and ctx["task"].done()
            ):
                lane = self.issue.get(id(ctx["broker"]))
                if lane and lane.locked():
                    async with lane:
                        job = self.repository.require("jobs", job["id"])
                        if job["state"] in {"DONE", "FAILED", "WAIT_MAIN"}:
                            self.release_target(job["id"])
                            return
                        return await target_execution.advance_v2(self, job, issuing=True)
            return await target_execution.advance_v2(self, job)
        repo = self.repository
        if not self.repository.fast_loop:
            self.drain_events()
        groups.advance(repo, job["execution_id"])
        execution = repo.require("executions", job["execution_id"])
        job = repo.require("jobs", job["id"])
        if job["state"] in {"WAIT_MAIN", "DONE", "FAILED"}:
            return
        profile = repo.profile(execution["profile_revision"])
        strategy = profile.strategy
        entry = job["leg"] == "ENTRY"
        if entry and execution.get("ownership_version") != 2 and not job.get("entry_abandoned_at"):
            job = repo.update_job(
                job,
                entry_abandoned_at=self.journal.clock().isoformat(),
                entry_abandon_reason="HISTORICAL_ENTRY_RETIRED",
            )
        if entry:
            from doxagent.exit_strategy.repository import entry_blocked

            with self.repository.transaction(write=False) as db:
                closing = entry_blocked(db, job["account"], job["ticker"])
            from .configuration import active_in

            with repo.transaction(write=False) as db:
                active_config = active_in(db, job["ticker"])
                from .opposite_exit import LOCKED, entry_lock

                cycle_locked = entry_lock(db, execution)
            blocked = groups.entry_block_reason(
                execution,
                job,
                self.journal.clock(),
                active_config["configuration"] if active_config else None,
            )
            if cycle_locked:
                blocked = LOCKED
            if blocked == "BANNED_TRADE_DAY" or (
                blocked == LOCKED and not job.get("entry_abandoned_at")
            ):
                job = repo.update_job(
                    job,
                    entry_abandoned_at=self.journal.clock().isoformat(),
                    entry_abandon_reason=blocked,
                )
            if (closing or blocked == "POSITION_EXIT_REQUESTED") and not job.get(
                "exit_requested_at"
            ):
                job = repo.update_job(job, exit_requested_at=self.journal.clock().isoformat())
        direction = execution["intent"]["trade"]["decision"]
        attempts = [
            a
            for a in repo.attempts(job["id"])
            if a["generation"] == job.get("generation", 0) and a["state"] != "NOT_SENT"
        ]
        if (
            not attempts
            and entry
            and not (profile.long_enabled if direction == "LONG" else profile.short_enabled)
        ):
            repo.finish(job, "DIRECTION_DISABLED", disabled=True)
            return
        if (
            not attempts
            and entry
            and self.journal.clock() >= datetime.fromisoformat(execution["intent"]["expires_at"])
        ):
            repo.finish(job, "EXPIRED_SEMANTIC_DAY")
            return
        broker = self.broker(execution["profile_revision"])
        watch = self.quote_watches.get(job["id"])
        if (
            entry
            and not attempts
            and watch
            and job.get("entry_book_started_at")
            and not job.get("entry_book_passed_at")
            and not job.get("entry_abandoned_at")
            and not job.get("exit_requested_at")
            and not self.recovery.state(job["account"])
        ):
            observed_contract = watch[1]
            if self.sessions.classify(self.journal.clock(), observed_contract) not in {
                "RTH",
                "CLOSED",
            }:
                side = job.get("side") or ("BUY" if direction == "LONG" else "SELL")
                if not await self._entry_book_gate(job, observed_contract, side, strategy):
                    return
                job = repo.require("jobs", job["id"])
        # Observe working ENTRY from streaming callbacks each second. Cancellation
        # and terminal confirmation still return to the full reconciliation path.
        if entry and attempts:
            job = repo.require("jobs", job["id"])
            active = next(
                (
                    a
                    for a in reversed(repo.attempts(job["id"]))
                    if a["state"] not in {"SETTLED", "NOT_SENT"}
                ),
                None,
            )
            if (
                active
                and active["state"] == "WORKING"
                and active.get("broker_seen")
                and active.get("broker_status") not in TERMINAL_ORDERS
                and getattr(broker, "healthy", True)
                and not self.recovery.state(job["account"])
                and not job.get("entry_abandoned_at")
                and not job.get("exit_requested_at")
                and self.journal.clock() < datetime.fromisoformat(execution["intent"]["expires_at"])
                and (not job.get("cycle_id") or job["cycle_id"] == self.cycle_id(profile))
            ):
                await self._advance_order(job, active, broker, False)
                return

        async def account_snapshot():
            await asyncio.to_thread(broker.connect)
            if attempts:
                return await self._sync(broker, job["account"], force=True)
            return await self.entry_snapshot(broker, job)

        reader = self.data_readers.get("shared")
        writer_contracts = {}
        writer_tasks = {}
        tasks = self.preparation_tasks[job['id']] = []
        def preparing(coroutine):
            task = asyncio.create_task(coroutine)
            tasks.append(task)
            return task
        streams = None
        if (reader and entry and not attempts
                and not job.get("entry_abandoned_at") and not job.get("exit_requested_at")
                and not self.recovery.state(job["account"])):
            venue = self.sessions.venue(self.journal.clock())
            symbols = [job.get("traded_ticker", job["ticker"])]
            if job.get("role", "MAIN") == "MAIN":
                symbols.extend(leg["traded_ticker"] for leg in execution.get("legs", []) if leg["role"] == "HEDGE")
            async def qualify(symbol):
                try:
                    writer_contracts[symbol] = await read_io(broker.contract, symbol, venue)
                except (ValueError, RuntimeError, TimeoutError):
                    pass  # The authoritative demand boundary preserves its diagnostics.
            streams = preparing(self._prepare_streams(reader, job, execution, strategy, direction))
            writer_tasks = {symbol: preparing(qualify(symbol)) for symbol in dict.fromkeys(symbols)}
            sync, qualified = await asyncio.gather(account_snapshot(), writer_tasks[symbols[0]], return_exceptions=True)
            if isinstance(sync, BaseException):
                raise sync
            if isinstance(qualified, BaseException):
                raise qualified
        else:
            sync = await account_snapshot()
        job = repo.require("jobs", job["id"])
        attempts = [
            a
            for a in repo.attempts(job["id"])
            if a["generation"] == job.get("generation", 0) and a["state"] != "NOT_SENT"
        ]
        now = self.journal.clock()
        cycle_ended = bool(
            entry and job.get("cycle_id") and job["cycle_id"] != self.cycle_id(profile)
        )
        expired = entry and (
            now >= datetime.fromisoformat(execution["intent"]["expires_at"])
            or cycle_ended
            or bool(job.get("entry_abandoned_at"))
            or bool(job.get("exit_requested_at"))
        )
        active = next((a for a in reversed(attempts) if a["state"] != "SETTLED"), None)
        if active:
            await self._advance_order(
                job,
                active,
                broker,
                expired,
                job.get("entry_abandon_reason", ENTRY_ABANDONED)
                if job.get("entry_abandoned_at")
                else "POSITION_EXIT_REQUESTED"
                if job.get("exit_requested_at")
                else "CYCLE_CLOSED"
                if cycle_ended
                else "EXPIRED_SEMANTIC_DAY",
                snapshot=sync,
            )
            return
        if not entry and attempts:
            # Recover a pre-upgrade SETTLED / ACTIVE split without issuing a new ID.
            last = attempts[-1]
            if last.get("rejection") or last.get("broker_status") in {"Inactive", "Rejected"}:
                repo.settle_exit(job, last, self._rejection_reason(last), now)
                return
        if expired:
            repo.finish(
                job,
                job.get("entry_abandon_reason", ENTRY_ABANDONED)
                if job.get("entry_abandoned_at")
                else "POSITION_EXIT_REQUESTED"
                if job.get("exit_requested_at")
                else "CYCLE_CLOSED"
                if cycle_ended
                else "EXPIRED_SEMANTIC_DAY",
            )
            return
        cycle = None
        if entry:
            try:
                cycle = await self.cycle_for_entry(
                    job["account"],
                    profile.environment,
                    self.cycle_id(profile),
                    sync,
                    strategy.min_entry_notional_ratio,
                    profile_revision=execution["profile_revision"],
                )
            except ValueError as exc:
                repo.update_job(job, state="WAIT_QUOTE", delay=10, error=str(exc))
                return
            if cycle is None:
                repo.update_job(job, state="WAIT_QUOTE", delay=60, error="WAIT_CYCLE_EQUITY")
                return
        if entry and len(attempts) >= 3:
            repo.finish(job, "RETRY_BUDGET_EXHAUSTED")
            return
        if job["state"] == "DONE":
            return
        lot = repo.get("lots", job.get("leg_id", job["execution_id"]))
        if not entry and (not lot or lot["remaining_qty"] == 0):
            repo.finish(job, "NO_OWNED_POSITION", complete=True)
            return
        # An unresolved order for this contract must settle before an exit or another entry.
        with self.repository.transaction(write=False) as db:
            busy = db.execute(
                "SELECT 1 FROM te_attempts a JOIN te_jobs j ON a.job_id=j.id "
                "WHERE j.account=? AND "
                "COALESCE(json_extract(j.payload,'$.traded_ticker'),j.ticker)=? "
                "AND a.state NOT IN ('SETTLED','NOT_SENT')",
                (job["account"], job.get("traded_ticker", job["ticker"])),
            ).fetchone()
        if busy:
            repo.update_job(job, delay=1)
            return
        venue = self.sessions.venue(now)
        try:
            contract = writer_contracts.get(job.get("traded_ticker", job["ticker"]))
            if contract is None or contract['exchange'] != venue:
                contract = await asyncio.to_thread(
                    broker.contract, job.get("traded_ticker", job["ticker"]), venue)
            session = self.sessions.classify(now, contract)
        except ValueError:
            contract, session = None, 'CLOSED'
        if session == "CLOSED":
            alternate = "EARLY" if venue == "SMART" else "SMART"
            try:
                other = await asyncio.to_thread(
                    broker.contract, job.get("traded_ticker", job["ticker"]), alternate
                )
                other_session = self.sessions.classify(now, other)
                if other_session != "CLOSED":
                    venue, contract, session = alternate, other, other_session
            except (ValueError, RuntimeError, TimeoutError):
                pass  # Unsupported alternate venue does not make a closed market tradable.
        if session == "CLOSED":
            self._wait_session(job, now)
            return
        self._position_check(job, contract, sync)
        kind = order_type(
            attempts,
            session,
            job["leg"],
        )
        if kind is None:
            repo.finish(job, "RETRY_BUDGET_EXHAUSTED")
            return
        if entry:
            side = job.get("side") or ("BUY" if direction == "LONG" else "SELL")
        else:
            assert lot is not None
            side = "SELL" if lot["sign"] > 0 else "BUY"
        main_rules = preparing(read_io(broker.market_rules, contract)) if kind == "LMT" else None
        if entry and not attempts and session != "RTH":
            if not await self._entry_book_gate(job, contract, side, strategy):
                return
            job = repo.require("jobs", job["id"])
        peer_contracts = {}
        if entry and job.get('role', 'MAIN') == 'MAIN':
            # Admission is for a whole main/hedge group. Never open a naked
            # main leg merely because its ETF cannot trade the EARLY venue.
            for leg in execution.get('legs', []):
                if leg['role'] != 'HEDGE':
                    continue
                try:
                    if leg['traded_ticker'] in writer_tasks:
                        await writer_tasks[leg['traded_ticker']]
                    hedge_contract = writer_contracts.get(leg['traded_ticker'])
                    if hedge_contract is None or hedge_contract['exchange'] != venue:
                        hedge_contract = await asyncio.to_thread(broker.contract, leg['traded_ticker'], venue)
                    hedge_session = self.sessions.classify(now, hedge_contract)
                    peer_contracts[leg['traded_ticker']] = hedge_contract
                except ValueError:
                    hedge_session = 'CLOSED'
                if hedge_session == 'CLOSED':
                    self._wait_session(job, now)
                    return
        quote_broker = self.market_data(profile, execution["profile_revision"])
        quote_contract = next((c for r, c, _ in self.preparing.get(job['id'], ())
                               if r is quote_broker and c['symbol'] == job.get('traded_ticker', job['ticker'])
                               and c['exchange'] == venue), None)
        if quote_contract is None:
            quote_contract = await asyncio.to_thread(
                quote_broker.contract, job.get("traded_ticker", job["ticker"]), venue)
        if quote_contract["con_id"] != contract["con_id"]:
            raise ValueError("QUOTE_CONTRACT_MISMATCH")
        rules = await main_rules if main_rules is not None else []
        strict_hold = not entry and self.hold_extended(execution, job, session, now)
        quote_kwargs = {"strategy": strategy}
        from .market_data import ReadOnlyQuotes

        if (isinstance(quote_broker, ReadOnlyQuotes)
                and (strict_hold or (execution.get("manual_exit_pricing") or {}).get("mode") == "MIDPOINT")):
            quote_kwargs["both"] = True
        independent = execution.get("allocation_policy_version") == 3
        hedge_plan = None
        if entry and cycle:
            if job.get("role", "MAIN") == "MAIN" and not execution.get("budget_usd"):
                hedge = next(
                    (leg for leg in execution.get("legs", []) if leg["role"] == "HEDGE"), None
                )
                if hedge:
                    if streams is not None:
                        await streams
                    hedge_contract = next((c for r, c, _ in self.preparing.get(job['id'], ())
                                           if r is quote_broker and c['symbol'] == hedge['traded_ticker']
                                           and c['exchange'] == venue), None)
                    if hedge_contract is None:
                        hedge_contract = await asyncio.to_thread(quote_broker.contract, hedge['traded_ticker'], venue)
                    if hedge_contract['con_id'] != peer_contracts[hedge['traded_ticker']]['con_id']:
                        raise ValueError('HEDGE_QUOTE_CONTRACT_MISMATCH')
                    hedge_rules_task = preparing(read_io(broker.market_rules, hedge_contract))
                    try:
                        hedge_quote = None
                        if isinstance(quote_broker, ReadOnlyQuotes):
                            hedge_quote = quote_broker.pricing_snapshot(
                                hedge_contract, hedge["side"], strategy=strategy
                            )
                        if hedge_quote is None:
                            hedge_quote = await asyncio.to_thread(
                                quote_broker.quote, hedge_contract, hedge["side"], strategy=strategy
                            )
                        reference = decimal(hedge_quote["ask" if hedge["side"] == "BUY" else "bid"])
                        source = "LIVE_QUOTE"
                    except (ValueError, RuntimeError, TimeoutError):
                        if session == 'EARLY':
                            repo.update_job(job, state='WAIT_QUOTE', delay=1,
                                            error='HEDGE_CURRENT_QUOTE_UNAVAILABLE')
                            return
                        # Reference sizes the plan; HEDGE execution requires a fresh quote.
                        bars = await asyncio.to_thread(quote_broker.planning_bars, hedge_contract)
                        if not bars:
                            raise ValueError("HEDGE_PLANNING_PRICE_UNAVAILABLE") from None
                        reference = decimal(bars[-1]["close"])
                        source = "HISTORICAL_CLOSE"
                    hedge_rules = await hedge_rules_task
                    planned = price_and_quantity(
                        side=hedge["side"],
                        kind="LMT",
                        retry=False,
                        session=session,
                        quote={"bid": str(reference), "ask": str(reference)},
                        rules=hedge_rules,
                        strategy=strategy,
                        remaining_notional=decimal(cycle["equity"]),
                    )
                    if independent and hedge["side"] == "SELL":
                        planned["sizing_price"] = str(
                            max(decimal(planned["sizing_price"]), reference)
                        )
                    hedge_plan = dict(
                        contract=hedge_contract,
                        sizing_price=planned["sizing_price"],
                        source=source,
                        at=self.journal.clock().isoformat(),
                    )
        quote = None
        keep_watch = False
        if entry:
            # Re-sample the live stream after qualification and rules, including
            # retries. The owner keeps continuity; the old order's price is not reused.
            watch = self.quote_watches.get(job["id"])
            if watch:
                try:
                    if (
                        watch[0] is quote_broker and isinstance(quote_broker, ReadOnlyQuotes)
                        and watch[1]["con_id"] == quote_contract["con_id"]
                        and watch[1]["exchange"] == quote_contract["exchange"]
                    ):
                        quote = quote_broker.pricing_snapshot(quote_contract, side, **quote_kwargs)
                        keep_watch = True
                finally:
                    if not keep_watch:
                        self._release_watch(job["id"])
        if isinstance(quote_broker, ReadOnlyQuotes):
            watch = self.quote_watches.get(job['id'])
            leased = any(r is quote_broker and c['con_id'] == quote_contract['con_id']
                         and c['exchange'] == quote_contract['exchange']
                         for r, c, _ in self.preparing.get(job['id'], ()))
            if not leased and not (watch and watch[0] is quote_broker and watch[1] == quote_contract):
                await self._observe_quote(job, quote_contract, side, strategy, both=quote_kwargs.get('both', False))
        if quote is None and not attempts and isinstance(quote_broker, ReadOnlyQuotes):
            quote = quote_broker.pricing_snapshot(quote_contract, side, **quote_kwargs)
        if quote is None:
            quote = await asyncio.to_thread(quote_broker.quote, quote_contract, side, **quote_kwargs)
        # A quote request may straddle the RTH boundary. Recompute instead of sending old MKT rules.
        if self.sessions.classify(self.journal.clock(), contract) != session:
            repo.update_job(job, delay=0)
            return

        def build_order(quote):
            if not entry:
                quote = self.external_book(contract["con_id"], quote)
                if strict_hold and not self.hold_book_ready(quote, strategy):
                    repo.update_job(job, state="WAIT_QUOTE", delay=1, error="HOLD_BOOK_UNAVAILABLE")
                    return None
                if not valid_quote_side(quote, side, strategy.quote_max_age_seconds):
                    return None
            remaining = decimal(cycle["equity"]) if entry and cycle else None
            if entry and independent:
                remaining = decimal(
                    execution["hedge_hard_cap_usd"] if job.get("role") == "HEDGE"
                    else execution["main_limit_usd"]
                )
            if not entry and execution.get("manual_exit_pricing") is not None:
                override = manual_exit_parameters(
                    execution["manual_exit_pricing"], quote, side, rules,
                    strategy.quote_max_age_seconds,
                )
                if override is None:
                    repo.update_job(job, state="WAIT_QUOTE", delay=1,
                                    error="MANUAL_EXIT_BOOK_UNAVAILABLE")
                    return None
                parameters = dict(override, quantity=lot["remaining_qty"])
            else:
                parameters = price_and_quantity(
                    side=side,
                    kind=kind,
                    retry=bool(attempts),
                    session=session,
                    quote=quote,
                    rules=rules,
                    strategy=strategy,
                    remaining_notional=remaining if entry else None,
                    remaining_qty=lot["remaining_qty"] if lot else 0,
                )
            if entry and independent and side == "SELL":
                parameters["sizing_price"] = str(
                    max(decimal(parameters["sizing_price"]), decimal(quote["bid"]))
                )
            if parameters["quantity"] <= 0:
                repo.finish(job, "BELOW_ONE_SHARE", complete=bool(repo.fills(job["id"])))
                return None
            data = {
                **parameters,
                "contract": contract,
                "session": session,
                "side": side,
                "order_type": kind,
                "quote": quote,
                "number": len(attempts),
                "generation": job.get("generation", 0),
            }
            if hedge_plan:
                data["hedge_plan"] = hedge_plan
            return data

        if entry and cycle:
            async with self.account_locks.setdefault(job["account"], asyncio.Lock()):
                try:
                    sync = await self.entry_snapshot(broker, job, final=True)
                    self._position_check(job, contract, sync)
                except BaseException:
                    if keep_watch:
                        self._release_watch(job["id"])
                    raise
                # All network preparation has finished. Never wait for a quote under this lock.
                if keep_watch or any(
                    r is quote_broker and c["con_id"] == quote_contract["con_id"]
                    and c["exchange"] == quote_contract["exchange"]
                    for r, c, _ in self.preparing.get(job["id"], ())
                ):
                    latest = quote_broker.pricing_snapshot(quote_contract, side, **quote_kwargs)
                    if latest is None or self.sessions.classify(self.journal.clock(), contract) != session:
                        repo.update_job(job, state="WAIT_QUOTE", delay=0, error="FRESH_QUOTE_UNAVAILABLE")
                        return
                    quote = latest
                data = build_order(quote)
                if data is None:
                    return
                field = "ask" if side == "BUY" else "bid"
                side_stamp = quote.get(field + "_received_at", quote.get(field + "_at"))
                if (side_stamp and not quote.get("_continuous")
                        and time.time() - side_stamp > strategy.quote_max_age_seconds):
                    repo.update_job(
                        job, state="WAIT_QUOTE", delay=0, error="FRESH_QUOTE_UNAVAILABLE"
                    )
                    return
                # A submit with no broker acknowledgement can already consume funds.
                with self.repository.transaction(write=False) as db:
                    unknown = db.execute(
                        "SELECT 1 FROM te_attempts a JOIN te_jobs j ON a.job_id=j.id "
                        "WHERE a.account=? AND j.leg='ENTRY' "
                        "AND a.state IN ('SUBMITTING','WORKING') "
                        "AND json_extract(a.payload,'$.broker_seen') IS NOT 1 LIMIT 1",
                        (job["account"],),
                    ).fetchone()
                if unknown:
                    repo.update_job(
                        job, state="RECONCILE_REQUIRED", delay=10, error="BROKER_SUBMIT_UNCONFIRMED"
                    )
                    return
                merged_preview = execution.get("allocation_policy_version") == 3
                what_if_id = None if merged_preview else repo.allocate_order_id(
                    job["account"], broker.profile.client_id, broker.next_id)
                attempt, reason = repo.reserve_attempt(
                    job, data, cycle, broker.next_id if merged_preview else what_if_id + 1,
                    broker.profile.client_id, sync["at"], allocate_preview=merged_preview)
                if attempt and merged_preview:
                    what_if_id = attempt.pop("_preview_id")
                if attempt is None:
                    if reason in {
                        "PORTFOLIO_CAPACITY_EXHAUSTED",
                        "TICKER_ACTIVE_GROUP",
                        "NO_VALID_INTEGER_COMBINATION",
                        "HEDGE_UNREPRESENTABLE_AFTER_PARTIAL",
                        "HEDGE_ABOVE_RATIO_LIMIT",
                        "POSITION_EXIT_REQUESTED",
                        "HEDGE_TARGET_SATISFIED",
                    }:
                        repo.finish(job, reason, complete=reason == "HEDGE_TARGET_SATISFIED")
                    else:
                        repo.update_job(job, state="WAIT_QUOTE", delay=10, error=reason)
                    return
                if profile.account_type == "CASH":
                    await self._submit_prepared(
                        repo, job, execution, broker, strategy, attempt, entry
                    )
                    return
                preview_risk = self.entry_risks.get(job["account"], 0)
                preview_generation = getattr(broker, "connection_generation", 0)
                context = attempt.pop("_short_context", None)
                reduction = None
                decision = {"attempt_id": attempt["id"]}
                try:
                    funds = account_funds(sync)
                    from doxagent.w3_timing import mark
                    mark("execution.preview.reserve_committed", attempt_id=attempt["id"])
                    preview = await self.legacy_preview(
                        broker,
                        contract,
                        what_if_id,
                        side=side,
                        price=attempt["limit_price"],
                        quantity=attempt["quantity"],
                        order_type=kind,
                        session=session,
                    )
                    mark("execution.what_if.resumed", attempt_id=attempt["id"])
                    change = validated_margin_change(preview)
                    decision["what_if"] = preview
                    if context and change > decimal(context[0]["short_margin_threshold_usd"]):
                        from .independent_budget import downsize_short

                        reduction, quantity, reason = downsize_short(
                            attempt, *context, strategy.min_entry_notional_ratio
                        )
                        decision.update(
                            original_quantity=attempt["quantity"],
                            proposed_quantity=0 if reason else quantity,
                            original_cap=context[0]["plan"]["main_cap"],
                            reduced_cap=reduction["plan"]["main_cap"],
                        )
                        if reason:
                            decision["reason"] = reason
                        else:
                            if quantity != attempt["quantity"]:
                                change = change * quantity / attempt["quantity"]
                            decision.update(margin_used=str(change),
                                            estimated=quantity != attempt["quantity"])
                    if not decision.get("reason"):
                        try:
                            after, look_ahead = funds_after(funds, change, decimal(cycle["equity"]))
                        except ValueError as exc:
                            if not reduction or str(exc) != "INSUFFICIENT_MARGIN":
                                raise
                            decision["reason"] = str(exc)
                        else:
                            decision.update(
                                available_after=str(after),
                                look_ahead_after=str(look_ahead),
                                buffer=str(decimal(cycle["equity"]) / 5),
                            )
                except Exception as exc:
                    detail = str(exc).lower()
                    reason = (
                        "INSUFFICIENT_MARGIN"
                        if target_execution.margin_denial(detail)
                        else "MARGIN_CHECK_UNAVAILABLE"
                    )
                    with repo.transaction() as db:
                        repo.void_prepared_attempt(attempt, db=db)
                        repo._event_in(
                            db,
                            job["account"],
                            "margin_decision",
                            {
                                "attempt_id": attempt["id"],
                                "reason": reason,
                                "detail": str(exc),
                            },
                        )
                        if reason == "INSUFFICIENT_MARGIN":
                            repo.finish(job, reason, db=db)
                        elif not transient(exc):
                            repo.update_job(
                                repo.require("jobs", job["id"], db=db),
                                state="WAIT_QUOTE",
                                delay=10,
                                error=reason,
                                db=db,
                            )
                    if reason != "INSUFFICIENT_MARGIN" and transient(exc):
                        raise
                    return
                mark("execution.preview.calculated", attempt_id=attempt["id"])
                if reduction and decision.get("reason"):
                    with repo.transaction() as db:
                        updated = repo.apply_short_margin(attempt, context, reduction, decision, db=db)
                        if updated is not None:
                            repo.finish(job, decision["reason"], db=db)
                        else:
                            repo.void_prepared_attempt(attempt, if_prepared=True, db=db)
                    return
                if (getattr(broker, "resident_account", False)
                        and (not broker.healthy or not broker.account_stream_valid
                             or preview_generation != broker.connection_generation
                             or preview_risk != self.entry_risks.get(job["account"], 0))):
                    with repo.transaction() as db:
                        if reduction:
                            repo.apply_short_margin(attempt, context, reduction, decision, db=db)
                        else:
                            repo._event_in(db, job["account"], "margin_decision", decision)
                        repo.void_prepared_attempt(attempt, if_prepared=True, db=db)
                        repo.update_job(repo.require("jobs", job["id"], db=db), state="RECONCILE_REQUIRED", delay=0,
                                        error="ACCOUNT_CHANGED_DURING_PREVIEW", db=db)
                    return
                submitted = await self._submit_prepared(
                    repo, job, execution, broker, strategy, attempt, entry,
                    decision=decision, short=(context, reduction) if reduction else None,
                )
                if submitted:
                    await self._sync(broker, job["account"], force=True)
            return
        data = build_order(quote)
        if data is None:
            return
        next_id = repo.allocate_order_id(job["account"], broker.profile.client_id, broker.next_id)
        attempt = repo.prepare_attempt(job, data, next_id, broker.profile.client_id)
        await self._submit_prepared(repo, job, execution, broker, strategy, attempt, entry)

    @staticmethod
    def hold_book_ready(quote, strategy):
        # 1102 may retain the request id. Neither side may predate resubscription.
        return (entry_book_ready(quote, strategy.quote_max_age_seconds)
                and all(quote.get(side + "_received_mono", 0) >= quote.get("subscribed_mono", 0)
                        for side in ("bid", "ask")))

    @staticmethod
    def hold_extended(execution, job, session, now):
        return bool(execution.get("hold_freeze2") and session not in {"RTH", "CLOSED"}
                    and job.get("role", "MAIN") == "MAIN" and job["leg"] == "EXIT"
                    and job.get("exit_reason") in {"DYNAMIC_LOSS", "DYNAMIC_CATASTROPHE", "TRAILING_PROFIT"}
                    and not execution.get("manual_exit_pricing")
                    and job.get("hold_cutoff") and now < datetime.fromisoformat(job["hold_cutoff"]))

    async def _submit_prepared(self, repo, job, execution, broker, *args, **kwargs):
        async with self.issue.setdefault(id(broker), asyncio.Lock()):
            return await self._issue_prepared(repo, job, execution, broker, *args, **kwargs)

    async def legacy_preview(self, broker, c, number, **kwargs):
        if not isinstance(broker, IbkrSession):
            return await read_io(broker.what_if, c, number, **kwargs)
        async with self.issue.setdefault(id(broker), asyncio.Lock()):
            if number <= broker.last_issued:
                number = self.repository.allocate_order_id(
                    broker.profile.expected_account_id,
                    broker.profile.client_id,
                    broker.last_issued + 1,
                )
            request = await read_io(broker.start_preview, c, number, **kwargs)
        return await read_io(broker.await_preview, request)

    async def _issue_prepared(
        self,
        repo: ExecutionRepository,
        job: Any,
        execution: Any,
        broker: Any,
        strategy: Any,
        attempt: Any,
        entry: bool,
        decision=None,
        short=None,
    ) -> bool:
        current = repo.require("jobs", job["id"])
        def preview_in(db):
            if short is not None:
                return repo.apply_short_margin(attempt, *short, decision, db=db)
            if decision is not None:
                repo._event_in(db, job['account'], 'margin_decision', decision)
            return attempt

        def reject(*, state=None, error=None, delay=0, finish=None):
            with repo.transaction() as db:
                preview_in(db)
                if repo.void_prepared_attempt(attempt, if_prepared=True, db=db):
                    current = repo.require("jobs", job["id"], db=db)
                    if current["state"] not in {"DONE", "FAILED"}:
                        if finish:
                            repo.finish(current, finish, db=db)
                        elif state:
                            repo.update_job(current, state=state, error=error, delay=delay, db=db)

        invalid_quote = (
            self.sessions.classify(self.journal.clock(), attempt["contract"]) != attempt["session"]
        )
        field = "ask" if attempt["side"] == "BUY" else "bid"
        stamp = attempt["quote"].get(field + "_received_at", attempt["quote"].get(field + "_at"))
        invalid_quote |= bool(stamp and not attempt['quote'].get('_continuous')
                              and time.time() - stamp > strategy.quote_max_age_seconds)
        reader = None
        if attempt['quote'].get('_continuous'):
            watch = self.quote_watches.get(job['id'])
            reader = watch[0] if watch else next((r for r, c, _ in self.preparing.get(job['id'], ())
                if c['con_id'] == attempt['contract']['con_id'] and c['exchange'] == attempt['contract']['exchange']),
                self.data_readers.get('shared'))
            invalid_quote |= not (reader and reader.current_subscription(attempt['contract'], attempt['quote'],
                attempt['side'], strategy, both=attempt.get('pricing_mode') == 'MIDPOINT'))
        if (not entry and execution.get("hold_freeze2")
                and self.hold_extended(execution, current, attempt["session"], self.journal.clock())):
            source = reader if attempt["quote"].get("_continuous") else self.market_data(
                repo.profile(execution["profile_revision"]), execution["profile_revision"])
            latest = source.quote_snapshot(attempt["contract"]) if hasattr(source, "quote_snapshot") else None
            latest = self.external_book(attempt["contract"]["con_id"], latest)
            invalid_quote |= (not self.hold_book_ready(latest, strategy)
                              or any(latest.get(k) != attempt["quote"].get(k)
                                     for k in ("generation", "request_id", "subscribed_mono")))
        if attempt.get("pricing_mode") == "MIDPOINT":
            invalid_quote |= not all(
                valid_quote_side(attempt["quote"], s, strategy.quote_max_age_seconds)
                for s in ("BUY", "SELL")
            )
        if current["state"] in {"DONE", "FAILED"} or invalid_quote:
            reject(state="READY", error="FRESH_QUOTE_REQUIRED")
            return False
        if entry:
            current = repo.require("jobs", job["id"])
            if current["state"] in {"DONE", "FAILED"} or self.abandon_entry(current):
                reject()
                return False
        if attempt.get("cycle_id") and attempt["cycle_id"] != self.cycle_id(
            repo.profile(execution["profile_revision"])
        ):
            reject(state="WAIT_QUOTE", delay=1, error="WAIT_CYCLE_EQUITY")
            return False
        # No await between final expiry check and persisted submit intent.
        if entry and self.journal.clock() >= datetime.fromisoformat(
            execution["intent"]["expires_at"]
        ):
            reject(finish="EXPIRED_SEMANTIC_DAY")
            return False
        prepared = attempt
        if not entry:
            cid = attempt["contract"]["con_id"]
            main = repo.get("lots", job["execution_id"]) if job.get("role") == "HEDGE" else None
            contracts = (cid, (main or {}).get("con_id", cid), None)
            if exit_safety.pending(self, job["account"], contracts):
                reject(state="READY")
                return False
            writer_generation = getattr(broker, "connection_generation", 0)
        with repo.transaction() as db:
            attempt = preview_in(db)
            if attempt is not None:
                if attempt["order_id"] <= getattr(broker, "last_issued", -1):
                    number = repo._allocate_order_id_in(
                        db, job["account"], broker.profile.client_id, broker.last_issued + 1
                    )
                    revised = dict(attempt, order_id=number, reserved_order_id=attempt["order_id"])
                    if not db.execute(
                        "UPDATE te_attempts SET order_id=?,payload=? WHERE id=? AND state='PREPARED'",
                        (number, encode(revised), attempt["id"]),
                    ).rowcount:
                        return False
                    attempt = revised
                if entry and decision and decision.get("what_if"):
                    change = (
                        decimal(decision["margin_used"])
                        if decision.get("margin_used") is not None
                        else validated_margin_change(decision["what_if"])
                    )
                    holds = repo.other_pressure(db, job["account"], job["execution_id"])
                    if holds and min(
                        decimal(decision[k]) for k in ("available_after", "look_ahead_after")
                    ) < holds + decimal(decision["buffer"]):
                        repo.void_prepared_attempt(attempt, if_prepared=True, db=db)
                        repo.finish(job, "INSUFFICIENT_MARGIN", db=db)
                        return False
                    repo.touch(db, job["account"])
                    db.execute(
                        "UPDATE te_executions SET payload=json_set(payload,'$.pending_margin',?) WHERE id=?",
                        (str(max(Decimal(0), change)), job["execution_id"]),
                    )
                attempt = repo.mark_submitting(attempt, wait_seconds=strategy.order_wait_seconds, db=db)
            if attempt is None:
                repo.void_prepared_attempt(prepared, if_prepared=True, db=db)
        if attempt is None:
            if entry:
                self.abandon_entry(repo.require("jobs", job["id"]))
            return False
        from doxagent.w3_timing import mark
        mark("execution.submit.committed", attempt_id=attempt["id"])
        self.entry_risks[job["account"]] = self.entry_risks.get(job["account"],0) + 1
        self.sync_cache.clear()
        try:
            if entry:
                await read_io(broker.submit, attempt)
            else:
                fence = exit_safety.fence(self, broker, job, attempt, contracts, writer_generation)
                def submit_exit():
                    if isinstance(broker, IbkrSession):
                        return broker.submit(dict(attempt, fence=fence))
                    return broker.submit(dict(attempt, fence=fence)) if fence() else False
                if await read_io(submit_exit) is False:
                    self.uncalled_exits[job["id"]] = attempt
                    exit_safety.void_uncalled(repo, attempt)
                    self.uncalled_exits.pop(job["id"])
                    return False
        finally:
            self.sync_cache.clear()
        repo.update_attempt(attempt, state="WORKING")
        self.remember_order(dict(attempt, state="WORKING"))
        if entry:
            await self._observe_quote(job, attempt["contract"], attempt["side"], strategy)
            repo.update_job(
                repo.require("jobs", job["id"]),
                state="ACTIVE",
                delay=min(1, strategy.order_wait_seconds),
            )
        return True

    def _position_check(self, job: Any, contract: Any, sync: Any) -> Any:
        from .ownership import check
        check(self.repository, job, contract, sync)

    @staticmethod
    def _rejection_reason(attempt):
        detail = (attempt.get("rejection") or {}).get("error") or {}
        if target_execution.margin_denial(detail.get("message", "")):
            return "INSUFFICIENT_MARGIN"
        if attempt.get("precaution_rejection") or any(
            item.get("code") == 10329 for item in attempt.get("broker_errors", ())
        ):
            return "ORDER_PRECAUTION_REJECTED"
        return "BROKER_REJECTED"

    async def _advance_order(
        self,
        job: Any,
        attempt: Any,
        broker: Any,
        expired: Any,
        expired_reason: str = "EXPIRED_SEMANTIC_DAY",
        *, snapshot=None,
    ) -> Any:
        repo = self.repository
        now = self.journal.clock()
        if attempt["state"] == "PREPARED":
            # Proven pre-send crash: regenerate from fresh quotes without spending an attempt.
            repo.void_prepared_attempt(attempt)
            repo.update_job(repo.require("jobs", job["id"]), state="READY")
            return
        if not attempt.get("broker_seen"):
            repo.gap(
                job, "BROKER_HISTORY_GAP", "Submit outcome unknown; no blind order resubmission"
            )
            repo.update_job(job, state="RECONCILE_REQUIRED", delay=30)
            return
        if job["leg"] == "EXIT":
            exit_safety.withdraw(self, job, attempt, broker)
            attempt = exit_safety.persist_cancel(self, attempt)
        status = attempt.get("broker_status")
        fills = [f for f in repo.fills(job["id"]) if f["attempt_id"] == attempt["id"]]
        filled = sum(int(decimal(f["quantity"])) for f in fills)
        lot = (
            repo.get("lots", job.get("leg_id", job["execution_id"]))
            if job["leg"] == "EXIT"
            else None
        )
        resize = job["leg"] == "EXIT" and attempt["quantity"] - filled > (lot or {}).get(
            "remaining_qty", 0
        )
        if job["leg"] == "ENTRY" and job.get("role") == "HEDGE":
            resize = resize or decimal(attempt.get("main_notional_usd", 0)) != decimal(
                job.get("main_notional_usd", 0)
            )
        if status in TERMINAL_ORDERS:
            # Obtain fills again after observing terminal status, including cancellation races.
            if not attempt.get("terminal_observed_at"):
                repo.update_attempt(attempt, terminal_observed_at=now.isoformat())
                repo.update_job(job, state="ACTIVE", delay=0.1)
                return
            mismatch = (decimal(attempt.get("broker_filled", 0)) != filled and status != "Rejected") or (
                status == "Filled" and filled != attempt["quantity"]
            )
            if mismatch and job["leg"] == "EXIT" and attempt.get("revision_row") and snapshot:
                from .ownership import revision_proof, record_revision
                if snapshot.get("connection_generation", 0) == getattr(broker, "connection_generation", 0):
                    with repo.transaction(write=False) as db:
                        proven = revision_proof(repo, db, attempt, fills, snapshot)
                    if proven:
                        record_revision(repo, attempt)
                        mismatch = False
            if mismatch:
                repo.gap(
                    job,
                    "FILL_RECONCILIATION_GAP",
                    "Order cumulative quantity differs from execution ledger",
                )
                repo.update_job(job, state="RECONCILE_REQUIRED", delay=5)
                return
            if job["leg"] == "EXIT":
                self.cancel_rechecks.pop(attempt["id"], None)
                if attempt.get("rejection"):
                    reason = self._rejection_reason(attempt)
                elif status == "Filled" or filled == attempt["quantity"]:
                    # After a verified correction, keep managing only the actual residual.
                    reason = None if lot and lot["remaining_qty"] else "ORDER_FILLED"
                elif expired or status in {"Inactive", "Rejected"}:
                    reason = expired_reason if expired else "BROKER_REJECTED"
                else:
                    reason = None
                if repo.settle_exit(job, attempt, reason, now):
                    self.remember_order(dict(attempt, state="SETTLED"))
                return
            repo.update_attempt(attempt, state="SETTLED", settled_at=now.isoformat())
            self.remember_order(dict(attempt, state="SETTLED"))
            if attempt.get("rejection"):
                repo.finish(job, self._rejection_reason(attempt))
            elif (
                job["leg"] == "ENTRY"
                and job.get("role") == "HEDGE"
                and (execution := repo.require("executions", job["execution_id"])).get(
                    "allocation_policy_version", 1
                )
                >= 2
            ):
                from .planning import ratio_bounds

                main = decimal(job.get("main_notional_usd", 0))
                spent = sum(
                    (decimal(f["quantity"]) * decimal(f["price"]) for f in repo.fills(job["id"])),
                    Decimal(0),
                )
                lower, upper = ratio_bounds(decimal(execution["trading_config"]["hedge_ratio"]))
                if execution.get("allocation_policy_version") == 3:
                    from .independent_budget import goal
                    cap = decimal(execution["hedge_grant_usd"])
                    g = goal(main, decimal(execution["trading_config"]["hedge_ratio"]), cap)
                    if spent > 0 and (
                        (g["capped"] and (status == "Filled" or filled == attempt["quantity"]))
                        or spent >= cap
                        or (not g["capped"] and spent >= g["lower"])
                    ):
                        repo.finish(
                            job, "HEDGE_CAP_COMPLETED" if g["capped"] else "HEDGE_TARGET_SATISFIED",
                            complete=True,
                        )
                    elif expired or status in {"Inactive", "Rejected"}:
                        repo.finish(job, expired_reason if expired else "BROKER_REJECTED")
                    else:
                        repo.update_job(job, state="READY", failures=0)
                    return
                if main and spent > upper * main:
                    repo.finish(job, "HEDGE_ABOVE_RATIO_LIMIT")
                elif main and spent > 0 and lower * main <= spent <= upper * main:
                    repo.finish(job, "HEDGE_TARGET_SATISFIED", complete=True)
                elif expired or status in {"Inactive", "Rejected"}:
                    repo.finish(job, expired_reason if expired else "BROKER_REJECTED")
                else:
                    repo.update_job(job, state="READY", failures=0)
            elif status == "Filled" or filled == attempt["quantity"]:
                repo.finish(job, "ORDER_FILLED", complete=True)
            elif status in {"Inactive", "Rejected"} or expired:
                repo.finish(job, "BROKER_REJECTED" if not expired else expired_reason)
            else:
                repo.update_job(job, state="READY", failures=0)
            return
        elapsed = (now - datetime.fromisoformat(attempt["sent_at"])).total_seconds()
        profile = repo.profile(repo.require("executions", job["execution_id"])["profile_revision"])
        early_cancel = False
        if (
            job["leg"] == "ENTRY"
            and not attempt.get("cancel_sent_at")
            and not expired
            and not resize
            and elapsed < profile.strategy.order_wait_seconds
        ):
            quote = await self._observe_quote(
                job, attempt["contract"], attempt["side"], profile.strategy
            )
            now = self.journal.clock()
            valid = valid_quote_side(quote, attempt["side"], profile.strategy.quote_max_age_seconds)
            reference = (
                decimal(quote["ask" if attempt["side"] == "BUY" else "bid"]) if valid else None
            )
            limit = decimal(attempt["limit_price"]) if attempt.get("limit_price") else None
            outside = bool(
                valid
                and limit is not None
                and (reference > limit if attempt["side"] == "BUY" else reference < limit)
            )
            since = attempt.get("outside_limit_since") if outside else None
            checked = attempt.get("price_checked_at")
            # Missing observations or a process restart cannot prove continuity.
            if outside and (
                not since
                or not checked
                or (now - datetime.fromisoformat(checked)).total_seconds() > 2
            ):
                since = now.isoformat()
            early_cancel = bool(
                since and (now - datetime.fromisoformat(since)).total_seconds() >= 2
            )
            attempt = repo.update_attempt(
                attempt, outside_limit_since=since, price_checked_at=now.isoformat()
            )
            elapsed = (now - datetime.fromisoformat(attempt["sent_at"])).total_seconds()
        if (
            elapsed < profile.strategy.order_wait_seconds
            and not expired
            and not resize
            and not early_cancel
        ):
            repo.update_job(
                job,
                state="ACTIVE",
                delay=min(1, profile.strategy.order_wait_seconds - elapsed)
                if job["leg"] == "ENTRY"
                else profile.strategy.order_wait_seconds - elapsed,
            )
            return
        if not attempt.get("cancel_sent_at"):
            repo.update_attempt(
                attempt,
                state="CANCEL_PENDING",
                cancel_sent_at=now.isoformat(),
                cancel_reason="PRICE_OUTSIDE_LIMIT"
                if early_cancel
                else "OWNED_QUANTITY_CHANGED"
                if resize
                else expired_reason
                if expired
                else "ORDER_WAIT_ELAPSED",
            )
            self.sync_cache.clear()
            await asyncio.to_thread(broker.cancel, attempt)
            repo.update_job(job, state="ACTIVE", delay=0.2)
        else:
            # Repeat cancellation of this known order after reconnect; never create another.
            elapsed_cancel = (
                now - datetime.fromisoformat(attempt["cancel_sent_at"])
            ).total_seconds()
            if elapsed_cancel > 5:
                identity = attempt["id"]
                if identity not in self.cancel_rechecks:
                    self.sync_cache.clear()
                    await asyncio.to_thread(broker.cancel, attempt)
                    self.cancel_rechecks[identity] = self.journal.clock()
                delay = max(0, 30 - (self.journal.clock() - self.cancel_rechecks[identity]).total_seconds())
                with repo.transaction(operation="cancel.recheck") as db:
                    repo.gap(job, "CANCEL_UNCONFIRMED", "Awaiting broker terminal state", db=db)
                    current = repo.require("jobs", job["id"], db=db)
                    if current["state"] not in ("DONE", "FAILED") and current.get("generation") == job.get("generation"):
                        repo.update_job(current, state="RECONCILE_REQUIRED", delay=delay, db=db)
                self.cancel_rechecks.pop(identity, None)
            else:
                repo.update_job(job, state="ACTIVE", delay=0.2)

    def close(self) -> Any:
        for job_id in list(self.targets):
            self.release_target(job_id)
        for job_id in list(self.quote_watches):
            self._release_watch(job_id)
        for reader in self.data_readers.values():
            reader.close()
        for broker in self.brokers.values():
            broker.close()
        self.repository.spill.close()
