"""Small time-bound producers; no model batches or source-completion barriers."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import cache

from doxagent.market_clock import MarketClock
from doxagent.semantic_clock import EASTERN


_round = ContextVar('runtime_market_round', default=None)


def market_clock(owner):
    current=_round.get()
    if current is not None and current[0] is owner:
        return current[2]
    return _fresh_market(owner)


def _fresh_market(owner):
    snapshot=getattr(owner.calendar,'snapshot',None)
    return MarketClock(snapshot() if snapshot else owner.calendar)


@contextmanager
def market_round(owner, at):
    # Caller-owned results live only for this scheduling round; next round reads
    # fresh overrides. ContextVar isolates ingress, recovery and callback threads.
    if getattr(owner,'calendar',None) is None:
        yield
        return
    at = at if at is not None else owner.journal.clock()
    try:
        market=_fresh_market(owner)
    except Exception:
        # Preserve per-ticker error handling and dispatch of already-owned work.
        yield
        return
    for name in ('window','trading_date','closed_cycle','maintenance_period'):
        setattr(market,name,cache(getattr(market,name)))
    token=_round.set((owner,at,market))
    try:yield
    finally:
        _round.reset(token)
        for name in ('window','trading_date','closed_cycle','maintenance_period'):
            getattr(market,name).cache_clear()
            delattr(market,name)


def round_time(owner):
    current=_round.get()
    return current[1] if current is not None and current[0] is owner else owner.journal.clock()


def reconcile(owner, ticker, at):
    market = market_clock(owner)
    state = owner.journal.get("schedule235", ticker)
    previous = datetime.fromisoformat(state["checked_at"]) if state else at
    # The initial period starts at its true boundary; no completed old cycles
    # or historical selection decisions are recreated during installation.
    start, end = market.maintenance_period(previous)
    for _ in range(64):
        if end > at:
            break
        owner._schedule(
            f"maintain235:{ticker}:{end.isoformat()}",
            ticker,
            "MAINTENANCE",
            dict(
                period235=True,
                period_start=start.isoformat(),
                cutoff=end.isoformat(),
                day=start.astimezone(EASTERN).date().isoformat(),
                scope="PERIOD",
            ),
            due_at=end,
        )
        start, end = market.maintenance_period(end)
    cycle = market.closed_cycle(at)
    saved_cycle = state.get("cycle") if state else None
    if cycle:
        saved_cycle = dict(
            id=cycle.identity,
            start=cycle.start.isoformat(),
            reopen=cycle.reopen.isoformat(),
            freeze=cycle.selection_at.isoformat(),
        )
        if owner.journal.get("closed_cycles", cycle.identity) != saved_cycle:
            owner.journal.set("closed_cycles", cycle.identity, saved_cycle)
        if not state or (state.get("cycle") or {}).get("id") != cycle.identity:
            with owner.journal.transaction() as db:
                db.execute(
                    "UPDATE runtime_values SET payload=json_set(payload,'$.status','EXPIRED_CYCLE') "
                    "WHERE namespace='candidates' AND json_extract(payload,'$.ticker')=? "
                    "AND json_extract(payload,'$.status')='PENDING' "
                    "AND COALESCE(json_extract(payload,'$.closed_cycle_id'),'')<>?",
                    (ticker, cycle.identity),
                )
    scheduled = state.get("selection_scheduled_for") if state else None
    if saved_cycle and scheduled != saved_cycle["id"]:
        freeze, reopen = map(datetime.fromisoformat, (saved_cycle["freeze"], saved_cycle["reopen"]))
        # An expired, absent selection is a closed missed window, never a new
        # chance to trade historical candidates after a restart.
        identity = f"selection235:{ticker}:{saved_cycle['id']}"
        if at < reopen:
            owner._schedule(
                identity,
                ticker,
                "SELECTION",
                dict(
                    closed235=True,
                    closed_cycle_id=saved_cycle["id"],
                    freeze_at=freeze.isoformat(),
                    release_at=reopen.isoformat(),
                    day=market.trading_date(reopen).isoformat(),
                ),
                due_at=freeze,
            )
        scheduled = saved_cycle["id"]
    updated = dict(
        selection_scheduled_for=scheduled,
        checked_at=min(at, start).isoformat(),
        cycle=saved_cycle,
        mode="CLOSED" if cycle else "REALTIME",
        release_until=cycle.release_at(at).isoformat()
        if cycle and at < cycle.continuous_at
        else None,
    )
    if updated != state:
        owner.journal.set("schedule235", ticker, updated)


def filter_stream(owner, ticker, items, at, *, head=None):
    if not owner.uses_235(ticker):
        return items
    cycle = market_clock(owner).closed_cycle(at)
    if not cycle or at >= cycle.continuous_at:
        return items
    cutoff = cycle.release_at(at)
    frozen_head = None
    if head is not None:
        frozen_head = release_head(owner.journal, ticker, cycle.identity, cutoff, head)
    selected = []
    for item in items:
        if item.item.published_at > cutoff or (
            frozen_head is not None and item.item.stream_offset > frozen_head
        ):
            break
        selected.append(item)
    return selected


def release_head(journal, ticker, cycle_id, cutoff, head):
    """One scalar highwater per release; original Bus cursor remains the ACK."""
    import json
    from .journal import encode

    value = dict(cycle_id=cycle_id, cutoff=cutoff.isoformat(), head=head)
    old = journal.get("release235", ticker)
    if old and old["cycle_id"] == cycle_id and old["cutoff"] >= value["cutoff"]:
        return old["head"]
    with journal.transaction() as db:
        row = db.execute(
            "SELECT payload FROM runtime_values WHERE namespace='release235' AND key=?", (ticker,)
        ).fetchone()
        old = json.loads(row[0]) if row else None
        if old and old["cycle_id"] == cycle_id and old["cutoff"] >= value["cutoff"]:
            return old["head"]
        db.execute(
            "INSERT INTO runtime_values VALUES('release235',?,?) "
            "ON CONFLICT(namespace,key) DO UPDATE SET payload=excluded.payload",
            (ticker, encode(value)),
        )
    return head
