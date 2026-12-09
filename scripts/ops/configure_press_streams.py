"""Bind shared streams to current monitored tickers; preserve lifecycle and terms."""

import json

from doxagent.message_bus_v2.press_streams import IDS, initial_sources
from doxagent.message_bus_v2.schema import DefaultProfileEntry, UpdateActor


def configure(bus, tickers=None):
    repo = bus.repository
    before = {t.ticker: t for t in repo.list_ticker_states()}
    tickers = sorted(
        tickers if tickers is not None else set(before) | {b.ticker for b in repo.list_bindings()}
    )
    with repo.atomic_intake():
        for source in initial_sources():
            if repo.get_source(source.source_id) is None:
                bus.register_source(source)
            else:
                current = repo.get_source(source.source_id)
                desired = {
                    "enabled": True,
                    "acquisition_mode": source.acquisition_mode.value,
                    "distribution_policy": source.distribution_policy.model_dump(mode="json"),
                }
                patch = {
                    k: v for k, v in desired.items() if current.model_dump(mode="json")[k] != v
                }
                if patch:
                    bus.update_source(
                        source.source_id,
                        patch,
                        actor=UpdateActor.USER,
                        reason="User changed press sources to Massive Distribution",
                    )
        from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
        from doxagent.message_bus_v2.massive_relevance import massive_configured

        waiting = []
        for ticker in tickers:
            terms = MonitoringTermsService(repo).get(ticker)
            ready = massive_configured(terms[1] if terms else None, "en")
            preparing = repo.get_ticker_state(ticker) is None
            enabled = ready or preparing
            if not ready:
                waiting.append(ticker)
            for sid in IDS:
                b = repo.get_binding(ticker + ":" + sid)
                if b is None:
                    bus.configure_binding(
                        ticker=ticker,
                        source_id=sid,
                        enabled=enabled,
                        polling={"enabled": enabled},
                        actor=UpdateActor.SYSTEM,
                        reason="User requested shared Massive press-release streams",
                    )
                elif b.enabled != enabled or b.polling.enabled != enabled:
                    bus.update_binding(
                        b.binding_id,
                        {
                            "enabled": enabled,
                            "polling": b.polling.model_copy(update={"enabled": enabled}).model_dump(
                                mode="json"
                            ),
                        },
                        actor=UpdateActor.USER,
                        reason="Massive rules readiness for press streams",
                    )
        profile = repo.get_default_profile()
        missing = IDS - {e.source_id for e in profile.entries}
        if missing:
            bus.save_default_profile(
                profile.model_copy(
                    update={
                        "entries": [
                            *profile.entries,
                            *[DefaultProfileEntry(source_id=sid) for sid in sorted(missing)],
                        ]
                    }
                )
            )
        assert before == {t.ticker: t for t in repo.list_ticker_states()}
    return {
        "tickers": tickers,
        "sources": sorted(IDS),
        "binding_count": len(tickers) * 2,
        "waiting_for_massive_terms": waiting,
    }


if __name__ == "__main__":
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.settings import DoxAgentSettings

    r = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        result = {"live": configure(MessageBusV2Service(r)), "candidates": {}}
        import sqlite3
        from pathlib import Path

        from doxagent.ticker_initialization.configuration import CandidateConfiguration

        settings = DoxAgentSettings()
        if Path(settings.ticker_initialization_control_path).is_file():
            with sqlite3.connect(
                Path(settings.ticker_initialization_control_path).resolve().as_uri() + "?mode=ro",
                uri=True,
            ) as db:
                runs = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id"
                ).fetchall()
            for iid, ticker in runs:
                candidate = CandidateConfiguration(r.path, iid, ticker)
                try:
                    candidate.prepare()
                    result["candidates"][iid] = configure(
                        MessageBusV2Service(candidate.candidate), [ticker]
                    )
                finally:
                    candidate.candidate.close()
                    candidate.live.close()
        print(json.dumps(result))
    finally:
        r.close()
