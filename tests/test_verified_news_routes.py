from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from doxagent.message_bus_v2 import http_routes
from doxagent.message_bus_v2.corporate_ir.coinbase import article_html, article_url
from doxagent.message_bus_v2.corporate_ir.body import inspect_article
from doxagent.message_bus_v2.technology_sources import TechnologySource, TechnologyHttp


def test_scoped_routes_and_recovery(monkeypatch):
    now = [100]
    monkeypatch.setattr(http_routes.time, "monotonic", lambda: now[0])
    routes = http_routes.VerifiedRoutes()
    key = ("mu.ir", "investors.micron.com", "body", "us-standard-5")
    for exc in (ValueError("HTTP 403"), TimeoutError(), ValueError("429")):
        routes.failed(key, key[-1], exc)
        assert routes.select(key) == key[-1]
    routes.failed(key, key[-1], OSError("Tunnel connection failed: 502"))
    assert routes.select(key) == "tr-standard-1"
    assert routes.select((*key[:2], "collector", key[-1])) == key[-1]
    assert routes.select((key[0], "other.org", *key[2:])) == key[-1]
    now[0] += 61
    assert routes.select(key) == key[-1]


@pytest.mark.asyncio
async def test_failover_is_next_poll_without_added_attempt():
    u = "https://www.intc.com/news"
    spec = TechnologySource("intc.press", "Intel", "intc.com", (u,), (), route="us-standard-5")
    http = TechnologyHttp()
    request = AsyncMock(side_effect=[ConnectionRefusedError(), SimpleNamespace(status_code=403, headers={})])
    http.clients.request = request
    with pytest.raises(ConnectionRefusedError):
        await http.fetch(u, spec)
    assert request.await_count == 1 and request.await_args.kwargs["proxy"] is None
    assert (await http.fetch(u, spec)).status == 403
    assert request.await_count == 2 and request.await_args.kwargs["proxy"] == http_routes.HTTP_EGRESSES[spec.route]
    await http.close()


def test_cms_exact_page_all_linked_parts_and_existing_quality():
    url = "https://www.coinbase.com/blog/results"
    title = "Coinbase announces quarterly financial results"
    def link(i):
        return {"sys": {"id": i}}
    def entry(i, kind, **fields):
        return {"sys": {"id": i, "contentType": link("CDXV2_" + kind)}, "fields": fields}
    body = {"nodeType": "document", "content": [{"nodeType": "paragraph", "content": [
        {"nodeType": "text", "value": "Coinbase announced the results of its quarterly operations based on higher trading volume and stronger demand. Management revised its full year revenue guidance."}]}]}
    data = {"total": 1, "items": [{"fields": {"title": title, "slug": "/blog/results",
            "publicationDate": "2026-12-17", "content": link("template")}}],
            "includes": {"Entry": [entry("template", "EditorialTemplate", components=[link("text")]),
                                    entry("text", "EditorialText", body=body)]}}
    assert urlsplit(article_url(url)).hostname == "contentful.coinbase.com"
    assert inspect_article(article_html(data, url, title), url, title)[1] == "SHORT_FULL"
    with pytest.raises(ValueError):
        article_html(data, url+"2", title)
    data["includes"]["Entry"].pop()
    with pytest.raises(ValueError):
        article_html(data, url, title)


def test_wire_closed_form_does_not_accept_truncation_or_other_articles():
    title = "Deutsche Bank AG UK Regulatory Announcement: FRN Variable Rate Fix"
    url = "https://www.businesswire.com/news/home/20261216685771/en/Example"
    def quality(end, heading=title, contact=True):
        raw = f'<h1>{heading}</h1><div id="bw-release-story"><p>City Of Goteborg Issue of SEK 650,000,000.00 Floating Rate Green Notes due September 2030 Series No GB45 Tranche 1 MTN ISSUE NAME. ISIN Code. XS3184154394 INTEREST RATE. 3.08 {end}</p></div>'
        if contact:
            raw += '<div id="bw-release-contact-1">Contact</div>'
        return inspect_article("<html><body>"+raw+"</body></html>",url,heading)[1]
    assert quality("POOL FACTOR. N/A") == "SHORT_FULL"
    assert quality("POOL FACTOR. N/A",contact=False) == "PARTIAL"
    assert quality("POOL FACTOR") == "PARTIAL"
    assert quality("POOL FACTOR. N/A", "Corporate reports financial results") == "PARTIAL"


