"""Publisher-scoped native lists; civil dates never become precise publication clocks."""

import json
import re
from urllib.parse import urljoin

from dateutil.parser import parse as parse_date
from lxml import html

from .fintech_extract import walk
from .technology_sources import article


def text(node):
    return " ".join(node.text_content().split())


def router_data(raw):
    """React Router's public .data response uses devalue indexed references."""
    values = json.loads(raw)
    memo = {}

    def resolve(index):
        if not isinstance(index, int) or isinstance(index, bool):
            return index
        if index < 0:
            return None
        if index in memo:
            return memo[index]
        v = values[index]
        memo[index] = None
        if isinstance(v, dict):
            result = {
                values[int(k[1:])] if re.fullmatch(r"_\d+", k) else k: resolve(x)
                for k, x in v.items()
            }
        elif isinstance(v, list):
            result = [resolve(x) for x in v]
        else:
            result = v
        memo[index] = result
        return result

    return resolve(0)


def parse_listing(recipe, spec, raw, now):
    from .space_sources import SOURCES

    spec = SOURCES[spec.source_id]
    if recipe.parser.startswith("space_fcc_"):
        from .space_fcc import parse_listing as fcc_list

        return fcc_list(recipe, spec, raw, now)
    rows = {}

    def add(url, title, stamp=None, **payload):
        m = article(spec, urljoin(recipe.feed, url), title, stamp, now, payload=payload)
        if m:
            m.metadata.update(
                provider="space_public", listing_url=recipe.url, discovery_method="http_listing"
            )
            rows[m.url] = m

    if recipe.parser == "space_wp":
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("space_wordpress_contract_changed")
        for x in data:
            add(
                x["link"],
                x["title"]["rendered"],
                x["date_gmt"] + "Z",
                publisher_article_id=str(x["id"]),
                updated_at=x["modified_gmt"] + "Z",
            )
    elif recipe.parser == "space_fierce":
        for x in json.loads(raw)["data"]:
            a = x["attributes"]
            if x.get("type") != "node--article":
                raise ValueError("fierce_network_article_type_mismatch")
            add(
                a["path"]["alias"],
                a["title"],
                a["field_date_published"],
                publisher_article_id=x["id"],
                updated_at=a["changed"],
            )
    elif recipe.parser == "space_informa" and raw.lstrip().startswith("["):
        data = router_data(raw)
        templates = [
            x["template"]
            for x in walk(data)
            if isinstance(x.get("template"), dict) and x["template"].get("type") == "TopicSecondary"
        ]
        if len(templates) != 1 or templates[0].get("title") != "Satellite":
            raise ValueError("informa_satellite_scope_changed")
        for x in templates[0]["contents"]:
            if x.get("contentType") == "Article":
                add(x["articleUrl"], x["articleName"], parse_date(x["date"]).date().isoformat())
    elif recipe.parser == "space_vodafone":
        for x in json.loads(raw)["data"]:
            add(x["newsUrl"], x["newsTitle"], parse_date(x["newsDate"]).date().isoformat())
    elif recipe.parser == "space_verizon":
        for x in json.loads(raw)["result"]:
            if x.get("newsType") == "press_release" and not x.get("isDeleted"):
                add(x["link"], x["title"], x.get("publishedAt"), publisher_article_id=x["sid"])
    else:
        d = html.fromstring(raw)
        if recipe.parser == "space_att":
            for a in d.xpath('//a[contains(@href,"/story/") and not(.//img)]'):
                title = text(a)
                if len(title) > 24:
                    add(a.get("href"), title)
        elif recipe.parser == "space_blue":
            for a in d.xpath('//a[.//h2[contains(@class,"cardHeading")]]'):
                add(a.get("href"), text(a))
        elif recipe.parser == "space_sce":
            for a in d.xpath('//a[contains(concat(" ",@class," ")," news-listing-card ")]'):
                title, date = (
                    a.xpath(".//h2"),
                    a.xpath('.//p[contains(@class,"news-listing-card_meta")]'),
                )
                if title and date:
                    add(a.get("href"), text(title[0]), parse_date(text(date[0])).date().isoformat())
        elif recipe.parser == "space_rakuten":
            for a in d.xpath('//a[contains(@href,"/english/news/press/")]'):
                match = re.search(r"/press/(\d{4})/(\d{2})(\d{2})_\d+/?$", a.get("href", ""))
                if match and text(a):
                    add(a.get("href"), text(a), "-".join(match.groups()))
        elif recipe.parser == "space_spaceflight":
            for n in d.xpath('//li[contains(@class,"archive-item")]'):
                links, dates = n.xpath(".//h3/a"), n.xpath(".//time/@datetime")
                if links and dates:
                    add(links[0].get("href"), text(links[0]), dates[0])
        elif recipe.parser == "space_council":
            selected = d.xpath('//input[@name="Topic" and @value="130653" and @checked]')
            if not selected:
                raise ValueError("council_space_filter_not_applied")
            # The query must remain bound to the requested Space topic.
            for n in d.xpath("//article"):
                links, dates = (
                    n.xpath('.//a[contains(@href,"/press/press-releases/")]'),
                    n.xpath(".//time/@datetime"),
                )
                if links:
                    add(links[0].get("href"), text(links[0]), dates[0] if dates else None)
        elif recipe.parser == "space_informa":
            # A blocked Informa page must not be mistaken for an empty topic.
            raise ValueError("informa_satellite_native_list_unavailable")
        else:
            raise ValueError("space_unknown_parser:" + recipe.parser)
    if not rows:
        raise ValueError("space_listing_empty_or_changed:" + recipe.parser)
    return list(rows.values())
