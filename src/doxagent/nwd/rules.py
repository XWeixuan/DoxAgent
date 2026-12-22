"""Broad issuer-disclosure gate, with narrowly scoped solicitation exclusions."""

import regex

VERSION = "nwd-rules-v1"
POSITIVE = regex.compile(
    r"/PRNewswire/|\bSOURCE\b|GLOBE\s*NEWSWIRE|BUSINESS\s*WIRE|Newsfile Corp\.|"
    r"ACCESS Newswire|\b(?:announc\w*|report\w*|disclos\w*|enter\w*|receiv\w*|complet\w*|"
    r"launch\w*|provid\w*|updat\w*|confirm\w*|agree\w*|appoint\w*|declar\w*|expand\w*)\b",
    regex.I,
)
NEGATIVE = regex.compile(
    r"lead plaintiff|investor deadline|shareholder alert|"
    r"encourages?.{0,70}investors?.{0,50}contact|reminds? investors?.{0,80}(?:deadline|lawsuit)|"
    r"investors?.{0,40}(?:secure counsel|join.{0,15}class action)",
    regex.I,
)


def screen(message, securities):
    text = "\n".join(v for v in (message.title, message.summary, message.body) if v)
    if NEGATIVE.search(message.title or "", timeout=0.02):
        return [], "NEGATIVE_SOLICITATION"
    candidates = securities.identify(text)
    if not candidates:
        return [], "NO_SECURITY"
    if not POSITIVE.search(text, timeout=0.02):
        return [], "NO_DISCLOSURE"
    return candidates, None
