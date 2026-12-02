"""Trailing stops belong to the desk mode they were set in."""

import asyncio
import sqlite3

from app.desk import Desk
from app.store import Store


def test_old_trails_table_becomes_one_trail_per_mode(tmp_path):
    path = str(tmp_path / "old.sqlite")
    conn = sqlite3.connect(path)
    conn.execute("create table trails (symbol text primary key, mode text, length integer, mult real, ma_kind text)")
    conn.execute("insert into trails values ('SOXL', 'chandelier', 22, 3.0, 'ema')")
    conn.commit()
    conn.close()
    store = Store(path)
    rows = sorted(store.trails())
    assert rows == [
        ("demo", "SOXL", "chandelier", 22, 3.0, "ema"),
        ("live", "SOXL", "chandelier", 22, 3.0, "ema"),
        ("paper", "SOXL", "chandelier", 22, 3.0, "ema"),
    ]
    # Opening it again changes nothing.
    assert sorted(Store(path).trails()) == rows


def test_a_trail_set_in_one_mode_never_runs_in_another(tmp_path):
    path = str(tmp_path / "desk.sqlite")

    async def go():
        desk = Desk(Store(path))
        await desk.set_trail({"symbol": "RKLB", "mode": "chandelier", "length": 22, "mult": 3})
        assert "RKLB" in desk.trails
        desk.mode = "paper"
        assert "RKLB" not in desk.trails
        desk.mode = "live"
        assert "RKLB" not in desk.trails
        desk.mode = "demo"
        await desk.set_trail({"symbol": "RKLB", "mode": "off"})
        assert "RKLB" not in desk.trails

    asyncio.run(go())
    store = Store(path)
    assert store.trails() == []


def test_turning_a_trail_off_in_one_mode_keeps_it_in_the_others(tmp_path):
    path = str(tmp_path / "desk.sqlite")
    store = Store(path)
    store.save_trail("live", "SOXL", "atr", 14, 2.0, "ema")
    store.save_trail("demo", "SOXL", "atr", 14, 2.0, "ema")

    async def go():
        desk = Desk(Store(path))
        await desk.set_trail({"symbol": "SOXL", "mode": "off"})  # demo

    asyncio.run(go())
    assert Store(path).trails() == [("live", "SOXL", "atr", 14, 2.0, "ema")]
