"""SQLite journal: open position, trades, decisions, equity history."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

DAY_MS = 86_400_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS position (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    amount REAL NOT NULL,          -- base asset held (BTC)
    entry_price REAL NOT NULL,
    entry_cost REAL NOT NULL,      -- total USDT paid (fees included)
    stop REAL NOT NULL,
    stop_id TEXT,
    opened_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time INTEGER NOT NULL, side TEXT NOT NULL, reason TEXT NOT NULL,
    price REAL, amount REAL, value REAL, fee REAL, pnl REAL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time INTEGER, candle_time INTEGER, close REAL, ema_fast REAL, ema_slow REAL,
    atr REAL, trend INTEGER, decision TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS equity (time INTEGER, equity REAL, price REAL);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT);
"""

# Columns added later: they are also added to older databases.
EXTRA_COLUMNS = {
    "trades": [("expected_price", "REAL")],
    "decisions": [("strategy", "TEXT"), ("target", "REAL"), ("position", "INTEGER"), ("has_stop", "INTEGER")],
}


@dataclass
class Position:
    amount: float
    entry_price: float
    entry_cost: float
    stop: float
    stop_id: str | None
    opened_at: int


class Journal:
    def __init__(self, path: str | Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        # timeout: waits up to 30 s if another program (dashboard, DBeaver) is reading.
        self.db = sqlite3.connect(path, timeout=30)
        self.db.executescript(SCHEMA)
        for table, columns in EXTRA_COLUMNS.items():
            existing = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns:
                if name not in existing:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.db.commit()

    # --- state (key/value) ---
    def get_state(self, name: str, default=None):
        r = self.db.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
        return r[0] if r else default

    def set_state(self, name: str, value) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO state VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (name, str(value)),
            )

    # --- position ---
    def position(self) -> Position | None:
        r = self.db.execute(
            "SELECT amount, entry_price, entry_cost, stop, stop_id, opened_at FROM position"
        ).fetchone()
        return Position(*r) if r else None

    def add_to_position(self, fill, amount: float, stop: float, stop_id: str | None,
                        expected: float | None = None) -> None:
        """Opens a new position or adds to the open one (at average cost)."""
        pos = self.position()
        with self.db:
            if pos is None:
                self.db.execute("INSERT INTO position VALUES (1, ?, ?, ?, ?, ?, ?)",
                                (amount, fill.price, fill.value, stop, stop_id, fill.time))
            else:
                total = pos.amount + amount
                average = (pos.entry_price * pos.amount + fill.price * amount) / total
                self.db.execute(
                    "UPDATE position SET amount=?, entry_price=?, entry_cost=?, stop=?, stop_id=?",
                    (total, average, pos.entry_cost + fill.value, stop, stop_id))
            self.db.execute(
                "INSERT INTO trades (time, side, reason, price, amount, value, fee, pnl, expected_price) "
                "VALUES (?, 'BUY', 'signal', ?, ?, ?, ?, NULL, ?)",
                (fill.time, fill.price, amount, fill.value, fill.fee, expected))

    def open_position(self, fill, amount: float, stop: float, stop_id: str | None) -> None:
        self.add_to_position(fill, amount, stop, stop_id)

    def update_stop(self, stop: float, stop_id: str | None, amount: float | None = None) -> None:
        with self.db:
            self.db.execute("UPDATE position SET stop=?, stop_id=?", (stop, stop_id))
            if amount is not None:
                self.db.execute("UPDATE position SET amount=?", (amount,))

    def reduce_position(self, fill, reason: str, candle_time: int, expected: float | None = None) -> float:
        """Sells fill.amount of the position; cost is reduced proportionally. Returns the P&L."""
        pos = self.position()
        if pos is None:
            raise RuntimeError("No position to sell")
        ratio = min(1.0, fill.amount / pos.amount) if pos.amount > 0 else 1.0
        cost = pos.entry_cost * ratio
        pnl = fill.value - cost
        remaining = round(pos.amount - fill.amount, 12)
        with self.db:
            self.db.execute(
                "INSERT INTO trades (time, side, reason, price, amount, value, fee, pnl, expected_price) "
                "VALUES (?, 'SELL', ?, ?, ?, ?, ?, ?, ?)",
                (fill.time, reason, fill.price, fill.amount, fill.value, fill.fee, pnl, expected))
            if remaining <= 1e-12:
                self.db.execute("DELETE FROM position")
                for k, v in (("last_exit_candle", int(candle_time)), ("target", 0.0)):
                    self.db.execute("INSERT INTO state VALUES (?, ?) ON CONFLICT(name) "
                                    "DO UPDATE SET value=excluded.value", (k, str(v)))
            else:
                self.db.execute("UPDATE position SET amount=?, entry_cost=?",
                                (remaining, pos.entry_cost - cost))
        return pnl

    def close_position(self, fill, reason: str, candle_time: int, expected: float | None = None) -> float:
        """Closes the whole position (the recorded amount is removed whatever fill.amount is)."""
        pos = self.position()
        if pos is None:
            raise RuntimeError("No position to close")
        if fill.amount < pos.amount:  # close everything if rounding dust is left
            from dataclasses import replace
            fill = replace(fill, amount=pos.amount)
        return self.reduce_position(fill, reason, candle_time, expected)

    # --- equity ---
    def realized_equity(self, start: float) -> float:
        total = self.db.execute("SELECT COALESCE(SUM(pnl), 0) FROM trades").fetchone()[0]
        return start + total

    def record_equity(self, t: int, equity: float, price: float) -> None:
        with self.db:
            self.db.execute("INSERT INTO equity VALUES (?, ?, ?)", (t, equity, price))

    def equity_peak(self) -> float | None:
        since = int(self.get_state("peak_reset", 0))
        return self.db.execute(
            "SELECT MAX(equity) FROM equity WHERE time >= ?", (since,)
        ).fetchone()[0]

    def start_of_day_equity(self, now_ms: int) -> float | None:
        """Last known equity at the start of the day (00:00 UTC)."""
        day_start = now_ms - now_ms % DAY_MS
        r = self.db.execute(
            "SELECT equity FROM equity WHERE time < ? ORDER BY time DESC LIMIT 1", (day_start,)
        ).fetchone()
        if r is None:  # no record from yesterday: today's first record
            r = self.db.execute(
                "SELECT equity FROM equity WHERE time >= ? ORDER BY time LIMIT 1", (day_start,)
            ).fetchone()
        return r[0] if r else None

    # --- decisions ---
    def record_decision(self, t: int, candle_time: int, close: float, decision: str, note: str,
                        strategy: str = "", target: float | None = None) -> None:
        pos = self.position()
        with self.db:
            self.db.execute(
                "INSERT INTO decisions (time, candle_time, close, decision, note, strategy, target, position, has_stop) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (t, int(candle_time), float(close), decision, note, strategy, target,
                 int(pos is not None), int(bool(pos and pos.stop > 0 and pos.stop_id))))
