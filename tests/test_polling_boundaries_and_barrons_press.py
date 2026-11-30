import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.schema import RawMessageInput, PollState, TickerSourceBinding


@pytest.mark.parametrize('sid', ['businesswire_massive', 'prnewswire_massive',
                               'globenewswire_massive', 'access_newswire_massive'])
async def test_mixed_wire_page_reaches_later_same_second_news_but_known_page_stops(sid, monkeypatch):
    from tests.test_newswire_listing import context, response, NOW
    from doxagent.message_bus_v2 import newswire_listing as listing

    monkeypatch.setitem(listing.RECIPES, sid, {**listing.RECIPES[sid], 'size': 2})
    rows = [RawMessageInput(url=f'https://publisher.test/news/{i}', title=f'Publisher article {i}',
                            published_at=NOW, raw_payload={}) for i in range(3)]
    known = {rows[0].url: hashlib.sha256((rows[0].title + 'None').encode()).hexdigest()}
    monkeypatch.setattr(listing, 'parse_listing', lambda text, *_: [rows[0], rows[1]] if text == 'mixed' else [rows[2]])
    adapter = SimpleNamespace(listing_request=AsyncMock(side_effect=[
        (response('mixed'), 'direct'), (response('short'), 'direct')]), poll_feed=AsyncMock())
    result = await listing.poll_listing(adapter, context(sid, checkpoint={'seen': known}))
    assert not result.failures and result.window_done
    assert {m.url for m in result.messages} == {rows[1].url, rows[2].url}
    assert adapter.listing_request.await_count == 2
    adapter.poll_feed.assert_not_called()

    # An unchanged full first page must still be cheap, rather than scan a window.
    adapter.listing_request = AsyncMock(return_value=(response('mixed'), 'direct'))
    again = await listing.poll_listing(adapter, context(sid, checkpoint=result.next_checkpoint))
    assert not again.messages and not again.failures
    assert adapter.listing_request.await_count == 1


async def test_bloomberg_mixed_known_ids_do_not_hide_next_page():
    from tests.test_bloomberg_latest import items, response, adapter_for, context, source
    from doxagent.message_bus_v2.bloomberg_latest import poll_latest, parse_stories, story_hint

    first = items()
    later = {**first[0], 'id': 'ZZZZZZZZZZZZZZ', 'url': first[0]['url'] + '-later',
             'headline': 'A second page release at the same publication second'}
    known = parse_stories(json.dumps(first[:1]), source())[0]
    adapter = adapter_for(response(first), response([later]))
    result = await poll_latest(adapter, context(checkpoint={'seen': {known.external_id: story_hint(known)}}))
    assert not result.failures
    assert later['id'] in {m.external_id for m in result.messages}
    assert adapter.listing_request.await_count == 2


async def test_ctee_old_outlier_does_not_stop_a_mixed_page(monkeypatch):
    from doxagent.message_bus_v2 import ctee

    now = datetime(2026, 12, 1, 4, tzinfo=UTC)
    values = [RawMessageInput(url=f'https://www.ctee.com.tw/news/{i}-1', title=f'News article {i}',
                              published_at=now - timedelta(days=3) if i == 0 else now, raw_payload={})
              for i in range(16)]
    monkeypatch.setattr(ctee, 'parse_category_item', lambda row: values[row['i']])

    @asynccontextmanager
    async def permit(): yield

    browser = SimpleNamespace(get=AsyncMock(side_effect=[
        (200, '', {}, json.dumps([{'i': i} for i in range(15)])),
        (200, '', {}, json.dumps([{'i': 15}]))]))
    result = await ctee.CteeSemiconductorAdapter(browser).poll_shared(SimpleNamespace(
        checkpoint={}, source=SimpleNamespace(default_parameters={}), window_start=None,
        requested_at=now, run_id='ctee-test', request_permit=permit))
    assert browser.get.await_count == 2 and len(result.messages) == 15
    assert values[-1].url in {m.url for m in result.messages}


def test_real_barrons_press_feed_keeps_exact_times_and_section():
    from doxagent.message_bus_v2.barrons_sources import render_news_feeds
    from doxagent.message_bus_v2.industry_sources import parse_barrons_ticker_listing

    text = (Path(__file__).parent / 'fixtures/barrons-press-releases.json').read_text(encoding='utf-8-sig')
    rendered = render_news_feeds([{'status': 200, 'text': text}], channels=['BarronsPressReleases'])
    rows = parse_barrons_ticker_listing(rendered, ticker='ALM', now=datetime(2026, 12, 1, tzinfo=UTC))
    assert len(rows) == 23
    assert all('/press-release/' in r.url and r.raw_payload['section'] == 'press_releases' for r in rows)
    assert all(r.publication_time_basis == 'EXACT' for r in rows)
    assert any('Third Quarter 2026 Financial Results' in r.title for r in rows)


