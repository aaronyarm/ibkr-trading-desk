"""Order audit log. Every request, refusal, send, status change, fill and stop move, in SQLite.

Speed matters more than anything else on the order path, so logging an entry only appends
to memory. A writer thread with its own SQLite connection stores the batch a moment later.
Reads flush first, so a reader always sees every entry logged so far. A hard crash can lose
at most the last quarter second of entries; nothing in the order path waits on the disk.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import threading
import time
from datetime import datetime

from app.bars import NY

KINDS = {
    "request",
    "refused",
    "sent",
    "plan",
    "status",
    "fill",
    "reject",
    "short",
    "realized",
    "trail",
    "settings",
    "connect",
    "disconnect",
    "lock",
    "reconcile",
    "alert",
    "armed",
    "holdings",
}
FLUSH_SECONDS = 0.25
COLUMNS = "id, ts, day, mode, kind, symbol, ref, message, data"


def ny_day(stamp: float | None = None) -> str:
    return datetime.fromtimestamp(stamp or time.time(), NY).date().isoformat()


def _file_of(conn: sqlite3.Connection) -> str:
    for _seq, name, path in conn.execute("pragma database_list"):
        if name == "main":
            return path or ""
    return ""


class Audit:
    def __init__(self, conn: sqlite3.Connection, on_entry=None):
        self.conn = conn
        # Called with each new entry so the desk can stream it to open pages.
        self.on_entry = on_entry
        conn.execute(
            """create table if not exists audit (
                id integer primary key autoincrement,
                ts real, day text, mode text, kind text, symbol text, ref text, message text, data text
            )"""
        )
        conn.execute("create index if not exists audit_day on audit (day, kind)")
        conn.commit()
        self._lock = threading.Lock()
        self._pending: list[tuple] = []
        self._seq = conn.execute("select coalesce(max(id), 0) from audit").fetchone()[0]
        # Realized P&L per closing order today, kept in memory so the kill switch never queries.
        self._realized_day = ny_day()
        self._realized: dict[tuple[str, str], float] = {}
        self._load_realized()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._path = _file_of(conn)
        self._writer: threading.Thread | None = None
        if self._path:
            self._writer = threading.Thread(target=self._run_writer, name="audit-writer", daemon=True)
            self._writer.start()

    def log(self, kind: str, mode: str, symbol: str = "", ref: str = "", message: str = "", **data) -> dict:
        if kind not in KINDS:
            raise ValueError(f"unknown audit kind {kind}")
        stamp = time.time()
        day = ny_day(stamp)
        ref = str(ref)
        with self._lock:
            self._seq += 1
            entry_id = self._seq
            self._pending.append((entry_id, stamp, day, mode, kind, symbol, ref, message, json.dumps(data, default=str)))
            if kind == "realized" and isinstance(data.get("value"), (int, float)):
                if day != self._realized_day:
                    self._realized_day = day
                    self._realized = {}
                key = (mode, ref)
                self._realized[key] = self._realized.get(key, 0.0) + float(data["value"])
        entry = {
            "id": entry_id,
            "ts": stamp,
            "mode": mode,
            "kind": kind,
            "symbol": symbol,
            "ref": ref,
            "message": message,
            "data": data,
        }
        if self.on_entry is not None:
            self.on_entry(entry)
        return entry

    def losing_trades(self, day: str | None = None, mode: str | None = None) -> int:
        """Closing orders whose realized P&L summed below zero. One order counts once."""
        day = day or ny_day()
        if day != self._realized_day:
            # Another day: read it from disk. Today never needs to.
            self.flush()
            return _losers_from_db(self.conn, day, mode)
        with self._lock:
            totals = dict(self._realized)
        return sum(1 for (entry_mode, _ref), total in totals.items() if total < 0 and (mode is None or entry_mode == mode))

    def flush(self) -> None:
        """Store whatever is waiting. Readers call this; the order path never does."""
        with self._lock:
            batch, self._pending = self._pending, []
        if batch:
            self._write(self.conn, batch)

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._writer is not None:
            self._writer.join(timeout=2)
        self.flush()

    def recent(self, limit: int = 300, kind: str | None = None, symbol: str | None = None) -> list[dict]:
        self.flush()
        rows = self.conn.execute(
            "select id, ts, day, mode, kind, symbol, ref, message, data from audit "
            "where (:kind is null or kind = :kind) and (:symbol is null or symbol = :symbol) "
            "order by id desc limit :limit",
            {"kind": kind or None, "symbol": symbol or None, "limit": max(1, min(int(limit), 5000))},
        )
        return [_row(row) for row in rows]

    def csv(self, day: str | None = None) -> str:
        self.flush()
        if day:
            rows = self.conn.execute(
                "select id, ts, day, mode, kind, symbol, ref, message, data from audit where day = ? order by id", (day,)
            )
        else:
            rows = self.conn.execute("select id, ts, day, mode, kind, symbol, ref, message, data from audit order by id")
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "time_et", "mode", "kind", "symbol", "ref", "message", "data"])
        for row in rows:
            stamp = datetime.fromtimestamp(row[1], NY).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            writer.writerow([row[0], stamp, *row[3:]])
        return out.getvalue()

    def plans(self, since: str = "", mode: str = "") -> list[dict]:
        """Every entry's plan from `since` (a New York day) on, oldest first, each with its own fills.

        A fill belongs to the last plan before it with its mode and order id, since IB can start its
        order ids over. A fill IB sends twice counts once.
        """
        self.flush()
        rows = self.conn.execute(
            "select id, ts, day, mode, kind, symbol, ref, message, data from audit "
            "where day >= ? and kind in ('plan', 'fill') order by id",
            (since,),
        )
        out: list[dict] = []
        latest: dict[tuple[str, str], dict] = {}
        seen: set[str] = set()
        for entry in map(_row, rows):
            if mode and entry["mode"] != mode:
                continue
            key, data = (entry["mode"], entry["ref"]), entry["data"]
            at = datetime.fromtimestamp(entry["ts"], NY).isoformat(timespec="seconds")
            if entry["kind"] == "plan":
                latest[key] = {"id": entry["id"], "at": at, "mode": entry["mode"], "symbol": entry["symbol"],
                               "orderId": entry["ref"], **data, "fills": []}
                out.append(latest[key])
                continue
            exec_id = str(data.get("exec_id") or "")
            plan = latest.get(key)
            if plan is None or plan["symbol"] != entry["symbol"] or data.get("side") != "BUY" or (exec_id and exec_id in seen):
                continue
            seen.add(exec_id)
            plan["fills"].append({"execId": exec_id, "at": at, "qty": data.get("qty"), "price": data.get("price")})
        return out

    def _run_writer(self) -> None:
        conn = sqlite3.connect(self._path, timeout=5)
        conn.execute("pragma journal_mode=wal")
        conn.execute("pragma synchronous=normal")
        try:
            while not self._stop.is_set():
                self._wake.wait(FLUSH_SECONDS)
                self._wake.clear()
                with self._lock:
                    batch, self._pending = self._pending, []
                if batch:
                    try:
                        self._write(conn, batch)
                    except sqlite3.Error:
                        # Put it back; the next pass or a reader's flush stores it.
                        with self._lock:
                            self._pending = batch + self._pending
        finally:
            conn.close()

    @staticmethod
    def _write(conn: sqlite3.Connection, batch: list[tuple]) -> None:
        conn.executemany(f"insert or ignore into audit ({COLUMNS}) values (?, ?, ?, ?, ?, ?, ?, ?, ?)", batch)
        conn.commit()

    def _load_realized(self) -> None:
        rows = self.conn.execute(
            "select mode, ref, data from audit where day = ? and kind = 'realized'", (self._realized_day,)
        )
        for mode, ref, data in rows:
            value = json.loads(data or "{}").get("value")
            if isinstance(value, (int, float)):
                key = (mode, ref)
                self._realized[key] = self._realized.get(key, 0.0) + value


def _losers_from_db(conn: sqlite3.Connection, day: str, mode: str | None) -> int:
    sql = "select ref, data from audit where day = ? and kind = 'realized'"
    args: list = [day]
    if mode:
        sql += " and mode = ?"
        args.append(mode)
    totals: dict[str, float] = {}
    for ref, data in conn.execute(sql, args):
        value = json.loads(data or "{}").get("value")
        if isinstance(value, (int, float)):
            totals[ref] = totals.get(ref, 0.0) + value
    return sum(1 for total in totals.values() if total < 0)


def _row(row) -> dict:
    return {
        "id": row[0],
        "ts": row[1],
        "mode": row[3],
        "kind": row[4],
        "symbol": row[5],
        "ref": row[6],
        "message": row[7],
        "data": json.loads(row[8] or "{}"),
    }
