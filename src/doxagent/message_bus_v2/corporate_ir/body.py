"""Public article completion with frozen endpoint recipes, no Site Access provisioning."""

import asyncio
import html as html_stdlib
import json
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit

from lxml import html

from doxagent.content_enrichment.quality import choose_candidate, inspect_html
from doxagent.monitoring.media_enrichment import MediaExtractionResult

from .http import PublicHttp
from .schema import IrEndpointSpec


def inspect_article(raw, url, title):
    if urlsplit(url).hostname=="news.hims.com":
        from ..hims_body import inspect_newsroom
        info=inspect_newsroom(raw,url,title)
        candidate,outcome,reason=choose_candidate(info,title)
        return candidate,outcome,reason
    if urlsplit(url).hostname == "aurora.tech":
        doc = html.fromstring(raw)
        scopes = doc.xpath('//*[contains(concat(" ",@class," ")," sidebar-layout__main ")]')
        heads = doc.xpath('//h1')
        if len(scopes) == 1 and heads:
            raw = "<article>" + html.tostring(heads[0], encoding="unicode") + html.tostring(scopes[0], encoding="unicode") + "</article>"
    if urlsplit(url).hostname in {"www.ionq.com", "ionq.com"}:
        doc = html.fromstring(raw)
        scopes = doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," body-rich-text ")]')
        heads = doc.xpath('//h1')
        if len(scopes) == 1 and heads:
            raw = "<article>" + html.tostring(heads[0], encoding="unicode") + html.tostring(scopes[0], encoding="unicode") + "</article>"
    if urlsplit(url).hostname == "www.constellationenergy.com":
        doc = html.fromstring(raw)
        scopes = doc.xpath(
            '//div[contains(@class,"ce-container") and '
            'contains(@class,"aem-GridColumn--default--10")]'
        )
        if len(scopes) == 1:
            # The release column ends before media enquiries and alert forms.
            raw = "<article>" + html.tostring(scopes[0], encoding="unicode") + "</article>"
    info = inspect_html(raw, url, title)
    candidate, quality, reason = choose_candidate(info, title)
    return candidate, quality, reason


