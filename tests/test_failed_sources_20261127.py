from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from doxagent.message_bus_v2.fintech_sources import SOURCES, listing_recipes
from doxagent.message_bus_v2.industry_sources import SharedFeedAdapter
from doxagent.message_bus_v2.public_listing import parse_listing


def test_fixed_publisher_routes_preserve_scoped_entries_and_request_limits():
    from doxagent.message_bus_v2.technology_sources import SOURCES as technology
    from doxagent.message_bus_v2.defense_sources import ENDPOINTS
    from doxagent.message_bus_v2.public_listing import RECIPES
    assert SOURCES['ledgerinsights_news'].route == 'jp-standard-6'
    assert ENDPOINTS['spacenews_rss'].route == 'jp-standard-6'
    assert technology['quantum_zeitgeist'].route == 'jp-standard-6'
    recipes = RECIPES['quantum_zeitgeist']
    assert len(recipes) == 5
    assert all(r.route == 'jp-standard-6' and r.method == 'POST'
               and r.transport == 'urllib' and r.parser == 'rss' and not r.rss_fallback for r in recipes)


def test_sbc_primary_rss_retains_exact_time_and_embedded_body():
    recipe = listing_recipes()['sbcamericas_prediction_markets'][0]
    assert recipe.url == recipe.feed == SOURCES['sbcamericas_prediction_markets'].urls[0]
    assert recipe.parser == 'rss' and not recipe.rss_fallback and recipe.coverage_review is None
    raw = '''<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
    <title>Prediction market regulatory update</title><link>https://sbcamericas.com/story/</link>
    <pubDate>Fri, 27 Nov 2026 14:00:00 GMT</pubDate>
    <content:encoded><![CDATA[<p>Full publisher article text.</p>]]></content:encoded>
    </item></channel></rss>'''
    rows = parse_listing(recipe, SOURCES['sbcamericas_prediction_markets'], raw, datetime.now(UTC))
    assert len(rows) == 1
    assert rows[0].published_at == datetime(2026, 11, 27, 14, tzinfo=UTC)
    assert rows[0].raw_payload['native_html'] == '<p>Full publisher article text.</p>'


@pytest.mark.asyncio
@pytest.mark.parametrize('source,size,accepted', [
    ('tomshardware_rss', 2_100_000, True),
    ('tomshardware_rss', 4_000_001, False),
    ('other_feed', 2_100_000, False),
])
async def test_feed_size_limit_is_bounded_and_source_specific(source, size, accepted):
    raw = '<rss><channel><item><title>Hardware update</title><link>https://example.com/story</link>'
    raw += '<pubDate>Fri, 27 Nov 2026 14:00:00 GMT</pubDate></item></channel></rss>'
    raw += ' ' * (size - len(raw))

    @asynccontextmanager
    async def permit():
        yield

    context = SimpleNamespace(source=SimpleNamespace(source_id=source,
        entry_url='https://example.com/feed', content_language='en', default_parameters={}),
        request_permit=permit, requested_at=datetime.now(UTC), window_start=None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=raw))) as client:
        adapter = SharedFeedAdapter(client, 'Publisher')
        if accepted:
            assert len((await adapter.poll_shared(context)).messages) == 1
        else:
            with pytest.raises(RuntimeError, match='publisher_feed_exceeds_size_limit'):
                await adapter.poll_shared(context)
