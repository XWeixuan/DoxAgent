"""Real FCC contract and NIST physical fanout, without network or business writes."""
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from doxagent.message_bus_v2.public_listing import parse_listing
from doxagent.message_bus_v2.space_sources import SOURCES, FCC_QUERIES, endpoint_recipes, initial_sources

NOW = datetime(2026, 12, 7, tzinfo=UTC)
FIXTURE = Path(__file__).parent / 'fixtures/space/edocs-search.html'


def recipe():
    source = next(s for s in initial_sources() if s.source_id == 'fcc_space_filings')
    return endpoint_recipes(source, SimpleNamespace(source_parameters=FCC_QUERIES['RKLB']))[0]


def test_edocs_native_search_query_and_other_four_queries_are_preserved():
    source = next(s for s in initial_sources() if s.source_id == 'fcc_space_filings')
    recipes = endpoint_recipes(source, SimpleNamespace(source_parameters=FCC_QUERIES['RKLB']))
    assert len(recipes) == 6
    assert parse_qs(urlsplit(recipes[0].url).query) == {'t': ['quick'], 'search': ['Rocket Lab']}
    assert 'Rocket%20Lab' in recipes[0].url
    assert {r.route for r in recipes[:2]} == {'sg-standard-1'}
    assert {r.route for r in recipes[2:]} == {'us-standard-5'}


def test_edocs_real_cards_release_date_and_complete_pdf_not_format_duplicates():
    rows = parse_listing(recipe(), SOURCES['fcc_space_filings'], FIXTURE.read_text(encoding='utf8'), NOW)
    assert len(rows) == 2
    assert rows[0].url == 'https://www.fcc.gov/document/iridium-transfer-applications-accepted-filing'
    assert rows[0].publication_time_basis == 'DATE'
    assert str(rows[0].published_at.date()) == '2026-09-15'  # not October comment deadline
    assert rows[0].raw_payload['attachment_urls'] == ['https://docs.fcc.gov/public/attachments/DA-26-985A1.pdf']
    assert rows[0].metadata['fcc_query'] == 'Rocket Lab'


@pytest.mark.parametrize('raw', [
    '<html>No results</html>',
    FIXTURE.read_text(encoding='utf8').replace('Rocket Lab</span>', 'Unrelated</span>'),
    '<html><h1>Access denied</h1></html>',
])
def test_edocs_unapplied_query_or_denial_never_becomes_empty_success(raw):
    with pytest.raises(ValueError, match='fcc_edocs_query_not_applied'):
        parse_listing(recipe(), SOURCES['fcc_space_filings'], raw, NOW)


def test_edocs_empty_results_requires_the_actual_query_criterion():
    raw = '<span class="search-criterion"><span class="search-criterion-caption">Full Text Search:</span><span class="search-criterion-data">Rocket Lab</span></span><p>No results</p>'
    assert parse_listing(recipe(), SOURCES['fcc_space_filings'], raw, NOW) == []


async def test_edocs_fetch_uses_html_without_affecting_ecfs_json():
    from doxagent.message_bus_v2.space_http import fetch_listing
    from unittest.mock import AsyncMock
    adapter = SimpleNamespace(_fetch=AsyncMock(), http=SimpleNamespace(fetch=AsyncMock(return_value='capture')))
    r = recipe()
    await fetch_listing(adapter, r, SOURCES['fcc_space_filings'], {'Cache-Control': 'no-cache'}, None)
    assert 'Accept' not in adapter.http.fetch.call_args.kwargs['headers']
    assert adapter.http.fetch.call_args.kwargs['timeout_seconds'] == 20
    adapter.http.fetch.assert_awaited_once()
    adapter._fetch.assert_not_awaited()


async def test_edocs_full_adapter_outlives_generic_outer_deadline(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from doxagent.message_bus_v2 import public_listing
    from doxagent.message_bus_v2.technology_sources import Capture
    @asynccontextmanager
    async def permit():
        yield
    # The old outer deadline would cancel this valid search despite the inner
    # HTTP timeout being 20. Exercise the full adapter, not just its transport.
    monkeypatch.setattr(public_listing, 'PRIMARY_TIMEOUT_SECONDS', .01)
    class Http:
        async def fetch(self, url, spec, **kwargs):
            assert kwargs['timeout_seconds'] == 20
            await asyncio.sleep(.03)
            return Capture(200, url, FIXTURE.read_text(encoding='utf8'), {})
    source = next(s for s in initial_sources() if s.source_id == 'fcc_space_filings')
    context = SimpleNamespace(source=source, binding=SimpleNamespace(ticker='RKLB'),
        checkpoint={}, requested_at=NOW, request_permit=permit, force_refresh=False)
    r = await public_listing.ListingAdapter(SimpleNamespace(), Http())._one(context, recipe(), shared=False)
    assert not r.failures and len(r.messages) == 2


async def test_edocs_timeout_is_explicit_other_publishers_keep_their_default():
    from unittest.mock import AsyncMock
    from doxagent.message_bus_v2.technology_sources import TechnologyHttp, TechnologySource
    h = TechnologyHttp()
    response = SimpleNamespace(status_code=200, headers={})
    request = AsyncMock(return_value=response)
    h.clients = SimpleNamespace(request=request, close=AsyncMock())
    spec = TechnologySource('probe', 'Probe', 'example.com', ('https://example.com/',), ())
    try:
        await h.fetch(spec.urls[0], spec)
        assert 'timeout' not in request.call_args.kwargs
        await h.fetch(spec.urls[0], spec, timeout_seconds=20)
        assert request.call_args.kwargs['timeout'] == 20
    finally:
        await h.close()


async def test_csrc_keeps_get_other_nist_pages_keep_sg_post():
    from unittest.mock import AsyncMock
    from doxagent.message_bus_v2.energy_sources import EnergyHttp, SOURCES as ENERGY
    transport = SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(status=200, text='valid')))
    h = EnergyHttp(transport)
    spec = ENERGY['nist_news']
    try:
        await h.fetch(spec.urls[2], spec)
        assert transport.fetch.call_args.args[1].route == 'us-standard-5'
        assert transport.fetch.call_args.kwargs.get('method', 'GET') == 'GET'
        await h.fetch(spec.urls[0], spec)
        assert transport.fetch.call_args.args[1].route == 'sg-standard-1'
        assert transport.fetch.call_args.kwargs['method'] == 'POST'
    finally:
        await h.close()


