"""Offline front-chain measurements on complete, public production capture windows."""

import argparse
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.nwd.entities import Securities
from doxagent.nwd.freshness import publication
from doxagent.nwd.rules import screen


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def percentile(values, fraction):
    return round(sorted(values)[int((len(values) - 1) * fraction)], 3) if values else None


def evaluate(capture, universe):
    timings, rows, accepted_times, counts, delays = [], [], [], Counter(), []
    for article in capture["articles"]:
        source = article["source_id"]
        data = article.get("result") or article["message"]
        message = RawMessageInput.model_validate(data)
        observed = stamp(
            article.get("initial_result_at")
            or article.get("acquired_at")
            or article["first_seen_at"]
        )
        started = time.perf_counter()
        pub = publication(message, source, first_seen_at=article.get("first_seen_at"))
        candidates, rule = screen(message, universe)
        reason = (pub.admission(observed) if pub else "TIME_UNKNOWN") or rule
        if article.get("outcome") not in {"FULL", "SHORT_FULL"}:
            reason = "NO_FULL_BODY"
        timings.append((time.perf_counter() - started) * 1000)
        counts[(source, reason or "PASS")] += 1
        if article.get("initial_result_at"):
            delays.append(
                (
                    stamp(article["initial_result_at"]) - stamp(article["first_seen_at"])
                ).total_seconds()
                * 1000
            )
        if reason is None:
            accepted_times.append(observed.timestamp())
        rows.append(
            dict(
                article_key=article["article_key"],
                source_id=source,
                outcome=reason or "PASS",
                candidates=candidates,
                observed_at=observed.isoformat(),
                publication=pub.model_dump(mode="json") if pub else None,
            )
        )
    accepted_times.sort()
    peaks = {}
    for width in (1, 10, 60):
        left, peak = 0, 0
        for right, value in enumerate(accepted_times):
            while value - accepted_times[left] >= width:
                left += 1
            peak = max(peak, right - left + 1)
        peaks[str(width)] = peak
    return dict(
        since=capture.get("since"),
        until=capture.get("until"),
        complete=capture.get("complete", False),
        universe=universe.version,
        articles=len(rows),
        w4n_pre_dedup=len(accepted_times),
        peak_rolling_seconds=peaks,
        per_source={
            sid: {reason: n for (source, reason), n in counts.items() if source == sid}
            for sid in sorted({r["source_id"] for r in rows})
        },
        filter_ms=dict(
            p50=percentile(timings, 0.5), p95=percentile(timings, 0.95), max=max(timings, default=0)
        ),
        baseline_body_ms=dict(
            n=len(delays), p50=percentile(delays, 0.5), p95=percentile(delays, 0.95)
        ),
        rows=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(
        json.loads(args.capture.read_text(encoding="utf-8-sig")),
        Securities.load("src/doxagent/nwd/securities.json"),
    )
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False))
