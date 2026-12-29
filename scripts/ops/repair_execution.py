"""Repair a CLOSED group's pinned trade receipts. Default is a private shadow only.

Run with the Projector image. Snapshot the scoped material while the old consumer
still owns the live database, then apply the exact verified receipts under its lock.
Never re-enter the trade intake. The runtime and its source archive are read only.
"""

import argparse
import collections
import gzip
import hashlib
import json
import os
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from doxagent.v2_read.executions import ExecutionProjector
from doxagent.v2_read.formal import FormalProjectors
from doxagent.v2_read.outbox import SourceOutbox
from doxagent.v2_read.projector import native
from doxagent.v2_read.repository import ReadStore, encode
from doxagent.v2_read.trade_repair import rebuild


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def positions(store, first, last):
    require(0 < first <= last and len(str(first)) == len(str(last)), "BAD_SEGMENT")
    with store.connect() as db:
        cursor = db.execute("SELECT position FROM checkpoints WHERE source='runtime'").fetchone()[0]
        rows = db.execute(
            "SELECT event, reason FROM gaps WHERE source='runtime' "
            "AND event BETWEEN ? AND ? ORDER BY event",
            (str(first), str(last)),
        )
        return cursor, {int(v): why for v, why in rows if v.isdigit() and first <= int(v) <= last}


def scope(source, identity):
    with closing(source.connection()) as db:
        db.execute("BEGIN")
        epoch, head, low = db.execute(
            "SELECT epoch,head,retained_floor FROM v2_source_state WHERE source='runtime'"
        ).fetchone()
        value = json.loads(
            db.execute("SELECT payload FROM te_executions WHERE id=?", (identity,)).fetchone()[0]
        )
        require(value["group_state"] == "CLOSED", "ACTIVE_GROUP")
        jobs = {
            v[0] for v in db.execute("SELECT id FROM te_jobs WHERE execution_id=?", (identity,))
        }
        attempts = {
            a[0]
            for job in jobs
            for a in db.execute("SELECT id FROM te_attempts WHERE job_id=?", (job,))
        }
        lots = {leg["id"] for leg in value["legs"]}
        contracts = {
            db.execute("SELECT con_id FROM te_lots WHERE id=?", (lot,)).fetchone()[0]
            for lot in lots
        }
        fills = {
            v[0]: json.loads(v[1])
            for cid in contracts
            for v in db.execute(
                "SELECT exec_id,payload,attempt_id FROM te_fills WHERE account=? AND con_id=?",
                (value["account"], cid),
            )
            if v[2] in attempts
        }

    def matches(event):
        v = native(event)
        table = event["table_name"]
        if table == "te_executions":
            return v["id"] == identity
        if table == "te_jobs":
            return v["execution_id"] == identity
        if table == "te_attempts":
            return v["job_id"] in jobs
        if table == "te_lots":
            return v["id"] in lots
        if table == "te_allocations":
            return v["lot_id"] in lots
        if table == "te_fills":
            return v["attempt_id"] in attempts
        if table == "te_events" and event["row"]["kind"] == "fees":
            return v["exec_id"] in fills and event["row"]["account"] == value["account"]
        return False

    return value, epoch, head, low, matches, fills


def backup(store, folder, group, manifest):
    ticker, eid = group["ticker"], group["id"]
    case = group["intent"]["case_id"]
    keys = [
        ("case", case),
        ("business_provenance", case),
        ("execution", eid),
        ("native:runtime_v2_cases", case),
    ]
    payload = []
    with store.connect() as db:
        manifest["before"] = store.highwater(db)
        for kind, identity in keys:
            item = db.execute(
                "SELECT payload,sort_key,parent,day,source_id,route,valid_from "
                "FROM object_current WHERE kind=? AND ticker=? AND id=?",
                (kind, ticker, identity),
            ).fetchone()
            if item:
                last = db.execute(
                    "SELECT position FROM entity_watermarks WHERE source='runtime' "
                    "AND kind=? AND ticker=? AND id=?",
                    (kind, ticker, identity),
                ).fetchone()
                payload.append(
                    [
                        dict(
                            kind=kind,
                            ticker=ticker,
                            id=identity,
                            data=json.loads(item[0]),
                            sort=item[1],
                            parent=item[2],
                            day=item[3],
                            source_id=item[4],
                            route=item[5],
                        ),
                        last[0] if last else None,
                        item[6],
                    ]
                )
        manifest["previous_counts"] = []
        for name, entity in [
            ("executed_cases", case),
            ("trade_executed", eid),
            ("policy_executed", eid),
        ]:
            current = [
                list(r)
                for r in db.execute(
                    "SELECT day,dimensions,value FROM contributions_current WHERE metric=? AND ticker=? AND entity=?",
                    (name, ticker, entity),
                )
            ]
            manifest["previous_counts"].append([name, entity, current])
            require(not current, "PREVIOUS_CONTRIBUTION_USE_DERIVED_REBUILD")
    require(not store.get("native:te_executions", ticker, eid), "PARTIAL_NATIVE_USE_KNOWN_BACKUP")
    manifest["seed"] = payload
    (folder / "before.json").write_text(encode(manifest))
    target = ReadStore(folder / "shadow.sqlite3")
    target.migrate()
    for item, position, _ in payload:
        target.ingest("runtime", "seed:" + item["kind"], [item], position=position)
    return target


