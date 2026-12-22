"""Publisher clocks only. Formatting an ISO timestamp does not refine precision."""

from datetime import UTC, datetime, timedelta

from .schema import Publication


def parse(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (ValueError, TypeError):
        return None


def publication(message, source_id):
    md = message.metadata
    enrichment = md.get("media_enrichment") or {}
    original = parse(enrichment.get("publisher_published_at"))
    stamp = message.published_at
    precision = md.get("publication_time_precision")
    if precision is None and source_id in {
        "prnewswire_massive",
        "globenewswire_massive",
        "access_newswire_massive",
        "tmx_newsfile_massive",
        "synoptic_prnewswire",
    }:
        precision = "minute"
    evidence = "publisher_feed"
    if original:
        publisher_precision = enrichment.get("publisher_time_precision") or precision or "minute"
        # A nonzero publisher second can refine a minute feed within that same minute.
        # Zero seconds alone cannot establish second precision, and a later update cannot reset age.
        if publisher_precision == "minute" and (original.second or original.microsecond):
            publisher_precision = "second"
        refinement = (
            publisher_precision == "second"
            and precision == "minute"
            and 0 <= (original - stamp).total_seconds() < 60
        )
        stamp = (
            original
            if refinement or message.publication_time_basis != "EXACT"
            else min(original, stamp)
        )
        precision = publisher_precision
        evidence = "publisher_page"
    elif source_id in {"synoptic_prnewswire", "ibkr_broadtape_press"}:
        # Synoptic createdAt is ingestion; IBKR row.time is a provider-news clock.
        return None
    elif message.publication_time_basis != "EXACT":
        return None
    if not stamp.tzinfo or precision not in {"second", "minute"}:
        return None
    return Publication(
        lower=stamp,
        upper=stamp + timedelta(seconds=60 if precision == "minute" else 1),
        precision=precision,
        evidence=evidence,
    )


def early_expired(message, source_id, now, seconds=60):
    p = publication(message, source_id)
    return bool(p and (now - p.upper).total_seconds() > seconds)
