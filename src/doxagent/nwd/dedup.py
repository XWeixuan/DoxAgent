"""NWD keeps publisher aliases but distinguishes revisions behind identical titles."""

from dataclasses import dataclass

from doxagent.message_bus_v2.publisher_deduplication import PublisherDeduplication, ReleaseFeatures

from .observations import edition


@dataclass(frozen=True)
class _Edition(ReleaseFeatures):
    core: bytes = b""


class NwdDeduplication(PublisherDeduplication):
    compare_editions = True

    @staticmethod
    def features(message, source):
        f = PublisherDeduplication.features(message, source)
        if not f or not f.body:
            return f
        return _Edition(**vars(f), core=edition(f.body))

    def _compatible(self, incoming, key):
        if not super()._compatible(incoming, key):
            return False
        old = self.records[key][0]
        if not incoming.title or incoming.title != old.title:
            return True
        if incoming.url and incoming.url == old.url:
            return True
        if getattr(incoming, "releases", ()) and (
            any(r in getattr(old, "releases", ()) for r in incoming.releases)
            or (incoming.body_key and incoming.body_key == getattr(old, "body_key", ""))
        ):
            return True
        # A changed figure, negation or new paragraph can survive a 95% match.
        return not (
            getattr(incoming, "core", None)
            and getattr(old, "core", None)
            and incoming.core != old.core
        )
