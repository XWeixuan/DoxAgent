"""NWD observation clocks. No observation consumes a delivery or reserves a Case."""

import logging
import re
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import blake2b
from threading import Lock
from time import time

from doxagent.content_enrichment.release_links import release_key
from doxagent.message_bus_v2.advanced_deduplication import loose_url, normalize
from doxagent.message_bus_v2.body_results import access_scope
from doxagent.message_bus_v2.deduplication import language
from doxagent.message_bus_v2.publisher_deduplication import release_body_key

from . import SOURCES
from .freshness import parse, publication
from .schema import Publication

log = logging.getLogger(__name__)
# Ignore syndication furniture only. Keep dates, figures, units, case outcomes
# and the entire disclosure, including any new paragraph after the lead.
_DATELINE = re.compile(
    r"(, [a-z]{2})(?: and | / )([a-z.'-]{2,32}), [a-z]{2,24}"
    r"(?: / access newswire)? / (?=[a-z]+ \d{1,2}, \d{4} / )"
)
_TRACKER = re.compile(r"https://www\.globenewswire\.com/tracker\?data=[\w%+/=_-]+")
_SPECIFIC = re.compile(r"\b(?:[a-z]{2,12}-\d{3,}|nct\d{6,})\b|\d+(?:\.\d+)?%|\$\d+")


def digest(value):
    return blake2b(value.encode(), digest_size=16).digest() if value else b""


def edition(text):
    """Digest of a normalized complete release, never a truncated lead."""
    if not text:
        return b""
    start = text.find(" contacts media:", max(0, len(text) - 2000))
    if start > 500 and "@" in text[start:]:
        text = text[:start]
    if " / " in text:
        text = _DATELINE.sub(r"\1 / \2 / ", text, count=1)
    if "/tracker?" in text:
        text = " ".join(_TRACKER.sub("", text).split())
    if "<" in text:
        text = text.replace("<alpha>", "α").replace("<beta>", "β")
    if not text.isascii():
        text = text.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    # Collapse spacing around punctuation without merging words or digits.
    for mark in ",.:;()":
        text = text.replace(" " + mark, mark).replace(mark + " ", mark)
    return digest(text)


@dataclass(frozen=True, slots=True)
class Proof:
    token: bytes
    scope: tuple
    lang: str
    url: bytes
    title: bytes
    specific: bool
    releases: tuple
    slug: bytes
    prn: str
    body: bytes
    clock: Publication | None
    seen: datetime

    def keys(self):
        yield from self.releases
        if self.url:
            yield b"u" + self.url
        if self.body:
            yield b"b" + self.body
        if self.specific:
            yield b"t" + self.title
        if self.slug:
            yield b"s" + self.slug

    def matches(self, old):
        if self.scope != old.scope:
            return False
        linked = any(key in old.releases for key in self.releases)
        if self.lang != old.lang and not linked:
            return False
        if self.slug and self.slug == old.slug and self.releases[0] != old.releases[0]:
            return bool(self.prn and self.prn == old.prn)
        if self.lang != old.lang:
            return True
        if self.body and old.body:
            return self.body == old.body or (linked and self.releases[0] != old.releases[0])
        if linked or (self.url and self.url == old.url):
            return True
        # Distinct publisher editions (especially PRN slugs) require body proof.
        return self.specific and self.title == old.title and not (self.releases and old.releases)


def proof(message, source_id, mode, observed_at, *, full=False, default_language=""):
    md = message.metadata
    seen = parse(observed_at)
    p = publication(message, source_id, first_seen_at=seen)
    if p and p.first_seen_at:
        seen = p.first_seen_at
    scope = (mode, access_scope(message, source_id))
    lang = language(message, source_id) or default_language or ""
    title = normalize(message.title)
    url = loose_url(message.url)
    own, slug = release_key(message.url)
    body = normalize(message.body) if full and message.body and len(message.body) <= 131072 else ""
    releases = [own] if own else []
    if own and full:
        aliases = (md.get("media_enrichment") or {}).get("publisher_release_urls")
        if isinstance(aliases, list):
            for alias in aliases[:32]:
                key = release_key(alias)[0]
                if key.startswith(own.partition(":")[0] + ":") and key not in releases:
                    releases.append(key)
    trace = md.get("pipeline_trace") or {}
    identity = (
        scope,
        source_id,
        message.external_id or url or title,
        trace.get("capture_id") or str(observed_at),
    )
    return Proof(
        digest(repr(identity)),
        scope,
        lang,
        digest(url),
        digest(title),
        len(title) >= 60 and bool(_SPECIFIC.search(title)),
        tuple(map(digest, releases)),
        digest(slug),
        release_body_key(message.body, message.title, body) if slug and body else "",
        edition(body),
        p,
        seen,
    )


