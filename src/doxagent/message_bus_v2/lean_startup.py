"""Retired bulk cleanup entry: inspect only; use explicit, Owner-fenced handoffs.

Frozen SOURCE_SWEEP, raw receipts and legacy continuations are business work,
not disposable history. This module never changes Runtime tasks or reclassifies
legacy work based on outage age.
"""

import argparse
import asyncio
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from .lean_migration import inspect
from .repository import MessageBusV2Repository
from .schema import canonical_json


class StartupCleanup:
    def __init__(self, settings, receipt, *, apply=False, reason):
        self.settings, self.apply, self.reason = settings, apply, reason
        self.receipt = Path(receipt)
        self.repo = MessageBusV2Repository(settings.message_bus_v2_sqlite_path, initialize=False)

    async def run(self, *, read_path=None):
        if self.apply:
            raise ValueError(
                "Bulk startup retirement removed; use lean_migration with actual writer handoff"
            )
        result = inspect(self.repo)
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(canonical_json(result) + "\n", encoding="utf-8")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--reason", default="inspection")
    parser.add_argument("--read-path")
    args = parser.parse_args()
    cleanup = StartupCleanup(DoxAgentSettings(), args.receipt, apply=args.apply, reason=args.reason)
    try:
        print(canonical_json(asyncio.run(cleanup.run(read_path=args.read_path))))
    finally:
        cleanup.repo.close()


if __name__ == "__main__":
    main()
