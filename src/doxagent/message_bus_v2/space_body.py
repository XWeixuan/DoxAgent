"""Complete FCC public records and their actual attached documents."""

import asyncio
import json
from dataclasses import replace
from hashlib import sha256
from urllib.parse import parse_qs, urlencode, urlsplit

from lxml import html

from doxagent.monitoring.media_enrichment import MediaExtractionResult

from .fintech_body import pdf_text
from .fintech_extract import walk


def filing_text(item):
    if isinstance(item.get("public_summary"), dict):
        return "\n".join(
            str(v.get("label", k)) + ": " + str(v.get("display_value", ""))
            for k, v in item["public_summary"].items()
            if isinstance(v, dict)
        )
    # Complete public metadata, with descriptive field names and nested lists retained.
    return json.dumps(
        {
            k: v
            for k, v in item.items()
            if k
            not in {
                "_index",
                "created",
                "ipaddress",
                "contact_email",
                "addressentity",
                "internationaladdressentity",
                "emailConfirmation",
            }
        },
        ensure_ascii=False,
        indent=2,
    )


async def fcc_body(http, spec, job, record):
    payload = job.message.raw_payload
    item = payload.get("fcc_record")
    if not isinstance(item, dict) or payload.get("fcc_system") not in {"ECFS", "ICFS", "EDOCS"}:
        # EDOCS articles use the established HTML/PDF path when available.
        from .securities_body import documents_body

        return await documents_body(http, spec, job, record)
    if payload.get("fcc_system") == "ECFS":
        detail = await http.fetch(
            "https://ecfsapi.fcc.gov/filings/" + str(item["id_submission"]), spec
        )
        if detail.status != 200:
            return MediaExtractionResult(
                record=record,
                http_status=detail.status,
                reason="fcc_filing_detail_unavailable",
                diagnostics={"outcome": "PARTIAL"},
            )
        current = json.loads(detail.text)
        if str(current.get("id_submission")) != str(item["id_submission"]):
            raise ValueError("fcc_filing_detail_identity_mismatch")
        item = current
    if payload.get("fcc_system") == "ICFS":
        from .space_fcc import public_summary
        from .space_sources import ICFS

        params = parse_qs(urlsplit(record.url).query)
        page, number = params["id"][0], params["number"][0]
        if page not in {"ibfs_application_summary", "ibfs_callsign_summary"}:
            raise ValueError("fcc_icfs_summary_kind_invalid")
        c = await http.fetch(
            ICFS
            + "/api/now/sp/page?"
            + urlencode({"id": page, "number": number, "sysparm_type": "view"}),
            spec,
            headers={"Accept": "application/json"},
        )
        if c.status != 200:
            return MediaExtractionResult(
                record=record,
                http_status=c.status,
                reason="fcc_icfs_public_summary_unavailable",
                diagnostics={"outcome": "PARTIAL"},
            )
        item = {"public_summary": public_summary(json.loads(c.text), number)}
    links = []
    documents = [*item.get("documents", []), *item.get("attachments", [])]
    filenames = {d.get("filename", "") for d in documents if isinstance(d, dict)}
    for document in documents:
        filename = document.get("filename", "") if isinstance(document, dict) else ""
        if "_Rcd.pdf" in filename and filename.replace("_Rcd.pdf", ".pdf") in filenames:
            continue  # FCC Record is a publication-format copy of the same A1 document.
        for node in walk(document):
            for key in ("src", "url", "file_url", "download_url"):
                if isinstance(node.get(key), str) and node[key].startswith("https://"):
                    url = node[key]
                    links.append((url, filename))
    links = list(dict.fromkeys(links))
    if any(not spec.accepts(u) for u, _ in links):
        raise ValueError("fcc_attachment_host_not_approved")
    if (item.get("documents") or item.get("attachments")) and not links:
        return MediaExtractionResult(
            record=record,
            reason="fcc_attachment_contract_changed",
            diagnostics={"outcome": "PARTIAL"},
        )
    if payload.get("fcc_system") == "ECFS" and not links and not item.get("text_data"):
        return MediaExtractionResult(
            record=record,
            reason="fcc_ecfs_comment_text_unavailable",
            diagnostics={"outcome": "PARTIAL"},
        )
    parts, receipts, errors = [], [], []
    for url, _filename in links:
        try:
            c = await http.fetch(url, spec, binary=True)
            if c.status != 200:
                raise ValueError("fcc_document_http_" + str(c.status))
            if c.raw_bytes and c.raw_bytes.startswith(b"%PDF-"):
                text = await asyncio.to_thread(pdf_text, c.raw_bytes)
            elif "text/plain" in c.headers.get("content-type", ""):
                text = c.text
            else:
                from doxagent.content_enrichment.quality import choose_candidate, inspect_html

                info = await asyncio.to_thread(inspect_html, c.text, url, job.message.title)
                candidate, _, _ = choose_candidate(info, info.headline or job.message.title)
                if not candidate:
                    raise ValueError("fcc_document_incomplete_or_unsupported")
                text = candidate.text
            if not text.strip():
                raise ValueError("fcc_document_empty")
            parts.append("Document: " + url + "\n" + text)
            receipts.append(
                {
                    "url": url,
                    "chars": len(text),
                    "sha256": sha256(c.raw_bytes or c.text.encode()).hexdigest(),
                }
            )
        except Exception as exc:
            errors.append(
                str(exc)
                if str(exc).startswith("fcc_")
                else type(exc).__name__ + ":fcc_document_fetch_failed"
            )
    return MediaExtractionResult(
        record=record,
        content="\n\n".join([job.message.title, filing_text(item), *parts]) if not errors else None,
        final_url=record.url,
        http_status=200,
        reason=errors[0] if errors else None,
        extraction_method="fcc_public_record_documents",
        diagnostics={
            "outcome": "PARTIAL" if errors else "FULL",
            "documents": receipts,
            "attachment_errors": errors,
            "body_source": "fcc_public_record",
            "content_scope": "ICFS_PUBLIC_STATUS_RECORD"
            if payload.get("fcc_system") == "ICFS"
            else "FILING_AND_ATTACHMENTS",
        },
    )


