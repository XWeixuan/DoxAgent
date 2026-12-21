import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from doxagent.message_bus_v2 import barrons_listing
from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter
from doxagent.message_bus_v2.manifests import initial_sources
from doxagent.message_bus_v2.poll_trace import REQUESTS, request_started
from doxagent.message_bus_v2.schema import PollContext, TickerSourceBinding


@asynccontextmanager
async def permit():
    yield


def context(checkpoint=None, ticker='MU', **kwargs):
    source = next(s for s in initial_sources() if s.source_id == 'barrons_ticker_news')
    binding = TickerSourceBinding(ticker=ticker, source_id=source.source_id,
                                  binding_id=ticker + ':' + source.source_id)
    return PollContext(ticker=ticker, source=source, binding=binding, checkpoint=checkpoint or {},
                       requested_at=datetime(2026, 12, 1, tzinfo=UTC), request_permit=permit,
                       query_plan={'barrons_route': 'de-standard-1'}, **kwargs)


class Session:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.invalid = False
        self.tag = '"consumed-v1"'

    async def request(self, method, url, **kwargs):
        self.calls.append((url, kwargs['headers']))
        channel = parse_qs(urlsplit(url).query)['channel'][0]
        payload = json.dumps({'blocks': [{'$type': 'News.MoreHeadlinesCard',
            'contentSource': 'ChartingSymbol', 'contentFeed': channel, 'count': 0}]})
        if channel == 'BarronsPressReleases':
            payload = (Path(__file__).parent / 'fixtures/barrons-press-releases.json').read_text(encoding='utf-8-sig')
        return SimpleNamespace(status_code=self.status, headers={'etag': self.tag},
            text='invalid' if self.invalid else payload,
            bus_request_event=request_started(method, url, admitted=True))

    async def close(self):
        pass


@pytest.fixture(autouse=True)
def fixed_route(monkeypatch):
    monkeypatch.setattr(barrons_listing, 'ENABLED', False)


async def test_consumed_baseline_allows_three_bodyless_304s_and_preserves_transport_proof():
    adapter = IndustryListingAdapter(None, 'barrons')
    session = adapter._public_session = Session()
    events = []
    token = REQUESTS.set(events)
    captured = []

    async def capture(messages, checkpoint, **kwargs):
        captured.append((messages, checkpoint, kwargs))

    try:
        first = await adapter.poll(context())
        assert first.messages and not first.failures
        assert len(first.next_checkpoint['barrons_http_validators']) == 3
        assert all('If-None-Match' not in h for _, h in session.calls)
        session.status = 304
        second = await adapter.poll(context(first.next_checkpoint, on_page=capture))
        assert not second.messages and not second.failures and second.window_done
        assert len(session.calls) == 6
        assert all(h['If-None-Match'] == session.tag for _, h in session.calls[3:])
        assert all(session.calls[i][0] != session.calls[i + 3][0] for i in range(3))
        assert len(second.acquisition_metadata['validated_request_ids']) == 3
        assert len(captured) == 3 and all(not rows for rows, _, _ in captured)
        assert all(e['status_code'] == 304 for e in events[-3:])
        assert second.next_checkpoint['barrons_http_validators'] == first.next_checkpoint['barrons_http_validators']
    finally:
        REQUESTS.reset(token)
        await adapter.close()


@pytest.mark.parametrize('change', ['ticker', 'source', 'binding', 'route', 'bootstrap', 'gap'])
async def test_scope_change_or_refresh_forces_full_response(change):
    adapter = IndustryListingAdapter(None, 'barrons')
    session = adapter._public_session = Session()
    try:
        first = await adapter.poll(context())
        ctx = context(first.next_checkpoint, ticker='NVDA' if change == 'ticker' else 'MU')
        if change == 'source':
            ctx = ctx.model_copy(update={'source': ctx.source.model_copy(update={'version': ctx.source.version + 1})})
        if change == 'binding':
            ctx = ctx.model_copy(update={'binding': ctx.binding.model_copy(update={'version': ctx.binding.version + 1})})
        if change == 'route':
            ctx = ctx.model_copy(update={'query_plan': {'barrons_route': 'jp-standard-6'}})
        if change in {'bootstrap', 'gap'}:
            ctx = ctx.model_copy(update={'is_bootstrap': change == 'bootstrap', 'is_gap_recovery': change == 'gap'})
        result = await adapter.poll(ctx)
        assert not result.failures
        assert all('If-None-Match' not in h for _, h in session.calls[3:])
    finally:
        await adapter.close()


@pytest.mark.parametrize('status,invalid', [(304, False), (200, True), (500, False)])
async def test_cold_304_or_invalid_body_does_not_establish_validator(status, invalid):
    adapter = IndustryListingAdapter(None, 'barrons')
    session = adapter._public_session = Session()
    session.status, session.invalid = status, invalid
    try:
        result = await adapter.poll(context())
        assert len(result.failures) == 3 and not result.window_done
        assert not result.next_checkpoint.get('barrons_http_validators')
    finally:
        await adapter.close()


async def test_modified_200_still_parses_all_articles_and_updates_tag():
    adapter = IndustryListingAdapter(None, 'barrons')
    session = adapter._public_session = Session()
    try:
        first = await adapter.poll(context())
        session.tag = 'W/"modified-v2"'
        second = await adapter.poll(context(first.next_checkpoint))
        assert [(m.url, m.published_at) for m in second.messages] == [(m.url, m.published_at) for m in first.messages]
        assert second.messages and not second.failures
        assert all(v['etag'] == session.tag for v in second.next_checkpoint['barrons_http_validators'].values())
        session.invalid = True
        failed = await adapter.poll(context(second.next_checkpoint))
        assert failed.failures and not failed.next_checkpoint['barrons_http_validators']
        assert len(second.next_checkpoint['barrons_http_validators']) == 3
    finally:
        await adapter.close()


def test_etag_rejects_header_injection_and_unbounded_values():
    for value in ['"x\r\ny"', 'x', '"' + 'x' * 1024 + '"', None]:
        assert barrons_listing._etag({'etag': value}) is None
