"""Update only the four new tickers; preserve the existing eight Massive definitions."""

import argparse
import json

from doxagent.message_bus_v2.monitoring_terms import (
    L2Group,
    L2Language,
    L2Term,
    MonitoringTermsService,
)

COMPANIES = {
    "CGEM": r"\bCullinan\s+(?:Therapeutics|Oncology)\b",
    "GPCR": r"\bStructure\s+Therapeutics\b",
    "PRAX": r"\bPraxis\s+Precision(?:\s+Medicines?)?\b",
    "RGNX": r"\b(?:REGENX[\s-]*BIO|RegenX\s+Biosciences)\b",
    "XENE": r"\bXenon\s+Pharma(?:ceuticals?)?\b",
    "ABSI": r"\bAbsci(?:\s+(?:Corporation|Corp\.?))?\b",
    "IVA": r"\b(?:Inventiva|INVENTIVA)\b|\b(?i:Inventiva\s+(?:Pharma|S\.?\s*A\.?))\b",
    "KOD": r"\bKodiak\s+Sciences\b",
    "ANNX": r"\bAnnexon(?:\s+Biosciences)?\b",
    "ORKA": r"\bOruka(?:\s+Therapeutics)?\b",
    "MNOV": r"\bMedici[\s-]?Nova\b",
    "BIOA": r"\bBioAge(?:\s+Labs)?\b",
}


NEW_TICKERS = {"ANNX", "ORKA", "MNOV", "BIOA"}


def rules(ticker):
    if ticker in NEW_TICKERS:
        return L2Language(
            groups=[
                L2Group(id="direct_company_name", any=[L2Term(regex=COMPANIES[ticker])]),
                L2Group(
                    id="direct_stock_symbol",
                    any=[
                        L2Term(regex=r"(?<![\w$])" + ticker + r"(?![\w-])", case_sensitive=True),
                        L2Term(regex=r"(?<!\w)\$" + ticker + r"(?![\w-])"),
                    ],
                ),
            ]
        )
    # GPCR is a receptor class, ABSI a body-shape index, IVA a common tax
    # abbreviation, and KOD a short ambiguous acronym. Require stock notation.
    qualified = (
        r"(?<!\w)(?:\$|(?i:NASDAQ)\s*[:：]\s*|"
        r'(?i:ticker|trading\s+symbol|stock\s+symbol)\s*[:=]?\s*["\x27]?\s*)' + ticker + r"(?!\w)"
    )
    stock = [L2Term(regex=qualified)]
    if ticker in {"CGEM", "PRAX", "RGNX", "XENE"}:
        stock.append(L2Term(regex=r"(?<![\w$])" + ticker + r"(?![\w-])", case_sensitive=True))
    return L2Language(
        groups=[
            L2Group(
                id="direct_company_name",
                any=[L2Term(regex=COMPANIES[ticker], case_sensitive=ticker == "IVA")],
            ),
            L2Group(id="direct_stock_symbol", any=stock),
        ]
    )


def configure(repository, *, apply=False):
    service = MonitoringTermsService(repository)
    changes = {}
    for ticker in sorted(NEW_TICKERS):
        found = service.get(ticker)
        if found is None:
            raise ValueError("Missing existing monitoring terms: " + ticker)
        revision, before = found
        desired = before.model_copy(
            update={
                "expected_revision": revision,
                "massive_l2": {language: rules(ticker) for language in before.massive_l2},
            }
        )
        if before.massive_l2 == desired.massive_l2:
            changes[ticker] = dict(revision=revision, changed=False)
            continue
        new_revision = service.apply(desired, actor="USER") if apply else revision
        changes[ticker] = dict(
            revision=new_revision,
            changed=True,
            massive_l2=desired.model_dump(mode="json")["massive_l2"],
        )
    return changes


if __name__ == "__main__":
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.settings import DoxAgentSettings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        print(json.dumps(configure(repo, apply=args.apply)))
    finally:
        repo.close()
