"""Hold Freeze2. Scalar, causal decisions on completed UTC seconds. No I/O."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from math import exp, floor, isfinite
from statistics import median
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True, slots=True)
class Mark:
    r: float
    m: float
    w: float
    price: float


def basis(value):
    (leg,) = value["legs"]
    return (
        value["position_id"],
        value["policy_revision"],
        leg["con_id"],
        leg["quantity"],
        leg["entry_notional"],
        value.get("hold_entry_at"),
        tuple(value.get("hold_basis_ids", value["fill_ids"])),
    )


class Hold:
    def __init__(self, value):
        self.key = basis(value)
        self.n = float(self.key[4])
        self.qty = abs(self.key[3])
        self.sign = 1 if self.key[3] > 0 else -1
        self.price = self.n / self.qty
        self.b = min(0.12, max(0.08, 120 / self.n))
        self.minimum = max(0.005 * self.qty, 1.0)
        self.entry = None
        try:
            dt = datetime.fromisoformat(self.key[5])
            if dt.tzinfo is not None:
                self.entry = dt.timestamp()
                self.day = dt.astimezone(ET).date()
        except (ValueError, TypeError, OverflowError):
            pass
        self.frame = deque(maxlen=12)
        self.p = 0.0
        self.line = None
        self.activated = None
        self.paid = self.permit = False
        self.permit_at = self.permit_width = None
        self.degraded = self.entry is None
        self.last_five = self.last_second = None
        self.age = 0.0
        self.reset()
        state = value.get("hold")
        if state is None and value.get("hold_new") is True:
            return
        try:
            if (
                state["version"] != 1
                or state["key"] != list(self.key[:-1]) + [list(self.key[-1])]
                or state["degraded"] is not False
            ):
                raise ValueError
            peak, line, activated = state["peak"], state["line"], state["activated"]
            permit, paid = state["permit"], state["paid"]
            stamp, width = state["permit_at"], state["permit_width"]
            if not (
                type(permit) is type(paid) is bool
                and type(peak) in (int, float)
                and isfinite(peak)
                and peak >= 0
            ):
                raise ValueError
            if line is None:
                if activated is not None or permit:
                    raise ValueError
            elif not (
                isfinite(activated)
                and activated >= self.entry
                and isfinite(line)
                and 0 <= line <= peak
                and peak >= 0.05
            ):
                raise ValueError
            if permit and not (
                isfinite(stamp)
                and stamp >= activated
                and type(width) in (int, float)
                and 0 <= width <= 0.005
            ):
                raise ValueError
            self.p, self.line, self.activated = peak, line, activated
            self.permit, self.paid = permit, paid
            self.permit_at, self.permit_width = stamp, width
        except (KeyError, TypeError, ValueError, OverflowError):
            # No safe historical profit entitlement. Independent stops still run.
            self.degraded = True

    def durable(self):
        return dict(
            version=1,
            key=list(self.key[:-1]) + [list(self.key[-1])],
            peak=self.p,
            line=self.line,
            activated=self.activated,
            permit=self.permit,
            paid=self.paid,
            permit_at=self.permit_at,
            permit_width=self.permit_width,
            degraded=self.degraded,
        )

    def reset(self):
        self.healthy = False
        self.clear_damage()
        self.frame.clear()

    def clear_damage(self):
        self.start = None
        self.votes = 0
        self.lows = deque(maxlen=6)

    def mark(self, t, bid, ask):
        price = bid if self.sign > 0 else ask
        net = (
            self.sign * self.qty * (price - self.price)
            - min(self.minimum, 0.01 * self.n)
            - min(self.minimum, 0.01 * self.qty * price)
        )
        if self.sign < 0 and self.entry is not None:
            days = (datetime.fromtimestamp(t, ET).date() - self.day).days
            net -= max(0, days) * self.n * 0.02 / 360
        return Mark(
            net / self.n,
            self.sign * ((bid + ask) / (2 * self.price) - 1),
            2 * (ask - bid) / (ask + bid),
            price,
        )

    def until(self):
        if self.entry is None:
            return -1
        return min(self.entry + 120, (self.start if self.start is not None else self.entry) + 60)

    def second(self, t, mark):
        if (
            self.entry is None
            or t < floor(self.entry) + 2
            or t > self.until()
            or self.last_second is not None
            and t <= self.last_second
        ):
            return None
        self.last_second = t
        if mark is None:
            return None
        self.healthy |= mark.r > -0.04
        if not (mark.r <= -0.08 and (self.healthy or mark.r <= -self.b)):
            self.clear_damage()
            return None
        if self.start is None:
            if t > self.entry + 60:
                return None
            self.start = t
        self.votes += 1
        self.lows.append((t, mark.m))
        elapsed = t - self.start
        if self.votes >= 2:
            if (
                self.healthy
                and elapsed >= 5
                and mark.m <= min(m for u, m in self.lows if u >= t - 5)
            ):
                return "REVIEW_LOW"
            if elapsed >= 10:
                return "REVIEW_TIME"
        return None

    def five(self, t, mark, atr, age):
        if self.last_five is not None:
            if t <= self.last_five:
                return None
            # A late loop occupies missing grid positions, never fabricates tickets.
            missed = (t - self.last_five) // 5 - 1
            for _ in range(min(12, missed)):
                self.frame.append((None, False, False, False, self.line is not None))
        self.last_five = t
        f = self.frame
        real = mark is not None and mark.r <= -0.06 and mark.m <= -0.05
        thin = real and age > self.age and mark.w <= 0.005
        self.age = age
        prev = list(f)[-2:]
        if mark is not None and len(prev) == 2 and all(row[0] for row in prev):
            self.p = max(self.p, median([prev[0][0].r, prev[1][0].r, mark.r]))
        peak = self.p * self.n
        if (
            not self.degraded
            and atr is not None
            and isfinite(atr)
            and atr >= 0
            and peak >= 0.05 * self.n
            and peak > max(0.5 * peak, 2.5 * atr)
        ):
            if self.line is None:
                self.activated = t
            self.line = max(
                self.line or 0.0,
                peak - max(0.5 * peak, 2.5 * atr, (0.05 + 0.05 * exp(-max(0, age) / 15)) * self.n),
            )
        hit = mark is not None and self.line is not None and mark.r * self.n <= self.line
        f.append((mark, real, thin, hit, self.line is not None))
        if mark is None:
            return None
        rows = list(f)
        r = mark.r
        self.paid |= r > 0 and any(a and a.r > 0 for a, *_ in prev)
        if len(rows) >= 3 and all(a and a.r * self.n <= -0.25 * self.n for a, *_ in rows[-3:]):
            return "CATASTROPHE"
        if (
            len(rows) == 12
            and r <= -self.b
            and sum(1 for a, *_ in rows if a and a.r <= -self.b) >= 8
        ):
            return "ORDINARY"
        if self.degraded:
            return None
        if self.p < -r:
            if thin and any(row[2] for row in prev):
                return "REGULAR"
            if (
                real
                and self.paid
                and any(row[1] for row in prev)
                and (len(rows) < 12 or any(row[0] is None for row in rows))
            ):
                return "INTERRUPTED"
        if (
            hit
            and len(rows) >= 7
            and rows[-7][4]
            and all(row[0] for row in rows[-6:])
            and sum(row[3] for row in rows[-6:]) >= 5
        ):
            width = median(row[0].w for row in rows[-6:])
            if not self.permit and width <= 0.005:
                self.permit, self.permit_at, self.permit_width = True, t, width
            if not self.permit or r <= min(0.0, (self.p - 0.08) * 4 / 3):
                return "PROFIT"
        return None
