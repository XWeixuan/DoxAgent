"""Apply supplied FLY/HIMS/LEU/TEM/NTRA terms and enable their existing formal subscriptions."""

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from doxagent.message_bus_v2.monitoring_terms import (
    MonitoringTermsService,
    TickerMonitoringTerms,
    language_requirements,
    validate_terms,
)
from doxagent.message_bus_v2.polling_cadence import RETIRED_SOURCES
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings

TICKERS = ("FLY", "HIMS", "LEU", "TEM", "NTRA")
DIGESTS = {
    "FLY": "f0f691c35df21cd501f94dc934d8c6eb95931c562b97fb66c4de1833cff865d2",
    "HIMS": "305a3f46ffee8280840e3ed9f49ed547fec93ee6b24eb213b8e91d1e965f4b3a",
    "LEU": "fd14bc8ac63e523762984d411fac5f68e17424537189482b84783ef44fa2ce89",
    "TEM": "b1d613528f264e58039232b6a86f3e5be705a929b5d1b37974c9702f031b956b",
    "NTRA": "fb75c9c43460e453e86403ffebb89c8761ad7f21dd28ebfd3c1f19f494f26941",
}

REASON = "User supplied FLY/HIMS/LEU/TEM/NTRA terms; enable all already bound formal sources"


def semantic(t):
    return t.model_dump(mode="json", exclude={"expected_revision"})


def apply_terms(bus, directory, backup, *, tickers=TICKERS, apply=False):
    repo = bus.repository
    owner = MonitoringTermsService(repo)
    sources = {s.source_id: s for s in repo.list_sources()}
    prepared = {}
    before = {}
    for ticker in tickers:
        raw = (directory / (ticker + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != DIGESTS[ticker]:
            raise ValueError("Input digest mismatch: " + ticker)
        supplied = TickerMonitoringTerms.model_validate_json(raw)
        if supplied.ticker != ticker:
            raise ValueError("Input ticker mismatch")
        current = owner.get(ticker)
        value = supplied.model_copy(update={"expected_revision": current[0] if current else 0})
        bindings = [
            b
            for b in repo.list_bindings(ticker=ticker)
            if sources[b.source_id].delivery_mode == "production"
            and b.source_id not in RETIRED_SOURCES
        ]
        projected = [b.model_copy(update={"enabled": True}) for b in bindings]
        active_sources = [
            sources[b.source_id].model_copy(update={"enabled": True}) for b in bindings
        ]
        validate_terms(value, set(language_requirements(active_sources, projected)))
        for lang in language_requirements(active_sources, projected, massive=True):
            if lang not in value.massive_l2 or not value.massive_l2[lang].groups:
                raise ValueError("Missing Massive rules: " + ticker + ":" + lang)
        state = repo.get_ticker_state(ticker)
        before[ticker] = {
            "terms": semantic(current[1]) if current else None,
            "revision": current[0] if current else 0,
            "state": state.model_dump(mode="json") if state else None,
            "bindings": [b.model_dump(mode="json") for b in bindings],
        }
        prepared[ticker] = (value, bindings)
    if apply and not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(json.dumps(before, ensure_ascii=False), encoding="utf8")
        backup.chmod(0o600)
    report = {}
    with repo.atomic_intake():
        for ticker, (value, bindings) in prepared.items():
            current = owner.get(ticker)
            same = bool(current and semantic(current[1]) == semantic(value))
            if apply and not same:
                owner.apply(value, actor="user:five-ticker-supplied-terms-20261208")
            changes = []
            for b in bindings:
                s = bus.require_source(b.source_id)
                if not s.enabled or (
                    s.adapter_ref != "builtin:x_official_stream@1"
                    and not s.default_polling_config.enabled
                ):
                    changes.append("source:" + s.source_id)
                    if apply:
                        patch_source = {"enabled": True}
                        if s.adapter_ref != "builtin:x_official_stream@1":
                            patch_source["default_polling_config"] = (
                                s.default_polling_config.model_copy(
                                    update={"enabled": True}
                                ).model_dump(mode="json")
                            )
                        bus.update_source(
                            s.source_id, patch_source, actor=UpdateActor.USER, reason=REASON
                        )
                patch = {}
                if not b.enabled:
                    patch["enabled"] = True
                if s.adapter_ref != "builtin:x_official_stream@1" and not b.polling.enabled:
                    patch["polling"] = {**b.polling.model_dump(mode="json"), "enabled": True}
                if patch:
                    changes.append(b.binding_id)
                    if apply:
                        bus.update_binding(
                            b.binding_id, patch, actor=UpdateActor.USER, reason=REASON
                        )
            state = repo.get_ticker_state(ticker)
            assert (state.model_dump(mode="json") if state else None) == before[ticker]["state"]
            assert {b.binding_id for b in repo.list_bindings(ticker=ticker)} >= {
                b.binding_id for b in bindings
            }
            current = owner.get(ticker)
            if apply:
                assert current and semantic(current[1]) == semantic(value)
            report[ticker] = {
                "revision": current[0] if current else 0,
                "semantic_equal": bool(current and semantic(current[1]) == semantic(value)),
                "binding_count": len(bindings),
                "state": state.status.value if state else "NOT_STARTED",
                "switch_changes": changes,
                "massive_groups": {k: len(v.groups) for k, v in value.massive_l2.items()},
                "x_accounts": value.x_accounts,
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
                args.receipt.with_name("terms-before.private.json"),
                apply=args.apply,
            ),
            "candidates": {},
        }
        control = settings.ticker_initialization_control_path
        if args.apply and control and Path(control).is_file():
            from doxagent.ticker_initialization.configuration import CandidateConfiguration

            with sqlite3.connect(
                Path(control).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            ) as db:
                runs = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id WHERE r.ticker IN (?,?,?,?,?)",
                    TICKERS,
                ).fetchall()
            for iid, ticker in runs:
                candidate = CandidateConfiguration(repo.path, iid, ticker)
                try:
                    candidate.prepare()
                    result["candidates"][iid] = apply_terms(
                        MessageBusV2Service(candidate.candidate),
                        args.directory,
                        args.receipt.with_name(iid + "-terms-before.private.json"),
                        tickers=(ticker,),
                        apply=True,
                    )
                finally:
                    candidate.candidate.close()
                    candidate.live.close()
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(result, indent=2), encoding="utf8")
        print(json.dumps(result))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
