"""HTTP discovery in front of existing RSS sources; BODY and source identities stay put."""

from __future__ import annotations

import time
import asyncio
from contextlib import nullcontext
from .publisher_http import network_timeout, source_http_scope
import copy
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

from .schema import AcquisitionFailure, PollResult, sha256_text
from .technology_sources import TechnologySource, article, QUANTUM_ZEITGEIST_FEEDS

PRIMARY_TIMEOUT_SECONDS = 12
DEFAULT_MAX_CACHE_AGE_SECONDS = 120


def fresh_query_bucket(context):
    """Keep cache freshness aligned with the configured sub-minute polling cadence."""
    bindings = getattr(context, "bindings", None) or [getattr(context, "binding", None)]
    intervals = [b.polling.target_interval_seconds for b in bindings if b is not None]
    if not intervals:
        source = getattr(context, "source", None)
        config = getattr(source, "default_polling_config", None)
        intervals = [getattr(config, "target_interval_seconds", 60)]
    return int(context.requested_at.timestamp()) // max(1, min(60, min(intervals)))

# Deliberate RSS choices are normal RSS polls, not failed crawler fallbacks.
RSS_ONLY_SOURCES = {"army_news_rss", "dcd_infrastructure_rss", "tomshardware_rss"}
AVIATION_TOPICS = {
    "186836": "Launch Vehicles & Propulsion",
    "186841": "Satellites",
    "186846": "Budget, Policy & Regulation",
    "186851": "Operations & Safety",
    "456": "Commercial Space",
}


@dataclass(frozen=True)
class Listing:
    feed: str
    url: str
    parser: str
    route: str = "direct"
    transport: str = "curl"
    fresh_query: bool = False
    max_age_seconds: int | None = None
    coverage_review: str | None = None
    method: str = "GET"
    rss_fallback: bool = True
    cache_diagnostic_only: bool = False


RECIPES = {
    "data_center_frontier": (
        Listing(
            "https://www.datacenterfrontier.com/__rss/website-scheduled-content.xml?input=%7B%22sectionAlias%22:%22home%22%7D",
            "https://scorpia.graphql.aspire-ebm.com",
            "frontier_api",
            "us-standard-5",
        ),
    ),
    "dod_contracts": (
        Listing(
            "https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=400&Site=945&max=50",
            "https://www.war.gov/News/Contracts/",
            "dod_contracts",
        ),
    ),
    "nsf_news": (
        Listing(
            "https://www.nsf.gov/rss/rss_www_news.xml",
            "https://www.nsf.gov/news",
            "nsf",
            "us-standard-5",
            method="POST",
        ),
    ),
    "army_news_rss": (
        Listing(
            "https://www.army.mil/rss/static/0.xml",
            "https://www.army.mil/news",
            "army",
            "us-standard-5",
            coverage_review="army_worldwide_is_curated_and_omits_current_rss_articles",
        ),
    ),
    "world_nuclear_news": (
        Listing(
            "https://www.world-nuclear-news.org/rss", "https://www.world-nuclear-news.org/", "wnn"
        ),
    ),
    "canary_media": (
        Listing(
            "https://www.canarymedia.com/rss.rss",
            "https://www.canarymedia.com/articles",
            "canary",
            route="sg-standard-1",
            # GET's rendered list remains stale even behind fresh CDN responses.
            # This read-only list POST is uncached at both the edge and origin.
            method="POST",
        ),
    ),
    "technews_hardware": tuple(
        Listing(
            "https://technews.tw/category/" + p + "/feed/",
            "https://technews.tw/wp-json/wp/v2/posts?categories="
            + category
            + "&per_page=40&context=embed",
            "technews_embed",
            route="sg-standard-1",
            fresh_query=True,
        )
        for p, category in (("semiconductor", "93648"), ("ai", "19819"))
    ),
    "crn_cloud_security_datacenter": tuple(
        Listing(
            "https://www.crn.com/news/" + p + "/rss.xml",
            "https://www.crn.com/query-index.json?offset=0&limit=50&sheet=" + p,
            "crn",
            "us-standard-5",
        )
        for p in ("cloud", "security", "data-center")
    ),
    "dod_releases": (
        Listing(
            "https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=9&Site=945&max=50",
            "https://www.war.gov/News/Releases/",
            "dod_releases",
            "de-standard-1",
        ),
    ),
    "aviationweek_rss": tuple(
        Listing(
            "https://aviationweek.com/awn/rss-feed-by-content-source",
            "https://aviationweek.com/taxonomy/term/" + topic,
            "aviation",
            "us-standard-5",
            fresh_query=True,
        )
        for topic in AVIATION_TOPICS
    ),
    "utility_dive": (
        Listing(
            "https://www.utilitydive.com/feeds/news/",
            "https://www.utilitydive.com/",
            "utility",
            transport="urllib",
            fresh_query=True,
        ),
    ),
    "etnews_rss": (
        Listing(
            "https://rss.etnews.com/06.xml",
            "https://www.etnews.com/news/section.html?id1=06",
            "etnews",
        ),
    ),
    "quantum_zeitgeist": tuple(
        Listing(
            feed, feed, "rss", route="jp-standard-6", transport="urllib", method="POST", rss_fallback=False,
        )
        # Read-only POST avoids the category feed GET's day-long cache.
        for feed in QUANTUM_ZEITGEIST_FEEDS
    ),
    "huggingnews_rss": (
        Listing(
            "https://huggingnews.com/feed.xml",
            "https://huggingnews.com/__data.json",
            "hugging",
            "de-standard-1",
        ),
    ),
    "quantum_computing_report": (
        Listing(
            "https://quantumcomputingreport.com/feed/",
            "https://quantumcomputingreport.com/news/",
            "qcr",
            fresh_query=True,
        ),
    ),
    "tomshardware_rss": (
        Listing(
            "https://www.tomshardware.com/feeds.xml",
            "https://www.tomshardware.com/news/",
            "toms_news",
            fresh_query=True,
            max_age_seconds=300,
        ),
    ),
    "dcd_infrastructure_rss": (
        Listing(
            "https://www.datacenterdynamics.com/en/rss/",
            "https://www.datacenterdynamics.com/en/news/?page=1",
            "dcd",
            "us-standard-5",
            max_age_seconds=300,
            coverage_review="dcd_news_list_omits_analysis_opinions_and_whitepapers_in_original_feed",
        ),
    ),
    "thelec_semiconductors_rss": (
        Listing(
            "https://www.thelec.kr/rss/S1N2.xml",
            "https://www.thelec.kr/news/articleList.html",
            "thelec",
            route="sg-standard-1",
            method="POST",
        ),
    ),
    "defensescoop_drones": tuple(
        Listing(
            "https://defensescoop.com/tag/" + p + "/feed/",
            "https://defensescoop.com/tag/" + p + "/",
            "scoop",
            fresh_query=True,
        )
        for p in ("drones", "counter-drone")
    ),
    "enterprise_apps_official_rss": (
        Listing(
            "https://news.sap.com/feed/",
            "https://news.sap.com/wp-json/wp/v2/posts?per_page=50&_fields=id,link,title,date_gmt,modified_gmt,excerpt",
            "wp_rest",
            fresh_query=True,
        ),
        Listing(
            "https://www.salesforce.com/news/feed/",
            "https://www.salesforce.com/news/wp-json/wp/v2/posts?per_page=50&_fields=id,link,title,date_gmt,modified_gmt,excerpt",
            "wp_rest",
        ),
        Listing(
            "https://newsroom.workday.com/press-releases?pagetemplate=rss",
            "https://newsroom.workday.com/press-releases",
            "workday",
            route="sg-standard-1",
            fresh_query=True,
        ),
        # Salesforce's official feed includes custom post types, not just posts.
        # Keep them as independent units of the same external source/feed.
        *(
            Listing(
                "https://www.salesforce.com/news/feed/",
                "https://www.salesforce.com/news/wp-json/wp/v2/"
                + kind
                + "?per_page=50&_fields=id,link,title,date_gmt,modified_gmt,excerpt",
                "wp_rest",
            )
            for kind in ("sf_linked_content", "sf_press_release")
        ),
    ),
}


