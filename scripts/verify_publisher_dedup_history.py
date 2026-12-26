"""Offline historical release replay. No network, production DB or model calls."""

import argparse
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from doxagent.content_enrichment.release_links import release_key
from doxagent.message_bus_v2.advanced_deduplication import AdvancedDeduplication
from doxagent.message_bus_v2.publisher_deduplication import PublisherDeduplication
from doxagent.message_bus_v2.schema import RawMessageInput


def source(sid):
    return SimpleNamespace(source_id=sid, advanced_dedup_enabled=True, delivery_mode="production")


def check_rows(rows, engine):
    result = []
    for index, (m, sid) in enumerate(rows):
        f = engine.features(m, source(sid))
        hit, _ = engine.check(f)
        if not hit:
            engine.remember(f, str(index), 1e9)
        result.append(dict(url=m.url, ticker=m.ticker, accepted=not hit, hit=hit))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--history", type=Path, required=True)
    p.add_argument("--nwd-cases", type=Path, required=True)
    p.add_argument("--publisher-links", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    history = json.loads(args.history.read_text(encoding="utf-8-sig"))
    aliases = {}
    for proof in json.loads(args.publisher_links.read_text()):
        for url in proof["aliases"]:
            aliases[release_key(url)[0]] = proof["aliases"]
    nwd = []
    for row in sorted(
        json.loads(args.nwd_cases.read_text(encoding="utf-8-sig"))["cases"],
        key=lambda r: r["created_at"],
    ):
        m = RawMessageInput.model_validate(row["message"])
        md = {
            **m.metadata,
            "media_enrichment": {
                **m.metadata.get("media_enrichment", {}),
                "publisher_release_urls": aliases.get(release_key(m.url)[0], []),
            },
        }
        nwd.append((m.model_copy(update={"ticker": "NWD", "metadata": md}), row["source_id"]))
    regions = []
    pairs = [
        *history["prn_pairs"],
        [{"url": a["url"], "message": a["result"]} for a in history["articles"]],
    ]
    for pair in pairs:
        rows = [
            (
                RawMessageInput.model_validate(a["message"]).model_copy(update={"ticker": "MU"}),
                "synoptic_prnewswire"
                if a["message"].get("metadata", {}).get("provider") == "synoptic"
                else "prnewswire_massive",
            )
            for a in pair
        ]
        old = check_rows(rows, AdvancedDeduplication(clock=lambda: 1e9))
        new = check_rows(rows, PublisherDeduplication(clock=lambda: 1e9))
        regions.append(
            dict(
                title=rows[0][0].title,
                urls=[r[0].url for r in rows],
                body_lengths=[len(r[0].body or "") for r in rows],
                old_accepted=sum(r["accepted"] for r in old),
                new_accepted=sum(r["accepted"] for r in new),
            )
        )
    ordinary = []
    for c in history["cases"]:
        if not c.get("source"):
            continue
        s = c["source"]
        m = RawMessageInput(
            title=s["snapshot"]["title"],
            body=s["snapshot"]["body"],
            url=s["url"],
            source=s["snapshot"].get("source_name") or s["source_id"],
            published_at=s["published_at"],
            raw_payload={},
            metadata={"language": "en", "content_evidence": {"kind": "FULL"}},
        )
        ordinary.append((m.model_copy(update={"ticker": c["ticker"]}), c["source_id"]))
    out = dict(
        case_headers_screened=len(history["cases"]),
        full_ordinary_cases=len(ordinary),
        ordinary=check_rows(ordinary, PublisherDeduplication(clock=lambda: 1e9)),
        prn_candidate_groups=history["prn_groups"],
        regional_pairs=regions,
        nwd=check_rows(nwd, PublisherDeduplication(clock=lambda: 1e9)),
    )
    assert all(r["accepted"] for r in out["ordinary"])
    lg = next(r for r in regions if r["title"].startswith("LG ELECTRONICS"))
    assert lg["old_accepted"] == 1 and lg["new_accepted"] == 2
    assert regions[-1]["new_accepted"] == 1  # Cached HitGen regional editions.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            dict(
                nwd_inputs=len(nwd),
                nwd_accepted=sum(r["accepted"] for r in out["nwd"]),
                ordinary_retained=len(ordinary),
                pairs=len(regions),
                pair_acceptance=Counter(r["new_accepted"] for r in regions),
            )
        )
    )


if __name__ == "__main__":
    main()
