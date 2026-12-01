from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from doxagent.message_bus_v2.market_locators import VERIFIED_TICKER_PAGES
from doxagent.message_bus_v2.market_sources import MarketTickerAdapter
from tests.test_message_bus_market_sources import context, IH, INV


@pytest.mark.parametrize('variant,ticker', [('investing','ALM'),('investing','UAMY'),('investorshub','UAMY')])
async def test_new_ticker_uses_verified_route_despite_old_partial_binding_map(variant, ticker):
    ctx = context(variant + '_ticker_news', ticker=ticker)
    ctx.binding.source_parameters = {'ticker_pages': {'MU': 'https://example.test/old-mu'}}
    page = INV.replace('MU', ticker) if variant == 'investing' else IH.replace('MU', ticker)
    url = VERIFIED_TICKER_PAGES[variant][ticker]
    browser = SimpleNamespace(get=AsyncMock(return_value=(200, url, {}, page)))
    result = await MarketTickerAdapter(browser, variant).poll(ctx)
    assert browser.get.call_args.args[0] == url
    assert result.messages


async def test_operator_locator_still_wins():
    ctx = context('investing_ticker_news', ticker='ALM')
    url = 'https://www.investing.com/equities/operator-custom-news'
    ctx.binding.source_parameters = {'listing_url': url}
    browser = SimpleNamespace(get=AsyncMock(return_value=(200, url, {}, INV.replace('MU','ALM'))))
    await MarketTickerAdapter(browser, 'investing').poll(ctx)
    assert browser.get.call_args.args[0] == url
