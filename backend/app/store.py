"""Watchlists, pane choices, and the size settings. SQLite, or memory in tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_PANES = (
    ("d", "1 day", "1Y"),
    ("h", "4 hour", "6M"),
    ("m", "5 min", "5D"),
)
DEFAULT_LISTS = {
    "Markets": ["SPY", "QQQ", "IWM"],
    "Main": ["RKLB", "TSLL", "NVDL", "AMDL", "SOUN"],
}


class Store:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("create table if not exists settings (key text primary key, value text)")
        self.conn.execute(
            """create table if not exists symbols (
                list_name text, symbol text, sort integer,
                primary key (list_name, symbol)
            )"""
        )
        self.conn.execute(
            "create table if not exists panes (id text primary key, bar_size text, range_key text)"
        )
        self._seed()

    def _seed(self) -> None:
        if self.conn.execute("select count(*) from panes").fetchone()[0] == 0:
            self.conn.executemany("insert into panes values (?, ?, ?)", DEFAULT_PANES)
        if self.conn.execute("select count(*) from symbols").fetchone()[0] == 0:
            rows = [
                (name, symbol, index)
                for name, symbols in DEFAULT_LISTS.items()
                for index, symbol in enumerate(symbols)
            ]
            self.conn.executemany("insert into symbols values (?, ?, ?)", rows)
        if self.get_setting("account_size") is None:
            self.set_setting("account_size", "30000")
        if self.get_setting("r_dollars") is None:
            self.set_setting("r_dollars", "50")
        if self.get_setting("max_shares") is None:
            self.set_setting("max_shares", "10000")
        if self.get_setting("max_notional") is None:
            self.set_setting("max_notional", "50000")
        self.conn.commit()

    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute("select value from settings where key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "insert into settings values (?, ?) on conflict(key) do update set value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def panes(self) -> list[tuple[str, str, str]]:
        return list(self.conn.execute("select id, bar_size, range_key from panes order by rowid"))

    def save_pane(self, pane_id: str, bar_size: str, range_key: str) -> None:
        self.conn.execute(
            """insert into panes values (?, ?, ?)
               on conflict(id) do update set bar_size = excluded.bar_size, range_key = excluded.range_key""",
            (pane_id, bar_size, range_key),
        )
        self.conn.commit()

    def lists(self) -> dict[str, list[str]]:
        rows = self.conn.execute("select list_name, symbol from symbols order by list_name, sort, symbol")
        grouped: dict[str, list[str]] = {}
        for name, symbol in rows:
            grouped.setdefault(name, []).append(symbol)
        return grouped

    def add_symbol(self, list_name: str, symbol: str) -> None:
        sort = self.conn.execute(
            "select coalesce(max(sort), -1) + 1 from symbols where list_name = ?",
            (list_name,),
        ).fetchone()[0]
        self.conn.execute(
            "insert into symbols values (?, ?, ?) on conflict(list_name, symbol) do nothing",
            (list_name, symbol, sort),
        )
        self.conn.commit()

    def remove_symbol(self, list_name: str, symbol: str) -> None:
        self.conn.execute(
            "delete from symbols where list_name = ? and symbol = ?",
            (list_name, symbol),
        )
        self.conn.commit()

    def add_list(self, list_name: str) -> None:
        if self.conn.execute(
            "select 1 from symbols where list_name = ?",
            (list_name,),
        ).fetchone():
            return
        self.conn.execute("insert into symbols values (?, '', 0)", (list_name,))
        self.conn.commit()