def replay(store, events, gaps, group, log):
    mapper = FormalProjectors(store)
    pending, applied = {}, 0
    times = collections.Counter()

    def apply(event):
        nonlocal applied
        seq = event["seq"]
        started = time.perf_counter()
        records, contributions = mapper(event)
        commit = store.ingest(
            "runtime",
            str(seq) + ":repair:1",
            records,
            contributions=contributions,
            position=seq,
            resolved_gap=str(seq),
            at=event["recorded_at"],
        )
        times[event["table_name"]] += round(1e6 * (time.perf_counter() - started))
        log.write(encode([seq, event["recorded_at"], commit, event["table_name"]]) + "\n")
        applied += 1
        if not applied % 64:
            log.flush()
            time.sleep(0.01)

    seen = set()
    with store.projection_session():
        for event in events:
            table = event["table_name"]
            key = native(event).get("exec_id") if table in {"te_events", "te_fills"} else None
            if event["seq"] in gaps:
                if table == "te_events" and key not in seen:
                    # The Gateway may report fees before the matching execution.
                    pending.setdefault(key, []).append(event)
                    continue
                apply(event)
            if table == "te_fills":
                seen.add(key)
                for fee in pending.pop(key, ()):
                    apply(fee)
        require(not pending and applied == len(gaps), "SOURCE_DEPENDENCY_GAP")
        seq = rebuild(store, group["ticker"], group["id"])
        require(rebuild(store, group["ticker"], group["id"]) == seq, "NON_IDEMPOTENT")
    return dict(repaired=applied, highwater=seq, mapper_ingest_us=times)