def test_barrons_scheduler_adds_press_head_without_new_bindings():
    from doxagent.message_bus_v2.scheduler import GlobalPollScheduler
    from doxagent.message_bus_v2.manifests import initial_sources

    source = next(s for s in initial_sources() if s.source_id == 'barrons_ticker_news')
    binding = TickerSourceBinding(ticker='MU', source_id=source.source_id, binding_id='MU:barrons_ticker_news')
    state = PollState(binding_id=binding.binding_id, source_id=source.source_id, ticker='MU')
    units = list(GlobalPollScheduler.work_units(None, source, binding, state, datetime.now(UTC), include_all=True))
    assert [options['acquisition_unit'] for _, options in units] == ['HEAD', 'OTHER_HEAD', 'PRESS_HEAD']


async def test_barrons_press_http_uses_verified_native_channel(monkeypatch):
    from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter

    @asynccontextmanager
    async def permit(): yield

    text = (Path(__file__).parent / 'fixtures/barrons-press-releases.json').read_text(encoding='utf-8-sig')
    adapter = IndustryListingAdapter(None, 'barrons')
    get = AsyncMock(return_value=SimpleNamespace(status_code=200, text=text, headers={}))
    monkeypatch.setattr(adapter, '_public_get', get)
    result = await adapter._barrons_http(SimpleNamespace(acquisition_unit='PRESS_HEAD', ticker='ALM',
        requested_at=datetime.now(UTC), request_permit=permit, window_start=None))
    assert len(result.messages) == 23
    assert 'channel=BarronsPressReleases&' in get.call_args.args[0]
    assert get.await_count == 1


def test_empty_press_channel_keeps_explicit_zero_item_contract():
    from doxagent.message_bus_v2.barrons_sources import render_news_feeds
    from doxagent.message_bus_v2.industry_sources import parse_barrons_ticker_listing

    raw = {'blocks': [{'$type': 'News.MoreHeadlinesCard', 'contentSource': 'ChartingSymbol',
                       'contentFeed': 'BarronsPressReleases', 'count': 0}]}
    rendered = render_news_feeds([{'status': 200, 'text': json.dumps(raw)}], channels=['BarronsPressReleases'])
    assert parse_barrons_ticker_listing(rendered, ticker='MU', now=datetime.now(UTC)) == []


async def test_barrons_http_cooldown_does_not_send_other_tickers_or_tabs_to_browser(monkeypatch):
    from doxagent.message_bus_v2.barrons_sources import render_news_feeds
    from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.schema import PollContext, PollResult

    @asynccontextmanager
    async def permit(): yield

    raw = {'blocks': [{'$type': 'News.MoreHeadlinesCard', 'contentSource': 'ChartingSymbol',
                      'contentFeed': 'BarronsPressReleases', 'count': 0}]}
    rendered = render_news_feeds([{'status': 200, 'text': json.dumps(raw)}], channels=['BarronsPressReleases'])
    browser = SimpleNamespace(get=AsyncMock(return_value=(200, 'https://www.barrons.com/market-data/stocks/MU', {}, rendered)))
    adapter = IndustryListingAdapter(browser, 'barrons')
    public = AsyncMock(side_effect=[ValueError('one native endpoint failed'), PollResult(), PollResult()])
    monkeypatch.setattr(adapter, '_barrons_http', public)
    source = next(s for s in initial_sources() if s.source_id == 'barrons_ticker_news')
    for ticker, unit in [('MU', 'PRESS_HEAD'), ('MU', 'PRESS_HEAD'), ('INTC', 'PRESS_HEAD'), ('MU', 'HEAD')]:
        binding = TickerSourceBinding(ticker=ticker, source_id=source.source_id, binding_id=ticker+':'+source.source_id)
        context = PollContext(ticker=ticker, source=source, binding=binding, acquisition_unit=unit, request_permit=permit)
        await adapter._get(context, 'https://www.barrons.com/market-data/stocks/'+ticker)
    assert public.await_count == 3
    assert browser.get.await_count == 2
