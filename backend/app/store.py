"""Watchlists, pane choices, and the size settings. SQLite, or memory in tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

# Daily for the setup and 5 min for the entry follow the desk's symbol. The grid's third and
# fourth charts start pinned to SPY and QQQ.
DEFAULT_PANES = (
    ("d", "1 day", "1Y"),
    ("m", "5 min", "5D"),
    ("g3", "1 day", "1Y"),
    ("g4", "5 min", "5D"),
)
DEFAULT_LINKS = {"g3": "SPY", "g4": "QQQ"}
DEFAULT_SETTINGS = {
    # Largest position a risk buy may build, as % of trading capital. 100 = no cap.
    "max_position_pct": "25",
    # Stop under an ORH entry: lod, mid (half the day's range) or l3 (3-day low).
    "orh_stop": "lod",
    "max_shares": "10000",
    "max_notional": "50000",
    "confirm_orders": "0",
    # Kill switch. 0 turns a limit off.
    "max_loss_r": "3",
    "max_losers": "0",
}
DEFAULT_LISTS = {
    "Markets": ["SPY", "QQQ", "IWM"],
    "Main": ["RKLB", "TSLL", "NVDL", "AMDL", "SOUN"],
}


# Desk modes a trail can belong to.
TRAIL_ACCOUNTS = ("demo", "paper", "live")

class Store:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        if path != ":memory:":
            self.conn.execute("pragma journal_mode=wal")
            self.conn.execute("pragma synchronous=normal")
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
        # Extended hours per pane. Added after the first release, so older files gain the column here.
        columns = {row[1] for row in self.conn.execute("pragma table_info(panes)")}
        if "ext" not in columns:
            self.conn.execute("alter table panes add column ext integer default 0")
        # The symbol a pane is pinned to; empty follows the desk's symbol.
        if "link" not in columns:
            self.conn.execute("alter table panes add column link text default ''")
        self.conn.execute(
            """create table if not exists drawings (
                id text primary key, symbol text, kind text, bar_size text,
                t1 integer, p1 real, t2 integer, p2 real, created real
            )"""
        )
        # Chart load times, one JSON record per row (see chart_timing.py).
        self.conn.execute("create table if not exists chart_timings (id integer primary key, record text not null)")
        self._trails_table()
        self._seed()

    def _trails_table(self) -> None:
        """Trails belong to one account mode (demo, paper, live): a trail set on paper never moves a live stop.

        `mode` is the trail's kind (chandelier, atr, ...), `account` the desk mode it runs in. Older desks
        kept one trail per symbol for every mode; each becomes one per mode, so nothing changes until the
        trader changes it, and from then on only in the mode it was changed in.
        """
        columns = {row[1] for row in self.conn.execute("pragma table_info(trails)")}
        if "account" in columns:
            return
        # Left over by a desk stopped mid-migration: start it again.
        self.conn.execute("drop table if exists trails_new")
        self.conn.execute(
            """create table trails_new (
                account text not null, symbol text not null, mode text, length integer, mult real, ma_kind text,
                primary key (account, symbol)
            )"""
        )
        if columns:
            for account in TRAIL_ACCOUNTS:
                self.conn.execute(
                    "insert into trails_new select ?, symbol, mode, length, mult, ma_kind from trails", (account,)
                )
            self.conn.execute("drop table trails")
        self.conn.execute("alter table trails_new rename to trails")
        self.conn.commit()

    def _seed(self) -> None:
        # Older desks had a third pane. Keep the saved choices of the panes that remain.
        keep = {pane_id for pane_id, _size, _range in DEFAULT_PANES}
        saved = [row[0] for row in self.conn.execute("select id from panes")]
        self.conn.executemany("delete from panes where id = ?", [(pane_id,) for pane_id in saved if pane_id not in keep])
        self.conn.executemany(
            "insert or ignore into panes (id, bar_size, range_key, link) values (?, ?, ?, ?)",
            [(pane_id, size, span, DEFAULT_LINKS.get(pane_id, "")) for pane_id, size, span in DEFAULT_PANES],
        )
        if self.conn.execute("select count(*) from symbols").fetchone()[0] == 0:
            rows = [
                (name, symbol, index)
                for name, symbols in DEFAULT_LISTS.items()
                for index, symbol in enumerate(symbols)
            ]
            self.conn.executemany("insert into symbols values (?, ?, ?)", rows)
        for key, value in DEFAULT_SETTINGS.items():
            if self.get_setting(key) is None:
                self.set_setting(key, value)
        if self.get_setting("trading_capital") is None:
            # Older desks kept a fixed account size and 1R. Carry them over so 1R stays the same.
            capital = float(self.get_setting("account_size") or 30000)
            r_dollars = float(self.get_setting("r_dollars") or 50)
            self.set_setting("trading_capital", str(capital))
            self.set_setting("risk_pct", str(round(r_dollars / capital * 100, 6) if capital else 0.25))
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
            """insert into panes (id, bar_size, range_key) values (?, ?, ?)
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

    def clear_list(self, list_name: str) -> None:
        """Empty a list but keep it, so it stays in the picker."""
        self.conn.execute("delete from symbols where list_name = ? and symbol != ''", (list_name,))
        self.conn.execute("insert into symbols values (?, '', 0) on conflict(list_name, symbol) do nothing", (list_name,))
        self.conn.commit()

    def delete_list(self, list_name: str) -> None:
        self.conn.execute("delete from symbols where list_name = ?", (list_name,))
        self.conn.commit()

    def trails(self) -> list[tuple[str, str, str, int, float, str]]:
        """(account, symbol, kind, length, mult, ma_kind) for every saved trail."""
        return list(self.conn.execute("select account, symbol, mode, length, mult, ma_kind from trails order by account, symbol"))

    def save_trail(self, account: str, symbol: str, mode: str, length: int, mult: float, ma_kind: str) -> None:
        self.conn.execute(
            """insert into trails (account, symbol, mode, length, mult, ma_kind) values (?, ?, ?, ?, ?, ?)
               on conflict(account, symbol) do update set mode = excluded.mode, length = excluded.length,
               mult = excluded.mult, ma_kind = excluded.ma_kind""",
            (account, symbol, mode, length, mult, ma_kind),
        )
        self.conn.commit()

    def delete_trail(self, account: str, symbol: str) -> None:
        self.conn.execute("delete from trails where account = ? and symbol = ?", (account, symbol))
        self.conn.commit()

    def write_isolated(self, key: str, value: str) -> None:
        """Write one setting on a short-lived connection, safe to call from a worker thread."""
        if self.path == ":memory:":
            self.set_setting(key, value)
            return
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            conn.execute(
                "insert into settings values (?, ?) on conflict(key) do update set value = excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()

    def chart_timings(self, keep: int) -> list[dict]:
        """The newest `keep` chart load times, oldest first."""
        rows = self.conn.execute("select record from chart_timings order by id desc limit ?", (keep,)).fetchall()
        return [json.loads(raw) for (raw,) in reversed(rows)]

    def add_chart_timings(self, records: list[dict], keep: int) -> None:
        """Store chart load times and drop all but the newest `keep`. Safe to call from a worker thread."""
        own = self.path != ":memory:"
        conn = sqlite3.connect(self.path, timeout=5) if own else self.conn
        try:
            with conn:
                conn.executemany("insert into chart_timings (record) values (?)", [(json.dumps(row),) for row in records])
                conn.execute("delete from chart_timings where id <= (select max(id) from chart_timings) - ?", (keep,))
        finally:
            if own:
                conn.close()

    def pane_ext(self) -> dict[str, bool]:
        return {pane_id: bool(ext) for pane_id, ext in self.conn.execute("select id, coalesce(ext, 0) from panes")}

    def pane_links(self) -> dict[str, str]:
        return {pane_id: link or "" for pane_id, link in self.conn.execute("select id, coalesce(link, '') from panes")}

    def set_pane_link(self, pane_id: str, link: str) -> None:
        self.conn.execute("update panes set link = ? where id = ?", (link, pane_id))
        self.conn.commit()

    def set_pane_ext(self, pane_id: str, ext: bool) -> None:
        self.conn.execute("update panes set ext = ? where id = ?", (1 if ext else 0, pane_id))
        self.conn.commit()

    def drawings(self) -> list[dict]:
        rows = self.conn.execute("select id, symbol, kind, bar_size, t1, p1, t2, p2 from drawings order by created")
        return [
            {"id": row[0], "symbol": row[1], "kind": row[2], "barSize": row[3], "t1": row[4], "p1": row[5], "t2": row[6], "p2": row[7]}
            for row in rows
        ]

    def save_drawing(self, item: dict) -> None:
        self.conn.execute(
            """insert into drawings values (?, ?, ?, ?, ?, ?, ?, ?, strftime('%s','now'))
               on conflict(id) do update set p1 = excluded.p1, p2 = excluded.p2, t1 = excluded.t1, t2 = excluded.t2""",
            (item["id"], item["symbol"], item["kind"], item.get("barSize") or "", item.get("t1"), item["p1"], item.get("t2"), item.get("p2")),
        )
        self.conn.commit()

    def delete_drawing(self, drawing_id: str) -> None:
        self.conn.execute("delete from drawings where id = ?", (drawing_id,))
        self.conn.commit()

    def clear_drawings(self, symbol: str) -> None:
        self.conn.execute("delete from drawings where symbol = ?", (symbol,))
        self.conn.commit()
