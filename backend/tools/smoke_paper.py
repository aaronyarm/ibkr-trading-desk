"""Smoke test the desk against IB Gateway paper.

Read-only by default: it connects, checks the account is paper, syncs the book,
streams quotes, depth and tape, and pulls history, daily stats and the opening range.

With --orders it also places orders far from the market so none can fill:
a 1-share limit buy at half the last, a price move, a cancel, then a
buy stop-limit bracket at 1.5x the last with an attached stop, and a cancel
of the parent that must take the child with it. Every order it places is
cancelled at the end, even after a failure.

Run from backend:
    .venv\\Scripts\\python -m tools.smoke_paper
    .venv\\Scripts\\python -m tools.smoke_paper --orders --symbol SPY
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from app.bars import daily_stats
from app.hotkeys import Intent, Modify, Plan, round_px
from app.ib.client import IbBroker
from app.store import Store

RESULTS: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    RESULTS.append((ok, name, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}{' - ' + detail if detail else ''}", flush=True)
    return ok


async def wait_for(predicate, timeout: float, step: float = 0.2) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(step)
    return predicate()


def status_of(broker: IbBroker, order_id: int) -> str:
    trade = broker._trades.get(order_id)
    return getattr(getattr(trade, "orderStatus", None), "status", "") if trade else ""


async def read_only(broker: IbBroker, symbol: str) -> None:
    print("\nBook")
    book = broker.book
    check(bool(book.account_id) and book.account_id.upper().startswith("D"), "Paper account", book.account_id)
    check(broker.ready, "Book synced")
    print(f"  positions {len(book.positions)}, working orders {len(book.orders)}, net liq {book.net_override}")

    print("\nMarket data")
    broker.set_symbol(symbol)
    await broker.resubscribe()
    got = await wait_for(lambda: book.quotes.get(symbol) and book.quotes[symbol].last > 0, 15)
    quote = book.quotes.get(symbol)
    check(got, f"{symbol} quote", f"last {quote.last} bid {quote.bid} ask {quote.ask}" if quote else "none")
    check(not book.delayed, "Live quotes", "delayed data" if book.delayed else "")
    await asyncio.sleep(3)
    check(bool(book.depth_bids or book.depth_asks) or bool(book.depth_error), "Depth", book.depth_error or f"{len(book.depth_bids)} bid levels")
    check(bool(book.tape) or bool(book.tape_error), "Tape", book.tape_error or f"{len(book.tape)} prints")

    print("\nHistory")
    for size, span, ext in (("5 min", "5D", False), ("5 min", "5D", True), ("1 day", "1Y", False)):
        try:
            bars, handle = await broker._history(symbol, size, span, ext)
            if handle is not None:
                broker.ib.cancelHistoricalData(handle)
            check(len(bars) > 0, f"{size} {span}{' ext' if ext else ''}", f"{len(bars)} bars")
        except Exception as exc:
            check(False, f"{size} {span}", str(exc))

    print("\nDaily context")
    broker.load_daily([symbol])
    await wait_for(lambda: symbol in book.stats, 20)
    stats = book.stats.get(symbol) or daily_stats([])
    check(stats.atr is not None, "Daily stats", f"ADR {stats.adr}% ATR {stats.atr} EMA10 {stats.ema10}")
    try:
        await broker.ensure_opening_range()
        detail = f"1m {book.or_high.get(1)} 5m {book.or_high.get(5)}"
        check(True, "Opening range", detail if book.or_high else "not set yet (before 9:35 ET or no session today)")
    except Exception as exc:
        check(False, "Opening range", str(exc))


async def orders(broker: IbBroker, symbol: str) -> None:
    book = broker.book
    last = book.quotes[symbol].last
    placed: list[int] = []
    print(f"\nOrders on {symbol} (last {last}). Prices are far from the market; nothing can fill.")
    try:
        far = round_px(last * 0.5)
        await broker.send(Plan(intents=[Intent(symbol, "BUY", 1, "LMT", limit_price=far, label="smoke limit")]))
        order_id = max(broker._trades)
        placed.append(order_id)
        ok = await wait_for(lambda: status_of(broker, order_id) in {"Submitted", "PreSubmitted"}, 10)
        check(ok, "Limit buy accepted", f"#{order_id} {status_of(broker, order_id)} @ {far}")

        moved = round_px(last * 0.51)
        await broker.send(Plan(modifies=[Modify(str(order_id), limit_price=moved)]))
        ok = await wait_for(lambda: any(o.id == str(order_id) and o.limit_price == moved for o in book.orders), 10)
        check(ok, "Price move", f"now {moved}")

        broker.send_cancel(str(order_id))
        ok = await wait_for(lambda: status_of(broker, order_id) in {"Cancelled", "ApiCancelled"}, 10)
        check(ok, "Cancel", status_of(broker, order_id))

        trigger = round_px(last * 1.5)
        stop = round_px(last * 0.5)
        plan = Plan(
            intents=[
                Intent(symbol, "BUY", 1, "STP LMT", stop_price=trigger, limit_price=round_px(trigger * 1.005), outside_rth=False, label="smoke orh"),
                Intent(symbol, "SELL", 1, "STP", stop_price=stop, tif="GTC", attach=True, label="smoke stop"),
            ]
        )
        before = set(broker._trades)
        await broker.send(plan)
        new = sorted(set(broker._trades) - before)
        placed.extend(new)
        parent, child = (new + [None, None])[:2]
        ok = len(new) == 2 and await wait_for(
            lambda: status_of(broker, parent) in {"Submitted", "PreSubmitted"} and status_of(broker, child) not in {"", "Inactive"}, 10
        )
        check(ok, "Bracket accepted", f"parent #{parent} {status_of(broker, parent)}, child #{child} {status_of(broker, child)}")
        child_row = next((o for o in book.orders if o.id == str(child)), None)
        check(bool(child_row and child_row.parent == str(parent)), "Child linked to parent")

        broker.send_cancel(str(parent))
        ok = await wait_for(
            lambda: status_of(broker, parent) in {"Cancelled", "ApiCancelled"} and status_of(broker, child) in {"Cancelled", "ApiCancelled"}, 10
        )
        check(ok, "Cancelling the entry cancels its stop", f"{status_of(broker, parent)} / {status_of(broker, child)}")
    finally:
        for order_id in placed:
            if status_of(broker, order_id) not in {"Cancelled", "ApiCancelled", "Filled", "Inactive"}:
                try:
                    broker.send_cancel(str(order_id))
                except Exception:
                    pass
        await asyncio.sleep(1)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=4002, help="4002 Gateway paper, 7497 TWS paper")
    parser.add_argument("--client-id", type=int, default=9, help="Use one your desk is not using")
    parser.add_argument("--symbol", default="SPY")
    parser.add_argument("--orders", action="store_true", help="Also place and cancel far-away paper orders")
    args = parser.parse_args()

    broker = IbBroker(Store(":memory:"), lambda: None)
    print(f"Connecting to 127.0.0.1:{args.port} as client {args.client_id}")
    try:
        await broker.connect("127.0.0.1", args.port, args.client_id)
    except Exception as exc:
        check(False, "Connect", str(exc) or type(exc).__name__)
        return 1
    check(True, "Connect")
    try:
        await read_only(broker, args.symbol.upper())
        if args.orders:
            await orders(broker, args.symbol.upper())
    finally:
        broker.close()

    failed = [name for ok, name, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed{': ' + ', '.join(failed) if failed else ''}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
