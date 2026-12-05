"""Requested section scopes and publisher time precision, without browser polling."""

import json
import re
import unicodedata
from datetime import datetime, UTC
from dataclasses import replace
from urllib.parse import urljoin
from html import unescape
from lxml import html
from dateutil.parser import parse as parse_date

from .technology_sources import article
from .materials_sources import SOURCES


def text(node):
    return " ".join(node.text_content().split())


def smm_url(identity, title):
    # The public frontend's titleFormat / buildIdSlugSegment, not an inferred URL.
    slug = unicodedata.normalize("NFKC", title)
    slug = re.sub(r"[`~!@#$^&*()=|{}':;\"\[\].<>/?~！￥……（）——【】‘’；：”“。，、？%]", "", slug)
    slug = slug.replace("  ", " ").replace(" ", "-").lower().strip("-")
    return "https://news.metal.com/en/newscontent/" + identity + ("-" + slug if slug else "")


def parse_nist(spec, raw, url, now):
    rows = []
    if "csrc.nist.gov" in url:
        for card in html.fromstring(raw).xpath('//div[contains(@class,"news-list-item")]'):
            links = card.xpath('.//strong/a[@href]')
            dates = card.xpath('.//*[starts-with(@id,"news-date-")]')
            if links and dates:
                m = article(spec, urljoin(url,links[0].get("href")), text(links[0]),
                            parse_date(text(dates[0])).date().isoformat(), now)
                if m: rows.append(m)
        if not rows: raise ValueError("nist_pqc_listing_changed")
        return rows
    for card in html.fromstring(raw).xpath('//article[contains(@class,"nist-teaser")]'):
        links = card.xpath(".//h3/a[@href]")
        dates = card.xpath(".//time/@datetime")
        if links and dates:
            # This template serializes a civil day as 12:00Z; it is not a clock.
            m = article(
                spec,
                urljoin(url, links[0].get("href")),
                text(links[0]),
                dates[0][:10],
                now,
                payload={"nist_chips": "/chips/" in url},
            )
            if m:
                rows.append(m)
    if not rows:
        raise ValueError("nist_requested_listing_changed")
    return rows


