"""Publisher-scoped lists; unsorted cards are scanned in full, never stopped at a seen URL."""

import json
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from dateutil.parser import parse as dateparse
from lxml import html

from .mobility_datacenter_sources import SOURCES
from .technology_sources import article


def text(n):
    return " ".join(n.text_content().split())


def date_in(n):
    times = n.xpath(".//time/@datetime")
    if times and re.match(r"20\d{2}-\d{2}-\d{2}", times[0]):
        value = times[0]
        return value if value.endswith("Z") or re.search(r"[+-]\d\d:?\d\d$", value) else value[:10]
    match = re.search(r"\b[A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+20\d{2}\b", text(n))
    if match:
        return dateparse(match[0]).date().isoformat()
    dotted = re.search(r"\b(20\d{2})\.(\d{2})\.(\d{2})\b", text(n))
    return "-".join(dotted.groups()) if dotted else None


def parse_listing(recipe, spec, raw, now):
    spec = SOURCES[spec.source_id]
    rows = {}

    def add(url, title, stamp=None, **payload):
        url = urljoin(recipe.feed, url)
        m = article(spec, url, title, stamp, now, payload=payload)
        if m and title:
            m.metadata.update(provider="mobility_datacenter_public", listing_url=recipe.url)
            if payload.get("publisher_time_kind"):
                m.metadata["publisher_time_kind"] = payload["publisher_time_kind"]
            rows[m.url] = m

    p = recipe.parser
    if p == "md_fr":
        data = json.loads(raw)
        # Official midnight-to-opening response explicitly omits results.
        # Accept only the documented empty/unavailable state, not arbitrary JSON.
        if (data.get("count") == 0 and "results" not in data
                and isinstance(data.get("meta"), dict)
                and data["meta"].get("pil_unavailability_message")):
            return []
        if not isinstance(data.get("results"), list) or "count" not in data:
            raise ValueError("federal_register_public_inspection_contract_changed")
        # Exact agencies, NOT every child agency of DOT (e.g. FAA).
        for r in data["results"]:
            if not any(a["id"] in {181, 345, 492} for a in r["agencies"]):
                continue
            number = r["document_number"]
            if not re.fullmatch(r"20\d{2}-\d+", number):
                raise ValueError("federal_register_document_number_changed")
            add(
                r["html_url"],
                r["title"].strip(),
                r["filed_at"],
                document_number=number,
                raw_text_url=r.get("raw_text_url"),
                pdf_url=r.get("pdf_url"),
                scheduled_publication_date=r["publication_date"],
                updated_at=r.get("pdf_updated_at"),
                publisher_time_kind="public_inspection_filed",
            )
        return list(rows.values())  # A valid empty target-agency list is normal.
    elif p == "md_wp":
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("mobility_wordpress_contract_changed")
        category = 11320 if spec.source_id == "freightwaves_news" else 2401
        for r in data:
            if category not in r["categories"]:
                raise ValueError("mobility_wordpress_category_mismatch")
            add(
                r["link"],
                r["title"]["rendered"],
                r["date_gmt"] + "Z",
                publisher_article_id=str(r["id"]),
                updated_at=r.get("modified_gmt"),
            )
    elif p == "md_volvo":
        for r in json.loads(raw)["publications"]:
            if "/en-en/news-and-insights/" not in r["pageUrl"]:
                continue
            stamp = r.get("publicationDate")
            if stamp and "T00:00:00" in stamp:
                stamp = stamp[:10]
            add(r["pageUrl"], r["title"], stamp, updated_at=r.get("lastModified"))
    elif p == "md_q4":
        for r in json.loads(raw)["GetPressReleaseListResult"]:
            # Public Q4 lists expose a local clock without a zone. Preserve day
            # precision until the official article supplies an offset-bearing time.
            stamp = datetime.strptime(r["PressReleaseDate"], "%m/%d/%Y %H:%M:%S").date().isoformat()
            add(
                r["LinkToDetailPage"],
                r["Headline"],
                stamp,
                publisher_article_id=str(r["PressReleaseId"]),
                provider_version=str(r.get("RevisionNumber", "")),
            )
    elif p == "md_macquarie":
        data = json.loads(raw)
        for r in data["hits"]:
            fields = r["_source"]
            add(
                fields["target-url"],
                fields["title"],
                datetime.fromtimestamp(r["sort"][0] / 1000, UTC).isoformat(),
            )
    elif p == "md_wbrc":
        data = json.loads(raw)
        if (
            data.get("_website") != "wbrc"
            or data.get("_id") != "/news/investigate/data-center-projects"
        ):
            raise ValueError("wbrc_project_section_mismatch")
        for r in data["content_elements"]:
            if r.get("type") == "story":
                match = re.search(r"/(20\d{2})/(\d{2})/(\d{2})/", r["website_url"])
                add(
                    r["website_url"],
                    r["headlines"]["basic"],
                    r.get("first_publish_date")
                    or r.get("publish_date")
                    or ("-".join(match.groups()) if match else None),
                    publisher_article_id=r["_id"],
                    updated_at=r.get("last_updated_date"),
                )
    else:
        doc = html.fromstring(raw)
        if p == "md_aumovio":
            for card in doc.xpath("//*[@data-posted and @data-tag]"):
                links = card.xpath(".//a[@href][.//h3] | .//h3/ancestor::a[1]")
                if not links:
                    links = card.xpath(".//a[@href]")
                heads = card.xpath(".//h3")
                if links and heads:
                    link = links[0].get("href")
                    # The English page contains regional Romanian translations.
                    if not link.upper().endswith("-RO.HTML"):
                        add(link, text(heads[0]), card.get("data-posted"))
        elif p == "md_teamsters":
            for card in doc.xpath("//article"):
                if "campaigns-ab-316" not in card.get("class", "").split():
                    continue
                links = card.xpath(".//h2/a | .//h3/a")
                if links:
                    add(links[0].get("href"), text(links[0]), date_in(card))
        elif p in {"md_landline", "md_tx", "md_tt"}:
            for a in doc.xpath("//h2/a"):
                if p == "md_tt" and (
                    not a.get("href", "").startswith("/articles/")
                    or not a.getparent().getparent().xpath('.//a[@href="/autonomous"]')
                ):
                    continue
                card = a.getparent().getparent()
                add(a.get("href"), text(a), date_in(card))
        elif p == "md_ca":
            for item in doc.xpath('//ul[contains(@class,"wp-block-list")]/li'):
                links = item.xpath("./a[1]")
                if (
                    links
                    and "/portal/news-and-media/" in links[0].get("href", "")
                    and date_in(item)
                ):
                    add(links[0].get("href"), text(links[0]), date_in(item))
        elif p == "md_ferc":
            for card in doc.xpath(
                '//*[contains(concat(" ",@class," ")," content-feed__content ")]'
            ):
                links = card.xpath(".//h2/a")
                if links:
                    add(links[0].get("href"), text(links[0]), date_in(card))
        elif p == "md_babcock":
            for a in doc.xpath('//p[contains(concat(" ",@class," ")," h5 ")]/a'):
                if "/home/about/corporate/news/" in a.get("href", ""):
                    add(a.get("href"), text(a), date_in(a.getparent().getparent()))
        elif p == "md_bisnow":
            for card in doc.xpath("//article"):
                links = card.xpath(".//h2/parent::a | .//h3/parent::a")
                if links:
                    add(links[0].get("href"), text(links[0]), date_in(card))
        elif p == "md_dive":
            for a in doc.xpath(
                '//h3/a[starts-with(@href,"/news/")] | //h2/a[starts-with(@href,"/news/")]'
            ):
                card = a.getparent().getparent()
                # Front-page hero and feed sections overlap. One canonical URL.
                add(a.get("href"), text(a), date_in(card))
        else:
            raise ValueError("unknown_mobility_datacenter_parser:" + p)
    if not rows:
        raise ValueError("mobility_datacenter_listing_empty_or_changed:" + p)
    return sorted(rows.values(), key=lambda m: m.published_at, reverse=True)


