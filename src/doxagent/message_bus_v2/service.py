"""Message Bus v2 application service shared by agent and human APIs."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from doxagent.content_enrichment.schema import EnrichmentJob
from doxagent.message_bus_v2 import deduplication as dedup
from doxagent.message_bus_v2.compiler import compiled_body_length_for_members
from doxagent.message_bus_v2.google_news_rules import (
    filter_google_news_result,
    google_news_message_blocked,
)
from doxagent.message_bus_v2.manifests import initial_default_profile, initial_sources
from doxagent.message_bus_v2.news_policy import HiddenNewsIngressPolicy
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import (
    AcquisitionFailure,
    AcquisitionMode,
    AlertSeverity,
    AuditRecord,
    DefaultMonitoringProfile,
    HardDeleteResult,
    IngestDecision,
    IngestResult,
    MaterializedStreamItem,
    MaterializedStreamMember,
    OperationalAlert,
    PollExecutionResult,
    PollingConfig,
    PollResult,
    PollState,
    PollStatus,
    PublicationMode,
    RawMessage,
    RawMessageInput,
    RawProcessingStatus,
    SourceDefinition,
    SourceKind,
    StandardMessage,
    StreamItem,
    TickerMonitoringState,
    TickerMonitoringStatus,
    TickerSourceBinding,
    UpdateActor,
    binding_id_for,
    canonical_json,
    content_hash_for,
    identity_key_for,
    new_id,
    sha256_text,
    source_item_key_for,
    utc_now,
    validate_parameter_schema,
)

from .admission import AdmissionContext, evaluate_admission


_UNSET_EXTRA_RELEVANCE = object()


class MessageBusV2Service:
    """One control/data-plane service used by worker, dashboard and agent tools."""

    def __init__(
        self,
        repository: MessageBusV2Repository,
        *,
        enrichment_queue_enabled: bool = False,
        enrichment_retry_deadline_seconds: int = 180,
        enrichment_pipeline_version: str | None = "body_v2.1",
        hidden_news_policy: HiddenNewsIngressPolicy | None = None,
        site_language_resolver: Callable[[str], str | None] | None = None,
    ) -> None:
        self.repository = repository
        self.enrichment_queue_enabled = enrichment_queue_enabled
        self.enrichment_retry_deadline_seconds = max(1, enrichment_retry_deadline_seconds)
        self.enrichment_pipeline_version = enrichment_pipeline_version
        self.hidden_news_policy = hidden_news_policy or HiddenNewsIngressPolicy()
        self.site_language_resolver = site_language_resolver
        from .storage_lane import StorageLane

        self.storage = StorageLane()
        self.live_queue = None

    def bootstrap(self) -> None:
        for source in initial_sources():
            if self.repository.get_source(source.source_id) is None:
                self.register_source(source)
        if self.repository.get_default_profile("default") is None:
            self.save_default_profile(initial_default_profile())
        else:
            self._append_missing_default_sources()
        self._migrate_new_source_intervals()
        self._migrate_legacy_default_news_windows()
        self._append_verified_ticker_locators()
        self._upgrade_rss_route_schema()
        self._upgrade_google_listing_capacity()
        self._ensure_sec_bindings()

    def _upgrade_google_listing_capacity(self):
        from .schema import SchedulerConstraints

        source = self.repository.get_source('google_news_search_rss')
        if source and source.scheduler_constraints == SchedulerConstraints():
            desired = next(s for s in initial_sources() if s.source_id == source.source_id)
            self.update_source(source.source_id, {'scheduler_constraints': desired.scheduler_constraints.model_dump()},
                actor=UpdateActor.SYSTEM, reason='Google list-only HTTP no longer shares serial wrapper decoding budget')

    def _ensure_sec_bindings(self, ticker: str | None = None) -> None:
        """Universal SEC default, including custom profiles; explicit opt-outs survive."""
        from .sec_edgar import SOURCE_ID
        from .sec_edgar.latest import SOURCE_ID as LATEST_SOURCE_ID

        tickers = [ticker] if ticker else [s.ticker for s in self.repository.list_ticker_states()]
        for symbol in tickers:
            for source_id in (SOURCE_ID,LATEST_SOURCE_ID):
                if (self.repository.get_source(source_id) is not None and
                        self.repository.get_binding(f"{symbol}:{source_id}", include_tombstoned=True) is None):
                    self.configure_binding(
                        ticker=symbol, source_id=source_id, actor=UpdateActor.SYSTEM,
                        reason="universal SEC official filings subscription (issuer CIK)",
                    )

    def _upgrade_rss_route_schema(self) -> None:
        source = self.repository.get_source("newswire_rss")
        if (
            source is None
            or source.adapter_ref != "builtin:newswire_rss"
            or "http_routes" in source.parameter_schema.get("properties", {})
        ):
            return
        desired = next((s for s in initial_sources() if s.source_id == source.source_id), None)
        if desired is None:  # Retired source awaiting explicit control-plane deletion.
            return
        self.update_source(
            source.source_id,
            {
                "parameter_schema": {
                    **source.parameter_schema,
                    "properties": {
                        **source.parameter_schema.get("properties", {}),
                        "http_routes": desired.parameter_schema["properties"]["http_routes"],
                    },
                }
            },
            actor=UpdateActor.SYSTEM,
            reason="allow explicit approved HTTP egress per RSS binding",
        )

    def _append_verified_ticker_locators(self) -> None:
        """Complete known market locators without overwriting operator overrides."""
        for seed in initial_sources():
            if seed.source_id not in {"investorshub_ticker_news", "investing_ticker_news"}:
                continue
            source = self.repository.get_source(seed.source_id)
            if source is None or source.adapter_ref != "site:auto":
                continue
            desired = seed.default_parameters["ticker_pages"]
            current = source.default_parameters.get("ticker_pages", {})
            merged = {**desired, **current}
            patches = {}
            for binding in self.repository.list_bindings(source_id=source.source_id):
                parameters = binding.source_parameters
                if "ticker_pages" in parameters:
                    pages = {**desired, **parameters["ticker_pages"]}
                    if pages != parameters["ticker_pages"]:
                        patches[binding.binding_id] = {
                            "source_parameters": {**parameters, "ticker_pages": pages}
                        }
            if merged != current or patches:
                self.update_source(
                    source.source_id,
                    {"default_parameters": {**source.default_parameters, "ticker_pages": merged}},
                    binding_patches=patches,
                    actor=UpdateActor.SYSTEM,
                    reason="append verified market ticker locators; preserve custom URLs",
                )

    def _migrate_new_source_intervals(self) -> None:
        """Replace only the 300-second defaults introduced with the new sources."""
        source_ids = {
            "ctee_semiconductor",
            "barrons_ticker_news",
            "trendforce_news",
            "trendforce_press_releases",
            "digitimes_semiconductors",
            "huggingnews_rss",
            "tomshardware_rss",
            "thelec_semiconductors_rss",
            "etnews_rss",
            "digitimes_tw_rss",
        }
        reason = "migrate new message sources from 300s to 60s polling"
        for source_id in sorted(source_ids):
            source = self.repository.get_source(source_id)
            if source is None or source.default_polling_config.target_interval_seconds != 300:
                continue
            binding_patches = {
                binding.binding_id: {
                    "polling": binding.polling.model_copy(
                        update={"target_interval_seconds": 60}
                    ).model_dump(mode="json")
                }
                for binding in self.repository.list_bindings(source_id=source_id)
                if binding.polling.target_interval_seconds == 300
            }
            self.update_source(
                source_id,
                {
                    "default_polling_config": source.default_polling_config.model_copy(
                        update={"target_interval_seconds": 60}
                    ).model_dump(mode="json")
                },
                binding_patches=binding_patches,
                actor=UpdateActor.SYSTEM,
                reason=reason,
            )
        profile = self.repository.get_default_profile("default")
        if profile is None:
            return
        entries = [
            entry.model_copy(
                update={"polling": entry.polling.model_copy(update={"target_interval_seconds": 60})}
            )
            if entry.source_id in source_ids and entry.polling.target_interval_seconds == 300
            else entry
            for entry in profile.entries
        ]
        if entries != profile.entries:
            self.save_default_profile(
                profile.model_copy(
                    update={
                        "entries": entries,
                        "updated_by": UpdateActor.SYSTEM,
                        "updated_reason": reason,
                    }
                )
            )

    def _migrate_acquisition_modes(self) -> None:
        """Apply only the two frozen search-mode migrations; keep custom sources intact."""
        desired = {item.source_id: item for item in initial_sources()}
        for source_id in ("reuters_site_search", "google_news_search_rss"):
            current = self.repository.get_source(source_id)
            if current is None or current.acquisition_mode is not AcquisitionMode.BY_TICKER:
                continue
            target = desired[source_id]
            self.update_source(
                source_id,
                {
                    "acquisition_mode": target.acquisition_mode,
                    "content_language": target.content_language,
                    "search_policy": (
                        target.search_policy.model_dump(mode="json")
                        if target.search_policy
                        else None
                    ),
                    "parameter_schema": target.parameter_schema,
                },
                actor=UpdateActor.SYSTEM,
                reason="migrate Reuters/Google to unified by-search monitoring terms",
            )

    def _append_missing_default_sources(self) -> None:
        current = self.repository.get_default_profile("default")
        if current is None:
            return
        desired = initial_default_profile()
        existing = {entry.source_id for entry in current.entries}
        # Only migrate profiles that still contain the complete legacy default pair.
        # An operator-created empty or replacement profile remains authoritative.
        if not {"benzinga_news", "finnhub_company_news"}.issubset(existing):
            return
        additions = [entry for entry in desired.entries if entry.source_id not in existing]
        if additions:
            self.save_default_profile(
                current.model_copy(
                    update={
                        "entries": [*current.entries, *additions],
                        "updated_by": UpdateActor.SYSTEM,
                        "updated_reason": ("register missing Message Bus v2 default news sources"),
                    }
                )
            )

    def _migrate_legacy_default_news_windows(self) -> None:
        """Remove the retired weekday 07:00-18:00 ET gate from default news polling.

        Persistent Runtime owns market-session and 02:00 ET closed-day scheduling.  This
        migration is deliberately fingerprinted so unrelated custom active windows remain
        untouched.
        """

        default_sources = {
            "benzinga_news",
            "finnhub_company_news",
            "yahoo_finance_news",
            "ibkr_news",
            "reuters_site_search",
        }

        def uses_legacy_window(polling: object) -> bool:
            if not isinstance(polling, PollingConfig):
                return False
            windows = polling.active_windows
            return len(windows) == 1 and windows[0].model_dump(mode="json") == {
                "timezone": "America/New_York",
                "weekdays": [0, 1, 2, 3, 4],
                "start_time": "07:00:00",
                "end_time": "18:00:00",
            }

        profile = self.repository.get_default_profile("default")
        if profile is not None:
            entries = [
                entry.model_copy(
                    update={"polling": entry.polling.model_copy(update={"active_windows": []})}
                )
                if entry.source_id in default_sources and uses_legacy_window(entry.polling)
                else entry
                for entry in profile.entries
            ]
            if entries != profile.entries:
                self.save_default_profile(
                    profile.model_copy(
                        update={
                            "entries": entries,
                            "updated_by": UpdateActor.SYSTEM,
                            "updated_reason": (
                                "migrate default news polling to shared calendar schedule"
                            ),
                        }
                    )
                )

        for binding in self.repository.list_bindings():
            if binding.source_id not in default_sources or not uses_legacy_window(binding.polling):
                continue
            self.update_binding(
                binding.binding_id,
                {
                    "polling": binding.polling.model_copy(update={"active_windows": []}).model_dump(
                        mode="json"
                    )
                },
                actor=UpdateActor.SYSTEM,
                reason="migrate default news polling to shared calendar schedule",
            )

    # -- source registry -------------------------------------------------------------

    def register_source(self, source: SourceDefinition) -> SourceDefinition:
        from .polling_cadence import RETIRED_SOURCES

        if source.source_id in RETIRED_SOURCES:
            raise ValueError(f"source retired: {source.source_id}")
        if self.repository.get_source(source.source_id) is not None:
            raise ValueError(f"source already exists: {source.source_id}")
        self._validate_source_adapter(source)
        if source.source_id == "corporate_ir_press_releases":
            from .corporate_ir.schema import IrEndpointSpec

            for value in source.default_parameters.get("endpoints", []):
                IrEndpointSpec.model_validate(value)
        elif source.default_parameters:
            validate_parameter_schema(source.parameter_schema, source.default_parameters)
        language = self._resolved_source_language(source)
        created = source.model_copy(
            update={
                "content_language": language,
                "version": 1,
                "created_at": utc_now(),
                "updated_at": utc_now(),
            }
        )
        self.repository.save_source(created)
        self._audit(
            "source",
            created.source_id,
            "register",
            created.updated_by,
            created.updated_reason,
            created.version,
            created,
        )
        return created

    def update_source(
        self,
        source_id: str,
        patch: Mapping[str, object],
        *,
        actor: UpdateActor,
        reason: str | None = None,
        binding_patches: Mapping[str, Mapping[str, object]] | None = None,
    ) -> SourceDefinition:
        current = self.require_source(source_id)
        normalized_patch = dict(patch)
        if "source_kind" in normalized_patch:
            if "kind" in normalized_patch:
                raise ValueError("provide only one of kind or source_kind")
            normalized_patch["kind"] = normalized_patch.pop("source_kind")
        unknown = set(normalized_patch) - set(SourceDefinition.model_fields)
        if unknown:
            raise ValueError(f"unsupported source field(s): {', '.join(sorted(unknown))}")
        forbidden = {"source_id", "version", "created_at"} & set(normalized_patch)
        if forbidden:
            raise ValueError(f"immutable source field(s): {', '.join(sorted(forbidden))}")
        updated = SourceDefinition.model_validate(
            {
                **current.model_dump(),
                **normalized_patch,
                "version": current.version + 1,
                "updated_at": utc_now(),
                "updated_by": actor,
                "updated_reason": reason,
            }
        )
        updated = updated.model_copy(
            update={"content_language": self._resolved_source_language(updated)}
        )
        self._validate_source_adapter(updated)
        if updated.source_id == "corporate_ir_press_releases":
            from .corporate_ir.schema import IrEndpointSpec

            specs = [IrEndpointSpec.model_validate(value) for value in
                     updated.default_parameters.get("endpoints", [])]
            if not specs or len({s.endpoint_id for s in specs})!=len(specs):
                raise ValueError("IR catalog requires unique endpoints")
        elif updated.default_parameters:
            validate_parameter_schema(updated.parameter_schema, updated.default_parameters)
        bindings = self.repository.list_bindings(source_id=current.source_id)
        invalid: list[str] = []
        patches = binding_patches or {}
        prepared: list[TickerSourceBinding] = []
        for binding in bindings:
            binding_patch = dict(patches.get(binding.binding_id, {}))
            candidate_parameters = binding_patch.get("source_parameters", binding.source_parameters)
            if not isinstance(candidate_parameters, Mapping):
                invalid.append(binding.binding_id)
                continue
            try:
                validate_parameter_schema(updated.parameter_schema, dict(candidate_parameters))
            except ValueError:
                invalid.append(binding.binding_id)
                continue
            candidate = self._patched_binding(
                binding,
                binding_patch,
                actor=actor,
                reason=reason or f"source updated to v{updated.version}",
            )
            prepared.append(candidate.model_copy(update={"source_version": updated.version}))
        if updated.source_id == "corporate_ir_press_releases":
            from .corporate_ir.schema import endpoints

            for candidate in prepared:
                endpoints(updated,candidate)
        if invalid:
            raise ValueError(
                "source schema is incompatible with active binding(s); use atomic "
                f"binding_patches for: {', '.join(invalid)}"
            )
        self.repository.save_source_with_bindings(updated, prepared)
        self._audit("source", updated.source_id, "update", actor, reason, updated.version, updated)
        return updated

    def _resolved_source_language(self, source: SourceDefinition) -> str | None:
        if source.content_language:
            return source.content_language
        if source.site_id and self.site_language_resolver is not None:
            return self.site_language_resolver(source.site_id)
        return None

    def disable_source(
        self, source_id: str, *, actor: UpdateActor, reason: str | None = None
    ) -> SourceDefinition:
        return self.update_source(source_id, {"enabled": False}, actor=actor, reason=reason)

    def rollback_source(
        self, source_id: str, version: int, *, actor: UpdateActor, reason: str | None = None
    ) -> SourceDefinition:
        historical = self.repository.source_revision(source_id, version)
        if historical is None:
            raise KeyError(f"source revision not found: {source_id}@{version}")
        patch = historical.model_dump(
            exclude={
                "source_id",
                "version",
                "created_at",
                "updated_at",
                "updated_by",
                "updated_reason",
            }
        )
        return self.update_source(
            source_id, patch, actor=actor, reason=reason or f"rollback to v{version}"
        )

    def hard_delete_source(
        self, source_id: str, *, actor: UpdateActor, reason: str | None = None,
        flush_pending: bool = True,
    ) -> HardDeleteResult:
        source = self.require_source(source_id)
        flushed: list[str] = []
        if flush_pending:
            self.retry_pending_raw(limit=10_000, source_id=source.source_id)
            for binding in self.repository.list_bindings(source_id=source.source_id):
                flushed.extend(
                    item.stream_item_id for item in self.flush_binding(binding.binding_id, force=True)
                )
        count = self.repository.delete_source_control_plane(
            source.source_id,
            actor=actor,
            reason=reason,
        )
        self._audit(
            "source", source.source_id, "hard_delete", actor, reason, source.version, source
        )
        return HardDeleteResult(
            source_id=source.source_id,
            deleted_binding_count=count,
            flushed_stream_item_ids=flushed,
        )

    def require_source(self, source_id: str) -> SourceDefinition:
        source = self.repository.get_source(source_id)
        if source is None:
            raise KeyError(f"source not found: {source_id}")
        return source

    # -- profile and ticker lifecycle ------------------------------------------------

    def save_default_profile(self, profile: DefaultMonitoringProfile) -> DefaultMonitoringProfile:
        for entry in profile.entries:
            source = self.require_source(entry.source_id)
            validate_parameter_schema(source.parameter_schema, entry.source_parameters)
        current = self.repository.get_default_profile(profile.profile_id)
        version = 1 if current is None else current.version + 1
        updated = profile.model_copy(update={"version": version, "updated_at": utc_now()})
        self.repository.save_default_profile(updated)
        self._audit(
            "profile",
            updated.profile_id,
            "save",
            updated.updated_by,
            updated.updated_reason,
            updated.version,
            updated,
        )
        return updated

    def rollback_default_profile(
        self,
        profile_id: str,
        version: int,
        *,
        actor: UpdateActor,
        reason: str | None = None,
    ) -> DefaultMonitoringProfile:
        historical = self.repository.profile_revision(profile_id, version)
        if historical is None:
            raise KeyError(f"profile revision not found: {profile_id}@{version}")
        return self.save_default_profile(
            historical.model_copy(
                update={"updated_by": actor, "updated_reason": reason or f"rollback to v{version}"}
            )
        )

    def start_ticker(
        self,
        ticker: str,
        *,
        profile_id: str = "default",
        actor: UpdateActor = UpdateActor.SYSTEM,
    ) -> TickerMonitoringState:
        normalized = ticker.strip().upper()
        existing = self.repository.get_ticker_state(normalized)
        if existing is not None:
            self._ensure_sec_bindings(normalized)
            resumed = existing.model_copy(
                update={
                    "status": TickerMonitoringStatus.RUNNING,
                    "updated_at": utc_now(),
                    "updated_by": actor,
                }
            )
            self.repository.save_ticker_state(resumed)
            return resumed
        profile = self.materialize_default_bindings(normalized, profile_id=profile_id, actor=actor)
        state = TickerMonitoringState(
            ticker=normalized,
            profile_id=profile.profile_id,
            profile_version=profile.version,
            updated_by=actor,
        )
        self.repository.save_ticker_state(state)
        self._audit("ticker", normalized, "start", actor, None, profile.version, state)
        return state

    def materialize_default_bindings(
        self, ticker: str, *, profile_id: str = "default", actor: UpdateActor = UpdateActor.SYSTEM
    ) -> DefaultMonitoringProfile:
        """Prepare missing defaults without making a candidate ticker pollable."""
        normalized = ticker.strip().upper()
        profile = self.repository.get_default_profile(profile_id)
        if profile is None:
            raise KeyError(f"default profile not found: {profile_id}")
        from .biopharma_sources import subscription_ids
        approved=subscription_ids(self.repository.list_sources(),normalized)
        if normalized == 'SECZ':
            from .securities_sources import subscription_ids as securities_subscriptions
            approved = securities_subscriptions(self.repository.list_sources(), normalized)
        if normalized in {'USAR','UAMY','ALM'}:
            from .materials_sources import subscription_ids as materials_subscriptions
            approved = materials_subscriptions(self.repository.list_sources(),normalized)
        if normalized in {"LAES", "QUBT"}:
            from .quantum_sources import subscription_ids as quantum_subscriptions
            approved = quantum_subscriptions(self.repository.list_sources(), normalized)
        if normalized == "ACHR":
            from .aviation_sources import subscription_ids as aviation_subscriptions
            approved = aviation_subscriptions(self.repository.list_sources(), normalized)
        if normalized == "ASTS":
            from .space_sources import subscription_ids as space_subscriptions
            approved = space_subscriptions(self.repository.list_sources(), normalized)
        for entry in profile.entries:
            if approved is not None and entry.source_id not in approved:
                continue
            if (
                self.repository.get_binding(
                    f"{normalized}:{entry.source_id}", include_tombstoned=True
                )
                is not None
            ):
                continue
            source = self.require_source(entry.source_id)
            press_enabled = {}
            if entry.source_id in {"ibkr_broadtape_press", "synoptic_prnewswire"}:
                from .massive_relevance import massive_configured
                from .monitoring_terms import MonitoringTermsService
                found = MonitoringTermsService(self.repository).get(normalized)
                press_enabled = {"enabled": self.repository.get_ticker_state(normalized) is None
                    or massive_configured(found[1] if found else None, "en")}
            self.configure_binding(
                **press_enabled,
                ticker=normalized,
                source_id=entry.source_id,
                source_parameters=entry.source_parameters,
                polling={**entry.polling.model_dump(), **press_enabled},
                streaming=entry.streaming.model_dump(),
                actor=actor,
                reason=f"materialized from {profile.profile_id}@{profile.version}",
                source_version=source.version,
                legacy_default_profile=True,
            )
        self._ensure_sec_bindings(normalized)
        from .press_streams import IDS
        for sid in IDS:
            if self.repository.get_source(sid) and self.repository.get_binding(
                    f"{normalized}:{sid}", include_tombstoned=True) is None:
                from .massive_relevance import massive_configured
                from .monitoring_terms import MonitoringTermsService
                found = MonitoringTermsService(self.repository).get(normalized)
                ready = self.repository.get_ticker_state(normalized) is None or massive_configured(found[1] if found else None, "en")
                self.configure_binding(ticker=normalized, source_id=sid, actor=actor, enabled=ready,
                    polling={"enabled": ready}, reason="shared Massive press-release stream default for all tickers")
        return profile

    def set_ticker_status(
        self,
        ticker: str,
        status: TickerMonitoringStatus,
        *,
        actor: UpdateActor,
        reason: str | None = None,
    ) -> TickerMonitoringState:
        current = self.repository.get_ticker_state(ticker)
        if current is None:
            raise KeyError(f"ticker monitoring state not found: {ticker}")
        updated = current.model_copy(
            update={"status": status, "updated_at": utc_now(), "updated_by": actor}
        )
        self.repository.save_ticker_state(updated)
        self._audit("ticker", updated.ticker, status.value, actor, reason, None, updated)
        return updated

    def configure_binding(
        self,
        *,
        ticker: str,
        source_id: str,
        source_parameters: Mapping[str, object] | None = None,
        polling: Mapping[str, object] | None = None,
        streaming: Mapping[str, object] | None = None,
        enabled: bool = True,
        actor: UpdateActor,
        reason: str | None = None,
        source_version: int | None = None,
        legacy_default_profile: bool = False,
        extra_relevance: Mapping[str, object] | None | object = _UNSET_EXTRA_RELEVANCE,
    ) -> TickerSourceBinding:
        source = self.require_source(source_id)
        if (extra_relevance is not _UNSET_EXTRA_RELEVANCE and extra_relevance is not None
                and source.acquisition_mode is not AcquisitionMode.BY_DISTRIBUTION):
            raise ValueError("extra relevance requires by_distribution")
        binding_id = binding_id_for(ticker, source.source_id)
        if source.delivery_mode == "test":
            raise ValueError("test source targets are configured on the source, not ticker subscriptions")
        if source.acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION and enabled:
            from .monitoring_terms import MonitoringTermsService
            from .massive_relevance import massive_configured
            found = MonitoringTermsService(self.repository).get(ticker)
            preparing = actor is UpdateActor.SYSTEM and self.repository.get_ticker_state(ticker.strip().upper()) is None
            if not massive_configured(found[1] if found else None, source.content_language or "en") and not preparing:
                raise ValueError("MASSIVE_TERMS_MISSING")
        current = self.repository.get_binding(binding_id, include_tombstoned=True)
        if (
            current is None
            and actor is not UpdateActor.SYSTEM
            and not legacy_default_profile
            and source.acquisition_mode
            in {AcquisitionMode.BY_SEARCH, AcquisitionMode.BY_DISTRIBUTION, AcquisitionMode.MASSIVE_DISTRIBUTION}
        ):
            from .monitoring_terms import MonitoringTermsService

            if MonitoringTermsService(self.repository).get(ticker) is None:
                raise ValueError("monitoring terms required before new search/distribution binding")
        if source.acquisition_mode.shared_distribution:
            if source_parameters not in (None, {}, source.default_parameters):
                raise ValueError("distribution entry parameters belong to SourceDefinition")
            if polling is not None and any(
                key != "enabled" and value != getattr(source.default_polling_config, key, None)
                for key, value in polling.items()
            ):
                raise ValueError("distribution polling interval belongs to SourceDefinition")
        parameters = dict(
            source.default_parameters if source_parameters is None else source_parameters
        )
        if source.source_id == "google_news_search_rss":
            parameters.setdefault("require_relevance", True)
        validate_parameter_schema(source.parameter_schema, parameters)
        if source.source_id == "corporate_ir_press_releases":
            from .corporate_ir.schema import endpoints

            endpoints(source, TickerSourceBinding(binding_id=binding_id, ticker=ticker,
                     source_id=source.source_id, source_parameters=parameters))
        data = {
            "binding_id": binding_id,
            "extra_relevance": (
                (current.extra_relevance if current else None)
                if extra_relevance is _UNSET_EXTRA_RELEVANCE else extra_relevance
            ),
            "ticker": ticker,
            "source_id": source.source_id,
            "source_parameters": parameters,
            "polling": (
                source.default_polling_config.model_dump() if polling is None else dict(polling)
            ),
            "streaming": (
                source.default_streaming_config.model_dump()
                if streaming is None
                else dict(streaming)
            ),
            "enabled": enabled,
            "version": 1 if current is None else current.version + 1,
            "source_version": source_version or source.version,
            "created_at": current.created_at if current else utc_now(),
            "updated_at": utc_now(),
            "updated_by": actor,
            "updated_reason": reason,
            "tombstoned_at": None,
        }
        binding = TickerSourceBinding.model_validate(data)
        self.repository.save_binding(binding)
        self._audit(
            "binding", binding.binding_id, "configure", actor, reason, binding.version, binding
        )
        return binding

    def update_binding(
        self,
        binding_id: str,
        patch: Mapping[str, object],
        *,
        actor: UpdateActor,
        reason: str | None = None,
    ) -> TickerSourceBinding:
        current = self.repository.get_binding(binding_id)
        if current is None:
            raise KeyError(f"binding not found: {binding_id}")
        updated = self._patched_binding(current, patch, actor=actor, reason=reason)
        source = self.require_source(updated.source_id)
        if source.acquisition_mode.shared_distribution:
            if updated.source_parameters != current.source_parameters:
                raise ValueError("distribution entry parameters belong to SourceDefinition")
            if updated.polling.target_interval_seconds != current.polling.target_interval_seconds:
                raise ValueError("distribution polling interval belongs to SourceDefinition")
        if updated.extra_relevance is not None and source.acquisition_mode is not AcquisitionMode.BY_DISTRIBUTION:
            raise ValueError("extra relevance requires by_distribution")
        validate_parameter_schema(source.parameter_schema, updated.source_parameters)
        if source.source_id == "corporate_ir_press_releases":
            from .corporate_ir.schema import endpoints

            endpoints(source, updated)
        self.repository.save_binding(updated)
        self._audit(
            "binding", updated.binding_id, "update", actor, reason, updated.version, updated
        )
        return updated

    def delete_binding(
        self, binding_id: str, *, actor: UpdateActor, reason: str | None = None
    ) -> TickerSourceBinding:
        current = self.repository.get_binding(binding_id)
        if current is None:
            raise KeyError(f"binding not found: {binding_id}")
        for _ in self.flush_binding(binding_id, force=True):
            pass
        updated = current.model_copy(
            update={
                "enabled": False,
                "tombstoned_at": utc_now(),
                "updated_at": utc_now(),
                "updated_by": actor,
                "updated_reason": reason,
                "version": current.version + 1,
            }
        )
        self.repository.save_binding(updated)
        self._audit("binding", binding_id, "tombstone", actor, reason, updated.version, updated)
        return updated

    def reset_binding_bootstrap(
        self, binding_id: str, *, actor: UpdateActor, reason: str | None = None
    ) -> PollState:
        binding = self.repository.get_binding(binding_id)
        if binding is None:
            raise KeyError(f"binding not found: {binding_id}")
        self.repository.reset_binding_baseline(binding_id)
        state = PollState(
            binding_id=binding.binding_id, source_id=binding.source_id, ticker=binding.ticker
        )
        self.repository.save_poll_state(state)
        self._audit(
            "binding", binding_id, "reset_bootstrap", actor, reason, binding.version, binding
        )
        return state

    # -- data plane ------------------------------------------------------------------

    async def accept_poll_result(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        result: PollResult,
        attempted_at: datetime | None = None,
        admission_context: AdmissionContext | None = None,
    ) -> PollExecutionResult:
        if self.live_queue is not None:
            return await self.accept_live_result(source=source,bindings=[binding],result=result,
                attempted_at=attempted_at,admission_context=admission_context)
        return await self.storage.call(
            self._accept_poll_result,
            source=source,
            binding=binding,
            result=result,
            attempted_at=attempted_at,
            admission_context=admission_context,
        )

    async def accept_live_result(self, *, source, bindings, result, attempted_at=None,
                                 admission_context=None, bootstrap=False, unit='HEAD'):
        """Shared entry for Collector-compatible closed sweeps; no legacy intake/run."""
        result=filter_google_news_result(source.source_id,result)
        result=self.hidden_news_policy.apply(source.source_id,result)
        observed=attempted_at or utc_now()
        def prepare():
            from .monitoring_terms import MonitoringTermsService
            terms=MonitoringTermsService(self.repository)
            targets=[]
            for binding in bindings:
                found=terms.get(binding.ticker)
                targets.append((binding.binding_id,binding.ticker,found[0] if found else 0))
            return self.live_queue.repository.prepare_input(source,targets,result.messages,
                observed_at=observed.isoformat(),unit=unit,bootstrap=bootstrap,admission=admission_context)
        prepared=await self.storage.prepare(prepare)
        keys=await self.storage.call(self.live_queue.repository.accept,prepared,_lane_priority=0)
        keys=[key+':'+binding.ticker for key in keys for binding in bindings]
        for failure in result.failures:
            await self.storage.call(self.repository.save_failure,failure)
        return PollExecutionResult(binding_id=bindings[0].binding_id,
            poll_run_id=str(result.acquisition_metadata.get('poll_run_id') or new_id('live-page')),
            collected_count=len(result.messages),queued_count=len(keys),enrichment_job_ids=keys,
            next_checkpoint=result.next_checkpoint,window_done=result.window_done,
            window_coverage='PARTIAL' if result.failures else result.window_coverage,
            error_code=result.failures[0].error_code if result.failures else None,
            site_access_deferred=result.site_access_deferred,
            site_access_deferred_reason=result.site_access_deferred_reason,
            site_access_retry_not_before=result.site_access_retry_not_before)

    def accept_observations(self, *, source, binding, messages, observed_at, poll_run_id,
                            admission_context=None, checkpoint=None, bootstrap=False):
        """Commit page observations/jobs before its cursor; leave poll health untouched."""
        with self.repository.atomic_intake():
            receipt = self._accept_poll_result(
                source=source, binding=binding,
                result=PollResult(messages=messages, acquisition_metadata={"poll_run_id": poll_run_id}),
                attempted_at=observed_at, admission_context=admission_context,
                persist_poll_state=False, bootstrap_override=bootstrap, strict_intake=True,
            )
            state = self.repository.get_poll_state(binding)
            updates = {
                "collected_count": state.collected_count + receipt.collected_count,
                "filtered_count": state.filtered_count + receipt.filtered_count,
                "published_count": state.published_count + receipt.published_count,
            }
            if checkpoint is not None and not (
                admission_context and admission_context.mode == "CLOSED_SWEEP"
            ):
                updates["checkpoint"] = checkpoint
            self.repository.save_poll_state(state.model_copy(update=updates))
            return receipt

    def _accept_poll_result(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        result: PollResult,
        attempted_at: datetime | None = None,
        admission_context: AdmissionContext | None = None,
        persist_poll_state: bool = True,
        bootstrap_override: bool | None = None,
        strict_intake: bool = False,
    ) -> PollExecutionResult:
        result = filter_google_news_result(source.source_id, result)
        result = self.hidden_news_policy.apply(source.source_id, result)
        now = attempted_at or utc_now()
        state = self.repository.get_poll_state(binding)
        bootstrap = not state.bootstrap_complete and not (
            admission_context and admission_context.mode == "CLOSED_SWEEP"
        )
        if bootstrap_override is not None:
            bootstrap = bootstrap_override
        output = PollExecutionResult(
            site_access_deferred=result.site_access_deferred,
            site_access_deferred_reason=result.site_access_deferred_reason,
            site_access_retry_not_before=result.site_access_retry_not_before,
            next_checkpoint=result.next_checkpoint,
            window_coverage=result.window_coverage,
            window_done=result.window_done,
            poll_run_id=str(result.acquisition_metadata.get("poll_run_id") or new_id("poll")),
            binding_id=binding.binding_id,
            crawler_execution_id=(
                str(result.acquisition_metadata["crawler_execution_id"])
                if result.acquisition_metadata.get("crawler_execution_id")
                else None
            ),
            collected_count=len(result.messages),
        )
        standard_revisions = 0
        poll_errors = [(failure.error_code, failure.error_message) for failure in result.failures]
        for failure in result.failures:
            self.repository.save_failure(failure)
            self._upsert_failure_alert(failure)
            output = output.model_copy(update={"invalid_count": output.invalid_count + 1})
        rejected = []
        observed_at = utc_now()
        inputs = [message.model_copy(update={"admission_context":admission_context or AdmissionContext()})
                  for message in result.messages]
        for input_message in self.repository.resolve_first_seen_many(inputs, binding.binding_id):
            reason = evaluate_admission(
                input_message.published_at,
                input_message.admission_context,
                utc_now(),
                input_message.publication_time_basis,
            )
            if reason and self.enrichment_queue_enabled and self.repository.reuse_unchanged_observation(
                input_message, binding,
                f"{self.enrichment_pipeline_version}:{source.version}:{binding.version}", observed_at
            ):
                continue
            if reason and not (self.enrichment_queue_enabled and self.repository.known_published_article(binding, input_message)):
                rejected.append((input_message, reason))
                output.filtered_count += 1
                continue
            try:
                input_bootstrap = bootstrap
                if source.source_id == 'yahoo_finance_news' and isinstance(
                    input_message.metadata.get('_poll_bootstrap'),bool
                ):
                    input_bootstrap = input_message.metadata['_poll_bootstrap']
                if self.enrichment_queue_enabled:
                    job, created = self.enqueue_enrichment(
                        source=source,
                        binding=binding,
                        message=input_message,
                        bootstrap=input_bootstrap,
                        poll_run_id=output.poll_run_id,
                        collected_at=observed_at,
                        first_seen_resolved=True,
                    )
                    if job is None:
                        continue
                    output.enrichment_job_ids.append(job.job_id)
                    if created:
                        output = output.model_copy(update={"queued_count": output.queued_count + 1})
                    continue
                ingest = self._accept_message(
                    source=source,
                    binding=binding,
                    message=input_message,
                    bootstrap=input_bootstrap,
                    collected_at=now,
                )
            except Exception as exc:
                if strict_intake:
                    raise
                failure = self._failure(
                    source=source,
                    binding=binding,
                    code=type(exc).__name__,
                    message=str(exc),
                    payload=input_message.raw_payload,
                )
                self.repository.save_failure(failure)
                self._upsert_failure_alert(failure)
                poll_errors.append((failure.error_code, failure.error_message))
                output = output.model_copy(update={"invalid_count": output.invalid_count + 1})
                continue
            updates: dict[str, int] = {}
            if ingest.standard_message_id and ingest.decision in {
                IngestDecision.INSERTED,
                IngestDecision.REVISION,
            }:
                standard_revisions += 1
            if ingest.decision is IngestDecision.INSERTED:
                updates["inserted_count"] = output.inserted_count + 1
            elif ingest.decision is IngestDecision.REVISION:
                updates["revision_count"] = output.revision_count + 1
            elif ingest.decision is IngestDecision.DUPLICATE:
                updates["duplicate_count"] = output.duplicate_count + 1
            elif ingest.decision is IngestDecision.BOOTSTRAP_SUPPRESSED:
                updates["bootstrap_suppressed_count"] = output.bootstrap_suppressed_count + 1
            elif ingest.decision is IngestDecision.FILTERED:
                updates["filtered_count"] = output.filtered_count + 1
            elif ingest.decision is IngestDecision.INVALID:
                updates["invalid_count"] = output.invalid_count + 1
                poll_errors.append(
                    (ingest.error_code or "message_ingest_invalid", "message ingestion rejected")
                )
            if ingest.stream_item_ids:
                updates["published_count"] = output.published_count + len(ingest.stream_item_ids)
            output = output.model_copy(update=updates)
        self.repository.record_admissions(rejected, binding.binding_id)
        if poll_errors:
            output.window_coverage = "PARTIAL"
        if not persist_poll_state:
            return output
        all_queries_failed = (
            result.acquisition_metadata.get("query_failure_count", 0) > 0
            and result.acquisition_metadata.get("query_success_count", 0) == 0
            and not result.messages
        )
        deferred_only = result.site_access_deferred and not poll_errors and not result.messages
        deferred_only = deferred_only or (
            result.acquisition_metadata.get("query_attempt_count") == 0
            and not poll_errors
            and not result.messages
        )
        checkpoint = (dict(state.checkpoint) if result.acquisition_metadata.get("durable_capture")
                      else {} if source.kind is SourceKind.CRAWLER else dict(result.next_checkpoint))
        checkpoint["_health_consecutive_degraded"] = (
            int(state.checkpoint.get("_health_consecutive_degraded", 0))
            if deferred_only
            else int(state.checkpoint.get("_health_consecutive_degraded", 0)) + 1
            if poll_errors
            else 0
        )
        if not checkpoint["_health_consecutive_degraded"]:
            checkpoint.pop("_health_consecutive_degraded")
        saved_state = state.model_copy(
            update={
                "status": (
                    state.status
                    if deferred_only
                    else PollStatus.FAILED
                    if all_queries_failed
                    else PollStatus.PARTIAL
                    if poll_errors
                    else PollStatus.SUCCEEDED
                ),
                "checkpoint": checkpoint,
                "bootstrap_complete": True,
                "last_attempt_at": now,
                "last_dispatch_at": now,
                "last_success_at": state.last_success_at
                if all_queries_failed or deferred_only
                else now,
                "last_failure_at": now if poll_errors else None,
                "failure_since": (state.failure_since or now) if poll_errors else None,
                "last_error_code": poll_errors[0][0] if poll_errors else None,
                "last_error_message": poll_errors[0][1][:1000] if poll_errors else None,
                "consecutive_failures": (
                    state.consecutive_failures
                    if deferred_only
                    else state.consecutive_failures + 1
                    if all_queries_failed
                    else 0
                ),
                "last_window_coverage": result.window_coverage,
                "collected_count": state.collected_count + output.collected_count,
                "filtered_count": state.filtered_count + output.filtered_count,
                "published_count": state.published_count + output.published_count,
                "last_standard_revision_count": standard_revisions,
                "updated_at": now,
            }
        )
        if deferred_only:
            saved_state = saved_state.model_copy(
                update={
                    "last_failure_at": state.last_failure_at,
                    "failure_since": state.failure_since,
                    "last_error_code": state.last_error_code,
                    "last_error_message": state.last_error_message,
                    "bootstrap_complete": state.bootstrap_complete,
                }
            )
        if admission_context and admission_context.mode == "CLOSED_SWEEP":
            # Sweep cursors belong to the durable sweep receipt, not the
            # realtime cursor. Health observations still describe actual I/O.
            sweep_health_checkpoint = dict(state.checkpoint)
            if checkpoint.get("_health_consecutive_degraded"):
                sweep_health_checkpoint["_health_consecutive_degraded"] = checkpoint[
                    "_health_consecutive_degraded"
                ]
            else:
                sweep_health_checkpoint.pop("_health_consecutive_degraded", None)
            saved_state = saved_state.model_copy(
                update={
                    "checkpoint": sweep_health_checkpoint,
                    "bootstrap_complete": state.bootstrap_complete,
                }
            )
        self.repository.save_poll_state(saved_state)
        if not all_queries_failed and not deferred_only:
            self.repository.resolve_alert(f"poll_failure:{binding.binding_id}")
        self._refresh_source_failure_alert(source.source_id, now=now)
        from doxagent.source_maintenance.signals import poll

        poll(source, binding, result, output, now, admission_context)
        return output

    def enqueue_enrichment(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        message: RawMessageInput,
        bootstrap: bool,
        poll_run_id: str,
        collected_at: datetime | None = None,
        first_seen_resolved: bool = False,
    ) -> tuple[EnrichmentJob | None, bool]:
        """Durably stage provider output before any network enrichment work."""

        message = dedup.article_identity(message, source.source_id, default_language=source.content_language)
        if google_news_message_blocked(source.source_id, message):
            return None, False
        if self.live_queue is not None:
            now = collected_at or utc_now()
            task_at = utc_now()
            job = EnrichmentJob(job_id=new_id("compat"), intake_key=new_id("compat-input"),
                poll_run_id=poll_run_id, source=source, binding=binding, message=message,
                provider_raw_hash=sha256_text(canonical_json(message.raw_payload)),
                bootstrap=bootstrap, created_at=now, first_task_at=task_at, updated_at=now, last_seen_at=now,
                not_before=now, deadline_at=task_at + timedelta(seconds=180),
                pipeline_version=self.enrichment_pipeline_version,
                fetch_budget_seconds=90)
            return self.live_queue.enqueue_compatibility_input(job)
        with self.repository.atomic_intake():
            now = collected_at or utc_now()
            if source.source_id == "sec_edgar" and message.published_at >= binding.created_at:
                # A filing accepted after subscription is new even when the
                # first HEAD has not yet established its empty baseline.
                bootstrap = False
            if not first_seen_resolved:
                message = self.repository.resolve_first_seen(message, binding.binding_id)
            policy = f"{self.enrichment_pipeline_version}:{source.version}:{binding.version}"
            if self.repository.reuse_unchanged_observation(message, binding, policy, now):
                return None, False
            known_article = self.repository.known_published_article(binding, message)
            reason = evaluate_admission(
                message.published_at,
                message.admission_context,
                utc_now(),
                message.publication_time_basis,
            )
            if reason and not known_article:
                self.repository.record_admission(
                    message, reason, "ENRICHMENT_INTAKE", binding.binding_id
                )
                return None, False
            clean_metadata = dict(message.metadata)
            clean_metadata.pop("v2_body_completion", None)
            clean_metadata["body_observation_source_id"] = source.source_id
            if source.content_language and not (clean_metadata.get('language') or clean_metadata.get('identity_evidence',{}).get('language')):
                clean_metadata['language']=source.content_language.strip().lower()
            clean_metadata["intake_policy"] = policy
            from doxagent.content_enrichment.native import native_article

            clean_metadata["body_not_applicable"] = source.content_enrichment_mode.value == "skip" or (
                clean_metadata.get("identity_evidence",{}).get("url_kind") == "generic" and not native_article(message))
            clean = message.model_copy(update={"metadata": clean_metadata})
            from .body_results import ArticleBodyResults

            body_results = ArticleBodyResults(self.repository)
            body_result, work_kind = body_results.schedule(
                clean, source.source_id, now=utc_now(), known_article=known_article
            )
            if work_kind == 'recheck' or (work_kind == 'reuse' and known_article):
                return None, False
            clean = clean.model_copy(update={"metadata": {
                **clean.metadata, "article_body_result_key": body_result["fetch_key"],
            }})
            identity_key = identity_key_for(source.source_id, clean)
            provider_raw_hash = sha256_text(canonical_json(clean.raw_payload))
            intake_key = sha256_text(canonical_json({
                "binding_id": binding.binding_id, "identity_key": identity_key,
                "fetch_key": body_result["fetch_key"], "check_seq": body_result["check_seq"],
            }))
            clean = clean.model_copy(update={"metadata": {
                **clean.metadata, "enrichment_intake_key": intake_key,
            }})
            reused = self.repository.observe_input(
                clean,
                ticker=binding.ticker,
                source_id=source.source_id,
                identity_key=identity_key,
                now=now,
            )
            if reused and not body_result.get("content"):
                body_result = body_results.adopt_legacy(clean, source.source_id, binding.ticker, now=utc_now())
                if body_results.reusable(body_result,clean,utc_now()):
                    work_kind = "reuse"
            task_at = utc_now()
            job = EnrichmentJob(
                job_id="enrich-" + intake_key,
                intake_key=intake_key,
                poll_run_id=poll_run_id,
                source=source,
                binding=binding,
                message=clean,
                provider_raw_hash=provider_raw_hash,
                bootstrap=bootstrap,
                created_at=now,
                first_task_at=task_at,
                updated_at=now,
                last_seen_at=now,
                not_before=now,
                deadline_at=task_at + timedelta(seconds=180),
                pipeline_version=self.enrichment_pipeline_version,
                fetch_budget_seconds=90,
                body_result_key=body_result["fetch_key"],
                known_article_raw_id=known_article.raw_message_id if known_article else None,
                work_kind=("recheck" if known_article else "new_article") if work_kind == "reuse" else work_kind,
            )
            if reused and work_kind == "reuse":
                return job, False
            saved, created = self.repository.enqueue_enrichment_job(job)
            if created and known_article and work_kind != "reuse":
                self.repository.mark_article_check_pending(known_article.raw_message_id)
            return saved,created

    @staticmethod
    def _validate_source_adapter(source: SourceDefinition) -> None:
        is_crawler_ref = source.adapter_ref.startswith("crawler:")
        is_builtin_ref = source.adapter_ref.startswith("builtin:")
        is_site_ref = source.adapter_ref == "site:auto"
        if source.kind is SourceKind.CRAWLER and not (
            is_crawler_ref or is_builtin_ref or is_site_ref
        ):
            raise ValueError(
                "crawler sources must use adapter_ref crawler:<crawler_id>, builtin:, or site:auto"
            )
        if source.kind is SourceKind.API and is_crawler_ref:
            raise ValueError("API sources may not use a crawler adapter_ref")

    async def accept_message(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        message: RawMessageInput,
        bootstrap: bool,
        collected_at: datetime | None = None,
        trusted_enrichment: bool = False,
        enrichment_input: RawMessageInput | None = None,
        enrichment_claim: tuple[str, str] | None = None,
        known_article_raw_id: str | None = None,
    ) -> IngestResult:
        result = await self.storage.call(
            self._accept_message,
            source=source,
            binding=binding,
            message=message,
            bootstrap=bootstrap,
            collected_at=collected_at,
            trusted_enrichment=trusted_enrichment,
            enrichment_input=enrichment_input,
            enrichment_claim=enrichment_claim,
            known_article_raw_id=known_article_raw_id,
            _lane_priority=0 if trusted_enrichment and not bootstrap and not known_article_raw_id else 1,
        )
        await self.record_consumable(result, message)
        return result

    async def record_consumable(self, result, message):
        """A fresh post-commit read proves availability; it does not claim consumer execution."""
        if result.decision is not IngestDecision.INSERTED or not result.stream_item_ids:
            return
        items = await self.storage.read(
            self.repository.read_only,
            lambda: [self.repository.get_stream_item(key) for key in result.stream_item_ids],
        )
        readable = utc_now()
        if not all(item and item.members for item in items):
            raise RuntimeError("committed_stream_not_readable")
        payload = {
            "standard_message_id": result.standard_message_id,
            "raw_message_id": result.raw_message_id,
            "readable_at": readable.isoformat(),
            "basis": "POST_COMMIT_BUS_STREAM_READ",
            "consumer_claimed": False,
            "pipeline_trace": message.metadata.get("pipeline_trace", {}),
            "streams": [
                {
                    "ticker": item.item.ticker,
                    "offset": item.item.stream_offset,
                    "stream_item_id": item.item.stream_item_id,
                    "body_outcomes": [
                        m.metadata.get("media_enrichment", {}).get("outcome") for m in item.members
                    ],
                }
                for item in items
            ],
        }
        await self.storage.call(
            self.repository.save_audit,
            AuditRecord(
                entity_type="message_delivery",
                entity_id=result.standard_message_id or result.raw_message_id,
                action="CONSUMABLE",
                actor=UpdateActor.SYSTEM,
                payload=payload,
            ),
        )

    def prepare_raw_message(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        message: RawMessageInput,
        bootstrap: bool,
        collected_at: datetime | None = None,
        trusted_enrichment: bool = False,
        enrichment_input: RawMessageInput | None = None,
        enrichment_claim: tuple[str, str] | None = None,
        known_article_raw_id: str | None = None,
        first_seen_resolved: bool = False,
        published_article_update: bool = False,
        record_rejection: bool = True,
    ) -> RawMessage | IngestResult:
        from doxagent.content_enrichment.publisher_cleanup import clean_message
        message = clean_message(message)
        now = collected_at or utc_now()
        if not first_seen_resolved:
            message = self.repository.resolve_first_seen(message, binding.binding_id)
        reason = evaluate_admission(
            message.published_at,
            message.admission_context,
            utc_now(),
            message.publication_time_basis,
        )
        if known_article_raw_id:
            known = self.repository.known_published_article(binding, message)
            live_binding = self.repository.get_binding(binding.binding_id)
            live_source = self.repository.get_source(source.source_id)
            if (not trusted_enrichment or not live_binding or not live_binding.enabled
                    or not live_source or not live_source.enabled
                    or not known or known.raw_message_id != known_article_raw_id):
                raise RuntimeError("known_article_revision_not_authorized")
        if reason and not known_article_raw_id and not published_article_update:
            if record_rejection:
                self.repository.record_admission(message, reason, "RAW_INTAKE", binding.binding_id)
            return IngestResult(decision=IngestDecision.FILTERED, error_code=reason)
        # Provider metadata cannot forge internal completion-attempt evidence. Network
        # enrichment has exactly one execution path: the durable ContentEnrichmentHub.
        metadata = dict(message.metadata)
        metadata.pop("fast_match_v1", None)
        if not trusted_enrichment:
            metadata.pop("v2_body_completion", None)
        original = dedup.article_identity(
            enrichment_input if trusted_enrichment and enrichment_input else message, source.source_id,
            default_language=source.content_language)
        if language := dedup.language(original, source.source_id):
            metadata.setdefault('language', language)
        evidence = dedup.content_evidence(message, original)
        evidence["checked_at"] = utc_now().isoformat()
        metadata["content_evidence"] = evidence
        identity_evidence = dict(original.metadata.get("identity_evidence", {}))
        identity_evidence["original_url"] = original.url
        identity_evidence["original_raw_url"] = original.raw_url or original.url
        # Only successful article-identity validation establishes redirect/publisher aliases.
        enrichment = metadata.get("media_enrichment", {})
        if (
            trusted_enrichment
            and enrichment.get("succeeded")
            and enrichment.get("identity_match") == "supported"
        ):
            identity_evidence['url_kind'] = 'article'
            identity_evidence["verified_urls"] = list(
                dict.fromkeys(
                    [
                        *identity_evidence.get("verified_urls", []),
                        original.url,
                        message.url,
                        *[
                            hop["to_url"]
                            for hop in enrichment.get("source_chain", [])
                            if hop.get("to_url")
                        ],
                    ]
                )
            )
        metadata["identity_evidence"] = identity_evidence
        materialized = message.model_copy(
            update={
                "metadata": metadata,
                "body": evidence.get("article_body") or evidence.get("summary") or "",
                "summary": evidence.get("summary"),
            }
        )
        effective_source = materialized.publisher_name or materialized.source or source.display_name
        publisher_name = materialized.publisher_name or materialized.source or source.display_name
        resolved_domain = urlparse(materialized.url).hostname
        materialized = RawMessageInput.model_validate(
            {
                **materialized.model_dump(),
                "body": materialized.fallback_body,
                "source": effective_source,
                "publisher_name": publisher_name,
            }
        )
        raw_hash = sha256_text(canonical_json(materialized.raw_payload))
        identity_input = (
            enrichment_input if trusted_enrichment and enrichment_input else materialized
        )
        raw = RawMessage(
            admission_context=materialized.admission_context,
            publication_time_basis=materialized.publication_time_basis,
            raw_message_id=new_id("raw"),
            ticker=binding.ticker,
            source_id=source.source_id,
            binding_id=binding.binding_id,
            source_definition_version=source.version,
            external_id=materialized.external_id,
            source_item_key=source_item_key_for(source.source_id, identity_input),
            identity_key=identity_key_for(source.source_id, identity_input),
            content_hash=content_hash_for(materialized),
            raw_hash=raw_hash,
            title=materialized.title,
            body=materialized.fallback_body,
            source=effective_source,
            source_name=materialized.source_name,
            publisher_name=publisher_name,
            resolved_domain=resolved_domain,
            url=materialized.url,
            published_at=materialized.published_at,
            collected_at=now,
            raw_payload=materialized.raw_payload,
            metadata=materialized.metadata,
            streaming_config=binding.streaming,
            first_seen_at=now,
            last_seen_at=now,
            bootstrap_suppressed=bootstrap,
        )
        return raw

    def _accept_message(
        self,
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        message: RawMessageInput,
        bootstrap: bool,
        collected_at: datetime | None = None,
        trusted_enrichment: bool = False,
        enrichment_input: RawMessageInput | None = None,
        enrichment_claim: tuple[str, str] | None = None,
        known_article_raw_id: str | None = None,
    ) -> IngestResult:
        prepared = self.prepare_raw_message(source=source,binding=binding,message=message,
            bootstrap=bootstrap,collected_at=collected_at,trusted_enrichment=trusted_enrichment,
            enrichment_input=enrichment_input,enrichment_claim=enrichment_claim,
            known_article_raw_id=known_article_raw_id)
        if isinstance(prepared, IngestResult):
            return prepared
        raw = prepared
        now = collected_at or utc_now()
        decision, persisted = (
            self.repository.record_raw(raw, enrichment_claim=enrichment_claim,
                **({"known_article_raw_id":known_article_raw_id} if known_article_raw_id else {}))
            if enrichment_claim
            else self.repository.record_raw(raw,
                **({"known_article_raw_id":known_article_raw_id} if known_article_raw_id else {}))
        )
        if known_article_raw_id and (
            decision is not IngestDecision.DUPLICATE or persisted.raw_message_id != known_article_raw_id
        ):
            raise RuntimeError("known_article_revision_identity_changed")
        if decision is IngestDecision.DUPLICATE:
            if persisted.processing_status in {
                RawProcessingStatus.PENDING,
                RawProcessingStatus.PROCESSING,
                RawProcessingStatus.FAILED,
            }:
                return self._complete_persisted_raw(persisted, decision=decision)
            return IngestResult(decision=decision, raw_message_id=persisted.raw_message_id)
        if not persisted.title and not persisted.body:
            unavailable_metadata = dict(persisted.metadata)
            unavailable_metadata["content_unavailable"] = {
                "reason": "missing_title_and_body",
                "recorded_at": now.isoformat(),
            }
            completed = persisted.model_copy(
                update={
                    "processing_status": RawProcessingStatus.COMPLETED,
                    "metadata": unavailable_metadata,
                }
            )
            self.repository.save_raw(completed)
            return IngestResult(decision=decision, raw_message_id=completed.raw_message_id)
        if bootstrap:
            self.repository.add_baseline(persisted)
            completed = persisted.model_copy(
                update={"processing_status": RawProcessingStatus.COMPLETED}
            )
            self.repository.save_raw(completed)
            return IngestResult(
                decision=IngestDecision.BOOTSTRAP_SUPPRESSED,
                raw_message_id=persisted.raw_message_id,
            )
        processing = persisted.model_copy(
            update={
                "processing_status": RawProcessingStatus.PROCESSING,
                "processing_attempts": persisted.processing_attempts + 1,
            }
        )
        self.repository.save_raw(processing)
        try:
            standard = self._standardize(processing)
            stream_item = self.repository.finalize_standard(
                raw=processing,
                message=standard,
                streaming=processing.streaming_config,
            )
            stream_ids = [stream_item.stream_item_id] if stream_item else []
            if processing.streaming_config.publication_mode is PublicationMode.BUFFERED:
                stream_ids.extend(
                    item.stream_item_id for item in self.flush_binding(binding.binding_id)
                )
            return IngestResult(
                decision=decision,
                raw_message_id=processing.raw_message_id,
                standard_message_id=standard.standard_message_id,
                stream_item_ids=stream_ids,
            )
        except Exception as exc:
            self.repository.save_raw(
                processing.model_copy(
                    update={
                        "processing_status": RawProcessingStatus.FAILED,
                        "processing_error": str(exc)[:1000],
                    }
                )
            )
            raise

    def _complete_persisted_raw(
        self,
        raw: RawMessage,
        *,
        decision: IngestDecision,
    ) -> IngestResult:
        """Close the crash window without depending on the scheduler recovery loop."""

        if raw.bootstrap_suppressed:
            self.repository.add_baseline(raw)
            self.repository.save_raw(
                raw.model_copy(update={"processing_status": RawProcessingStatus.COMPLETED})
            )
            return IngestResult(decision=decision, raw_message_id=raw.raw_message_id)
        if not raw.title and not raw.body:
            unavailable_metadata = dict(raw.metadata)
            unavailable_metadata["content_unavailable"] = {
                "reason": "missing_title_and_body",
                "recorded_at": utc_now().isoformat(),
            }
            self.repository.save_raw(
                raw.model_copy(
                    update={
                        "processing_status": RawProcessingStatus.COMPLETED,
                        "metadata": unavailable_metadata,
                    }
                )
            )
            return IngestResult(decision=decision, raw_message_id=raw.raw_message_id)
        processing = raw.model_copy(
            update={
                "processing_status": RawProcessingStatus.PROCESSING,
                "processing_attempts": raw.processing_attempts + 1,
            }
        )
        self.repository.save_raw(processing)
        standard = self.repository.get_standard_for_raw(processing.raw_message_id)
        if standard is None:
            standard = self._standardize(processing)
        stream_item = self.repository.finalize_standard(
            raw=processing,
            message=standard,
            streaming=processing.streaming_config,
        )
        return IngestResult(
            decision=decision,
            raw_message_id=processing.raw_message_id,
            standard_message_id=standard.standard_message_id,
            stream_item_ids=[stream_item.stream_item_id] if stream_item else [],
        )

    def retry_pending_raw(self, *, limit: int = 100, source_id: str | None = None) -> int:
        """Complete durable Raw rows left pending by an interrupted process."""

        count = 0
        values = [
            *self.repository.list_raw(status=RawProcessingStatus.PENDING, limit=limit),
            *self.repository.list_raw(status=RawProcessingStatus.PROCESSING, limit=limit),
            *self.repository.list_raw(status=RawProcessingStatus.FAILED, limit=limit),
        ]
        for raw in values[:limit]:
            if source_id is not None and raw.source_id != source_id:
                continue
            if raw.bootstrap_suppressed:
                self.repository.add_baseline(raw)
                self.repository.save_raw(
                    raw.model_copy(update={"processing_status": RawProcessingStatus.COMPLETED})
                )
                count += 1
                continue
            standard = self.repository.get_standard_for_raw(raw.raw_message_id)
            if standard is None:
                standard = self._standardize(raw)
            self.repository.finalize_standard(
                raw=raw,
                message=standard,
                streaming=raw.streaming_config,
            )
            count += 1
        return count

    def flush_due_buffers(self, *, now: datetime | None = None) -> list[str]:
        current = now or utc_now()
        published: list[str] = []
        for binding_id in self.repository.list_buffer_binding_ids():
            binding = self.repository.get_binding(binding_id, include_tombstoned=True)
            if binding is None:
                continue
            buffered = self.repository.list_buffer(binding_id)
            if not buffered:
                continue
            oldest = min(added for _, added in buffered)
            due = (
                current - oldest.astimezone(UTC)
            ).total_seconds() >= binding.streaming.buffer.max_wait_seconds
            if due:
                published.extend(
                    item.stream_item_id for item in self.flush_binding(binding_id, force=True)
                )
        return published

    def flush_binding(self, binding_id: str, *, force: bool = False) -> list[StreamItem]:
        binding = self.repository.get_binding(binding_id, include_tombstoned=True)
        if binding is None:
            return []
        entries = self.repository.list_buffer(binding_id)
        if not entries:
            return []
        if not force and len(entries) < binding.streaming.buffer.max_items:
            return []
        messages = [message for message, _ in entries]
        from doxagent.v2_control.mirror import state_in

        with self.repository._connect() as db:
            control = state_in(db, binding.ticker)
        boundary = (control or {}).get("mode_effective_at")
        if boundary:
            cutoff = datetime.fromisoformat(boundary)
            groups = (
                [message for message in messages if message.normalized_at < cutoff],
                [message for message in messages if message.normalized_at >= cutoff],
            )
            batches = [
                batch for group in groups if group for batch in self._pack_buffer(binding, group)
            ]
        else:
            batches = self._pack_buffer(binding, messages)
        # A compiled Case must have exactly one business owner.
        grouped: list[list[StandardMessage]] = []
        for batch in batches:
            owner_groups: dict[str, list[StandardMessage]] = {}
            for message in batch:
                owner = (
                    message.admission_context.model_dump_json()
                    if message.admission_context
                    else "legacy"
                )
                owner_groups.setdefault(owner, []).append(message)
            grouped.extend(owner_groups.values())
        published = [self.repository.publish_buffered(binding.ticker, batch) for batch in grouped]
        return [item for item in published if item is not None]

    def pending_stream(
        self, consumer_id: str, ticker: str, *, limit: int = 100, headers_only: bool = False
    ) -> list[MaterializedStreamItem]:
        cursor = self.repository.get_consumer_offset(consumer_id, ticker)
        return self.repository.read_stream(ticker, after_offset=cursor.stream_offset, limit=limit, **({"headers_only":True} if headers_only else {}))

    def commit_stream(self, consumer_id: str, item: MaterializedStreamItem) -> None:
        self.repository.commit_consumer_offset(
            consumer_id, item.item.ticker, item.item.stream_offset
        )

    def seek_consumer_to_tail(self, consumer_id: str, ticker: str) -> int:
        offset = self.repository.latest_stream_offset(ticker)
        self.repository.commit_consumer_offset(consumer_id, ticker, offset)
        return offset

    def initialize_runtime_cursor(self, consumer_id: str, ticker: str) -> int:
        return self.repository.initialize_runtime_cursor(consumer_id, ticker)

    # -- helpers ---------------------------------------------------------------------

    def _patched_binding(
        self,
        binding: TickerSourceBinding,
        patch: Mapping[str, object],
        *,
        actor: UpdateActor,
        reason: str | None,
    ) -> TickerSourceBinding:
        forbidden = {"binding_id", "ticker", "source_id", "created_at", "version"} & set(patch)
        if forbidden:
            raise ValueError(f"immutable binding field(s): {', '.join(sorted(forbidden))}")
        value = binding.model_dump()
        value.update(dict(patch))
        value.update(
            {
                "version": binding.version + 1,
                "updated_at": utc_now(),
                "updated_by": actor,
                "updated_reason": reason,
            }
        )
        return TickerSourceBinding.model_validate(value)

    @staticmethod
    def _standardize(raw: RawMessage) -> StandardMessage:
        return StandardMessage(
            admission_context=raw.admission_context,
            publication_time_basis=raw.publication_time_basis,
            standard_message_id=new_id("std"),
            raw_message_id=raw.raw_message_id,
            ticker=raw.ticker,
            source_id=raw.source_id,
            binding_id=raw.binding_id,
            source_definition_version=raw.source_definition_version,
            external_id=raw.external_id,
            source_item_key=raw.source_item_key,
            revision=raw.revision,
            title=raw.title,
            body=raw.body,
            source=raw.source,
            source_name=raw.source_name,
            publisher_name=raw.publisher_name,
            resolved_domain=raw.resolved_domain,
            url=raw.url,
            published_at=raw.published_at,
            collected_at=raw.collected_at,
            metadata=({k: v for k, v in raw.metadata.items() if k != "fast_match_v1"}
                      if "fast_match_v1" in raw.metadata else raw.metadata),
        )

    def _pack_buffer(
        self, binding: TickerSourceBinding, messages: Sequence[StandardMessage]
    ) -> list[list[StandardMessage]]:
        ordered = sorted(enumerate(messages), key=lambda pair: (pair[1].published_at, pair[0]))
        batches: list[list[StandardMessage]] = []
        current: list[StandardMessage] = []
        limit = binding.streaming.buffer.max_compiled_body_chars
        for _, message in ordered:
            candidate = [*current, message]
            members = [self._member_for_size(value, index) for index, value in enumerate(candidate)]
            if current and compiled_body_length_for_members(members) > limit:
                batches.append(current)
                current = [message]
            else:
                current = candidate
            if len(current) >= binding.streaming.buffer.max_items:
                batches.append(current)
                current = []
        if current:
            batches.append(current)
        for batch in batches:
            members = [self._member_for_size(value, index) for index, value in enumerate(batch)]
            if len(batch) == 1 and compiled_body_length_for_members(members) > limit:
                self.repository.upsert_alert(
                    OperationalAlert(
                        alert_key=f"oversized_message:{batch[0].standard_message_id}",
                        severity=AlertSeverity.WARNING,
                        code="compiled_message_oversized",
                        message=(
                            "single message exceeds max_compiled_body_chars and was "
                            "published intact"
                        ),
                        source_id=batch[0].source_id,
                        binding_id=batch[0].binding_id,
                        metadata={
                            "compiled_chars": compiled_body_length_for_members(members),
                            "limit": limit,
                        },
                    )
                )
        return batches

    @staticmethod
    def _member_for_size(message: StandardMessage, index: int) -> MaterializedStreamMember:
        return MaterializedStreamMember(
            stream_item_id="size_estimate",
            member_index=index,
            standard_message_id=message.standard_message_id,
            source_id=message.source_id,
            binding_id=message.binding_id,
            title=message.title,
            body=message.body,
            source=message.source,
            source_name=message.source_name,
            publisher_name=message.publisher_name,
            resolved_domain=message.resolved_domain,
            url=message.url,
            published_at=message.published_at,
        )

    @staticmethod
    def _failure(
        *,
        source: SourceDefinition,
        binding: TickerSourceBinding,
        code: str,
        message: str,
        payload: dict[str, object],
    ) -> AcquisitionFailure:
        return AcquisitionFailure(
            source_id=source.source_id,
            binding_id=binding.binding_id,
            ticker=binding.ticker,
            error_code=code,
            error_message=message[:1000],
            raw_hash=sha256_text(canonical_json(payload)),
            original_payload=payload,
        )

    def _upsert_failure_alert(self, failure: AcquisitionFailure) -> None:
        self.repository.upsert_alert(
            OperationalAlert(
                alert_key=f"acquisition:{failure.binding_id}:{failure.error_code}",
                severity=AlertSeverity.WARNING,
                code=failure.error_code,
                message=failure.error_message,
                source_id=failure.source_id,
                binding_id=failure.binding_id,
                metadata={"failure_id": failure.failure_id},
            )
        )

    def record_poll_failure(
        self,
        binding: TickerSourceBinding,
        *,
        code: str,
        message: str,
        attempted_at: datetime | None = None,
        acquisition_unit: str | None = None,
        source_version: int | None = None,
    ) -> PollState:
        now = attempted_at or utc_now()
        if source_version is not None and not self.repository.poll_generation_matches(
            binding.source_id,source_version,binding.binding_id,binding.version
        ):
            return self.repository.get_poll_state(binding)
        state = (self.repository.get_poll_unit_state(binding,acquisition_unit)
                 if acquisition_unit else self.repository.get_poll_state(binding))
        updated = state.model_copy(
            update={
                "status": PollStatus.FAILED,
                "last_standard_revision_count": None,
                "last_attempt_at": now,
                "last_dispatch_at": now,
                "last_failure_at": now,
                "failure_since": state.failure_since or now,
                "last_error_code": code,
                "last_error_message": message[:1000],
                "consecutive_failures": state.consecutive_failures + 1,
                "updated_at": now,
                'source_definition_version':source_version or state.source_definition_version,
                'binding_version':binding.version,
            }
        )
        if acquisition_unit:
            if self.repository.save_poll_unit_state(updated,acquisition_unit) is False:
                return self.repository.get_poll_state(binding)
        else:
            self.repository.save_poll_state(updated)
        from doxagent.source_maintenance.signals import poll_failure

        poll_failure(binding, code, message, now)
        if (
            updated.failure_since is not None
            and (now - updated.failure_since).total_seconds() >= binding.polling.alert_after_seconds
        ):
            self.repository.upsert_alert(
                OperationalAlert(
                    alert_key=f"poll_failure:{binding.binding_id}",
                    severity=AlertSeverity.ERROR,
                    code="source_poll_failure",
                    message=message[:1000],
                    source_id=binding.source_id,
                    binding_id=binding.binding_id,
                    metadata={
                        "error_code": code,
                        "consecutive_failures": updated.consecutive_failures,
                    },
                )
            )
        self._refresh_source_failure_alert(
            binding.source_id,
            now=now,
            latest_code=code,
            latest_message=message,
        )
        return updated

    def _refresh_source_failure_alert(
        self,
        source_id: str,
        *,
        now: datetime,
        latest_code: str | None = None,
        latest_message: str | None = None,
    ) -> None:
        source = self.repository.get_source(source_id)
        if source is None:
            return
        group_sources = {
            value.source_id
            for value in self.repository.list_sources()
            if value.scheduler_group == source.scheduler_group
        }
        recent_cutoff = now - timedelta(minutes=5)
        failures = [
            state
            for state in self.repository.list_poll_states()
            if state.source_id in group_sources
            and state.status is PollStatus.FAILED
            and state.last_failure_at is not None
            and state.last_failure_at >= recent_cutoff
        ]
        key = f"source_poll_failure:{source.scheduler_group}"
        if len(failures) < 3:
            self.repository.resolve_alert(key)
            return
        self.repository.upsert_alert(
            OperationalAlert(
                alert_key=key,
                severity=AlertSeverity.ERROR,
                code="source_poll_failure_aggregate",
                message=(latest_message or f"multiple bindings failed in {source.scheduler_group}")[
                    :1000
                ],
                source_id=source.source_id,
                scheduler_group=source.scheduler_group,
                metadata={
                    "latest_error_code": latest_code,
                    "affected_bindings": sorted(state.binding_id for state in failures),
                    "affected_tickers": sorted({state.ticker for state in failures}),
                },
            )
        )

    def _audit(
        self,
        entity_type: str,
        entity_id: str,
        action: str,
        actor: UpdateActor,
        reason: str | None,
        version: int | None,
        value: object,
    ) -> None:
        payload = value.model_dump(mode="json") if hasattr(value, "model_dump") else {}
        self.repository.save_audit(
            AuditRecord(
                entity_type=entity_type,
                entity_id=entity_id,
                action=action,
                actor=actor,
                reason=reason,
                version=version,
                payload=payload,
            )
        )


__all__ = ["MessageBusV2Service"]
