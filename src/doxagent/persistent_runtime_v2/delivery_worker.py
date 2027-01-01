"""Independent durable intent delivery, including when every ticker is stopped.

This process admits frozen intents to the existing executor; it owns no broker socket.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

from doxagent.trade_execution.intake import AdmissionBusy, ExecutionIntake
from doxagent.trade_execution.recovery import DELAYS, storage_busy, transient

from .journal import RuntimeJournal, encode
from .trade_output import TradeOutputService


async def run(journal: RuntimeJournal, *, once: bool = False) -> None:
    logging.getLogger("doxagent.trade_execution.intake").setLevel(logging.INFO)
    logging.basicConfig()
    service, intake = TradeOutputService(journal), ExecutionIntake(journal)
    from doxagent.execution_wake import Wake

    wake = Wake()
    if not once:
        await wake.bind(journal, "delivery")
    try:
        await _loop(journal, service, intake, wake, once)
    finally:
        wake.close()


def _warm_session(sessions, now):
    # Existing calendar cache and override rules, no pinned signals or broker IO.
    try:
        sessions.signal_cycle(now)
        sessions.market_venue(now)
        return True
    except Exception:
        logging.getLogger(__name__).exception("delivery calendar warmup deferred")
        return False


async def _loop(journal, service, intake, wake, once):
    from doxagent.trade_execution.sessions import ET

    warming_day = warmup = None
    attempts = 0
    next_heartbeat = 0.0
    scan_after_timeout = False
    failures = 0
    busy = False
    while True:
        try:
            timed_out, scan_after_timeout = scan_after_timeout, False
            count = await service.deliver(intake, limit=20)
            if timed_out and count:
                logging.getLogger(__name__).warning("delivery_timeout_scan count=%s", count)
        except AdmissionBusy:
            if once:
                raise
            await wake.wait(1 if busy else 0.2)
            busy = True
            continue
        except Exception as exc:
            if not transient(exc) or once:
                raise
            failures += 1
            await asyncio.sleep(DELAYS[min(failures - 1, 4)])
            continue
        failures = 0
        busy = False
        if time.monotonic() >= next_heartbeat:
            if not once and not count:
                now = journal.clock()
                day = now.astimezone(ET).date()
                await wake.repair(journal, "delivery")
                if day != warming_day and (not warmup or warmup.done()):
                    warming_day, attempts, warmup = day, 0, None
                if attempts < 2 and (not warmup or warmup.done() and not warmup.result()):
                    attempts += 1
                    warmup = asyncio.create_task(asyncio.to_thread(
                        _warm_session, intake.repository.sessions, now
                    ))
            try:
                with journal.transaction(operation="delivery.heartbeat", timeout=0.05) as db:
                    db.execute(
                        "INSERT INTO runtime_values VALUES('v2_workers','delivery',?) "
                        "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload",
                        (encode({"heartbeat_at": journal.clock().isoformat()}),),
                    )
            except Exception as exc:
                if not storage_busy(exc):
                    raise
            next_heartbeat = time.monotonic() + 10
        if once:
            return
        if count != 20:
            scan_after_timeout = await wake.wait(1) is False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-db", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    from doxagent.trade_execution.worker import WriterLock

    if not Path(args.runtime_db).is_file():
        parser.error("runtime database must already exist and be migrated")
    with WriterLock(Path(args.runtime_db + ".v2-delivery")):
        asyncio.run(run(RuntimeJournal(args.runtime_db, initialize=False), once=args.once))


if __name__ == "__main__":
    main()
