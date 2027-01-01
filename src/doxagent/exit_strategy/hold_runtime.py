"""One loop owner for the Hold clocks. Only five-second batches and decisions write."""

import asyncio
import logging
import time
from datetime import UTC, datetime

from .hold import Hold, basis
from .market import PriceWindow, quote_quality
from .schema import DynamicExitPolicy

log = logging.getLogger(__name__)
POLICY = DynamicExitPolicy(policy_id="hold_freeze2")


def restore_window(payload):
    window = PriceWindow(payload)
    # Exercise decoding before attaching a damaged ATR cache to a live position.
    from math import isfinite

    for stamp, (price,) in window.frames:
        if not (isfinite(stamp) and isfinite(price) and price > 0):
            raise ValueError
    for stamp, h, lo, c in window.seeds:
        if not (isfinite(stamp) and 0 < lo <= c <= h and isfinite(h)):
            raise ValueError
    return window


class Position:
    def __init__(self, value, now):
        self.value = value
        self.h = Hold(value)
        (self.leg,) = value["legs"]
        self.ident = value["position_id"]
        self.owner = self.ident + ":" + self.leg["lot_id"]
        self.since = datetime.fromisoformat(value["sample_from"]).timestamp()
        self.cut = datetime.fromisoformat(self.leg["scheduled_exit"]).timestamp()
        self.seen = now
        if value.get("hold_new") and self.h.entry is not None:
            # Initial unknown observations occupy slots, never votes.
            self.h.last_five = int(self.h.entry) // 5 * 5
        visibility = value.get("hold_visibility")
        if not isinstance(visibility, dict):
            visibility = {}
        self.registration = visibility.get("registered", now)
        self.first, self.visible = visibility.get("first"), visibility.get("valid")
        self.epoch = self.context = None
        self.session = self.minute = None
        self.pending = None
        self.last_publish = self.last_t = 0
        self.health = None
        self.valid = value.get("valid_observations")
        self.invalid = value.get("invalid_observations")
        self.valid = self.valid if type(self.valid) is int else 0
        self.invalid = self.invalid if type(self.invalid) is int else 0
        self.unavailable = value.get("unavailable_since")
        self.missed = 0
        self.atr = self.pnl = None
        self.health_counts = {}
        if self.h.entry is not None and self.h.entry > self.since:
            self.h.entry = None
            self.h.degraded = True

    def disconnect(self):
        if self.context:
            source, contract = self.context
            source.track_close(contract, False)
        self.context = self.epoch = self.minute = None
        self.h.reset()

    def attach(self, broker, contract, runner):
        source = getattr(broker, "session", broker)
        if self.context and self.context == (source, contract):
            return
        self.disconnect()
        if hasattr(source, "track_close"):
            source.track_close(contract, True)
            self.context = source, contract
            now = runner.executor.journal.clock()
            self.session = runner.executor.sessions.classify(now, contract)
            self.minute = int(now.timestamp()) // 60

    def read(self, runner, t, now):
        if not self.context:
            return "QUOTE_GAP", None, None
        source, contract = self.context
        # Venue and IB trading-hours boundaries are minute-aligned.
        if self.minute != t // 60:
            if t % 5:
                # Even when :00 was missed, never consult the calendar DB on a second tick.
                return "SESSION_PENDING", None, None
            self.session = runner.executor.sessions.classify(now, contract)
            self.minute = t // 60
        token, q = source.completed_quote(contract, t)
        if token is not None:
            epoch = (self.session, token)
            if self.epoch is not None and self.epoch != epoch:
                self.h.reset()
            self.epoch = epoch
        if self.session == "CLOSED" or not q:
            return "CLOSED_SESSION" if self.session == "CLOSED" else "QUOTE_GAP", None, None
        q = runner.executor.external_book(contract["con_id"], q, observe_only=True)
        health = quote_quality(q, time.monotonic(), POLICY)
        if health != "OK":
            return health, None, None
        for k in ("bid", "ask"):
            if not (
                self.since <= q.get(k + "_received_at", 0) < t
                and q[k + "_received_mono"] >= q.get("subscribed_mono", 0)
            ):
                return "PRE_ENTRY_SAMPLE", None, None
        return "OK", self.h.mark(t, float(q["bid"]), float(q["ask"])), q

    def advance(self, runner, t):
        if self.pending or t <= self.last_t or t <= self.seen:
            return None
        h = self.h
        five = t % 5 == 0
        early = t <= h.until() and t >= int(h.entry or 0) + 2
        if not (five or early or t >= self.cut):
            return None
        self.last_t = t
        now = datetime.fromtimestamp(t, UTC)
        if self.first is None:
            self.first = t
        window = runner.windows[self.ident]
        reason = branch = None
        mark = q = None
        if t >= self.cut:
            reason = branch = "SESSION_CUTOFF"
            health = "CUTOFF"
        else:
            try:
                health, mark, q = self.read(runner, t, now)
            except Exception:
                health = "READ_FAILED"
                if health not in self.health_counts:
                    log.exception("HOLD_READ_FAILED %s", self.ident)
            if mark and self.visible is None:
                self.visible = t
            self.health_counts[health] = self.health_counts.get(health, 0) + 1
            if five:
                self.valid += int(mark is not None)
                self.invalid += int(mark is None)
                self.pnl = mark.r * h.n if mark else None
                age = h.age
                try:
                    if mark:
                        window.add(t, [mark.price])
                    self.atr = window.atr([self.leg["quantity"]], t, POLICY)
                    if h.entry is not None:
                        age = runner.regular_minutes(datetime.fromtimestamp(h.entry, UTC), now)
                except Exception:
                    self.atr = None
                    health = "ATR_UNAVAILABLE"
                    log.exception("HOLD_ATR_UNAVAILABLE %s", self.ident)
                branch = h.five(t, mark, self.atr, age)
            if early and not branch:
                branch = h.second(t, mark)
            if branch:
                reason = {"CATASTROPHE": "DYNAMIC_CATASTROPHE", "PROFIT": "TRAILING_PROFIT"}.get(
                    branch, "DYNAMIC_LOSS"
                )
        if not (five or reason):
            return None
        if h.degraded:
            health = "STATE_GAP"
        elif health == "OK" and self.atr is None:
            health = "WARMING_ATR"
        publish = bool(reason or health != self.health or t - self.last_publish >= 30)
        if publish:
            self.last_publish = t
        self.health = health
        self.unavailable = (
            (self.unavailable or now.isoformat()) if health not in {"OK", "WARMING_ATR"} else None
        )
        fields = dict(
            hold=h.durable(),
            phase="ARMED" if h.line is not None else "TRACKING",
            activated_at=h.activated,
            mfe=h.p * h.n,
            stop_net=h.line,
            atr=self.atr,
            pnl=mark.r * h.n if mark else None,
            data_health=health,
            protection_state=health,
            unavailable_since=self.unavailable,
            price_window=window.durable(),
            valid_observations=self.valid,
            invalid_observations=self.invalid,
            publish=publish,
            updated_at=now.isoformat(),
            hold_visibility=dict(
                registered=self.registration,
                first=self.first,
                valid=self.visible,
                quality=dict(self.health_counts),
                skipped=self.missed,
            ),
        )
        proof = None
        if reason:
            proof = dict(
                branch=branch,
                decision_at=t,
                policy_revision=self.value["policy_revision"],
                entry=h.entry,
                damage=h.start,
                votes=h.votes,
                lows=list(h.lows),
                healthy=h.healthy,
                budget=h.b,
                age=h.age,
                quote=q,
                mark=[mark.r, mark.m, mark.w] if mark else None,
                grid=[[a.r, a.m, a.w, *bits] if a else None for a, *bits in h.frame],
            )
        update = self.ident, h.key, fields, reason, proof
        if reason:
            self.pending = update
        return update


