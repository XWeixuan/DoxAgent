"""Bounded parallel reads for the global directory, retaining every round proof."""
import time
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from doxagent.message_bus_v2.collection_plane.source_rounds import recent_rounds_many
from doxagent.v2_read.query_budget import QueryDeadlineExceeded, deadline as query_deadline


def catalog_rounds(store, bindings, now, *, units, db):
    if len(bindings) < 64:
        return recent_rounds_many(store, bindings, now, units=units, db=db)
    # One connection per reader; never share SQLite connections across threads.
    # Freeze the same heads and wall-clock bounds as the original serial read.
    batches = [bindings[i::4] for i in range(4)]
    by_binding = {}
    for row in units:
        by_binding.setdefault(row['binding_id'], []).append(row)
    deadline = time.monotonic() + 25
    if query_deadline.get() is not None:
        deadline = min(deadline, query_deadline.get())

    def read(batch):
        heads = [u for b in batch for u in by_binding.get(b['binding_id'], ())]
        with store.connect() as connection:
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
            try:
                return recent_rounds_many(store, batch, now, units=heads, db=connection)
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_INTERRUPT and time.monotonic() >= deadline:
                    raise QueryDeadlineExceeded() from None
                raise
            finally:
                connection.set_progress_handler(None, 0)

    result = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='catalog-rounds') as pool:
        for rows in pool.map(read, batches):
            result.update(rows)
    return result
