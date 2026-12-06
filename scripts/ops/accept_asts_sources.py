"""Read-only space publisher listing/BODY acceptance; no Bus intake or model calls."""

import argparse
import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from doxagent.message_bus_v2.aviation_sources import listing_recipes as aviation_recipes
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.defense_body import DefenseBodyReader
from doxagent.message_bus_v2.defense_sources import initial_sources as defense_definitions
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.space_sources import (
    FCC_QUERIES,
    endpoint_recipes,
    initial_sources,
    listing_recipes,
)
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.message_bus_v2.technology_sources import TechnologyAdapter, TechnologyHttp
from doxagent.message_bus_v2.technology_sources import initial_sources as tech_sources
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord


@asynccontextmanager
async def permit():
    yield


TICKERS = ("ASTS",)


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source")
    p.add_argument("--query", default="AST SpaceMobile")
    p.add_argument("--list-only", action="store_true")
    args = p.parse_args()
    http = TechnologyHttp()
    ir_http = PublicHttp()
    slots = asyncio.Semaphore(2)
    adapter = ListingAdapter(TechnologyAdapter(http), http)
    body = TechnologyBodyReader(http)
    defense_body = DefenseBodyReader()
    definitions = {
        s.source_id: s for s in [*initial_sources(), *tech_sources(), *defense_definitions()]
    }

    async def one(sid, index, recipe, ticker="ASTS"):
        async with slots:
            source = definitions[sid]
            start = time.monotonic()
            now = datetime.now(UTC)
            output = {"source": sid, "entry": index, "ticker": ticker, "at": now.isoformat()}
            events = []
            token = REQUESTS.set(events)
            try:
                context = SimpleNamespace(
                    source=source,
                    checkpoint={"listings": {recipe.url: {"baseline": True}}}
                    if recipe.parser == "space_fcc_icfs"
                    else {},
                    requested_at=now,
                    request_permit=permit,
                    ticker=ticker,
                    binding=SimpleNamespace(
                        ticker=ticker, source_parameters=FCC_QUERIES.get(ticker, {})
                    ),
                    acquisition_unit="HEAD",
                    window_cutoff=None,
                    force_refresh=False,
                    window_start=None,
                    window_end=None,
                    query_plan={"queries": [{"query": args.query}]},
                )
                result = (
                    await adapter.poll(context)
                    if sid == "aes_abstract_search"
                    else await adapter._one(context, recipe, shared=False)
                )
                output.update(
                    count=len(result.messages),
                    failures=[f.error_message for f in result.failures],
                    acquisition=result.acquisition_metadata,
                    seconds=round(time.monotonic() - start, 3),
                )
                if result.messages and not args.list_only:
                    m = next(
                        (
                            x
                            for x in result.messages
                            if x.raw_payload.get("fcc_record", {}).get("documents")
                        ),
                        result.messages[0],
                    )
                    rec = MediaEnrichmentRecord(
                        "readonly", "readonly", sid, ticker, m.title, "", m.url
                    )
                    job = SimpleNamespace(
                        source=source, message=m, binding=SimpleNamespace(ticker=ticker)
                    )
                    async with asyncio.timeout(40):
                        r = await (
                            defense_body
                            if sid in {"aviationweek_rocketlab", "breakingdefense_space"}
                            else body
                        ).extract(job, rec)
                    output.update(
                        title=m.title,
                        url=m.url,
                        published_at=m.published_at.isoformat(),
                        basis=m.publication_time_basis,
                        body_outcome=r.diagnostics.get("outcome"),
                        body_reason=r.reason,
                        body_chars=len(r.content or ""),
                        body_method=r.extraction_method,
                        body_published_at=r.diagnostics.get("publisher_published_at"),
                    )
                    if not r.succeeded:
                        c = await http.fetch(m.url, body.sources[sid])
                        folder = Path("/tmp/asts-body-pages")
                        folder.mkdir(exist_ok=True)
                        (folder / (sid + ".private.html")).write_text(c.text)
            except Exception as exc:
                output["error"] = type(exc).__name__ + ":" + str(exc)[:250]
            finally:
                REQUESTS.reset(token)
            print(json.dumps(output), flush=True)

    async def ir_one(spec):
        async with slots:
            output = {
                "source": "corporate_ir_press_releases",
                "endpoint": spec.endpoint_id,
                "at": datetime.now(UTC).isoformat(),
            }
            try:
                c = await ir_http.fetch(spec)
                output.update(
                    status=c.status,
                    headers={k: c.headers.get(k) for k in ("age", "cache-control", "date")},
                )
                if c.status != 200:
                    raise ValueError("ir_http_" + str(c.status))
                messages, _ = parse_ir(spec, c.body)
                output["count"] = len(messages)
                if not args.list_only:
                    m = next((x for x in messages if "AST SpaceMobile" in x.title), messages[0])
                    record = MediaEnrichmentRecord(
                        "readonly",
                        "readonly",
                        "corporate_ir_press_releases",
                        spec.owner_ticker,
                        m.title,
                        "",
                        m.url,
                    )
                    r = await IrBodyReader(ir_http).extract(
                        SimpleNamespace(
                            message=m, binding=SimpleNamespace(ticker=spec.owner_ticker)
                        ),
                        record,
                    )
                    output.update(
                        title=m.title,
                        url=m.url,
                        basis=m.publication_time_basis,
                        body_outcome=r.diagnostics.get("outcome"),
                        body_reason=r.reason,
                        body_chars=len(r.content or ""),
                    )
            except Exception as exc:
                output["error"] = type(exc).__name__ + ":" + str(exc)[:250]
            print(json.dumps(output), flush=True)

    planned = [
        (sid, i, r, "ASTS")
        for sid, rs in listing_recipes().items()
        if sid != "fcc_space_filings"
        for i, r in enumerate(rs)
    ]
    planned += [
        ("aviationweek_rocketlab", 2, aviation_recipes()["aviationweek_rocketlab"][2], "ASTS")
    ]
    for ticker in ("ASTS", "RKLB"):
        b = SimpleNamespace(ticker=ticker, source_parameters=FCC_QUERIES[ticker])
        planned += [
            ("fcc_space_filings", i, r, ticker) for i, r in enumerate(endpoint_recipes(None, b))
        ]
    try:
        await asyncio.gather(
            *(
                one(sid, i, r, ticker)
                for sid, i, r, ticker in planned
                if not args.source or sid == args.source
            ),
            *(
                ir_one(s)
                for s in initial_endpoints()
                if s.owner_ticker in TICKERS and (not args.source or args.source == s.endpoint_id)
            ),
        )
    finally:
        await http.close()
        await ir_http.close()
        await defense_body.close()


if __name__ == "__main__":
    asyncio.run(main())