async def test_eu_rss_fallback_accepts_ticker_context_without_hiding_http_failure():
    from contextlib import asynccontextmanager
    from doxagent.message_bus_v2.public_listing import ListingAdapter, endpoint_units
    from doxagent.message_bus_v2.technology_sources import Capture, TechnologyAdapter
    from doxagent.message_bus_v2.schema import PollContext, TickerSourceBinding
    @asynccontextmanager
    async def permit():
        yield
    source = next(s for s in initial_sources() if s.source_id == 'eu_council_space')
    binding = TickerSourceBinding(binding_id='ASTS:eu_council_space', ticker='ASTS', source_id=source.source_id)
    class Http:
        async def fetch(self, url, spec, **kwargs):
            return Capture(200, url, (FIXTURE.parent / 'eu.xml').read_text(encoding='utf8'), {}) if 'rss' in url else Capture(403, url, 'Denied', {})
    h = Http()
    context = PollContext(source=source, binding=binding, ticker='ASTS',
        acquisition_unit=next(iter(endpoint_units(source, binding))), request_permit=permit)
    result = await ListingAdapter(TechnologyAdapter(h), h).poll(context)
    assert len(result.messages) == 3
    assert len(result.failures) == 1 and 'public_listing_http_403' in result.failures[0].error_message
    assert 'AttributeError' not in result.failures[0].error_message
    assert result.window_coverage == 'PARTIAL'


async def test_nist_merges_public_work_preserves_ticker_fanout_and_retires_old_members(tmp_path):
    from tests.test_message_collection_plane import setup_plane
    from doxagent.message_bus_v2.collection_plane.config import Configuration
    from doxagent.message_bus_v2.energy_catalog import endpoint_units
    repo, _, worker, adapter, store = setup_plane(tmp_path)
    template = next(iter(worker.config_loader().bindings.values()))
    source = repo.get_source('nist_news')
    bindings = {t + ':nist_news': template.model_copy(update={
        'binding_id': t + ':nist_news', 'ticker': t, 'source_id': 'nist_news',
        'source_parameters': {}, 'polling': template.polling.model_copy(update={'target_interval_seconds': 20})
    }) for t in ['IONQ', 'USAR', 'LAES', 'QUBT']}
    cfg = Configuration(sources={'nist_news': source}, bindings=bindings, realtime=True)
    worker.config_loader = lambda *a, **kw: cfg
    try:
        for b in bindings.values():
            for unit in endpoint_units(source, b):
                store.save_unit(source, b, unit, {'checkpoint': {'anchor': b.ticker},
                    'bootstrap_complete': True}, 'old')
        await worker.refresh(seeds=True)
        assert len(worker.desired) == 3 and len(worker.states) == 12
        assert source.acquisition_mode.value == 'by_ticker'
        assert all(len(v[1]) == 4 for v in worker.desired.values())
        with store.connect() as db:
            old = db.execute("SELECT p.members_json,w.state_json FROM collector_work w JOIN collector_plan p USING(plan_id) WHERE w.work_id NOT LIKE ?", ('["nist_news",%',)).fetchall()
        assert len(old) == 12
        assert all(m['required'] == -1 for row in old for m in json.loads(row[0]).values())
        assert all(json.loads(row[1])['checkpoint']['anchor'] == next(iter(json.loads(row[0]).values()))['ticker'] for row in old)
        for args in worker.desired.values():
            await worker.acquire(*args)
        assert adapter.calls == 3
        pending = store.pending()
        assert pending
        payload = json.loads(pending[0]['payload'])
        assert {t['ticker'] for t in payload['targets']} == {'IONQ', 'USAR', 'LAES', 'QUBT'}
        generations = {k: v['generation'] for k, v in worker.states.items()}
        await worker.refresh(seeds=True)
        assert len(worker.desired) == 3
        assert generations == {k: v['generation'] for k, v in worker.states.items()}
        assert all(r['required'] == 1 for r in store.states().values())
        # Removing a subscription must remove it from future frozen deliveries.
        cfg.bindings.pop('QUBT:nist_news')
        await worker.refresh()
        assert all(len(v[1]) == 3 for v in worker.desired.values())
        assert all(r['required'] == -1 for (bid, _), r in store.states().items() if bid == 'QUBT:nist_news')
    finally:
        store.close()
        repo.close()
