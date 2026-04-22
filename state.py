"""
Paper trader persistent state.

Stores bot state, simulated fills, and equity points in a SQLite database
so the bot can be stopped and restarted without losing continuity.

Schema:
  bot_state: key-value store for strategy state (anchor price, entry flag, etc)
  fills: every simulated order the bot would have placed
  equity_points: hourly equity snapshots for the equity curve
  errors: exceptions and anomalies for postmortem review
"""
import json
import sqlite3
import logging
from typing import Optional, Any
from datetime import datetime, timezone
from pathlib import Path


logger = logging.getLogger(__name__)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    action TEXT NOT NULL,         -- BUY | SELL
    price REAL NOT NULL,
    base_size REAL NOT NULL,
    quote_size REAL NOT NULL,
    fee_usd REAL NOT NULL,
    reason TEXT,
    anchor_before REAL,
    anchor_after REAL,
    cash_after REAL,
    base_after REAL,
    equity_after REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_fills_ts ON fills(timestamp);

CREATE TABLE IF NOT EXISTS equity_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    price REAL NOT NULL,
    cash REAL NOT NULL,
    base_size REAL NOT NULL,
    base_value_usd REAL NOT NULL,
    equity_usd REAL NOT NULL,
    anchor REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_equity_ts ON equity_points(timestamp);

CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL DEFAULT (datetime('now')),
    severity TEXT NOT NULL,       -- WARNING | ERROR | CRITICAL
    message TEXT NOT NULL,
    traceback TEXT
);

CREATE INDEX IF NOT EXISTS idx_errors_ts ON errors(timestamp);
"""


class PaperTraderState:
    """SQLite-backed persistent state for the paper trader."""

    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)  # autocommit
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ---- Bot state (key-value) ----
    def get_state(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            if row is None:
                return default
            return json.loads(row["value"])

    def set_state(self, key: str, value: Any):
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), ts),
            )

    def get_all_state(self) -> dict:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM bot_state").fetchall()
            return {r["key"]: json.loads(r["value"]) for r in rows}

    # ---- Fills ----
    def record_fill(self, fill: dict):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fills (
                    timestamp, action, price, base_size, quote_size, fee_usd, reason,
                    anchor_before, anchor_after, cash_after, base_after, equity_after
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill["timestamp"], fill["action"], fill["price"],
                    fill["base_size"], fill["quote_size"], fill["fee_usd"],
                    fill.get("reason"),
                    fill.get("anchor_before"), fill.get("anchor_after"),
                    fill.get("cash_after"), fill.get("base_after"),
                    fill.get("equity_after"),
                ),
            )

    def list_fills(self, limit: int = 500) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM fills ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def count_fills(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM fills").fetchone()
            return row["n"]

    # ---- Equity points ----
    def record_equity(self, point: dict):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO equity_points (
                    timestamp, price, cash, base_size, base_value_usd, equity_usd, anchor
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    point["timestamp"], point["price"], point["cash"],
                    point["base_size"], point["base_value_usd"],
                    point["equity_usd"], point.get("anchor"),
                ),
            )

    def list_equity(self, limit: int = 5000) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM equity_points ORDER BY timestamp ASC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def last_equity_timestamp(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT timestamp FROM equity_points ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
            return row["timestamp"] if row else None

    # ---- Errors ----
    def record_error(self, severity: str, message: str, traceback_str: Optional[str] = None):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO errors (severity, message, traceback) VALUES (?, ?, ?)",
                (severity, message, traceback_str),
            )

    def list_errors(self, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM errors ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
