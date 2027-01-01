"""Contract-local residual ownership; no external trade ledger or broker requests."""

import json
from decimal import Decimal

from .capital import get, put
from .strategy import decimal
from .order_control import matched_revision


class PositionAttributionInvalid(Exception):
    pass


class PositionReconcilePending(Exception):
    pass


def check(repo, job, contract, sync, generation=None):
    account, cid = job["account"], contract["con_id"]
    if not sync.get("complete") or (
        generation is not None and sync.get("connection_generation", generation) != generation
    ):
        raise PositionReconcilePending("POSITION_SNAPSHOT_UNAVAILABLE")
    actual = decimal(sync["positions"].get(cid, sync["positions"].get(str(cid), 0)))
    if not actual.is_finite():
        raise PositionReconcilePending("POSITION_SNAPSHOT_INVALID")
    with repo.transaction(write=False) as db:
        cached = getattr(repo, "verified_positions", None)
        reuse = cached is not None and job.get("execution_version") == 2
        if reuse:
            # These indexed maxima cover changes from other processes. Broker
            # projections invalidate this key on the single writer directly.
            marks = tuple(
                db.execute(
                    """SELECT
                (SELECT max(rowid) FROM te_fills WHERE account=? AND con_id=?),
                (SELECT max(rowid) FROM te_lot_adjustments WHERE account=? AND con_id=?),
                (SELECT value FROM te_meta WHERE key='repair/'||?)""",
                    (account, cid, account, cid, account),
                ).fetchone()
            )
            if (
                cached.get((account, cid)) == (actual, marks)
                and (marks[0] or 0) <= sync.get("ownership_fill_start", 0)
                and (marks[1] or 0) <= sync.get("ownership_adjust_start", 0)
                and not db.execute(
                    "SELECT 1 FROM te_attempts WHERE account=? AND "
                    "state NOT IN ('PREPARED','SETTLED','NOT_SENT') AND "
                    "json_extract(payload,'$.contract.con_id')=? LIMIT 1",
                    (account, cid),
                ).fetchone()
                and not db.execute(
                    "SELECT 1 FROM runtime_values WHERE namespace='execution_event_gaps' "
                    "AND json_extract(payload,'$.account')=? AND (json_extract(payload,'$.con_id') IS NULL "
                    "OR json_extract(payload,'$.con_id')=?) LIMIT 1",
                    (account, cid),
                ).fetchone()
            ):
                return
        attempts = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM te_attempts WHERE account=? "
                "AND json_extract(payload,'$.contract.con_id')=?",
                (account, cid),
            )
        ]
        related = {a["id"]: a for a in attempts if a.get("contract", {}).get("con_id") == cid}
        if any(a["state"] not in {"SETTLED", "NOT_SENT"} for a in related.values()):
            raise PositionReconcilePending("POSITION_ORDER_UNRESOLVED")
        for r in db.execute(
            "SELECT payload FROM runtime_values WHERE namespace='execution_event_gaps'"
        ):
            gap = json.loads(r[0])
            if gap.get("account") == account and gap.get("con_id") in {None, cid}:
                raise PositionReconcilePending("UNRESOLVED_FILL_GAP")
        fills = repo._effective_fills(db, account, cid)
        quantities = {}
        for f in fills:
            quantities[f["attempt_id"]] = quantities.get(f["attempt_id"], Decimal(0)) + decimal(
                f["quantity"]
            )
        revised = []
        for a in related.values():
            qty = quantities.get(a["id"], 0)
            if (
                (a.get("broker_filled") is not None and decimal(a["broker_filled"]) != qty)
                or a.get("quantity_conflict")
            ) and not matched_revision(a, qty):
                if not revision_proof(repo, db, a, fills, sync):
                    raise PositionReconcilePending(
                        "FILL_REVISION_REVIEW_REQUIRED"
                        if a.get("revision_row")
                        else "FILL_RECONCILIATION_GAP"
                    )
                revised.append(a)
        # These are bounded rowid ranges, not a scan of historical events.
        for table, marker in [
            ("te_fills", "ownership_fill_start"),
            ("te_lot_adjustments", "ownership_adjust_start"),
        ]:
            if (
                marker in sync
                and db.execute(
                    "SELECT 1 FROM " + table + " WHERE rowid>? AND account=? AND con_id=? LIMIT 1",
                    (sync[marker], account, cid),
                ).fetchone()
            ):
                raise PositionReconcilePending("POSITION_SNAPSHOT_CHANGED")
        cursor = get(db, "trade_execution", "event_cursor") or 0
        for r in db.execute(
            "SELECT payload FROM te_events WHERE id>? AND account=? AND kind='fill'",
            (cursor, account),
        ):
            event = json.loads(r[0])
            if event.get("con_id") == cid and any(
                event.get("order_ref") == a["order_ref"]
                or (event.get("client_id"), event.get("order_id"))
                == (a["client_id"], a["order_id"])
                for a in related.values()
            ):
                raise PositionReconcilePending("FILL_RECONCILIATION_GAP")
        adjustments = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM te_lot_adjustments WHERE account=? AND con_id=?",
                (account, cid),
            )
        ]
        owned = sum(
            (decimal(f["quantity"]) * (1 if f["side"] == "BUY" else -1) for f in fills), Decimal(0)
        )
        owned += sum((decimal(a["quantity_delta"]) * a["sign"] for a in adjustments), Decimal(0))
        lots = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM te_lots WHERE account=? AND con_id=?", (account, cid)
            )
        ]
        if any(lot_value.get("unattributed_qty") for lot_value in lots) or owned != sum(
            (decimal(lot_value["remaining_qty"]) * lot_value["sign"] for lot_value in lots),
            Decimal(0),
        ):
            raise PositionAttributionInvalid("POSITION_LEDGER_INCONSISTENT")
        key = f"{account}:{cid}"
        old = get(db, "execution_position_baselines", key)
        residual = actual - owned
        if (
            old is None and residual or old is not None and decimal(old["quantity"]) != residual
        ) and any(lot["remaining_qty"] for lot in lots):
            # Net holdings alone cannot distinguish a manual close from an
            # independent offsetting position. Never silently inherit a new basis.
            raise PositionReconcilePending("EXTERNAL_POSITION_REVIEW_REQUIRED")
    for a in revised:
        record_revision(repo, a)
    if old is None or decimal(old["quantity"]) != residual:
        # Normal checks hold no Runtime writer lock; only an actual baseline
        # change gets a short atomic baseline+audit write.
        with repo.transaction() as db:
            previous = get(db, "execution_position_baselines", key)
            if previous is not None and decimal(previous["quantity"]) == residual:
                return
            value = dict(quantity=str(residual), at=sync["at"])
            put(db, "execution_position_baselines", key, value)
            db.execute(
                "INSERT INTO te_events(account,kind,payload,created_at) VALUES(?,?,?,?)",
                (
                    account,
                    "position_baseline_adjusted",
                    json.dumps(
                        dict(
                            con_id=cid,
                            previous=previous,
                            actual=str(actual),
                            owned=str(owned),
                            baseline=value,
                            job_id=job["id"],
                        )
                    ),
                    repo.journal.clock().isoformat(),
                ),
            )
    if reuse:
        cached[(account, cid)] = (actual, marks)


