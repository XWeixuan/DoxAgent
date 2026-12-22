"""Runtime delivery completes on durable acceptance, never on a synthetic fill."""

from typing import Any

from doxagent.persistent_runtime_v2.trade_output import LocalTradeSink

from .repository import ExecutionRepository


class ExecutionIntake:
    def __init__(self, journal: Any) -> None:
        self.repository = ExecutionRepository(journal)
        self.local = LocalTradeSink(journal)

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
