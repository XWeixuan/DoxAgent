"""BHVN's official Korean/Japanese partners and authenticated DART disclosures."""

import asyncio
import io
import json
import os
import re
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta
from html import escape, unescape
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import etree, html

TICKERS = ("BHVN", "TARA", "TGTX", "IGC", "OCS")
DART_COMPANY = "00878696"
DART_STOCK = "326030"
DART_API = "https://opendart.fss.or.kr/api/"
DART_TYPES = ("B", "C", "I")  # Major issues, issuance, material exchange disclosures.
DART_FEEDS = tuple(DART_API + "list.json?pblntf_ty=" + t for t in DART_TYPES)
SKBP = "https://www.skbp.com/kor/news/list.do"
ONO = "https://www.ono-pharma.com/ja/news"
IGC_API = "https://investor.igcpharma.com/wp-json/wp/v2/posts"
IGC_LIST = (
    IGC_API + "?categories=23&per_page=20&orderby=date&order=desc"
    "&_fields=id,date_gmt,modified_gmt,link,title,categories"
)


def dart_key():
    try:
        key = (
            Path(os.getenv("DOXAGENT_DART_API_KEY_FILE", "/data/bus/.credentials/opendart_api_key"))
            .read_text()
            .strip()
        )
    except OSError:
        raise ValueError("DART_CREDENTIAL_MISSING") from None
    if not re.fullmatch(r"[a-fA-F0-9]{40}", key):
        raise ValueError("DART_CREDENTIAL_INVALID")
    return key


async def dart_request(fetch, spec, endpoint, params, *, binary=False):
    """DART requires GET credentials; keep them out of captures and diagnostics."""
    from .schema import sha256_text

    public_url = DART_API + endpoint + "?" + urlencode(params)
    private_url = public_url + "&" + urlencode({"crtfc_key": dart_key()})
    try:
        c = await fetch(private_url, spec, binary=binary)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise ValueError("dart_transport_" + type(exc).__name__) from None
    c = replace(c, url=public_url)
    # The normal listing witness uses this opaque transport key, not the private URL.
    c.listing_request_key = sha256_text("GET:" + private_url)
    return c


def dart_rows(data, scope):
    if scope not in DART_TYPES:
        raise ValueError("dart_disclosure_scope_invalid")
    status = data.get("status")
    if status == "013":
        return []
    if status != "000":
        raise ValueError("dart_api_status_" + str(status))
    rows = data.get("list")
    if not isinstance(rows, list):
        raise ValueError("dart_listing_contract_changed")
    for row in rows:
        if row.get("corp_code") != DART_COMPANY or row.get("stock_code") != DART_STOCK:
            raise ValueError("dart_company_identity_mismatch")
        if not re.fullmatch(r"\d{14}", row.get("rcept_no", "")) or not row.get("report_nm"):
            raise ValueError("dart_filing_identity_missing")
    return rows


async def fetch_dart(adapter, recipe, spec, headers, context):
    scope = parse_qs(urlsplit(recipe.feed).query)["pblntf_ty"][0]
    today = context.requested_at.astimezone(ZoneInfo("Asia/Seoul")).date()
    captures, rows, page = [], [], 1
    while True:
        c = await dart_request(
            adapter._fetch,
            spec,
            "list.json",
            {
                "corp_code": DART_COMPANY,
                "bgn_de": (today - timedelta(days=14)).strftime("%Y%m%d"),
                "end_de": today.strftime("%Y%m%d"),
                "last_reprt_at": "N",
                "pblntf_ty": scope,
                "page_count": "100",
                "page_no": str(page),
                "sort": "date",
                "sort_mth": "desc",
            },
        )
        if c.status != 200:
            raise ValueError("dart_http_" + str(c.status))
        data = json.loads(c.text)
        rows.extend(dart_rows(data, scope))
        captures.append(c)
        if data.get("status") == "013" or page >= int(data["total_page"]):
            break
        page += 1
    result = replace(captures[0], text=json.dumps({"status": "000", "list": rows}), headers={})
    result.listing_request_key = captures[0].listing_request_key
    result.listing_captures = captures[1:]
    return result