from .fintech_sources import listing_recipes as _fintech_recipes
RECIPES.update(_fintech_recipes())
from .biopharma_sources import listing_recipes as _biopharma_recipes
RECIPES.update(_biopharma_recipes())
from .securities_sources import listing_recipes as _securities_recipes
RECIPES.update(_securities_recipes())
from .materials_sources import listing_recipes as _materials_recipes
RECIPES.update(_materials_recipes())
MATERIALS_IDS=frozenset(_materials_recipes())
from .quantum_sources import listing_recipes as _quantum_recipes
RECIPES.update(_quantum_recipes())
QUANTUM_IDS=frozenset(_quantum_recipes())
from .aviation_sources import listing_recipes as _aviation_recipes
RECIPES.update(_aviation_recipes())
AVIATION_IDS=frozenset(_aviation_recipes())
from .space_sources import listing_recipes as _space_recipes
RECIPES.update(_space_recipes())
SPACE_IDS=frozenset(_space_recipes())
from .hims_sources import listing_recipes as _hims_recipes
RECIPES.update(_hims_recipes())
HIMS_IDS=frozenset(_hims_recipes())
from .fly_sources import listing_recipes as _fly_recipes
RECIPES.update(_fly_recipes())
FLY_IDS=frozenset(_fly_recipes())
from .nuclear_health_sources import listing_recipes as _nh_recipes
RECIPES.update(_nh_recipes())
NH_IDS=frozenset(_nh_recipes())
from .mobility_datacenter_sources import listing_recipes as _md_recipes
RECIPES.update(_md_recipes())
MD_IDS=frozenset(_md_recipes())
from .index_changes import listing_recipes as _index_recipes
RECIPES.update(_index_recipes())
INDEX_IDS=frozenset(_index_recipes())


def enabled(source):
    from .rss_http_race import enabled as race_enabled

    if race_enabled(source):
        return True
    return (
        source.source_id in RECIPES
        and source.default_parameters.get("discovery_mode") == "http_listing"
    )


def endpoint_units(source, binding=None):
    from .rss_http_race import enabled as race_enabled, endpoint_units as race_units

    if race_enabled(source):
        return race_units(source, binding)
    recipes = RECIPES[source.source_id]
    if source.source_id == "fda_release" and binding is not None and binding.ticker not in {"PHAR", "AUTL"}:
        recipes = tuple(r for r in recipes if r.parser != "bio_fda_recalls")
    if source.source_id == "enterprise_apps_official_rss" and binding is not None:
        feeds = binding.source_parameters.get("rss_urls", source.default_parameters.get("rss_urls"))
        if feeds is not None:
            recipes = tuple(r for r in recipes if r.feed in feeds)
    if source.source_id in AVIATION_IDS:
        from .aviation_sources import select_recipes
        recipes = select_recipes(source.source_id, recipes, binding)
    if source.source_id == "fcc_space_filings":
        from .space_sources import endpoint_recipes
        recipes = endpoint_recipes(source, binding)
    counts = Counter(r.feed for r in recipes)
    return {
        "FEED:" + sha256_text(r.feed if counts[r.feed] == 1 else r.feed + "|" + r.url)[:24]: r
        for r in recipes
    }


