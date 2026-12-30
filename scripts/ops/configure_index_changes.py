"""Bind the shared index source to existing non-biopharma monitoring portfolios."""

import argparse
import json
import os
from pathlib import Path

from doxagent.message_bus_v2.index_changes import BIO, ID, initial_source
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, validate_terms
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings


def configure(repo, *, apply=False):
    bus = MessageBusV2Service(repo)
    states = {s.ticker: s for s in repo.list_ticker_states()}
    report = {"bound": {}, "excluded": sorted(set(states) & BIO)}
    with repo.atomic_intake():
        if apply and repo.get_source(ID) is None:
            bus.register_source(initial_source())
        for ticker, state in states.items():
            if ticker in BIO:
                continue
            terms = MonitoringTermsService(repo).get(ticker)
            ready = terms is not None
            if ready:
                validate_terms(terms[1], {"en"})
            existing = repo.get_binding(ticker + ":" + ID, include_tombstoned=True)
            if apply and existing is None:
                bus.configure_binding(
                    ticker=ticker,
                    source_id=ID,
                    enabled=ready,
                    polling={"enabled": ready, "target_interval_seconds": 20},
                    actor=UpdateActor.USER if ready else UpdateActor.SYSTEM,
                    reason="User requested global index changes for non-biopharma tickers",
                )
            assert repo.get_ticker_state(ticker) == state
            report["bound"][ticker] = {
                "ready": ready,
                "created": existing is None,
                "state": state.status.value,
            }
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--receipt", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        report = {
            "at": utc_now().isoformat(),
            "applied": args.apply,
            **configure(repo, apply=args.apply),
        }
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(report, indent=2))
        print(json.dumps(report))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
