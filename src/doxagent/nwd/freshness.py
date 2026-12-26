"""NWD source clocks. Arrival can bound a publication, never create one."""

from datetime import UTC, datetime, timedelta

from .schema import Publication

BROADTAPE = "ibkr_broadtape_press"
# Listing/SDK defaults where the adapter does not declare precision. In
# particular, BroadTape tickNews epoch milliseconds carry minute-aligned times.
SOURCE_PRECISION = {
    "businesswire_massive": "second",
    "prnewswire_massive": "minute",
    "globenewswire_massive": "minute",
    "access_newswire_massive": "minute",
    "tmx_newsfile_massive": "minute",
    "synoptic_prnewswire": "minute",
    BROADTAPE: "minute",
}


def parse(value):
    if not value:
        return None
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (ValueError, TypeError):
        return None


def publication(message, source_id, *, first_seen_at=None):
    md = message.metadata
    enrichment = md.get("media_enrichment") or {}
    # A shared Article can be delivered by a sibling binding. Its timestamps
    # still belong to the captured material, not the delivery target.
    if md.get("provider") == "ibkr":
        source_id = BROADTAPE
    elif md.get("provider") == "synoptic":
        source_id = "synoptic_prnewswire"
    observations = [first_seen_at]
    if message.admission_context:
        observations.append(message.admission_context.observed_at)
    if source_id == BROADTAPE:
        # Multipart assembly may give the Article the last fragment's time.
        observations.append(md.get("acquisition_received_at"))
        observations.extend(
            part.get("observed_at") for part in md.get("wire_material", {}).get("members", ())
        )
    seen = min(filter(None, map(parse, observations)), default=None)

    def clock(stamp, precision, evidence):
        if not stamp or not stamp.tzinfo or precision not in {"second", "minute"}:
            return None
        # A minute clock cannot start partway through a minute.
        if stamp.second or stamp.microsecond:
            precision = "second"
        return Publication(
            lower=stamp,
            upper=stamp + timedelta(seconds=60 if precision == "minute" else 1),
            precision=precision,
            evidence=evidence,
            first_seen_at=seen,
        )

    # EXACT distinguishes parsed row.time / sourceTimestamp from requested_at
    # and Synoptic createdAt fallbacks. It does not imply second precision.
    precision = md.get("publication_time_precision") or SOURCE_PRECISION.get(source_id)
    feed = None
    if message.publication_time_basis == "EXACT":
        feed = clock(
            message.published_at,
            precision,
            "provider_clock" if source_id == BROADTAPE else "publisher_feed",
        )
    page = clock(
        parse(enrichment.get("publisher_published_at")),
        enrichment.get("publisher_time_precision") or precision or "minute",
        "publisher_page",
    )
    # Only an actual publisher second can refine the same minute's listing.
    if page and (
        not feed
        or page.lower <= feed.lower
        or (feed.precision == "minute" and page.precision == "second" and page.lower < feed.upper)
    ):
        return page
    return feed


def early_expired(message, source_id, now, seconds=60):
    p = publication(message, source_id)
    return bool(p and now > p.deadline(seconds))
