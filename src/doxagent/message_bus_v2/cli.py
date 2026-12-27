"""Independent Message Bus v2 worker CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
from pathlib import Path
from typing import Any

import yaml

from doxagent.message_bus_v2.factory import build_message_bus_v2_runtime
from doxagent.message_bus_v2.monitoring_terms import (
    MonitoringTermsService,
    TickerMonitoringTerms,
)
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import AcquisitionMode, RawMessageInput
from doxagent.message_bus_v2.search_plan import build_query_plan
from doxagent.settings import DoxAgentSettings


async def _run_worker(settings: DoxAgentSettings, *, once: bool) -> int:
    if not settings.message_bus_v2_enabled:
        if once:
            return 0
        stop = _worker_stop_event()
        print("Message Bus v2 is disabled; worker is idle.")
        await stop.wait()
        return 0
    from . import publisher_http
    publisher_http.PROCESS_ROLE='sweep' if settings.message_bus_v2_collection_plane_enabled else 'collector'
    runtime = build_message_bus_v2_runtime(settings)
    try:
        if once:
            results = await runtime.scheduler.run_once()
            print(json.dumps([item.model_dump(mode="json") for item in results]))
            return 0
        stop = _worker_stop_event()
        await runtime.scheduler.run_forever(
            loop_sleep_seconds=settings.message_bus_v2_worker_sleep_seconds,
            stop=stop,
        )
        return 0
    finally:
        await runtime.close()


async def _run_collector(settings):
    from doxagent.crawler_plane.factory import build_crawler_plane_service
    from .adapters import AdapterRegistry
    from .factory import build_message_bus_v2_service
    from .collection_plane.worker import Collector
    from .collection_plane.store import path_for
    from doxagent.trade_execution.worker import WriterLock
    repository,service=build_message_bus_v2_service(settings)
    crawler=build_crawler_plane_service(settings,message_bus=service)
    adapters=AdapterRegistry(settings,adapter_root=settings.message_bus_v2_adapter_root,crawler_plane=crawler)
    try:
        with WriterLock(Path(str(path_for(repository.path))+'.collector')):
            await Collector(settings,adapters).run(_worker_stop_event())
    finally:
        await adapters.close()
        await crawler.close()
        repository.close()


def _worker_stop_event() -> asyncio.Event:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        resolved = getattr(signal, name, None)
        if resolved is not None:
            try:
                loop.add_signal_handler(resolved, stop.set)
            except NotImplementedError:
                pass
    return stop


def main() -> None:
    parser = argparse.ArgumentParser(description="DoxAgent Message Bus v2 worker")
    parser.add_argument(
        "command",
        choices=(
            "run-worker", "run-collector", "run-once", "status", "terms", "distribution", "migration", "collection"
        ),
    )
    parser.add_argument("action", nargs="?")
    parser.add_argument("--file")
    parser.add_argument("--ticker")
    parser.add_argument("--source")
    parser.add_argument("--actor", default="user")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--backup-dir")
    parser.add_argument("--article")
    parser.add_argument("--language")
    parser.add_argument("--until", help="ISO 8601 deadline including timezone")
    parser.add_argument("--reason")
    args = parser.parse_args()
    if args.command == 'run-collector':
        settings=DoxAgentSettings()
        if not settings.message_bus_v2_collection_plane_enabled:
            parser.error('run-collector requires the collection plane flag')
        asyncio.run(_run_collector(settings))
        return
    settings = DoxAgentSettings()
    output: Any
    if args.command == "collection":
        from datetime import datetime

        from .collection_override import CollectionControl

        control = CollectionControl(MessageBusV2Repository(settings.message_bus_v2_sqlite_path))
        try:
            if args.action == "status":
                output = control.status()
            elif args.action == "history":
                output = control.history(args.limit)
            elif args.action in {"enable", "disable"}:
                output = control.update(
                    enabled=args.action == "enable", actor=args.actor, reason=args.reason or "",
                    expires_at=datetime.fromisoformat(args.until) if args.until else None,
                    tickers=(args.ticker or "").split(","), sources=(args.source or "").split(","),
                )
            else:
                parser.error("collection action must be enable/disable/status/history")
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(output, ensure_ascii=False))
        return
    if args.command == "migration":
        from doxagent.message_bus_v2.migration import apply, preview

        if args.action == "preview":
            output = preview(settings.message_bus_v2_sqlite_path)
        elif args.action == "apply":
            output = apply(settings.message_bus_v2_sqlite_path, backup_dir=args.backup_dir)
        else:
            parser.error("migration action must be preview/apply")
        print(json.dumps(output, ensure_ascii=False))
        return
    if args.command == "terms":
        repository = MessageBusV2Repository(settings.message_bus_v2_sqlite_path)
        service = MonitoringTermsService(repository)
        if args.action in {"validate", "apply"}:
            if not args.file:
                parser.error("--file is required")
            data = yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
            terms = TickerMonitoringTerms.model_validate(data)
            if args.action == "validate":
                terms, _ = service.prepare(terms)
            revision = (
                service.apply(terms, actor=args.actor)
                if args.action == "apply"
                else terms.expected_revision + 1
            )
            output = {
                "ticker": terms.ticker,
                "revision": revision,
                "languages": sorted(service.required_languages(terms.ticker)),
                **({"normalized_massive_l2": terms.model_dump(mode="json")["massive_l2"]}
                   if args.action == "validate" else {}),
            }
            subscribed = {
                binding.source_id for binding in repository.list_bindings(ticker=terms.ticker)
                if binding.enabled
            }
            output["search_plans"] = [
                build_query_plan(source, terms, revision).model_dump(mode="json")
                for source in repository.list_sources()
                if source.source_id in subscribed
                and source.acquisition_mode is AcquisitionMode.BY_SEARCH and source.enabled
            ]
        elif args.action == "test" and args.ticker and args.article:
            from doxagent.message_bus_v2.relevance import regex_relevant

            found = service.get(args.ticker)
            if found is None:
                parser.error("ticker has no submitted monitoring terms")
            article = RawMessageInput.model_validate_json(
                Path(args.article).read_text(encoding="utf-8")
            )
            source = repository.get_source(args.source) if args.source else None
            language = args.language or (source.content_language if source else None) or "en"
            from doxagent.fast_sources import FAST_MATCH_REQUIRED, FAST_DISTRIBUTION
            from .massive_relevance import fast_hit, massive_relevant
            from .relevance import PreparedText
            distribution = args.source in FAST_DISTRIBUTION
            if distribution and not args.language:
                language = article.metadata.get("language") or language
            view = PreparedText(article)
            full = massive_relevant(found[1], language, view) if distribution else None
            hit = None
            if args.source in FAST_MATCH_REQUIRED:
                hit = full is not False and not view.errors and fast_hit(
                    found[1], language, view, distribution=distribution, full_positive=full is True
                )
            output = {
                "full_hit": full, "fast_hit": hit,
                "route_before_allowlist": ("FILTERED" if full is False else
                    "FAST_CANDIDATE" if hit or args.source in {"corporate_ir_press_releases", "sec_edgar"}
                    else "ORDINARY"),
                "ticker": args.ticker.upper(),
                "revision": found[0],
                "language": language,
                "regex_relevant": regex_relevant(found[1], language, article),
            }
        elif args.action == "history" and args.ticker:
            output = service.history(args.ticker)
        elif args.action in {"show", "preview"} and args.ticker:
            found = service.get(args.ticker)
            output = (
                None
                if found is None
                else (
                    {"revision": found[0], "terms": found[1].model_dump(mode="json")}
                    if args.action == "show"
                    else [
                        build_query_plan(source, found[1], found[0]).model_dump(mode="json")
                        for source in repository.list_sources()
                        if source.acquisition_mode is AcquisitionMode.BY_SEARCH and source.enabled
                    ]
                )
            )
        else:
            parser.error("terms action must be validate/apply/show/history/preview/test")
        print(json.dumps(output, ensure_ascii=False))
        return
    if args.command == "distribution":
        from doxagent.message_bus_v2.distribution_repository import DistributionRepository

        distribution_repository = DistributionRepository(
            MessageBusV2Repository(settings.message_bus_v2_sqlite_path)
        )
        if args.action == "status" and args.source:
            output = {
                "summary": distribution_repository.summary(args.source),
                "runs": distribution_repository.status(args.source),
            }
        elif args.action == "decisions" and args.ticker:
            output = distribution_repository.decisions(args.ticker, limit=args.limit)
        else:
            parser.error("distribution action must be status --source or decisions --ticker")
        print(json.dumps(output, ensure_ascii=False))
        return
    if args.command == "status":
        if not settings.message_bus_v2_enabled:
            print(
                json.dumps(
                    {
                        "enabled": False,
                        "sqlite_path": settings.message_bus_v2_sqlite_path,
                        "counts": {},
                    }
                )
            )
            return
        runtime = build_message_bus_v2_runtime(settings)
        try:
            print(
                json.dumps(
                    {
                        "enabled": settings.message_bus_v2_enabled,
                        "sqlite_path": settings.message_bus_v2_sqlite_path,
                        "counts": runtime.repository.snapshot_counts(),
                    }
                )
            )
        finally:
            asyncio.run(runtime.close())
        return
    raise SystemExit(asyncio.run(_run_worker(settings, once=args.command == "run-once")))


if __name__ == "__main__":
    main()
