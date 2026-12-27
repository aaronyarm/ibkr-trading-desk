import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from app.audit import Audit
from app.desk import Desk
from app.errors import DeskError
from app.store import Store


def _run(coro):
    return asyncio.run(coro)


def _kinds(desk):
    return [entry["kind"] for entry in reversed(desk.audit.recent(100))]


def test_every_order_step_is_logged():
    async def go():
        desk = Desk()
        await desk.submit({"type": "manual", "id": "b1", "side": "BUY", "qty": 10, "orderType": "MKT"})
        with pytest.raises(DeskError):
            await desk.submit({"type": "manual", "id": "b2", "side": "SELL", "qty": 99999, "orderType": "MKT"})
        kinds = _kinds(desk)
        assert kinds[:3] == ["request", "sent", "fill"]
        assert kinds[3:] == ["request", "refused"]
        fill = desk.audit.recent(1, kind="fill")[0]
        assert fill["data"]["side"] == "BUY" and fill["data"]["qty"] == 10 and fill["symbol"] == "RKLB"
        refused = desk.audit.recent(1, kind="refused")[0]
        assert "larger" in refused["message"] and refused["ref"] == "b2"

    _run(go())


def test_a_losing_exit_is_counted_once_per_order():
    audit = Audit(sqlite3.connect(":memory:"))
    audit.log("realized", "paper", "X", "7", value=-20)
    audit.log("realized", "paper", "X", "7", value=-5)
    audit.log("realized", "paper", "X", "8", value=30)
    audit.log("realized", "paper", "Y", "9", value=-1)
    audit.log("realized", "demo", "Y", "10", value=-1)
    assert audit.losing_trades(mode="paper") == 2
    assert audit.losing_trades() == 3
    assert "realized" in audit.csv()


def test_daily_loss_limit_blocks_entries_but_never_exits():
    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"maxLossR": 1}})
        desk.fake.book.realized = -200  # -4R with 1R = $50
        guard = desk.state()["guard"]
        assert guard["locked"] and "loss limit" in guard["reason"]
        with pytest.raises(DeskError, match="Entries are locked"):
            await desk.submit({"type": "order", "id": "e1", "action": "buy_50_lod"})
        preview = await desk.preview({"kind": "order", "action": "buy_50_lod", "key": "k"})
        assert preview["ok"] is False and "locked" in preview["message"]
        await desk.submit({"type": "order", "id": "x1", "action": "sell_33"})
        await desk.submit({"type": "order", "id": "x2", "action": "stop_be", "checked": ["RKLB"]})
        assert desk.audit.recent(1, kind="lock")

    _run(go())


def test_losing_trade_limit_and_zero_means_off():
    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"maxLossR": 0, "maxLosers": 1}})
        desk.fake.book.realized = -10_000
        assert desk.state()["guard"]["locked"] is False
        await desk._set_symbol("NVDL")
        # NVDL is held at 46.50 and trades near 44, so selling it is a loser.
        await desk.submit({"type": "order", "id": "s1", "action": "flatten"})
        assert desk.audit.losing_trades(mode="demo") == 1
        with pytest.raises(DeskError, match="1 losing trade today"):
            await desk.submit({"type": "manual", "id": "b1", "side": "BUY", "qty": 1, "orderType": "MKT"})

    _run(go())


def test_extended_hours_is_saved_per_pane_and_survives_restart():
    async def go():
        store = Store()
        desk = Desk(store)
        await desk.control({"type": "pane", "paneId": "m", "barSize": "5 min", "range": "5D", "ext": True})
        assert next(p for p in desk.state()["panes"] if p["id"] == "m")["ext"] is True
        assert store.pane_ext() == {"d": False, "m": True, "g3": False, "g4": False}
        await desk.control({"type": "pane", "paneId": "m", "barSize": "1 min", "range": "session"})
        assert store.pane_ext()["m"] is True

    _run(go())


