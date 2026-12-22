"""Signal disposition and per-account/ticker cycle locks in the existing journal."""

from datetime import datetime

from doxagent.persistent_runtime_v2.journal import encode
from doxagent.persistent_runtime_v2.w3_contracts import is_unified_contract

from . import groups
from .capital import get
from .recovery import ENTRY_QUEUE_EXPIRED, entry_queue_expired

LOCKS = "execution_opposite_exit_locks"
LOCKED = "OPPOSITE_EXIT_CYCLE_LOCKED"
REASON = "OPPOSITE_INTENT"


def lock_key(account, ticker, cycle):
    return encode([account, ticker.upper(), cycle])


def entry_lock(db, execution):
    cycle = execution.get("signal_cycle")
    if not cycle:
        return None
    # Retain the tombstone: late delivery must not reinterpret an old signal
    # as an entry in tomorrow's cycle after today's unlock time.
    return get(db, LOCKS, lock_key(execution["account"], execution["ticker"], cycle["id"]))


def supported(intent):
    return (
        intent.get("runtime_mode") == "REALTIME"
        and not intent.get("selection_id")
        and is_unified_contract(intent.get("w3_contract_version"))
        and intent.get("strategy_id") != "NWD"
        and not str(intent.get("case_id", "")).startswith("nwd:")
    )


def disposition(repo, db, execution, blockers, now):
    """Return True for a durable signal-only receipt; never fall back to ENTRY."""
    intent = execution["intent"]
    lock = entry_lock(db, execution)
    target = blockers[0] if len(blockers) == 1 else None
    opposite = target and target["intent"]["trade"]["decision"] != intent["trade"]["decision"]
    if not lock and not (supported(intent) and (opposite or len(blockers) > 1)):
        return False

    reason = None
    if datetime.fromisoformat(intent["expires_at"]) <= now:
        reason = "EXPIRED_SEMANTIC_DAY"
    elif entry_queue_expired(execution, now):
        reason = ENTRY_QUEUE_EXPIRED
    elif lock:
        reason = LOCKED
    elif len(blockers) != 1:
        reason = "OPPOSITE_EXIT_TARGET_AMBIGUOUS"
    elif target.get("ownership_version") != 2:
        reason = "GROUP_EXIT_UNSUPPORTED"

    if reason is None:
        # A SAVEPOINT also rolls back a partially applied managed/group request.
        # Known validation failures are terminal receipts, not delivery retries
        # that might later see no target and silently open the opposite side.
        db.execute("SAVEPOINT opposite_exit_request")
        try:
            groups.request_group_exit(
                repo,
                db,
                target,
                now.isoformat(),
                REASON,
                evidence={"intent_id": execution["id"], "case_id": intent.get("case_id")},
            )
            groups.advance(repo, target["id"], db=db)
        except ValueError as exc:
            db.execute("ROLLBACK TO opposite_exit_request")
            reason = str(exc)
        finally:
            db.execute("RELEASE opposite_exit_request")
        if reason is None:
            lock = dict(
                account=execution["account"],
                ticker=execution["ticker"],
                cycle_id=execution["signal_cycle"]["id"],
                locked_at=now.isoformat(),
                unlock_at=execution["signal_cycle"]["exit_at"],
                trigger_intent_id=execution["id"],
                target_execution_id=target["id"],
                target_case_id=target["intent"].get("case_id"),
                reason=REASON,
            )
            db.execute(
                "INSERT OR IGNORE INTO runtime_values VALUES(?,?,?)",
                (LOCKS, lock_key(lock["account"], lock["ticker"], lock["cycle_id"]), encode(lock)),
            )

    action = dict(
        kind="ENTRY_BLOCKED" if reason else "EXIT_EXISTING_GROUP",
        reason=reason or REASON,
        target_execution_id=(lock or {}).get("target_execution_id") or (target or {}).get("id"),
        target_case_id=(lock or {}).get("target_case_id")
        or (target or {}).get("intent", {}).get("case_id"),
        locked_until=(lock or {}).get("unlock_at"),
    )
    execution.update(
        ownership_version=2,
        group_state="CLOSED",
        legs=[],
        intent_action=action,
        entry_result="FAILED" if reason else "SIGNAL_ONLY",
        entry_reason=reason or REASON,
    )
    db.execute(
        "INSERT INTO te_events(account,kind,payload,created_at) VALUES(?,?,?,?)",
        (
            execution["account"],
            "opposite_intent_disposition",
            encode(dict(intent_id=execution["id"], **action)),
            now.isoformat(),
        ),
    )
    return True