def cache_evidence(capture, recipe, *, now=None):
    """Check observed response age, not article age or the declared cache lifetime."""
    headers = {k.lower(): v for k, v in capture.headers.items()}
    now = now or datetime.now(UTC)
    age = max(0.0, float(headers.get("age", 0)))
    if headers.get("date"):
        try:
            date = parsedate_to_datetime(headers["date"])
            if date.tzinfo is not None:
                age = max(age, (now - date).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    limit = recipe.max_age_seconds or DEFAULT_MAX_CACHE_AGE_SECONDS
    warnings=[]
    if age > limit:
        warnings.append("public_listing_stale_cache_age:" + str(round(age, 3)))
    if re.search(r"(?:^|,)\s*11[01]\s", headers.get("warning", "")):
        warnings.append("public_listing_stale_cache_warning")
    for key in ("x-proxy-cache", "x-cache", "cf-cache-status"):
        if re.search(r"\b(?:STALE|UPDATING)\b", headers.get(key, ""), re.I):
            warnings.append("public_listing_stale_cache_status:" + key + "=" + headers[key])
    diagnostic_only=getattr(recipe,'cache_diagnostic_only',False)
    if warnings and not diagnostic_only:
        raise ValueError(warnings[0])
    return {
        "observed_age_seconds": round(age, 3),
        "age_basis": (
            "age_and_date"
            if headers.get("age") and headers.get("date")
            else "age"
            if headers.get("age")
            else "date_only"
            if headers.get("date")
            else "unknown"
        ),
        "max_age_seconds": limit,
        **({'diagnostic_only':True,'diagnostic_warnings':warnings} if diagnostic_only else {}),
        "headers": {
            k: headers[k]
            for k in (
                "age",
                "date",
                "cache-control",
                "cdn-cache-control",
                "last-modified",
                "etag",
                "x-cache",
                "x-cache-hits",
                "cf-cache-status",
                "x-drupal-cache",
                "x-drupal-dynamic-cache",
                "x-proxy-cache",
                "warning",
            )
            if k in headers
        },
    }


def text(node):
    return " ".join(node.text_content().split()) if node is not None else ""


def parse_listing(recipe, spec, raw, now):
    if recipe.parser.startswith("index_"):
        from .index_changes import parse_listing as parse_index
        return parse_index(recipe, raw, now)
    if recipe.parser.startswith("md_"):
        from .mobility_datacenter_parsers import parse_listing as parse_md
        return parse_md(recipe, spec, raw, now)
    if recipe.parser.startswith("nh_"):
        from .nuclear_health_parsers import parse_listing as parse_nh
        return parse_nh(recipe, spec, raw, now)
    if recipe.parser.startswith("fly_"):
        from .fly_parsers import parse_listing as parse_fly
        return parse_fly(recipe, raw, now)
    if recipe.parser.startswith("hims_"):
        from .hims_parsers import parse_listing as parse_hims
        return parse_hims(recipe,spec,raw,now)
    if recipe.parser.startswith("space_"):
        from .space_parsers import parse_listing as parse_space
        return parse_space(recipe, spec, raw, now)
    if recipe.parser.startswith("aviation_"):
        from .aviation_parsers import parse_listing as parse_aviation
        return parse_aviation(recipe, raw, now)
    if recipe.parser.startswith("quantum_"):
        from .quantum_parsers import parse_listing as parse_quantum
        return parse_quantum(recipe, spec, raw, now)
    if recipe.parser.startswith('materials_'):
        from .materials_parsers import parse_listing as parse_materials
        return parse_materials(recipe,raw,now)
    if recipe.parser.startswith('securities_'):
        from .securities_parsers import parse_listing as parse_securities
        return parse_securities(recipe, raw, now)
    if recipe.parser == "rss":
        from .technology_sources import parse_listing as parse_rss

        messages = parse_rss(replace(spec, parser="rss"), raw, recipe.feed, now)
        for message in messages:
            message.metadata.update(discovery_method="http_listing", listing_url=recipe.url)
        return messages
    if recipe.parser.startswith('bio_'):
        from .biopharma_parsers import parse_listing as parse_biopharma
        return parse_biopharma(recipe, raw, now)
    if recipe.parser.startswith('fintech_'):
        from .fintech_parsers import parse_listing as parse_fintech
        return parse_fintech(recipe, raw, now)
    if recipe.parser.startswith("race_"):
        from .rss_http_race import parse_listing as parse_race

        return parse_race(recipe, spec, raw, now)
    doc = (
        None
        if recipe.parser
        in {"frontier_api", "wordpress", "hugging", "crn", "wp_rest", "technews_embed"}
        else html.fromstring(raw)
    )
    rows = []
    updates = {}
    if recipe.parser == "frontier_api":
        spec = replace(spec, domain="datacenterfrontier.com")
        for item in json.loads(raw)["data"]["getContentStream"]["edges"]:
            row = item["node"]
            path = (row.get("siteContext") or {}).get("path", "")
            if re.search(r"/(?:article|news|podcast|video|whitepaper)/\d+/", path):
                rows.append(
                    (
                        "https://www.datacenterfrontier.com" + path,
                        row["name"],
                        datetime.fromtimestamp(row["published"] / 1000, UTC).isoformat(),
                        row.get("teaser"),
                    )
                )
    elif recipe.parser == "wordpress":
        spec = replace(spec, domain="quantumzeitgeist.com")
        for row in json.loads(raw)["posts"]:
            rows.append((row["URL"], row["title"], row["date"], row.get("excerpt")))
            updates[row["URL"]] = row.get("modified")
    elif recipe.parser == "hugging":
        nodes = json.loads(raw)["nodes"]
        values = nodes[2]["data"]

        def at(index):
            return values[index] if index >= 0 else None

        root = values[0]
        recent = at(root["recentStoryDays"])
        data = at(recent["data"])
        for day_index in at(data["dayGroups"]):
            day = at(day_index)
            for index in at(day["stories"]):
                row = at(index)
                path = "/" + at(row["primaryRoutingTopic"]) + "/" + at(row["slug"])
                date = datetime.fromtimestamp(at(row["publishedAt"]) / 1000, UTC).isoformat()
                rows.append((path, at(row["title"]), date, None))
    elif recipe.parser == "crn":
        value = json.loads(raw)
        for row in value["data"]:
            if row.get("template") == "article" and row.get("path", "").startswith("/news/"):
                date = datetime.fromtimestamp(float(row["publisheddate"]), UTC).isoformat()
                rows.append((row["path"], row["title"], date, row.get("description")))
                updates[urljoin(recipe.url, row["path"])] = row.get("lastModified")
    elif recipe.parser.startswith("dod_"):
        kind = "400" if recipe.parser == "dod_contracts" else "9"
        for node in doc.xpath(
            "//*[@article-title][@article-url-or-link-absolute][@publish-date-jss]"
        ):
            if node.get("content-type-val") != kind:
                continue
            date = (
                datetime.fromisoformat(node.get("publish-date-jss"))
                .replace(tzinfo=ZoneInfo("America/New_York"))
                .isoformat()
            )
            rows.append(
                (
                    node.get("article-url-or-link-absolute"),
                    node.get("article-title"),
                    date,
                    node.get("article-summary"),
                )
            )
    elif recipe.parser == "nsf":
        for node in doc.xpath(
            '//*[contains(concat(" ",normalize-space(@class)," ")," latest-news-teaser__content ")]'
        ):
            links, dates = node.xpath(".//h3/a[@href]"), node.xpath(".//time/@datetime")
            if links and dates:
                summaries = node.xpath('.//*[contains(@class,"latest-news-teaser__text")]')
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        dates[0],
                        text(summaries[0]) if summaries else None,
                    )
                )
        # The featured story is excluded from the latest-news grid by the site.
        for node in doc.xpath(
            '//*[contains(concat(" ",normalize-space(@class)," ")," featured-news-teaser__text ")]'
        ):
            links = node.xpath(".//h2/a[@href]")
            dates = node.xpath('.//*[contains(@class,"featured-news-teaser__date")]')
            if links and dates:
                from dateutil.parser import parse

                summaries = node.xpath('.//*[contains(@class,"featured-news-teaser__description")]')
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        parse(text(dates[0])).date().isoformat(),
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "army":
        from dateutil.parser import parse

        for node in doc.xpath(
            '//div[contains(concat(" ",normalize-space(@class)," ")," news-item ")]'
        ):
            links, dates = (
                node.xpath('.//p[@class="title"]/a[contains(@href,"/article/")]'),
                node.xpath('.//p[@class="date"]'),
            )
            if links and dates:
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        parse(text(dates[0])).date().isoformat(),
                        None,
                    )
                )
    elif recipe.parser == "wnn":
        from dateutil.parser import parse

        for link in doc.xpath(
            '//a[contains(@class,"news_box_link")][starts-with(@href,"/articles/")]'
        ):
            titles = link.xpath('.//*[contains(@class,"news_list_title")]')
            if not titles:
                continue
            container = link
            for _ in range(4):
                dates = container.xpath('.//*[contains(@class,"news_list_predate")]')
                if dates:
                    break
                container = container.getparent()
            date = (
                parse(text(dates[0]).split("·")[-1].strip(), fuzzy=True).date().isoformat()
                if dates
                else None
            )
            rows.append((link.get("href"), text(titles[0]), date, None))
    elif recipe.parser == "canary":
        for node in doc.xpath("//article[.//time[@datetime]]"):
            links = node.xpath('.//a[contains(@href,"/articles/")][.//h3]')
            dates = node.xpath(".//time/@datetime")
            if links and dates:
                # Cards stamp every article at noon; only the calendar day is real.
                rows.append((links[0].get("href"), text(links[0]), dates[0][:10], None))
    elif recipe.parser == "technews_embed":
        # WP 4.7 ignores _fields. embed omits full bodies and exposes local date,
        # not date_gmt; the publisher's explicit timezone is Asia/Taipei.
        for row in json.loads(raw):
            date = datetime.fromisoformat(row["date"]).replace(tzinfo=ZoneInfo("Asia/Taipei"))
            rows.append((row["link"], row["title"]["rendered"], date.isoformat(), None))
    elif recipe.parser == "technews":
        for node in doc.xpath('//article[starts-with(@id,"post-")]'):
            links = node.xpath('.//h1[@class="entry-title"]/a[@href]')
            match = re.search(r"(\d{4}) 年 (\d{2}) 月 (\d{2}) 日 (\d{1,2}:\d{2})", text(node))
            if links and match:
                hour, minute = match[4].split(":")
                date = (
                    datetime.fromisoformat(
                        f"{match[1]}-{match[2]}-{match[3]}T{int(hour):02d}:{minute}"
                    )
                    .replace(tzinfo=ZoneInfo("Asia/Taipei"))
                    .isoformat()
                )
                rows.append((links[0].get("href"), text(links[0]), date, None))
    elif recipe.parser == "utility":
        for link in doc.xpath("//h1//a[@href] | //h2//a[@href] | //h3//a[@href]"):
            if re.search(r"/news/[^/?]+/\d+/$", link.get("href", "")):
                rows.append((link.get("href"), text(link), None, None))
    elif recipe.parser == "etnews":
        for node in doc.xpath(
            '//ul[contains(concat(" ",normalize-space(@class)," ")," news_list ")]/li'
        ):
            links = node.xpath(".//strong/a[@href]")
            dates = node.xpath('.//span[@class="date"]')
            if links and dates:
                date = (
                    datetime.fromisoformat(text(dates[0]))
                    .replace(tzinfo=ZoneInfo("Asia/Seoul"))
                    .isoformat()
                )
                summaries = node.xpath('.//p[@class="summary"]')
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        date,
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "qcr":
        for node in doc.xpath("//li[@data-post-id]"):
            links, dates = (
                node.xpath('.//h2[@class="row__title"]/a'),
                node.xpath(".//time/@datetime"),
            )
            summaries = node.xpath('.//p[@class="row__brief"]')
            if links and dates:
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        dates[0],
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "aviation":
        expected = AVIATION_TOPICS[urlsplit(recipe.url).path.rsplit("/", 1)[-1]]
        headings = doc.xpath("//h1")
        if not headings or text(headings[0]) != expected:
            raise ValueError("aviation_wrong_topic_heading")
        for node in doc.xpath('//main//*[contains(concat(" ",@class," ")," views-row ")]'):
            content = node.xpath('.//*[contains(concat(" ",@class," ")," teaser__content ")]')
            if not content:
                continue
            links = content[0].xpath("./div[1]/a[@href]")
            dates = content[0].xpath(".//time/@datetime")
            summaries = content[0].xpath('.//*[contains(@class,"teaser__description")]')
            if links and dates:
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        dates[0],
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "toms_news":
        for node in doc.xpath('//*[contains(concat(" ",@class," ")," listingResult ")]'):
            links = node.xpath('./a[contains(concat(" ",@class," ")," article-link ")]')
            dates = node.xpath(".//time/@datetime")
            titles = node.xpath('.//*[contains(concat(" ",@class," ")," article-name ")]')
            summaries = node.xpath('.//*[contains(concat(" ",@class," ")," synopsis ")]')
            if links and dates and titles:
                rows.append(
                    (
                        links[0].get("href"),
                        text(titles[0]),
                        dates[0],
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "toms":
        year = doc.xpath('//select[@id="archiveYear"]/option[@selected]/@value')
        from dateutil.parser import parse

        if not year:
            raise ValueError("toms_archive_year_missing")
        for node in doc.xpath('//ul[@class="day-list"]'):
            date = node.getparent().xpath(
                'preceding-sibling::li[contains(@class,"date-heading")][1]'
            )
            if not date:
                continue
            date = parse(text(date[0]) + " " + year[0]).date().isoformat()
            for link in node.xpath('./li[@class="day-article"]/a[@href]'):
                rows.append((link.get("href"), text(link), date, None))
    elif recipe.parser == "dcd":
        for node in doc.xpath('//article[contains(concat(" ",@class," ")," card ")]'):
            links = node.xpath('.//a[@itemprop="name headline"][@href]')
            dates = node.xpath('.//time[@itemprop="datePublished"]/@datetime')
            summaries = node.xpath('.//*[@itemprop="description"]')
            if links and dates and "/en/news/" in links[0].get("href", ""):
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        dates[0],
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "thelec":
        titles = doc.xpath("//title")
        if titles and "반도체" not in text(titles[0]):
            raise ValueError("thelec_wrong_section")
        for node in doc.xpath('//li[@class="altlist-webzine-item"]'):
            links = node.xpath('.//h2/a[contains(@href,"articleView.html?idxno=")]')
            dates = node.xpath('.//div[@class="altlist-info-item"]')
            date = None
            for value in dates:
                # On Jan 1 The Elec renders previous-year rows as a date only.
                # Keep DATE precision and the original idxno identity.
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text(value)):
                    date = text(value)
                    continue
                match = re.fullmatch(r"(\d{2})-(\d{2}) (\d{2}:\d{2})", text(value))
                if match:
                    local = now.astimezone(ZoneInfo("Asia/Seoul"))
                    date = datetime.fromisoformat(
                        f"{local.year}-{match[1]}-{match[2]}T{match[3]}"
                    ).replace(tzinfo=local.tzinfo)
                    if (date - local).days > 7:
                        date = date.replace(year=date.year - 1)
                    date = date.isoformat()
            if links and date:
                summaries = node.xpath('.//p[@class="altlist-summary"]')
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        date,
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "scoop":
        for node in doc.xpath('//header[contains(@class,"post-item__meta")]'):
            links = node.xpath('.//a[@class="post-item__title-link"]')
            if links:
                match = re.search(r"/(\d{4}/\d{2}/\d{2})/", links[0].get("href", ""))
                summaries = node.xpath('.//div[@class="post-item__excerpt"]')
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        match[1].replace("/", "-") if match else None,
                        text(summaries[0]) if summaries else None,
                    )
                )
    elif recipe.parser == "wp_rest":
        for row in json.loads(raw):
            updates[row["link"]] = row.get("modified_gmt")
            rows.append(
                (
                    row["link"],
                    row["title"]["rendered"],
                    row["date_gmt"] + "Z",
                    row.get("excerpt", {}).get("rendered"),
                )
            )
    elif recipe.parser == "workday":
        from dateutil.parser import parse

        for node in doc.xpath('//div[@class="wd_item_wrapper"]'):
            links, dates = (
                node.xpath('.//div[@class="wd_title"]/a'),
                node.xpath('.//div[@class="wd_date"]'),
            )
            summaries = node.xpath('.//div[@class="wd_summary"]')
            if links and dates:
                rows.append(
                    (
                        links[0].get("href"),
                        text(links[0]),
                        parse(text(dates[0])).date().isoformat(),
                        text(summaries[0]) if summaries else None,
                    )
                )
    else:
        raise ValueError("unknown_public_listing_parser:" + recipe.parser)
    messages = {}
    for url, title, date, summary in rows:
        if not title or len(title.strip()) < 5:
            continue
        message = article(
            spec,
            urljoin(recipe.url, url),
            title,
            date,
            now,
            summary=summary,
            payload={"listing_url": recipe.url},
        )
        if message:
            if recipe.parser == "thelec":
                # Article identity is the query ID, not the common articleView.html path.
                message.url = urljoin(recipe.url, url)
                message.external_id = message.source_item_key = message.url
            message.metadata.update(discovery_method="http_listing", listing_url=recipe.url)
            if updates.get(message.url):
                message.raw_payload["updated_at"] = updates[message.url]
                message.metadata["identity_evidence"]["updated_at"] = updates[message.url]
            messages[message.url] = message
    if not messages:
        raise ValueError("public_listing_empty_or_changed:" + recipe.parser)
    return list(messages.values())


