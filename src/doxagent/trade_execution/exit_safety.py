"""Last-mile EXIT checks. Tentative fills can only withdraw, never settle."""

import json
import sqlite3

from .exit_guard import locked
from .repository import TERMINAL_ORDERS
from .strategy import decimal


def main_open(repo, db, group):
    main = repo.get("lots", group, db=db)
    return bool(
        (main and (main["remaining_qty"] or main.get("unattributed_qty")))
        or db.execute(
            "SELECT 1 FROM te_jobs j JOIN te_attempts a ON a.job_id=j.id "
            "WHERE j.execution_id=? AND coalesce(json_extract(j.payload,'$.role'),'MAIN')='MAIN' "
            "AND a.state NOT IN ('SETTLED','NOT_SENT') LIMIT 1",
            (group,),
        ).fetchone()
    )


def eligible(repo, db, job, order):
    if (
        job["state"] in {"WAIT_MAIN", "DONE", "FAILED"}
        or order.get("generation", 0) != job.get("generation", 0)
        or job["account"] != order["account"]
        or locked(db, job["id"])
    ):
        return False
    group = job["execution_id"]
    lot = repo.get("lots", job.get("leg_id", group), db=db)
    return bool(
        lot
        and not lot.get("unattributed_qty")
        and lot["con_id"] == order["contract"]["con_id"]
        and order["side"] == ("SELL" if lot["sign"] > 0 else "BUY")
        and 0 < order["quantity"] <= lot["remaining_qty"]
        and not (job.get("role") == "HEDGE" and main_open(repo, db, group))
    )


def pending(executor, account, contracts):
    repo = executor.repository
    if (
        account in executor.callback_faults
        or executor.restoring_spill
        or executor.cursor < executor.legacy_fee_watermark
    ):
        return True
    if any(a == account for a, _ in tuple(repo.appending)):
        return True
    if any(
        a == account and f.get("con_id") in contracts
        for (a, _), f in tuple(repo.pending_fills.items())
    ):
        return True
    # After recovery, all live fills are visible before append, through projection.
    # Acknowledgements and fills for unrelated contracts cannot change this lot.
    return False


def fence(executor, broker, job, order, contracts, generation):
    repo = executor.repository
    account = job["account"]

    def check():
        if pending(executor, account, contracts):
            return False
        cursor = executor.cursor
        with repo.transaction(write=False, timeout=0) as db:
            current = repo.require("jobs", job["id"], db=db)
            if current["state"] != "ACTIVE" or not eligible(repo, db, current, order):
                return False
            if not db.execute(
                "SELECT 1 FROM te_attempts WHERE id=? AND state='SUBMITTING'", (order["id"],)
            ).fetchone():
                return False
            if db.execute(
                "SELECT 1 FROM runtime_values WHERE namespace='execution_event_gaps' "
                "AND json_extract(payload,'$.account')=? AND (json_extract(payload,'$.con_id') IS NULL "
                "OR json_extract(payload,'$.con_id') IN (?,?)) LIMIT 1",
                (account, *contracts[:2]),
            ).fetchone():
                return False
        return (
            not pending(executor, account, contracts)
            and executor.cursor == cursor
            and generation == getattr(broker, "connection_generation", 0)
        )

    def valid():
        try:
            return check()
        except sqlite3.OperationalError:
            # The SDK has definitely not been called yet.
            return False

    return valid


def void_uncalled(repo, order):
    with repo.transaction(operation="exit.uncalled") as db:
        a = repo.require("attempts", order["id"], db=db)
        j = repo.require("jobs", a["job_id"], db=db)
        if (
            a["state"] != "SUBMITTING"
            or a.get("broker_seen")
            or a["generation"] != j.get("generation", 0)
        ):
            return
        a.update(state="NOT_SENT", reason="EXIT_EVIDENCE_CHANGED")
        db.execute(
            "UPDATE te_attempts SET state='NOT_SENT',payload=? WHERE id=?", (json.dumps(a), a["id"])
        )
        if j["state"] == "ACTIVE" and not locked(db, j["id"]):
            repo.update_job(j, state="READY", delay=0, db=db)


