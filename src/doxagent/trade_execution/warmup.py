"""One optional preparation lane. No order, exit or reconciliation awaits it."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import UTC

from .capital import get
from .strategy import decimal, valid_quote_side
from .target_entry import grid

log = logging.getLogger("doxagent.trade_execution.ibkr_session")


def warm_terms(writer, contract):
    symbol, venue = contract["symbol"], contract["exchange"]
    hit = writer.cached_terms(symbol, venue)
    if hit:
        return hit[0]["con_id"] == contract["con_id"]
    own = writer.contract(symbol, venue)
    if own["con_id"] != contract["con_id"]:
        return False
    writer.market_rules(own)
    return True


def probe_price(reader, writer, now):
    hit = writer.cached_terms("TQQQ", "SMART")
    if not hit:
        return
    c, rules = hit
    if c["con_id"] != 72539702 or c["currency"] != "USD":
        return
    session = reader.executor.sessions.classify(now, c)
    if session not in {"EXTENDED", "RTH"}:
        return
    quote = reader.quote_snapshot(c) or {}
    if valid_quote_side(quote, "BUY", writer.profile.strategy.quote_max_age_seconds):
        return c, grid(decimal(quote["ask"]), True, rules), session


async def preview_once(executor, writer, args, idle):
    """Consume a normal sequence number; never grant funds or emit a trading intent."""
    from concurrent.futures import ThreadPoolExecutor

    from doxagent.control_io import settled

    c, price, session = args
    generation = writer.connection_generation
    lock = executor.issue.setdefault(id(writer), asyncio.Lock())
    if lock.locked() or not idle() or writer.previews or writer.preview_generation == generation:
        return
    profile = writer.profile
    account = profile.expected_account_id
    repo = executor.repository
    # A single short-lived worker per recovery. Never queue behind the shared
    # pool under issue, nor consume one of its slots waiting for the reply.
    with ThreadPoolExecutor(1, thread_name_prefix="margin-warm") as lane:
        async with lock:
            with repo.transaction(timeout=0) as db:
                if get(db, "execution_version", "LIVE/" + account, {}).get("version") != 2:
                    return
                number = repo._allocate_order_id_in(
                    db, account, profile.client_id, max(writer.next_id, writer.last_issued + 1)
                )
            if not idle() or writer.connection_generation != generation:
                return
            sent = lane.submit(
                writer.start_preview,
                c,
                number,
                full=True,
                side="BUY",
                quantity=1,
                price=price,
                session=session,
                warm_generation=generation,
            )
            req = await settled(asyncio.wrap_future(sent))
        await settled(asyncio.wrap_future(lane.submit(writer.await_preview, req)))
    log.info(
        "v2_warm preview=validated gen=%s id=%s elapsed_ms=%.1f callbacks=%d",
        generation,
        number,
        1000 * (req["ready_time"] - req["issue_time"]),
        len(req["rows"]),
    )


class Warmup:
    def __init__(self):
        self.key = self.probed = None
        self.todo = []
        self.task = None
        self.enabled = os.getenv("DOXAGENT_RECOVERY_WHATIF", "1") == "1"

    def schedule(self, executor, idle):
        if self.task and not self.task.done():
            return
        reader = executor.data_readers.get("shared")
        if not reader or not reader.healthy or not hasattr(reader, "warm_one"):
            return
        writer = next(
            (w for w in executor.brokers.values() if w.profile.environment == "LIVE" and w.healthy),
            None,
        )
        self.task = asyncio.create_task(self.run(executor, reader, writer, idle))

    async def run(self, executor, reader, writer, idle):
        try:
            await self.prepare(executor, reader, writer, idle)
        except Exception as exc:
            log.warning("v2_warm deferred=%s", type(exc).__name__)

    async def prepare(self, e, reader, writer, idle):
        symbols = e.warm_tickers
        if not symbols and not reader.resident:
            return
        now = e.journal.clock()
        venue = await asyncio.to_thread(e.sessions.market.venue, now)
        generation = (
            reader.connection_generation,
            writer.connection_generation if writer else None,
        )
        key = (generation, reader.session.loss_epoch, venue, now.astimezone(UTC).date(), symbols)
        if self.key != key:
            await asyncio.to_thread(reader.trim, symbols, venue)
            self.key = key
            self.todo = sorted(
                symbols,
                key=lambda s: (s != "TQQQ", s not in reader.resident, s != "SOXL", s),
                reverse=True,
            )
            self.started = time.monotonic()
            self.misses = 0

        def ready():
            return (
                idle()
                and reader.healthy
                and symbols == e.warm_tickers
                and reader.connection_generation == generation[0]
                and reader.session.loss_epoch == key[1]
                and (not writer or writer.healthy and writer.connection_generation == generation[1])
            )

        # A Reader-only restore or a Writer-only reconnect does not re-arm credit checks.
        can_probe = (
            self.enabled
            and writer
            and writer.resident_account
            and "TQQQ" in symbols
            and venue == "SMART"
            and writer.profile.account_type == "MARGIN"
            and (self.probed is None or all(a != b for a, b in zip(self.probed, generation)))
        )
        if can_probe and writer.preview_generation == generation[1]:
            self.probed = generation
            can_probe = False

        while ready() and symbols:
            if can_probe and "TQQQ" in reader.resident:
                can_probe = False
                account = writer.profile.expected_account_id
                base = e.entry_bases.get(id(writer))
                if (
                    base
                    and base[0].get("complete")
                    and base[0].get("history_complete")
                    and base[0]["connection_generation"] == generation[1]
                    and not e.recovery.state(account)
                    and writer.resident_snapshot()
                ):
                    args = await asyncio.to_thread(probe_price, reader, writer, e.journal.clock())
                    if args and ready():
                        self.probed = generation
                        try:
                            await preview_once(e, writer, args, ready)
                        except Exception as exc:
                            log.warning("v2_warm preview=skipped reason=%s", type(exc).__name__)

            batch = bool(self.todo)
            if batch:
                symbol = self.todo.pop()
            elif venue != "CLOSED":
                symbol = reader.rotate(symbols)
            else:
                return
            try:
                c = await asyncio.to_thread(reader.warm_one, symbol, venue, e.journal.clock())
                if c and writer and ready():
                    if not await asyncio.to_thread(warm_terms, writer, c):
                        self.misses += 1
                elif batch and c and writer:
                    self.todo.append(symbol)
                    return
            except (RuntimeError, ValueError, OSError):
                self.misses += 1  # normal rotation retries a miss
            if not batch:
                return
            if not self.todo:
                log.info(
                    "v2_warm prepared venue=%s symbols=%s misses=%s elapsed_ms=%.1f",
                    venue,
                    len(symbols),
                    self.misses,
                    1000 * (time.monotonic() - self.started),
                )
                return
