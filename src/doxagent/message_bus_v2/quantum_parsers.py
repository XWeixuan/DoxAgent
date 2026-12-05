"""Publisher listing contracts; civil dates and modifications are not exact publication times."""

import json
import re
from dataclasses import replace
from urllib.parse import urljoin

from dateutil.parser import parse as parse_date
from lxml import html

from .quantum_sources import SOURCES
from .technology_sources import article
from .technology_sources import parse_listing as parse_feed


def text(node):
    return " ".join(node.text_content().split())


def day(value):
    return parse_date(value).date().isoformat() if value else None


def parse_listing(recipe, fallback_spec, raw, now):
    # The transport spec uses the request host. Article links may intentionally
    # belong to another publisher in the same externally managed collection.
    spec = next((s for s in SOURCES.values() if recipe.feed in s.urls), fallback_spec)
    if recipe.parser == "quantum_feed":
        return parse_feed(replace(spec, parser="rss"), raw, recipe.url, now)
    found = {}

    def add(href, title, date=None, **payload):
        m = article(spec, urljoin(recipe.url, href), title, date, now, payload=payload)
        if m and title:
            m.metadata.update(listing_url=recipe.url, discovery_method="http_listing")
            found[m.url] = m

    if recipe.parser == "quantum_google":
        for row in json.loads(raw)["results"]:
            add(
                row["full_url"],
                row["headline"],
                row["published"],
                publisher_article_id=str(row["page_id"]),
                native_html=row.get("body_text"),
                native_article_url=row["full_url"],
            )
    elif recipe.parser == "quantum_wp":
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("quantum_wp_not_posts")
        for row in rows:
            add(
                row["link"],
                row["title"]["rendered"],
                row["date_gmt"] + "Z",
                publisher_article_id=str(row["id"]),
                updated_at=row.get("modified_gmt", "") + "Z",
            )
    else:
        doc = html.fromstring(raw)
        if recipe.parser == "quantum_nsa":
            for card in doc.xpath('//div[contains(concat(" ",@class," ")," info ")]'):
                links = card.xpath(
                    './/div[contains(@class,"title")]//a[contains(@href,"/Article/")]'
                )
                dates = card.xpath('.//span[contains(@class,"date")]')
                if links and dates:
                    add(links[0].get("href"), text(links[0]), day(text(dates[0])))
        elif recipe.parser == "quantum_doe":
            for card in doc.xpath('//article[contains(@class,"listing-item")]'):
                links, dates = card.xpath('.//a[@rel="bookmark"]'), card.xpath(".//time/@datetime")
                if links and dates:
                    add(links[0].get("href"), text(links[0]), dates[0][:10])
        elif recipe.parser == "quantum_openai":
            for a in doc.xpath('//a[starts-with(@href,"/index/") and .//time]'):
                titles = a.xpath('.//*[contains(concat(" ",@class," ")," text-h5 ")]')
                dates = a.xpath(".//time")
                if titles and dates:
                    add(a.get("href"), text(titles[0]), day(text(dates[0])))
        elif recipe.parser == "quantum_anthropic":
            # Cards include /research and root product pages, not just /news.
            for t in doc.xpath("//time"):
                for card in t.iterancestors():
                    links = card.xpath(".//a[@href and (.//h2 or .//h3)]")
                    if len(links) == 1 and len(card.xpath(".//time")) == 1:
                        a = links[0]
                        names = a.xpath(".//h2|.//h3")
                        add(a.get("href"), text(names[0]), day(text(t)))
                        break
                    if card.tag in {"main", "body"}:
                        break
            from .fintech_extract import rsc_data, walk

            for row in walk(rsc_data(doc)):
                if isinstance(row, dict) and all(
                    isinstance(row.get(k), str) for k in ("href", "title", "date")
                ):
                    add(row["href"], row["title"], day(row["date"]))
        elif recipe.parser == "quantum_wisekey":
            for card in doc.xpath('//div[contains(concat(" ",@class," ")," media ")]'):
                links, names = (
                    card.xpath('.//a[contains(@class,"press-link")]'),
                    card.xpath(".//h5"),
                )
                date = re.search(r"\b([A-Z][a-z]+ \d{1,2}, \d{4})\b", text(card))
                if links and names:
                    add(links[0].get("href"), text(names[0]), day(date[1]) if date else None)
        elif recipe.parser == "quantum_partners" and "poet-technologies" in recipe.url:
            for card in doc.xpath('//*[contains(concat(" ",@class," ")," w-dyn-item ")]'):
                links = card.xpath('.//a[starts-with(@href,"/news/")]')
                dates = (
                    links[0].xpath('.//*[contains(@class,"content27_text-lower")]/div[1]')
                    if links
                    else []
                )
                if links and dates:
                    names = links[0].xpath(".//h3")
                    add(
                        links[0].get("href"),
                        text(names[0]) if names else text(links[0]),
                        day(text(dates[0])),
                    )
        elif recipe.parser == "quantum_partners":
            years = doc.xpath('//*[@id="pr-button"]//span')
            year = next((text(n) for n in years if re.fullmatch(r"20\d{2}", text(n))), None)
            if not year:
                raise ValueError("ciena_selected_year_missing")
            for a in doc.xpath('//a[contains(concat(" ",@class," ")," pr-link ")]'):
                names = a.xpath('.//*[contains(@class,"pr-link-text")]')
                dd = a.xpath('.//*[contains(@class,"cn-display-3")]')
                mm = a.xpath('.//*[contains(@class,"cn-subhead-3")]')
                if names and dd and mm:
                    add(a.get("href"), text(names[0]), day(f"{text(mm[0])} {text(dd[0])} {year}"))
        else:
            raise ValueError("unknown_quantum_parser:" + recipe.parser)
    if not found:
        raise ValueError("quantum_listing_empty_or_changed:" + recipe.parser)
    return list(found.values())
