"""Company-scoped TDnet documents and the requested CHMP highlights filter."""

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

TDNET = "https://www.release.tdnet.info/inbs/"
EMA = "https://www.ema.europa.eu/en/news?f%5B0%5D=keyword%3AMeeting%20Highlights&f%5B1%5D=responsible_body%3A100002"
TICKERS = ("ANNX", "ORKA", "MNOV", "BIOA")
EXCLUDED = {
    "reuters_site_search",
    "investing_ticker_news",
    "investorshub_ticker_news",
    "barrons_ticker_news",
}


def tdnet_page(raw, url):
    doc = html.fromstring(raw)
    date = doc.xpath('//*[@id="kaiji-date-1"]/text()')
    empty = doc.xpath('//*[@id="kaiji-text-1" and contains(.,"に開示された情報はありません。")]')
    if not date or (not doc.xpath('//*[@id="main-list-table"]') and not empty):
        raise ValueError("tdnet_listing_contract_changed")
    day = datetime.strptime(date[0].strip(), "%Y年%m月%d日").date()
    expected = re.search(r"I_list_\d{3}_(\d{8})\.html$", url)
    if not expected or day.strftime("%Y%m%d") != expected[1]:
        raise ValueError("tdnet_listing_date_mismatch")
    pages = {url}
    for name in re.findall(r"(?:pagerLink|pager)\('([^']+)'\)", raw):
        if re.fullmatch(r"I_list_\d{3}_" + day.strftime("%Y%m%d") + r"\.html", name):
            pages.add(urljoin(url, name))
    return doc, day, pages


async def fetch_tdnet(adapter, recipe, spec, headers, context):
    # Directly read the iframe's current and preceding Japanese calendar day.
    # Re-read all exposed pages: newly inserted rows can move older rows between pages.
    today = context.requested_at.astimezone(ZoneInfo("Asia/Tokyo")).date()
    captures, values = [], []
    headers = {k: v for k, v in headers.items() if not k.lower().startswith("if-")}
    for day in (today, today - timedelta(days=1)):
        pending = {TDNET + "I_list_001_" + day.strftime("%Y%m%d") + ".html"}
        done = set()
        while pending:
            url = sorted(pending)[0]
            pending.remove(url)
            c = await adapter._fetch(url, spec, headers=headers)
            if c.status != 200:
                raise ValueError("tdnet_listing_http_" + str(c.status))
            _, _, pages = tdnet_page(c.text, url)
            captures.append(c)
            values.append({"url": url, "html": c.text})
            done.add(url)
            pending.update(pages - done)
    result = replace(captures[0], text=json.dumps(values), headers={})
    result.listing_captures = captures[1:]
    return result


def parse_tdnet(recipe, raw, spec, now):
    from .technology_sources import article

    rows = {}
    pages = json.loads(raw)
    if not isinstance(pages, list) or not pages:
        raise ValueError("tdnet_pages_missing")
    for page in pages:
        doc, day, _ = tdnet_page(page["html"], page["url"])
        for tr in doc.xpath('//tr[td[contains(@class,"kjCode")]]'):
            code = tr.xpath('./td[contains(@class,"kjCode")]/text()')[0].strip()
            # JPX appends security-class 0. Never match a title mentioning 4875.
            if code not in {"4875", "48750"}:
                continue
            links = tr.xpath('./td[contains(@class,"kjTitle")]/a[@href]')
            times = tr.xpath('./td[contains(@class,"kjTime")]/text()')
            if len(links) != 1 or not times:
                raise ValueError("tdnet_company_row_changed")
            a = links[0]
            url = urljoin(page["url"], a.get("href"))
            if urlsplit(url).path.rsplit("/", 1)[-1].endswith(".pdf") is False or not spec.accepts(
                url
            ):
                raise ValueError("tdnet_document_url_changed")
            title = " ".join(a.text_content().split())
            stamp = datetime.strptime(str(day) + " " + times[0].strip(), "%Y-%m-%d %H:%M").replace(
                tzinfo=ZoneInfo("Asia/Tokyo")
            )
            m = article(
                spec,
                url,
                title,
                stamp.isoformat(),
                now,
                payload={"security_code": "4875", "listing_url": page["url"]},
            )
            m.metadata.update(provider="tdnet", publication_time_precision="minute")
            rows[url] = m
    # A valid all-company table with no 4875 disclosures is an ordinary empty result.
    return list(rows.values())


def parse_ema(recipe, raw, spec, now):
    from .technology_sources import article

    doc = html.fromstring(raw)
    rows = {}
    for card in doc.xpath('//div[contains(concat(" ",@class," ")," card-body ")]'):
        links = card.xpath(
            './/a[contains(@href,"/en/news/meeting-highlights-committee-medicinal-products-human-use-chmp-")]'
        )
        dates = card.xpath('.//*[contains(concat(" ",@class," ")," metadata-item ")]')
        if not links:
            continue
        if not dates:
            raise ValueError("ema_highlight_publication_missing")
        a = links[0]
        day = (
            datetime.strptime(" ".join(dates[0].text_content().split()), "%d %B %Y")
            .date()
            .isoformat()
        )
        m = article(
            spec, urljoin(recipe.url, a.get("href")), " ".join(a.text_content().split()), day, now
        )
        m.metadata.update(provider="ema", listing_url=recipe.feed)
        rows[m.url] = m
    if not rows:
        raise ValueError("ema_chmp_filter_empty_or_changed")
    return list(rows.values())


def subscription_ids(sources, ticker):
    from pathlib import Path

    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    approved = {
        "corporate_ir_press_releases",
        "fda_release",
        "stat_biotech_trials",
        "fiercebiotech_biotech",
        "endpoints_biopharma",
    }
    approved.update(
        {"MNOV": {"tdnet_medicinova"}, "ANNX": {"ema_chmp_highlights"}}.get(ticker, set())
    )
    approved.update(
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and metadata.get(s.source_id, {}).get("applicability") == "GLOBAL"
        and s.source_id not in EXCLUDED
        and (s.source_id != "newswire_rss" or s.default_parameters.get("rss_urls"))
    )
    return approved
