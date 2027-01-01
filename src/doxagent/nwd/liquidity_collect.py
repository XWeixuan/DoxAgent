"""Serial, history-only NWD collection. No changes to shared IBKR routing."""

import argparse
import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from doxagent.tools.providers.ibkr_tws import IbkrTwsConfig, IbkrTwsSession, _parse_ib_error


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def ended_day_warnings(app):
    """Wait for historicalDataEnd despite 2188 up-to-second permission notices.

    Only the isolated fixed-end, RTH daily collector installs this adapter.
    Real errors and timeouts still reject the response.
    """
    original = app.error
    warnings = []

    def error(request_id, *args):
        parsed = _parse_ib_error(request_id, args)
        if parsed.error_code == 2188 and request_id in app.historical_events:
            warnings.append(dict(code=2188, message=parsed.message))
            return
        original(request_id, *args)

    app.error = error
    return warnings


def collect(args):
    import fcntl

    from ibapi.client import EClient

    def deny(*a, **kw):
        raise RuntimeError("NWD_HISTORY_ONLY")

    for name in (
        "placeOrder",
        "cancelOrder",
        "reqGlobalCancel",
        "reqMktData",
        "reqTickByTickData",
        "reqMktDepth",
        "reqAccountUpdates",
    ):
        setattr(EClient, name, deny)
    root = Path(args.output)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "collect.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        universe = json.loads(Path(args.universe).read_text())
        spec = dict(
            universe=universe["version"],
            end=args.end,
            duration="40 D",
            bar_size="1 day",
            what_to_show="TRADES",
            use_rth=True,
            host=args.host,
            port=args.port,
        )
        manifest = root / "request.json"
        if manifest.exists() and json.loads(manifest.read_text()) != spec:
            raise ValueError("NWD_BATCH_IDENTITY_CHANGED")
        atomic(manifest, spec)
        if datetime.strptime(args.end, "%Y%m%d-%H:%M:%S").replace(tzinfo=UTC) > datetime.now(UTC):
            raise ValueError("FUTURE_HISTORY_END")
        started = time.monotonic()
        last = 0.0
        s = IbkrTwsSession(
            IbkrTwsConfig(
                host=args.host,
                port=args.port,
                client_id=args.client_id,
                timeout_seconds=20,
                market_data_type=1,
            )
        )
        stats = dict(
            started_at=datetime.now(UTC).isoformat(),
            requests=0,
            contracts=0,
            errors=0,
            completed=0,
            resumed=0,
            market_data_type_requests=0,
        )
        stats["collector_sha256"] = hashlib.sha256(
            Path(__file__).read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
        import signal

        interrupted = []
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: interrupted.append(True))
        try:
            connection = s.connect()
            app = s._require_app()
            warnings = ended_day_warnings(app)
            app.reqMarketDataType(1)
            stats["market_data_type_requests"] = 1
            # historical_bars calls this for every request. This isolated session
            # has a fixed type, so avoid repeat writes without changing the provider.
            app.reqMarketDataType = lambda value: None
            stats["server_version"] = connection["server_version"]
            previous = json.loads(Path(args.previous).read_text())["rows"] if args.previous else {}
            items = sorted(
                universe["securities"],
                key=lambda i: (
                    previous.get(i["symbol"], {}).get("status") != "BLOCK",
                    not (
                        previous.get(i["symbol"], {}).get("prev_close")
                        and float(previous[i["symbol"]]["prev_close"]) < 1
                    ),
                    i["symbol"],
                ),
            )
            for item in items:
                symbol = item["symbol"]
                path = (
                    root / "receipts" / (hashlib.sha256(symbol.encode()).hexdigest()[:24] + ".json")
                )
                prior = json.loads(path.read_text()) if path.exists() else None
                if prior and (not args.retry or not prior.get("error")):
                    stats["completed"] += 1
                    stats["resumed"] += 1
                    continue
                if (
                    prior
                    and args.retry
                    and any(code in prior.get("error", "") for code in ("[200]",))
                ):
                    stats["completed"] += 1
                    stats["resumed"] += 1
                    continue
                if interrupted:
                    stats["stop_reason"] = "INTERRUPTED"
                    break
                if time.monotonic() - started > args.hours * 3600:
                    stats["stop_reason"] = "TIME_BUDGET"
                    break
                # The Gateway's observed auto-restart is 23:45 Asia/Shanghai.
                from zoneinfo import ZoneInfo

                local = datetime.now(ZoneInfo("Asia/Shanghai"))
                if local.hour == 23 and 25 <= local.minute < 50:
                    stats["stop_reason"] = "GATEWAY_RESTART_WINDOW"
                    break
                ny = datetime.now(ZoneInfo("America/New_York"))
                if 8 <= ny.hour < 10:
                    stats["stop_reason"] = "IBKR_SERVER_RESET_WINDOW"
                    break
                time.sleep(max(0, last + args.interval - time.monotonic()))
                last = time.monotonic()
                row = dict(
                    symbol=symbol,
                    exchange=item["exchange"],
                    received_at=datetime.now(UTC).isoformat(),
                )
                before_contracts, before_requests = stats["contracts"], stats["requests"]
                warnings.clear()
                try:
                    candidates = [symbol]
                    if "." in symbol:
                        candidates.append(symbol.replace(".", " "))
                    matches = []
                    for alias in candidates:
                        stats["contracts"] += 1
                        try:
                            matches = s.resolve_stock(alias)
                            break
                        except Exception:
                            if alias == candidates[-1]:
                                raise
                    matches = [
                        c for c in matches if c.security_type == "STK" and c.currency == "USD"
                    ]
                    if len(matches) != 1:
                        raise ValueError("AMBIGUOUS_CONTRACT")
                    c = matches[0]
                    venue = (c.primary_exchange or "").upper()
                    allowed = {"NYSE": {"NYSE"}, "NASDAQ": {"NASDAQ", "ISLAND", "NASDAQ.NMS"}}
                    if venue not in allowed.get(item["exchange"], {item["exchange"]}):
                        # The catalog can predate a delisting/venue transfer.
                        # A unique USD stock contract is still usable evidence,
                        # as in the original study. Never add a venue hard gate.
                        row["exchange_changed"] = True
                    row["contract"] = c.as_dict()
                    stats["requests"] += 1
                    row["response"] = s.historical_bars(
                        c,
                        duration="40 D",
                        bar_size="1 day",
                        what_to_show="TRADES",
                        use_rth=True,
                        end_datetime=args.end,
                        format_date=2,
                    )
                except Exception as exc:
                    row["error"] = type(exc).__name__ + ": " + str(exc)[:500]
                    stats["errors"] += 1
                row["seconds"] = round(time.monotonic() - last, 4)
                if warnings:
                    row["warnings"] = list(warnings)
                row["contract_requests"] = stats["contracts"] - before_contracts
                row["history_requests"] = stats["requests"] - before_requests
                import resource

                stats["max_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                stats["cpu_seconds"] = round(time.process_time(), 3)
                if prior:
                    row["previous_error"] = prior.get("error")
                    row["attempts"] = prior.get("attempts", []) + [
                        {k: v for k, v in prior.items() if k not in ("response", "attempts")}
                    ]
                atomic(path, row)
                stats["completed"] += 1
                stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
                stats["last_symbol"] = symbol
                atomic(root / "progress.json", stats)
                if any(
                    x in row.get("error", "").lower()
                    for x in ("pacing", "not connected", "socket", "1100")
                ):
                    stats["stop_reason"] = "TRANSPORT_OR_PACING"
                    break
        finally:
            s.close()
            stats["finished_at"] = datetime.now(UTC).isoformat()
            stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
            atomic(root / "progress.json", stats)
            atomic(root / "segments" / (stats["started_at"].replace(":", "-") + ".json"), stats)
        print(json.dumps(stats), flush=True)


def parser():
    p = argparse.ArgumentParser()
    p.add_argument("--universe", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--host", default="host.docker.internal")
    p.add_argument("--port", type=int, default=7497)
    p.add_argument("--client-id", type=int, default=187650101)
    p.add_argument("--interval", type=float, default=2.5)
    p.add_argument("--hours", type=float, default=4.25)
    p.add_argument("--retry", action="store_true")
    p.add_argument("--previous")
    return p


if __name__ == "__main__":
    collect(parser().parse_args())
