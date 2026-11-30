"""Apply user-provided terms through the normal versioned owner, with audited revision adaptation."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.monitoring_terms import (
    MonitoringTermsService,
    TickerMonitoringTerms,
    validate_terms,
)

FILES = {
    "USAR": "USAR_monitoring_terms_en_zh-CN.json",
    "UAMY": "UAMY_monitoring_terms_en_zh-CN.json",
    "ALM": "ALM_monitoring_terms_en_zh-CN.json",
    "SECZ": "SECZ_unified_monitoring_terms_en.json",
}


def apply_inputs(repo, directory, *, apply=False, english_l2_as_massive=False):
    service = MonitoringTermsService(repo)
    result = {}
    prepared = []
    for ticker, name in FILES.items():
        raw = (directory / name).read_bytes()
        terms = TickerMonitoringTerms.model_validate_json(raw.decode("utf-8-sig"))
        if terms.ticker != ticker:
            raise ValueError("Input ticker mismatch")
        before = service.get(ticker)
        values = {"expected_revision": before[0] if before else 0}
        copied = bool(
            english_l2_as_massive and ticker in {"USAR", "UAMY", "ALM"} and not terms.massive_l2
        )
        if copied:
            values["massive_l2"] = {"en": terms.l2["en"]}
        preserved = bool(not copied and not terms.massive_l2 and before and before[1].massive_l2)
        if preserved:
            values["massive_l2"] = before[1].massive_l2
        terms = terms.model_copy(update=values)
        validate_terms(terms, service.required_languages(ticker))
        result[ticker] = {
            "input_sha256": hashlib.sha256(raw).hexdigest(),
            "before_revision": values["expected_revision"],
            "input_languages": sorted(terms.l2),
            "massive_languages": sorted(terms.massive_l2),
            "preserved_existing_massive": preserved,
            "english_l2_copied_to_massive": copied,
            "x_accounts": terms.x_accounts,
        }
        prepared.append(terms)
    if apply:
        with repo.atomic_intake():
            for terms in prepared:
                before = service.get(terms.ticker)
                comparable = lambda m: m.model_dump(mode="json", exclude={"expected_revision"})
                revision = (
                    before[0]
                    if before and comparable(before[1]) == comparable(terms)
                    else service.apply(terms, actor="user-provided-materials-terms-20261201")
                )
                result[terms.ticker]["applied_revision"] = revision
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-dir", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--english-l2-as-massive", action="store_true")
    a = p.parse_args()
    os.umask(0o077)
    r = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        a.receipt.parent.mkdir(parents=True, exist_ok=True)
        backup = a.receipt.with_name("terms-before.private.json")
        if a.apply and not backup.exists():
            s = MonitoringTermsService(r)
            backup.write_text(
                json.dumps(
                    {
                        t: (
                            {"revision": v[0], "terms": v[1].model_dump(mode="json")}
                            if (v := s.get(t))
                            else None
                        )
                        for t in FILES
                    }
                )
            )
        result = apply_inputs(
            r, a.input_dir, apply=a.apply, english_l2_as_massive=a.english_l2_as_massive
        )
        a.receipt.write_text(json.dumps(result, indent=2))
        print(json.dumps(result))
    finally:
        r.close()


if __name__ == "__main__":
    main()
