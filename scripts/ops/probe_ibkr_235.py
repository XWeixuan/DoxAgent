"""Read-only venue matrix using a separate metadata client, never an order writer."""

import argparse
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from doxagent.trade_execution.ibkr_session import IbkrSession
from doxagent.trade_execution.schema import ExecutionProfile

TICKERS = "ABSI ALM BE CEG CGEM COHR COIN GPCR INTC IONQ IVA KOD LAES MU NBIS ONDS PRAX QUBT RGNX RKLB SECZ SMMT SNOW UAMY USAR XENE".split()
HEDGES = "SOXL SOXS SQQQ TNA TQQQ TZA".split()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, default=Path("/data/runtime/runtime.sqlite3"))
    parser.add_argument("--environment", choices=["LIVE", "PAPER"], default="LIVE")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7497)
    parser.add_argument("--client-id", type=int, default=9109)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.client_id < 9000:
        raise ValueError("Use a separate metadata client, not an execution client")
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT payload FROM runtime_values WHERE namespace='execution_account_profiles' AND key=?",
            (args.environment,),
        ).fetchone()
        if not row:
            raise ValueError("No configured account profile")
        revision = json.loads(row[0])
        profile = ExecutionProfile.model_validate_json(
            db.execute("SELECT payload FROM te_profiles WHERE revision=?", (revision,)).fetchone()[
                0
            ]
        )
        states = [json.loads(row[0]) for row in db.execute("SELECT payload FROM v2_ticker_control")]
        tickers = sorted(
            state["ticker"]
            for state in states
            if not state.get("removed") and state.get("status") in {"RUNNING", "PAUSED"}
        )
        if not tickers:
            tickers = TICKERS
        hedges = set()
        for ticker, payload in db.execute(
            "SELECT key,payload FROM runtime_values WHERE namespace='execution_config_active'"
        ):
            if ticker not in tickers:
                continue
            config = json.loads(payload).get("configuration", {})
            hedges.update(
                config[field]
                for field in (
                    "inverse_single_stock_etf",
                    "margin_index_etf",
                    "cash_positive_index_etf",
                    "cash_inverse_index_etf",
                )
                if config.get(field)
            )
        hedges = sorted(hedges or HEDGES)
    profile = profile.model_copy(
        update=dict(
            host=args.host,
            port=args.port,
            client_id=args.client_id,
            strategy=profile.strategy.model_copy(update=dict(request_timeout_seconds=args.timeout)),
        )
    )

    def no_orders():
        raise PermissionError("Metadata probe cannot submit or cancel orders")

    session = IbkrSession(profile, write_guard=no_orders)
    report = dict(
        at=datetime.now(UTC).isoformat(),
        client_id=args.client_id,
        status="UNKNOWN",
        stock_tickers=tickers,
        hedge_etfs=hedges,
        server_version=None,
        tickers={
            ticker: {"SMART": "UNKNOWN", "EARLY": "UNKNOWN"}
            for ticker in sorted(set(tickers + hedges))
        },
    )
    try:
        session.connect()
        report.update(status="CONNECTED", server_version=session.app.serverVersion())
        for ticker, value in report["tickers"].items():
            for venue in ("SMART", "EARLY"):
                before = len(session.errors)
                try:
                    contract = session.contract(ticker, venue)
                    value[venue] = dict(status="SUPPORTED", **contract)
                except Exception as exc:
                    codes = [
                        e["code"]
                        for e in session.errors[before:]
                        if e["code"] not in {2104, 2106, 2158}
                    ]
                    value[venue] = dict(
                        status="UNSUPPORTED"
                        if venue == "EARLY"
                        and value["SMART"] != "UNKNOWN"
                        and isinstance(value["SMART"], dict)
                        and value["SMART"].get("status") == "SUPPORTED"
                        and 200 in codes
                        else "UNKNOWN",
                        error=type(exc).__name__,
                        codes=codes,
                    )
    except Exception as exc:
        report.update(status="CONNECTION_UNAVAILABLE", error=type(exc).__name__)
    finally:
        session.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            dict(status=report["status"], tickers=len(report["tickers"]), output=str(args.output))
        )
    )


if __name__ == "__main__":
    main()
