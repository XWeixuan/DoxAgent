"""Single-ID, single-flight order reducer. Elapsed time is never proof of cancellation."""

from datetime import datetime

from .strategy import decimal

TERMINAL = {"Cancelled", "ApiCancelled", "Filled"}
WORKING = {"Submitted", "PreSubmitted"}


def terms(a):
    c = a["contract"]
    return dict(
        client_id=a["client_id"],
        order_id=a["order_id"],
        order_ref=a["order_ref"],
        con_id=c["con_id"],
        side=a["side"],
        order_type=a["order_type"],
        exchange=c["exchange"],
        tif="DAY",
        outside_rth=c["exchange"] != "EARLY" and a["session"] != "RTH",
        include_early=bool(c.get("include_early")),
        total=int(a["quantity"]),
        price=str(a["limit_price"]),
    )


def match_echo(expected, event):
    if (
        event.get("status") not in WORKING
        or event.get("why_held")
        or event.get("price_cap")
        or event.get("source") == "completed"
        or not event.get("perm_id")
    ):
        return False
    return all(
        k in event
        and (decimal(event[k]) == decimal(v) if k in {"price", "total"} else event[k] == v)
        for k, v in expected.items()
    )


def compatible(a, event):
    for k in ("perm_id", "order_ref", "client_id", "order_id"):
        if event.get(k) not in (None, "", 0, -1) and a.get(k) and a[k] != event[k]:
            raise ValueError("ORDER_IDENTITY_CONFLICT")
    if event.get("con_id") and a["contract"]["con_id"] != event["con_id"]:
        raise ValueError("ORDER_CONTRACT_CONFLICT")


def reduce_order(a, event):
    compatible(a, event)
    status = event.get("status")
    if event.get("synthetic"):
        return a
    a["broker_seen"] = True
    if event.get("perm_id"):
        a["perm_id"] = event["perm_id"]
    terminal = a.get("terminal_evidence")
    if terminal and status not in TERMINAL:
        return a
    filled = event.get("filled")
    if filled is not None:
        filled = decimal(filled)
        if filled < decimal(a.get("broker_filled", 0)) and status not in TERMINAL:
            # A late working packet cannot decrease the cumulative watermark.
            return a
        if (
            filled < 0
            or filled > decimal(a["quantity"])
            or filled < decimal(a.get("broker_filled", 0))
        ):
            if (terminal and status in TERMINAL and event.get("perm_id") == a.get("perm_id")
                    and matched_revision(a, filled)):
                return a
            a["quantity_conflict"] = True
            if (status in TERMINAL and 0 <= filled <= decimal(a["quantity"])
                    and event.get("perm_id") and event.get("source") in {"status", "completed"}):
                a["corrected_terminal"] = dict(status=status, filled=str(filled),
                    generation=event.get("connection_generation"), source=event["source"],
                    received_at=event.get("received_at"), perm_id=event["perm_id"])
            return a
        a["broker_filled"] = str(filled)
    if status in TERMINAL:
        a["broker_status"] = status
        if terminal and filled is None:
            return a
        a["terminal_evidence"] = dict(
            status=status,
            filled=None if filled is None else str(filled),
            generation=event.get("connection_generation"),
            source=event.get("source"),
            received_at=event.get("received_at"),
            perm_id=event.get("perm_id"),
        )
        return a
    if a["state"] in {"SETTLED", "NOT_SENT"}:
        return a
    # openOrder has no evidence of a cap being lifted. Ignore out-of-order
    # status fields, but never discard a higher cumulative fill watermark.
    if "why_held" in event or "price_cap" in event:
        stamp = event.get("received_at") or 0
        generation = event.get("connection_generation") or 0
        prior = a.get("restriction_clock")
        if prior and (
            (generation and generation < prior[0])
            or (generation <= prior[0] and stamp and stamp < prior[1])
        ):
            return a
        if "price_cap" in event:
            a.pop("cap_hint", None)
            a["price_cap"] = event["price_cap"] or 0
        if "why_held" in event:
            a["why_held"] = event["why_held"]
        a["restricted"] = bool(a.get("why_held") or a.get("price_cap"))
        if stamp or a["restricted"]:
            a["restriction_clock"] = [generation, stamp]
    a["broker_status"] = status
    a["held"] = bool(a.get("restricted") or status == "Inactive")
    if (
        a.get("cancel_intent")
        and event.get("snapshot_started", 0)
        > datetime.fromisoformat(a["cancel_intent"]["at"]).timestamp()
        and any(
            match_echo(t, event)
            for t in (a.get("confirmed"), (a.get("pending") or {}).get("terms"))
            if t
        )
    ):
        a["working_after_cancel"] = True
    pending = a.get("pending")
    if not pending or event.get("connection_generation") != pending["generation"]:
        return a
    if event.get("received_at") and event["received_at"] < pending["requested_ts"]:
        return a
    snapshot = event.get("snapshot_started", 0) >= pending["requested_ts"]
    if event.get("snapshot_started") and not snapshot:
        return a
    if a["held"]:
        return a
    if match_echo(pending["terms"], event) and (snapshot or not pending.get("ambiguous")):
        a["confirmed"] = pending["terms"]
        a["limit_price"] = pending["terms"]["price"]
        a.pop("refused", None)
        a["confirmed_at"] = event.get("received_at")
        a.pop("pending")
        if not a.get("cancel_intent"):
            a["state"] = "WORKING"
    elif (
        snapshot
        and pending.get("error")
        and a.get("confirmed")
        and match_echo(a["confirmed"], event)
    ):
        a["refused"] = a.pop("pending")
    return a