class HoldMonitor:
    def __init__(self, runner):
        self.runner = runner
        self.active = {}
        self.timer = self.writer = None
        self.queue = {}
        self.closed = False
        self.claimed = set()
        self.rechecks = {}
        self.retry_after = {}

    async def recheck(self, value):
        from doxagent.trade_execution.recovery import SnapshotChanged, storage_busy
        ident, r = value["position_id"], self.runner
        try:
            e = r.executor
            broker = e.broker(value["profile_revision"])
            account = value["account"]
            if e.recovery.state(account) or account in e.callback_faults:
                return
            snapshot = await e._sync(broker, account, force=True)
            job = e.repository.require("jobs", ident + ":exit")
            e._position_check(job, {"con_id": value["legs"][0]["con_id"]}, snapshot)
            if updated := await r.io(r.repository.resume_hold, value):
                self.retry_after.pop(ident, None)
                if not self.closed:
                    self.sync(updated)
        except Exception as exc:
            if not storage_busy(exc) and not isinstance(exc, SnapshotChanged):
                self.retry_after[ident] = time.monotonic() + 30
                log.warning("HOLD_RECHECK_PENDING %s %s", ident, exc)
        finally:
            self.rechecks.pop(ident, None)

    def remove(self, ident):
        pos = self.active.pop(ident, None)
        if pos:
            pos.disconnect()
        if not self.active and self.timer:
            self.timer.cancel()
            self.timer = None

    def sync(self, value):
        r = self.runner
        ident = value["position_id"]
        old = self.active.get(ident)
        if old and value["state_version"] < old.value["state_version"]:
            return
        if (value.get("hold_recheck") and not self.closed and not value.get("paused")
                and not value.get("exit_requested_at") and ident not in self.claimed
                and ident not in self.rechecks and time.monotonic() >= self.retry_after.get(ident, 0)):
            self.rechecks[ident] = asyncio.create_task(self.recheck(value))
        elif not value.get("hold_recheck"):
            self.retry_after.pop(ident, None)
        if (
            self.closed
            or ident in self.claimed
            or value.get("paused")
            or value.get("basis_invalid")
            or not value.get("sample_from")
            or value.get("exit_requested_at")
            or value["phase"] in {"CLOSED", "EXIT_REQUESTED"}
            or value.get("pending_reason")
            or len(value["legs"]) != 1
            or value["legs"][0]["lot_id"] != ident
            or not value["legs"][0]["quantity"]
        ):
            self.remove(ident)
            return
        now = r.executor.journal.clock()
        if not old or old.h.key != basis(value):
            self.remove(ident)
            pos = Position(value, now.timestamp())
            try:
                window = restore_window(value.get("price_window"))
            except (TypeError, ValueError, AttributeError, OverflowError):
                window = PriceWindow()
                r.seeded.discard(ident)
                log.warning("HOLD_WINDOW_COLD %s", ident)
            r.windows[ident] = window
            self.active[ident] = pos
            if pos.h.degraded:
                log.error("HOLD_STATE_GAP %s independent loss protection retained", ident)
            self.schedule()
        else:
            pos = old
            pos.value = value
            pos.cut = datetime.fromisoformat(value["legs"][0]["scheduled_exit"]).timestamp()
        ctx, _ = r.ensure(value, pos.leg, r.executor.sessions.venue(now), time.monotonic())
        if ctx:
            pos.attach(*ctx, r)

    def schedule(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.closed:
            return
        now = self.runner.executor.journal.clock().timestamp()
        ready = [p for p in self.active.values() if not p.pending]
        if ready:
            next_t = (int(now) // 5 + 1) * 5
            if any(int(now) + 1 <= p.h.until() for p in ready):
                next_t = int(now) + 1
            self.timer = asyncio.get_running_loop().call_later(
                max(0.001, next_t - now), self.fire, next_t
            )

    def fire(self, expected):
        self.timer = None
        now = int(self.runner.executor.journal.clock().timestamp())
        for ident, pos in list(self.active.items()):
            try:
                if now > expected:
                    pos.missed += now - expected
                update = pos.advance(self.runner, now)
                if update:
                    self.queue[ident] = update
            except Exception:
                log.exception("HOLD_CLOCK_FAILED %s", ident)
        if self.queue and not self.writer:
            self.writer = asyncio.create_task(self.flush())
        self.schedule()

    async def flush(self):
        from doxagent.trade_execution.recovery import storage_busy

        retry = 0.025
        try:
            while self.queue:
                batch, self.queue = self.queue, {}
                try:
                    outcome = await self.runner.io(
                        self.runner.repository.save_hold, list(batch.values())
                    )
                except Exception as exc:
                    if not storage_busy(exc):
                        log.exception("HOLD_SAVE_FAILED")
                    for k, item in batch.items():
                        self.queue.setdefault(k, item)
                    if self.closed:
                        log.error("HOLD_UNCOMMITTED %s", list(self.queue))
                        return
                    await asyncio.sleep(retry)
                    retry = min(0.2, retry * 2)
                    continue
                if "LOCKED" in outcome.values():
                    wake = getattr(self.runner.executor, "wake_jobs", None)
                    if wake:
                        wake()
                for k, status in outcome.items():
                    pos = self.active.get(k)
                    if status in {"LOCKED", "FAILED_EXIT_REQUIRES_REVIEW"}:
                        self.claimed.add(k)
                    if pos and pos.h.key == batch[k][1] and status != "SAVED":
                        self.remove(k)
        finally:
            self.writer = None

    async def close(self):
        self.closed = True
        if self.rechecks:
            await asyncio.gather(*tuple(self.rechecks.values()), return_exceptions=True)
        for k in list(self.active):
            self.remove(k)
        if self.writer:
            await self.writer
