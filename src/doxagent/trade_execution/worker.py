"""Single local socket writer; each contract progresses independently."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .recovery import DELAYS, RecoveryDeferred, SnapshotChanged, transient, storage_busy


def active_profile_revisions(executor: Any) -> list[str]:
    """Return only profiles bound to ticker controls that are currently running."""
    from doxagent.v2_control.repository import ControlRepository, mode_binding_in

    control = ControlRepository(executor.journal)
    with control.read() as db:
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('v2_ticker_control','v2_mode_binding')"
            )
        }
        if tables != {"v2_ticker_control", "v2_mode_binding"}:
            executor.warm_tickers = frozenset()
            return []
        states = [json.loads(row[0]) for row in db.execute("SELECT payload FROM v2_ticker_control")]
        warm = {state["ticker"] for state in states
                if state.get("status") == "RUNNING" and state.get("new_intent_allowed")}
        mode = os.getenv("DOXAGENT_RESIDENT_QUOTES", "all").lower()
        if warm and mode == "fast":
            warm.intersection_update(s.strip().upper() for s in
                                     os.getenv("DOXAGENT_FAST_LANE_TICKERS", "").split(","))
            warm.add("TQQQ")
        elif warm and mode == "all":
            warm.update(("TQQQ", "SOXL"))
        elif mode != "all":
            warm.clear()
        executor.warm_tickers = frozenset(warm)
        revisions = []
        for state in states:
            if state.get("status") != "RUNNING" or state.get("mode") not in {
                "PAPER_TRADING",
                "LIVE_TRADING",
            }:
                continue
            binding = mode_binding_in(db, state["ticker"], state["mode"])
            if binding and binding["revision"] not in revisions:
                revisions.append(binding["revision"])
        for (payload,) in db.execute(
            "SELECT DISTINCT e.payload FROM te_jobs j JOIN te_executions e ON "
            "e.id=j.execution_id WHERE j.state NOT IN ('DONE','FAILED')"
        ):
            revision = json.loads(payload)["profile_revision"]
            if revision not in revisions:
                revisions.append(revision)
        for value in executor.journal.values("execution_config_active"):
            revision = value["execution_pin"]["revision"]
            if revision not in revisions:
                revisions.append(revision)
        return revisions


def maintain_connections(executor: Any) -> dict[str, str]:
    """Keep configured execution sockets ready without submitting broker commands."""
    results = {}
    for revision in active_profile_revisions(executor):
        account = executor.repository.profile(revision).expected_account_id
        try:
            if executor.recovery.state(account):
                results[revision] = "RECOVERING"
            else:
                writer = executor.broker(revision)
                writer.connect()
                results[revision] = "CONNECTED"
        except Exception as exc:
            if transient(exc):
                if loop := getattr(executor.recovery, "loop", None):
                    loop.call_soon_threadsafe(executor.recovery.fail, account, exc)
                else:
                    executor.recovery.fail(account, exc)
            results[revision] = f"DISCONNECTED:{type(exc).__name__}"
        current = executor.journal.get("execution_connections", revision)
        value = {"status": results[revision], "checked_at": executor.journal.clock().isoformat()}
        from datetime import datetime

        old_at = (current or {}).get("checked_at")
        due = (
            not old_at
            or (executor.journal.clock() - datetime.fromisoformat(old_at)).total_seconds() >= 30
        )
        if not current or current.get("status") != value["status"] or due:
            from doxagent.persistent_runtime_v2.journal import encode
            try:
                with executor.journal.transaction(timeout=.05, operation='value.execution_connections') as db:
                    db.execute("INSERT INTO runtime_values VALUES('execution_connections',?,?) ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload", (revision, encode(value)))
            except Exception as exc:
                if not storage_busy(exc):
                    raise
    return results


def maintain_market_data(executor):
    """Reuse the connection lane; no intent or quote request is needed to recover."""
    if os.environ.get("IBKR_DATA_SOURCES_JSON", "[]").strip() in {"", "[]"}:
        return
    reader = executor.data_readers.get("shared")
    if reader is None:
        revision = executor.journal.get("execution_account_profiles", "LIVE")
        if not revision:
            return
        reader = executor.market_data(executor.repository.profile(revision), revision)
    reader.maintain()


async def recover_idle_accounts(executor):
    """An idle account also recovers; active accounts are probed by their due jobs."""
    with executor.journal.transaction(write=False) as db:
        active = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT account FROM te_jobs WHERE state IN "
                "('READY','WAIT_SESSION','WAIT_QUOTE','ACTIVE','RECONCILE_REQUIRED') AND due_at<=?",
                (executor.journal.clock().isoformat(),),
            )
        }
    seen = set()
    for revision in active_profile_revisions(executor):
        account = executor.repository.profile(revision).expected_account_id
        if (account in active or account in seen or account in getattr(executor, "callback_faults", {})
                or not executor.recovery.state(account)):
            continue
        seen.add(account)
        try:
            executor.recovery.check(account)
            async with executor.recovery_locks.setdefault(account, asyncio.Lock()):
                executor.recovery.check(account)
                broker = executor.broker(revision)
                await asyncio.to_thread(broker.connect)
                await executor._sync(broker, account, force=True)
        except (RecoveryDeferred, SnapshotChanged):
            pass
        except Exception as exc:
            if not transient(exc):
                raise
            executor.recovery.fail(account, exc)


class WriterLock:
    """OS-owned lock cannot expire while an old process still owns a socket.

    Process death releases it. Database leases alone cannot fence broker commands.
    Move the database only after stopping this writer; shared network SQLite is unsupported.
    """

    def __init__(self, database: Path) -> None:
        self.path = Path(str(database.resolve()) + ".executor.lock")
        self.handle: Any = None
        self.pid = os.getpid()

    def __enter__(self) -> Any:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined]
        except OSError:
            handle.close()
            raise RuntimeError("EXECUTOR_ALREADY_RUNNING") from None
        self.handle = handle
        return self

    def assert_owned(self) -> Any:
        if self.handle is None or self.handle.closed or os.getpid() != self.pid:
            raise RuntimeError("ORDER_WRITER_NOT_OWNED")

    def __exit__(self, *_: Any) -> Any:
        if self.handle:
            self.handle.close()
            self.handle = None


async def _periodic(name, operation, interval, stop, *, once=False, signal=None):
    """One in-flight operation per lane; a failed lane backs off independently."""
    failures = 0
    retry = 0.005
    while not stop.is_set():
        delay = interval
        try:
            await operation()
            failures = 0
            retry = 0.005
        except Exception as exc:
            if storage_busy(exc):
                delay = retry if name == "events" else interval
                retry = min(0.05, retry * 2)
                failures = 0
            else:
                failures += 1
                delay = DELAYS[min(failures - 1, 4)] if transient(exc) else 30
                logging.getLogger(__name__).exception("executor_maintenance_deferred lane=%s", name)
        if once:
            return
        try:
            if signal is not None and not failures:
                await asyncio.wait_for(signal.wait(), timeout=delay)
                signal.clear()
            else:
                await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass


def scheduler_health(executor):
    """Read actual job lag; a live process heartbeat is not business acceptance."""
    from datetime import datetime

    from .recovery import ENTRY_MAX_QUEUE_SECONDS

    now = executor.journal.clock()
    overdue = []
    old_entries = []
    with executor.repository.transaction(write=False) as db:
        rows = db.execute(
            "SELECT j.payload,e.payload,"
            "(SELECT COUNT(*) FROM te_attempts a WHERE a.job_id=j.id),l.payload "
            "FROM te_jobs j JOIN te_executions e ON e.id=j.execution_id "
            "LEFT JOIN te_lots l ON l.id=j.execution_id "
            "WHERE j.state NOT IN ('DONE','FAILED')"
        ).fetchall()
    for row in rows:
        job, execution, attempts = json.loads(row[0]), json.loads(row[1]), row[2]
        lot = json.loads(row[3]) if row[3] else {}
        deadline = (
            lot.get("scheduled_exit", job["due_at"]) if job["leg"] == "EXIT" else job["due_at"]
        )
        lag = (now - datetime.fromisoformat(deadline)).total_seconds()
        if job["leg"] == "EXIT" and lag >= 60:
            overdue.append(
                {"job_id": job["id"], "due_lag_seconds": round(lag), "attempts": attempts}
            )
        from .recovery import entry_queue_age
        age = entry_queue_age(execution, now)
        if job["leg"] == "ENTRY" and age >= ENTRY_MAX_QUEUE_SECONDS:
            old_entries.append(
                {"job_id": job["id"], "age_seconds": round(age), "attempts": attempts}
            )
    value = {"checked_at": now.isoformat(), "overdue_exits": overdue, "old_entries": old_entries}
    if overdue or old_entries:
        logging.getLogger(__name__).warning("execution_jobs_stalled %s", json.dumps(value))
    from doxagent.persistent_runtime_v2.journal import encode
    values = [("execution_scheduler", "health", encode(value)),
              ("v2_workers", "executor", encode({"heartbeat_at": now.isoformat()}))]
    try:
        with executor.journal.transaction(operation='executor.health', timeout=.05) as db:
            db.executemany('INSERT INTO runtime_values VALUES(?,?,?) ON CONFLICT(namespace,key) '
                           'DO UPDATE SET payload=excluded.payload', values)
    except Exception as exc:
        if not storage_busy(exc):
            raise



async def run_worker(executor: Any, *, once: Any = False) -> Any:
    # Default CLI logging is WARNING. Retain low-volume quote state transitions
    # without enabling ibapi's request/tick logs or changing configured handlers.
    logging.basicConfig()
    logging.getLogger("doxagent.trade_execution.data_session").setLevel(logging.INFO)
    logging.getLogger("doxagent.trade_execution.ibkr_session").setLevel(logging.INFO)
    from doxagent.exit_strategy.runner import ExitRunner

    from .acceptance import tick_suites
    # Import local-only sizing and order helpers before a first trade. No IB requests.
    from . import order_control, order_session, risk_budget, target_entry  # noqa: F401

    exit_runner = ExitRunner(executor)
    exit_task = asyncio.create_task(exit_runner.run()) if not once else None

    pending: dict[tuple[Any, ...], asyncio.Task[Any]] = {}
    stop = asyncio.Event()
    from doxagent.execution_wake import Wake

    wake = Wake()
    if not once:
        await wake.bind(executor.journal, "executor")

    events = asyncio.Event()
    loop = asyncio.get_running_loop()

    if not once:
        executor.repository.sampling_ready = lambda value: loop.call_soon_threadsafe(
            exit_runner.hold.sync, value
        )

    def signal_events():
        if not events.is_set() and not stop.is_set():
            loop.call_soon_threadsafe(events.set)

    async def drain():
        repo = executor.repository
        try:
            more = executor.drain_events(single=not once)
        finally:
            # A busy projection may have no cursor wake for a late fill. Coalesce
            # one notification per arrival, not per retry of the blocked writer.
            if not once and repo.fill_wake:
                repo.fill_wake = False
                if repo.pending_fills:
                    if getattr(executor, "brokers", None):
                        from .exit_safety import pending_groups
                        for group in pending_groups(repo):
                            executor.protect_exits(group)
                    affected = {
                        (a, f.get("con_id")) for (a, _), f in tuple(repo.pending_fills.items())
                    }
                    for ctx in executor.targets.values():
                        key = ctx["job"]["account"], (ctx.get("contract") or {}).get("con_id")
                        if key in affected and not ctx.get("cancel"):
                            dispatch(ctx["job"])
        if more:
            events.set()
            await asyncio.sleep(0)
        if getattr(executor, "jobs_changed", False):
            executor.jobs_changed = False
            wake.event.set()

    if not once:
        import threading

        executor.repository.fast_loop = threading.get_ident()
        if hasattr(executor, "recovery"):
            executor.recovery.loop = loop
        executor.repository.wake_events = signal_events
        executor.wake_jobs = wake.event.set

    async def synchronous(operation):
        # Ledger mutation stays on this loop, with short storage waits. In particular,
        # drain_events cannot race another _sync/drain and move the cursor backwards.
        operation()

    async def order_connections():
        if hasattr(executor.recovery, "flush"):
            executor.recovery.flush()
        await asyncio.to_thread(maintain_connections, executor)
        for account, exc in tuple(getattr(executor, "callback_faults", {}).items()):
            recovery = executor.recovery
            if not recovery.state(account):
                recovery.fail(account, RuntimeError(f"CALLBACK_PERSIST_FAILED {exc}"))
            if recovery.delay(account):
                continue
            try:
                broker = next(
                    b for b in executor.brokers.values() if b.profile.expected_account_id == account
                )
                await asyncio.to_thread(broker.connect)
                snapshot = await executor._sync(broker, account, force=True)
                if not snapshot.get("complete") or not snapshot.get("history_complete"):
                    raise RuntimeError("CALLBACK_HISTORY_INCOMPLETE")
                if executor.callback_faults.get(account) is exc:
                    recovery.success(account)
                    executor.callback_faults.pop(account, None)
            except SnapshotChanged:
                continue
            except Exception as failed:
                recovery.fail(account, failed)
        await recover_idle_accounts(executor)
        for broker in list(executor.brokers.values()):
            if not getattr(broker, "resident_account", False) or not broker.healthy:
                continue
            account = broker.profile.expected_account_id
            if executor.recovery.state(account):
                continue
            try:
                base = executor.entry_bases.get(id(broker))
                if (not base or base[0].get("connection_generation") != broker.connection_generation
                        or not broker.account_stream_valid):
                    await executor._sync(broker, account, force=True, maintenance=True)
                    if not broker.account_stream_valid:
                        raise ConnectionError("BROKER_ACCOUNT_NOT_READY")
                else:
                    await asyncio.to_thread(broker.refresh_account)
            except SnapshotChanged:
                continue  # Retry on the next maintenance turn, without a lane-wide cooldown.
            except Exception as exc:
                if transient(exc):
                    executor.recovery.fail(account, exc)
                raise

    from .warmup import Warmup
    warmup = Warmup()

    def idle():
        repo = executor.repository
        return not (stop.is_set() or pending or dirty or executor.targets or executor.callback_faults
                    or repo.pending_fills or repo.spill.pending or repo.appending
                    or executor.cursor < max(repo.event_heads.values(), default=0))

    async def connections():
        # Both operations belong to the existing single-flight lane. A slow writer
        # handshake/reconciliation must not delay independent quote recovery.
        results = await asyncio.gather(
            order_connections(), asyncio.to_thread(maintain_market_data, executor),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                raise result

        if not once:
            warmup.schedule(executor, idle)

    async def configurations():
        from .configuration import ExecutionConfiguration

        service = ExecutionConfiguration(executor.journal)
        await asyncio.to_thread(service.apply, executor.repository)
        from .management import process
        await process(executor)

    async def cleanup_prepared():
        repo = executor.repository
        candidates = await asyncio.to_thread(repo.prepared_candidates)
        if candidates:
            repo.cleanup_prepared(candidates)

    async def cycles():
        revisions = await asyncio.to_thread(active_profile_revisions, executor)
        if (revisions or getattr(executor, "brokers", None)) and hasattr(executor, "prepare_day"):
            await executor.prepare_day(executor.journal.clock())
        await executor.capture_ready_cycles(revisions)

    dirty = {}
    retries = {}

    def dispatch(job):
        if stop.is_set():
            return
        key = job["account"], job["ticker"]
        if key in pending and not pending[key].done():
            dirty.setdefault(key, {})[job["id"]] = job
            return
        if key in dirty:
            dirty[key].pop(job["id"], None)
        pending[key] = asyncio.create_task(step(job), name=job["id"])

    if not once:
        executor.dispatch = dispatch

    async def step(job):
        busy = False
        try:
            await executor.step(job["id"])
            if job["id"] in retries:
                ctx = getattr(executor, "targets", {}).get(job["id"])
                # Launching another task has not yet completed its database step.
                if not ctx or not ctx.get("task"):
                    retries.pop(job["id"])[2].cancel()
        except Exception as exc:
            if storage_busy(exc):
                ctx = getattr(executor, "targets", {}).get(job["id"])
                if ctx and "timing" in ctx:
                    ctx["timing"]["busy"] = ctx["timing"].get("busy", 0) + 1
                # Let the regular scan re-read durable attempt state, including
                # SUBMITTING. Never repeat the physical call in this handler.
                busy = True
                if not once:
                    op = getattr(exc, "execution_op", None)
                    last = retries.get(job["id"])
                    delay = .005
                    if last:
                        last[2].cancel()
                        if op is not None and last[0] == op:
                            delay = last[1]
                    if getattr(exc, "waited_for_writer", False):
                        # The thread already consumed the bounded busy budget.
                        delay = .005
                    handle = loop.call_later(delay, dispatch, job)
                    retries[job["id"]] = op, min(.2, delay * 2), handle
                return
            logging.getLogger(__name__).exception("executor_job_deferred job=%s", job["id"])
            if not once and job.get("execution_version") != 2:
                await asyncio.sleep(2 if transient(exc) else 30)
        finally:
            key = (job["account"], job["ticker"])
            if key in dirty:
                waiting = dirty[key]
                if busy and not waiting.get(job["id"], {}).get("exit_requested_at"):
                    waiting.pop(job["id"], None)
                if waiting:
                    # Coalesce same-job ticks and advance a different ready
                    # leg before the next scan. Do not spin the entire account.
                    next_job = min(
                        waiting.values(), key=lambda j: (j["leg"] != "EXIT", j["id"] == job["id"])
                    )
                    loop.call_soon(dispatch, next_job)
                else:
                    dirty.pop(key, None)

    async def heartbeat():
        if not once:
            await wake.repair(executor.journal, "executor")
        await asyncio.to_thread(scheduler_health, executor)

    lanes = [
        ("configurations", configurations, 2),
        ("heartbeat", heartbeat, 10),
        ("connections", connections, 1),
        ("cycles", cycles, 30),
        ("entry_limits", lambda: synchronous(executor.enforce_entry_failure_limits), 10),
        ("cleanup_prepared", cleanup_prepared, 10),
        ("exit_recovery", executor.reconcile_failed_orders, 60),
        ("events", drain, 0.2),
        ("acceptance", lambda: tick_suites(executor), 30),
    ]
    maintenance = []
    try:
        while True:
            for key, task in list(pending.items()):
                if task.done():
                    pending.pop(key)
                    await task
            try:
                scan = time.monotonic()
                jobs = await asyncio.to_thread(executor.repository.jobs)
                if jobs and not once:
                    executor.scan_times = scan, time.monotonic()
                for job in jobs:
                    key = (job["account"], job["ticker"])
                    # A prior step can finish while jobs() runs off-loop. Don't
                    # discard a terminal wake until the next 200 ms fallback.
                    if not once:
                        # A remote input/preview already has a completion wake.
                        # Timers, order events and explicit exits bypass this scan.
                        ctx = getattr(executor, "targets", {}).get(job["id"])
                        if (
                            ctx
                            and ctx.get("kind") in {"inputs", "auth"}
                            and ctx.get("task")
                            and not ctx["task"].done()
                            and not job.get("exit_requested_at")
                            and not job.get("entry", {}).get("active_attempt_id")
                        ):
                            continue
                        dispatch(job)
                    elif key not in pending:
                        pending[key] = asyncio.create_task(step(job), name=job["id"])
            except Exception:
                logging.getLogger(__name__).exception("executor_job_scan_deferred")
            # Dispatch comes first. No health write, connection probe or cycle capture
            # is a prerequisite for advancing an existing EXIT or reconciling an order.
            if not maintenance:
                maintenance = [
                    asyncio.create_task(_periodic(name, operation, interval, stop, once=once,
                                                 signal=events if name == "events" else None))
                    for name, operation, interval in lanes
                ]
            if once:
                await exit_runner.tick()
                await asyncio.gather(*pending.values(), *maintenance)
                return
            await wake.wait(0.2)
            # asyncio.wait_for can receive a simultaneous wake and cancellation.
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
    finally:
        wake.close()
        stop.set()
        events.set()
        if not once:
            executor.repository.sampling_ready = None
            executor.repository.fast_loop = None
            executor.repository.wake_events = None
            del executor.wake_jobs
        # Do not cancel physical socket/SQLite work or release the sole writer early.
        await asyncio.gather(*pending.values(), *maintenance, return_exceptions=True)
        if warmup.task:
            await warmup.task
        if exit_task:
            exit_task.cancel()
            await asyncio.gather(exit_task, return_exceptions=True)
        inflight = [
            ctx[k]
            for ctx in getattr(executor, "targets", {}).values()
            for k in ("task", "warmup")
            if ctx.get(k)
        ]
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
        await exit_runner.close()
        if hasattr(getattr(executor, "recovery", None), "flush"):
            executor.recovery.loop = None
            executor.recovery.flush()
        executor.close()
