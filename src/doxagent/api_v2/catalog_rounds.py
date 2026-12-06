"""Bounded direct hourly statistics; no raw-proof scan or directory thread pool."""
from doxagent.message_bus_v2.collection_plane.source_rounds import recent_rounds_many


def catalog_rounds(store, bindings, now, *, units, db):
    return recent_rounds_many(store, bindings, now)
