"""Deterministic public listing contracts. Missing dates never become now."""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

from ..schema import RawMessageInput, canonical_json, sha256_text
from .schema import IrEndpointSpec


class IrContractError(ValueError):
    reason_code = "IR_CONTRACT_ERROR"


def listing_fingerprint(message):
    # Discovery clocks are not publisher content revisions. Keep the exact old
    # fingerprint for dated releases; only unknown first-seen clocks are omitted.
    return sha256_text(canonical_json({
        "title": message.title,
        "published": (None if message.publication_time_basis == "UNKNOWN_FIRST_SEEN"
                      else message.published_at),
        "raw": message.raw_payload,
    }))


def text(node):
    return " ".join(node.text_content().split())


def publication(value, timezone, *, exact=False):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    if exact:
        try:
            date = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise IrContractError("IR exact publication requires timezone")
        return date, "EXACT"
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=ZoneInfo(timezone)), "DATE"
        except ValueError:
            pass
    raise IrContractError(f"IR publication date invalid: {value[:80]}")


def parse_listing(spec: IrEndpointSpec, raw: str, url=None):
    url = url or spec.entry_url
    rows = []
    next_url = None
    if spec.parser_ref == "mobility_datacenter":
        from ..mobility_datacenter_parsers import ir_rows
        rows = ir_rows(spec, raw)
    elif spec.parser_ref == 'quantum':
        from .quantum import rows as quantum_rows
        rows = quantum_rows(spec, raw)
    elif spec.parser_ref == 'biopharma':
        from .biopharma import rows as biopharma_rows
        rows = biopharma_rows(spec, raw)
    elif spec.parser_ref == 'materials':
        from .materials import listing_rows
        rows = listing_rows(spec,raw)
    elif spec.parser_ref in {'coinbase_q4','coinbase_blog','deribit'}:
        from .coinbase import rows as coinbase_rows
        rows=coinbase_rows(spec.parser_ref,raw)
    elif spec.parser_ref == 'astspacemobile':
        from .astspacemobile import rows as asts_rows
        rows = asts_rows(raw, custom=spec.endpoint_id == "asts.custom")
    elif spec.parser_ref == 'q4':
        for row in json.loads(raw)['GetPressReleaseListResult']:
            date=datetime.strptime(row['PressReleaseDate'],'%m/%d/%Y %H:%M:%S').replace(tzinfo=ZoneInfo(spec.date_timezone))
            day_only = spec.parser_parameters.get("publication_date_only", False) or (spec.parser_parameters.get("midnight_date_only", False) and date.hour == date.minute == date.second == 0)
            guid = ({"guid": str(row["PressReleaseId"]), "provider_version": str(row.get("RevisionNumber", ""))}
                    if spec.parser_parameters.get("include_revision") else str(row["PressReleaseId"]))
            rows.append((row['Headline'],urljoin(url,row['LinkToDetailPage']),
                         date.date().isoformat() if day_only else date.isoformat(),not day_only,'','',guid))
    elif spec.parser_ref == "rss":
        root = ET.fromstring(raw)
        if root.tag != "rss" or root.find("channel") is None:
            raise IrContractError("IR RSS channel missing")
        for item in root.findall("./channel/item"):
            content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            description = item.findtext("description") or ""
            rows.append(
                (
                    item.findtext("title"),
                    item.findtext("link"),
                    item.findtext("pubDate"),
                    True,
                    content or description,
                    "content:encoded" if content else "description",
                    item.findtext("guid"),
                )
            )
    elif spec.parser_ref == "snowflake_json":
        from urllib.parse import parse_qs, urlencode, urlunsplit

        payload = json.loads(raw)
        if not isinstance(payload.get('hits'), list) or not payload['hits']:
            raise IrContractError('Snowflake list model missing hits')
        for card in payload['hits']:
            title = ' '.join(card['title']['lines'])
            from .snowflake import article_url
            try:
                link = article_url(card['button']['buttonLink']['url'])
            except ValueError as exc:
                raise IrContractError(str(exc)) from exc
            rows.append((title, link,
                         card['publicationDate'], False, '', '', None))
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        offset = int(query.get('offset', ['0'])[0]) + len(payload['hits'])
        if offset < payload['totalMatches']:
            query['offset'] = [str(offset)]
            next_url = urlunsplit(parsed._replace(query=urlencode(query, doseq=True)))
    elif spec.parser_ref == "ceg":
        payload = json.loads(raw)
        if not isinstance(payload.get("pagelist"), list) or "details" not in payload:
            raise IrContractError("CEG JSON contract changed")
        for item in payload["pagelist"]:
            rows.append((item["title"], item["path"], item["date"], False, "", "", None))
        from urllib.parse import parse_qs, urlencode, urlunsplit

        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        page = int(query.get("offset", ["1"])[0])
        pages = int(payload["details"]["PageDetails"]["numberOfPages"])
        if page < pages:
            query["offset"] = [str(page + 1)]
            next_url = urlunsplit(parsed._replace(query=urlencode(query, doseq=True)))
    else:
        doc = html.fromstring(raw)
        title = doc.xpath("string(//title)").strip().casefold()
        if title in {"access denied", "just a moment...", "403 forbidden"}:
            raise IrContractError("IR listing access denied")
        if spec.parser_ref == 'usantimony':
            # Only dated press-release rows, excluding the presentations and
            # interviews elsewhere on the company's investor page.
            for card in doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," type-press-release ")]//div[contains(concat(" ",normalize-space(@class)," ")," e-child ")]'):
                dates = card.xpath('./div[contains(@class,"widget-heading")][1]/*[contains(@class,"elementor-heading-title")]')
                links = card.xpath('./div[contains(@class,"widget-heading")][2]//a[contains(@href,"/wp-content/uploads/")]')
                if dates and links and re.fullmatch(r'[A-Z][a-z]+ \d{1,2}, \d{4}', text(dates[0])):
                    rows.append((text(links[0]), links[0].get('href'), text(dates[0]), False, '', '', None))
        elif spec.parser_ref == 'nir':
            cards=doc.xpath('//article[contains(@class,"node--type-nir-news")]|//div[contains(concat(" ",@class," ")," news-item ")][not(ancestor::article)]|//div[contains(concat(" ",@class," ")," node--type-nir-news ")]|//tr[td[contains(@class,"nir-widget--news--date-time") or div[contains(@class,"nir-widget--news--date-time")]]]|//div[contains(concat(" ",@class," ")," announce ")]')
            for card in cards:
                links=card.xpath('.//a[contains(@href,"/news-releases/news-release-details/")]')
                names=card.xpath('.//*[contains(@class,"nir-widget--news--headline")]')
                dates=card.xpath('.//*[contains(@class,"nir-widget--news--date-time")]|.//*[contains(concat(" ",@class," ")," label ")]|./p[contains(concat(" ",@class," ")," date ")]')
                if not dates and card.xpath('.//span[@class="press-date"]'):
                    days = card.xpath('.//span[@class="press-date"]')
                    years = card.xpath('.//span[@class="press-year"]')
                    if years and links:
                        stamp = datetime.strptime(text(days[0]) + ' ' + text(years[0]), '%d %b / %y')
                        name=text(names[0]) if names else text(links[0])
                        rows.append((name,links[0].get('href'),stamp.date().isoformat(),False,'','',None))
                    continue
                if links and dates:
                    name=text(names[0]) if names else next((text(n) for n in links if text(n)), '')
                    rows.append((name,links[0].get('href'),text(dates[0]).strip(' |'),False,'','',None))
            nexts=doc.xpath('//a[@rel="next"]/@href|//li[contains(@class,"pager__item--next")]/a/@href')
            next_url=urljoin(url,nexts[0]) if nexts else None
        elif spec.parser_ref == "micron":
            for card in doc.xpath('//*[contains(concat(" ",@class," ")," cmp-teaser ")]'):
                links = card.xpath('.//a[contains(normalize-space(.),"Read article")]/@href')
                names = card.xpath('.//*[contains(@class,"cmp-teaser__title")]')
                dates = card.xpath('.//*[contains(@class,"cmp-teaser__description")]')
                if links and names and dates:
                    rows.append((text(names[0]), links[0], text(dates[0]), False, "", "", None))
        elif spec.parser_ref == "ionq":
            # The page has a second independent CMS list for outside coverage.
            # Only the company's own release cards belong to this IR endpoint.
            for card in doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," w-dyn-item ")]'):
                source = card.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," publications-source ")]')
                if not source or text(source[0]) != "IonQ Press Release":
                    continue
                links = card.xpath('.//a[starts-with(@href,"/news/")]')
                names = card.xpath('.//h3[@item="title"]')
                dates = card.xpath('.//*[@item="date"]')
                if links and names and dates:
                    rows.append((text(names[0]), links[0].get("href"), text(dates[0]), False, "", "", None))
                    collection = next((n for n in card.iterancestors()
                                       if "w-dyn-list" in n.get("class", "").split()), None)
                    if collection is not None:
                        following = collection.xpath('.//a[contains(@class,"w-pagination-next")]/@href')
                        if following:
                            next_url = urljoin(url, following[0])
        elif spec.parser_ref == "coherent":
            for card in doc.xpath('//article[contains(@class,"node--type-nir-news")]'):
                links = card.xpath('.//a[contains(@href,"/news-releases/news-release-details/")]')
                dates = card.xpath('.//*[contains(@class,"date") or contains(@class,"news--date")]')
                if links and dates:
                    stamp = next((text(n) for n in dates if re.search(r"\d{4}", text(n))), "")
                    rows.append((text(links[0]), links[0].get("href"), stamp, False, "", "", None))
            links = doc.xpath(
                '//a[@rel="next"]/@href|//li[contains(@class,"pager__item--next")]/a/@href'
            )
            next_url = urljoin(url, links[0]) if links else None
        elif spec.parser_ref == "nebius":
            for card in doc.xpath('//a[starts-with(@href,"/newsroom/")]'):
                if not card.xpath(
                    './/*[contains(@class,"pc-tag") and normalize-space(.)="Press release"]'
                ):
                    continue
                names = card.xpath(".//h2")
                dates = card.xpath('.//*[contains(@class,"pc-content__text")]')
                if names and dates:
                    rows.append(
                        (text(names[0]), card.get("href"), text(dates[0]), False, "", "", None)
                    )
        elif spec.parser_ref == "rocketlab":
            for card in doc.xpath('//article[contains(@class,"blog__article-container")]'):
                names = card.xpath('.//*[contains(@class,"blog__article-title")]')
                dates = card.xpath('.//*[contains(@class,"blog__article-date")]')
                links = card.xpath('.//a[contains(@href,"/updates/")]/@href')
                if names and dates and links:
                    rows.append((text(names[0]), links[0], text(dates[0]), False, "", "", None))
        elif spec.parser_ref == "snowflake":
            for card in doc.xpath(
                '//a[contains(concat(" ",@class," ")," snowflake-solutions-center-card ")]'
            ):
                names = card.xpath(".//h4")
                dates = card.xpath('.//*[contains(@class,"publication-information-date")]')
                if names and dates:
                    rows.append(
                        (text(names[0]), card.get("href"), text(dates[0]), False, "", "", None)
                    )
        if not rows:
            raise IrContractError("IR HTML listing contract empty or changed")
    messages = {}
    for title, link, date, exact, content, field, guid in rows:
        link = urljoin(url, link or "")
        if not title or urlsplit(link).hostname not in spec.allowed_article_hosts:
            raise IrContractError("IR article identity/host missing")
        stamp, basis = ((None, "UNKNOWN_FIRST_SEEN") if date is None and (spec.parser_ref in {"quantum", "mobility_datacenter"} or spec.endpoint_id == "tngx.events")
                        else publication(date, spec.date_timezone, exact=exact))
        messages[link] = RawMessageInput(
            external_id=link,
            title=title,
            url=link,
            published_at=stamp,
            publication_time_basis=basis,
            source=spec.owner_ticker,
            publisher_name=spec.owner_ticker,
            raw_payload={**(guid if isinstance(guid, dict) else {"guid": guid}),
                         "article_url": link, "feed_html": content},
            metadata={
                "provider": "corporate_ir",
                "ir_endpoint_id": spec.endpoint_id,
                "ir_endpoint_revision": spec.revision,
                "ir_endpoint_spec": spec.model_dump(mode="json"),
                "acquisition_method": spec.method,
                "feed_url": url,
                "time_origin": date,
                "publication_time_precision": ("minute" if spec.endpoint_id == "iva.euronext"
                                               else "exact" if basis == "EXACT" else "day" if date else "unknown"),
                "ir_body_field": field,
            },
        )
    if spec.endpoint_id == "igc.press":
        for m in messages.values():
            m.metadata["identity_evidence"] = {"url_kind": "article", "id_kind": "stable_article",
                "updated_at": m.raw_payload["updated_at"]}
    return list(messages.values()), next_url
