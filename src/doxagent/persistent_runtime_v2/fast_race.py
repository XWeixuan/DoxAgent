"""Two independent branch tasks; the current Effect owner consumes each completion.

No writes, cancellation, provider fallback, or worker threads live here.
"""

import asyncio


class TradeRace:
    def __init__(self, branches):
        self.tasks = {}
        self.completed = []
        self.ready = asyncio.Event()
        for label, run in branches.items():
            self.tasks[label] = asyncio.create_task(self._run(label, run))

    async def _run(self, label, run):
        try:
            value = await run()
        except Exception as exc:
            value = exc
        self.completed.append((label, value))
        self.ready.set()

    async def next_results(self):
        while not self.completed:
            if self.finished:
                return []
            self.ready.clear()
            await self.ready.wait()
        values, self.completed = self.completed, []
        return values

    @property
    def finished(self):
        return all(task.done() for task in self.tasks.values())
