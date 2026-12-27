"""Massive-only rule selection, sharing the bounded production matching engine."""

import logging

import regex

from doxagent.fast_sources import FAST_DISTRIBUTION

from .relevance import PreparedText, match_rules

logger = logging.getLogger(__name__)


def massive_configured(terms, language):
    return bool(
        terms
        and any(terms.massive_l2.get(k) and terms.massive_l2[k].groups for k in (language, "en"))
    )


def massive_relevant(terms, language, message):
    return match_rules(terms.massive_l2, language, message)


def uses_massive_rules(source):
    from .schema import AcquisitionMode

    return source.acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION and (
        source.delivery_mode == "production"
        or source.default_parameters.get("massive_regex_enabled") is True
    )


def fast_hit(terms, language, view, *, distribution, full_positive=False):
    """A cached decision alone cannot attest to this summary or even this source."""
    if not terms.massive_fastlane:
        return False
    try:
        if distribution:
            if not full_positive and not match_rules(terms.massive_l2, language, view, strict=True):
                return False
            equal = getattr(terms, "_same_fast_rules", None)
            if equal is None:
                equal = terms.massive_l2 == terms.massive_fastlane
                object.__setattr__(terms, "_same_fast_rules", equal)
            if equal:
                return True
        return match_rules(terms.massive_fastlane, language, view, strict=True)
    except (regex.error, TimeoutError) as exc:
        logger.warning("Fast matching degraded to ordinary: %s", type(exc).__name__)
        return False


def fast_proof(row, source, raw, message, revision):
    found, language = row["_fast_context"]
    if (
        not found
        or not found[1].massive_fastlane
        or row.get("_match_failed")
        or found[0] != row["terms_revision"]
        or found[1].ticker != raw.ticker
        or raw.source_id != source.source_id
        or raw.binding_id != row["binding_id"]
    ):
        return None
    view = row.get("_prepared_text")
    # content_evidence can come from an older enrichment input. Never borrow
    # its summary when the current classification view disagrees.
    summary = raw.metadata.get("content_evidence", {}).get("summary")
    if (
        summary != message.summary
        or raw.title != message.title
        or raw.body != message.fallback_body
    ):
        summary = None
    final = raw.title, summary, raw.body
    unchanged = view is not None and final == (
        view.message.title,
        view.message.summary,
        view.message.body,
    )
    if not unchanged:
        view = PreparedText(
            message.model_copy(
                update={
                    "title": raw.title,
                    "body": raw.body,
                    "summary": summary,
                }
            )
        )
    distribution = source.source_id in FAST_DISTRIBUTION
    if distribution and not uses_massive_rules(source):
        return None
    if not fast_hit(
        found[1],
        language,
        view,
        distribution=distribution,
        full_positive=unchanged and bool(row.get("_positive_regex") or row.get("_regex_match")),
    ):
        return None
    return dict(
        hit=True,
        source_id=raw.source_id,
        ticker=raw.ticker,
        terms_revision=found[0],
        content_revision=revision,
    )
