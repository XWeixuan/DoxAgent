"""Read-only publisher canary; never submits messages or changes configuration."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace

from doxagent.message_bus_v2.biopharma_sources import initial_sources, listing_recipes
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.message_bus_v2.technology_sources import TechnologyAdapter, TechnologyHttp
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord


@asynccontextmanager
async def permit():
    yield


def body_facts(result):
    text = result.content or ""
    return {
        "outcome": result.diagnostics.get("outcome"),
        "reason": result.reason,
        "chars": len(text),
        "sha256": sha256(text.encode()).hexdigest(),
        "method": result.extraction_method,
        "has_company_4875": "4875" in text,
        "tail_chars": len(text[-300:]),
    }


async def main():
    http = TechnologyHttp()
    ir = PublicHttp()
    adapter = ListingAdapter(TechnologyAdapter(http), http)
    body = TechnologyBodyReader(http)
    slots = asyncio.Semaphore(2)

    async def one_ir(spec):
        async with slots:
            o = {"endpoint": spec.endpoint_id, "at": datetime.now(UTC).isoformat()}
            try:
                c = await ir.fetch(spec)
                ms, _ = parse_listing(spec, c.body)
                o.update(
                    status=c.status,
                    count=len(ms),
                    latest=ms[0].title,
                    url=ms[0].url,
                    basis=ms[0].publication_time_basis,
                    headers={k: c.headers.get(k) for k in ["age", "cache-control"]},
                )
                rec = MediaEnrichmentRecord(
                    "canary",
                    "canary",
                    "corporate_ir_press_releases",
                    spec.owner_ticker,
                    ms[0].title,
                    "",
                    ms[0].url,
                )
                result = await IrBodyReader(ir).extract(
                    SimpleNamespace(
                        message=ms[0], binding=SimpleNamespace(ticker=spec.owner_ticker)
                    ),
                    rec,
                )
                o["body"] = body_facts(result)
            except Exception as e:
                o["error"] = type(e).__name__ + ":" + str(e)[:250]
            print(json.dumps(o), flush=True)

    async def one_source(sid):
        async with slots:
            s = next(v for v in initial_sources() if v.source_id == sid)
            o = {"source": sid, "at": datetime.now(UTC).isoformat()}
            events = []
            token = REQUESTS.set(events)
            try:
                ctx = SimpleNamespace(
                    source=s,
                    checkpoint={},
                    requested_at=datetime.now(UTC),
                    request_permit=permit,
                    ticker="MNOV" if sid.startswith("tdnet") else "ANNX",
                    binding=SimpleNamespace(
                        source_parameters={}, ticker="MNOV" if sid.startswith("tdnet") else "ANNX"
                    ),
                    acquisition_unit="HEAD",
                    window_cutoff=None,
                    force_refresh=False,
                    window_start=None,
                    window_end=None,
                )
                result = await adapter._one(ctx, listing_recipes()[sid][0], shared=False)
                o.update(
                    count=len(result.messages), failures=[v.error_message for v in result.failures]
                )
                ms = result.messages
                if sid.startswith("tdnet"):
                    ms = [
                        RawMessageInput(
                            external_id="tdnet-canary",
                            title="2026年12月期 第3四半期決算短信〔米国基準〕（連結）",
                            url="https://www.release.tdnet.info/inbs/140120261112575868.pdf",
                            published_at=datetime(2026, 11, 12, 23, tzinfo=UTC),
                            publication_time_basis="EXACT",
                            raw_payload={"security_code": "4875"},
                        )
                    ]
                    o["historical_pdf_canary"] = True
                if ms:
                    m = ms[0]
                    rec = MediaEnrichmentRecord(
                        "canary", "canary", sid, ctx.ticker, m.title, "", m.url
                    )
                    o.update(latest=m.title, url=m.url, basis=m.publication_time_basis)
                    o["body"] = body_facts(
                        await body.extract(SimpleNamespace(source=s, message=m), rec)
                    )
                o["requests"] = [
                    {
                        k: v
                        for k, v in e.items()
                        if k
                        in [
                            "physical_request_id",
                            "status_code",
                            "request_method",
                            "response_received_at",
                            "error_type",
                        ]
                    }
                    for e in events
                ]
            except Exception as e:
                o["error"] = type(e).__name__ + ":" + str(e)[:250]
            finally:
                REQUESTS.reset(token)
            print(json.dumps(o), flush=True)

    try:
        await asyncio.gather(
            *(
                one_ir(s)
                for s in initial_endpoints()
                if s.owner_ticker in {"ANNX", "ORKA", "MNOV", "BIOA"}
            ),
            one_source("tdnet_medicinova"),
            one_source("ema_chmp_highlights"),
        )
    finally:
        await ir.close()
        await http.close()


if __name__ == "__main__":
    asyncio.run(main())