def test_wire_nav_needs_complete_row_and_contact():
    title = "First Trust Global Funds PLC UK Regulatory Announcement: Net Asset Value(s)"
    url = "https://www.businesswire.com/news/home/20261216685771/en/Example"
    def quality(last):
        columns = ["Funds", "Date", "TIDM", "ISIN Code", "Shares in Issue", "Currency",
                   "Net Asset Value", "NAV/per Share"]
        values = ["First Trust Global Funds", "30.12.2026", "LANDXN.LN", "IE000RN036E0",
                  "34,035.00", "USD", "743,157.19", last]
        table = "".join("<tr>"+"".join(f"<td>{v}</td>" for v in row)+"</tr>" for row in [columns,values])
        raw = f'<h1>{title}</h1><div id="bw-release-story"><table>{table}</table></div>'
        raw += '<div id="bw-release-contact-1">Contact</div>'
        return inspect_article("<html><body>"+raw+"</body></html>",url,title)[1]
    assert quality("21.835") == "SHORT_FULL"
    assert quality("") == "PARTIAL"


def test_thelec_jan_1_keeps_old_year_date_and_current_time():
    from datetime import datetime, UTC
    from doxagent.message_bus_v2.public_listing import RECIPES, parse_listing
    key = "thelec_semiconductors_rss"
    recipe = RECIPES[key][0]
    spec = TechnologySource(key, "The Elec", "thelec.kr", (recipe.url,), (), language="ko")
    raw = "".join(f'<li class="altlist-webzine-item"><h2><a href="/news/articleView.html?idxno={i}">Chip news {i}</a></h2>'
                  f'<div class="altlist-info-item">{value}</div></li>'
                  for i, value in enumerate(["2026-12-31", "01-01 03:00", "12-31 21:45"]))
    rows = parse_listing(recipe, spec, raw, datetime(2026,12,31,20,0,tzinfo=UTC))
    assert len(rows) == 3 and rows[0].url.endswith("idxno=0")
    assert rows[0].publication_time_basis == "DATE"
    assert rows[1].publication_time_basis == "EXACT"
    assert rows[2].published_at.year == 2026


def test_verified_industry_route_never_applies_to_body():
    routes = http_routes.VerifiedRoutes()
    key = ("wccftech_hardware", "wccftech.com", "collector", "us-standard-5")
    assert routes.select(key) == "jp-standard-6"
    routes.failed(key, "jp-standard-6", ConnectionRefusedError())
    assert routes.select(key) == "tr-standard-1"
    assert routes.select((*key[:2],"body",key[-1])) == "us-standard-5"


def test_newly_limited_direct_path_is_only_transport_standby():
    routes = http_routes.VerifiedRoutes()
    key = ("theblock_crypto", "www.theblock.co", "collector", "us-standard-5")
    assert routes.select(key) == key[-1]
    routes.failed(key, key[-1], ValueError("HTTP 429"))
    assert routes.select(key) == key[-1]
    routes.failed(key, key[-1], ConnectionRefusedError())
    assert routes.select(key) == "direct"


@pytest.mark.asyncio
async def test_micron_newsroom_uses_investor_route_only_for_release():
    from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    spec = next(s for s in initial_endpoints() if s.endpoint_id == 'mu.newsroom')
    http = PublicHttp()
    url = "https://investors.micron.com/news/press-release/2026/results"
    fetch = AsyncMock(return_value=SimpleNamespace(status=200, url=url, text="results", headers={}))
    http.routed_http = SimpleNamespace(fetch=fetch, close=AsyncMock())
    await http.fetch(spec, url=url)
    called = fetch.await_args.args[1]
    assert called.route == "us-standard-5" and called.source_id == "mu.newsroom"
    assert not spec.parser_parameters.get("http_route")
    override = spec.model_copy(update={"parser_parameters":{"body_http_route":"tr-standard-1"}})
    await http.fetch(override, url=url)
    assert fetch.await_args.args[1].route == "tr-standard-1"
    await http.close()
