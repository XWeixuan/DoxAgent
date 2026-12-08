"""Scoped publisher contracts. Calendar-only dates remain DATE, not exact clocks."""

import json
import re
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from dateutil.parser import parse as dateparse
from lxml import html

from .technology_sources import article


def text(n):
    return " ".join(n.text_content().split())


def vue(n):
    values = n.xpath(".//@v-html")
    if values:
        m = re.search(r"applyContentStyle\('(.*)'\)", values[0])
        if m:
            return re.sub(r"\\u([0-9a-fA-F]{4})", lambda x: chr(int(x[1], 16)), m[1]).replace(
                "\\'", "'"
            )
    return text(n)


def newsroom_rows(raw):
    d = html.fromstring(raw)
    rows = {}
    for n in d.xpath('//*[contains(concat(" ",@class," ")," w-dyn-item ")]'):
        a = n.xpath(".//a[@data-home-thumb]")
        h = n.xpath(".//h2|.//h3")
        stamp = n.xpath('.//*[contains(@class,"text-date-home")]')
        if a and h and stamp:
            url = urljoin("https://news.hims.com/", a[0].get("href"))
            rows[url] = (
                text(h[0]),
                url,
                dateparse(text(stamp[0])).date().isoformat(),
                False,
                "",
                "",
                {},
            )
    if not rows:
        raise ValueError("hims_newsroom_contract_changed")
    return list(rows.values())


def parse_listing(recipe, spec, raw, now):
    from .biopharma_sources import SOURCES as BIO
    from .hims_sources import SOURCES

    spec = SOURCES.get(spec.source_id) or BIO[spec.source_id]
    d = None if recipe.parser == "hims_fierce" else html.fromstring(raw)
    rows = {}

    def add(u, t, stamp=None, **kw):
        m = article(
            spec,
            urljoin(recipe.feed, u),
            t,
            stamp,
            now,
            summary=kw.pop("summary", None),
            payload=kw,
        )
        if m:
            m.metadata.update(provider="hims_public", listing_url=recipe.url)
        if m and (m.url not in rows or m.published_at < rows[m.url].published_at):
            rows[m.url] = m

    p = recipe.parser
    if p in {"hims_fda_risk", "hims_fda_policy"}:
        for tr in d.xpath("//main//table//tr[td]"):
            cells = tr.xpath("./td")
            stamp = dateparse(text(cells[0])).date().isoformat()
            for a in tr.xpath(".//a[@href]"):
                add(a.get("href"), text(a), stamp)
    elif p == "hims_fda_press":
        for a in d.xpath('//main//a[contains(@href,"/news-events/press-announcements/")]'):
            parts = re.split(r"\s+-\s+", text(a), maxsplit=1)
            if len(parts) == 2:
                add(a.get("href"), parts[1], dateparse(parts[0]).date().isoformat())
    elif p == "hims_ftc":
        for n in d.xpath(
            '//main//div[contains(concat(" ",@class," ")," group ")]'
            '[.//h3[contains(@class,"node-title")]]'
        ):
            a = n.xpath(".//h3/a")
            dates = n.xpath(".//time/@datetime")
            if a and dates:
                add(
                    a[0].get("href"),
                    text(a[0]),
                    dates[0][:10],
                    summary=" ".join(
                        n.xpath('.//*[contains(@class,"field--name-body")]//text()')
                    ).strip(),
                )
    elif p == "hims_novo":
        for a in d.xpath('//a[contains(@href,"/media/press-releases/")]'):
            dates = a.getparent().xpath("preceding-sibling::h3[1]")
            if dates:
                dt = vue(dates[0]).split("|")[0].strip()
                year = None
                # The current year heading scopes the official archive; never guess from a slug.
                years = a.xpath("preceding::h2[1]")
                if years and re.search(r"20\d\d", vue(years[0])):
                    year = int(re.search(r"20\d\d", vue(years[0]))[0])
                add(
                    a.get("href"),
                    vue(a),
                    dateparse(dt + " " + str(year)).date().isoformat() if year else None,
                )
    elif p == "hims_lilly":
        for n in d.xpath('//article[.//a[contains(@href,"news-release-details")]]'):
            a = n.xpath('.//a[contains(@href,"news-release-details")]')
            dates = n.xpath('.//time/@datetime|.//*[contains(@class,"date")]/text()')
            if a:
                add(
                    a[0].get("href"),
                    text(a[0]),
                    dateparse(dates[0]).date().isoformat() if dates else None,
                )
    elif p == "hims_ro_wire":
        # PR Newswire's company-scoped page, never the global wire listing.
        if not d.xpath('//h1[starts-with(concat(normalize-space(.)," "),"News from Ro ")]'):
            raise ValueError("ro_wire_company_scope_changed")
        from types import SimpleNamespace
        from .newswire_listing import parse_listing as parse_wire
        return parse_wire(raw, SimpleNamespace(source_id="prnewswire_massive",
                          entry_url=recipe.url, display_name="Ro"), now)
    elif p == "hims_ro":
        headings = d.xpath(
            "//*[self::h2 or self::h3][translate(normalize-space(.),"
            '"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="press releases"]'
        )
        if not headings:
            raise ValueError("ro_press_scope_unavailable")
        for a in headings[0].getparent().xpath(".//a[@href][.//h5 or .//h4]"):
            add(a.get("href"), text(a))
    elif p == "hims_hunter":
        for attr in ["featured-article", "category-article"]:
            for a in d.xpath("//a[@" + attr + '="link"]'):
                n = a.getparent()
                heads = n.xpath(".//*[@" + attr + '="title"]')
                dates = n.xpath(".//*[@" + attr + '="published-date"]')
                if not heads or not dates:
                    raise ValueError("hunter_news_card_contract_changed")
                stamp = (
                    dateparse(text(dates[0]))
                    .replace(tzinfo=ZoneInfo("America/New_York"))
                    .isoformat()
                )
                add(a.get("href"), text(heads[0]), stamp)
    elif p == "hims_fierce":
        for item in json.loads(raw)["data"]:
            x = item["attributes"]
            add(
                x["path"]["alias"],
                x["title"],
                x["field_date_published"],
                publisher_article_uuid=item["id"],
                updated_at=x.get("changed"),
            )
    else:
        raise ValueError("hims_unknown_parser")
    if not rows:
        raise ValueError("hims_listing_empty_or_changed:" + p)
    return list(rows.values())
