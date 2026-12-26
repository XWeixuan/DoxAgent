"""Offline official wire/callback regression; no socket is ever connected."""

import importlib.metadata as metadata
import json
from decimal import Decimal

from ibapi.contract import Contract
from ibapi.execution import Execution
from ibapi.order import Order
from ibapi.order_cancel import OrderCancel
from ibapi.order_state import OrderState
from ibapi.protobuf.PlaceOrderRequest_pb2 import PlaceOrderRequest

from doxagent.tools.providers.ibkr_tws import _create_official_app
from doxagent.trade_execution.ibkr_session import IbkrSession
from doxagent.trade_execution.order_session import apply_order_session
from doxagent.trade_execution.schema import ExecutionProfile


def main():
    assert metadata.version("ibapi") == "1053.1"
    assert metadata.version("protobuf") == "7.36.2"
    events, wire = [], []
    profile = ExecutionProfile(
        profile_id="offline",
        environment="PAPER",
        host="127.0.0.1",
        port=7496,
        client_id=9109,
        expected_account_id="DU_OFFLINE",
        short_enabled=True,
    )
    session = IbkrSession(profile, event_sink=lambda kind, data: events.append((kind, data)))
    app = session._make_app()
    session.app = app  # Exercise only current-generation callbacks.
    app.serverVersion_ = 228
    app.isConnected = lambda: True
    app.sendMsgProtoBuf = lambda msg_id, payload: wire.append((msg_id, payload))
    app.sendMsg = lambda msg_id, payload: wire.append((msg_id, payload))
    contract = Contract()
    contract.conId, contract.symbol, contract.secType, contract.currency = 191, "MU", "STK", "USD"
    for venue, session_name, include_early in [
        ("EARLY", "EARLY", False),
        ("SMART", "EXTENDED", True),
    ]:
        contract.exchange = venue
        for preview in (False, True):
            order = Order()
            order.account, order.orderRef = "DU_OFFLINE", "DA-OFFLINE"
            order.action, order.orderType, order.totalQuantity, order.lmtPrice = (
                "BUY",
                "LMT",
                Decimal("2"),
                100,
            )
            order.whatIf = preview
            apply_order_session(
                order, session_name, {"exchange": venue, "include_early": include_early}
            )
            before = len(wire)
            app.placeOrder(42, contract, order)
            assert len(wire) == before + 1, session.errors
            decoded = PlaceOrderRequest.FromString(wire[-1][1])
            assert decoded.contract.exchange == venue and decoded.order.tif == "DAY"
            assert decoded.order.whatIf == preview
            assert decoded.order.includeEarly == include_early
            if venue == "EARLY":
                assert not decoded.order.outsideRth
    state = OrderState()
    state.status = "Submitted"
    order.whatIf, order.clientId, order.permId = False, 9109, 111
    app.openOrder(42, contract, order, state)
    assert session.orders[42]["exchange"] == "SMART"
    assert session.orders[42]["include_early"] is True
    app.completedOrder(contract, order, state)
    fill = Execution()
    fill.acctNumber, fill.execId, fill.clientId, fill.orderId, fill.orderRef = (
        "DU_OFFLINE",
        "offline.01",
        9109,
        42,
        "DA-OFFLINE",
    )
    fill.shares, fill.cumQty, fill.price, fill.side = Decimal("1"), Decimal("1"), 100, "BOT"
    fill.time = "20261207 10:00:00 US/Eastern"
    app.execDetails(-1, contract, fill)
    assert events[-1][0] == "fill" and events[-1][1]["quantity"] == "1"
    # Exercise the production submit adapter (including the last pre-SDK
    # fence), with both serializers already replaced by local byte collectors.
    session.healthy = True
    session.accounts = ["DU_OFFLINE"]
    session.write_guard = lambda: None
    attempt = dict(
        account="DU_OFFLINE",
        client_id=9109,
        order_ref="DA-OFFLINE-43",
        order_id=43,
        side="SELL",
        order_type="LMT",
        session="EXTENDED",
        quantity=413,
        contract=dict(con_id=191, symbol="MU", currency="USD", exchange="SMART"),
    )
    before = len(wire)
    assert session.submit(dict(attempt, limit_price="1.52", fence=lambda: False)) is False
    assert len(wire) == before
    for price in ("1.52", "1.37", "1.53"):
        session.submit(dict(attempt, limit_price=price, fence=lambda: True))
        decoded = PlaceOrderRequest.FromString(wire[-1][1])
        assert decoded.orderId == 43 and decoded.order.orderRef == attempt["order_ref"]
        assert decoded.order.transmit and not decoded.order.whatIf
        # 1053 copies an empty AttachedOrders message even for single legs.
        assert not decoded.attachedOrders.ListFields()
        assert decoded.order.outsideRth and decoded.order.action == "SELL"
        assert Decimal(decoded.order.totalQuantity) == 413
        assert decoded.order.lmtPrice == float(price)
    session.cancel(attempt)
    assert len(wire) == before + 4
    app.cancelOrder(42, OrderCancel())
    app.error(42, 0, 200, "offline callback shape")
    assert session.errors[-1]["code"] == 200
    data = _create_official_app()
    data.serverVersion_ = 228
    data.isConnected = lambda: True
    data.sendMsgProtoBuf = app.sendMsgProtoBuf
    data.sendMsg = app.sendMsg
    before = len(wire)
    data.reqHistoricalData(
        1, contract, "20261207 15:00:00 UTC", "1 D", "1 min", "TRADES", 0, 2, False, []
    )
    data.reqHistoricalNews(2, 191, "BRFG", "", "", 10, [])
    data.reqNewsProviders()
    assert len(wire) == before + 3
    assert app.conn is None and data.conn is None
    print(
        json.dumps(
            dict(
                ibapi=metadata.version("ibapi"),
                protobuf=metadata.version("protobuf"),
                offline=True,
                wire_messages=len(wire),
                callbacks=[kind for kind, _ in events],
                verified=[
                    "EARLY",
                    "SMART+includeEarly",
                    "WhatIf",
                    "fence and same-ID repricing with unchanged total",
                    "cancel",
                    "open/completed orders",
                    "Decimal partial fill",
                    "historical data",
                    "historical news",
                    "news providers",
                ],
            )
        )
    )


if __name__ == "__main__":
    main()
