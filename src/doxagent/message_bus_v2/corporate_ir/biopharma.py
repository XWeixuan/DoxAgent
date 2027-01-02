"""Inventiva's native WP metadata/PDF releases and company-scoped Euronext rows."""

import asyncio
import json
import re
from datetime import datetime
from html import unescape
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

INVENTIVA_PAGE = "https://inventivapharma.com/investors/news-events/"
INVENTIVA_API = (
    "https://inventivapharma.com/wp-json/wp/v2/inv_press_release"
    "?lang=en&per_page=30&orderby=date&order=desc"
    "&_fields=id,date_gmt,modified_gmt,link,title,lang"
)
EURONEXT_PAGE = "https://live.euronext.com/en/listview/company-press-release/222127"


def rows(spec, raw):
    from ..biopharma_sixth import CUSTOM_IR, ir_rows
    if spec.endpoint_id in CUSTOM_IR:
        return ir_rows(spec, raw)
    if spec.endpoint_id == "igc.press":
        from ..biopharma_fifth import igc_rows
        return igc_rows(raw)
    out = []
    if spec.endpoint_id == "hims.newsroom":
        from ..hims_parsers import newsroom_rows
        return newsroom_rows(raw)
    if spec.endpoint_id == "iva.press":
        for r in json.loads(raw):
            if r.get("lang") != "en":
                continue
            out.append(
                (
                    unescape(r["title"]["rendered"]),
                    r["link"],
                    r["date_gmt"] + "Z",
                    True,
                    "",
                    "",
                    str(r["id"]),
                )
            )
    elif spec.endpoint_id == "iva.euronext":
        doc = html.fromstring(raw)
        for tr in doc.xpath("//tr[.//a[@data-node-nid]]"):
            companies = tr.xpath('./td[contains(@class,"field-company-name")]')
            if not companies or " ".join(companies[0].text_content().split()) != "INVENTIVA":
                raise ValueError("euronext_company_scope_changed")
            a = tr.xpath(".//a[@data-node-nid]")[0]
            node = a.get("data-node-nid")
            if not node.isdigit():
                raise ValueError("euronext_node_id_invalid")
            dates = tr.xpath('./td[contains(@class,"pub-datetime")]//span')
            parts = [" ".join(n.text_content().split()) for n in dates]
            if len(parts) != 2 or not re.fullmatch(r"\d{2}:\d{2} CES?T", parts[1]):
                raise ValueError("euronext_publication_changed")
            stamp = datetime.strptime(parts[0] + " " + parts[1].split()[0], "%d %b %Y %H:%M")
            out.append(
                (
                    " ".join(a.text_content().split()),
                    "https://live.euronext.com/ajax/node/company-press-release/" + node,
                    stamp.replace(tzinfo=ZoneInfo("Europe/Paris")).isoformat(),
                    True,
                    "",
                    "",
                    node,
                )
            )
    if not out:
        raise ValueError("biopharma_ir_listing_empty_or_changed")
    return out


async def inventiva_body(reader, spec, job, record):
    """WP has accurate metadata but empty content; the requested news page links PDFs."""
    from hashlib import sha256

    from doxagent.content_enrichment.quality import title_match
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    from ..fintech_body import pdf_text
    from .parsers import text

    async with reader.slots:
        page = await reader.http.fetch(spec, url=INVENTIVA_PAGE)
        if page.status != 200:
            return MediaExtractionResult(
                record=record,
                http_status=page.status,
                reason="inventiva_pdf_index_unavailable",
                diagnostics={"outcome": "UNAVAILABLE"},
            )
        doc = html.fromstring(page.body)
        links = [
            a
            for a in doc.xpath('//*[@id="press-releases"]//article//h3/a[@href]')
            if unescape(text(a)) == record.title
        ]
        if len(links) != 1:
            return MediaExtractionResult(
                record=record,
                reason="inventiva_pdf_identity_missing",
                diagnostics={"outcome": "UNAVAILABLE"},
            )
        url = urljoin(INVENTIVA_PAGE, links[0].get("href"))
        if urlsplit(url).hostname not in spec.allowed_article_hosts or not urlsplit(
            url
        ).path.lower().endswith(".pdf"):
            raise ValueError("inventiva_pdf_host_or_format_changed")
        capture = await reader.http.fetch(spec, url=url, binary=True)
    data = capture.raw_bytes or b""
    if capture.status != 200 or not data.startswith(b"%PDF-"):
        return MediaExtractionResult(
            record=record,
            http_status=capture.status,
            reason="inventiva_pdf_unavailable",
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    try:
        content = await asyncio.to_thread(pdf_text, data)
    except ValueError:
        return MediaExtractionResult(
            record=record, reason="inventiva_pdf_ocr_required", diagnostics={"outcome": "PARTIAL"}
        )
    if not title_match(content[:2000], job.message.title):
        return MediaExtractionResult(
            record=record, reason="inventiva_pdf_title_mismatch", diagnostics={"outcome": "PARTIAL"}
        )
    return MediaExtractionResult(
        record=record,
        content=content,
        final_url=capture.url,
        http_status=200,
        extraction_method="ir_public_pdf",
        diagnostics={
            "outcome": "FULL",
            "body_source": "ir_public_pdf",
            "document_sha256": sha256(data).hexdigest(),
        },
    )
