"""One session parameter builder for previews and transmitted orders."""

from typing import Any


def apply_order_session(order: Any, session: str, contract: dict[str, Any]) -> Any:
    order.tif = 'DAY'
    early = contract.get('exchange') == 'EARLY'
    if early and session != 'EARLY':
        raise ValueError('ORDER_SESSION_MISMATCH')
    order.outsideRth = not early and session != 'RTH'
    if contract.get('include_early'):
        if not hasattr(order, 'includeEarly'):
            raise ValueError('IBKR_API_EARLY_UNSUPPORTED')
        order.includeEarly = True
    return order
