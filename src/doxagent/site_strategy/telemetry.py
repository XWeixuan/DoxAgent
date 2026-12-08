"""Bounded best-effort technical events, outside website/identity execution slots."""

import asyncio
import logging
import sqlite3
from .storage import registry_io


class DiagnosticEvents:
    def __init__(self, repository):
        self.repository = repository
        self.queue = asyncio.Queue(maxsize=2048)
        self.task = None
        self.dropped = 0
        self.stopping = False

    def submit(self, event):
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped += 1
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())

    def submit_job(self, operation, *args):
        # Only small, already prepared diagnostic values; never HTML or leases.
        self.submit((operation,args))

    async def run(self):
        while not self.stopping or not self.queue.empty():
            try:
                first = await asyncio.wait_for(self.queue.get(), 0.5)
            except TimeoutError:
                if self.queue.empty():
                    return
                continue
            batch = [first]
            await asyncio.sleep(.1)
            while len(batch) < 128 and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                events=[v for v in batch if not isinstance(v,tuple)]
                if events:
                    await registry_io(self.repository.append_events,events)
                for operation,args in (v for v in batch if isinstance(v,tuple)):
                    await registry_io(self.repository.diagnostic_work,operation,*args)
            except Exception as exc:
                self.dropped += len(batch)
                if isinstance(exc,sqlite3.OperationalError) and str(exc)=='registry_auxiliary_busy':
                    continue  # Expected core-writer priority; no traceback flood.
                logging.getLogger(__name__).exception(
                    "Site diagnostic batch not persisted; evidence remains unproven"
                )

    async def close(self):
        self.stopping = True
        if self.task:
            await self.task
