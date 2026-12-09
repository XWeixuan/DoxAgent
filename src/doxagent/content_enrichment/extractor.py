"""Long-lived extraction engine with process-global concurrency and domain pacing."""

from __future__ import annotations

import asyncio
from pathlib import Path

from doxagent.content_enrichment.browser import PublisherBrowser
from doxagent.content_enrichment.managed import SiteAccessBrowserReader, SiteAccessTransport
from doxagent.content_enrichment.pipeline import ArticlePipeline
from doxagent.content_enrichment.transport import PublicTransport, browser_session_factory
from doxagent.monitoring.media_enrichment import (
    AsyncSessionLike,
    DomainFetchController,
    Extractor,
    MediaEnrichmentRecord,
    MediaExtractionResult,
    SessionFactory,
    _default_extractor,
    _default_session_factory,
    extract_media_record,
)
from doxagent.site_strategy.client import SiteAccessClient


class SharedContentExtractor:
    def __init__(
        self,
        *,
        concurrency: int = 8,
        session_factory: SessionFactory | None = None,
        extractor: Extractor | None = None,
        pipeline_enabled: bool = True,
        browser_enabled: bool = False,
        browser_headless: bool = True,
        browser_channel: str | None = None,
        browser_cdp_url: str | None = None,
        identity_dir: Path | None = None,
        authenticated_hosts: set[str] | None = None,
        disabled_hosts: set[str] | None = None,
        trusted_proxy_dns: bool = False,
        proxy_url: str | None = None,
        site_access_client: SiteAccessClient | None = None,
        close_site_access_client: bool = False,
    ) -> None:
        from doxagent.message_bus_v2.execution_capacity import ENABLED
        self._semaphore = asyncio.Semaphore(max(1, min(128, concurrency)))
        self._controller = DomainFetchController(public_concurrency=16 if ENABLED else None,
            role='body' if ENABLED else None)
        self._session_factory = session_factory or (
            browser_session_factory(proxy_url)
            if pipeline_enabled and extractor is None
            else _default_session_factory()
        )
        self._extractor = extractor or _default_extractor()
        self._reader_fallback = extractor is None
        self._session_context: AsyncSessionLike | None = None
        self._session: AsyncSessionLike | None = None
        self._session_lock = asyncio.Lock()
        self._pipeline_enabled = pipeline_enabled and extractor is None
        self._pipeline: ArticlePipeline | None = None
        self._managed_pipeline: ArticlePipeline | None = None
        from .google_access import GooglePublicAccess
        self._google_access = GooglePublicAccess(trusted_proxy_dns=trusted_proxy_dns)
        self._site_access_client = site_access_client
        self._close_site_access_client = close_site_access_client
        self._disabled_hosts = disabled_hosts or set()
        self._trusted_proxy_dns = trusted_proxy_dns
        self._browser = (
            PublisherBrowser(
                headless=browser_headless,
                channel=browser_channel,
                cdp_url=browser_cdp_url,
                identity_dir=identity_dir,
                authenticated_hosts=authenticated_hosts,
                trusted_proxy_dns=trusted_proxy_dns,
                pause_on_pressure=True,
                proxy_url=proxy_url,
            )
            if browser_enabled
            else None
        )

    @property
    def domain_controller(self) -> DomainFetchController:
        return self._controller

    async def start(self) -> None:
        if self._session is not None:
            return
        async with self._session_lock:
            if self._session is None:
                self._session_context = self._session_factory()
                self._session = await self._session_context.__aenter__()
                self._pipeline = ArticlePipeline(
                    PublicTransport(
                        self._session, self._controller, trusted_proxy_dns=self._trusted_proxy_dns
                    ),
                    browser=self._browser,
                    disabled_hosts=self._disabled_hosts,
                    google_access=self._google_access,
                )
                if self._site_access_client is not None:
                    managed_transport = SiteAccessTransport(self._site_access_client)
                    self._managed_pipeline = ArticlePipeline(
                        managed_transport,  # type: ignore[arg-type]
                        browser=SiteAccessBrowserReader(
                            self._site_access_client,
                            managed_transport,
                        ),
                        site_client=self._site_access_client,
                        disabled_hosts=self._disabled_hosts,
                        pipeline_version="body_v2.2",
                        google_access=self._google_access,
                    )

    async def close(self) -> None:
        if getattr(self, "_premium_http", None) is not None:
            await self._premium_http.close()
        await self._google_access.close()
        if self._browser:
            await self._browser.close()
        if self._close_site_access_client and self._site_access_client is not None:
            await self._site_access_client.close()
        async with self._session_lock:
            if self._session is not None:
                assert self._session_context is not None
                await self._session_context.__aexit__(None, None, None)
                self._session = None
                self._session_context = None

    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        return await self.extract_version(record, "body_v2.1")

    async def extract_version(
        self,
        record: MediaEnrichmentRecord,
        version: str | None,
    ) -> MediaExtractionResult:
        if version not in {None, "body_v2.1", "body_v2.2"}:
            return MediaExtractionResult(
                record=record,
                reason="pipeline_version_unavailable",
                diagnostics={"pipeline_version": version, "stage": "intake"},
            )
        if record.source_id=='bloomberg_massive':
            from doxagent.message_bus_v2.newswire_sources import bloomberg_body_limitation
            limitation=bloomberg_body_limitation(record.fetch_url or '')
            if limitation:
                return MediaExtractionResult(record=record,reason=limitation,
                    diagnostics={'outcome':'PARTIAL','reason_code':limitation})
        await self.start()
        async with self._semaphore:
            assert self._session is not None
            from urllib.parse import urlparse

            if record.source_id in {"the_information_massive", "financial_times_massive"}:
                from curl_cffi.requests.exceptions import RequestException
                from doxagent.message_bus_v2.premium_publishers import public_body
                from doxagent.message_bus_v2.technology_sources import TechnologyHttp

                if getattr(self, "_premium_http", None) is None:
                    self._premium_http = TechnologyHttp(purpose="BODY")
                try:
                    public = await public_body(self._premium_http, record)
                except (TimeoutError, OSError, RequestException):
                    public = None
                if (public and public.succeeded
                        and public.diagnostics.get("outcome") in {"FULL", "SHORT_FULL"}):
                    return public
                if (self._pipeline_enabled and self._managed_pipeline is not None
                        and urlparse(record.fetch_url or "").hostname not in self._disabled_hosts):
                    from dataclasses import replace

                    managed = await self._managed_pipeline.extract(record)
                    return replace(managed, diagnostics={
                        **managed.diagnostics,
                        "public_http_status": public.http_status if public else None,
                        "public_http_reason": public.reason if public else "transport_error",
                    })
                return public or MediaExtractionResult(
                    record=record, reason="subscriber_identity_unavailable",
                    diagnostics={"outcome": "UNAVAILABLE"})
            thelec_public = (record.source_id == 'thelec_semiconductors_rss'
                and urlparse(record.fetch_url or '').hostname in {'thelec.kr','www.thelec.kr'})
            if ((record.source_id and record.source_id.endswith("_massive")
                    and record.source_id != "bloomberg_massive" or record.source_id == "synoptic_prnewswire" or thelec_public)
                    and self._pipeline is not None):
                if (record.source_id in {'businesswire_massive','prnewswire_massive','tmx_newsfile_massive','synoptic_prnewswire'}
                        and version == 'body_v2.2' and self._pipeline_enabled
                        and self._managed_pipeline is not None
                        and urlparse(record.fetch_url or '').hostname not in self._disabled_hosts):
                    # These restored publisher policies own their HTTP/browser
                    # cascade. Other working wires retain their public routes.
                    if record.source_id == "synoptic_prnewswire":
                        from dataclasses import replace
                        # Same publisher, reuse its existing governed access policy.
                        result = await self._managed_pipeline.extract(replace(record, source_id="prnewswire_massive"))
                        return replace(result, record=record, diagnostics={**result.diagnostics,
                            "reused_source_policy": "prnewswire_massive"})
                    return await self._managed_pipeline.extract(record)
                # These public sources use the same body/quality pipeline,
                # without borrowing browser identities from existing subscriptions.
                from .transport import PUBLIC_PROXY
                from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
                route = {"globenewswire_massive": "tr-standard-1", "access_newswire_massive": "us-standard-5",
                         "thelec_semiconductors_rss": "sg-standard-1"}.get(record.source_id)
                token = PUBLIC_PROXY.set(HTTP_EGRESSES[route] if route else None)
                try:
                    return await self._pipeline.extract(record)
                finally:
                    PUBLIC_PROXY.reset(token)
            if record.source_id == "bloomberg_massive":
                if (self._pipeline_enabled and self._managed_pipeline is not None
                        and urlparse(record.fetch_url or "").hostname not in self._disabled_hosts):
                    return await self._managed_pipeline.extract(record)
                return MediaExtractionResult(record=record, reason="site_access_unavailable",
                    diagnostics={"outcome": "UNAVAILABLE", "access_path": "publisher_identity_browser"})
            if (
                version == "body_v2.2"
                and self._pipeline_enabled
                and self._managed_pipeline is not None
                and urlparse(record.fetch_url or "").hostname not in self._disabled_hosts
            ):
                return await self._managed_pipeline.extract(record)
            if (
                version == "body_v2.1"
                and self._pipeline_enabled
                and self._pipeline is not None
                and urlparse(record.fetch_url or "").hostname not in self._disabled_hosts
            ):
                return await self._pipeline.extract(record)
            return await extract_media_record(
                record,
                self._session,
                self._extractor,
                fetch_controller=self._controller,
                enable_reader_fallback=self._reader_fallback,
            )


__all__ = ["SharedContentExtractor"]
