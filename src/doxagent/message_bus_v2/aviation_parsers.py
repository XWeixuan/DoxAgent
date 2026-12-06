"""Requested aviation sections and native publication precision."""

import json
from urllib.parse import urljoin

from dateutil.parser import parse as parse_date
from lxml import html

from .aviation_sources import SOURCES
from .schema import sha256_text
from .technology_sources import article


def text(n):
    return " ".join(n.text_content().split())


def parse_listing(recipe, raw, now):
    spec = next(s for s in SOURCES.values() if recipe.feed in s.urls)
    found = {}

    def add(url, title, date=None, **payload):
        m = article(spec, urljoin(recipe.feed, url), title, date, now, payload=payload)
        if m and title:
            m.metadata.update(
                provider="aviation_public", listing_url=recipe.url, discovery_method="http_listing"
            )
            found[m.url] = m

    if recipe.parser == "aviation_wp":
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("aviation_wp_contract_changed")
        for r in rows:
            add(
                r["link"],
                r["title"]["rendered"],
                r["date_gmt"] + "Z",
                publisher_article_id=str(r["id"]),
                updated_at=r.get("modified_gmt", "") + "Z",
            )
    elif recipe.parser == "aviation_anduril":
        data = json.loads(raw)
        for r in data["hits"]:
            if r.get("_type") == "article" and "voyager" not in r.get("categories", []):
                add(
                    "https://www.anduril.com" + r["path"],
                    r["title"],
                    r.get("date"),
                    publisher_article_id=r["objectID"],
                    content_hash=sha256_text(r.get("content", "")),
                )
    elif recipe.parser == "aviation_ain":
        if raw.lstrip().startswith("{"):
            data = json.loads(raw)["data"]
        else:
            doc = html.fromstring(raw)
            data = json.loads(doc.xpath('//script[@id="__NEXT_DATA__"]/text()')[0])["props"][
                "pageProps"
            ]["newsData"]
        from .fintech_extract import walk

        for r in walk(data):
            if r.get("__typename") == "NodeAinArticle" and r.get("title") and r.get("path"):
                date = r.get("fieldAinPublicationDate", {}).get("date")
                add(r["path"]["alias"], r["title"], date[:10] if date else None)
    else:
        doc = html.fromstring(raw)
        if recipe.parser == "aviation_faa":
            for card in doc.xpath('//div[contains(concat(" ",@class," ")," views-row ")]'):
                a = card.xpath('.//h1[contains(@class,"title--newsroom-item")]/a')
                d = card.xpath('.//div[contains(@class,"views-field-field-effective-date")]')
                if a and d:
                    add(a[0].get("href"), text(a[0]), parse_date(text(d[0])).date().isoformat())
        elif recipe.parser == "aviation_week":
            for card in doc.xpath('//div[contains(concat(" ",@class," ")," teaser__content ")]'):
                a, d = card.xpath(".//a[@href]"), card.xpath(".//time/@datetime")
                if a and d:
                    add(a[0].get("href"), text(a[0]), d[0])
        elif recipe.parser == "aviation_breaking":
            for card in doc.xpath('//article[contains(@class,"post-card")]'):
                categories = card.xpath('.//a[@rel="category tag"]/@href')
                if recipe.feed.rstrip("/") not in {u.rstrip("/") for u in categories}:
                    continue
                a = card.xpath('.//h3[contains(@class,"post-card__title")]/a')
                if a:
                    add(a[0].get("href"), text(a[0]), publisher_article_id=card.get("id"))
        elif recipe.parser == "aviation_wisk":
            for a in doc.xpath('//a[contains(@href,"newsroom/") and .//h3]'):
                names = a.xpath(".//h3")
                dates = a.xpath('.//*[@data-framer-name="Date"]')
                if names and dates:
                    add(
                        a.get("href"), text(names[0]), parse_date(text(dates[0])).date().isoformat()
                    )
            for t in doc.xpath("//time[@datetime]"):
                for card in t.iterancestors():
                    links = card.xpath('.//a[contains(@href,"newsroom/") and (.//h2 or .//h3)]')
                    if links and len(card.xpath(".//time")) == 1:
                        names = links[0].xpath(".//h2|.//h3")
                        add(links[0].get("href"), text(names[0]), t.get("datetime")[:10])
                        break
                    if card.tag in {"main", "body"}:
                        break
        elif recipe.parser == "aviation_stellantis":
            for item in doc.xpath('//ul[contains(concat(" ",@class," ")," press-doc ")]/li'):
                links = item.xpath(
                    './/a[contains(@class,"document-name") and '
                    'contains(@href,"/en/news/press-releases/")]'
                )
                dates = item.xpath(".//b")
                if links and dates:
                    add(
                        links[0].get("href"),
                        text(links[0]),
                        parse_date(text(dates[0])).date().isoformat(),
                    )
        else:
            raise ValueError("aviation_unknown_parser:" + recipe.parser)
    if not found:
        raise ValueError("aviation_listing_empty_or_changed:" + recipe.parser)
    return list(found.values())