def message(spec, url, title, date, now, *, payload=None):
    from .technology_sources import article

    m = article(spec, url, title, date, now, payload=payload)
    if m is None:
        raise ValueError("biopharma_article_identity_invalid")
    # boardSeq and rcpNo select the article; the generic feed helper drops queries.
    m.url = m.raw_url = m.external_id = m.source_item_key = url
    m.metadata.update(
        provider="biopharma_official",
        publication_time_precision="day",
        identity_evidence={"url_kind": "article", "id_kind": "stable_article"},
    )
    return m


def parse_listing(recipe, raw, now):
    from .biopharma_sources import SOURCES

    if recipe.parser == "bio_dart":
        spec = SOURCES["dart_skbp"]
        scope = parse_qs(urlsplit(recipe.feed).query)["pblntf_ty"][0]
        result = []
        for row in dart_rows(json.loads(raw), scope):
            day = datetime.strptime(row["rcept_dt"], "%Y%m%d").date().isoformat()
            m = message(
                spec,
                "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + row["rcept_no"],
                row["report_nm"].strip(),
                day,
                now,
                payload={
                    "corp_code": DART_COMPANY,
                    "rcept_no": row["rcept_no"],
                    "disclosure_type": scope,
                },
            )
            # DART only supplies a filing day, never claim a precise Korean timestamp.
            m.published_at = datetime.strptime(day, "%Y-%m-%d").replace(
                tzinfo=ZoneInfo("Asia/Seoul")
            )
            m.publication_time_basis = "DATE"
            result.append(m)
        return result
    spec = SOURCES["bhvn_partner_news"]
    doc, result = html.fromstring(raw), []
    if recipe.feed == SKBP:
        for a in doc.xpath('//ul[contains(@class,"list-news")]//a[@data-seq]'):
            seq = a.get("data-seq")
            titles, dates = (
                a.xpath('.//h4[contains(@class,"tit")]'),
                a.xpath('.//span[@class="date"]'),
            )
            if not seq.isdigit() or not titles or not dates:
                raise ValueError("skbp_news_card_changed")
            day = datetime.strptime(dates[0].text_content().strip(), "%Y.%m.%d").date().isoformat()
            url = "https://www.skbp.com/kor/news/view.do?boardSeq=" + seq
            m = message(spec, url, " ".join(titles[0].text_content().split()), day, now)
            m.published_at = datetime.strptime(day, "%Y-%m-%d").replace(
                tzinfo=ZoneInfo("Asia/Seoul")
            )
            result.append(m)
    elif recipe.feed == ONO:
        spec = replace(spec, language="ja")
        for card in doc.xpath('//li[contains(@class,"page__news_list-item")]'):
            a = card.xpath("./a[@href]")
            dates, titles = (
                card.xpath('.//dt[contains(@class,"topic-date")]'),
                card.xpath('.//dd[contains(@class,"topic-txt")]'),
            )
            if not a or not dates or not titles:
                raise ValueError("ono_news_card_changed")
            day = re.search(r"\d{4}\.\d{2}\.\d{2}", dates[0].text_content())
            if day is None:
                raise ValueError("ono_publication_missing")
            url = urljoin(ONO, a[0].get("href"))
            m = message(
                spec, url, " ".join(titles[0].text_content().split()), day[0].replace(".", "-"), now
            )
            m.published_at = datetime.strptime(day[0], "%Y.%m.%d").replace(
                tzinfo=ZoneInfo("Asia/Tokyo")
            )
            result.append(m)
    if not result:
        raise ValueError("bhvn_partner_listing_empty_or_changed")
    return result


def igc_rows(raw):
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ValueError("igc_press_listing_empty_or_changed")
    out = []
    for row in rows:
        if (
            23 not in row["categories"]
            or urlsplit(row["link"]).hostname != "investor.igcpharma.com"
        ):
            raise ValueError("igc_press_category_mismatch")
        out.append(
            (
                unescape(row["title"]["rendered"]),
                row["link"],
                row["date_gmt"] + "Z",
                True,
                "",
                "",
                {"wordpress_id": row["id"], "updated_at": row["modified_gmt"] + "Z"},
            )
        )
    return out