async def sce_body(http, spec, job, record):
    """Follow only the partner release explicitly declared by the newsroom article."""
    from doxagent.content_enrichment.quality import choose_candidate, inspect_html, title_match

    c = await http.fetch(record.url, spec)
    d = html.fromstring(c.text)
    title = d.xpath("string(//h1)")
    if c.status != 200 or not title_match(title, job.message.title):
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="sce_article_identity_unavailable",
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    links = [
        n.get("href")
        for n in d.xpath("//main//a[@href]")
        if (n.text_content().strip() in {"Read partner release", "Read the announcement"})
        and urlsplit(n.get("href")).hostname == "www.businesswire.com"
        and urlsplit(n.get("href")).path.startswith("/news/home/")
    ]
    if links:
        target = links[0]
        c = await http.fetch(
            target,
            replace(
                spec,
                domain="businesswire.com",
                domains=("businesswire.com",),
                route="us-standard-5",
            ),
        )
        info = await asyncio.to_thread(inspect_html, c.text, target, job.message.title)
        candidate, outcome, reason = choose_candidate(info, job.message.title)
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            final_url=c.url,
            content=candidate.text if candidate and c.status == 200 else None,
            reason=None if candidate and c.status == 200 else reason,
            extraction_method="declared_partner_press_release",
            diagnostics={"outcome": outcome, "declared_release_url": target},
        )
    info = await asyncio.to_thread(inspect_html, c.text, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        http_status=c.status,
        final_url=c.url,
        content=candidate.text if candidate else None,
        reason=None if candidate else reason,
        extraction_method="space_public_http",
        diagnostics={"outcome": outcome},
    )
