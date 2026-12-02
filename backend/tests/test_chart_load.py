"""Chart loads: parallel, bounded by a timeout with a retry, cached, and never holding up a symbol switch."""

import asyncio
from types import SimpleNamespace

import app.ib.client as client
from app.bars import Bar
from app.book import Pane
from tests.test_review_fixes import _paper_broker


def _run(coro):
    return asyncio.run(coro)


def _broker():
    broker = _paper_broker()
    broker.store = SimpleNamespace(save_pane=lambda *a: None, set_pane_ext=lambda *a: None)
    broker.ib.cancelHistoricalData = lambda handle: None
    return broker


def _bar(price):
    return Bar(0, price, price, price, price, 1)


def test_panes_load_in_parallel():
    async def go():
        broker = _broker()
        broker.book.panes = [Pane("d", "1 day", "1Y"), Pane("m", "5 min", "5D")]
        started = []
        gate = asyncio.Event()

        async def history(symbol, bar_size, range_key, ext=False):
            started.append(bar_size)
            await gate.wait()
            return [_bar(10)], None

        broker._history = history
        task = asyncio.create_task(broker.reload_panes())
        for _ in range(3):
            await asyncio.sleep(0)
        # Both requests are out before either answers.
        assert sorted(started) == ["1 day", "5 min"]
        gate.set()
        await task
        assert all(pane.bars for pane in broker.book.panes)

    _run(go())


def test_background_reload_returns_before_ib_answers():
    async def go():
        broker = _broker()
        pushed = []
        broker.on_panes = lambda: pushed.append(1)
        gate = asyncio.Event()

        async def history(symbol, bar_size, range_key, ext=False):
            await gate.wait()
            return [_bar(10)], None

        broker._history = history
        await asyncio.wait_for(broker.reload_panes(wait=False), 0.5)
        assert not pushed
        gate.set()
        await asyncio.wait(list(broker._pane_tasks.values()))
        assert pushed, "a landed chart asks the desk to send full state"

    _run(go())


def test_timeout_is_retried_then_shown_as_an_error(monkeypatch):
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]
        tries = []

        async def history(symbol, bar_size, range_key, ext=False):
            tries.append(symbol)
            raise TimeoutError("IB did not send it in 15 s")

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        assert len(tries) == client.HISTORY_TRIES
        assert pane.error.startswith("Chart did not load")
        assert pane.id in broker._pane_failed

        async def good(symbol, bar_size, range_key, ext=False):
            return [_bar(11)], None

        broker._history = good
        broker._pane_retry_at = float("-inf")
        broker._retry_failed_panes()
        await asyncio.wait(list(broker._pane_tasks.values()))
        assert pane.error == "" and pane.bars[0].close == 11
        assert pane.id not in broker._pane_failed

    _run(go())


def test_retry_succeeds_on_second_try():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]
        calls = []

        async def history(symbol, bar_size, range_key, ext=False):
            calls.append(1)
            if len(calls) == 1:
                raise TimeoutError("slow")
            return [_bar(12)], None

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        assert pane.error == "" and pane.bars[0].close == 12

    _run(go())


def test_unknown_symbol_is_not_retried():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]
        calls = []

        async def history(symbol, bar_size, range_key, ext=False):
            calls.append(1)
            raise client.DeskError("IB does not know ZZZZ")

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        assert len(calls) == 1
        assert "IB does not know" in pane.error
        assert pane.id not in broker._pane_failed

    _run(go())


def test_ib_timeout_empty_list_becomes_an_error(monkeypatch):
    async def go():
        broker = _broker()
        monkeypatch.setattr(client, "HISTORY_TIMEOUT", 0.6)

        async def qualify(contract):
            contract.conId = 1

        async def history(contract, **kwargs):
            assert kwargs["timeout"] == 0.6
            await asyncio.sleep(0.6)
            return []

        broker.ib.qualifyContractsAsync = qualify
        broker.ib.reqHistoricalDataAsync = history
        try:
            await broker._history("RKLB", "5 min", "5D")
        except TimeoutError:
            return
        raise AssertionError("an empty list after the timeout must not look like a chart with no bars")

    _run(go())


def test_coming_back_to_a_symbol_shows_cached_bars_at_once():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]
        prices = {"RKLB": 18.0, "NVDL": 36.0}
        gate = asyncio.Event()
        gate.set()

        async def history(symbol, bar_size, range_key, ext=False):
            await gate.wait()
            return [_bar(prices[symbol])], object()

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        broker.book.symbol = "NVDL"
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        gate.clear()
        broker.book.symbol = "RKLB"
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        # Before IB answers, the chart already shows RKLB's recent bars.
        assert pane.symbol == "RKLB" and pane.bars[0].close == 18.0
        gate.set()
        await asyncio.wait(list(broker._pane_tasks.values()))

    _run(go())


def test_timeframe_change_clears_old_bars_until_new_ones_land():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]
        gate = asyncio.Event()

        async def history(symbol, bar_size, range_key, ext=False):
            await gate.wait()
            return [_bar(5)], None

        broker._history = history
        pane.bars = [_bar(1)]
        pane.symbol = "RKLB"
        other = "1 hour" if pane.bar_size != "1 hour" else "1 day"
        broker.start_pane(pane.id, other, pane.range_key)
        assert pane.bars == []
        gate.set()
        await asyncio.wait(list(broker._pane_tasks.values()))
        assert pane.bars[0].close == 5

    _run(go())
