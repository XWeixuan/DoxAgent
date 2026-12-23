"""Compatibility name; NWD keeps its own cache and resource limits."""

from doxagent.message_bus_v2.publisher_deduplication import (
    PublisherDeduplication as NwdDeduplication,
)

__all__ = ["NwdDeduplication"]
