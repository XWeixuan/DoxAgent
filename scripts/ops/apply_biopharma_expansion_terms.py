"""Apply supplied terms, copy L2 to Massive, and enable existing bindings only."""

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from doxagent.message_bus_v2.biopharma_sources import EXPANSION_TICKERS
from doxagent.message_bus_v2.monitoring_terms import (
    MonitoringTermsService,
    TickerMonitoringTerms,
    language_requirements,
    validate_terms,
)
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor, canonical_json, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings


def semantic(terms):
    return terms.model_dump(mode="json", exclude={"expected_revision"})


def apply_terms(bus, directory, backup, *, apply=False, tickers=EXPANSION_TICKERS):
    repo, owner = bus.repository, MonitoringTermsService(bus.repository)
    prepared, before = {}, {}
    sources = [s.model_copy(update={"enabled": True}) for s in repo.list_sources()]
    for ticker in tickers:
        raw = (directory / (ticker + "_monitoring_terms_en.json")).read_bytes()
        supplied = TickerMonitoringTerms.model_validate_json(raw)
        if supplied.ticker != ticker:
            raise ValueError("Input ticker mismatch: " + ticker)
        current = owner.get(ticker)
        value = supplied.model_copy(
            update={"massive_l2": supplied.l2, "expected_revision": current[0] if current else 0}
        )
        bindings = repo.list_bindings(ticker=ticker)
        projected = [b.model_copy(update={"enabled": True}) for b in bindings]
        validate_terms(value, set(language_requirements(sources, projected)))
        for language in language_requirements(sources, projected, massive=True):
            if language not in value.massive_l2 or not value.massive_l2[language].groups:
                raise ValueError("Missing Massive rules: " + ticker + ":" + language)
        if len(canonical_json(value.model_dump(mode="json")).encode()) > 65536:
            raise ValueError("Monitoring terms exceed 64 KiB: " + ticker)
        prepared[ticker] = (value, hashlib.sha256(raw).hexdigest())
        state = repo.get_ticker_state(ticker)
        before[ticker] = {
            "terms": current[1].model_dump(mode="json") if current else None,
            "state": state.model_dump(mode="json") if state else None,
            "bindings": [b.model_dump(mode="json") for b in bindings],
        }
    if apply:
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            backup.write_text(json.dumps(before, ensure_ascii=False), encoding="utf8")
            backup.chmod(0o600)
    report = {}
    with repo.atomic_intake():
        for ticker, (value, digest) in prepared.items():
            current = owner.get(ticker)
            same = bool(current and semantic(current[1]) == semantic(value))
            changes = []
            if apply and not same:
                owner.apply(value, actor="user:biopharma-terms-L2-for-Massive-20261204")
            for b in repo.list_bindings(ticker=ticker):
                source = bus.require_source(b.source_id)
                if not source.enabled or not source.default_polling_config.enabled:
                    changes.append("source:" + source.source_id)
                    if apply:
                        bus.update_source(
                            source.source_id,
                            {
                                "enabled": True,
                                "default_polling_config": source.default_polling_config.model_copy(
                                    update={"enabled": True}
                                ).model_dump(mode="json"),
                            },
                            actor=UpdateActor.USER,
                            reason="Enable existing user-approved subscriptions",
                        )
                if not b.enabled or not b.polling.enabled:
                    changes.append("binding:" + b.binding_id)
                    if apply:
                        bus.update_binding(
                            b.binding_id,
                            {
                                "enabled": True,
                                "polling": {**b.polling.model_dump(mode="json"), "enabled": True},
                            },
                            actor=UpdateActor.USER,
                            reason="User supplied monitoring terms; enable bound source",
                        )
            state = repo.get_ticker_state(ticker)
            assert (state.model_dump(mode="json") if state else None) == before[ticker]["state"]
            assert {b.binding_id for b in repo.list_bindings(ticker=ticker)} == {
                b["binding_id"] for b in before[ticker]["bindings"]
            }
            found = owner.get(ticker)
            if apply:
                assert semantic(found[1]) == semantic(value)
                assert found[1].massive_l2 == found[1].l2
            report[ticker] = {
                "input_sha256": digest,
                "revision": found[0] if found else 0,
                "semantic_equal": bool(found and semantic(found[1]) == semantic(value)),
                "massive_equals_l2": bool(found and found[1].massive_l2 == found[1].l2),
                "groups": {k: len(v.groups) for k, v in value.l2.items()},
                "x_accounts": value.x_accounts,
                "binding_count": len(before[ticker]["bindings"]),
                "state": state.status.value if state else "NOT_STARTED",
                "switch_changes": changes,
            }
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--directory", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    settings = DoxAgentSettings()
    repo = MessageBusV2Repository(settings.message_bus_v2_sqlite_path, initialize=False)
    try:
        result = {
            "at": utc_now().isoformat(),
            "applied": args.apply,
            "live": apply_terms(
                MessageBusV2Service(repo),
                args.directory,
                args.receipt.with_name("before.private.json"),
                apply=args.apply,
            ),
            "candidates": {},
        }
        path = settings.ticker_initialization_control_path
        if args.apply and path and Path(path).is_file():
            from doxagent.ticker_initialization.configuration import CandidateConfiguration

            with sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            ) as db:
                runs = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id "
                    "WHERE r.ticker IN (?,?,?,?)",
                    EXPANSION_TICKERS,
                ).fetchall()
            for iid, ticker in runs:
                candidate = CandidateConfiguration(repo.path, iid, ticker)
                try:
                    candidate.prepare()
                    result["candidates"][iid] = apply_terms(
                        MessageBusV2Service(candidate.candidate),
                        args.directory,
                        args.receipt.with_name(iid + ".before.private.json"),
                        apply=True,
                        tickers=(ticker,),
                    )
                finally:
                    candidate.candidate.close()
                    candidate.live.close()
        result["completed_at"] = utc_now().isoformat()
        if args.apply:
            args.receipt.write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
            )
        print(json.dumps(result, ensure_ascii=False))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
