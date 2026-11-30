"""SourceAdapter registry, dynamic loader and six built-in provider adapters."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx

from doxagent.crawler_plane.schema import (
    CrawlerExecutionRequest,
    CrawlerExecutionStatus,
    NetworkMode,
)
from doxagent.crawler_plane.service import CrawlerPlaneService
from doxagent.message_bus_v2.ctee import CteeSemiconductorAdapter
from doxagent.message_bus_v2.ibkr_news import IbkrNewsAdapter
from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter, SharedFeedAdapter
from doxagent.message_bus_v2.market_sources import GlobeNewswireSearchAdapter, MarketTickerAdapter
from doxagent.message_bus_v2.news_adapters import (
    GoogleNewsSearchRssAdapter,
    ReutersSiteSearchAdapter,
    YahooFinanceNewsAdapter,
)
from doxagent.message_bus_v2.schema import (
    AcquisitionFailure,
    JsonObject,
    PollContext,
    PollResult,
    RawMessageInput,
    SharedPollContext,
    SourceAdapter,
    canonical_json,
    sha256_text,
    utc_now,
)
from doxagent.settings import DoxAgentSettings


class AdapterLoadError(RuntimeError):
    pass


class CrawlerAdapterExecutionError(RuntimeError):
    def __init__(self, execution_id: str, message: str) -> None:
        super().__init__(message)
        self.crawler_execution_id = execution_id


class AdapterRegistry:
    """Resolve built-ins or O4-managed adapter scripts.

    Dynamic refs use ``file:<relative.py>:<factory>``. The path must remain under
    ``adapter_root``. Executing that code is intentional: O4 is the authorized
    source implementer, while traversal outside the managed root is rejected.
    """

    def __init__(
        self,
        settings: DoxAgentSettings,
        *,
        adapter_root: str | Path,
        client: httpx.AsyncClient | None = None,
        crawler_plane: CrawlerPlaneService | None = None,
    ) -> None:
        self.settings = settings
        self.adapter_root = Path(adapter_root).resolve()
        from .publisher_http import PublisherHttpx
        self.client = client or PublisherHttpx(timeout=settings.tool_http_timeout_seconds,trust_env=False)
        from .poll_trace import install

        install(self.client)
        self._owns_client = client is None
        # Google direct intermittently returns 429 for both RSS and wrappers.
        # A separate fixed route leaves other publishers' clients untouched.
        from .http_routes import HTTP_EGRESSES
        self._google_client = (
            PublisherHttpx(timeout=settings.tool_http_timeout_seconds, trust_env=False,
                           proxy=HTTP_EGRESSES['sg-standard-1'])
            if client is None else client
        )
        self.crawler_plane = crawler_plane
        self._builtins: dict[str, SourceAdapter] = {
            "benzinga_news": BenzingaNewsAdapter(settings, self.client),
            "finnhub_company_news": FinnhubCompanyNewsAdapter(settings, self.client),
            "stocktwits_messages": StocktwitsMessagesAdapter(settings, self.client),
            "tikhub_x_search": TikHubXSearchAdapter(settings, self.client),
            "tikhub_x_user_posts": TikHubXUserPostsAdapter(settings, self.client),
            "newswire_rss": NewswireRSSAdapter(settings, self.client),
            "yahoo_finance_news": YahooFinanceNewsAdapter(
                settings,
                self.client,
                browser=crawler_plane.browser if crawler_plane is not None else None,
            ),
            "ibkr_news": IbkrNewsAdapter(settings),
            "reuters_site_search": ReutersSiteSearchAdapter(
                crawler_plane.browser if crawler_plane is not None else None,
                self.client,
            ),
            "google_news_search_rss": GoogleNewsSearchRssAdapter(settings, self._google_client),
            "ctee_semiconductor": CteeSemiconductorAdapter(
                crawler_plane.browser if crawler_plane is not None else None
            ),
            "barrons_ticker_news": IndustryListingAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "barrons"
            ),
            "trendforce_news": IndustryListingAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "trendforce_news"
            ),
            "trendforce_press_releases": IndustryListingAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "trendforce_press"
            ),
            "digitimes_semiconductors": IndustryListingAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "digitimes"
            ),
            "huggingnews_rss": SharedFeedAdapter(self.client, "HuggingNews"),
            "tomshardware_rss": SharedFeedAdapter(self.client, "Tom's Hardware"),
            "thelec_semiconductors_rss": SharedFeedAdapter(self.client, "The Elec"),
            "etnews_rss": SharedFeedAdapter(self.client, "ETNews"),
            "digitimes_tw_rss": SharedFeedAdapter(self.client, "DIGITIMES Taiwan"),
            "investorshub_ticker_news": MarketTickerAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "investorshub"
            ),
            "investing_ticker_news": MarketTickerAdapter(
                crawler_plane.browser if crawler_plane is not None else None, "investing"
            ),
            "globenewswire_search": GlobeNewswireSearchAdapter(
                crawler_plane.browser if crawler_plane is not None else None, self.client
            ),
            "globenewswire_semiconductors_rss": SharedFeedAdapter(
                self.client,
                "GlobeNewswire",
                browser=crawler_plane.browser if crawler_plane is not None else None,
            ),
        }
        from .x_official import StreamOnlyAdapter
        self._builtins["x_official_stream@1"] = StreamOnlyAdapter()
        self._dynamic_cache: dict[tuple[str, int], SourceAdapter] = {}
        from .corporate_ir.adapter import CorporateIrAdapter

        from .newswire_sources import NewswireAdapter
        self._builtins["newswire_massive@1"] = NewswireAdapter()
        self._builtins["corporate_ir@1"] = CorporateIrAdapter()
        from .defense_sources import DefenseAdapter

        self._builtins["defense_public@1"] = DefenseAdapter()
        from .sec_edgar.adapter import SecEdgarAdapter

        self._builtins["sec_edgar@1"] = SecEdgarAdapter()
        from .technology_sources import TechnologyAdapter

        self._builtins["technology_public@1"] = TechnologyAdapter()
        self._builtins["corporate_ir@1"].listing_http = self._builtins["technology_public@1"].http
        from .thefly_source import TheFlyAdapter

        self._builtins["thefly_public@1"] = TheFlyAdapter(self._builtins["technology_public@1"].http)
        from .energy_sources import EnergyAdapter

        self._builtins["energy_public@1"] = EnergyAdapter(self._builtins["technology_public@1"].http)
        from .public_listing import ListingAdapter

        self._listing_adapters = {
            key: ListingAdapter(self._builtins[key], self._builtins["technology_public@1"].http)
            for key in ("technology_public@1", "energy_public@1", "defense_public@1",
                        "huggingnews_rss", "tomshardware_rss", "thelec_semiconductors_rss",
                        "etnews_rss", "newswire_rss")
        }

    def set_streaming_bindings(self, binding_ids):
        self._builtins['ibkr_news']._active_bindings = set(binding_ids)

    async def close(self) -> None:
        for adapter in self._builtins.values():
            if isinstance(adapter, (SharedFeedAdapter, IndustryListingAdapter)):
                await adapter.close()
        newswire = self._builtins['newswire_rss']
        if getattr(newswire, '_bloom_clients', None):
            await newswire._bloom_clients.close()
        for client in newswire._route_clients.values():
            await client.aclose()
        await self._builtins["newswire_massive@1"].close()
        await self._builtins["corporate_ir@1"].close()
        await self._builtins["defense_public@1"].close()
        await self._builtins["sec_edgar@1"].close()
        await self._builtins["energy_public@1"].close()
        await self._builtins["technology_public@1"].close()
        ibkr = self._builtins.get("ibkr_news")
        close = getattr(ibkr, "close", None)
        if callable(close):
            import inspect

            result = close()
            if inspect.isawaitable(result):
                await result
        if self._owns_client:
            await self._google_client.aclose()
            await self.client.aclose()

    def resolve(self, adapter_ref: str, *, source_version: int) -> SourceAdapter:
        if adapter_ref == "site:auto":
            if self.crawler_plane is None or self.crawler_plane.site_access_client is None:
                raise AdapterLoadError("Site Strategy crawler selection is unavailable")
            return SiteStrategyCrawlerAdapter(self)
        if adapter_ref.startswith("crawler:"):
            if self.crawler_plane is None:
                raise AdapterLoadError("Crawler Plane is unavailable")
            crawler_id = adapter_ref.removeprefix("crawler:").strip()
            if not crawler_id:
                raise AdapterLoadError("crawler adapter_ref requires a crawler_id")
            return CrawlerSourceAdapter(self.crawler_plane, crawler_id)
        if adapter_ref.startswith("builtin:"):
            key = adapter_ref.removeprefix("builtin:")
            try:
                return self._listing_adapters.get(key, self._builtins[key])
            except KeyError as exc:
                raise AdapterLoadError(f"unknown builtin adapter: {key}") from exc
        cache_key = (adapter_ref, source_version)
        cached = self._dynamic_cache.get(cache_key)
        if cached is not None:
            return cached
        adapter = self._load_dynamic(adapter_ref)
        self._dynamic_cache[cache_key] = adapter
        return adapter

    def _load_dynamic(self, adapter_ref: str) -> SourceAdapter:
        if not adapter_ref.startswith("file:"):
            raise AdapterLoadError("adapter_ref must use builtin: or file:")
        remainder = adapter_ref.removeprefix("file:")
        try:
            relative_path, factory_name = remainder.rsplit(":", 1)
        except ValueError as exc:
            raise AdapterLoadError("dynamic adapter_ref must be file:<path.py>:<factory>") from exc
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", factory_name):
            raise AdapterLoadError("dynamic adapter factory name is invalid")
        candidate = (self.adapter_root / relative_path).resolve()
        if candidate != self.adapter_root and self.adapter_root not in candidate.parents:
            raise AdapterLoadError("dynamic adapter path escapes the configured adapter root")
        if candidate.suffix != ".py" or not candidate.is_file():
            raise AdapterLoadError(f"dynamic adapter script not found: {relative_path}")
        module = self._load_module(candidate)
        factory = getattr(module, factory_name, None)
        if factory is None or not callable(factory):
            raise AdapterLoadError(f"dynamic adapter factory not found: {factory_name}")
        parameters = inspect.signature(factory).parameters
        kwargs: dict[str, object] = {}
        if "settings" in parameters:
            kwargs["settings"] = self.settings
        if "client" in parameters:
            kwargs["client"] = self.client
        adapter = factory(**kwargs)
        if not isinstance(adapter, SourceAdapter):
            raise AdapterLoadError("dynamic adapter does not implement async poll(PollContext)")
        return adapter

    @staticmethod
    def _load_module(path: Path) -> ModuleType:
        name = f"doxagent_message_bus_v2_dynamic_{sha256_text(str(path))[:16]}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise AdapterLoadError(f"cannot load dynamic adapter module: {path.name}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class CrawlerSourceAdapter:
    """Bridge a Crawler Plane execution into the Message Bus poll contract."""

    def __init__(self, service: CrawlerPlaneService, crawler_id: str) -> None:
        self.service = service
        self.crawler_id = crawler_id

    async def poll(self, context: PollContext) -> PollResult:
        execution = await self.service.execute(
            CrawlerExecutionRequest(
                crawler_id=self.crawler_id,
                ticker=context.ticker,
                binding_id=context.binding.binding_id,
                source_id=context.source.source_id,
                source_parameters=context.binding.source_parameters,
                poll_run_id=context.poll_run_id,
                network_mode=NetworkMode.RECORD,
            ),
            request_permit=context.request_permit,
        )
        if execution.status not in {
            CrawlerExecutionStatus.SUCCEEDED,
            CrawlerExecutionStatus.PARTIAL,
        }:
            marker = "site_access_deferred:"
            if marker in (execution.error_message or ""):
                value = (execution.error_message or "").split(marker, 1)[1].split()[0]
                retry_at = None
                if value:
                    try:
                        retry_at = datetime.fromisoformat(value)
                    except ValueError:
                        retry_at = None
                return PollResult(
                    window_done=False,
                    site_access_deferred=True,
                    site_access_retry_not_before=retry_at,
                    acquisition_metadata={
                        "crawler_execution_id": execution.execution_id,
                        "site_access_deferred": True,
                    },
                )
            raise CrawlerAdapterExecutionError(
                execution.execution_id,
                f"Crawler Plane execution {execution.execution_id} failed: "
                f"{execution.error_code}: {execution.error_message}",
            )
        messages = [
            RawMessageInput(
                external_id=item.external_id,
                source_item_key=item.external_id,
                title=item.title,
                body=item.body,
                source=item.source,
                publisher_name=item.source,
                url=item.url,
                published_at=item.published_at,
                publication_time_basis=str(
                    item.metadata.get("publication_time_basis")
                    or (
                        "DATE"
                        if item.metadata.get("publication_time_precision") == "day"
                        else "EXACT"
                    )
                ),
                raw_payload=item.model_dump(mode="json"),
                metadata={
                    **item.metadata,
                    "crawler_id": execution.crawler_id,
                    "crawler_version": execution.crawler_version,
                    "crawler_execution_id": execution.execution_id,
                    "poll_run_id": execution.poll_run_id,
                    "raw_artifact_ref": item.raw_artifact_ref,
                },
            )
            for item in execution.observations
        ]
        failures = [
            AcquisitionFailure(
                source_id=context.source.source_id,
                binding_id=context.binding.binding_id,
                ticker=context.ticker,
                error_code=f"crawler_item_{item.error_code}",
                error_message=item.error_message,
                raw_hash=sha256_text(
                    canonical_json(
                        {
                            "crawler_id": execution.crawler_id,
                            "item_key": item.item_key,
                            "stage": item.stage,
                            "url": item.url,
                            "error_code": item.error_code,
                            "retry_payload": item.retry_payload,
                        }
                    )
                ),
                original_payload={
                    "crawler_execution_id": execution.execution_id,
                    "crawler_id": execution.crawler_id,
                    "crawler_version": execution.crawler_version,
                    "item_key": item.item_key,
                    "stage": item.stage,
                    "url": item.url,
                    "retryable": item.retryable,
                    "retry_payload": item.retry_payload,
                    "artifact_refs": item.artifact_refs,
                },
            )
            for item in execution.item_failures
        ]
        return PollResult(
            messages=messages,
            failures=failures,
            next_checkpoint=context.checkpoint,
            acquisition_metadata={
                "poll_run_id": execution.poll_run_id,
                "crawler_execution_id": execution.execution_id,
                "crawler_id": execution.crawler_id,
                "crawler_version": execution.crawler_version,
                "crawler_artifact_refs": execution.artifact_refs,
                "crawler_status": execution.status.value,
                "crawler_content_digest": execution.crawler_content_digest,
                "crawler_retry_keys": execution.retry_keys,
            },
        )


class SiteStrategyCrawlerAdapter:
    """Resolve a listing URL to a governed crawler reference at poll time."""

    BUILTIN_REFS = {
        "builtin:yahoo_page@1": "yahoo_finance_news",
        "builtin:reuters_search@1": "reuters_site_search",
        "builtin:barrons_ticker@1": "barrons_ticker_news",
        "builtin:trendforce_listings@1": "trendforce_news",
        "builtin:digitimes_semiconductors@1": "digitimes_semiconductors",
        "builtin:investorshub_ticker@1": "investorshub_ticker_news",
        "builtin:investing_ticker@1": "investing_ticker_news",
        "builtin:globenewswire_search@1": "globenewswire_search",
    }

    def __init__(self, registry: AdapterRegistry) -> None:
        self.registry = registry

    async def poll(self, context: PollContext) -> PollResult:
        url = next(
            (
                str(context.binding.source_parameters[key])
                for key in ("listing_url", "url", "base_url")
                if context.binding.source_parameters.get(key)
            ),
            "",
        )
        if not url and context.source.entry_url:
            url = context.source.entry_url.replace("{ticker}", context.ticker.lower())
        if not url:
            raise AdapterLoadError("site:auto requires listing_url, url or base_url")
        assert self.registry.crawler_plane is not None
        assert self.registry.crawler_plane.site_access_client is not None
        resolved = await self.registry.crawler_plane.site_access_client.resolve(url)
        if resolved.crawler is None:
            raise AdapterLoadError(f"site {resolved.site_id} has no crawler strategy")
        reference = resolved.crawler.ref
        if reference.startswith("crawler:"):
            adapter: SourceAdapter = CrawlerSourceAdapter(
                self.registry.crawler_plane, reference.removeprefix("crawler:")
            )
        else:
            builtin = self.BUILTIN_REFS.get(reference)
            if builtin is None:
                raise AdapterLoadError(f"unsupported builtin crawler strategy: {reference}")
            adapter = self.registry._builtins[builtin]
        result = await adapter.poll(context)
        return result.model_copy(
            update={
                "acquisition_metadata": {
                    **result.acquisition_metadata,
                    "site_id": resolved.site_id,
                    "site_strategy_revision": resolved.strategy_revision,
                    "site_crawler_ref": reference,
                }
            }
        )

    async def poll_shared(self, context: SharedPollContext) -> PollResult:
        if not context.source.entry_url:
            raise AdapterLoadError("site:auto shared source requires entry_url")
        assert self.registry.crawler_plane is not None
        assert self.registry.crawler_plane.site_access_client is not None
        resolved = await self.registry.crawler_plane.site_access_client.resolve(
            context.source.entry_url
        )
        if resolved.crawler is None:
            raise AdapterLoadError(f"site {resolved.site_id} has no crawler strategy")
        builtin = self.BUILTIN_REFS.get(resolved.crawler.ref)
        if (resolved.crawler.ref == "builtin:trendforce_listings@1"
                and context.source.source_id == "trendforce_press_releases"):
            # Both columns share a Site recipe, but Press has a lighter HTTP entry.
            builtin = "trendforce_press_releases"
        if builtin is None:
            raise AdapterLoadError(
                f"unsupported shared builtin crawler strategy: {resolved.crawler.ref}"
            )
        adapter = self.registry._builtins[builtin]
        shared_poll = getattr(adapter, "poll_shared", None)
        if not callable(shared_poll):
            raise AdapterLoadError(f"crawler strategy is not shared: {resolved.crawler.ref}")
        result: PollResult = await shared_poll(context)
        return result.model_copy(
            update={
                "acquisition_metadata": {
                    **result.acquisition_metadata,
                    "site_id": resolved.site_id,
                    "site_strategy_revision": resolved.strategy_revision,
                    "site_crawler_ref": resolved.crawler.ref,
                }
            }
        )


class _BaseAdapter:
    def __init__(self, settings: DoxAgentSettings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client

    async def _json(
        self,
        context: PollContext,
        url: str,
        *,
        params: dict[str, object | None] | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        from .publisher_http import source_http_scope
        async with source_http_scope(context.request_permit):
            response = await self.client.get(
                url,
                params=cast(
                    Any,
                    {key: value for key, value in (params or {}).items() if value is not None},
                ),
                headers=headers,
            )
            response.raise_for_status()
        return response.json()

    async def _text(
        self, context: PollContext, url: str, *, headers: dict[str, str] | None = None
    ) -> str:
        from .publisher_http import source_http_scope
        async with source_http_scope(context.request_permit):
            response = await self.client.get(url, headers=headers)
            response.raise_for_status()
        return response.text

    @staticmethod
    def _failure(
        context: PollContext,
        code: str,
        message: str,
        payload: JsonObject,
    ) -> AcquisitionFailure:
        return AcquisitionFailure(
            source_id=context.source.source_id,
            binding_id=context.binding.binding_id,
            ticker=context.ticker,
            error_code=code,
            error_message=message,
            raw_hash=sha256_text(canonical_json(payload)),
            original_payload=payload,
        )

    def _message(
        self,
        context: PollContext,
        payload: JsonObject,
        *,
        external_id: object,
        title: object,
        body: object,
        source: object,
        url: object,
        published_at: object,
        summary: object = None,
        metadata: JsonObject | None = None,
    ) -> tuple[RawMessageInput | None, AcquisitionFailure | None]:
        identifier = _text_or_none(external_id)
        normalized_url = _absolute_url(url)
        normalized_time = _datetime_or_none(published_at)
        normalized_body = _html_to_text(body)
        normalized_summary = _html_to_text(summary)
        if normalized_url is None:
            return None, self._failure(
                context, "missing_absolute_url", "provider item has no absolute URL", payload
            )
        basis = "EXACT"
        if normalized_time is None:
            normalized_time = context.requested_at
            basis = "UNKNOWN_FIRST_SEEN"
        elif isinstance(published_at, str) and len(published_at.strip()) <= 10:
            # Preserve the calendar date at noon ET; do not claim precise publication.
            from zoneinfo import ZoneInfo

            normalized_time = normalized_time.replace(hour=12, tzinfo=ZoneInfo("America/New_York"))
            basis = "DATE"
        if (
            basis != "UNKNOWN_FIRST_SEEN"
            and (metadata or {}).get("publication_time_precision") == "day"
        ):
            basis = "DATE"
        return RawMessageInput(
            external_id=identifier,
            source_item_key=identifier,
            title=_text_or_none(title),
            body=normalized_body or None,
            summary=normalized_summary or None,
            source=_text_or_none(source),
            publisher_name=_text_or_none(source),
            url=normalized_url,
            published_at=normalized_time,
            publication_time_basis=basis,
            raw_payload=payload,
            metadata=metadata or {},
        ), None


class BenzingaNewsAdapter(_BaseAdapter):
    async def poll(self, context: PollContext) -> PollResult:
        from .poll_trace import REQUESTS
        requests = REQUESTS.get()
        offset = len(requests) if requests is not None else 0
        if context.window_cutoff is not None:
            return await self._window_page(context)
        token = _require(self.settings.benzinga_api_key, "BENZINGA_API_KEY")
        common_params = {
            "token": token,
            "pageSize": 100,
            "displayOutput": "full",
            "sort": "created:desc",
        }
        window_end = context.requested_at.date()
        window_start = window_end - timedelta(days=30)
        data = await self._json(
            context,
            self.settings.benzinga_news_base_url.rstrip("/") + "/api/v2/news",
            params={
                **common_params,
                "topics": context.ticker,
                "dateFrom": window_start.isoformat(),
                "dateTo": window_end.isoformat(),
            },
            headers={"accept": "application/json"},
        )
        rows = [row for row in _rows(data) if _benzinga_row_has_ticker(row, context.ticker)]
        query_mode = "bounded_topics_ticker"
        if not rows:
            data = await self._json(
                context,
                self.settings.benzinga_news_base_url.rstrip("/") + "/api/v2/news",
                params={
                    **common_params,
                    "primaryTickers": context.ticker,
                    "dateFrom": window_start.isoformat(),
                    "dateTo": window_end.isoformat(),
                },
                headers={"accept": "application/json"},
            )
            rows = _rows(data)
            query_mode = "primary_tickers_fallback"
        result = self._rows(context, rows, query_mode=query_mode)
        # Both the topics response and the optional primaryTickers response
        # were parsed here; preserve each exact transport ID rather than making
        # the collector guess which of two successful requests was validated.
        ids = [e['physical_request_id'] for e in (requests[offset:] if requests is not None else [])
            if e.get('role','listing') == 'listing' and e.get('response_received_at')
            and e.get('proof_basis') == 'TRANSPORT_SEND' and e.get('status_code') == 200]
        return result.model_copy(update={'acquisition_metadata':{
            **result.acquisition_metadata,'validated_request_ids':ids}})

    async def _window_page(self, context: PollContext) -> PollResult:
        assert context.window_start is not None and context.window_cutoff is not None
        page = int(context.checkpoint.get("page", 0))
        # Provider paging is not a snapshot token: preserve UNKNOWN coverage.
        # Use update time so revisions of older articles are not skipped.
        data = await self._json(
            context,
            self.settings.benzinga_news_base_url.rstrip("/") + "/api/v2/news",
            params={
                "token": _require(self.settings.benzinga_api_key, "BENZINGA_API_KEY"),
                "pageSize": 100,
                "page": page,
                "displayOutput": "full",
                "sort": "updated:asc",
                "primaryTickers": context.ticker,
                "updatedSince": int(context.window_start.timestamp()),
            },
            headers={"accept": "application/json"},
        )
        rows = _rows(data)
        result = self._rows(context, rows, query_mode="closed_window_primary_tickers")
        reached_cutoff = bool(rows) and all(
            (stamp := _datetime_or_none(row.get("updated") or row.get("created")))
            and stamp >= context.window_cutoff
            for row in rows
        )

        capped = page >= 99 and len(rows) >= 100
        return result.model_copy(
            update={
                "next_checkpoint": {"page": page + 1},
                "window_done": len(rows) < 100 or capped or reached_cutoff,
                "window_coverage": "PARTIAL" if capped or result.failures else "UNKNOWN",
            }
        )

    def _rows(self, context: PollContext, rows: list[JsonObject], *, query_mode: str) -> PollResult:
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        for row in rows:
            message, failure = self._message(
                context,
                row,
                external_id=row.get("id"),
                title=row.get("title"),
                body=row.get("body"),
                summary=row.get("teaser"),
                source=row.get("author") or "Benzinga",
                url=row.get("url"),
                published_at=row.get("created") or row.get("updated"),
                metadata={
                    "publication_time_precision": "exact" if row.get("created") else "day",
                    "publication_time_origin": (
                        "PUBLISHED" if row.get("created") else "UPDATED_FALLBACK"
                    ),
                    "provider": "benzinga",
                    "language": "en",
                    "identity_evidence": {"url_kind": "article"},
                    "query_mode": query_mode,
                    **(
                        {
                            "sweep_updated_at": (
                                _datetime_or_none(row.get("updated") or row.get("created"))
                                or context.requested_at
                            ).isoformat()
                        }
                        if context.window_cutoff
                        and _datetime_or_none(row.get("updated") or row.get("created"))
                        else {}
                    ),
                },
            )
            (messages if message else failures).append(cast(Any, message or failure))
        return PollResult(
            messages=messages,
            failures=failures,
            acquisition_metadata={
                "provider": "benzinga",
                "query_mode": query_mode,
            },
        )


class FinnhubCompanyNewsAdapter(_BaseAdapter):
    async def poll(self, context: PollContext) -> PollResult:
        token = _require(self.settings.finnhub_api_key, "FINNHUB_API_KEY")
        today = context.window_cutoff.date() if context.window_cutoff else utc_now().date()
        page_day = (
            datetime.fromisoformat(context.checkpoint["day"]).date()
            if context.window_cutoff and context.checkpoint.get("day")
            else context.window_start.date()
            if context.window_start
            else today - timedelta(days=3)
        )
        data = await self._json(
            context,
            self.settings.finnhub_base_url.rstrip("/") + "/company-news",
            params={
                "symbol": context.ticker,
                "from": page_day.isoformat(),
                "to": (page_day if context.window_cutoff else today).isoformat(),
                "token": token,
            },
        )
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        for row in _rows(data):
            message, failure = self._message(
                context,
                row,
                external_id=row.get("id"),
                title=row.get("headline"),
                body=None,
                summary=row.get("summary"),
                source=row.get("source") or "Finnhub",
                url=row.get("url"),
                published_at=row.get("datetime"),
                metadata={"provider": "finnhub", "category": row.get("category"), "language": "en",
                          "identity_evidence": {"url_kind": "unknown" if urlparse(str(row.get('url') or '')).hostname == 'finnhub.io' else 'article'}},
            )
            (messages if message else failures).append(cast(Any, message or failure))
        return PollResult(
            messages=messages,
            failures=failures,
            next_checkpoint={"day": (page_day + timedelta(days=1)).isoformat()}
            if context.window_cutoff
            else {},
            window_done=page_day >= today if context.window_cutoff else True,
            window_coverage="PARTIAL" if failures else "UNKNOWN",
        )


class StocktwitsMessagesAdapter(_BaseAdapter):
    async def poll(self, context: PollContext) -> PollResult:
        key = self.settings.stocktwits_rapidapi_key
        if key:
            url = (
                self.settings.stocktwits_rapidapi_base_url.rstrip("/")
                + "/functions/v1/stocktwits-query"
            )
            data = await self._json(
                context,
                url,
                params={
                    "action": "messages", "symbol": context.ticker, "limit": 199,
                    # This provider requires a date, including realtime reads.
                    # Use the actual requested window so midnight and sweeps
                    # retain their coverage, rather than hard-coding today.
                    "start": (context.window_start or context.requested_at - timedelta(minutes=30)).date().isoformat(),
                },
                headers={
                    "X-RapidAPI-Key": key,
                    "X-RapidAPI-Host": self.settings.stocktwits_rapidapi_host
                    or urlparse(url).netloc,
                },
            )
        else:
            url = self.settings.stocktwits_public_base_url.rstrip(
                "/"
            ) + self.settings.stocktwits_public_path_template.format(symbol=context.ticker)
            data = await self._json(context, url)
        rows = _stocktwits_rows(data)
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        newest: str | None = None
        for row in rows:
            identifier = _text_or_none(row.get("id") or row.get("messageId"))
            user = row.get("user") if isinstance(row.get("user"), dict) else {}
            username = _text_or_none(cast(dict[str, object], user).get("username"))
            item_url = _absolute_url(row.get("url"))
            if item_url is None and identifier and username:
                item_url = f"https://stocktwits.com/{username}/message/{identifier}"
            message, failure = self._message(
                context,
                row,
                external_id=identifier,
                title=row.get("title"),
                body=row.get("body") or row.get("message"),
                source=username or "Stocktwits",
                url=item_url,
                published_at=row.get("created_at") or row.get("createdAt"),
                metadata={"provider": "stocktwits", "username": username},
            )
            if message:
                messages.append(message)
                newest = identifier or newest
            elif failure:
                failures.append(failure)
        checkpoint = {"newest_external_id": newest} if newest else context.checkpoint
        return PollResult(messages=messages, failures=failures, next_checkpoint=checkpoint)


class TikHubXSearchAdapter(_BaseAdapter):
    async def poll(self, context: PollContext) -> PollResult:
        token = _require(self.settings.tikhub_api_key, "TIKHUB_API_KEY")
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        cursors: dict[str, object] = {}
        prior = context.checkpoint.get("cursors", {})
        for term in context.binding.source_parameters.get("search_terms", []):
            data = await self._json(
                context,
                self.settings.tikhub_base_url.rstrip("/")
                + "/api/v1/twitter/web/fetch_search_timeline",
                params={
                    "keyword": term,
                    "search_type": "Latest",
                    "cursor": prior.get(term) if isinstance(prior, dict) else None,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            parsed_messages, parsed_failures = self._parse(context, _tikhub_rows(data), term)
            messages.extend(parsed_messages)
            failures.extend(parsed_failures)
            cursor = _deep_find(data, "cursor")
            if cursor:
                cursors[str(term)] = cursor
        return PollResult(
            messages=messages,
            failures=failures,
            next_checkpoint={"cursors": cursors or prior},
        )

    def _parse(
        self, context: PollContext, rows: list[JsonObject], query: str
    ) -> tuple[list[RawMessageInput], list[AcquisitionFailure]]:
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        for row in rows:
            identifier = _tikhub_id(row)
            url = _absolute_url(row.get("url") or row.get("expanded_url"))
            if url is None and identifier:
                url = f"https://x.com/i/web/status/{identifier}"
            message, failure = self._message(
                context,
                row,
                external_id=identifier,
                title=None,
                body=_tikhub_body(row),
                source=_tikhub_username(row) or "X",
                url=url,
                published_at=_tikhub_published(row),
                metadata={"provider": "tikhub", "query": query},
            )
            (messages if message else failures).append(cast(Any, message or failure))
        return messages, failures


class TikHubXUserPostsAdapter(TikHubXSearchAdapter):
    async def poll(self, context: PollContext) -> PollResult:
        token = _require(self.settings.tikhub_api_key, "TIKHUB_API_KEY")
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        cursors: dict[str, object] = {}
        prior = context.checkpoint.get("cursors", {})
        for username in context.binding.source_parameters.get("usernames", []):
            data = await self._json(
                context,
                self.settings.tikhub_base_url.rstrip("/")
                + "/api/v1/twitter/web/fetch_user_post_tweet",
                params={
                    "screen_name": str(username).lstrip("@"),
                    "cursor": prior.get(username) if isinstance(prior, dict) else None,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            parsed_messages, parsed_failures = self._parse(
                context, _tikhub_rows(data), str(username)
            )
            messages.extend(parsed_messages)
            failures.extend(parsed_failures)
            cursor = _deep_find(data, "cursor")
            if cursor:
                cursors[str(username)] = cursor
        return PollResult(
            messages=messages, failures=failures, next_checkpoint={"cursors": cursors or prior}
        )


class NewswireRSSAdapter(_BaseAdapter):
    def __init__(self, settings, client):
        super().__init__(settings, client)
        self._route_clients = {}

    async def _feed_text(self, context: PollContext, url: str) -> str:
        routes = context.binding.source_parameters.get("http_routes")
        headers = {"User-Agent": self.settings.monitoring_rss_user_agent}
        if routes is None and (urlparse(url).hostname or "").lower() == "investor.bloomenergy.com":
            # This official RSS endpoint rejects httpx's TLS fingerprint (403),
            # while the verified curl transport returns its complete RSS feed.
            from .publisher_http import PublisherClients, source_http_scope
            if not getattr(self, '_bloom_clients', None):
                self._bloom_clients = PublisherClients()
            async with source_http_scope(context.request_permit):
                response = await self._bloom_clients.request('investor.bloomenergy.com', 'GET', url,
                    headers=headers, timeout=self.settings.tool_http_timeout_seconds)
                response.raise_for_status()
            return response.text
        if routes is None:
            return await self._text(context, url, headers=headers)
        from .http_routes import approved_routes, transport_routes

        async def send(proxy):
            from .publisher_http import source_http_scope
            async with source_http_scope(context.request_permit):
                if proxy is None:
                    return await self.client.get(url, headers=headers, timeout=10)
                client = self._route_clients.get(proxy)
                if client is None:
                    from .publisher_http import PublisherHttpx
                    client = PublisherHttpx(proxy=proxy,timeout=10,follow_redirects=True,trust_env=False)
                    from .poll_trace import install
                    install(client)
                    self._route_clients[proxy] = client
                return await client.get(url, headers=headers)

        from .publisher_http import network_timeout
        async with network_timeout(25):
            response, _ = await transport_routes(
                send, approved_routes(routes), (TimeoutError, httpx.TransportError)
            )
        # Explicit 403/429 is not a transport failure and must not rotate egress.
        response.raise_for_status()
        return response.text

    async def poll(self, context: PollContext) -> PollResult:
        messages: list[RawMessageInput] = []
        failures: list[AcquisitionFailure] = []
        for feed_url in context.binding.source_parameters.get("rss_urls", []):
            if (
                context.acquisition_unit.startswith("FEED:")
                and context.acquisition_unit != "FEED:" + sha256_text(str(feed_url))[:24]
            ):
                continue
            value = await self._feed_text(context, str(feed_url))
            try:
                rows = _rss_rows(value, str(feed_url))
            except (ElementTree.ParseError, ValueError) as exc:
                failures.append(AcquisitionFailure(source_id=context.source.source_id, binding_id=context.binding.binding_id, ticker=context.ticker,
                    error_code='RSS_PARSE_ERROR', error_message=str(exc), raw_hash=sha256_text(value),
                    original_payload={'feed_url': str(feed_url), 'response_sha256': sha256_text(value),
                                      'parse_position': list(getattr(exc, 'position', ()))}))
                continue
            for row in rows:
                message, failure = self._message(
                    context,
                    row,
                    external_id=row.get("guid") or row.get("id"),
                    title=row.get("title"),
                    body=None,
                    summary=row.get("summary") or row.get("description") or row.get("title"),
                    source=row.get("source") or urlparse(str(feed_url)).netloc,
                    url=row.get("link"),
                    published_at=row.get("published") or row.get("pubDate") or row.get("updated"),
                    metadata={
                        "provider": "rss",
                        "feed_url": feed_url,
                        "publication_time_origin": (
                            "PUBLISHED"
                            if row.get("published") or row.get("pubDate")
                            else "UPDATED_FALLBACK"
                        ),
                        "publication_time_precision": "exact"
                        if row.get("published") or row.get("pubDate")
                        else "day",
                    },
                )
                (messages if message else failures).append(cast(Any, message or failure))
        return PollResult(messages=messages, failures=failures)


def _require(value: str | None, name: str) -> str:
    if not value:
        raise RuntimeError(f"{name} is required for this source")
    return value


def _rows(value: object) -> list[JsonObject]:
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        for key in ("data", "items", "messages", "results", "news"):
            child = value.get(key)
            if isinstance(child, list):
                return [dict(row) for row in child if isinstance(row, dict)]
    return []


def _benzinga_row_has_ticker(row: JsonObject, ticker: str) -> bool:
    expected = ticker.strip().upper()
    stocks = row.get("stocks")
    if not isinstance(stocks, list):
        return False
    return any(
        isinstance(stock, dict) and str(stock.get("name") or "").strip().upper() == expected
        for stock in stocks
    )


def _stocktwits_rows(value: object) -> list[JsonObject]:
    if isinstance(value, dict):
        for key in ("messages", "data", "results"):
            rows = value.get(key)
            if isinstance(rows, list):
                return [dict(row) for row in rows if isinstance(row, dict)]
            if isinstance(rows, dict):
                nested = _stocktwits_rows(rows)
                if nested:
                    return nested
    return _rows(value)


def _tikhub_rows(value: object) -> list[JsonObject]:
    found: list[JsonObject] = []
    if isinstance(value, list):
        for item in value:
            found.extend(_tikhub_rows(item))
    elif isinstance(value, dict):
        if _tikhub_id(value) and _tikhub_body(value):
            found.append(dict(value))
        else:
            for child in value.values():
                if isinstance(child, (dict, list)):
                    found.extend(_tikhub_rows(child))
    unique: dict[str, JsonObject] = {}
    for row in found:
        unique[_tikhub_id(row) or sha256_text(canonical_json(row))] = row
    return list(unique.values())


def _tikhub_id(row: JsonObject) -> str | None:
    legacy: JsonObject = (
        dict(cast(dict[str, Any], row["legacy"])) if isinstance(row.get("legacy"), dict) else {}
    )
    return _text_or_none(
        row.get("id") or row.get("rest_id") or row.get("tweet_id") or legacy.get("id_str")
    )


def _tikhub_body(row: JsonObject) -> object:
    legacy: JsonObject = (
        dict(cast(dict[str, Any], row["legacy"])) if isinstance(row.get("legacy"), dict) else {}
    )
    return (
        row.get("full_text")
        or row.get("text")
        or row.get("content")
        or legacy.get("full_text")
        or legacy.get("text")
    )


def _tikhub_username(row: JsonObject) -> str | None:
    legacy: JsonObject = (
        dict(cast(dict[str, Any], row["legacy"])) if isinstance(row.get("legacy"), dict) else {}
    )
    user: JsonObject = (
        dict(cast(dict[str, Any], row["user"])) if isinstance(row.get("user"), dict) else {}
    )
    return _text_or_none(
        row.get("screen_name")
        or row.get("username")
        or legacy.get("screen_name")
        or user.get("screen_name")
        or user.get("username")
    )


def _tikhub_published(row: JsonObject) -> object:
    legacy: JsonObject = (
        dict(cast(dict[str, Any], row["legacy"])) if isinstance(row.get("legacy"), dict) else {}
    )
    return (
        row.get("created_at") or row.get("createdAt") or legacy.get("created_at") or row.get("time")
    )


def _deep_find(value: object, key: str) -> object | None:
    if isinstance(value, dict):
        if key in value:
            return cast(object, value[key])
        for child in value.values():
            found = _deep_find(child, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _deep_find(child, key)
            if found is not None:
                return found
    return None


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _absolute_url(value: object) -> str | None:
    text = _text_or_none(value)
    if text is None:
        return None
    parsed = urlparse(text)
    return text if parsed.scheme in {"http", "https"} and parsed.netloc else None


def _datetime_or_none(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or UTC).astimezone(UTC)
    if isinstance(value, (int, float)) or str(value).isdigit():
        number = float(value) if isinstance(value, (int, float)) else float(str(value))
        if number > 10_000_000_000:
            number /= 1000
        return datetime.fromtimestamp(number, UTC)
    text = str(value).strip()
    try:
        return (
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            .replace(tzinfo=datetime.fromisoformat(text.replace("Z", "+00:00")).tzinfo or UTC)
            .astimezone(UTC)
        )
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
            return parsed.replace(tzinfo=parsed.tzinfo or UTC).astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            return None


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _html_to_text(value: object) -> str | None:
    text = _text_or_none(value)
    if text is None:
        return None
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    return re.sub(r"\s+", " ", unescape(" ".join(parser.parts))).strip() or None


def _rss_rows(xml_text: str, feed_url: str) -> list[JsonObject]:
    root = ElementTree.fromstring(xml_text)
    if root.tag.rsplit('}', 1)[-1].lower() not in {'rss', 'feed', 'rdf'}:
        raise ValueError('rss_feed_contract_changed')
    if root.tag.rsplit('}', 1)[-1].lower() == 'rss' and root.find('channel') is None:
        raise ValueError('rss_channel_contract_changed')
    rows: list[JsonObject] = []
    for item in [*root.findall(".//item"), *root.findall(".//{*}entry")]:
        row: JsonObject = {"feed_url": feed_url}
        for child in item:
            key = child.tag.rsplit("}", 1)[-1]
            text = (child.text or "").strip()
            if key == "link":
                text = text or child.attrib.get("href", "").strip()
                rel = child.attrib.get("rel", "alternate").lower()
                media_type = child.attrib.get("type", "").lower()
                if rel == "enclosure":
                    row.setdefault("enclosures", []).append(dict(child.attrib))
                    continue
                if rel != "alternate" or media_type not in {"", "text/html", "application/xhtml+xml"}:
                    continue
                if text:
                    row.setdefault("link", text)
                continue
            if text:
                row[key] = text
        rows.append(row)
    return rows


__all__ = [
    "AdapterLoadError",
    "AdapterRegistry",
    "BenzingaNewsAdapter",
    "CrawlerAdapterExecutionError",
    "CrawlerSourceAdapter",
    "FinnhubCompanyNewsAdapter",
    "GoogleNewsSearchRssAdapter",
    "IbkrNewsAdapter",
    "NewswireRSSAdapter",
    "ReutersSiteSearchAdapter",
    "StocktwitsMessagesAdapter",
    "TikHubXSearchAdapter",
    "TikHubXUserPostsAdapter",
    "YahooFinanceNewsAdapter",
]
