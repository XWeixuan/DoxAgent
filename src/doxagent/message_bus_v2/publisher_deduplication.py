"""Publisher-declared release aliases within existing ticker publication scopes."""

import re
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256

from doxagent.content_enrichment.release_links import release_key

from .advanced_deduplication import AdvancedDeduplication, Features, features, normalize


def release_body_key(body, title="", normalized_body=""):
    # PRN regional editions can change the wire dateline and trailing issuer
    # profile. Keep every word/number of the announcement itself comparable.
    profile = re.search(
        r"\n\s*\nAbout[ \t]+([^\s]+)[ \t]+(?:Inc|Corp|Corporation|Ltd|Limited|LLC|PLC)\b",
        body,
        re.I,
    )
    issuer = normalize(title).split()[:1]
    if profile and issuer == [normalize(profile[1])]:
        core = normalize(body[: profile.start()])
    else:
        core = normalized_body or normalize(body)
    if "\nSOURCE " in body:
        footer = re.search(r"\nSOURCE[ \t]+[^\n]*\s*$", body)
        if footer and core.endswith(suffix := normalize(footer[0])):
            core = core[: -len(suffix)].rstrip()
    if any(p in core for p in (" ,", " .", " ;", " :")):
        core = re.sub(r"\s+([,.;:])", r"\1", core)
    core = re.split(r"\bfor (?:further|more) information,? (?:please )?contact:", core, maxsplit=1)[
        0
    ]
    marker = core.find(" /prnewswire/ --")
    if marker < 0:
        return sha256(core.encode()).hexdigest()
    dateline = re.sub(
        r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
        r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.? "
        r"\d{1,2}, \d{4}$",
        "<dateline>",
        core[:marker],
        count=1,
    )
    return sha256((dateline + core[marker:]).encode()).hexdigest()


@dataclass(frozen=True)
class ReleaseFeatures(Features):
    releases: tuple = ()
    release: str = ""
    slug: str = ""
    body_key: str = ""


class PublisherDeduplication(AdvancedDeduplication):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.release_ids = {}
        self.release_keys = {}

    @staticmethod
    def features(message, source):
        f = features(message, source)
        if f is None or ("businesswire.com/" not in f.url and "prnewswire.com/" not in f.url):
            return f
        own, slug = release_key(message.url)
        if not own:
            return f
        urls = message.metadata.get("media_enrichment", {}).get("publisher_release_urls", [])
        publisher = own.split(":", 1)[0]
        aliases = {own}
        for url in urls[:32] if isinstance(urls, list) else ():
            key, _ = release_key(url)
            if key.startswith(publisher + ":"):
                aliases.add(key)
        # A title slug is a locator hint, never a publisher-declared identity.
        return ReleaseFeatures(
            f.bucket,
            f.source,
            f.url,
            f.title,
            f.body,
            tuple(sorted(aliases)),
            own,
            slug,
            release_body_key(message.body, message.title, f.body) if slug and f.body else "",
        )

    @staticmethod
    def _keys(f):
        keys = getattr(f, "releases", ())
        if slug := getattr(f, "slug", ""):
            keys = (*keys, slug)  # A lookup hint, still subject to body compatibility.
        return [(f.bucket[0], f.bucket[1], f.bucket[3], k) for k in keys]

    def _compatible(self, incoming, key):
        stored = self.records[key][0]
        slug = getattr(incoming, "slug", "")
        if slug and slug == getattr(stored, "slug", "") and incoming.release != stored.release:
            # Distinct PRN IDs with the same slug can contain new material facts.
            # Prevent the old title/95%-body gates from erasing such disclosures.
            return bool(incoming.body_key and incoming.body_key == stored.body_key)
        return True

    def check(self, f, *, now=None):
        if getattr(f, "releases", ()):
            with self.lock:
                self._expire(self.clock() if now is None else now)
                for key in self._keys(f):
                    if ids := self.release_ids.get(key):
                        for representative in reversed(ids):
                            if self._compatible(f, representative):
                                gate = (
                                    "publisher_body" if ":slug:" in key[-1] else "publisher_release"
                                )
                                self.metrics[gate] += 1
                                return (gate, representative), self.epochs[f.bucket[0]]
        return super().check(f, now=now)

    def remember(self, f, key, stamp):
        if not getattr(f, "releases", ()):
            return super().remember(f, key, stamp)
        with self.lock:
            super().remember(f, key, stamp)
            if key in self.records:
                keys = self._keys(f)
                if keys:
                    self.release_keys[key] = keys
                for alias in keys:
                    self.release_ids.setdefault(alias, OrderedDict())[key] = None

    def _remove(self, key):
        for alias in self.release_keys.pop(key, ()):
            ids = self.release_ids[alias]
            ids.pop(key, None)
            if not ids:
                del self.release_ids[alias]
        super()._remove(key)
