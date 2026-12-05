"""Apply approved LAES/QUBT portfolios; leave lifecycle and user monitoring words untouched."""

import argparse
import json
import os
from pathlib import Path

from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.energy_catalog import initial_sources as energy_sources
from doxagent.message_bus_v2.massive_relevance import massive_configured
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.polling_cadence import source_defaults
from doxagent.message_bus_v2.quantum_sources import (
    IONQ_ADDITIONS,
    TICKERS,
    initial_sources,
    subscription_ids,
)
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.technology_sources import initial_sources as technology_sources
from doxagent.settings import DoxAgentSettings

IR = "corporate_ir_press_releases"
REASON = "User-approved quantum second-round sources and exact LAES/QUBT/IONQ portfolios"


def configure(bus, tickers=TICKERS, *, ionq=True):
    repo = bus.repository
    touched = (*tickers, *(("IONQ",) if ionq else ()))
    states = {t: repo.get_ticker_state(t) for t in touched}
    terms = {t: MonitoringTermsService(repo).get(t) for t in touched}
    report = {}
    with repo.atomic_intake():
        definitions = [
            *initial_sources(),
            next(s for s in energy_sources() if s.source_id == "nist_news"),
            next(s for s in technology_sources() if s.source_id == "quantum_insider"),
        ]
        for definition in definitions:
            desired = source_defaults(definition)
            old = repo.get_source(desired.source_id)
            if old is None:
                bus.register_source(desired)
            elif desired.source_id in {"nist_news", "quantum_insider"}:
                # Preserve unrelated source parameters, operator switches and bindings.
                fields = ("display_name", "parameter_schema", "default_polling_config")
                patch = {
                    k: desired.model_dump(mode="json")[k]
                    for k in fields
                    if getattr(desired, k) != getattr(old, k)
                }
                parameters = {**old.default_parameters, **desired.default_parameters}
                if parameters != old.default_parameters:
                    patch["default_parameters"] = parameters
                if patch:
                    bus.update_source(old.source_id, patch, actor=UpdateActor.USER, reason=REASON)
        aggregate = bus.require_source(IR)
        entries = list(aggregate.default_parameters["endpoints"])
        new = [s for s in initial_endpoints() if s.owner_ticker in TICKERS]
        present = {s["endpoint_id"] for s in entries}
        entries.extend(s.model_dump(mode="json") for s in new if s.endpoint_id not in present)
        intervals = dict(aggregate.default_parameters.get("endpoint_intervals", {}))
        for spec in new:
            intervals.setdefault(spec.endpoint_id, spec.target_interval_seconds)
        params = {
            **aggregate.default_parameters,
            "endpoints": entries,
            "endpoint_intervals": intervals,
        }
        if params != aggregate.default_parameters:
            bus.update_source(
                IR, {"default_parameters": params}, actor=UpdateActor.USER, reason=REASON
            )
        for ticker in touched:
            approved = (
                subscription_ids(repo.list_sources(), ticker)
                if ticker in tickers
                else IONQ_ADDITIONS
            )
            deferred = []
            for sid in sorted(approved):
                source = bus.require_source(sid)
                parameters = (
                    {"endpoint_ids": [s.endpoint_id for s in new if s.owner_ticker == ticker]}
                    if sid == IR
                    else None
                )
                ready = bool(terms[ticker])
                if source.acquisition_mode.value == "massive_distribution":
                    ready = massive_configured(
                        terms[ticker][1] if terms[ticker] else None, source.content_language or "en"
                    )
                enabled = ready or source.acquisition_mode.value not in {
                    "by_search",
                    "by_distribution",
                    "massive_distribution",
                }
                if not enabled:
                    deferred.append(sid)
                current = repo.get_binding(ticker + ":" + sid)
                if current is None:
                    bus.configure_binding(
                        ticker=ticker,
                        source_id=sid,
                        source_parameters=parameters,
                        enabled=enabled,
                        polling={
                            **source.default_polling_config.model_dump(mode="json"),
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
                    if parameters is not None and parameters != current.source_parameters:
                        patch["source_parameters"] = parameters
                    if patch:
                        bus.update_binding(
                            current.binding_id, patch, actor=UpdateActor.USER, reason=REASON
                        )
            if ticker in tickers:
                excluded = {
                    "reuters_site_search",
                    "investing_ticker_news",
                    "investorshub_ticker_news",
                }
                if ticker == "LAES":
                    excluded.add("barrons_ticker_news")
                for sid in excluded:
                    if repo.get_binding(ticker + ":" + sid):
                        bus.delete_binding(
                            ticker + ":" + sid, actor=UpdateActor.USER, reason=REASON
                        )
            assert repo.get_ticker_state(ticker) == states[ticker]
            assert MonitoringTermsService(repo).get(ticker) == terms[ticker]
            report[ticker] = {
                "configured_sources": sorted(approved),
                "waiting_for_terms": deferred,
                "state": states[ticker].status.value if states[ticker] else "NOT_STARTED",
            }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        if not args.apply:
            print(
                json.dumps(
                    {
                        t: sorted(subscription_ids([*repo.list_sources(), *initial_sources()], t))
                        for t in TICKERS
                    }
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
                        "sources": [s.model_dump(mode="json") for s in repo.list_sources()],
                        "bindings": [
                            b.model_dump(mode="json")
                            for t in (*TICKERS, "IONQ")
                            for b in repo.list_bindings(ticker=t)
                        ],
                    }
                ),
                encoding="utf8",
            )
        result = {
            "at": utc_now().isoformat(),
            "configuration": configure(MessageBusV2Service(repo)),
        }
        # Update only in-progress candidate namespaces, never start initialization.
        import sqlite3

        from doxagent.ticker_initialization.configuration import CandidateConfiguration

        pending = []
        control = DoxAgentSettings().ticker_initialization_control_path
        if control and Path(control).is_file():
            with sqlite3.connect(
                Path(control).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            ) as db:
                pending = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id WHERE r.ticker IN (?,?)",
                    TICKERS,
                ).fetchall()
        result["candidates"] = {}
        for iid, ticker in pending:
            candidate = CandidateConfiguration(repo.path, iid, ticker)
            try:
                candidate.prepare()
                result["candidates"][iid] = configure(
                    MessageBusV2Service(candidate.candidate), (ticker,), ionq=False
                )
            finally:
                candidate.candidate.close()
                candidate.live.close()
        args.receipt.write_text(json.dumps(result, indent=2), encoding="utf8")
        print(json.dumps(result))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
