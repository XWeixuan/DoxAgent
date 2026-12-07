"""Read-only LEU/TEM/NTRA publisher listing/BODY acceptance; no Bus intake or model calls."""

import argparse
import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from doxagent.message_bus_v2.aviation_sources import initial_sources as aviation_sources
from doxagent.message_bus_v2.biopharma_sources import initial_sources as bio_sources
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.defense_body import DefenseBodyReader
from doxagent.message_bus_v2.defense_sources import initial_sources as defense_definitions
from doxagent.message_bus_v2.energy_body import EnergyBodyReader
from doxagent.message_bus_v2.energy_catalog import SOURCES as ENERGY
from doxagent.message_bus_v2.energy_catalog import initial_sources as energy_sources
from doxagent.message_bus_v2.energy_sources import parse_listing as parse_energy
from doxagent.message_bus_v2.nuclear_health_sources import initial_sources, listing_recipes
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.space_sources import initial_sources as space_sources
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.message_bus_v2.technology_sources import TechnologyAdapter, TechnologyHttp
from doxagent.message_bus_v2.technology_sources import initial_sources as tech_sources
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord


@asynccontextmanager
async def permit():
    yield


TICKERS = ("LEU", "TEM", "NTRA")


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
        s.source_id: s
        for s in [
            *initial_sources(),
            *tech_sources(),
            *defense_definitions(),
            *aviation_sources(),
            *space_sources(),
            *bio_sources(),
            *energy_sources(),
        ]
    }

    async def one(sid, index, recipe, ticker="LEU"):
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
                    binding=SimpleNamespace(ticker=ticker, source_parameters={}),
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
                            if not x.raw_payload.get("publisher_access")
                            and x.publication_time_basis != "UNKNOWN_FIRST_SEEN"
                        ),
                        result.messages[0],
                    )
                    rec = MediaEnrichmentRecord(
                        "readonly", "readonly", sid, ticker, m.title, "", m.url
                    )
                    job = SimpleNamespace(
                        source=source, message=m, binding=SimpleNamespace(ticker=ticker)
                    )
                    async with asyncio.timeout(55):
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
                capture_dir = Path("/tmp/leumed-ir-captures")
                capture_dir.mkdir(exist_ok=True)
                (capture_dir / (spec.endpoint_id + ".txt")).write_text(c.body)
                messages, _ = parse_ir(spec, c.body)
                output["count"] = len(messages)
                if not args.list_only:
                    m = messages[0]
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

    async def extra(sid, url):
        async with slots:
            o = {
                "source": sid,
                "url": url,
                "at": datetime.now(UTC).isoformat(),
                "historical_sample": sid == "cms_medicare_coverage",
            }
            try:
                if sid == "cms_medicare_coverage":
                    m = RawMessageInput(
                        external_id=url,
                        raw_payload={},
                        title="Next Generation Sequencing (NGS)",
                        url=url,
                        published_at=datetime(2020, 1, 27, tzinfo=UTC),
                        publication_time_basis="DATE",
                    )
                    reader = body
                else:
                    spec = ENERGY[sid]
                    c = await http.fetch(url, spec)
                    o["status"] = c.status
                    if sid == "power_magazine_energy":
                        from doxagent.message_bus_v2.rss_http_race import RECIPES as races
                        from doxagent.message_bus_v2.rss_http_race import (
                            parse_listing as parse_race,
                        )

                        ms = parse_race(races[sid][-1], spec, c.text, datetime.now(UTC))
                    else:
                        ms = parse_energy(spec, c.text, url, datetime.now(UTC))
                    o["count"] = len(ms)
                    m = ms[0]
                    reader = EnergyBodyReader(http)
                rec = MediaEnrichmentRecord("readonly", "readonly", sid, "LEU", m.title, "", m.url)
                r = await reader.extract(SimpleNamespace(source=definitions[sid], message=m), rec)
                o.update(
                    title=m.title,
                    body_outcome=r.diagnostics.get("outcome"),
                    body_reason=r.reason,
                    body_chars=len(r.content or ""),
                )
            except Exception as e:
                o["error"] = type(e).__name__ + ":" + str(e)[:200]
            print(json.dumps(o), flush=True)

    recipes = listing_recipes()
    from doxagent.message_bus_v2.public_listing import RECIPES

    recipes.update(
        {
            "fda_release": RECIPES["fda_release"][-2:],
            "fiercebiotech_biotech": RECIPES["fiercebiotech_biotech"][-2:],
            "stat_biotech_trials": RECIPES["stat_biotech_trials"][-1:],
        }
    )
    planned = [
        (
            sid,
            i,
            r,
            "LEU"
            if sid
            in {
                "nucnet_news",
                "yonhap_energy_resources",
                "leu_nuclear_partners",
                "interfax_rosatom",
            }
            else "TEM",
        )
        for sid, rs in recipes.items()
        for i, r in enumerate(rs)
    ]
    try:
        await asyncio.gather(
            *(
                one(sid, i, r, ticker)
                for sid, i, r, ticker in planned
                if not args.source or sid == args.source
            ),
            *(
                extra(sid, url)
                for sid, url in [
                    ("doe_energy_news", "https://www.energy.gov/nnsa/listings/nnsa-news"),
                    ("power_magazine_energy", "https://www.powermag.com/category/fuel/"),
                    (
                        "cms_medicare_coverage",
                        "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=372&ncdver=2",
                    ),
                ]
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
