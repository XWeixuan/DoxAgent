"""Bounded deterministic relevance rules for shared distribution."""

from __future__ import annotations

import logging
import unicodedata

import regex  # type: ignore[import-untyped]

from .monitoring_terms import L2Term, TickerMonitoringTerms
from .schema import RawMessageInput

logger = logging.getLogger(__name__)


def _normalize(value: str | None) -> str:
    return " ".join(unicodedata.normalize("NFC", value or "").split())


class PreparedText:
    """Lazy field normalization for one unchanged matching view."""
    def __init__(self, message):
        self.message = message
        self.fields = {}
        self.errors = 0

    def text(self, field):
        if field not in self.fields:
            self.fields[field] = ("\n".join(self.text(f) for f in ('title', 'summary', 'body'))
                                  if field == 'all' else _normalize(getattr(self.message, field)))
        return self.fields[field]


def _match(term: L2Term, message: RawMessageInput | PreparedText, *, strict: bool = False) -> bool:
    prepared = message if isinstance(message, PreparedText) else PreparedText(message)
    text = prepared.text(term.field)
    pattern = term.regex
    if term.literal is not None:
        pattern = regex.escape(_normalize(term.literal))
        if term.whole_word:
            pattern = rf"(?<!\w){pattern}(?!\w)"
    assert pattern is not None
    flags = 0 if term.case_sensitive else regex.IGNORECASE
    try:
        cached = getattr(term, '_runtime_compiled', None)
        if cached is None or cached[:2] != (pattern, flags):
            try:
                compiled = regex.compile(pattern, flags)
            except regex.error as exc:
                compiled = (str(exc),)
            cached = (pattern, flags, compiled)
            object.__setattr__(term, '_runtime_compiled', cached)
        if isinstance(cached[2], tuple):
            raise regex.error(cached[2][0])
        return cached[2].search(text, timeout=0.02) is not None
    except (regex.error, TimeoutError) as exc:
        if strict:
            raise
        prepared.errors += 1
        logger.warning("invalid or timed-out L2 rule: %s", type(exc).__name__)
        return False


def regex_relevant(terms: TickerMonitoringTerms, language: str, message: RawMessageInput) -> bool:
    return match_rules(terms.l2, language, message)


def match_rules(rule_map, language: str, message: RawMessageInput | PreparedText, *, strict=False) -> bool:
    message = message if isinstance(message, PreparedText) else PreparedText(message)
    for current in dict.fromkeys((language, "en")):
        rules = rule_map.get(current)
        if rules is None:
            continue
        for group in rules.groups:
            if group.any and not any(_match(item, message, strict=strict) for item in group.any):
                continue
            if not all(_match(item, message, strict=strict) for item in group.all):
                continue
            if any(_match(item, message, strict=strict) for item in group.none):
                continue
            return True
    return False