class ListingAdapter:
    """Wrap only discovery; use the original adapter for RSS fallback and untouched sources."""

    def __init__(self, delegate, http):
        self.delegate, self.http = delegate, http

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    async def _fetch(self, url, spec, **kwargs):
        # A dropped pooled connection can recover immediately on the same route.
        # Both attempts share one deadline; HTTP refusals never retry or rotate.
        async with network_timeout(PRIMARY_TIMEOUT_SECONDS):
            for attempt in range(2):
                try:
                    return await self.http.fetch(url, spec, **kwargs)
                except Exception as exc:
                    if attempt or not (
                        isinstance(exc, (TimeoutError, OSError))
                        or getattr(exc, "code", None) in {7, 28, 35, 52, 56}
                    ):
                        raise
                    await asyncio.sleep(0.2)

    async def poll(self, context):
        if context.source.source_id == 'aes_abstract_search':
            from .biopharma_http import poll_aes
            return await poll_aes(self, context)
        from .fintech_sources import SOURCES as fintech_sources
        from .biopharma_sources import SOURCES as biopharma_sources
        from .securities_sources import SOURCES as securities_sources
        if not enabled(context.source) or (context.window_cutoff is not None
                and context.source.source_id not in (fintech_sources.keys() | biopharma_sources.keys() | securities_sources.keys() | MATERIALS_IDS | QUANTUM_IDS | AVIATION_IDS | SPACE_IDS | HIMS_IDS | FLY_IDS | NH_IDS | MD_IDS | INDEX_IDS)):
            return await self.delegate.poll(context)
        return await self._poll(context, shared=False)

    async def poll_shared(self, context):
        from .fintech_sources import SOURCES as fintech_sources
        from .biopharma_sources import SOURCES as biopharma_sources
        from .securities_sources import SOURCES as securities_sources
        if not enabled(context.source) or (context.window_cutoff is not None
                and context.source.source_id not in (fintech_sources.keys() | biopharma_sources.keys() | securities_sources.keys() | MATERIALS_IDS | QUANTUM_IDS | AVIATION_IDS | SPACE_IDS | HIMS_IDS | FLY_IDS | NH_IDS | MD_IDS | INDEX_IDS)):
            return await self.delegate.poll_shared(context)
        return await self._poll(context, shared=True)

    async def _poll(self, context, *, shared):
        from .rss_http_race import enabled as race_enabled, poll as race_poll

        if race_enabled(context.source):
            return await race_poll(self, context, shared=shared)
        recipes = endpoint_units(context.source, getattr(context, "binding", None))
        selected = recipes.get(context.acquisition_unit)
        if selected is None:
            historical_sweep = (context.acquisition_unit == "TAIL:SWEEP" and context.window_cutoff is not None
                                and context.source.source_id in (AVIATION_IDS | SPACE_IDS | HIMS_IDS | FLY_IDS | NH_IDS | MD_IDS | INDEX_IDS))
            if context.acquisition_unit not in {"ALL", "HEAD", "SHARED"} and not historical_sweep:
                raise ValueError("unknown_public_listing_unit")
            selected = list(recipes.values())
        else:
            selected = [selected]
        # Normal scheduling uses one internal unit per entry; direct canaries can exercise all.
        results = await asyncio.gather(*(self._one(context, r, shared=shared) for r in selected))
        return PollResult(
            messages=list({m.url: m for r in results for m in r.messages}.values()),
            failures=[f for r in results for f in r.failures],
            site_access_retry_not_before=max((r.site_access_retry_not_before for r in results
                if r.site_access_retry_not_before), default=None),
            next_checkpoint={
                "listings": {
                    k: v for r in results for k, v in r.next_checkpoint.get("listings", {}).items()
                }
            },
            recovery_delta={
                "listings": {
                    k: v for r in results for k, v in r.next_checkpoint.get("listings", {}).items()
                }
            },
            window_done=all(r.window_done for r in results),
            window_coverage="PARTIAL" if any(r.failures or r.window_coverage == 'PARTIAL'
                                             for r in results) else "UNKNOWN",
            acquisition_metadata={
                "discovery_method": "rss_fallback"
                if any(r.acquisition_metadata.get('method') in {'rss_fallback', 'rss_fallback_failed'} for r in results)
                else "http_listing",
                "endpoints": [r.acquisition_metadata for r in results],
                "validated_request_ids": [
                    i
                    for r in results
                    for i in r.acquisition_metadata.get("validated_request_ids", [])
                ],
            },
        )

    async def _one(self, context, recipe, *, shared, fallback=True):
        if recipe.parser not in {'wordpress', 'technews_embed'}:
            return await self._primary(context, recipe, shared=shared, fallback=fallback)
        # These two recipes need a second page for full discovery coverage. A
        # slow supplement must not discard a separately validated current head.
        started = time.monotonic()
        head = await self._primary(context, recipe, shared=shared, fallback=fallback)
        if head.failures:
            return head
        primary = head.next_checkpoint['listings'][recipe.url]
        primary['supplement_pending'] = True
        primary['supplement_error'] = None
        callback = getattr(context, 'on_page', None)
        if callback is not None:
            await callback(head.messages, checkpoint=head.next_checkpoint,
                           validated_request_ids=head.acquisition_metadata['validated_request_ids'])
        secondary_recipe = replace(recipe, url=recipe.url + '&offset=100') if recipe.parser == 'wordpress' else replace(
            recipe, url=recipe.feed.removesuffix('feed/'), parser='technews', fresh_query=True)
        tail_context = copy.copy(context)
        tail_context.checkpoint = {'listings': {
            **context.checkpoint.get('listings', {}), **head.next_checkpoint['listings']}}
        if recipe.parser == 'wordpress':
            previous_tail = tail_context.checkpoint['listings'].get(secondary_recipe.url, {})
            tail_context.checkpoint['listings'][secondary_recipe.url] = {
                **previous_tail, 'seen': {**previous_tail.get('seen', {}), **primary['seen']}}
        try:
            # Supplement admission is expendable; preserve time to return the
            # already-committed head before the collector's 45s total deadline.
            async with asyncio.timeout(min(PRIMARY_TIMEOUT_SECONDS, max(.001, 40 - (time.monotonic() - started)))):
                tail = await self._primary(tail_context, secondary_recipe, shared=shared,
                                           fallback=False)
        except TimeoutError:
            primary['supplement_error'] = 'supplement_admission_or_request_timeout'
            return head.model_copy(update={'window_done': False, 'window_coverage': 'PARTIAL',
                'acquisition_metadata': {**head.acquisition_metadata, 'supplement': {
                    'pending': True, 'error': primary['supplement_error']}}})
        metadata = dict(head.acquisition_metadata)
        if tail.failures:
            primary['supplement_error'] = tail.failures[0].error_message[:240]
            metadata['supplement'] = {'pending': True, 'error': primary['supplement_error']}
            # Head capability is healthy, but full coverage explicitly is not.
            return head.model_copy(update={'window_done': False, 'window_coverage': 'PARTIAL',
                                           'acquisition_metadata': metadata})
        primary['supplement_pending'] = False
        merged = {m.url: m for m in [*tail.messages, *head.messages]}
        metadata['supplement'] = {'pending': False}
        metadata['cache'] = [*metadata.get('cache', []), *tail.acquisition_metadata.get('cache', [])]
        metadata['validated_request_ids'] = [
            *metadata['validated_request_ids'], *tail.acquisition_metadata['validated_request_ids']]
        return head.model_copy(update={
            'messages': list(merged.values()),
            'next_checkpoint': {'listings': {**head.next_checkpoint['listings'],
                                            **tail.next_checkpoint['listings']}},
            'window_done': True, 'acquisition_metadata': metadata,
        })

    async def _primary(self, context, recipe, *, shared, fallback=True):
        source = context.source
        host = urlsplit(recipe.url).hostname.removeprefix("www.")
        spec = TechnologySource(
            source.source_id,
            source.display_name,
            host,
            (recipe.url,),
            (),
            language=source.content_language or "en",
            route=recipe.route,
            transport=recipe.transport,
        )
        previous = context.checkpoint.get("listings", {}).get(recipe.url, {})
        from .poll_trace import REQUESTS, validate_listing

        events = REQUESTS.get()
        offset = len(events) if events is not None else 0
        try:
            # Reconnaissance already proved these candidates omit required sections.
            # Keep RSS alive with an explicit failed status; do not refetch a known
            # incomplete shell every minute while its replacement awaits review.
            if recipe.coverage_review:
                raise ValueError("public_listing_coverage_review:" + recipe.coverage_review)
            headers = {"Cache-Control": "no-cache"}
            captures = []
            if (
                previous.get("baseline")
                and recipe.parser not in {"wordpress", "technews_embed", "bio_fierce", "nh_fierce", "hims_fierce"}
                and recipe.method == "GET"
                and not getattr(context, "force_refresh", False)
            ):
                headers.update(
                    {
                        k: previous[v]
                        for k, v in [("If-None-Match", "etag"), ("If-Modified-Since", "modified")]
                        if previous.get(v)
                    }
                )
            # Fierce joins ten independently timed node requests. A timer owned
            # by this parent cannot pause for child-task admission waits; each
            # physical request retains its 8/15s limit and the collector its 45s
            # total deadline. Do not charge queued children as network failure.
            deadline = nullcontext() if recipe.parser in {'bio_fierce','nh_fierce','hims_fierce'} else network_timeout(
                20 if recipe.parser == 'space_fcc_edocs' else PRIMARY_TIMEOUT_SECONDS)
            from .publisher_http import publisher_operation_capacity
            capacity = publisher_operation_capacity() if recipe.parser in {'bio_fierce','nh_fierce','hims_fierce'} else nullcontext()
            async with source_http_scope(context.request_permit), capacity, deadline:
                url = recipe.url
                if recipe.fresh_query:
                    url += (
                        ("&" if "?" in url else "?")
                        + "_dox_poll="
                        + str(fresh_query_bucket(context))
                    )
                if recipe.parser.startswith("nh_"):
                    from .nuclear_health_http import fetch_listing
                    capture = await fetch_listing(self, replace(recipe, url=url), spec, headers, context)
                    captures.append(capture)
                    captures.extend(getattr(capture,"listing_captures",[]))
                elif recipe.parser.startswith("fly_"):
                    from .fly_http import fetch_listing
                    capture = await fetch_listing(self, replace(recipe, url=url), spec, headers, context)
                    captures.append(capture)
                    captures.extend(getattr(capture,"listing_captures",[]))
                elif recipe.parser == "hims_fierce":
                    from .hims_http import fetch_fierce
                    capture=await fetch_fierce(self,recipe,spec,headers,context)
                    captures.extend(getattr(capture,"listing_captures",[capture]))
                elif recipe.parser.startswith('space_'):
                    from .space_http import fetch_listing
                    capture = await fetch_listing(self,recipe,spec,headers,context)
                    captures.extend(getattr(capture,"listing_captures",[capture]))
                elif recipe.parser.startswith('aviation_'):
                    from .aviation_http import fetch_listing
                    capture = await fetch_listing(self,recipe,spec,headers,context)
                    captures.append(capture)
                elif recipe.parser.startswith('materials_'):
                    from .materials_http import fetch_listing
                    capture = await fetch_listing(self,recipe,spec,headers,context)
                    captures.append(capture)
                elif recipe.parser.startswith('securities_'):
                    from .securities_http import fetch_listing
                    capture = await fetch_listing(self, recipe, spec, headers, context)
                    captures.append(capture)
                elif recipe.parser.startswith('bio_'):
                    from .biopharma_http import fetch_listing
                    capture = await fetch_listing(self, replace(recipe, url=url), spec, headers, context)
                    captures.append(capture)
                    captures.extend(getattr(capture,'listing_captures',[]))
                elif recipe.parser == 'fintech_occ':
                    from .fintech_sources import OCC_TYPES
                    capture = await self._fetch(url, spec, headers=headers, method='POST', json_body={
                        'sId':101516, 'SearchTerm':'', 'Topics':[], 'NewsTypes':list(OCC_TYPES),
                        'EarliestPublishDateTime':None, 'LatestPublishDateTime':None,
                        'SortByDate':None, 'StartFrom':0, 'Row':40,
                    })
                    captures.append(capture)
                elif recipe.parser == "frontier_api":
                    headers["x-tenant-key"] = "ebm_datacenterfrontier"
                    capture = await self._fetch(
                        url,
                        spec,
                        headers=headers,
                        method="POST",
                        json_body={
                            "query": (
                                "{getContentStream(input:{pagination:{limit:60},"
                                "sort:{field:published,order:desc}}){edges{node{"
                                "id type name published teaser siteContext{path}}}}}"
                            )
                        },
                    )
                    captures.append(capture)
                else:
                    if recipe.method == "POST":
                        headers["X-Requested-With"] = "XMLHttpRequest"
                    capture = await self._fetch(
                        url,
                        spec,
                        headers=headers,
                        method=recipe.method,
                        **(
                            {"form_body": {"sc_section_code": "S1N2", "view_type": "sm"}}
                            if recipe.parser == "thelec"
                            else {}
                        ),
                    )
                    captures.append(capture)
            if capture.status == 429:
                from datetime import timedelta
                from .schema import utc_now
                from doxagent.content_enrichment.transport import retry_after
                delay = max(60, retry_after(capture.headers.get('retry-after')) or 0)
                # RSS on the same publisher is not an immediate rate-limit escape.
                return PollResult(window_done=False,
                    site_access_retry_not_before=utc_now() + timedelta(seconds=delay),
                    failures=[AcquisitionFailure(source_id=source.source_id,
                        binding_id=getattr(getattr(context, 'binding', None), 'binding_id', 'shared:'+source.source_id),
                        ticker=getattr(context, 'ticker', '*'), error_code='HTTP_RATE_LIMIT',
                        error_message='Public listing HTTP 429', raw_hash=sha256_text(recipe.url),
                        original_payload={'listing_url':recipe.url,'http_status':429,'retry_after_seconds':delay})],
                    acquisition_metadata={'http_status':429,'retry_after_seconds':delay})
            caches = [{"url": c.url,"request_method":getattr(c,"request_method",recipe.method), **cache_evidence(c, recipe)} for c in captures]
            for event in (events or [])[offset:]:
                method = getattr(capture,"request_method", "POST" if recipe.parser == "frontier_api" else recipe.method)
                evidence = next(
                    (
                        c
                        for c in caches
                        if sha256_text(c.get("request_method",method) + ":" + c["url"]) == event.get("request_key")
                    ),
                    None,
                )
                if evidence is not None:
                    event["listing_cache"] = evidence
            if capture.status == 304 and previous.get("baseline"):
                messages = []
            elif capture.status == 200 or (recipe.parser == "space_fcc_icfs" and capture.status == 201):
                messages = await asyncio.to_thread(
                    parse_listing, recipe, spec, capture.text, context.requested_at
                )
            else:
                raise ValueError("public_listing_http_" + str(capture.status))
            seen = dict(previous.get("seen", {}))
            changed = []
            from .schema import canonical_json

            for message in messages:
                signature = sha256_text(
                    canonical_json(
                        [
                            message.title,
                            message.summary,
                            message.published_at.isoformat()
                            if message.publication_time_basis not in {"UNKNOWN_FIRST_SEEN", "RELATIVE"}
                            else None,
                            message.raw_payload.get("updated_at"),
                        ]
                        + ([message.raw_payload.get("content_hash")]
                           if source.source_id in {'cftc_trading_rules','fcc_space_filings'} else [])
                    )
                )
                if seen.get(message.url) != signature or getattr(context, "force_refresh", False):
                    changed.append(message)
                seen[message.url] = signature
            capture_keys = {getattr(c, "listing_request_key", None) or sha256_text(
                getattr(c,"request_method", "POST" if recipe.parser == "frontier_api" else recipe.method)
                + ":" + c.url) for c in captures}
            parsed_ids = [
                e["physical_request_id"]
                for e in (events or [])[offset:]
                if e.get("role", "listing") == "listing"
                and e.get("request_key") in capture_keys
                and e.get("response_received_at")
                and (e.get("status_code") in {200, 304}
                     or recipe.parser == "space_fcc_icfs" and e.get("status_code") == 201)
                and not e.get("error_type")
            ]
            proven = validate_listing(events or [], parsed_ids, since=offset)
            status_baseline = recipe.parser == "space_fcc_icfs" and not previous.get("baseline")
            if status_baseline:
                changed = []  # Existing license states are a baseline, not newly published news.
            return PollResult(
                messages=changed,
                window_done=True,
                next_checkpoint={
                    "listings": {
                        recipe.url: {
                            "baseline": True,
                            "etag": capture.headers.get("etag"),
                            "modified": capture.headers.get("last-modified"),
                            "seen": dict(list(seen.items())[-1024:]),
                        }
                    }
                },
                acquisition_metadata={
                    "listing_url": recipe.url,
                    "method": "http_listing",
                    "status": capture.status,
                    "items": len(messages),
                    **({"status_baseline_only": True} if status_baseline else {}),
                    **({"listing_total":capture.listing_total} if hasattr(capture,'listing_total') else {}),
                    "cache": caches,
                    "validated_request_ids": [e["physical_request_id"] for e in proven],
                },
            )
        except Exception as exc:
            from .collection_override import CollectionStopped

            if isinstance(exc, CollectionStopped):
                raise
            # Fallback may yield usable news, but must never renew crawler health/freshness.
            failure = AcquisitionFailure(
                source_id=source.source_id,
                binding_id=getattr(
                    getattr(context, "binding", None), "binding_id", "shared:" + source.source_id
                ),
                ticker=getattr(context, "ticker", "*"),
                error_code="HTTP_LISTING_FAILED_RSS_FALLBACK",
                error_message=type(exc).__name__ + ":" + str(exc)[:240],
                raw_hash=sha256_text(recipe.url),
                original_payload={"listing_url": recipe.url, "rss_url": recipe.feed},
            )
            if not fallback or not recipe.rss_fallback:
                failure.error_code = "HTTP_RACE_LANE_FAILED" if not fallback else 'HTTP_LISTING_FAILED'
                return PollResult(failures=[failure], window_done=False)
            fallback = copy.copy(context)
            fallback.acquisition_unit = "FEED:" + sha256_text(recipe.feed)[:24]
            fallback.checkpoint = {}
            try:
                from .poll_trace import REQUEST_ROLE

                fallback_offset = len(events) if events is not None else 0
                role_token = REQUEST_ROLE.set("rss_fallback")
                try:
                    result = await (
                        self.delegate.poll_shared(fallback)
                        if shared
                        else self.delegate.poll(fallback)
                    )
                finally:
                    REQUEST_ROLE.reset(role_token)
                fallback_ids = [e['physical_request_id'] for e in (events or [])[fallback_offset:]
                                if e.get('role') == 'rss_fallback']
                fallback_proofs = validate_listing(events or [], fallback_ids, since=fallback_offset,
                                                   role='rss_fallback') if not result.failures and not result.site_access_deferred else []
                for message in result.messages:
                    message.metadata.update(
                        discovery_method="rss_fallback", listing_error=failure.error_message
                    )
                return result.model_copy(
                    update={
                        "failures": [failure, *result.failures],
                        "next_checkpoint": {},
                        "recovery_delta": {},
                        "window_done": False,
                        "window_coverage": "PARTIAL",
                        "acquisition_metadata": {
                            "method": "rss_fallback",
                            "listing_url": recipe.url,
                            "error": failure.error_message,
                            "rss_available": bool(fallback_proofs),
                            "fallback_validated_request_ids": [e['physical_request_id'] for e in fallback_proofs],
                        },
                    }
                )
            except Exception as fallback_exc:
                failure.error_message += (
                    "; rss:" + type(fallback_exc).__name__ + ":" + str(fallback_exc)[:140]
                )
                return PollResult(
                    failures=[failure],
                    window_done=False,
                    acquisition_metadata={
                        "method": "rss_fallback_failed",
                        "listing_url": recipe.url,
                        "error": failure.error_message,
                    },
                )