class Observations:
    """Bounded fixed-size evidence. Only short index operations hold the mutex."""

    def __init__(self, cap=8192, ttl=43200, clock=time):
        self.cap, self.ttl, self.clock = cap, ttl, clock
        self.lock = Lock()
        self.rows = OrderedDict()
        self.index = {}
        self.cold = {}

    def _remove(self, token):
        _, old = self.rows.pop(token)
        for key in old.keys():
            bucket = self.index[key]
            bucket.pop(token)
            if not bucket:
                del self.index[key]

    def remember(self, item):
        if item.seen is None or not any(item.keys()):
            return
        with self.lock:
            now = self.clock()
            while self.rows and next(iter(self.rows.values()))[0] <= now - self.ttl:
                self._remove(next(iter(self.rows)))
            current = self.rows.get(item.token)
            if current:
                if current[1] == item or (current[1].body and not item.body):
                    return
                self._remove(item.token)
            self.rows[item.token] = (now, item)
            for key in item.keys():
                self.index.setdefault(key, {})[item.token] = item
            if len(self.rows) > self.cap:
                self._remove(next(iter(self.rows)))

    def stamp(self, item):
        # Buckets are insertion ordered. An upgrade removes and reinserts its
        # token. Only the last proof per affected key is needed on the writer.
        with self.lock:
            return tuple(
                next(reversed(bucket.values())) if (bucket := self.index.get(key)) else None
                for key in item.keys()
            )

    def effective(self, item):
        """Clock of this version. A local observation alone cannot authorize it."""
        p = item.clock
        if not p or not item.seen:
            return None
        seen = item.seen
        cutoff = self.clock() - self.ttl
        with self.lock:
            for key in item.keys():
                for old in self.index.get(key, {}).values():
                    if old is item or item.token == old.token or not item.matches(old):
                        continue
                    if self.rows[old.token][0] <= cutoff:
                        continue
                    seen = min(seen, old.seen)
                    if old.clock and old.clock.lower < p.lower:
                        p = old.clock
        return p if seen == p.first_seen_at else p.model_copy(update={"first_seen_at": seen})

    def warm(self, live):
        """Load only keys for a bounded recent slice. No startup body reads."""
        cutoff = datetime.fromtimestamp(self.clock(), UTC) - timedelta(seconds=self.ttl)
        try:
            with live.bus._connect() as db:
                rows = db.execute(
                    "SELECT article_key,title,url FROM live_articles "
                    "INDEXED BY live_article_observed "
                    "WHERE first_seen_at>=? AND source_id IN (?,?,?,?,?,?,?) "
                    "ORDER BY first_seen_at DESC LIMIT ?",
                    (cutoff.isoformat(), *SOURCES, self.cap),
                ).fetchall()
            cold = {}
            for key, title, url in rows:
                for hint in (digest(normalize(title)), digest(loose_url(url))):
                    if hint and len(cold.setdefault(hint, [])) < 4:
                        cold[hint].append(key)
            with self.lock:
                self.cold = cold
        except Exception:
            log.exception("NWD recent observation preload unavailable")

    def restore(self, live, item):
        from doxagent.content_enrichment.publisher_cleanup import clean_message
        from doxagent.message_bus_v2.schema import RawMessageInput

        with self.lock:
            # Keep the hint visible while reading. A second concurrent carrier
            # must not mistake an in-progress lookup for a negative result.
            keys = set(self.cold.get(item.url, ())) | set(self.cold.get(item.title, ()))
        if not keys:
            return
        try:
            with live.bus._connect() as db:
                rows = [
                    db.execute(
                        "SELECT source_id,delivery_mode,first_seen_at,result_ref,input_ref "
                        "FROM live_articles WHERE article_key=?",
                        (key,),
                    ).fetchone()
                    for key in keys
                ]
            for row in filter(None, rows):
                sid, mode, observed, result, raw = row
                if parse(observed).timestamp() <= self.clock() - self.ttl:
                    continue
                m = clean_message(RawMessageInput.model_validate(live.load(result or raw)))
                self.remember(proof(m, sid, mode, observed, full=bool(result and complete(m))))
        except Exception:
            log.exception("NWD historical observation unavailable")
        finally:
            with self.lock:
                self.cold.pop(item.url, None)
                self.cold.pop(item.title, None)


def complete(message):
    from doxagent.message_bus_v2.distribution_repository import _complete_body_verified

    return _complete_body_verified(message)
