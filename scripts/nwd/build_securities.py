"""Build an offline, reproducible CDECR alias + Nasdaq eligibility snapshot.

No fetches occur in the runtime. Unknown security types are explicit quarantines.
"""

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

SPECIAL = re.compile(
    r"\b(preferred|preference|pfd|warrants?|rights?(?!\s+to\s+receive)|units?|"
    r"notes?|debentures?|bonds?|fund|ETF|ETN|business development company|"
    r"structured|certificates|ZONES)\b",
    re.I,
)
EQUITY = re.compile(
    r"\b(common (?:stock|shares?)|ordinary (?:stock|shares?)|ord shares?|"
    r"american depos(?:itary|itory) (?:stock|shares?|receipts?)|capital stock|"
    r"ADRs?|ADSs?|(?:New York|NY) Registry Shares|registered shares|"
    r"(?:common )?subordinate voting shares)\b",
    re.I,
)


def build(inputs, catalogs):
    eligible, unknown, receipts = {}, [], {}
    for file, exchange in (("nasdaqlisted.txt", "NASDAQ"), ("otherlisted.txt", "NYSE")):
        raw = (inputs / file).read_bytes()
        receipts[file] = hashlib.sha256(raw).hexdigest()
        lines = raw.decode().splitlines()
        for row in csv.DictReader(lines[:-1], delimiter="|"):
            if exchange == "NYSE" and row["Exchange"] != "N":
                continue
            if any(row.get(k) == "Y" for k in ("Test Issue", "ETF", "NextShares")):
                continue
            name = row["Security Name"]
            symbol = row.get("Symbol") or row["ACT Symbol"]
            # Nasdaq's display name labels TVC as common stock; issuer identifies PARRS bonds.
            # https://tva.q4ir.com/investment-opportunities/default.aspx
            if symbol in {"TVC", "TVE"}:
                continue
            if SPECIAL.search(name) or "$" in symbol:
                continue
            ambiguous_trust = re.search(r"\btrust\b", name, re.I) and not re.search(
                r"\b(REIT|real estate|realty|properties|corporation|corp|company|bancorp)\b",
                name,
                re.I,
            )
            if not EQUITY.search(name) or ambiguous_trust:
                unknown.append(dict(symbol=symbol, name=name, exchange=exchange))
                continue
            company = re.split(
                r"\s+-\s+|\s+(?:Class [A-Z]|Common Stock|Common Shares?|Ordinary Shares?|"
                r"American Depos|ADRs?)\b",
                name,
                maxsplit=1,
                flags=re.I,
            )[0].strip()
            short = re.sub(
                r"\b(?:Inc|Corp|Corporation|Limited|Ltd|plc)\.?\s*$", "", company, flags=re.I
            ).strip(" .,")
            eligible[symbol] = dict(
                symbol=symbol,
                name=company,
                exchange=exchange,
                security_kind="ADR"
                if re.search(r"american depos|\bAD[RS]", name, re.I)
                else "COMMON",
                issuer_id=None,
                names=list(dict.fromkeys([company, short])),
            )
    issuers = defaultdict(set)
    for row in json.loads((catalogs / "instruments.json").read_text(encoding="utf-8")):
        if row["ticker"] in eligible and row.get("issuer_id"):
            issuers[row["issuer_id"]].add(row["ticker"])
            eligible[row["ticker"]]["issuer_id"] = row["issuer_id"]
    for row in json.loads((catalogs / "companies.json").read_text(encoding="utf-8")):
        for name in [row["name"], *row.get("aliases", [])]:
            tokens = re.findall(r"[^\W_]+", name.casefold())
            # Generated single-token aliases (Business, Information, Under) are unsafe.
            if not tokens or len(tokens) > 14 or name.upper() in eligible:
                continue
            if len(tokens) == 1 and (
                len(tokens[0]) < 5 or name != row["name"] or tokens[0] == "nasdaq"
            ):
                continue
            for symbol in issuers[row["id"]]:
                eligible[symbol]["names"].append(name)
    # Directory-derived one-word names retain identity only if sufficiently specific.
    common_words = {
        "click",
        "people",
        "southern",
        "under",
        "business",
        "information",
        "global",
        "general",
        "national",
        "international",
        "company",
        "holding",
        "holdings",
        "first",
        "united",
        "target",
        "benefit",
        "complete",
        "release",
    }
    for row in eligible.values():
        row["names"] = sorted(
            set(n for n in row["names"] if len(n) >= 5 and n.casefold() not in common_words)
        )
    content = dict(inputs=receipts, securities=sorted(eligible.values(), key=lambda r: r["symbol"]))
    version = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]
    return dict(version=version, **content), unknown


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--catalogs", type=Path, default=Path("src/cdecr/catalogs/v2"))
    parser.add_argument("--output", type=Path, default=Path("src/doxagent/nwd/securities.json"))
    args = parser.parse_args()
    payload, unknown = build(args.inputs, args.catalogs)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    args.output.with_suffix(".unclassified.json").write_text(
        json.dumps(unknown, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            dict(
                version=payload["version"],
                eligible=len(payload["securities"]),
                unclassified=len(unknown),
            )
        )
    )