def exact_publication(raw, endpoint):
    if endpoint.parser_parameters.get("publication_date_only"):
        return None
    # Date-only publisher templates must not gain synthetic midnight precision.
    if endpoint.endpoint_id in {"nbis.press", "rklb.updates", "snow.press", "coin.blog", "coin.deribit", "hims.newsroom"}:
        return None
    doc = html.fromstring(raw)

    def walk(value):
        if isinstance(value, dict):
            if value.get("@type") in {"NewsArticle", "Article"} and value.get("datePublished"):
                try:
                    date = datetime.fromisoformat(value["datePublished"].replace("Z", "+00:00"))
                    if date.tzinfo:
                        if endpoint.parser_parameters.get("midnight_date_only") and date.hour == date.minute == date.second == 0:
                            return None
                        return date.isoformat()
                except (ValueError, TypeError):
                    pass
            for child in value.values():
                found = walk(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = walk(child)
                if found:
                    return found
        return None

    for raw_json in doc.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            found = walk(json.loads(raw_json))
            if found:
                return found
        except ValueError:
            pass
    return None


class IrBodyReader:
    def __init__(self, http=None):
        self.http = http or PublicHttp()
        self.slots = asyncio.Semaphore(4)

    async def extract(self, job, record):
        from ..poll_trace import REQUESTS, REQUEST_ROLE
        from doxagent.monitoring.media_enrichment import FetchAttempt
        events = []
        token, role = REQUESTS.set(events), REQUEST_ROLE.set('article')
        try:
            result = await self._extract(job, record)
            if not result.attempts:
                result = replace(result, attempts=[FetchAttempt('direct', record.url,
                    request_started_at=e['request_started_at'], status_code=e.get('status_code'))
                    for e in events if e.get('proof_basis') == 'TRANSPORT_SEND'])
            return result
        finally:
            REQUEST_ROLE.reset(role)
            REQUESTS.reset(token)

    async def _extract(self, job, record):
        spec = IrEndpointSpec.model_validate(job.message.metadata["ir_endpoint_spec"])
        if not spec.accepts_ticker(job.binding.ticker):
            raise ValueError("IR frozen body endpoint owner mismatch")
        if urlsplit(record.url).hostname not in spec.allowed_article_hosts:
            raise ValueError("IR body host not approved")
        if spec.parser_ref == "astspacemobile":
            from .astspacemobile import body
            return await body(self, spec, job, record)
        if spec.endpoint_id == "igc.press":
            from ..biopharma_fifth import igc_body
            return await igc_body(self, spec, job, record)
        if spec.endpoint_id == 'iva.press':
            from .biopharma import inventiva_body
            return await inventiva_body(self, spec, job, record)
        if spec.parser_ref == 'usantimony' and urlsplit(record.url).path.lower().endswith('.pdf'):
            from ..fintech_body import pdf_text
            from doxagent.content_enrichment.quality import title_match
            from hashlib import sha256
            async with self.slots:
                capture = await self.http.fetch(spec, url=record.url, binary=True)
            data = capture.raw_bytes or b''
            if capture.status != 200 or not data.startswith(b'%PDF-'):
                return MediaExtractionResult(record=record,reason='ir_public_pdf_unavailable',
                    http_status=capture.status,diagnostics={'outcome':'UNAVAILABLE'})
            try:
                content = await asyncio.to_thread(pdf_text, data)
            except ValueError:
                return MediaExtractionResult(record=record,reason='ir_public_pdf_ocr_required',diagnostics={'outcome':'PARTIAL'})
            if not title_match(content[:2000], job.message.title):
                return MediaExtractionResult(record=record,reason='ir_public_pdf_title_mismatch',diagnostics={'outcome':'PARTIAL'})
            return MediaExtractionResult(record=record,content=content,final_url=capture.url,http_status=200,
                extraction_method='ir_public_pdf',diagnostics={'outcome':'FULL','body_source':'ir_public_pdf',
                    'document_sha256':sha256(data).hexdigest()})
        if spec.endpoint_id=='uamy.press' and spec.parser_ref=='materials' and urlsplit(record.url).path.lower().endswith('.pdf'):
            from .materials import pdf_body
            return await pdf_body(self.http,spec,record)
        raw = job.message.raw_payload.get("feed_html")
        # Feed HTML must describe this article, not a separate link/teaser.
        if (
            spec.endpoint_id in {"onds.press", "rklb.ir"}
            and job.message.metadata.get("ir_body_field") in {"content:encoded", "description"}
            and isinstance(raw, str)
            and raw
            and job.message.raw_payload.get("article_url") == job.message.url
        ):
            candidate, quality, _ = await asyncio.to_thread(
                inspect_article,
                "<article><h1>"
                + html_stdlib.escape(job.message.title or "")
                + "</h1>"
                + raw
                + "</article>",
                record.url,
                job.message.title,
            )
            if (
                candidate
                and quality in {"FULL", "SHORT_FULL"}
                and not candidate.text.rstrip().endswith(("...", "…"))
            ):
                return MediaExtractionResult(
                    record=record,
                    content=candidate.text,
                    final_url=record.url,
                    extraction_method="ir_native_feed_article",
                    diagnostics={
                        "outcome": quality,
                        "body_source": job.message.metadata.get("ir_body_field"),
                        "candidate_summary": [candidate.summary()],
                    },
                )
        from .snowflake import is_model_article
        snowflake_model = spec.parser_ref == 'snowflake_json' and is_model_article(record.url)
        coinbase_blog = spec.endpoint_id == 'coin.blog' and spec.parser_ref == 'coinbase_blog'
        async with self.slots:
            fetch_url = record.url
            if coinbase_blog:
                from .coinbase import article_url as cms_url
                fetch_url = cms_url(record.url)
            if snowflake_model:
                from .snowflake import model_url
                fetch_url = model_url(record.url)
            capture = await self.http.fetch(spec, url=fetch_url)
        from doxagent.monitoring.media_enrichment import FetchAttempt
        attempt = FetchAttempt("direct", record.url, final_url=capture.url, status_code=capture.status,
            request_started_at=getattr(capture, "request_started_at", None))
        if capture.status != 200:
            return MediaExtractionResult(
                record=record, reason=f"ir_http_{capture.status}", http_status=capture.status, attempts=[attempt]
            )
        document, article_url = capture.body, capture.url
        if coinbase_blog:
            from .coinbase import article_html as cms_article
            document = cms_article(json.loads(capture.body), record.url, job.message.title)
            article_url = record.url
        if snowflake_model:
            from .snowflake import article_html
            document = article_html(json.loads(capture.body), record.url)
            article_url = record.url
        candidate, quality, reason = await asyncio.to_thread(
            inspect_article, document, article_url, job.message.title
        )
        diagnostics = {
            "outcome": quality,
            "body_source": "ir_public_http",
            "publisher_published_at": await asyncio.to_thread(
                exact_publication, capture.body, spec
            ),
        }
        if snowflake_model:
            diagnostics.update(body_source='ir_public_aem_model', body_source_url=fetch_url)
        if coinbase_blog:
            diagnostics.update(body_source='ir_public_coinbase_cms', body_source_url=fetch_url)
        if candidate:
            diagnostics["candidate_summary"] = [candidate.summary()]
        return MediaExtractionResult(
            record=record,
            content=candidate.text if candidate else None,
            final_url=article_url,
            http_status=capture.status,
            reason=None if candidate else reason,
            attempts=[attempt],
            extraction_method=diagnostics["body_source"],
            diagnostics=diagnostics,
        )

    async def close(self):
        await self.http.close()
