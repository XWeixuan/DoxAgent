"""Opt-in LIVE read-only acceptance. Disconnects only its own data client.

Backend notifications are injected, never simulated by stopping a shared Gateway.
The private profile file is read, never printed. No production journal is opened.
"""

import argparse
import concurrent.futures
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from doxagent.trade_execution.market_data import ReadOnlyQuotes
from doxagent.trade_execution.schema import ExecutionProfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True, type=Path)
    args = parser.parse_args()
    profile = ExecutionProfile.model_validate(json.loads(args.profile.read_text()))
    assert profile.environment == "LIVE"
    os.environ["IBKR_DATA_SOURCES_JSON"] = json.dumps(
        [
            dict(
                name="live-data",
                host=profile.host,
                port=profile.port,
                capabilities=["reference", "realtime", "history"],
            )
        ]
    )
    executor = SimpleNamespace(
        journal=SimpleNamespace(values=lambda _: ["live"]),
        repository=SimpleNamespace(profile=lambda _: profile),
    )
    reader = ReadOnlyQuotes(executor, profile)
    session = reader.session
    make_app = session._make_app
    ids, subscriptions, forbidden = [], [], []
    rows = []
    contracts = []

    def deny(*args, **kwargs):
        forbidden.append(True)
        raise AssertionError("order/account writer request forbidden in read-only acceptance")

    def factory():
        app = make_app()
        connect, subscribe = app.connect, app.reqMktData

        def tracked_connect(host, port, identity):
            ids.append(identity)
            return connect(host, port, identity)

        def tracked_subscribe(*args, **kwargs):
            subscriptions.append(args[0])
            return subscribe(*args, **kwargs)

        app.connect, app.reqMktData = tracked_connect, tracked_subscribe
        for method in (
            "placeOrder",
            "cancelOrder",
            "reqGlobalCancel",
            "reqOpenOrders",
            "reqAllOpenOrders",
            "reqExecutions",
            "reqPositions",
            "reqAccountUpdates",
        ):
            setattr(app, method, deny)
        return app

    session._make_app = factory
    strategy = profile.strategy

    def observe(contract):
        return reader.watch_quote(contract, "acceptance", side="BUY", strategy=strategy, both=True)

    def ready(label):
        began = time.monotonic()
        deadline = began + 20
        pending = list(contracts)
        while pending and time.monotonic() < deadline:
            for contract in list(pending):
                value = observe(contract)
                if not value["_diagnostic"]:
                    pending.remove(contract)
            if pending:
                time.sleep(0.05)
        assert not pending, (label, [(c["symbol"], observe(c)["_diagnostic"]) for c in pending])
        rows.append(
            dict(
                check=label,
                passed=True,
                seconds=round(time.monotonic() - began, 3),
                generation=session.connection_generation,
            )
        )

    try:
        # No intent and no quote request: existing maintenance entry point connects.
        reader.maintain()
        assert reader.healthy
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            contracts = list(pool.map(reader.contract, ["HIMS", "TQQQ", "AAPL"]))
            list(pool.map(observe, contracts))
        ready("real_multi_contract_initial")
        count = len(subscriptions)
        samples = []
        for _ in range(1000):
            began = time.perf_counter()
            observe(contracts[0])
            samples.append((time.perf_counter() - began) * 1000)
        assert len(subscriptions) == count
        rows.append(
            dict(
                check="cached_observation_1000",
                passed=True,
                mean_ms=round(sum(samples) / len(samples), 4),
                p95_ms=round(sorted(samples)[949], 4),
                extra_subscriptions=0,
            )
        )
        old_app = session.app
        old_generation = reader.connection_generation
        count = len(subscriptions)
        old_app.error(-1, 0, 1100, "ACCEPTANCE_INJECTED_backend_down")
        reader.maintain()
        assert not reader.healthy and all(reader.quote_snapshot(c) is None for c in contracts)
        assert reader.connection_generation == old_generation and len(subscriptions) == count
        old_app.error(-1, 0, 1102, "ACCEPTANCE_INJECTED_data_maintained")
        reader.maintain()
        assert len(subscriptions) == count and session.app is old_app
        ready("injected_1100_1102_real_quote_resume")
        # Simulate server-side subscription loss by cancelling only our L1 requests.
        for value in list(session.quotes.values()):
            old_app.cancelMktData(value["request_id"])
        count = len(subscriptions)
        old_app.error(-1, 0, 1100, "ACCEPTANCE_INJECTED_backend_down")
        old_app.error(-1, 0, 1101, "ACCEPTANCE_INJECTED_data_lost")
        reader.maintain()
        assert session.app is old_app and len(subscriptions) == count + len(contracts)
        ready("injected_1101_real_resubscription")
        for index in range(3):
            began = time.monotonic()
            session.app.disconnect()  # Actual loss of this test's API socket only.
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda _: reader.maintain(), range(8)))
            assert len(ids) == index + 2 and len(ids) == len(set(ids))
            ready(f"real_socket_reconnect_{index + 1}")
            rows[-1]["total_seconds"] = round(time.monotonic() - began, 3)
        # Old callbacks cannot mutate current cache, account or health.
        before = [reader.quote_snapshot(c) for c in contracts]
        request = before[0]["request_id"]
        old_app.tickPrice(request, 1, 0.001, None)
        old_app.error(-1, 0, 1100, "ACCEPTANCE_INJECTED_late_old_callback")
        assert reader.healthy and reader.quote_snapshot(contracts[0]).get("bid") != 0.001
        reader.subscribe_quote(contracts[0], "second-owner")
        reader.release_quote(contracts[0], "second-owner")
        assert "acceptance" in session.quote_owners[(contracts[0]["con_id"], "SMART")]
        try:
            session._fuse()
        except RuntimeError as exc:
            assert str(exc) == "ORDER_WRITER_NOT_OWNED"
        else:
            raise AssertionError("read-only writer guard missing")
        assert not forbidden
        rows.append(dict(check="old_callback_owner_and_write_fence", passed=True))
    finally:
        reader.close()
    assert not session.thread and not session.quotes and not session.quote_owners
    assert not any(t.name == "doxagent-quotes" and t.is_alive() for t in threading.enumerate())
    print(
        json.dumps(
            dict(
                checks=rows,
                client_ids=ids,
                subscriptions=len(subscriptions),
                order_requests=len(forbidden),
                resources_released=True,
                backend_notifications="injected; real shared Gateway unchanged",
            )
        )
    )


if __name__ == "__main__":
    main()