def reconcile_need(a, effective, generation):
    terminal = a.get("terminal_evidence")
    if matched_revision(a, effective) and terminal:
        return "SETTLE" if a["fill_reconciliation"]["generation"] == generation else "RECOVER"
    if a.get("corrected_terminal") or (terminal and a.get("revision_row")
                                       and decimal(a.get("broker_filled", 0)) != effective):
        return "RECOVER"
    if a.get("quantity_conflict"):
        return "RECOVER"
    if not terminal:
        return "OPEN" if a.get("pending") or a.get("cancel_intent") else "HOLD"
    if (
        terminal.get("filled") is None
        or not terminal.get("perm_id")
        or terminal.get("source") not in {"status", "completed"}
    ):
        return "RECOVER"
    if decimal(terminal["filled"]) != effective:
        return "EXECUTIONS"
    if terminal["status"] == "Filled" and effective != a["quantity"]:
        return "RECOVER"
    if terminal["generation"] != generation and a.get("reconciled_generation") != generation:
        return "RECOVER"
    return "SETTLE"


def versions(a):
    for item in (a.get("confirmed"), (a.get("pending") or {}).get("terms")):
        if item:
            yield decimal(item["price"])


def choose_action(a, target, qty, session, modify):
    if not a:
        return "NEW" if target and qty else "HOLD"
    if a.get("terminal_evidence") or a.get("cancel_intent"):
        return "CHECK"
    if a["session"] != session or a["quantity"] != qty:
        return "CANCEL"
    if not target or a.get("pending") or a.get("held") or not a.get("confirmed"):
        return "HOLD"
    for t in (a["confirmed"], (a.get("refused") or {}).get("terms")):
        if t and decimal(t["price"]) == decimal(target["limit_price"]):
            return "HOLD"
    if not modify and target["mode"] == "ACTIVE":
        # Avoid a cancel gap if the existing limit still crosses at a price
        # that already respects the newly calculated cap.
        buy = a["side"] == "BUY"
        old = decimal(a["confirmed"]["price"])
        latest = decimal(target["limit_price"])
        touch = decimal(target["prices"][1 if buy else 0])
        if touch <= old <= latest if buy else latest <= old <= touch:
            return "HOLD"
    return "REPRICE" if modify else "CANCEL"


def matched_revision(a, quantity):
    proof = a.get("fill_reconciliation")
    return (proof and proof["row"] == a.get("revision_row")
            and proof["qty"] == quantity and proof["raw"] == a.get("broker_filled")
            and proof["perm"] == a.get("perm_id") and not a.get("corrected_terminal"))
