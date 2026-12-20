"""Prepare BHVN/TARA/TGTX/IGC/OCS subscriptions without changing terms or lifecycle."""

import argparse
import json
import os
import sqlite3
from pathlib import Path

from doxagent.message_bus_v2.biopharma_disclosures import EXCLUDED
from doxagent.message_bus_v2.biopharma_fifth import TICKERS as EXPANSION_TICKERS
from doxagent.message_bus_v2.biopharma_fifth import subscription_ids
from doxagent.message_bus_v2.biopharma_sources import (
    initial_sources,
)
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.massive_relevance import massive_configured
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings

IR = "corporate_ir_press_releases"
REASON = "User-approved BHVN TARA TGTX IGC OCS sources; preserve activation and monitoring terms"


def configure(bus, tickers=EXPANSION_TICKERS):
    repo = bus.repository
    states = {t: repo.get_ticker_state(t) for t in tickers}
    terms = {t: MonitoringTermsService(repo).get(t) for t in tickers}
    report = {}
    with repo.atomic_intake():
        for definition in initial_sources():
            if (
                definition.source_id in {"dart_skbp", "bhvn_partner_news"}
                and repo.get_source(definition.source_id) is None
            ):
                bus.register_source(definition)
        ema = bus.require_source("ema_chmp_highlights")
        if ema.display_name != "EMA / CHMP Meeting Highlights":
            bus.update_source(
                ema.source_id,
                {"display_name": "EMA / CHMP Meeting Highlights"},
                actor=UpdateActor.USER,
                reason="Extend CHMP subscription to this biopharma cohort",
            )
        source = bus.require_source(IR)
        entries = list(source.default_parameters["endpoints"])
        present = {e["endpoint_id"] for e in entries}
        new = [s for s in initial_endpoints() if s.owner_ticker in EXPANSION_TICKERS]
        entries.extend(s.model_dump(mode="json") for s in new if s.endpoint_id not in present)
        intervals = dict(source.default_parameters.get("endpoint_intervals", {}))
        for spec in new:
            intervals.setdefault(spec.endpoint_id, spec.target_interval_seconds)
        parameters = {
            **source.default_parameters,
            "endpoints": entries,
            "endpoint_intervals": intervals,
        }
        if parameters != source.default_parameters:
            bus.update_source(
                IR, {"default_parameters": parameters}, actor=UpdateActor.USER, reason=REASON
            )
        for ticker in tickers:
            approved = subscription_ids(repo.list_sources(), ticker)
            deferred = []
            for sid in sorted(approved):
                s = bus.require_source(sid)
                params = (
                    {"endpoint_ids": [e.endpoint_id for e in new if e.owner_ticker == ticker]}
                    if sid == IR
                    else (
                        {
                            "investing_ticker_news": {
                                "listing_url": "https://www.investing.com/equities/biohaven-pharmaceutical-holding-co-news"
                            },
                            "investorshub_ticker_news": {
                                "listing_url": "https://investorshub.advfn.com/stock-market/NYSE/biohaven-BHVN/news",
                                "exchange": "NYSE",
                            },
                        }.get(sid)
                        if ticker == "BHVN"
                        else None
                    )
                )
                # The user will provide terms later; no invented rules or model calls.
                ready = bool(terms[ticker])
                if s.acquisition_mode.value == "massive_distribution":
                    ready = massive_configured(
                        terms[ticker][1] if terms[ticker] else None, s.content_language or "en"
                    )
                enabled = ready or s.acquisition_mode.value not in {
                    "by_search",
                    "by_distribution",
                    "massive_distribution",
                }
                if not enabled:
                    deferred.append(sid)
                current = repo.get_binding(ticker + ":" + sid)
                if current and params is not None and sid != IR:
                    params = {**current.source_parameters, **params}
                if current is None:
                    bus.configure_binding(
                        ticker=ticker,
                        source_id=sid,
                        source_parameters=params,
                        enabled=enabled,
                        polling={
                            **s.default_polling_config.model_dump(mode="json"),
                            "enabled": enabled,
                        },
                        actor=UpdateActor.SYSTEM,
                        reason=REASON,
                    )
                else:
                    patch = {}
                    if current.enabled != enabled:
                        patch["enabled"] = enabled
                    if current.polling.enabled != enabled:
                        patch["polling"] = {
                            **current.polling.model_dump(mode="json"),
                            "enabled": enabled,
                        }
                    if params is not None and current.source_parameters != params:
                        patch["source_parameters"] = params
                    if patch:
                        bus.update_binding(
                            current.binding_id, patch, actor=UpdateActor.USER, reason=REASON
                        )
            # Remove only the explicitly excluded global/default subscriptions.
            excluded = set(EXCLUDED) if ticker != "BHVN" else set()
            if ticker != "BHVN":
                excluded.update({"dart_skbp", "bhvn_partner_news"})
            for sid in excluded:
                if repo.get_binding(ticker + ":" + sid):
                    bus.delete_binding(ticker + ":" + sid, actor=UpdateActor.USER, reason=REASON)
            assert repo.get_ticker_state(ticker) == states[ticker]
            assert MonitoringTermsService(repo).get(ticker) == terms[ticker]
            report[ticker] = {
                "bound_sources": sorted(approved),
                "waiting_for_terms": deferred,
                "ir_endpoints": [e.endpoint_id for e in new if e.owner_ticker == ticker],
                "state": states[ticker].status.value if states[ticker] else "NOT_STARTED",
            }
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--receipt", type=Path, required=True)
    args = p.parse_args()
    settings = DoxAgentSettings()
    repo = MessageBusV2Repository(settings.message_bus_v2_sqlite_path, initialize=False)
    try:
        if not args.apply:
            print(
                json.dumps(
                    {t: sorted(subscription_ids(repo.list_sources(), t)) for t in EXPANSION_TICKERS}
                )
            )
            return
        os.umask(0o077)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        backup = args.receipt.with_name("before.private.json")
        if not backup.exists():
            backup.write_text(
                json.dumps(
                    {
                        "ir": repo.get_source(IR).model_dump(mode="json"),
                        "bindings": [
                            b.model_dump(mode="json")
                            for t in EXPANSION_TICKERS
                            for b in repo.list_bindings(ticker=t)
                        ],
                    }
                ),
                encoding="utf8",
            )
        result = {
            "at": utc_now().isoformat(),
            "live": configure(MessageBusV2Service(repo)),
            "candidates": {},
        }
        path = settings.ticker_initialization_control_path
        if path and Path(path).is_file():
            from doxagent.ticker_initialization.configuration import CandidateConfiguration

            with sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            ) as db:
                runs = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id "
                    "WHERE r.ticker IN (?,?,?,?,?)",
                    EXPANSION_TICKERS,
                ).fetchall()
            for iid, ticker in runs:
                candidate = CandidateConfiguration(repo.path, iid, ticker)
                candidate.prepare()
                result["candidates"][iid] = configure(
                    MessageBusV2Service(candidate.candidate), (ticker,)
                )
                candidate.candidate.close()
                candidate.live.close()
        args.receipt.write_text(json.dumps(result, indent=2), encoding="utf8")
        print(json.dumps(result))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
