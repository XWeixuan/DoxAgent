"""Frozen weekly NWD admission evidence, loaded away from the shared W3 loop."""

import hashlib
import json
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
RULE = "nwd-liquidity-ab-v1"
log = logging.getLogger(__name__)


def week(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    day = value.astimezone(NY).date()
    return day - timedelta(days=day.weekday())


def decimal(value):
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def features(bars, days, detail=False):
    """Missing bars are unknown. The source must use RTH, TRADES and shares."""
    indexed = {}
    for bar in bars:
        day = str(bar["date"]).replace("-", "")[:8]
        if day in indexed:
            raise ValueError("DUPLICATE_SESSION")
        indexed[day] = bar
    close = None
    dollars = []
    window = []
    for day in days:
        b = indexed.get(day.replace("-", ""))
        if b is None:
            window.append(None)
            continue
        wap, volume = decimal(b.get("wap")), decimal(b.get("volume"))
        if day == days[-1]:
            close = decimal(b.get("close"))
            close = close if close and close > 0 else None
        if wap is not None and wap > 0 and volume is not None and volume >= 0:
            dollars.append(wap * volume)
            window.append(str(wap * volume))
        else:
            window.append(None)
    low = sum(d < 100000 for d in dollars) if len(dollars) == 20 else None
    reasons = []
    if close is not None and close <= Decimal(".10"):
        reasons.append("A")
    if close is not None and close < 1 and low is not None and low >= 15:
        reasons.append("B")
    status = (
        "BLOCK"
        if reasons
        else ("PASS" if close is not None and (close >= 1 or low is not None) else "UNKNOWN")
    )
    result = dict(
        status=status,
        reasons=reasons,
        prev_close=str(close) if close else None,
        low_days=low,
        valid_days=len(dollars),
    )
    if detail:
        result["dollars20"] = window
    return result


def compact(row, full=True):
    keys = ("status", "reasons", "version", "asof", "source_status")
    if full:
        keys += ("prev_close", "low_days", "valid_days", "con_id", "source_version")
    return {k: row[k] for k in keys if k in row}


class LiquidityReader:
    def __init__(self, root, universe, interval=300, symbols=None):
        self.root = Path(root)
        self.universe = universe
        self.interval = interval
        self._symbols = frozenset(symbols) if symbols is not None else None
        self._tables = ()
        self._stop = threading.Event()
        self._thread = None
        self.health = {"status": "NOT_LOADED"}
        self._index = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="nwd-liquidity", daemon=True)
        self._thread.start()
        return self

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)

    def _run(self):
        while not self._stop.is_set():
            try:
                self.reload()
            except Exception as exc:
                health = {"status": "LOAD_ERROR", "error": str(exc)[:200]}
                if self.health != health:
                    log.warning("NWD liquidity snapshot deferred: %s", str(exc)[:200])
                self.health = health
            self._stop.wait(self.interval)

    def reload(self):
        raw_index = (self.root / "index.json").read_bytes()
        if self._index == raw_index:
            self.health = {"status": "READY", "versions": len(self._tables)}
            return
        index = json.loads(raw_index)
        if not 1 <= len(index["versions"]) <= 3:
            raise ValueError("SNAPSHOT_VERSION_COUNT")
        tables = []
        for entry in index["versions"]:
            name = entry["file"]
            if Path(name).name != name:
                raise ValueError("SNAPSHOT_PATH")
            raw = (self.root / "versions" / name).read_bytes()
            if len(raw) > 3 * 1024**2 or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                raise ValueError("SNAPSHOT_CHECKSUM")
            lines = raw.splitlines()
            d = json.loads(lines[0])
            if d["rule"] != RULE or d["universe"] != self.universe:
                raise ValueError("SNAPSHOT_IDENTITY")
            if len(d["days"]) != 20 or sorted(set(d["days"])) != d["days"]:
                raise ValueError("SNAPSHOT_SESSIONS")
            start = datetime.fromisoformat(d["effective_from"])
            end = datetime.fromisoformat(d["valid_until"])
            built = datetime.fromisoformat(d["built_at"])
            if start.tzinfo is None or end.tzinfo is None or built.tzinfo is None:
                raise ValueError("SNAPSHOT_TIMEZONE")
            if (
                end <= start
                or end.astimezone(NY).date() > start.astimezone(NY).date() + timedelta(days=14)
                or d["days"][-1] >= str(week(start))
            ):
                raise ValueError("SNAPSHOT_WINDOW")
            rows = {}
            for line in lines[1:]:
                symbol, encoded = line.split(b"\t", 1)
                symbol = symbol.decode("utf8")
                if symbol in rows:
                    raise ValueError("SNAPSHOT_DUPLICATE_SYMBOL")
                # Immutable bytes avoid thousands of GC-tracked dict/proxy pairs.
                # Only the selected tiny row is decoded during a decision.
                rows[symbol] = encoded
                # Bound GIL bursts during rare full loads. No sleeps on lookup.
                if len(rows) % 32 == 0:
                    time.sleep(0.001)
            if not rows:
                raise ValueError("SNAPSHOT_EMPTY")
            if self._symbols is not None and rows.keys() != self._symbols:
                raise ValueError("SNAPSHOT_COVERAGE")
            tables.append((start, end, built, d["version"], d["days"][-1], MappingProxyType(rows)))
        self._tables = tuple(sorted(tables, key=lambda t: t[0], reverse=True))
        self._index = raw_index
        self.health = {"status": "READY", "versions": len(tables)}

    def lookup(self, ticker, publication, now=None, universe=None, full=True):
        now = now or datetime.now(UTC)
        unknown = {"status": "UNKNOWN", "reasons": ["SNAPSHOT_UNAVAILABLE"]}
        if universe and universe != self.universe:
            return dict(unknown, reasons=["UNIVERSE_CHANGED"])
        target = week(publication)
        for start, end, built, version, asof, rows in self._tables:
            if built > now or now >= end or target < week(start):
                continue
            # An inherited previous-week file may protect for one extra week.
            if not start <= now or target >= week(end):
                continue
            encoded = rows.get(ticker)
            if encoded is None:
                return dict(unknown, reasons=["SYMBOL_UNKNOWN"])
            row = json.loads(encoded)
            if row.get("status") not in {"BLOCK", "PASS", "UNKNOWN"}:
                return dict(unknown, reasons=["SNAPSHOT_STATE"])
            if row.get("expires_at") and now >= datetime.fromisoformat(row["expires_at"]):
                return dict(unknown, reasons=["EVIDENCE_EXPIRED"])
            result = compact(row, full)
            result["version"] = version
            result.setdefault("asof", asof)
            if target != week(start):
                result["source_status"] = "STALE"
            return result
        if self._tables and all(t[1] <= now for t in self._tables):
            return dict(unknown, reasons=["SNAPSHOT_EXPIRED"])
        if self._tables and all(t[0] > now for t in self._tables):
            return dict(unknown, reasons=["NOT_EFFECTIVE_YET"])
        return unknown
