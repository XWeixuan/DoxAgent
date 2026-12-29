"""Runtime delivery completes on durable acceptance, never on a synthetic fill."""

import logging
import time
from typing import Any

from doxagent.persistent_runtime_v2.trade_output import LocalTradeSink

from .repository import ExecutionRepository


class AdmissionBusy(Exception):
    """The local writer could not start. No business statement ran."""


class ExecutionIntake:
    def __init__(self, journal: Any) -> None:
        self.repository = ExecutionRepository(journal)
        self.local = LocalTradeSink(journal)

    async def deliver_local(self, journal, scanned):
        """Same-file SQL acceptance has no external UNKNOWN boundary."""
        from pathlib import Path
        import json
        from doxagent.control_io import settled
        from .recovery import storage_busy
        import asyncio
        from .configuration import banned_in
        if (Path(journal.path).resolve() != Path(self.repository.journal.path).resolve()
                or not scanned.get('execution_pin') or type(self) is not ExecutionIntake
                or {'submit', 'readiness', 'reconcile'} & self.__dict__.keys()
                or scanned.get('strategy_id') == 'NWD'
                or str(scanned.get('case_id', '')).startswith('nwd:')):
            return None
        start = time.monotonic()
        stamps = {}
        try:
            prepared = self.repository.prepare_admission(scanned)
            stamps["prepared"] = time.monotonic()
        except ValueError:
            return None  # Preserve generic durable rejection/retry reporting.
        entered = False

        def accept():
            nonlocal entered
            stamps["worker"] = time.monotonic()
            # One thread-local handle, never a shared transaction or a retained snapshot.
            with journal.transaction(
                timeout=0.30, operation="delivery.local", expand=False, hot=True
            ) as db:
                entered = True
                stamps["begin"] = time.monotonic()
                row = db.execute("SELECT payload FROM runtime_values WHERE namespace='trade_intents' AND key=?", (scanned['intent_id'],)).fetchone()
                if not row:
                    return False
                intent = json.loads(row[0])
                if intent['status'] not in {'READY', 'UNKNOWN'}:
                    return False
                if intent != scanned:
                    return None
                accepted = db.execute(
                    "SELECT e.payload,r.payload FROM (SELECT ? AS id) v "
                    "LEFT JOIN te_executions e ON e.id=v.id "
                    "LEFT JOIN runtime_values r ON r.namespace='trade_receipts' AND r.key=v.id",
                    (intent['intent_id'],),
                ).fetchone()
                existing = accepted[0]
                if not existing and accepted[1] and json.loads(accepted[1]).get('status') != 'NOT_FOUND':
                    return None  # Honor older output/external receipts through the existing reconcile protocol.
                if not existing and (intent['expires_at'] <= journal.clock().isoformat()
                        or banned_in(db, intent['ticker'], journal.clock(), trade_day=intent.get('market_trade_date'))):
                    return None  # The generic terminal path retains its established status.
                task = journal.claim_delivery('delivery:'+intent['intent_id'], intent['ticker'], intent['intent_id'], db=db)
                if task is None:
                    return False
                # No external observer can see an UNKNOWN interval inside this atomic unit.
                intent = dict(intent, submitted=True, status='UNKNOWN')
                receipt = self.repository.admit(intent, db=db, prepared=prepared, banned={}, accepted_row=accepted)
                journal.complete_delivery(task, intent, receipt, db=db)
            return True
        try:
            accepted = await settled(asyncio.to_thread(accept))
        except ValueError:
            return None
        except Exception as exc:
            if not entered and storage_busy(exc):
                raise AdmissionBusy from exc
            raise
        if accepted:
            from doxagent.execution_wake import notify
            stamps["returned"] = time.monotonic()
            notify(journal, 'executor')
            if scanned.get("execution_version") == 2:
                stamps["notified"] = time.monotonic()
                logging.getLogger(__name__).info(
                    "v2_delivery id=%s start=%.6f elapsed_ms=%s", scanned["intent_id"], start,
                    {k: round(1000 * (v - start), 3) for k, v in stamps.items()},
                )
        return accepted

    async def readiness(self) -> Any:
        return {"ready": True, "mode": "durable_execution_intake"}

    async def submit(self, intent: Any) -> Any:
        if intent.get('strategy_id') == 'NWD' or str(intent.get('case_id', '')).startswith('nwd:'):
            raise ValueError('NWD_INTENTS_ONLY')
        if not intent.get("execution_pin"):
            return await self.local.submit(intent)
        from doxagent.execution_wake import notify

        receipt = self.repository.admit(intent)
        notify(self.repository.journal, "executor")
        return receipt

    async def reconcile(self, intent_id: Any) -> Any:
        execution = self.repository.get("executions", intent_id)
        if execution:
            return self.repository.receipt(execution)
        return await self.local.reconcile(intent_id)