def revision_proof(repo, db, a, fills, sync):
    """An empty history alone is never proof of a corrected order."""
    if not sync.get("complete") or not sync.get("history_complete") or not sync.get("_order_proof"):
        return False
    perm = a.get("perm_id")
    terminal = a.get("corrected_terminal") or a.get("terminal_evidence")
    if (
        not perm
        or not terminal
        or terminal.get("perm_id") != perm
        or terminal.get("source") not in {"completed", "status"}
    ):
        return False
    opened, reported = sync["_order_proof"]
    if any(p == perm or (c, o) == (a["client_id"], a["order_id"]) for p, c, o in opened):
        return False
    rows = [f for f in fills if f["attempt_id"] == a["id"]]
    if not rows:
        return False
    qty = sum(int(decimal(f["quantity"])) for f in rows)
    # A corrected terminal matching the revised family is direct evidence.
    # Otherwise an old cumulative requires a complete positive execution match.
    direct = (
        terminal.get("generation") == sync.get("connection_generation")
        and terminal.get("filled") is not None
        and decimal(terminal["filled"]) == qty
        and terminal["status"] in {"Cancelled", "ApiCancelled", "Filled"}
    )
    for f in rows:
        record = reported.get(f["exec_id"])
        if not record:
            if not direct:
                return False
        elif (
            tuple(record[:3]) != (perm, f["con_id"], f["side"])
            or decimal(record[3]) != decimal(f["quantity"])
            or decimal(record[4]) != decimal(f["price"])
        ):
            return False
    if qty > a["quantity"]:
        return False
    # Older attempts may predate revision_row. Require a real revised family
    # or a positively matched late fill on an already settled order.
    row, count = db.execute(
        "SELECT max(rowid),count(*) FROM te_fills WHERE attempt_id=?", (a["id"],)
    ).fetchone()
    if (
        not row
        or row > sync.get("ownership_fill_start", 0)
        or (count == len(rows) and not (a.get("revision_row") and a["state"] == "SETTLED"))
    ):
        return False
    cid = a["contract"]["con_id"]
    if (
        any(
            account == a["account"] and f.get("con_id") in {None, cid}
            for (account, _), f in tuple(repo.pending_fills.items())
        )
        or db.execute(
            "SELECT 1 FROM runtime_values WHERE namespace='execution_event_gaps' "
            "AND json_extract(payload,'$.account')=? AND "
            "(json_extract(payload,'$.con_id') IS NULL OR json_extract(payload,'$.con_id')=?) LIMIT 1",
            (a["account"], cid),
        ).fetchone()
    ):
        return False
    baseline = get(db, "execution_position_baselines", f"{a['account']}:{cid}")
    if baseline is None:
        return False
    lots = [
        json.loads(r[0])
        for r in db.execute(
            "SELECT payload FROM te_lots WHERE account=? AND con_id=?", (a["account"], cid)
        )
    ]
    actual = sync["positions"].get(cid, sync["positions"].get(str(cid), 0))
    if any(l.get("unattributed_qty") for l in lots) or decimal(actual) != decimal(
        baseline["quantity"]
    ) + sum(l["sign"] * l["remaining_qty"] for l in lots):
        return False
    a["fill_reconciliation"] = dict(
        row=row,
        qty=qty,
        raw=a.get("broker_filled"),
        source="terminal" if direct else "executions",
        perm=perm,
        generation=sync.get("connection_generation", 0),
        at=sync["at"],
    )
    return True


def record_revision(repo, a):
    proof = a["fill_reconciliation"]
    with repo.transaction(operation="order.revision") as db:
        current = repo.require("attempts", a["id"], db=db)
        if dict(current, fill_reconciliation=proof) != a:
            raise PositionReconcilePending("REVISION_CHANGED")
        if (
            db.execute("SELECT max(rowid) FROM te_fills WHERE attempt_id=?", (a["id"],)).fetchone()[
                0
            ]
            != proof["row"]
        ):
            raise PositionReconcilePending("REVISION_CHANGED")
        a["revision_row"] = proof["row"]
        if a.get("corrected_terminal"):
            a["terminal_evidence"] = a.pop("corrected_terminal")
            a["broker_status"] = a["terminal_evidence"]["status"]
        a.pop("quantity_conflict", None)
        db.execute("UPDATE te_attempts SET payload=? WHERE id=?", (json.dumps(a), a["id"]))
        repo.verified_positions.pop((a["account"], a["contract"]["con_id"]), None)
        repo.touch(db, a["account"])
