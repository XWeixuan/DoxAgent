"""Use direct company identities for the twelve Fast Lane tickers' Massive recall."""

import argparse
import json
import os
from pathlib import Path

from doxagent.message_bus_v2.monitoring_terms import (
    L2Group,
    L2Language,
    L2Term,
    MonitoringTermsService,
    TickerMonitoringTerms,
)
from doxagent.message_bus_v2.schema import UpdateActor

COMPANIES = {
    "CGEM": r"\bCullinan\s+(?:Therapeutics|Oncology)\b",
    "GPCR": r"\bStructure\s+(?:Therapeutics|Therapeutic|Tx)\b",
    "PRAX": r"\bPraxis\s+Precision(?:\s+Medicines?)?\b",
    "RGNX": r"\b(?:REGENX[\s-]*BIO|RegenX\s+Biosciences)\b",
    "XENE": r"\bXenon\s+Pharma(?:ceuticals?)?\b",
    "ABSI": r"\bAbsci(?:\s+(?:Corporation|Corp\.?))?\b",
    "IVA": r"\b(?:Inventiva|INVENTIVA)\b|\b(?i:Inventiva\s+(?:Pharma|S\.?\s*A\.?))\b",
    "KOD": r"\bKodiak\s+Sciences\b",
    "ANNX": r"\bAnnexon(?:\s+Biosciences)?\b",
    "ORKA": r"\bOruka(?:\s+Therapeutics)?\b",
    "MNOV": r"\bMedici[\s-]?Nova\b",
    "BIOA": r"\b(?:BioAge|BIOAGE)(?:\s+Labs)?\b",
}
NAMES = {
    "ANNX": "Annexon Biosciences",
    "ORKA": "Oruka Therapeutics",
    "MNOV": "MediciNova",
    "BIOA": "BioAge Labs",
}
NEWSWIRES = (
    "access_newswire_massive",
    "businesswire_massive",
    "globenewswire_massive",
    "prnewswire_massive",
)
CASE_NAMES = {"IVA", "ORKA", "BIOA"}
BARE_SYMBOLS = {"CGEM", "PRAX", "RGNX", "XENE", "ANNX", "MNOV", "BIOA"}


def rules(ticker):
    # Require stock notation for GPCR receptor, ABSI index, IVA tax, KOD enzyme
    # and ORKA drug identifiers. Ordinary single-word names remain excluded.
    qualified = (
        r"(?<!\w)(?:\$|(?i:NASDAQ|NYSE)\s*[:：]\s*|"
        r'(?i:ticker|trading\s+symbol|stock\s+symbol)\s*[:=]?\s*["\x27]?\s*)'
        + ticker
        + r"(?![\w-])"
    )
    terms = [
        L2Term(regex=COMPANIES[ticker], case_sensitive=ticker in CASE_NAMES),
        L2Term(regex=qualified),
    ]
    if ticker in BARE_SYMBOLS:
        terms.append(L2Term(regex=r"(?<![\w$])" + ticker + r"(?![\w-])", case_sensitive=True))
    return L2Language(
        groups=[
            L2Group(
                id="direct_company_" + field,
                any=[term.model_copy(update={"field": field}) for term in terms],
            )
            for field in ("title", "body")
        ]
    )


def seed(ticker):
    # These four running tickers have no existing terms. Seed only company
    # identities so enabling newswire bindings does not introduce topic recall.
    value = rules(ticker)
    return TickerMonitoringTerms.model_validate(
        dict(
            ticker=ticker,
            expected_revision=0,
            l1_concepts=[dict(concept_id="company", expressions={"en": NAMES[ticker]})],
            l2={"en": value},
            massive_l2={"en": value},
            definition=dict(
                relevant="The title or body explicitly identifies "
                + NAMES[ticker]
                + " or its stock symbol.",
                irrelevant="Industry topics, competitor news and ambiguous words "
                "without an explicit company identity.",
            ),
        )
    )


def configure(repository, *, apply=False, backup=None):
    from doxagent.message_bus_v2.service import MessageBusV2Service

    service, bus = MonitoringTermsService(repository), MessageBusV2Service(repository)
    changes = {}
    # All terms and bindings commit together through the existing Bus writer.
    with repository.atomic_intake():
        snapshots = {}
        prepared = {}
        for ticker in COMPANIES:
            found = service.get(ticker)
            if found is None and ticker not in NAMES:
                raise ValueError("Missing existing monitoring terms: " + ticker)
            revision, before = found if found else (0, seed(ticker))
            languages = set(before.massive_l2) | {"en"}
            desired = before.model_copy(
                update={
                    "expected_revision": revision,
                    "massive_l2": {language: rules(ticker) for language in languages},
                }
            )
            snapshots[ticker] = dict(
                revision=revision,
                terms=found[1].model_dump(mode="json") if found else None,
                bindings=[
                    b.model_dump(mode="json") for b in repository.list_bindings(ticker=ticker)
                ],
                state=(
                    s.model_dump(mode="json")
                    if (s := repository.get_ticker_state(ticker))
                    else None
                ),
            )
            prepared[ticker] = (revision, before, desired, found is None)
            if not found:
                if not repository.get_ticker_state(ticker):
                    raise ValueError("Missing running ticker: " + ticker)
                for sid in NEWSWIRES:
                    source = repository.get_source(sid)
                    if not source or not source.enabled or source.content_language != "en":
                        raise ValueError("News source unavailable: " + sid)
                    if repository.get_binding(ticker + ":" + sid) is None:
                        raise ValueError("Missing approved binding: " + ticker + ":" + sid)
        if apply:
            if backup is None:
                raise ValueError("A private pre-change backup path is required")
            backup = Path(backup)
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open("x", encoding="utf8") as f:
                os.chmod(backup, 0o600)
                json.dump(snapshots, f, ensure_ascii=False)
        for ticker, (revision, before, desired, missing) in prepared.items():
            changed = missing or before.massive_l2 != desired.massive_l2
            if changed and apply:
                revision = service.apply(desired, actor="user:fast-lane-direct-subject-20261217")
            enabled = []
            if missing:
                for sid in NEWSWIRES:
                    binding = repository.get_binding(ticker + ":" + sid)
                    if not binding.enabled or not binding.polling.enabled:
                        enabled.append(sid)
                        if apply:
                            bus.update_binding(
                                binding.binding_id,
                                dict(
                                    enabled=True,
                                    polling={
                                        **binding.polling.model_dump(mode="json"),
                                        "enabled": True,
                                    },
                                ),
                                actor=UpdateActor.USER,
                                reason="User requested direct-company Massive newswire recall",
                            )
            changes[ticker] = dict(
                revision=revision, changed=changed, seeded=missing, enabled_bindings=enabled
            )
    return changes


if __name__ == "__main__":
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.settings import DoxAgentSettings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        print(json.dumps(configure(repo, apply=args.apply, backup=args.backup)))
    finally:
        repo.close()
