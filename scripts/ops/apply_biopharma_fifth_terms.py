"""Apply the five supplied terms and activate only already-bound term consumers."""

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from doxagent.message_bus_v2.monitoring_terms import (
    L2Language,
    MonitoringTermsService,
    TickerMonitoringTerms,
    language_requirements,
    validate_terms,
)
from doxagent.message_bus_v2.polling_cadence import RETIRED_SOURCES
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import AcquisitionMode, UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings

TICKERS = ("BHVN", "TARA", "TGTX", "IGC", "OCS")
DIGESTS = {
    "BHVN": "e1d9ba8029e4e13b9e06f3b585f8f416eb05c9d01de3c227374911fa4b22d83d",
    "TARA": "9a6a571818b363f9534ebd384c800f70172b38885c4e5376532f7e993765c69e",
    "TGTX": "b5b341abe7dc38156144eedb6781f933ea851f6421d2ed38f128feb65092c33b",
    "IGC": "4b4b7c8667ad16eda9f34fe1623ec3868f84db8d00e9f267dcfecc106567398c",
    "OCS": "cd894879e413dd00212004e27cacadcdccbd8197ebdcb9c80d4857c507947e76",
}
MODES = {
    AcquisitionMode.BY_SEARCH,
    AcquisitionMode.BY_DISTRIBUTION,
    AcquisitionMode.MASSIVE_DISTRIBUTION,
}
REASON = "User supplied fifth biopharma terms; enable existing term-dependent subscriptions"


def semantic(value):
    return value.model_dump(mode="json", exclude={"expected_revision"})


def load_terms(directory, ticker):
    raw = (directory / (ticker + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGESTS[ticker]:
        raise ValueError("Input digest mismatch: " + ticker)
    value = TickerMonitoringTerms.model_validate_json(raw)
    if value.ticker != ticker:
        raise ValueError("Input ticker mismatch")
    # The reviewed input maps contain only issuer identities except this subsidiary
    # name. Keep ordinary L1/L2, relevance definitions and X accounts exactly supplied.
    massive = {}
    for language, rules in value.massive_l2.items():
        groups = []
        for field in ("title", "body"):
            for group in rules.groups:
                terms = [
                    term
                    for term in group.any
                    if not (ticker == "TGTX" and term.literal == "TG Cell Therapy")
                ]
                groups.append(
                    group.model_copy(
                        update={
                            "id": group.id + "_" + field,
                            "any": [term.model_copy(update={"field": field}) for term in terms],
                        }
                    )
                )
        massive[language] = L2Language(groups=groups)
    return value.model_copy(update={"massive_l2": massive})


def configure(repo, directory, backup, *, tickers=TICKERS, apply=False):
    bus, service = MessageBusV2Service(repo), MonitoringTermsService(repo)
    sources = {source.source_id: source for source in repo.list_sources()}
    prepared, before, report = {}, {}, {}
    with repo.atomic_intake():
        for ticker in tickers:
            current = service.get(ticker)
            value = load_terms(directory, ticker).model_copy(
                update={
                    "expected_revision": current[0] if current else 0,
                }
            )
            bindings = [
                b
                for b in repo.list_bindings(ticker=ticker)
                if not b.tombstoned_at
                and b.source_id not in RETIRED_SOURCES
                and sources[b.source_id].delivery_mode == "production"
                and sources[b.source_id].acquisition_mode in MODES
            ]
            projected = [b.model_copy(update={"enabled": True}) for b in bindings]
            active = [sources[b.source_id].model_copy(update={"enabled": True}) for b in bindings]
            validate_terms(value, set(language_requirements(active, projected)))
            for lang in language_requirements(active, projected, massive=True):
                if lang not in value.massive_l2 or not value.massive_l2[lang].groups:
                    raise ValueError("Missing Massive rules: " + ticker + ":" + lang)
            state = repo.get_ticker_state(ticker)
            before[ticker] = {
                "revision": current[0] if current else 0,
                "terms": semantic(current[1]) if current else None,
                "state": state.model_dump(mode="json") if state else None,
                "bindings": [b.model_dump(mode="json") for b in repo.list_bindings(ticker=ticker)],
            }
            prepared[ticker] = value, bindings
        if apply and not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open("x", encoding="utf8") as f:
                os.chmod(backup, 0o600)
                json.dump(before, f, ensure_ascii=False)
        for ticker, (value, bindings) in prepared.items():
            current = service.get(ticker)
            changed = not current or semantic(current[1]) != semantic(value)
            if apply and changed:
                service.apply(value, actor="user:biopharma-fifth-terms-20261221")
            changes = []
            for binding in bindings:
                source = bus.require_source(binding.source_id)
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
                            reason=REASON,
                        )
                if not binding.enabled or not binding.polling.enabled:
                    changes.append(binding.binding_id)
                    if apply:
                        bus.update_binding(
                            binding.binding_id,
                            {
                                "enabled": True,
                                "polling": {
                                    **binding.polling.model_dump(mode="json"),
                                    "enabled": True,
                                },
                            },
                            actor=UpdateActor.USER,
                            reason=REASON,
                        )
            state = repo.get_ticker_state(ticker)
            assert (state.model_dump(mode="json") if state else None) == before[ticker]["state"]
            current = service.get(ticker)
            if apply:
                assert current and semantic(current[1]) == semantic(value)
            report[ticker] = {
                "revision": current[0] if current else 0,
                "terms_changed": changed,
                "input_sha256": DIGESTS[ticker],
                "effective_sha256": hashlib.sha256(
                    json.dumps(semantic(value), sort_keys=True).encode()
                ).hexdigest(),
                "term_source_count": len(bindings),
                "switch_changes": changes,
                "state": state.status.value if state else "NOT_STARTED",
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
            "live": configure(
                repo,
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
                    result["candidates"][iid] = configure(
                        candidate.candidate,
                        args.directory,
                        args.receipt.with_name(iid + "-before.private.json"),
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
