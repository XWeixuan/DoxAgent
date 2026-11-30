"""Read-only real adapters and FULL-body acceptance; no Bus injection or model calls."""

import asyncio, json
from contextlib import asynccontextmanager
from datetime import datetime, UTC
from types import SimpleNamespace
from doxagent.message_bus_v2.materials_sources import initial_sources, listing_recipes
from doxagent.message_bus_v2.technology_sources import TechnologyHttp
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
from doxagent.message_bus_v2.energy_sources import EnergyHttp, parse_listing as parse_energy
from doxagent.message_bus_v2.energy_catalog import SOURCES as ENERGY
from doxagent.message_bus_v2.energy_body import EnergyBodyReader
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
from doxagent.message_bus_v2.poll_trace import REQUESTS


@asynccontextmanager
async def permit():
    yield


async def main():
    h = TechnologyHttp()
    adapter = ListingAdapter(SimpleNamespace(), h)
    body = TechnologyBodyReader()
    ir = PublicHttp()
    energy = EnergyHttp()
    ebody = EnergyBodyReader()
    slots = asyncio.Semaphore(3)
    definitions = {s.source_id: s for s in initial_sources()}

    async def one(sid, index, recipe=None, spec=None):
        async with slots:
            out = {"source": sid, "entry": index, "at": datetime.now(UTC).isoformat()}
            events = []
            token = REQUESTS.set(events)
            try:
                if sid == "corporate_ir_press_releases":
                    c = await ir.fetch(spec)
                    rows, _ = parse_ir(spec, c.body)
                    reader = IrBodyReader(ir)
                elif sid == "nist_news":
                    spec = ENERGY[sid]
                    c = await energy.fetch(spec.urls[index], spec)
                    rows = parse_energy(spec, c.text, c.url, datetime.now(UTC))
                    reader = ebody
                else:
                    context = SimpleNamespace(
                        source=definitions[sid],
                        checkpoint={},
                        requested_at=datetime.now(UTC),
                        request_permit=permit,
                        ticker="USAR",
                        acquisition_unit="HEAD",
                        window_cutoff=None,
                    )
                    result = await adapter._one(context, recipe, shared=False)
                    rows = result.messages
                    out["failures"] = [f.error_message for f in result.failures]
                    out["acquisition"] = result.acquisition_metadata
                    reader = body
                out["count"] = len(rows)
                if rows:
                    m = rows[0]
                    owner = spec.owner_ticker if sid == "corporate_ir_press_releases" else "USAR"
                    result = await reader.extract(
                        SimpleNamespace(
                            source=definitions.get(
                                sid,
                                SimpleNamespace(
                                    source_id=sid, adapter_ref="builtin:energy_public@1"
                                ),
                            ),
                            message=m,
                            binding=SimpleNamespace(ticker=owner),
                        ),
                        MediaEnrichmentRecord(
                            "readonly", "readonly", sid, owner, m.title, "", m.url
                        ),
                    )
                    out.update(
                        title=m.title,
                        url=m.url,
                        published_at=m.published_at.isoformat(),
                        basis=m.publication_time_basis,
                        body_outcome=result.diagnostics.get("outcome"),
                        body_chars=len(result.content or ""),
                        body_method=result.extraction_method,
                        body_reason=result.reason,
                    )
            except Exception as exc:
                out["error"] = type(exc).__name__ + ":" + str(exc)[:220]
            finally:
                REQUESTS.reset(token)
            print(json.dumps(out), flush=True)

    try:
        await asyncio.gather(
            *(one(sid, i, r) for sid, rs in listing_recipes().items() for i, r in enumerate(rs)),
            *(one("nist_news", i) for i in range(2)),
            *(
                one("corporate_ir_press_releases", s.endpoint_id, spec=s)
                for s in initial_endpoints()
                if s.owner_ticker in {"USAR", "UAMY", "ALM"}
            ),
        )
    finally:
        await h.close()
        await body.close()
        await ir.close()
        await energy.close()
        await ebody.close()


if __name__ == "__main__":
    asyncio.run(main())
