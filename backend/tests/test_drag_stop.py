"""A dragged stop must show where IB holds it, though IB sends no status for a price-only modify."""

from types import SimpleNamespace

from app.book import Quote, describe_plan, plan_modify
from app.hotkeys import Plan
from app.ib.client import IbBroker
from app.store import Store


class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self, *args):
        for handler in list(self.handlers):
            handler(*args)


class _EchoIB:
    """Records placeOrder. IB answers a price modify with an open-order echo only."""

    def __init__(self):
        for name in (
            "errorEvent",
            "disconnectedEvent",
            "orderStatusEvent",
            "execDetailsEvent",
            "newOrderEvent",
            "openOrderEvent",
            "positionEvent",
            "pnlEvent",
            "pnlSingleEvent",
            "commissionReportEvent",
            "accountValueEvent",
            "accountSummaryEvent",
        ):
            setattr(self, name, _Event())
        self.placed = []

    def placeOrder(self, contract, order):
        self.placed.append(order.auxPrice)
        return None


def _broker():
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _EchoIB()
    broker._bind()
    trade = SimpleNamespace(
        order=SimpleNamespace(orderId=150, action="SELL", orderType="STP", totalQuantity=50, auxPrice=70.67, lmtPrice=0.0, tif="GTC", orderRef="stop at low", parentId=0),
        contract=SimpleNamespace(symbol="AMDL", secType="STK"),
        orderStatus=SimpleNamespace(status="PreSubmitted", filled=0, remaining=50, avgFillPrice=0, whyHeld=""),
    )
    broker._take_trade(trade)
    broker.book.quotes["AMDL"] = Quote(71.5, 71.52, 71.51, 70.6, 72.4, 70.68, 1000)
    return broker, trade


def test_open_order_echo_moves_the_stop_on_the_desk():
    broker, trade = _broker()
    change = plan_modify(broker.book, "150", 71.08)
    broker._modify(change)
    assert broker.ib.placed == [71.08]
    broker.ib.openOrderEvent.fire(trade)
    [order] = broker.book.orders
    assert order.stop_price == 71.08


def test_a_price_move_is_described_as_a_move_not_a_cancel():
    broker, _ = _broker()
    lines = describe_plan(broker.book, Plan(modifies=[plan_modify(broker.book, "150", 71.08)]))["lines"]
    assert lines == ["Move 150 stop to 71.08"]