def test_old_database_gains_the_ext_column(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("create table panes (id text primary key, bar_size text, range_key text)")
    conn.execute("insert into panes values ('m', '1 min', 'session')")
    conn.commit()
    conn.close()
    store = Store(str(path))
    assert store.pane_ext()["m"] is False
    assert ("m", "1 min", "session") in store.panes()


def test_ib_history_asks_for_extended_hours_only_on_intraday():
    from tests.test_review_fixes import _paper_broker

    async def go():
        broker = _paper_broker()
        calls = []

        async def qualify(contract):
            contract.conId = 1

        async def history(contract, **kwargs):
            calls.append(kwargs["useRTH"])
            return []

        broker.ib.qualifyContractsAsync = qualify
        broker.ib.reqHistoricalDataAsync = history
        await broker._history("RKLB", "5 min", "5D", ext=True)
        await broker._history("RKLB", "1 day", "1Y", ext=True)
        await broker._history("RKLB", "5 min", "5D", ext=False)
        assert calls == [False, True, True]

    _run(go())


def test_ib_commission_report_logs_realized_pnl():
    from tests.test_review_fixes import _paper_broker

    broker = _paper_broker()
    seen = []
    broker.events = lambda kind, symbol, ref, **data: seen.append((kind, symbol, ref, data))
    trade = SimpleNamespace(contract=SimpleNamespace(symbol="RKLB"), order=SimpleNamespace(orderId=55))
    broker._on_commission(trade, None, SimpleNamespace(realizedPNL=-12.5))
    broker._on_commission(trade, None, SimpleNamespace(realizedPNL=1.7976931348623157e308))
    assert seen == [("realized", "RKLB", "55", {"value": -12.5})]


def test_audit_endpoints():
    from fastapi.testclient import TestClient
    from app import main

    client = TestClient(main.app)
    rows = client.get("/api/audit?limit=5").json()
    assert isinstance(rows, list)
    response = client.get("/api/audit.csv")
    assert response.status_code == 200 and response.text.startswith("id,time_et,mode,kind")
    assert "attachment" in response.headers["content-disposition"]


def test_file_audit_reaches_disk_in_the_background_and_survives_restart(tmp_path):
    import time as clock

    path = str(tmp_path / "desk.sqlite")
    store = Store(path)
    audit = Audit(store.conn)
    for index in range(50):
        audit.log("fill", "paper", "X", str(index), "fill", qty=1)
    audit.log("realized", "paper", "X", "77", value=-3)
    # The writer thread stores the batch without anyone asking.
    other = sqlite3.connect(path)
    deadline = clock.time() + 3
    while clock.time() < deadline and other.execute("select count(*) from audit").fetchone()[0] < 51:
        clock.sleep(0.05)
    assert other.execute("select count(*) from audit").fetchone()[0] == 51
    audit.close()
    reopened = Audit(Store(path).conn)
    assert reopened.losing_trades(mode="paper") == 1
    assert reopened.recent(1)[0]["ref"] == "77"
    entry = reopened.log("fill", "paper", "X", "78")
    assert entry["id"] == 52
    reopened.close()


def test_an_order_for_a_symbol_the_desk_left_is_refused():
    async def go():
        desk = Desk()
        await desk._set_symbol("NVDL")
        with pytest.raises(DeskError, match="moved to NVDL"):
            await desk.submit({"type": "order", "id": "o1", "action": "flatten", "symbol": "RKLB"})
        with pytest.raises(DeskError, match="moved to NVDL"):
            await desk.submit({"type": "manual", "id": "o2", "side": "BUY", "qty": 1, "orderType": "MKT", "symbol": "RKLB"})
        preview = await desk.preview({"kind": "order", "action": "flatten", "symbol": "RKLB", "key": "k"})
        assert preview["ok"] is False and "moved to NVDL" in preview["message"]
        await desk.control({"type": "macro", "op": "save", "macro": {"name": "Third", "steps": [{"do": "sell", "pct": 33}]}})
        with pytest.raises(DeskError, match="moved to NVDL"):
            await desk.control({"type": "macro", "op": "run", "macroId": "third", "symbol": "RKLB"})
        # Same symbol, or none (older pages, the desk's own steps): planned as before.
        await desk.submit({"type": "order", "id": "o3", "action": "sell_33", "symbol": "nvdl"})
        await desk.submit({"type": "manual", "id": "o4", "side": "BUY", "qty": 1, "orderType": "MKT"})
        # Close all never names a symbol and is never held back by one.
        await desk.submit({"type": "order", "id": "o5", "action": "panic", "confirmed": True, "symbol": "RKLB", "checked": ["NVDL"]})

    _run(go())



def test_cancel_entries_is_never_held_back_by_the_symbol():
    async def go():
        desk = Desk()
        await desk._set_symbol("NVDL")
        await desk.submit({"type": "order", "id": "c1", "action": "cancel_entries", "symbol": "RKLB"})

    _run(go())


def test_the_log_filters_by_kind_symbol_and_day():
    audit = Audit(sqlite3.connect(":memory:"))
    audit.log("fill", "paper", "X", "1")
    audit.log("sent", "paper", "X", "2")
    audit.log("fill", "paper", "Y", "3")
    refs = lambda **filters: [entry["ref"] for entry in audit.recent(**filters)]
    assert refs() == ["3", "2", "1"]
    assert refs(kind="fill") == ["3", "1"]
    assert refs(symbol="X") == ["2", "1"]
    assert refs(kind="fill", symbol="X") == ["1"]
    assert refs(kind="", symbol="") == ["3", "2", "1"]
    assert refs(limit=1) == ["3"]
    assert refs(kind="' or 1=1 --") == []
    audit.conn.execute("update audit set day = '2026-01-02' where ref = '1'")
    assert len(audit.csv("2026-01-02").splitlines()) == 2
    assert len(audit.csv().splitlines()) == 4