def parse_listing(recipe, raw, now):
    spec = next(s for s in SOURCES.values() if recipe.feed in s.urls)
    if recipe.parser == "materials_mining_rss":
        from .technology_sources import parse_listing as parse_feed

        return parse_feed(replace(spec, parser="rss"), raw, recipe.url, now)
    if recipe.parser == "materials_dod":
        from .public_listing import parse_listing as original

        kind = "dod_contracts" if "/Contracts/" in recipe.feed else "dod_releases"
        return original(replace(recipe, parser=kind), spec, raw, now)
    rows = {}

    def add(url, title, date, summary=None, **payload):
        m = article(
            spec,
            urljoin(recipe.feed, url),
            unescape(title),
            date,
            now,
            summary=summary,
            payload=payload,
        )
        if m:
            m.metadata.update(
                provider="materials_public", listing_url=recipe.url, discovery_method="http_listing"
            )
            old = rows.get(m.url)
            if old is None or m.published_at >= old.published_at:
                rows[m.url] = m

    if recipe.parser == "materials_smm":
        data = json.loads(raw)
        if data.get("code") != 100000:
            raise ValueError("smm_list_access_denied")
        expected = (30, 323, 324)[spec.urls.index(recipe.feed)]
        for r in data["data"]["news_list"]:
            if str(expected) not in str(r["news_metal_ids"]).split(","):
                raise ValueError("smm_metal_scope_changed")
            add(
                smm_url(r["news_id"], r["title"]),
                r["title"],
                datetime.fromtimestamp(r["pub_date"], UTC).isoformat(),
                r.get("profile"),
                publisher_article_id=r["news_id"],
                metal_id=expected,
            )
    elif recipe.parser == "materials_mining":
        for r in json.loads(raw):
            if 193542 not in r["categories"]:
                raise ValueError("mining_category_scope_changed")
            add(
                r["link"],
                r["title"]["rendered"],
                r["date_gmt"] + "Z",
                html.fromstring("<div>" + r["excerpt"]["rendered"] + "</div>").text_content(),
                publisher_article_id=str(r["id"]),
                updated_at=r.get("modified_gmt"),
            )
    elif recipe.parser == "materials_spglobal":
        if raw.lstrip().startswith("{"):
            for r in json.loads(raw)["response"]["docs"]:
                if "Metals & Mining" not in r.get("es_theme_ss", []):
                    raise ValueError("spglobal_metals_scope_changed")
                if r.get("es_division_s") != "S&P Global Energy" or r.get(
                    "es_content_type_s"
                ) not in {"News", "Infographic"}:
                    raise ValueError("spglobal_news_scope_changed")
                add(
                    r["es_url_s"],
                    r["es_title_t"],
                    r["es_unified_dt"],
                    r.get("es_description_t"),
                    publisher_article_id=str(r["id"]),
                )
        else:
            d = html.fromstring(raw)
            if not d.xpath(
                '//*[@role="checkbox"][@aria-checked="true"][@data-filter-options="Commodity: Metals & Mining"]'
            ):
                raise ValueError("spglobal_browser_metals_filter_missing")
            for card in d.xpath(
                '//*[contains(concat(" ",normalize-space(@class)," ")," box-card-component_content ")]'
            ):
                links = card.xpath('.//a[contains(@class,"box-card-component_content_title-link")]')
                dates = card.xpath('.//*[contains(@class,"box-card-component_content_subtitle")]')
                if links and dates:
                    add(
                        links[0].get("href"),
                        text(links[0]),
                        parse_date(text(dates[0])).date().isoformat(),
                    )
    else:
        d = html.fromstring(raw)
        if recipe.parser == "materials_doe":
            for card in d.xpath(
                '//*[contains(concat(" ",normalize-space(@class)," ")," collection-item-wrapper ")]'
            ):
                links = card.xpath('.//a[contains(@class,"collection-item__link")]')
                dates = card.xpath('.//*[contains(@class,"collection-item__date")]')
                if links and dates:
                    add(
                        links[0].get("href"),
                        text(links[0]),
                        parse_date(text(dates[0])).date().isoformat(),
                    )
        elif recipe.parser == "materials_exim":
            for card in d.xpath(
                '//*[contains(concat(" ",normalize-space(@class)," ")," views-row ")]'
            ):
                links = card.xpath('.//*[contains(@class,"views-field-title")]//a[@href]')
                dates = card.xpath('.//*[contains(@class,"views-field-field-release-date")]')
                if links and dates:
                    add(
                        links[0].get("href"),
                        text(links[0]),
                        parse_date(text(dates[0])).date().isoformat(),
                    )
        elif recipe.parser == "materials_whitehouse":
            for card in d.xpath('//main//li[contains(@class,"wp-block-post")]'):
                links = card.xpath(".//h2//a[@href]")
                dates = card.xpath(".//time/@datetime")
                if links and dates and "/presidential-actions/" in links[0].get("href"):
                    add(links[0].get("href"), text(links[0]), dates[0])
        elif recipe.parser == "materials_dla":
            for tr in d.xpath("//tr[td]"):
                cells = tr.xpath("./td")
                links = tr.xpath(
                    './/a[contains(@href,"/Strategic%20Materials/") or contains(@href,"/Strategic Materials/")]'
                )
                if len(cells) >= 3 and links:
                    date = parse_date(text(cells[-1])).date().isoformat()
                    add(
                        links[0].get("href"),
                        text(links[0]),
                        date,
                        publisher_article_id=text(cells[0]),
                    )
        elif recipe.parser == "materials_mofcom":
            for a in d.xpath('//a[contains(@href,"/zcfb/blgg/gg/2026/art/")]'):
                date = re.search(r"\b(2026-\d{2}-\d{2})\b", text(a.getparent()))
                if date and text(a):
                    add(a.get("href"), text(a), date[1])
        else:
            raise ValueError("unknown_materials_parser")
    if not rows:
        raise ValueError("materials_listing_empty_or_changed:" + recipe.parser)
    return list(rows.values())
