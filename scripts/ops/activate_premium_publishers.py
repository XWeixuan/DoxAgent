"""Enable the two publishers for existing tickers and the existing default profile."""

import argparse
import json
import os
from pathlib import Path

from doxagent.message_bus_v2.massive_relevance import massive_configured
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.premium_publishers import SOURCES
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import DefaultProfileEntry, UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings

REASON = "User requested TI/FT for all monitored tickers and future ticker defaults"


def activate(bus, directory, *, apply=False):
    repo = bus.repository
    terms = MonitoringTermsService(repo)
    states = {s.ticker: s.model_dump(mode="json") for s in repo.list_ticker_states()}
    tickers = sorted(set(states) | {b.ticker for b in repo.list_bindings()})
    missing = [t for t in tickers if not massive_configured(
        terms.get(t)[1] if terms.get(t) else None, "en"
    )]
    if missing:
        raise ValueError("MASSIVE_TERMS_MISSING: " + ",".join(missing))
    sources = [bus.require_source(sid) for sid in SOURCES]
    profile = repo.get_default_profile("default")
    if profile is None:
        raise ValueError("Existing default profile required")
    receipt = {"at": utc_now().isoformat(), "tickers": tickers,
               "ticker_states": {t: s["status"] for t, s in states.items()},
               "source_ids": list(SOURCES), "apply": apply}
    if not apply:
        return receipt
    directory.mkdir(parents=True, exist_ok=True)
    before = directory / "before.private.json"
    if not before.exists():
        before.write_text(json.dumps({
            "sources": [s.model_dump(mode="json") for s in sources],
            "profile": profile.model_dump(mode="json"),
            "bindings": [b.model_dump(mode="json") for b in repo.list_bindings()
                         if b.source_id in SOURCES],
        }), encoding="utf-8")
        before.chmod(0o600)
    revisions = {t: terms.get(t)[0] for t in tickers}
    with repo.atomic_intake():
        for source in sources:
            if source.delivery_mode != "production":
                raise ValueError("Production publisher required: " + source.source_id)
            if not source.enabled or not source.default_polling_config.enabled:
                bus.update_source(source.source_id, {
                    "enabled": True,
                    "default_polling_config": source.default_polling_config.model_copy(
                        update={"enabled": True}
                    ).model_dump(mode="json"),
                }, actor=UpdateActor.USER, reason=REASON)
        entries = list(profile.entries)
        for source in sources:
            wanted = DefaultProfileEntry(
                source_id=source.source_id,
                polling=source.default_polling_config.model_copy(update={"enabled": True}),
                streaming=source.default_streaming_config,
            )
            index = next((i for i, e in enumerate(entries)
                          if e.source_id == source.source_id), None)
            if index is None:
                entries.append(wanted)
            else:
                entries[index] = wanted
        if entries != profile.entries:
            bus.save_default_profile(profile.model_copy(update={
                "entries": entries, "updated_by": UpdateActor.USER,
                "updated_reason": REASON,
            }))
        for ticker in tickers:
            for source in sources:
                binding = repo.get_binding(ticker + ":" + source.source_id)
                if binding and binding.enabled and binding.polling.enabled:
                    continue
                bus.configure_binding(
                    ticker=ticker, source_id=source.source_id, enabled=True,
                    actor=UpdateActor.USER, reason=REASON,
                    polling={**source.default_polling_config.model_dump(mode="json"),
                             "enabled": True},
                    streaming=binding.streaming.model_dump(mode="json") if binding else None,
                )
        assert states == {s.ticker: s.model_dump(mode="json") for s in repo.list_ticker_states()}
        assert revisions == {t: terms.get(t)[0] for t in tickers}
    receipt["profile_version"] = repo.get_default_profile("default").version
    receipt["sources"] = [{
        "source_id": sid, "enabled": repo.get_source(sid).enabled,
        "version": repo.get_source(sid).version,
        "interval_seconds": repo.get_source(sid).default_polling_config.target_interval_seconds,
        "enabled_bindings": sorted(b.ticker for b in repo.list_bindings(source_id=sid)
                                   if b.enabled and b.polling.enabled),
    } for sid in SOURCES]
    assert all(s["enabled_bindings"] == tickers for s in receipt["sources"])
    (directory / "activation.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--directory", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        print(json.dumps(activate(MessageBusV2Service(repo), args.directory, apply=args.apply)))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