def ir_rows(spec, raw):
    out = []
    if spec.endpoint_id == "aur.newsroom":
        for r in json.loads(raw)["hits"]:
            # Published CMS entries have revisions. Malformed search-index rows
            # must not become issuer news or abort the other valid articles.
            if r["sys"].get("revision") is None:
                continue
            if r["sys"]["contentType"]["sys"]["id"] != "newsPage":
                raise ValueError("aurora_newsroom_content_type_mismatch")
            f = r["fields"]
            external = f.get("externalUrl", {}).get("en-US")
            if external and urlsplit(external).hostname != "ir.aurora.tech":
                continue  # Outside media coverage is not a company press release.
            link = external or "https://aurora.tech/newsroom/" + f["slug"]["en-US"]
            stamp = f.get("publishedAt", {}).get("en-US") or r.get("publishedAt")
            if f.get("eventDateTime"):
                continue  # Event occurrence time is not article publication time.
            out.append(
                (
                    f["title"]["en-US"],
                    link,
                    stamp[:10] if stamp else None,
                    False,
                    "",
                    "",
                    {"guid": r["sys"]["id"], "provider_version": str(r["sys"]["revision"])},
                )
            )
    else:
        doc = html.fromstring(raw)
        for card in doc.xpath('//article[contains(concat(" ",@class," ")," media ")]'):
            links = card.xpath('.//*[contains(@class,"media-heading")]//a')
            dates = card.xpath(".//time/@datetime")
            if links and dates:
                date = datetime.fromisoformat(dates[0]).replace(tzinfo=ZoneInfo("America/New_York"))
                out.append(
                    (
                        text(links[0]),
                        links[0].get("href"),
                        date.isoformat()
                        if spec.owner_ticker == "APLD"
                        else date.date().isoformat(),
                        spec.owner_ticker == "APLD",
                        "",
                        "",
                        None,
                    )
                )
    if not out:
        raise ValueError("aur_apld_ir_listing_empty_or_changed")
    return out
