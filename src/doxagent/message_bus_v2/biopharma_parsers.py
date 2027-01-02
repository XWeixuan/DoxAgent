"""Official section contracts; meeting dates never masquerade as publication time."""

import copy
import json
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

from dateutil.parser import parse as parse_date
from lxml import html

from .biopharma_sources import SOURCES
from .technology_sources import article


def text(node):
    return " ".join(node.text_content().replace("\xad", "").split())


def day(value):
    return parse_date(value).date().isoformat()


def calendar_entry_current(row, now):
    """Exclude the historical calendar archive, preserving recent amendments.

    Event dates define scope only. They never become publication timestamps.
    A recent official modification retains even an already-ended meeting.
    """
    cutoff = now.astimezone(ZoneInfo("America/New_York")).date() - timedelta(days=1)
    end = row.get("field_end_date") or row.get("field_start_date") or ""
    meeting_day = (
        datetime.strptime(end[:10], "%m/%d/%Y").date()
        if re.match(r"\d{2}/\d{2}/\d{4}", end)
        else None
    )
    dates = html.fromstring("<div>" + (row.get("changed") or "") + "</div>").xpath(
        ".//time/@datetime"
    )
    changed_day = None
    if dates:
        try:
            changed = parse_date(dates[0])
            if changed.tzinfo:
                changed_day = changed.astimezone(ZoneInfo("America/New_York")).date()
        except (ValueError, OverflowError):
            pass
    if changed_day and changed_day >= cutoff:
        return True
    if meeting_day:
        return meeting_day >= cutoff
    return changed_day is None


