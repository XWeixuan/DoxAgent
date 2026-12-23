"""Frozen TbufferATR with an explicitly versioned, expiring loss evidence window."""

from dataclasses import dataclass, field
from math import exp, isfinite
from statistics import median

from .engine import StopState


@dataclass
class DynamicState(StopState):
    loss: list = field(default_factory=list)
    catastrophe: int = 0
    loss_started: float | None = None
    reason: str | None = None

    def durable(self):
        return dict(super().durable(), dynamic_reason=self.reason)

    @classmethod
    def restore(cls, value):
        state = super().restore(value)
        state.reason = value.get("dynamic_reason")
        return state


def observe(
    state, policy, *, utc, mono, pnl, notional, atr, valid, regular_minutes=0, generation=None
):
    if state.requested:
        return False
    gap = state.last_mono is not None and (
        mono - state.last_mono > 6.5 or abs((utc - state.last_utc) - (mono - state.last_mono)) > 2
    )
    if state.last_mono is not None and mono - state.last_mono < 4:
        return False
    v2 = policy.policy_id == "tbufferatr_v2"
    if gap or state.generation != generation:
        state.reset_window()
        state.catastrophe = 0
        if not v2:
            state.loss.clear()
    state.last_mono, state.last_utc, state.generation = mono, utc, generation
    if state.loss_started is None:
        state.loss_started = mono
    valid = bool(
        valid and pnl is not None and isfinite(pnl) and isfinite(notional) and notional > 0
    )
    if valid:
        state.recent.append((mono, pnl))
        state.recent = state.recent[-3:]
        if len(state.recent) == 3:
            state.mfe = max(state.mfe, median(x[1] for x in state.recent), 0)
    else:
        state.recent.clear()
    if (
        notional > 0
        and state.mfe >= 0.05 * notional
        and atr is not None
        and isfinite(atr)
        and atr >= 0
        and state.mfe - max(0.5 * state.mfe, 2.5 * atr) > 0
    ):
        budget = (0.05 + 0.05 * exp(-max(0, regular_minutes) / 15)) * notional
        candidate = max(0, state.mfe - max(0.5 * state.mfe, 2.5 * atr, budget))
        state.stop_net = max(state.stop_net if state.stop_net is not None else 0, candidate)
        if state.activated_at is None:
            state.activated_at = utc
    if valid or v2:
        state.loss.append((mono, bool(valid and pnl <= -0.08 * notional), valid))
    else:
        state.loss.clear()
    state.loss = [x for x in state.loss[-12:] if not v2 or x[0] > mono - 60]
    state.catastrophe = state.catastrophe + 1 if valid and pnl <= -0.25 * notional else 0
    loss_ready = mono - state.loss_started >= 55 if v2 else len(state.loss) == 12
    loss_hit = bool(
        valid and pnl <= -0.08 * notional and loss_ready and sum(x[1] for x in state.loss) >= 8
    )
    profit_hit = False
    if state.stop_net is not None:
        if state.active_since is None:
            state.active_since = mono
            state.confirmation.clear()
        else:
            state.confirmation.append((mono, valid, bool(valid and pnl <= state.stop_net)))
            state.confirmation = [x for x in state.confirmation[-6:] if x[0] > mono - 30]
            profit_hit = (
                mono - state.active_since >= 30
                and len(state.confirmation) == 6
                and all(x[1] for x in state.confirmation)
                and sum(x[2] for x in state.confirmation) >= 5
                and state.confirmation[-1][2]
            )
    reason = (
        "DYNAMIC_CATASTROPHE"
        if state.catastrophe >= 3
        else "DYNAMIC_LOSS"
        if loss_hit
        else "TRAILING_PROFIT"
        if profit_hit
        else None
    )
    if reason:
        state.reason, state.requested = reason, True
        return True
    return False
