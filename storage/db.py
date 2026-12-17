import json
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol TEXT NOT NULL,
  ts INTEGER NOT NULL,
  period TEXT NOT NULL,
  global_ratio REAL,
  top_account_ratio REAL,
  top_position_ratio REAL,
  funding REAL,
  open_interest REAL,
  price REAL,
  UNIQUE(symbol, ts, period)
);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol TEXT NOT NULL,
  direction TEXT NOT NULL,
  regime TEXT NOT NULL,
  ts INTEGER NOT NULL,
  score INTEGER NOT NULL,
  dedup_key TEXT UNIQUE,
  payload TEXT
);
CREATE TABLE IF NOT EXISTS journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_id INTEGER NOT NULL,
  symbol TEXT NOT NULL,
  direction TEXT NOT NULL,
  horizon TEXT NOT NULL,
  entry_price REAL,
  exit_price REAL,
  fwd_return REAL,
  due_ts INTEGER,
  resolved INTEGER DEFAULT 0,
  UNIQUE(signal_id, horizon)
);
"""


class Storage:
    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.db_path)
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def save_metric(self, symbol, ts, period, **kw):
        with self.conn() as c:
            c.execute(
                """INSERT OR IGNORE INTO metrics
                (symbol, ts, period, global_ratio, top_account_ratio, top_position_ratio,
                 funding, open_interest, price)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (symbol, ts, period, kw.get("global_ratio"), kw.get("top_account_ratio"),
                 kw.get("top_position_ratio"), kw.get("funding"),
                 kw.get("open_interest"), kw.get("price")),
            )

    def recent_divergence(self, symbol, period, limit):
        with self.conn() as c:
            rows = c.execute(
                """SELECT global_ratio, top_position_ratio FROM metrics
                WHERE symbol=? AND period=? AND top_position_ratio IS NOT NULL
                ORDER BY ts DESC LIMIT ?""",
                (symbol, period, limit),
            ).fetchall()
        return list(reversed(rows))

    def save_signal(self, symbol, direction, regime, ts, score, payload, bucket_seconds=21600):
        dedup = f"{symbol}:{direction}:{regime}:{int(ts) // int(bucket_seconds)}"
        with self.conn() as c:
            cur = c.execute(
                """INSERT OR IGNORE INTO signals
                (symbol, direction, regime, ts, score, dedup_key, payload)
                VALUES (?,?,?,?,?,?,?)""",
                (symbol, direction, regime, ts, score, dedup, json.dumps(payload)),
            )
            return cur.lastrowid if cur.rowcount else None

    def last_signal(self, symbol):
        with self.conn() as c:
            row = c.execute(
                "SELECT direction, ts FROM signals WHERE symbol=? ORDER BY ts DESC LIMIT 1",
                (symbol,),
            ).fetchone()
        return row

    def add_journal(self, signal_id, symbol, direction, horizon, entry_price, due_ts):
        with self.conn() as c:
            c.execute(
                """INSERT OR IGNORE INTO journal
                (signal_id, symbol, direction, horizon, entry_price, due_ts)
                VALUES (?,?,?,?,?,?)""",
                (signal_id, symbol, direction, horizon, entry_price, due_ts),
            )

    def due_journal(self, now):
        with self.conn() as c:
            return c.execute(
                """SELECT id, symbol, direction, horizon, entry_price
                FROM journal WHERE resolved=0 AND due_ts<=?""",
                (now,),
            ).fetchall()

    def resolve_journal(self, row_id, exit_price, fwd_return):
        with self.conn() as c:
            c.execute(
                "UPDATE journal SET exit_price=?, fwd_return=?, resolved=1 WHERE id=?",
                (exit_price, fwd_return, row_id),
            )

    def journal_stats(self):
        with self.conn() as c:
            return c.execute(
                """SELECT horizon, COUNT(*), AVG(fwd_return)
                FROM journal WHERE resolved=1 GROUP BY horizon"""
            ).fetchall()
