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
            elif not repo.get_source(source.source_id).enabled:
                bus.update_source(
                    source.source_id,
                    {"enabled": True},
                    actor=UpdateActor.USER,
                    reason="Enable requested press stream",
                )
        for ticker in tickers:
            for sid in IDS:
                b = repo.get_binding(ticker + ":" + sid)
                if b is None:
                    bus.configure_binding(
                        ticker=ticker,
                        source_id=sid,
                        enabled=True,
                        actor=UpdateActor.USER,
                        reason="User requested global press-release streams",
                    )
                elif not b.enabled or not b.polling.enabled:
                    bus.update_binding(
                        b.binding_id,
                        {
                            "enabled": True,
                            "polling": b.polling.model_copy(update={"enabled": True}).model_dump(
                                mode="json"
                            ),
                        },
                        actor=UpdateActor.USER,
                        reason="Enable requested global press stream",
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
    return {"tickers": tickers, "sources": sorted(IDS), "binding_count": len(tickers) * 2}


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
