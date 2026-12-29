from tests.test_target_entry import fixture, start, step
from doxagent.v2_read.trade_repair import rebuild
from doxagent.v2_read.repository import ReadStore
from doxagent.v2_read.formal import FormalProjectors
from doxagent.v2_read.outbox import SourceOutbox


def test_derived_rebuild(tmp_path):
    root = tmp_path
    data = fixture.__wrapped__(root)
    clock, r, rev, e, b = data
    so = SourceOutbox(r.journal.path, "runtime")
    so.migrate()
    a = r.admit
    r.admit = lambda v: a(dict(v, case_id="case-lab"))
    start(data, name="trade:lab")
    b.mode = "fill"
    for i in range(3):
        step(data, "trade:lab:entry")
    assert r.get("executions", "trade:lab")["entry_result"] == "FILLED"
    events = [
        dict(v, source="runtime") for v in so.read(0, 500) if v["table_name"].startswith("te_")
    ]
    last = max(x["seq"] for x in events if x["table_name"] == "te_executions")
    assert last > max(x["seq"] for x in events if x["table_name"] == "te_fills")

    def init(dbname):
        st = ReadStore(root / dbname)
        st.migrate()
        st.ingest(
            "fixture",
            "start",
            [
                dict(
                    kind="business_provenance",
                    ticker="MU",
                    id="case-lab",
                    data={"basis": "TEST_FIXTURE"},
                )
            ],
        )
        return st

    def apply(st, x, suffix):
        out, counts = FormalProjectors(st)(x)
        return st.ingest(
            "runtime",
            str(x["seq"]) + suffix,
            out,
            contributions=counts,
            position=x["seq"],
            resolved_gap=str(x["seq"]) if suffix else None,
        )

    def state(st):
        val = st.get("execution", "MU", "trade:lab")
        with st.connect() as db:

            def n(q):
                return db.execute(q).fetchone()[0]

            return dict(
                fills=n("select count(*) from object_current where kind='native:te_fills'"),
                gaps=n("select count(*) from gaps"),
                watermark=n("select position from entity_watermarks where kind='execution'"),
                quantity=val.get("main_quantity"),
                entry=val.get("entry_result"),
                fields={
                    k: v
                    for k, v in val.items()
                    if k
                    in (
                        "outcome",
                        "trade_result",
                        "entry_quantity",
                        "reason",
                        "status",
                        "result",
                        "trade_outcome",
                        "filled_quantity",
                        "entry_filled_qty",
                        "terminal_reason",
                        "entry_filled_quantity",
                    )
                },
                metrics=[
                    list(z)
                    for z in db.execute(
                        "select metric,ticker,day,value from metric_buckets_current order by ticker"
                    )
                ],
            )

    clean = init("clean.db")
    mixed = init("mixed.db")
    for x in events:
        apply(clean, x, "")
        mixed.ingest("runtime", str(x["seq"]), [], position=x["seq"], gap="LAB")
    high = next(x for x in events if x["seq"] == last)
    apply(mixed, high, ":repair:1")
    for x in events:
        if x["seq"] != last:
            apply(mixed, x, ":repair:1")
    bad = state(mixed)
    apply(mixed, high, ":recompute")
    same = state(mixed)
    assert bad == same and bad != state(clean)
    seq = rebuild(mixed, "MU", "trade:lab")
    assert state(mixed) == state(clean)
    assert rebuild(mixed, "MU", "trade:lab") == seq
    apply(mixed, events[0], ":stale")
    assert state(mixed) == state(clean)
