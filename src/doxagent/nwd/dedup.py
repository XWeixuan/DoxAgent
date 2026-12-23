"""NWD-only publisher identity aliases; shares the bounded committed cache."""

from collections import OrderedDict
from dataclasses import dataclass

from doxagent.content_enrichment.release_links import release_key
from doxagent.message_bus_v2.advanced_deduplication import AdvancedDeduplication, Features, features


@dataclass(frozen=True)
class ReleaseFeatures(Features):
    releases: tuple = ()


class NwdDeduplication(AdvancedDeduplication):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.release_ids = {}
        self.release_keys = {}

    @staticmethod
    def features(message, source):
        f = features(message, source)
        if f is None:
            return None
        own, _ = release_key(message.url)
        urls = message.metadata.get("media_enrichment", {}).get("publisher_release_urls", [])
        publisher = own.split(":", 1)[0]
        aliases = set()
        for url in [message.url, *(urls[:32] if isinstance(urls, list) else [])]:
            key, slug = release_key(url)
            if own and key.startswith(publisher + ":"):
                aliases.add(key)
                if slug:
                    aliases.add(slug)
        return ReleaseFeatures(f.bucket, f.source, f.url, f.title, f.body, tuple(sorted(aliases)))

    @staticmethod
    def _keys(f):
        # Strategy, delivery mode and access rights remain isolated; only an
        # explicit same-publisher identity may cross languages.
        return [(f.bucket[0], f.bucket[1], f.bucket[3], k) for k in getattr(f, "releases", ())]

    def check(self, f, *, now=None):
        if f is not None:
            with self.lock:
                self._expire(self.clock() if now is None else now)
                for key in self._keys(f):
                    if ids := self.release_ids.get(key):
                        self.metrics["publisher_release"] += 1
                        return ("publisher_release", next(reversed(ids))), self.epochs[f.bucket[0]]
        return super().check(f, now=now)

    def remember(self, f, key, stamp):
        with self.lock:
            super().remember(f, key, stamp)
            if key in self.records:
                keys = self._keys(f)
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