def check(store, group, actual):
    ticker, eid = group["ticker"], group["id"]
    rows = ExecutionProjector(store).rows
    fills = rows("fill", ticker, eid)
    summary = store.get("execution", ticker, eid)
    case = store.get("case", ticker, group["intent"]["case_id"])
    require(summary["has_actual_fill"] and case["trade"]["state"] == "EXECUTED", "TRADE_SUMMARY")
    require(
        summary["entry_result"] == group["entry_result"]
        and Decimal(summary["filled_quantity"]["value"]) == Decimal(group["filled_qty"])
        and Decimal(summary["filled_notional_usd"]["value"]) == Decimal(group["filled_notional"]),
        "SUMMARY_AMOUNT",
    )
    native_fills = rows("native:te_fills", ticker, eid)
    require({v["exec_id"] for v in native_fills.values()} == set(actual), "BROKER_FILL_KEYS")
    for v in native_fills.values():
        match = actual[v["exec_id"]]
        for field in ("quantity", "price", "side", "attempt_id"):
            require(v[field] == match[field], "BROKER_FILL_MISMATCH")
    totals, net = {}, Decimal(0)
    for leg in group["legs"]:
        key = leg["id"]
        value = store.get("native:te_lots", ticker, key)
        require(Decimal(value["remaining_qty"]) == 0, "LOT_NOT_CLOSED")
        pnl = rows("realized_pnl", ticker, key)
        items = [f for f in fills.values() if f["role"] == leg["role"]]
        fee = sum(Decimal(f["commission_usd"]["value"]) for f in items)

        def amount(phase, price=False):
            return sum(
                Decimal(f["quantity"]) * (Decimal(f["price"]) if price else 1)
                for f in items
                if f["leg"] == phase
            )

        qty = amount("ENTRY")
        require(qty and qty == amount("EXIT"), "POSITION")
        cash = (amount("EXIT", True) - amount("ENTRY", True)) * (1 if leg["side"] == "BUY" else -1)
        require(
            all(not v["provisional"] for v in pnl.values())
            and abs(sum(Decimal(v["amount"]) for v in pnl.values()) - (cash - fee))
            < Decimal(".000001"),
            "INCOME",
        )
        totals[leg["role"]] = [
            str(x) for x in (qty, amount("ENTRY", True), amount("EXIT", True), fee, cash - fee)
        ]
        net += cash - fee
        with store.connect() as db:
            for entity, v in pnl.items():
                metric = v["environment"].lower() + "_realized_net_pnl"
                row = db.execute(
                    "SELECT value FROM contributions_current WHERE metric=? "
                    "AND ticker=? AND entity=?",
                    (metric, ticker, entity),
                ).fetchone()
                require(row and Decimal(row[0]) == Decimal(v["amount"]), "METRIC_VALUE")
    with store.connect() as db:
        for name, entity in [("trade_executed", eid), ("executed_cases", case["case_id"])]:
            vals = db.execute(
                "SELECT value FROM contributions_current WHERE metric=? AND ticker=? AND entity=?",
                (name, ticker, entity),
            ).fetchall()
            require(len(vals) == 1 and Decimal(vals[0][0]) == 1, "TRADE_COUNT")
    return dict(
        ticker=ticker,
        status=group["group_state"],
        fills=len(fills),
        orders=len(rows("order", ticker, eid)),
        totals=totals,
        net=str(net),
        case=case["trade"]["state"],
        result=summary["entry_result"],
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--read", type=Path, required=True)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--identity", required=True)
    p.add_argument("--first", type=int, required=True)
    p.add_argument("--last", type=int, required=True)
    p.add_argument("--apply-digest")
    p.add_argument("--verify", action="store_true")
    args = p.parse_args()
    started = time.perf_counter()
    os.umask(0o077)
    source, live = SourceOutbox(args.runtime, "runtime"), ReadStore(args.read)
    group, epoch, head, low, matches, fills = scope(source, args.identity)
    folder = args.archive
    cursor, gaps = positions(live, args.first, args.last)
    if args.verify:
        require(not gaps, "UNRESOLVED_GAPS")
        print(encode(check(live, group, fills)))
        return
    require(low < args.first and args.last <= min(head, cursor), "INVALID_BOUNDS")
    if args.apply_digest:
        manifest = json.loads((folder / "before.json").read_text())
        require(
            manifest["epoch"] == epoch
            and manifest["identity"] == args.identity
            and manifest["read"] == str(live.path)
            and manifest["range"] == [args.first, args.last],
            "WRONG_SOURCE",
        )
        coordinates = manifest["coordinates"]
        require(set(gaps) <= set(coordinates), "RECHECK_NEW_GAPS")
    else:
        folder.mkdir(mode=0o700, parents=True)
        coordinates = sorted(gaps)
        manifest = dict(
            epoch=epoch,
            head=head,
            checkpoint=cursor,
            coordinates=coordinates,
            reasons=gaps,
            identity=args.identity,
            read=str(live.path),
            range=[args.first, args.last],
        )
    require(coordinates and len(coordinates) < 10000, "CHECK_BOUNDED_RECEIPTS")
    events = []
    hasher = hashlib.sha256()
    with source.event_reader(serving=True, projection=True) as read:
        for seq in coordinates:
            event = read(seq)
            require(
                event and event["seq"] == seq and matches(event),
                "WRONG_OR_MISSING_RECEIPT:" + str(seq),
            )
            event["source"] = "runtime"
            hasher.update(encode(event).encode())
            events.append(event)
    digest = hasher.hexdigest()
    print(
        encode(
            dict(
                counts=collections.Counter(e["table_name"] for e in events),
                digest=digest,
                checkpoint=cursor,
                head=head,
                pending=len(gaps),
            )
        ),
        flush=True,
    )
    if args.apply_digest:
        from doxagent.trade_execution.worker import WriterLock

        require(
            digest == args.apply_digest == manifest["digest"] == (folder / "passed").read_text(),
            "UNVERIFIED_PACKAGE",
        )
        with WriterLock(Path(str(live.path) + ".projector")):
            require(positions(live, args.first, args.last) == (cursor, gaps), "PROJECTION_MOVED")
            with (folder / "commits.jsonl").open("a") as f:
                summary = replay(live, events, gaps, group, f)
            require(positions(live, args.first, args.last) == (cursor, {}), "UNRESOLVED")
            facts = check(live, group, fills)
    else:
        with gzip.open(folder / "events.jsonl.gz", "wt", compresslevel=1) as f:
            for event in events:
                f.write(encode(event) + "\n")
        manifest["digest"] = digest
        shadow = backup(live, folder, group, manifest)
        with (folder / "shadow.jsonl").open("w") as f:
            summary = replay(shadow, events, gaps, group, f)
        facts = check(shadow, group, fills)
        (folder / "passed").write_text(digest)
    print(encode(dict(elapsed=round(time.perf_counter() - started, 3), **summary, **facts)))


if __name__ == "__main__":
    main()