def _pending_delta(repo, db, job, order):
    # Net change to this leg relative to committed allocations. A fill on
    # the current exit reduces both remaining and outstanding equally.
    side = job.get("side") or order["side"]
    rows, changed = repo.withdrawal_fills(db, dict(job, side=side), order)
    if not changed:
        return 0

    def total(fills):
        return sum(int(decimal(f["quantity"])) for f in fills if f["attempt_id"] != order["id"])

    return total(rows) - total(repo.fills(job["id"], db=db))


def excess(repo, db, job, a):
    group = job["execution_id"]
    leg = job.get("leg_id", group)
    lot = repo.get("lots", leg, db=db)
    if not lot or lot["con_id"] != a["contract"]["con_id"]:
        return False
    if job.get("role") == "HEDGE":
        if main_open(repo, db, group):
            return True
        if repo.pending_fills:
            main = repo.get("lots", group, db=db)
            if main:
                # No active MAIN order exists here. A late entry or a reduced
                # exit changes the precondition even before projection can write.
                primary = dict(a, contract={"con_id": main["con_id"]})
                opening = repo.require("jobs", group + ":entry", db=db)
                closing = repo.require("jobs", group + ":exit", db=db)
                opening = dict(opening, side="BUY" if main["sign"] > 0 else "SELL")
                reduction = dict(closing, side="SELL" if main["sign"] > 0 else "BUY")
                if _pending_delta(repo, db, opening, primary) != _pending_delta(
                    repo, db, reduction, primary
                ):
                    return True
    sold = sum(
        int(decimal(f["quantity"]))
        for f in repo.fills(job["id"], db=db)
        if f["attempt_id"] == a["id"]
    )
    left = lot["remaining_qty"]
    if repo.pending_fills:
        entry = repo.require("jobs", leg + ":entry", db=db)
        entry = dict(entry, side="BUY" if lot["sign"] > 0 else "SELL")
        left += _pending_delta(repo, db, entry, a) - _pending_delta(repo, db, job, a)
    return a["quantity"] - sold > left


def withdraw(executor, job, a, broker):
    """Only the event-loop writer enters this function. No network round trip."""
    if (
        not a.get("broker_seen")
        or a.get("broker_status") in TERMINAL_ORDERS
        or a.get("cancel_sent_at")
        or a["state"] not in {"WORKING", "SUBMITTING"}
        or a["id"] in executor.exit_cancels
        or not getattr(broker, "healthy", True)
        or a["account"] != broker.profile.expected_account_id
        or a["client_id"] != broker.profile.client_id
    ):
        return
    with executor.repository.transaction(write=False) as db:
        if not excess(executor.repository, db, job, a):
            return
    executor.sync_cache.clear()
    executor.exit_cancels[a["id"]] = executor.journal.clock().isoformat()
    try:
        broker.cancel(a)
    finally:
        if hasattr(executor, "dispatch"):
            executor.dispatch(job)


def protect_group(executor, group):
    # Inspect only two primary keys. No connection setup or sync in the drain.
    repo = executor.repository
    for suffix in (":exit", ":hedge:exit"):
        job = repo.get("jobs", group + suffix)
        if not job or job["state"] not in {"ACTIVE", "RECONCILE_REQUIRED", "FAILED"}:
            continue
        for a in reversed(repo.attempts(job["id"])):
            if a["state"] in {"WORKING", "SUBMITTING"}:
                for broker in tuple(executor.brokers.values()):
                    withdraw(executor, job, a, broker)
                break


def persist_cancel(executor, a):
    stamp = executor.exit_cancels.get(a["id"])
    if not stamp:
        return a
    if a["state"] not in {"NOT_SENT", "SETTLED"} and not a.get("cancel_sent_at"):
        a = executor.repository.update_attempt(
            a, state="CANCEL_PENDING", cancel_sent_at=stamp, cancel_reason="OWNED_QUANTITY_CHANGED"
        )
    executor.exit_cancels.pop(a["id"], None)
    return a


def pending_groups(repo):
    groups = set()
    with repo.transaction(write=False) as db:
        for (account, _), fill in tuple(repo.pending_fills.items()):
            try:
                a = repo.owner(db, account, fill)
            except ValueError:
                continue
            if a:
                job = repo.require("jobs", a["job_id"], db=db)
                if job["leg"] == "EXIT" or job["state"] in {"DONE", "FAILED"}:
                    groups.add(job["execution_id"])
    return groups
