from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from market_data.models import MarketInfo, PriceTick


class Database:
    def __init__(self, path: str | Path = "data/terminal.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self._create_schema()

    def _create_schema(self) -> None:
        with self.lock, self.connection:
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS markets (
                    market_id TEXT PRIMARY KEY,
                    slug TEXT NOT NULL,
                    title TEXT NOT NULL,
                    start_ms INTEGER NOT NULL,
                    end_ms INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS price_ticks (
                    id INTEGER PRIMARY KEY,
                    market_id TEXT NOT NULL,
                    source_timestamp_ms INTEGER NOT NULL,
                    receive_timestamp_ms INTEGER NOT NULL,
                    price REAL NOT NULL,
                    source TEXT NOT NULL,
                    quality TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS price_ticks_market_time
                    ON price_ticks(market_id, source_timestamp_ms);
                CREATE TABLE IF NOT EXISTS book_snapshots (
                    id INTEGER PRIMARY KEY,
                    market_id TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    bids_json TEXT NOT NULL,
                    asks_json TEXT NOT NULL,
                    observed INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS books_market_time
                    ON book_snapshots(market_id, timestamp_ms);
                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY,
                    market_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    baseline_probability REAL,
                    monte_carlo_probability REAL,
                    ml_probability REAL,
                    model_version TEXT,
                    features_json TEXT NOT NULL,
                    outcome INTEGER
                );
                CREATE INDEX IF NOT EXISTS predictions_market_time
                    ON predictions(market_id, timestamp_ms);
                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY,
                    market_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    fee REAL NOT NULL,
                    status TEXT NOT NULL,
                    settlement_value REAL,
                    pnl REAL,
                    mode TEXT NOT NULL DEFAULT 'paper'
                );
                CREATE TABLE IF NOT EXISTS live_orders (
                    id INTEGER PRIMARY KEY,
                    market_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    order_id TEXT,
                    status TEXT NOT NULL,
                    response_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manual_thresholds (
                    market_id TEXT PRIMARY KEY,
                    price REAL NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self.lock:
            self.connection.close()

    def record_market(self, market: MarketInfo) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                "INSERT OR REPLACE INTO markets VALUES (?, ?, ?, ?, ?, ?)",
                (market.market_id, market.slug, market.title, market.start_ms, market.end_ms,
                 json.dumps(asdict(market), separators=(",", ":"))),
            )

    def manual_threshold(self, market_id: str) -> float | None:
        with self.lock:
            row = self.connection.execute(
                "SELECT price FROM manual_thresholds WHERE market_id=?", (market_id,),
            ).fetchone()
        return float(row[0]) if row else None

    def set_manual_threshold(self, market_id: str, price: float | None) -> None:
        with self.lock, self.connection:
            if price is None:
                self.connection.execute("DELETE FROM manual_thresholds WHERE market_id=?", (market_id,))
            else:
                self.connection.execute(
                    "INSERT OR REPLACE INTO manual_thresholds VALUES (?, ?)", (market_id, price),
                )

    def record_price(self, market_id: str, tick: PriceTick) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                """INSERT INTO price_ticks
                   (market_id, source_timestamp_ms, receive_timestamp_ms, price, source, quality)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (market_id, tick.source_timestamp_ms, tick.receive_timestamp_ms,
                 tick.price, tick.source, tick.quality),
            )

    def record_book(self, market_id: str, outcome: str, snapshot: Any, observed: bool = True) -> None:
        bids = [[level.price, level.size] for level in snapshot.bids]
        asks = [[level.price, level.size] for level in snapshot.asks]
        with self.lock, self.connection:
            self.connection.execute(
                """INSERT INTO book_snapshots
                   (market_id, outcome, timestamp_ms, bids_json, asks_json, observed)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (market_id, outcome, snapshot.timestamp_ms, json.dumps(bids), json.dumps(asks),
                 int(observed)),
            )

    def record_prediction(
        self,
        market_id: str,
        timestamp_ms: int,
        baseline: float | None,
        monte_carlo: float | None,
        ml_probability: float | None,
        model_version: str | None,
        features: dict[str, float],
    ) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                """INSERT INTO predictions
                   (market_id, timestamp_ms, baseline_probability, monte_carlo_probability,
                    ml_probability, model_version, features_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (market_id, timestamp_ms, baseline, monte_carlo, ml_probability, model_version,
                 json.dumps(features, separators=(",", ":"))),
            )

    def set_outcome(self, market_id: str, outcome_up: bool) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                "UPDATE predictions SET outcome=? WHERE market_id=?",
                (int(outcome_up), market_id),
            )

    def add_paper_trade(
        self, market_id: str, outcome: str, side: str, quantity: float,
        price: float, fee: float, timestamp_ms: int | None = None,
    ) -> int:
        timestamp_ms = round(time.time() * 1000) if timestamp_ms is None else timestamp_ms
        with self.lock, self.connection:
            cursor = self.connection.execute(
                """INSERT INTO paper_trades
                   (market_id, timestamp_ms, outcome, side, quantity, price, fee, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'open')""",
                (market_id, timestamp_ms, outcome, side, quantity, price, fee),
            )
            return int(cursor.lastrowid)

    def settle_market(self, market_id: str, winning_outcome: str) -> None:
        with self.lock, self.connection:
            rows = self.connection.execute(
                "SELECT * FROM paper_trades WHERE market_id=? AND status='open'", (market_id,)
            ).fetchall()
            for row in rows:
                value = 1.0 if row["outcome"] == winning_outcome else 0.0
                direction = 1.0 if row["side"] == "BUY" else -1.0
                pnl = direction * row["quantity"] * (value - row["price"]) - row["fee"]
                self.connection.execute(
                    "UPDATE paper_trades SET status='settled', settlement_value=?, pnl=? WHERE id=?",
                    (value, pnl, row["id"]),
                )

    def record_live_order(
        self, market_id: str, outcome: str, side: str, quantity: float,
        price: float, order_id: str, status: str, response: dict[str, Any],
    ) -> int:
        with self.lock, self.connection:
            cursor = self.connection.execute(
                """INSERT INTO live_orders
                   (market_id, timestamp_ms, outcome, side, quantity, price,
                    order_id, status, response_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (market_id, round(time.time() * 1000), outcome, side, quantity, price,
                 order_id, status, json.dumps(response, default=str, separators=(",", ":"))),
            )
            return int(cursor.lastrowid)

    def update_live_order(self, row_id: int, quantity: float, status: str, response: dict) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                "UPDATE live_orders SET quantity=?, status=?, response_json=? WHERE id=?",
                (quantity, status, json.dumps(response, default=str, separators=(",", ":")), row_id),
            )

    def market_ids(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.connection.execute(
                "SELECT market_id, slug, title, start_ms, end_ms FROM markets ORDER BY start_ms DESC"
            )]

    def paper_trades(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.connection.execute(
                "SELECT * FROM paper_trades ORDER BY timestamp_ms"
            )]

    def replay_rows(self, market_id: str) -> list[dict[str, Any]]:
        with self.lock:
            prices = [
                {"kind": "price", **dict(row)} for row in self.connection.execute(
                    "SELECT * FROM price_ticks WHERE market_id=? ORDER BY source_timestamp_ms",
                    (market_id,),
                )
            ]
            books = [
                {"kind": "book", **dict(row)} for row in self.connection.execute(
                    "SELECT * FROM book_snapshots WHERE market_id=? ORDER BY timestamp_ms", (market_id,)
                )
            ]
        for row in prices:
            row["timestamp_ms"] = row["source_timestamp_ms"]
        for row in books:
            row["bids"] = json.loads(row.pop("bids_json"))
            row["asks"] = json.loads(row.pop("asks_json"))
        return sorted(prices + books, key=lambda row: (row["timestamp_ms"], row["id"]))

    def prediction_dataset(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.connection.execute(
                """SELECT market_id, timestamp_ms, baseline_probability, features_json, outcome
                   FROM predictions WHERE outcome IS NOT NULL AND baseline_probability IS NOT NULL
                   ORDER BY timestamp_ms"""
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item.update(json.loads(item.pop("features_json")))
            result.append(item)
        return result

    def export_parquet(self, destination: str | Path) -> Path:
        import pandas as pd

        rows = self.prediction_dataset()
        if not rows:
            raise ValueError("no completed prediction rows to export")
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_parquet(destination, index=False)
        return destination