async def dart_body(reader, spec, job, record):
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    payload = job.message.raw_payload
    number = payload.get("rcept_no", "")
    if (
        payload.get("corp_code") != DART_COMPANY
        or not re.fullmatch(r"\d{14}", number)
        or record.url != "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + number
    ):
        raise ValueError("dart_body_identity_mismatch")
    c = await dart_request(
        reader.http.fetch, spec, "document.xml", {"rcept_no": number}, binary=True
    )
    raw = c.raw_bytes or b""
    if c.status != 200 or not raw.startswith(b"PK"):
        status = None
        try:
            status = etree.fromstring(
                raw, etree.XMLParser(resolve_entities=False, no_network=True)
            ).findtext("status")
        except (etree.XMLSyntaxError, ValueError):
            pass
        reason = (
            "dart_document_status_" + status
            if status and re.fullmatch(r"\d{3}", status)
            else "dart_document_unavailable"
        )
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason=reason,
            diagnostics={"outcome": "UNAVAILABLE"},
        )

    def extract():
        contents = []
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = [v for v in archive.infolist() if v.filename.lower().endswith(".xml")]
            if not entries or sum(v.file_size for v in entries) > 16 * 1024 * 1024:
                raise ValueError("dart_document_format_or_size_invalid")
            for entry in entries:
                data = archive.read(entry)
                # Exchange files named .xml may contain HTML and even a stale
                # euc-kr meta tag over UTF-8 bytes. Decode without replacements;
                # exclude renderer CSS/JS so a short form never becomes false FULL.
                try:
                    decoded = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    decoded = data.decode("cp949")
                decoded = re.sub(r"^\s*<\?xml[^>]*\?>", "", decoded, count=1)
                doc = html.document_fromstring(decoded)
                for node in doc.xpath("//script|//style|//head"):
                    node.drop_tree()
                text = "\n".join(v.strip() for v in doc.itertext() if v.strip())
                if not text:
                    raise ValueError("dart_document_empty")
                contents.append(text)
        return "\n\n".join(contents)

    content = await asyncio.to_thread(extract)
    return MediaExtractionResult(
        record=record,
        content=content,
        final_url=record.url,
        http_status=200,
        extraction_method="dart_official_document",
        diagnostics={
            "outcome": "SHORT_FULL" if len(content) < 500 else "FULL",
            "body_source": "dart_official_document",
            "complete_official_document": True,
        },
    )


async def igc_body(reader, spec, job, record):
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    from .corporate_ir.body import inspect_article

    uid = job.message.raw_payload.get("wordpress_id")
    if not isinstance(uid, int):
        raise ValueError("igc_wordpress_identity_missing")
    async with reader.slots:
        c = await reader.http.fetch(spec, url=IGC_API + "/" + str(uid))
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="igc_public_api_unavailable",
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    row = json.loads(c.body)
    if (
        row["id"] != uid
        or row["link"] != record.url
        or row["status"] != "publish"
        or 23 not in row["categories"]
    ):
        raise ValueError("igc_body_identity_mismatch")
    raw = (
        '<html><head><link rel="canonical" href="'
        + escape(record.url, quote=True)
        + '"></head><body><article><h1>'
        + row["title"]["rendered"]
        + "</h1>"
        + row["content"]["rendered"]
        + "</article></body></html>"
    )
    candidate, outcome, reason = await asyncio.to_thread(
        inspect_article, raw, record.url, job.message.title
    )
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=record.url,
        http_status=200,
        reason=None if candidate else reason,
        extraction_method="ir_wordpress_public_api",
        diagnostics={
            "outcome": outcome,
            "body_source": "ir_wordpress_public_api",
            "publisher_published_at": row["date_gmt"] + "Z",
        },
    )


def subscription_ids(sources, ticker):
    from .biopharma_disclosures import EXCLUDED

    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    approved = {
        "corporate_ir_press_releases",
        "fda_release",
        "stat_biotech_trials",
        "fiercebiotech_biotech",
        "endpoints_biopharma",
        "ema_chmp_highlights",
    }
    if ticker == "BHVN":
        approved.update({"dart_skbp", "bhvn_partner_news"})
    approved.update(
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and metadata.get(s.source_id, {}).get("applicability") == "GLOBAL"
        and (ticker == "BHVN" or s.source_id not in EXCLUDED)
        and (s.source_id != "newswire_rss" or s.default_parameters.get("rss_urls"))
    )
    return approved
