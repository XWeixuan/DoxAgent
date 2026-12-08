"""Complete public API bodies, with identity checks before normal quality grading."""

import re
from html import escape
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

from doxagent.monitoring.media_enrichment import MediaExtractionResult


async def public_inspection_body(http, spec, job, record):
    p = job.message.raw_payload
    number = p["document_number"]
    digits = number.replace("-", "")
    url = p.get("raw_text_url")
    expected = (
        "/public-inspection/raw_text/" + "/".join((digits[:3], digits[3:6], digits[6:])) + ".txt"
    )
    if (
        not url
        or urlsplit(url).hostname != "www.federalregister.gov"
        or urlsplit(url).path != expected
    ):
        raise ValueError("public_inspection_raw_document_identity_mismatch")
    c = await http.fetch(url, spec)
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="public_inspection_http_" + str(c.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    # Official text ends with the FR document identifier. A challenge or generic
    # endpoint response must not become a document body merely because it is long.
    if number not in c.text or re.search(r"<(?:html|script)\b", c.text, re.I):
        raise ValueError("public_inspection_raw_document_content_mismatch")
    from .fly_body import native_body

    msg = job.message.model_copy(
        update={
            "raw_payload": {
                **p,
                "native_html": "".join(
                    "<p>" + escape(s) + "</p>" for s in c.text.split("\n\n") if s.strip()
                ),
            }
        }
    )
    result = await native_body(SimpleNamespace(message=msg), record)
    result.diagnostics.update(
        publisher_published_at=job.message.published_at.isoformat(),
        publisher_time_kind="public_inspection_filed",
        body_source="official_public_inspection_text",
    )
    return result


async def ferc_document_body(http, spec, record, raw):
    from dataclasses import replace

    from lxml import html

    from .fintech_body import document_body

    doc = html.fromstring(raw)
    # Some FERC Headlines are document landing pages, not short news articles.
    # Read the explicit main-content Download Document link, never navigation PDFs.
    links = doc.xpath(
        '//main//a[contains(@href,"/sites/default/files/") and contains(@href,".pdf") '
        'and contains(normalize-space(.),"Download Document")]/@href'
    )
    if not links:
        return None
    url = urljoin(record.url, links[0])
    if urlsplit(url).hostname != "www.ferc.gov":
        raise ValueError("ferc_document_host_not_approved")
    result = await document_body(http, spec, replace(record, url=url))
    result.diagnostics.update(body_source="ferc_official_document", document_url=url)
    return replace(result, record=record, final_url=record.url)
