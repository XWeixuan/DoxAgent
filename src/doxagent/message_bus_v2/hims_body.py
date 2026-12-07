"""Article-owned text only; FDA guidance includes the actual downloadable document."""

from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urljoin

from lxml import html

from doxagent.content_enrichment.quality import Inspection, inspect_html, title_match


def scoped(raw, url, title, classes, **kwargs):
    d = html.fromstring(raw)
    parts = d.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," ' + classes[0] + ' ")]')
    for name in classes[1:]:
        parts.extend(
            d.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," ' + name + ' ")]')
        )
    parts = [deepcopy(n) for n in parts]
    for n in parts:
        n.attrib.pop("class", None)
        if not n.xpath(".//p|.//h2|.//h3|.//li|.//table"):
            n.tag = "p"
    heads = [n for n in d.xpath("//h1") if title_match(" ".join(n.text_content().split()), title)]
    if not parts or not heads:
        return Inspection(page_kind="unknown", access_reason="publisher_article_body_missing")
    meta = "".join(
        html.tostring(n, encoding="unicode")
        for n in d.xpath(
            '//link[@rel="canonical"]|//script[@type="application/ld+json"]|//meta[@property="article:published_time"]'
        )
    )
    return inspect_html(
        "<html><head>"
        + meta
        + "</head><body><article>"
        + html.tostring(heads[0], encoding="unicode")
        + "".join(html.tostring(n, encoding="unicode") for n in parts)
        + "</article></body></html>",
        url,
        title,
        **kwargs,
    )


def inspect_hunter(raw, url, title, **kwargs):
    return scoped(
        raw,
        url,
        title,
        ["article_rich-text", "article_foot-note-rich-text", "rich-text-article-disclosure"],
        **kwargs,
    )


def inspect_newsroom(raw, url, title, **kwargs):
    return scoped(raw, url, title, ["post-rich-text"], **kwargs)


async def fda_guidance(http, spec, job, record):
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    from .securities_body import documents_body

    c = await http.fetch(record.url, spec)
    if c.status != 200:
        return await documents_body(http, spec, job, record, capture=c)
    d = html.fromstring(c.text)
    links = [
        urljoin(record.url, u)
        for u in d.xpath(
            '//main//a[contains(@href,"/media/") and contains(@href,"/download")]/@href'
        )
    ]
    if not links:
        return MediaExtractionResult(
            record=record,
            http_status=200,
            reason="fda_guidance_document_missing",
            diagnostics={"outcome": "PARTIAL"},
        )
    payload = {**job.message.raw_payload, "attachment_urls": list(dict.fromkeys(links))}
    message = job.message.model_copy(update={"raw_payload": payload})
    return await documents_body(http, spec, SimpleNamespace(message=message), record, capture=c)
