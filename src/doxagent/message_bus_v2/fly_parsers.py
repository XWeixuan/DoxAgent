"""Publisher-specific lists, including FAA statements without article permalinks."""

import json
import re
from copy import deepcopy
from urllib.parse import urljoin, urlsplit

from dateutil.parser import parse as parse_date
from lxml import html

from .fly_sources import FAA_STATEMENTS, SOURCES
from .schema import sha256_text
from .technology_sources import article


def text(node):
    return " ".join(node.text_content().split())


def day(value):
    return parse_date(value.replace("Sept.", "Sep.")).date().isoformat()


def faa_rows(raw):
    doc = html.fromstring(raw)
    rows = []
    for date in doc.xpath("//main//h3"):
        if not re.search(r"\b\d{4}\b", text(date)):
            continue
        try:
            stamp = day(text(date))
        except (ValueError, OverflowError):
            continue
        nodes = []
        for node in date.itersiblings():
            if node.tag in {"h2", "h3"}:
                break
            if text(node):
                nodes.append(deepcopy(node))
        if not nodes:
            continue
        first = nodes[0]
        names = first.xpath(".//strong|.//b")
        title = text(names[0]) if names else text(first)
        if len(title) < 8:
            continue
        if names and len(text(first)) == len(title):
            nodes = nodes[1:]
        native = "".join(html.tostring(n, encoding="unicode") for n in nodes)
        identity = stamp + "-" + sha256_text(title)[:20]
        rows.append((identity, title, stamp, native))
    return rows


def parse_listing(recipe, raw, now):
    from .aviation_sources import SOURCES as aviation_sources

    spec = next(s for s in [*SOURCES.values(), *aviation_sources.values()] if recipe.feed in s.urls)
    found = {}

    def add(link, title, date=None, **payload):
        link = urljoin(recipe.feed, link)
        message = article(spec, link, title, date, now, payload=payload)
        if not message or not title:
            return
        # LinkClick's fileticket selects the document; dropping it loses identity.
        if urlsplit(link).path.lower() == "/linkclick.aspx":
            message.url = link
            message.external_id = link
        message.metadata.update(
            provider="fly_public", listing_url=recipe.url, discovery_method="http_listing"
        )
        found[message.url] = message

    if recipe.parser == "fly_nasa_api":
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("nasa_release_contract_changed")
        for row in data:
            add(
                row["link"],
                row["title"]["rendered"],
                row["date_gmt"] + "Z",
                native_article_url=row["link"],
                native_html=row["content"]["rendered"],
                publisher_article_id=str(row["id"]),
                updated_at=row.get("modified_gmt"),
            )
    elif recipe.parser == "fly_northrop":
        widget = json.loads(raw)["widgets"][0]
        if widget.get("rfk_id") != "global_search_10_4" or not isinstance(
            widget.get("content"), list
        ):
            raise ValueError("northrop_search_contract_changed")
        for row in widget["content"]:
            if row.get("section") != "news" or row.get("is_english") not in {True, "true"}:
                continue
            stamp = "-".join(str(row["filter_by_" + k]) for k in ("year", "month", "day"))
            add(
                row["url"],
                row["name"],
                stamp,
                publisher_article_id=row["id"],
                updated_at=row.get("last_modified_date"),
            )
    elif recipe.parser == "fly_faa_statements":
        for identity, title, stamp, native in faa_rows(raw):
            add(FAA_STATEMENTS, title, stamp, native_html=native)
            message = found.pop(FAA_STATEMENTS)
            message.url = FAA_STATEMENTS + "#statement-" + identity
            message.external_id = "faa-statement:" + identity
            message.raw_payload.update(native_article_url=message.url, statement_id=identity)
            # The fragment is an internal locator, not an official article permalink.
            # URL aliases/download reuse must use this statement's provider identity.
            message.metadata["identity_evidence"] = {
                "id_kind": "stable_article",
                "url_kind": "generic",
                "provider_version": sha256_text(native),
                "language": "en",
            }
            message.metadata["locator_kind"] = "inline_statement"
            found[message.url] = message
    else:
        doc = html.fromstring(json.loads(raw)["html"] if recipe.parser == "fly_nasa_clps" else raw)
        if recipe.parser in {"fly_nsf", "fly_ars"}:
            for card in doc.xpath("//article"):
                links = card.xpath(".//h2/a[@href]")
                dates = card.xpath(".//time/@datetime")
                if links and dates:
                    add(links[0].get("href"), text(links[0]), dates[0])
        elif recipe.parser == "fly_nasa_clps":
            for card in doc.xpath('//*[contains(concat(" ",@class," ")," hds-content-item ")]'):
                links = card.xpath('.//a[contains(@class,"hds-content-item-heading")]')
                if not links:
                    links = card.xpath(".//h3//a|.//h4//a")
                if not links:
                    links = [a for a in card.xpath(".//a[@href]") if len(text(a)) > 15]
                if links:
                    add(links[0].get("href"), text(links[0]))
        elif recipe.parser == "fly_nasa_moon":
            for row in doc.xpath("//main//table//tr"):
                cells = row.xpath("./td")
                links = row.xpath(".//a[@href]")
                if len(cells) >= 2 and links:
                    try:
                        stamp = day(text(cells[-1]))
                    except (ValueError, OverflowError):
                        continue
                    add(links[0].get("href"), text(links[0]), stamp)
        elif recipe.parser == "fly_ssc_news":
            for card in doc.xpath('//article[contains(@class,"article-listing-item")]'):
                links = card.xpath(".//h1/a|.//h2/a")
                dates = card.xpath(".//time/@datetime")
                if links:
                    # AF ArticleCS lists use a civil display date, not an instant.
                    add(links[0].get("href"), text(links[0]), dates[0][:10] if dates else None)
        elif recipe.parser == "fly_ssc_media":
            for paragraph in doc.xpath('//div[@role="tabpanel"]//p'):
                full = text(paragraph)
                for link in paragraph.xpath(".//a[@href]"):
                    u = urljoin(recipe.feed, link.get("href"))
                    path = urlsplit(u).path.lower()
                    if not (
                        "/newsroom/article/" in path
                        or path.endswith(".pdf")
                        or path == "/linkclick.aspx"
                    ):
                        continue
                    prefix = full[: full.find(text(link))]
                    dates = re.findall(r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\s*[-–]", prefix)
                    add(u, text(link), day(dates[-1]) if dates else None)
        elif recipe.parser == "fly_lockheed":
            for card in doc.xpath('//*[contains(concat(" ",@class," ")," wd_item ")]'):
                links = card.xpath('.//div[@class="wd_title"]/a')
                dates = card.xpath('.//div[@class="wd_date"]')
                if links and dates:
                    add(links[0].get("href"), text(links[0]), day(text(dates[0])))
        elif recipe.parser == "fly_syn":
            # Only the English Press Release category (c=1-1-), not all news/events.
            for card in doc.xpath("//main//article|//main//li[.//time]"):
                links, dates = card.xpath(".//h2//a|.//h3//a"), card.xpath(".//time/@datetime")
                if links and dates:
                    add(links[0].get("href"), text(links[0]), dates[0])
    if not found:
        raise ValueError("fly_listing_empty_or_changed:" + recipe.parser)
    return list(found.values())
