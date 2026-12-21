"""Replay a refused initial CSE context and a healthy successor on one route."""
import asyncio
from types import SimpleNamespace
from doxagent.message_bus_v2.defense_sources import DefenseAdapter, ENDPOINTS, Capture
from doxagent.message_bus_v2.publisher_http import PublisherClients


async def main():
    sessions, calls = [], []
    class Session:
        def __init__(self):
            self.generation = len(sessions)
            self.closed = 0
            sessions.append(self)
        async def request(self, method, url, **kwargs):
            calls.append((self.generation, url))
            if '/cse.js?' in url:
                return SimpleNamespace(status_code=200, text='{"cse_token":"public-test-token","cselibVersion":"test-version"}')
            return SimpleNamespace(status_code=403 if self.generation == 0 else 200, text='callback({"results":[],"cursor":{}})')
        async def close(self):
            self.closed += 1
    class Http:
        def __init__(self):
            self.clients = PublisherClients(factory=Session)
        async def fetch(self, url, endpoint, headers=None):
            r = await self.clients.request((endpoint.host, endpoint.route), 'GET', url)
            return Capture(r.status_code, url, r.text, {})
        async def close(self):
            await self.clients.close()
    adapter = DefenseAdapter(Http())
    endpoint = ENDPOINTS['calcalist_search']
    result = await adapter._search(endpoint, 'public contract test')
    assert result.status == 200 and adapter.cse_context_resets == 1
    assert len(sessions) == 2 and len(calls) == 6
    before = len(calls)
    assert (await adapter._search(endpoint, 'public contract test')).status == 200
    assert len(calls) == before + 1  # Healthy requests add no bootstrap or retry.
    await adapter.close()
    assert [s.closed for s in sessions] == [1, 1]
    print('CSE initial refusal, bounded recovery, warm reuse and client closure passed')


asyncio.run(main())
