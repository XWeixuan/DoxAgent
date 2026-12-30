"""Read-only installed-path acceptance; no Bus injection or decision-model calls."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

from doxagent.message_bus_v2.index_changes import ID, initial_source, listing_recipes
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.message_bus_v2.technology_sources import TechnologyAdapter, TechnologyHttp
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord


@asynccontextmanager
async def permit():
    yield


async def main():
    http = TechnologyHttp()
    adapter = ListingAdapter(TechnologyAdapter(http), http)
    body = TechnologyBodyReader(http)
    slots = asyncio.Semaphore(2)

    async def one(recipe):
        async with slots:
            events = []
            token = REQUESTS.set(events)
            try:
                now = datetime.now(UTC)
                context = SimpleNamespace(
                    source=initial_source(),
                    checkpoint={},
                    requested_at=now,
                    request_permit=permit,
                    ticker="*",
                    binding=None,
                    window_cutoff=None,
                    window_start=None,
                    window_end=None,
                    force_refresh=False,
                    acquisition_unit="HEAD",
                )
                result = await adapter._one(context, recipe, shared=True)
                out = {
                    "at": now.isoformat(),
                    "entry": recipe.url,
                    "count": len(result.messages),
                    "failures": [x.error_message for x in result.failures],
                    "cache": result.acquisition_metadata.get("cache"),
                    "proven_requests": result.acquisition_metadata.get("validated_request_ids"),
                }
                if result.messages:
                    m = result.messages[0]
                    rec = MediaEnrichmentRecord("canary", "canary", ID, "*", m.title, "", m.url)
                    value = await body.extract(
                        SimpleNamespace(source=initial_source(), message=m), rec
                    )
                    out.update(
                        url=m.url,
                        published=m.published_at.isoformat(),
                        precision=m.metadata.get("publication_time_precision"),
                        body={
                            "outcome": value.diagnostics.get("outcome"),
                            "chars": len(value.content or ""),
                            "reason": value.reason,
                        },
                    )
                print(json.dumps(out), flush=True)
            finally:
                REQUESTS.reset(token)

    try:
        await asyncio.gather(*(one(recipe) for recipe in listing_recipes()[ID]))
    finally:
        await http.close()


if __name__ == "__main__":
    asyncio.run(main())
