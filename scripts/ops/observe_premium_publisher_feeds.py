"""Bounded first-visible comparison; metadata only, no Bus writes or scheduler."""

import argparse
import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

from lxml import html

from doxagent.message_bus_v2.premium_publishers import (
    SUBSCRIBER_FEED,
    canonical_url,
    parse_feed,
    subscriber_headers,
)
from doxagent.message_bus_v2.technology_sources import TechnologyHttp, TechnologySource


def items(key, text, url):
    sid = "the_information_massive" if key.startswith("ti-") else "financial_times_massive"
    if key.endswith("html"):
        rows = {}
        for a in html.fromstring(text).xpath("//a[@href]"):
            try:
                target = canonical_url(sid, urljoin(url, a.get("href")))
            except ValueError:
                continue
            title = " ".join(a.text_content().split())
            if title:
                rows[target] = {"url": target, "title": title}
        return list(rows.values())
    return [
        {
            "url": m.url,
            "title": m.title,
            "published": m.raw_payload["feed_reported_published_at"],
            "updated": m.raw_payload["updated_at"],
        }
        for m in parse_feed(sid, text, datetime.now(UTC))
    ]


async def observe(args):
    urls = {
        "ti-feed": "https://www.theinformation.com/feed",
        "ti-subscriber": SUBSCRIBER_FEED,
        "ti-latest-html": "https://www.theinformation.com/?view=recent",
        "ti-briefings-html": "https://www.theinformation.com/briefings",
        "ft-rss": "https://www.ft.com/news-feed?format=rss",
        "ft-latest-html": "https://www.ft.com/news-feed",
    }
    if args.sections:
        urls.update(
            {
                "ft-" + s: "https://www.ft.com/" + s + "?format=rss"
                for s in ["technology", "companies", "markets", "world", "commodities"]
            }
        )
    headers = (
        subscriber_headers() if os.environ.get("DOXAGENT_THE_INFORMATION_RSS_AUTH_FILE") else {}
    )
    http = TechnologyHttp()
    slots = asyncio.Semaphore(2)
    state, due, last_ok = {}, {}, {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    async def one(key, url):
        async with slots:
            row = {"key": key, "url": url, "at": time.time()}
            interval = 20
            try:
                sid = (
                    "the_information_massive"
                    if key.startswith("ti-")
                    else "financial_times_massive"
                )
                spec = TechnologySource(
                    sid,
                    sid,
                    "theinformation.com" if key.startswith("ti-") else "ft.com",
                    (),
                    (),
                    route="direct",
                )
                r = await asyncio.wait_for(
                    http.fetch(url, spec, headers=headers if key == "ti-subscriber" else None), 18
                )
                row.update(
                    response_at=time.time(),
                    status=r.status,
                    cache={
                        k: v
                        for k, v in r.headers.items()
                        if k in {"age", "date", "etag", "last-modified", "cache-control"}
                    },
                )
                if r.status != 200:
                    raise ValueError("http_" + str(r.status))
                parsed = items(key, r.text, r.url)
                if not parsed:
                    raise ValueError("no_article_links")
                current = {m["url"]: m for m in parsed}
                baseline = key not in state
                row.update(
                    baseline=baseline,
                    items=parsed,
                    new=[
                        {
                            **m,
                            "last_absent_at": last_ok.get(key),
                            "first_present_at": row["response_at"],
                        }
                        for u, m in current.items()
                        if not baseline and u not in state[key]
                    ],
                )
                state[key] = current
                last_ok[key] = row["response_at"]
            except Exception as exc:
                row["error"] = type(exc).__name__
                interval = 120
            due[key] = time.monotonic() + interval
            with args.output.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")

    try:
        while time.monotonic() - started < args.seconds:
            await asyncio.gather(
                *(one(k, u) for k, u in urls.items() if time.monotonic() >= due.get(k, 0))
            )
            await asyncio.sleep(1)
    finally:
        await http.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=int, default=900)
    p.add_argument("--sections", action="store_true", help="Include five FT coverage controls")
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if not 1 <= a.seconds <= 1800:
        p.error("--seconds must be between 1 and 1800")
    asyncio.run(observe(a))


if __name__ == "__main__":
    main()
