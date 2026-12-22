"""One compiled, read-only securities subset; no per-message external queries."""

import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

WORDS = re.compile(r"[^\W_]+", re.UNICODE)
SYMBOL = re.compile(
    r"(?:\b(?:NASDAQ|NYSE)(?:\s+(?:GLOBAL|CAPITAL|STOCK|MARKET|SELECT))*"
    r"\s*[:：]\s*|\$)([A-Z][A-Z0-9.\-]{0,12})\b",
    re.I,
)


def words(text):
    return tuple(WORDS.findall(unicodedata.normalize("NFKC", text).casefold()))


class Securities:
    def __init__(self, payload):
        self.version = payload["version"]
        self.symbols = {r["symbol"]: r for r in payload["securities"]}
        self.index = defaultdict(list)
        for r in self.symbols.values():
            for name in dict.fromkeys(r["names"]):
                tokens = words(name)
                if tokens:
                    self.index[tokens[0]].append((tokens, r["symbol"]))

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def identify(self, text):
        hits = {
            m.group(1).upper(): m.group(0)
            for m in SYMBOL.finditer(text)
            if m.group(1).upper() in self.symbols
        }
        tokens = words(text)
        for i, token in enumerate(tokens):
            for alias, symbol in self.index.get(token, ()):
                if tokens[i : i + len(alias)] == alias:
                    hits.setdefault(symbol, " ".join(alias))
        return [
            {"ticker": k, "name": self.symbols[k]["name"], "match": v}
            for k, v in sorted(hits.items())
        ]
