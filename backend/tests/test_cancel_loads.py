"""A chart load overtaken by a newer one for the same pane is cancelled, at IB too."""

import asyncio
from types import SimpleNamespace

from ib_async import IB, Stock

from app.ib import client as ib_client
from tests.test_chart_load import _broker
from tests.test_review_fixes import _Event


def _run(coro):
    return asyncio.run(coro)


class _Handle(list):
    def __init__(self):
        super().__init__()
        self.updateEvent = _Event()


def _wire(broker):
    """A fake IB whose history requests wait until released, numbered the way ib_async numbers them."""
    client = SimpleNamespace(_reqIdSeq=500, cancelled=[])
    client.cancelHistoricalData = client.cancelled.append
    wrapper = SimpleNamespace(ended=[])
    wrapper.endSubscription = lambda bars: wrapper.ended.append(bars.reqId)
    gates: dict[int, asyncio.Event] = {}
    asked: list[tuple[int, str]] = []

    async def qualify(contract):
        contract.conId = 1

    async def history(contract, **kwargs):
        req_id = client._reqIdSeq
        client._reqIdSeq += 1
        asked.append((req_id, contract.symbol))
        gate = gates.setdefault(req_id, asyncio.Event())
        await gate.wait()
        return _Handle()

    broker.ib.client = client
    broker.ib.wrapper = wrapper
    broker.ib.qualifyContractsAsync = qualify
    broker.ib.reqHistoricalDataAsync = history
    return client, wrapper, gates, asked


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_switching_away_cancels_the_load_at_ib():
    async def go():
        broker = _broker()
        client, wrapper, gates, asked = _wire(broker)
        pane = broker.book.panes[0]
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        await _settle()
        first = broker._pane_tasks[pane.id]
        broker.book.symbol = "NVDL"
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        await _settle()
        assert first.cancelled()
        assert client.cancelled == [500] and wrapper.ended == [500]
        assert broker.timings.cancelled == 1
        assert [symbol for _, symbol in asked] == ["RKLB", "NVDL"]
        gates[501].set()
        await asyncio.wait([broker._pane_tasks[pane.id]])
        assert pane.symbol == "NVDL" and pane.error == ""
        assert not broker._history_reqs, "no request is left on the books"

    _run(go())


def test_a_fast_run_through_symbols_leaves_one_request():
    async def go():
        broker = _broker()
        client, _, gates, asked = _wire(broker)
        pane = broker.book.panes[0]
        for symbol in ("AAPL", "MSFT", "TSLA", "AMD"):
            broker.book.symbol = symbol
            broker.start_pane(pane.id, pane.bar_size, pane.range_key)
            await _settle()
        assert client.cancelled == [500, 501, 502]
        gates[503].set()
        await asyncio.wait([broker._pane_tasks[pane.id]])
        assert pane.symbol == "AMD"

    _run(go())


def test_a_load_still_looking_up_the_contract_is_cancelled_without_an_ib_cancel():
    async def go():
        broker = _broker()
        client, _, gates, _ = _wire(broker)
        looking = asyncio.Event()

        async def slow_qualify(contract):
            looking.set()
            await asyncio.Event().wait()

        broker.ib.qualifyContractsAsync = slow_qualify
        pane = broker.book.panes[0]
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        await looking.wait()
        first = broker._pane_tasks[pane.id]
        broker._contracts["NVDL"] = Stock("NVDL", "SMART", "USD")
        broker.book.symbol = "NVDL"
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        await _settle()
        assert first.cancelled() and client.cancelled == []
        gates[500].set()
        await asyncio.wait([broker._pane_tasks[pane.id]])
        assert pane.symbol == "NVDL"

    _run(go())


def test_other_panes_are_left_alone():
    async def go():
        broker = _broker()
        client, _, gates, _ = _wire(broker)
        daily, intraday = broker.book.panes[0], broker.book.panes[1]
        broker.start_pane(daily.id, daily.bar_size, daily.range_key)
        broker.start_pane(intraday.id, intraday.bar_size, intraday.range_key)
        await _settle()
        broker.start_pane(intraday.id, "1 min", "session")
        await _settle()
        assert not broker._pane_tasks[daily.id].done()
        assert client.cancelled == [501]
        for gate in gates.values():
            gate.set()
        await asyncio.wait(list(broker._pane_tasks.values()))

    _run(go())


def test_a_refused_cancel_is_repeated_until_ib_confirms(monkeypatch):
    """IB answers 366 to a cancel that comes too early, then sends the chart and leaves its stream open."""
    monkeypatch.setattr(ib_client, "CANCEL_RETRY_SECONDS", (0.0, 0.0, 0.0))

    async def go():
        broker = _broker()
        client, _, _, _ = _wire(broker)
        pane = broker.book.panes[0]
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        await _settle()
        broker.book.symbol = "NVDL"
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        for _ in range(2):
            broker._on_error(500, 366, "No historical data query found")
            await asyncio.sleep(0.01)
        assert client.cancelled == [500, 500, 500]
        broker._on_error(500, 162, "API historical data query cancelled")
        await asyncio.sleep(0.01)
        assert client.cancelled == [500, 500, 500] and not broker._cancelling

        # IB may never confirm: the repeats end.
        broker._cancelling[600] = 0
        for _ in range(10):
            broker._on_error(600, 366, "No historical data query found")
            await asyncio.sleep(0.01)
        assert client.cancelled.count(600) == 3 and not broker._cancelling

        # A new link starts its ids over; a repeat still waiting must not cancel a new request.
        broker._cancelling[700] = 0
        broker._on_error(700, 366, "No historical data query found")
        broker._cancelling.clear()
        await asyncio.sleep(0.01)
        assert 700 not in client.cancelled
        for task in broker._pane_tasks.values():
            task.cancel()

    _run(go())


def test_the_predicted_id_is_the_one_ib_async_uses():
    """Guards the read of client._reqIdSeq against an ib_async upgrade."""

    async def go():
        ib = IB()
        ib.client.isReady = lambda: True
        ib.client.reqHistoricalData = lambda *args: None
        ib.client._reqIdSeq = 77
        broker = _broker()
        broker.ib = ib
        predicted = broker._next_req_id()
        task = asyncio.create_task(
            ib.reqHistoricalDataAsync(Stock("AAPL", "SMART", "USD"), "", "1 D", "5 mins", "TRADES", True, keepUpToDate=True, timeout=0)
        )
        await asyncio.sleep(0)
        assert predicted == 77
        assert 77 in ib.wrapper.reqId2Subscriber, "ib_async registered the stream under the predicted id"
        ib.wrapper.endSubscription(SimpleNamespace(reqId=77))
        assert 77 not in ib.wrapper.reqId2Subscriber
        task.cancel()

    _run(go())
