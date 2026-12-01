import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from doxagent.message_bus_v2.publisher_http import PublisherHttpx, RESPONSE_LIMIT, capacity_snapshot, http_budget, joint_permits


async def test_full_content_rss_uses_one_budget_through_transport_and_xml():
    from doxagent.message_bus_v2.industry_sources import SharedFeedAdapter
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.schema import SharedPollContext, utc_now

    source = next(s for s in initial_sources() if s.source_id == 'tomshardware_rss')
    xml = ('<rss><channel><item><title>A valid current hardware announcement</title>'
           '<link>https://www.tomshardware.com/news/current</link><guid>current</guid>'
           '<pubDate>Tue, 01 Dec 2026 09:00:00 +0000</pubDate><encoded>'
           + 'x' * 4_300_000 + '</encoded></item></channel></rss>')
    seen = []
    def serve(request):
        seen.append(RESPONSE_LIMIT.get())
        return httpx.Response(200, text=xml)

    @asynccontextmanager
    async def permit(): yield

    client = PublisherHttpx(transport=httpx.MockTransport(serve), trust_env=False)
    adapter = SharedFeedAdapter(client, 'Tom\'s Hardware')
    before = RESPONSE_LIMIT.get()
    try:
        result = await adapter.poll_shared(SharedPollContext(run_id='rss', source=source,
            requested_at=utc_now(), request_permit=permit))
        assert len(result.messages) == 1 and result.messages[0].external_id == 'current'
        assert all(n == 8 * 1024 * 1024 for n in seen)
        assert RESPONSE_LIMIT.get() == before
    finally:
        await adapter.close()
        await client.aclose()


async def test_capacity_context_identifies_owner_without_logging_request_locals():
    entered, release = asyncio.Event(), asyncio.Event()
    async def owner():
        source = SimpleNamespace(source_id='publisher_source')
        secret = 'never-log-this-token-or-cookie'
        async with joint_permits(http_budget('collector')):
            entered.set()
            await release.wait()
        return source, secret
    task = asyncio.create_task(owner())
    await entered.wait()
    value = capacity_snapshot()
    assert any(h['source_id'] == 'publisher_source' for h in value['holders'])
    assert 'never-log-this-token-or-cookie' not in json.dumps(value)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert not capacity_snapshot()['holders']


async def test_waiter_cancellation_cleans_only_its_admission_ticket():
    slot = asyncio.Semaphore(1)
    async with joint_permits(slot):
        async def wait():
            async with joint_permits(slot): pass
        task = asyncio.create_task(wait())
        await asyncio.sleep(.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert slot.locked()
    assert slot._value == 1