def parse_listing(recipe, raw, now):
    if recipe.parser in {"bio_phar_euronext", "bio_fda_recalls"}:
        from .biopharma_sixth import parse_listing as parse_sixth
        return parse_sixth(recipe, SOURCES["euronext_pharming" if recipe.parser == "bio_phar_euronext" else "fda_release"], raw, now)
    if recipe.parser in {"bio_dart", "bio_bhvn_partners"}:
        from .biopharma_fifth import parse_listing as parse_fifth
        return parse_fifth(recipe, raw, now)
    spec = next(s for s in SOURCES.values() if recipe.feed in s.urls)
    if recipe.parser in {"bio_tdnet", "bio_ema_chmp"}:
        from .biopharma_disclosures import parse_tdnet, parse_ema
        return (parse_tdnet if recipe.parser == "bio_tdnet" else parse_ema)(recipe, raw, spec, now)
    doc = (
        None
        if recipe.parser in {"bio_fda_calendar", "bio_aes"} or raw.lstrip().startswith("{")
        else html.fromstring(raw)
    )
    rows = {}

    def add(link, title, date=None, summary=None, **payload):
        url = urljoin(recipe.url, link)
        # One external Akeso source deliberately includes its PR Newswire record.
        from dataclasses import replace

        actual = (
            replace(spec, domain="prnewswire.com")
            if "prnewswire.com" in urlsplit(url).hostname
            else spec
        )
        m = article(actual, url, title, date, now, summary=summary, payload=payload)
        if m:
            if spec.source_id == "ash_cullinan":
                pid = parse_qs(urlsplit(url).query).get("pid", [])
                if not pid or not pid[0].isdigit():
                    raise ValueError("ash_paper_id_missing")
                m.url = m.external_id = m.source_item_key = (
                    "https://onlineprogram.hematology.org/paper-details.aspx?pid=" + pid[0]
                )
                m.raw_url = m.url
            m.metadata.update(
                provider="biopharma_public",
                listing_url=recipe.url,
                discovery_method="http_listing",
                body_access_scope="public",
            )
            if payload.get("updated_at"):
                m.metadata["identity_evidence"]["updated_at"] = payload["updated_at"]
            rows[m.url] = m
        return m

    if recipe.parser in {"bio_fda_approvals", "bio_fda_biologics", "bio_fda_safety"}:
        tables = doc.xpath("//main//table")
        if not tables:
            raise ValueError("fda_table_missing")
        for tr in tables[0].xpath(".//tr[td]"):
            cells = tr.xpath("./td")
            links = tr.xpath(".//a[@href]")
            if not links:
                continue
            dates = [text(c).replace("-", "/") for c in cells
                     if re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}", text(c))]
            if not dates:
                continue
            for a in links:
                if len(text(a)) > 8:
                    add(a.get("href"), text(a), day(dates[0]), summary=text(tr))
    elif recipe.parser == "bio_fda_calendar":
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("fda_calendar_json_changed")
        # This JSON includes years of archived meetings, not just new notices.
        # Keep current meetings and recent amendments without inventing pubDate.
        data.sort(
            key=lambda r: (
                datetime.strptime(r["field_start_date"][:10], "%m/%d/%Y")
                if re.match(r"\d{2}/\d{2}/\d{4}", r.get("field_start_date", ""))
                else datetime.min
            ),
            reverse=True,
        )
        for row in data:
            if not calendar_entry_current(row, now):
                continue
            title = html.fromstring("<div>" + row["title"] + "</div>")
            links = title.xpath(".//a[@href]")
            if links:
                # field_start_date/end_date describe the meeting, not its announcement.
                summary = " | ".join(
                    str(row.get(k, ""))
                    for k in (
                        "field_start_date",
                        "field_end_date",
                        "field_contributing_office",
                        "field_center",
                    )
                )
                changed = html.fromstring("<div>" + row.get("changed", "") + "</div>").xpath(
                    ".//time/@datetime"
                )
                add(
                    links[0].get("href"),
                    text(links[0]),
                    summary=summary,
                    meeting_metadata=row,
                    updated_at=changed[0] if changed else None,
                )
        return list(rows.values())  # A valid index may contain only archived meetings.
    elif recipe.parser == "bio_endpoints":
        for card in doc.xpath('//*[contains(concat(" ",@class," ")," epn_item ")]'):
            links = card.xpath(".//h3/a[@href]")
            times = card.xpath('.//*[contains(@class,"epn_time")]')
            if not links:
                continue
            m = add(links[0].get("href"), links[0].get("title") or text(links[0]))
            if m and times:
                value = text(times[0])
                from .yahoo_sources import relative_publication

                estimate = relative_publication(value, now)
                if estimate:
                    m.published_at, evidence = estimate
                    m.publication_time_basis = "RELATIVE"
                    m.metadata.update(
                        publication_time_precision="relative",
                        time_origin=value,
                        listing_time_evidence=evidence,
                    )
    elif recipe.parser == "bio_fierce":
        if doc is None:
            data = json.loads(raw)["data"]
            for row in data:
                a = row["attributes"]
                path = a["path"]["alias"]
                if path.startswith("/biotech/") and not a.get("is_sponsored") and a.get("status"):
                    add(
                        path,
                        a["title"],
                        a["field_date_published"],
                        updated_at=a.get("changed"),
                        publisher_article_uuid=row["id"],
                    )
            if not rows:
                raise ValueError("fierce_scoped_api_empty")
            return list(rows.values())
        # The server DOM contains only the hero; ItemList carries the complete
        # scoped first page. The native content-well API is handled separately.
        from .fintech_extract import walk

        for script in doc.xpath('//script[@type="application/ld+json"]'):
            try:
                data = json.loads(script.text or "{}")
            except ValueError:
                continue
            for row in walk(data):
                if row.get("@type") == "Article" and "/biotech/" in row.get("url", ""):
                    add(
                        row["url"],
                        row.get("name") or row.get("headline"),
                        row.get("datePublished"),
                        row.get("description"),
                    )
        for a in doc.xpath(
            '//h2/a[starts-with(@href,"/biotech/")]|//h3/a[starts-with(@href,"/biotech/")]'
        ):
            card = next((p for p in a.iterancestors() if p.xpath(".//time[@datetime]")), None)
            dates = card.xpath(".//time/@datetime") if card is not None else []
            add(a.get("href"), text(a), dates[0] if dates else None)
    elif recipe.parser == "bio_stat":
        for card in doc.xpath('//article[contains(@class,"topic-block__preview")]'):
            links = card.xpath('.//a[contains(@class,"preview-title")][@href]')
            if links:
                url = links[0].get("href")
                match = re.search(r"/(\d{4}/\d{2}/\d{2})/", url)
                name = copy.deepcopy(links[0])
                for span in name.xpath('.//*[contains(@class,"sr-only")]'):
                    span.drop_tree()
                add(
                    url,
                    text(name),
                    match[1].replace("/", "-") if match else None,
                    publisher_subscription="plus" in card.get("class", "").split(),
                )
    elif recipe.parser == "bio_hkex":
        if not doc.xpath('//td[contains(@class,"stock-short-code")]'):
            if "No matches found" in doc.text_content():
                return []
            raise ValueError("hkex_filtered_result_missing")
        for tr in doc.xpath("//tbody/tr"):
            codes = tr.xpath('./td[contains(@class,"stock-short-code")]')
            headline = tr.xpath('.//div[@class="headline"]')
            if not codes or not re.search(r"\b09926\b", text(codes[0])):
                continue
            if not headline or not text(headline[0]).startswith("Announcements and Notices"):
                continue
            links = tr.xpath('.//div[@class="doc-link"]/a[@href]')
            dates = tr.xpath('./td[contains(@class,"release-time")]')
            if not links or not dates:
                raise ValueError("hkex_notice_fields_missing")
            value = re.search(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}", text(dates[0]))
            stamp = datetime.strptime(value[0], "%d/%m/%Y %H:%M").replace(
                tzinfo=ZoneInfo("Asia/Hong_Kong")
            )
            add(
                links[0].get("href"),
                text(links[0]),
                stamp.isoformat(),
                stock_code="09926",
                category="Announcements and Notices",
            )
    elif recipe.parser == "bio_akeso":
        if "prnewswire.com" in recipe.url:
            from types import SimpleNamespace
            from .newswire_listing import parse_listing as parse_wire

            for m in parse_wire(
                raw,
                SimpleNamespace(
                    source_id="prnewswire_massive", display_name=spec.name, entry_url=recipe.url
                ),
                now,
            ):
                m.metadata.update(provider="biopharma_public", body_access_scope="public")
                rows[m.url] = m
        else:
            for a in doc.xpath('//main//a[contains(@href,"/en/media/akeso-news/")]'):
                card = next(
                    (p for p in a.iterancestors() if re.search(r"\d{4}-\d{2}-\d{2}", text(p))), None
                )
                match = re.search(r"\d{4}-\d{2}-\d{2}", text(card)) if card is not None else None
                if text(a) and match:
                    add(a.get("href"), text(a), match[0])
    elif recipe.parser == "bio_taiho":
        for tr in doc.xpath("//main//tr[td]"):
            links = tr.xpath('.//td[contains(@class,"releasetitle")]/a')
            dates = re.search(r"\d{4}-\d{2}-\d{2}", text(tr))
            if links and dates:
                add(links[0].get("href"), text(links[0]), dates[0])
    elif recipe.parser == "bio_ash":
        for a in doc.xpath('//a[contains(@href,"paper-details.aspx?pid=")]'):
            add(a.get("href"), text(a))
        if not rows and re.search(r"no (?:results|abstracts)|0 results", doc.text_content(), re.I):
            return []
    elif recipe.parser == "bio_aes":
        data = json.loads(raw)
        if data.get("success") is not True or not isinstance(data.get("series"), list):
            raise ValueError("aes_search_response_changed")
        for row in data["series"]:
            f = row["fields"]
            link = f.get("link") or "https://aesnet.org/abstractslisting" + f["itemdefaulturl"]
            # custom_doc_date is the scheduled presentation date; doc_date is an
            # index/source metadata timestamp, not a proven publication instant.
            add(
                link,
                f["description"],
                aes_source_date=f.get("doc_date"),
                updated_at=f.get("doc_date"),
                presentation_date=f.get("custom_doc_date"),
                publisher_article_id=row["series_id"],
            )
        return list(rows.values())
    else:
        raise ValueError("unknown_biopharma_parser")
    if not rows:
        raise ValueError("biopharma_listing_empty_or_changed:" + recipe.parser)
    return list(rows.values())
