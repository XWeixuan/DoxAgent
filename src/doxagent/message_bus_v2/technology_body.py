"""Public technology article BODY on its publisher's verified lightweight route."""

import asyncio
import time
import re
from datetime import datetime
from urllib.parse import urlsplit

from doxagent.content_enrichment.publisher_cleanup import clean_text
from lxml import html

from doxagent.content_enrichment.quality import choose_candidate, inspect_html, title_match
from doxagent.content_enrichment.transport import REVALIDATION, conditional_headers, retry_after
from doxagent.monitoring.media_enrichment import FetchAttempt, MediaExtractionResult

from .technology_sources import source_specs, TechnologyHttp


class TechnologyBodyReader:
    def __init__(self, http=None, *, sources=None):
        self.http = http or TechnologyHttp(purpose="BODY")
        self.sources = sources if sources is not None else source_specs()

    async def close(self):
        await self.http.close()

    async def extract(self, job, record):
        if job.source.source_id=='smm_critical_materials':
            from .materials_body import smm_body
            return await smm_body(self,self.sources[job.source.source_id],job,record)
        if job.source.source_id=='dla_strategic_materials' and urlsplit(record.url).path.lower().endswith('.pdf'):
            from .fintech_body import document_body
            return await document_body(self.http,self.sources[job.source.source_id],record)
        if job.source.source_id=='tzero_press_releases':
            from .securities_body import tzero_body
            return await tzero_body(self.http,self.sources[job.source.source_id],job,record)
        if (job.source.source_id=='sifma_advocacy_press' and '/advocacy/letters/' in urlsplit(record.url).path) or (
            job.source.source_id=='sec_crypto_newsroom' and ('/no-action-' in urlsplit(record.url).path or job.message.raw_payload.get('attachment_urls'))):
            from .securities_body import documents_body
            return await documents_body(self.http,self.sources[job.source.source_id],job,record)
        if job.source.source_id=='fiercebiotech_biotech':
            from .biopharma_body import fierce_body
            return await fierce_body(self,self.sources[job.source.source_id],job,record)
        if (job.source.source_id in {'sec_crypto_newsroom','sifma_advocacy_press'} and urlsplit(record.url).path.lower().endswith('.pdf')) or job.source.source_id in {'hkex_akeso', 'tdnet_medicinova'} or (job.source.source_id=='fda_release'
                                                   and (urlsplit(record.url).path.lower().endswith('.pdf')
                                                        or re.fullmatch(r'/media/\d+/download',urlsplit(record.url).path))):
            from .fintech_body import document_body
            return await document_body(self.http,self.sources[job.source.source_id],record)
        if job.source.adapter_ref == "builtin:thefly_public@1":
            from .thefly_source import TheFlyBodyReader

            return await TheFlyBodyReader(self.http).extract(job, record)
        spec = self.sources[job.source.source_id]
        if spec.source_id == "index_constituent_changes":
            from .index_changes import body_spec
            spec = body_spec(record.url)
            if urlsplit(record.url).path.lower().endswith(".pdf"):
                from .fintech_body import document_body
                return await document_body(self.http, spec, record)
        if spec.source_id == "dart_skbp":
            from .biopharma_fifth import dart_body
            return await dart_body(self, spec, job, record)
        if spec.source_id == "bhvn_partner_news":
            from dataclasses import replace
            spec = replace(spec, domain=urlsplit(record.url).hostname)
            if urlsplit(record.url).path.lower().endswith(".pdf"):
                from .fintech_body import document_body
                return await document_body(self.http, spec, record)
        if (job.message.raw_payload.get("cdrh_resource_notice")
                and urlsplit(record.url).path == "/training-and-continuing-education/cdrh-learn"):
            return MediaExtractionResult(record=record,reason="announcement_links_to_training_directory",
                diagnostics={"outcome":"UNAVAILABLE","body_source":"fda_cdrh_resource"})
        if spec.source_id=="fda_release" and "/regulatory-information/search-fda-guidance-documents/" in record.url:
            from .hims_body import fda_guidance
            return await fda_guidance(self.http,spec,job,record)
        from .mobility_datacenter_sources import SOURCES as md_sources, body_spec as md_body_spec
        if spec.source_id in md_sources:
            spec = md_body_spec(spec, record.url)
            if spec.source_id == "federal_register_transport":
                from .mobility_datacenter_body import public_inspection_body
                return await public_inspection_body(self.http, spec, job, record)
            if spec.source_id == "techcrunch_transportation":
                from .nuclear_health_body import wordpress_body
                return await wordpress_body(self.http, spec, job, record)
            if urlsplit(record.url).path.lower().endswith(".pdf"):
                from .fintech_body import document_body
                return await document_body(self.http, spec, record)
        from .nuclear_health_sources import SOURCES as nh_sources, body_spec as nh_body_spec
        if spec.source_id in nh_sources:
            spec = nh_body_spec(spec, record.url)
            if job.message.raw_payload.get("qm_story_id"):
                from .nuclear_health_body import moderna_body
                return await moderna_body(self.http,spec,job,record)
            if (spec.source_id in {"acla_news","tem_customer_news"}
                    and job.message.raw_payload.get("publisher_article_id")):
                from .nuclear_health_body import wordpress_body
                return await wordpress_body(self.http,spec,job,record)
        from .fly_sources import SOURCES as fly_sources, body_spec as fly_body_spec
        if spec.source_id in fly_sources:
            spec = fly_body_spec(spec, record.url)
            from .fly_body import is_document
            if is_document(spec, record.url):
                from .fintech_body import document_body
                return await document_body(self.http, spec, record)
        if (spec.source_id in {"nasa_2026_releases", "faa_press_releases"}
                and job.message.raw_payload.get("native_article_url") == record.url
                and job.message.raw_payload.get("native_html")):
            from .fly_body import native_body
            return await native_body(job, record)
        from .hims_sources import SOURCES as hims_sources,body_spec as hims_body_spec
        if spec.source_id in hims_sources:
            spec=hims_body_spec(spec,record.url)
        from .space_sources import SOURCES as space_sources, body_spec as space_body_spec
        if spec.source_id in space_sources:
            spec = space_body_spec(spec, record.url)
            if spec.source_id == "fcc_space_filings":
                from .space_body import fcc_body
                return await fcc_body(self.http, spec, job, record)
            if spec.domain == "satelliteconnecteurope.com":
                from .space_body import sce_body
                return await sce_body(self.http,spec,job,record)
        from .aviation_sources import SOURCES as aviation_sources, body_spec as aviation_body_spec
        if spec.source_id in aviation_sources:
            spec = aviation_body_spec(spec, record.url)
            if urlsplit(record.url).hostname == "www.anduril.com":
                from .aviation_body import anduril_body
                return await anduril_body(self.http, spec, job, record)
        from .quantum_sources import SOURCES as quantum_sources, body_spec
        if spec.source_id in quantum_sources:
            spec = body_spec(spec, record.url)
        if spec.source_id == 'enterprise_apps_official_rss' and urlsplit(record.url).hostname == 'newsroom.workday.com':
            from dataclasses import replace
            spec = replace(spec, route='sg-standard-1')
        if spec.source_id=='exchange_infrastructure_press' and urlsplit(record.url).hostname=='ir.theice.com':
            from dataclasses import replace
            spec=replace(spec,route='us-standard-5')
        if not spec.accepts(record.url):
            raise ValueError("technology_body_host_not_approved")
        if spec.source_id == 'cftc_trading_rules':
            from .fintech_body import filing_body
            return await filing_body(self.http,spec,job,record)
        if spec.source_id=='occ_newsroom' and urlsplit(record.url).path.lower().endswith('.pdf'):
            from .fintech_body import document_body
            return await document_body(self.http,spec,record)
        if (spec.source_id in {'sbcamericas_prediction_markets','unchained_crypto','frontier_ai_labs'}
            and job.message.raw_payload.get('native_article_url') == record.url
            and job.message.raw_payload.get('native_html')):
            from html import escape
            raw='<article><h1>'+escape(job.message.title)+'</h1>'+job.message.raw_payload['native_html']+'</article>'
            info=await asyncio.to_thread(inspect_html,raw,record.url,job.message.title)
            candidate,outcome,_=choose_candidate(info,job.message.title)
            if candidate and outcome in {'FULL','SHORT_FULL'}:
                return MediaExtractionResult(record=record,content=candidate.text,final_url=record.url,
                    extraction_method='publisher_native_http' if spec.source_id=='frontier_ai_labs' else 'fintech_native_rss',
                    diagnostics={'outcome':outcome,
                    'body_source':'google_latest_api' if spec.source_id=='frontier_ai_labs' else 'publisher_content_encoded',
                    'candidate_summary':[candidate.summary()]})
        native_headers = conditional_headers(record.url)
        if spec.source_id == "fierce_network_d2d":
            from .space_http import fierce_headers
            native_headers = {**native_headers, **await fierce_headers(self.http, spec)}
        capture = await self.http.fetch(record.url, spec, headers=native_headers)
        if spec.source_id=='spglobal_metals_mining' and capture.status in {401,403}:
            from dataclasses import replace
            capture=await self.http.fetch(record.url,replace(spec,transport='browser'))
        if capture.status in {403,429} and spec.source_id=='thedefiant_fintech_regulation':
            # Read-only article POST; paid-access schema still gates acceptance.
            capture=await self.http.fetch(record.url,spec,method='POST')
        cached = REVALIDATION.get() or {}
        if (
            capture.status == 304
            and cached.get("content")
            and cached.get("outcome") in {"FULL", "SHORT_FULL"}
        ):
            return MediaExtractionResult(
                record=record,
                content=clean_text(cached["content"], capture.url),
                final_url=capture.url,
                http_status=304,
                extraction_method="http_not_modified",
                diagnostics={
                    "outcome": cached["outcome"],
                    "http_not_modified": clean_text(cached["content"], capture.url) == cached["content"],
                    "body_acquired_at": cached.get("acquired_at"),
                    "validators": cached.get("validators", {}),
                },
            )
        if capture.status == 304:
            capture = await self.http.fetch(record.url, spec)
        if capture.status != 200:
            return MediaExtractionResult(
                record=record,
                http_status=capture.status,
                final_url=capture.url,
                reason=f"technology_http_{capture.status}",
                attempts=[
                    FetchAttempt(
                        url=record.url,
                        phase="direct",
                        status_code=capture.status,
                        request_started_at=getattr(capture, "request_started_at", None),
                        latency_ms=getattr(capture,"latency_ms",None),
                        reason=f"http_{capture.status}",
                        retry_after_seconds=retry_after(capture.headers.get("retry-after")),
                    )
                ],
                diagnostics={"outcome": "UNAVAILABLE", "body_source": "technology_http"},
            )
        if spec.source_id == "ferc_news":
            from .mobility_datacenter_body import ferc_document_body
            document_result = await ferc_document_body(self.http, spec, record, capture.text)
            if document_result is not None:
                return document_result
        inspector=inspect_html
        if spec.source_id in {"genomeweb_news","nucnet_news","interfax_rosatom","cms_medicare_coverage","leu_nuclear_partners","ntra_customer_news"}:
            from functools import partial
            from .nuclear_health_body import inspect_nuclear_health
            inspector = partial(inspect_nuclear_health,spec)
        if spec.source_id == "nasaspaceflight_news":
            from .fly_body import inspect_nsf
            inspector = inspect_nsf
        if spec.source_id == "fly_commercial_newsrooms" and spec.domain == "news.northropgrumman.com":
            from .fly_body import inspect_northrop
            inspector = inspect_northrop
        if spec.source_id=="hunterbrook_hims":
            from .hims_body import inspect_hunter
            inspector=inspect_hunter
        if spec.source_id == "lightreading_satellite":
            from .space_inspection import inspect_lightreading
            inspector = inspect_lightreading
        if urlsplit(record.url).hostname in {"www.stellantis.com","stellantis.com"} and spec.source_id=='achr_related_newsrooms':
            from .aviation_body import inspect_stellantis
            inspector=inspect_stellantis
        if spec.source_id=='ash_cullinan':
            from .biopharma_body import inspect_ash
            inspector=inspect_ash
        if spec.source_id in {'rg_prediction_markets','ledgerinsights_news'}:
            from functools import partial
            from .fintech_body import inspect_article
            inspector=partial(inspect_article,spec)
        extraction_started=time.monotonic()
        info = await asyncio.to_thread(
            inspector,
            capture.text,
            record.url,
            job.message.title,
            strategy_parameters={
                "body_xpath": [
                    '//*[@itemprop="articleBody"]',
                    '//*[contains(concat(" ",normalize-space(@class)," ")," entry-content ")]',
                    '//*[contains(concat(" ",normalize-space(@class)," "),'
                    '" single-post-content ")]',
                ]
            },
        )
        if ((spec.source_id=='theblock_crypto' and job.message.raw_payload.get('publisher_pro'))
                or job.message.raw_payload.get('publisher_subscription')):
            info.subscription_article=True
        # A public session has no paid entitlement; previews retain their access reason.
        if info.subscription_article:
            info.access_reason = "subscription_required"
        if spec.source_id == "genomeweb_news" and job.message.raw_payload.get("publisher_access") in {"digital","registration-required","premium"}:
            info.access_reason="subscription_required"
            info.subscription_article=True
        if spec.source_id == "cms_newsroom" and job.message.publication_time_basis == "DATE":
            info.publisher_published_at=None
        if spec.source_id in {"aur_partner_news", "apld_customer_news"}:
            stamp = info.publisher_published_at
            # Q4 local-clock JSON-LD disagrees with the public list by an hour;
            # no timezone conversion is asserted until publisher evidence resolves it.
            if job.message.raw_payload.get("provider_version") or (stamp and "T00:00:00" in stamp):
                info.publisher_published_at = None
        publisher_title = None
        if spec.domain == "siliconangle.com" and not title_match(
            info.headline, job.message.title or ""
        ):
            # This publisher sometimes revises its headline before its RSS cache.
            # Accept that revision only with the exact canonical URL, article type,
            # and original publication instant; an unrelated page cannot qualify.
            doc = html.fromstring(capture.text)
            titles = doc.xpath('//meta[@property="og:title"]/@content')
            dates = doc.xpath('//meta[@property="article:published_time"]/@content')
            article_type = doc.xpath('//meta[@property="og:type"]/@content')
            try:
                stamp = datetime.fromisoformat(dates[0].replace("Z", "+00:00")) if dates else None
            except ValueError:
                stamp = None
            if (
                titles
                and stamp
                and stamp.tzinfo
                and article_type == ["article"]
                and doc.xpath(
                    '//*[contains(concat(" ",normalize-space(@class)," ")," single-post-content ")]'
                )
                and spec.accepts(info.canonical)
                and urlsplit(info.canonical).path.rstrip("/")
                == urlsplit(record.url).path.rstrip("/")
                and stamp == job.message.published_at
            ):
                publisher_title = titles[0].removesuffix(" - SiliconANGLE")
                info.headline = publisher_title
                info.canonical_article_match = True
                info.page_kind = "article"
                info.publisher_published_at = stamp.isoformat()
        candidate, outcome, reason = choose_candidate(info, job.message.title)
        # Wisk serializes a civil release date as midnight UTC in JSON-LD.
        # It does not establish an actual publication instant.
        if (
            spec.source_id == "achr_related_newsrooms"
            and spec.domain == "wisk.aero"
            and job.message.publication_time_basis == "DATE"
        ):
            info.publisher_published_at = None
        return MediaExtractionResult(
            record=record,
            content=candidate.text if candidate else None,
            final_url=capture.url,
            http_status=200,
            extraction_method="technology_public_http",
            reason=None if candidate else reason,
            attempts=[
                FetchAttempt(
                    url=record.url,
                    phase="direct",
                    status_code=200,
                    request_started_at=getattr(capture, "request_started_at", None),
                        latency_ms=getattr(capture,"latency_ms",None),
                    reason=None if candidate else reason,
                )
            ],
            diagnostics={
                "outcome": outcome,
                "body_source": "technology_public_http",
                "http_route": spec.route,
                "pipeline_version": "technology_public_v1",
                "stage_timings": ([{"phase":"technology_http","elapsed_ms":capture.latency_ms}] if getattr(capture,"latency_ms",None) is not None else []) +
                    [{"phase":"extraction","elapsed_ms":int((time.monotonic()-extraction_started)*1000)}],
                "publisher_published_at": info.publisher_published_at,
                "publisher_title": publisher_title,
                "validators": {
                    k: v for k, v in capture.headers.items() if k in {"etag", "last-modified"}
                },
                "candidate_summary": [candidate.summary()] if candidate else [],
            },
        )
