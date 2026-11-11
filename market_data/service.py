from __future__ import annotations

import logging
import math
import os
import queue
import random
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import btc_quant_core as core

from config import account_venue, configure_environment

from ml import ResidualProbabilityModel
from storage import Database

from .models import MarketInfo, MetricView, PriceTick
from .polymarket import (
    CLOBMarketStream, discover_btc_market, fetch_book, fetch_event,
    fetch_website_prices, resolved_winner,
)
from .reference import PolymarketReferenceStream, PolyBoltReferenceStream
from .polymarket_us import (
    USBookStream, discover_us_btc_market, fetch_us_update, parse_us_book, resolved_us_winner,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConnectionStatus:
    state: str = "stopped"
    error: str = ""
    updated_ms: int = 0


@dataclass(frozen=True)
class TerminalSnapshot:
    mode: str
    now_ms: int
    market: MarketInfo | None
    price: float | None
    price_source: str
    price_quality: str
    threshold: float | None
    threshold_source: str
    seconds_remaining: float
    analytic_probability: float | None
    monte_carlo: Any | None
    greeks: Any | None
    ml_probability: float | None
    ml_metadata: dict[str, Any]
    metrics: tuple[MetricView, ...]
    price_history: tuple[tuple[int, float], ...]
    probability_history: tuple[tuple[int, float], ...]
    up_book: Any
    down_book: Any
    recent_trades: tuple[tuple[int, str, str, float, float], ...]
    connections: dict[str, ConnectionStatus]
    price_latency_ms: int | None
    book_latency_ms: int | None
    calculation_latency_ms: int
    price_stale: bool
    book_stale: bool
    velocity_projection: Any | None = None


class MarketDataService:
    def __init__(
        self,
        mode: str = "demo",
        database_path: str = "data/terminal.db",
        model_path: str = "data/models/current.joblib",
        market_minutes: int = 15,
        venue: str | None = None,
    ) -> None:
        if mode not in ("demo", "live"):
            raise ValueError("mode must be demo or live")
        configure_environment()
        self.mode = mode
        self.venue = venue or account_venue()
        if market_minutes not in (5, 15):
            raise ValueError("market duration must be 5 or 15 minutes")
        self.market_minutes = market_minutes
        self.database = Database(database_path)
        self.model = ResidualProbabilityModel(model_path)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.update_event = threading.Event()
        self.market_change_event = threading.Event()
        self.record_queue: queue.Queue[tuple[str, tuple[Any, ...]]] = queue.Queue()
        self.window_seconds = 60
        self.market: MarketInfo | None = None
        self.threshold: float | None = None
        self.threshold_source = "unavailable"
        self.books = {"Up": core.OrderBook(), "Down": core.OrderBook()}
        self.token_outcome: dict[str, str] = {}
        self.histories: dict[str, deque[PriceTick]] = {
            "demo": deque(maxlen=36_000),
            "coinbase": deque(maxlen=36_000),
            "chainlink_spot": deque(maxlen=36_000),
            "chainlink_twap": deque(maxlen=36_000),
            "brti": deque(maxlen=36_000),
        }
        self.probability_history: deque[tuple[int, float]] = deque(maxlen=36_000)
        self.connections = {
            "market": ConnectionStatus(),
            "order_book": ConnectionStatus(),
            "price": ConnectionStatus(),
            "settlement": ConnectionStatus(),
            "chart": ConnectionStatus(),
        }
        self.snapshot_value = self._empty_snapshot()
        self.threads: list[threading.Thread] = []
        self.clob_stream: CLOBMarketStream | None = None
        self.us_book_stream: USBookStream | None = None
        self.public_reference_stream: PolymarketReferenceStream | None = None
        self.reference_stream: PolyBoltReferenceStream | None = None
        self.rng = random.Random(7)
        self.last_prediction_record_ms = 0
        self.last_book_record_ms = 0
        self.pending_resolutions: dict[str, MarketInfo] = {}
        self.recent_trades: deque[tuple[int, str, str, float, float]] = deque(maxlen=200)
        self.last_book_latency_ms: int | None = None

    def _empty_snapshot(self) -> TerminalSnapshot:
        empty_book = self.books["Up"].snapshot()
        return TerminalSnapshot(
            self.mode, round(time.time() * 1000), None, None, "unavailable", "unavailable",
            None, "unavailable", 0.0, None, None, None, None,
            {"status": "unavailable", "reason": self.model.error}, (), (), (),
            empty_book, self.books["Down"].snapshot(), (), dict(self.connections),
            None, None, 0, True, True,
        )

    def start(self) -> None:
        if self.threads:
            return
        self._start_thread(self._recorder_loop, "sqlite-recorder")
        self._start_thread(self._analytics_loop, "analytics")
        if self.mode == "demo":
            self._start_thread(self._demo_loop, "demo-feed")
        elif self.venue == "us":
            self._start_thread(self._us_market_loop, "polymarket-us")
        else:
            self.public_reference_stream = PolymarketReferenceStream(
                self._on_reference_tick,
                lambda state, error: self._set_connection("price", state, error),
            )
            self.public_reference_stream.start()
            credentials = (
                os.getenv("POLYMARKET_API_KEY"),
                os.getenv("POLYMARKET_API_SECRET"),
                os.getenv("POLYMARKET_API_PASSPHRASE"),
            )
            if all(credentials):
                self.reference_stream = PolyBoltReferenceStream(
                    credentials[0], credentials[1], credentials[2],
                    self._on_reference_tick,
                    lambda state, error: self._set_connection("settlement", state, error),
                )
                self.reference_stream.start()
            else:
                self._set_connection(
                    "settlement", "public feed",
                )
            self._start_thread(self._live_supervisor_loop, "market-supervisor")
            self._start_thread(self._website_price_loop, "polymarket-chart")

    def stop(self) -> None:
        self.stop_event.set()
        self.update_event.set()
        self.market_change_event.set()
        if self.clob_stream:
            self.clob_stream.stop()
        if self.us_book_stream:
            self.us_book_stream.stop()
        if self.public_reference_stream:
            self.public_reference_stream.stop()
        if self.reference_stream:
            self.reference_stream.stop()
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(timeout=3)
        self.threads.clear()
        self.database.close()

    def _start_thread(self, target, name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        self.threads.append(thread)
        thread.start()

    def _set_connection(self, name: str, state: str, error: str = "") -> None:
        with self.lock:
            self.connections[name] = ConnectionStatus(state, error, round(time.time() * 1000))
        if error:
            logger.warning("%s connection %s: %s", name, state, error)
        self.update_event.set()

    def _queue_record(self, method: str, *arguments: Any) -> None:
        self.record_queue.put_nowait((method, arguments))

    def _recorder_loop(self) -> None:
        while not self.stop_event.is_set() or not self.record_queue.empty():
            try:
                method, arguments = self.record_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                getattr(self.database, method)(*arguments)
            except Exception:
                logger.exception("database write failed: %s", method)
            finally:
                self.record_queue.task_done()

    def set_window(self, seconds: int) -> None:
        if seconds not in (1, 5, 10, 15, 30, 60, 120, 300):
            raise ValueError("unsupported analytics window")
        self.window_seconds = seconds
        self.update_event.set()

    def set_market_minutes(self, minutes: int) -> None:
        if minutes not in (5, 15):
            raise ValueError("market duration must be 5 or 15 minutes")
        with self.lock:
            if minutes == self.market_minutes:
                return
            if self.market and self.mode == "live":
                self.pending_resolutions[self.market.market_id] = self.market
            self.market_minutes = minutes
            self.market = None
            self.threshold = None
            self.threshold_source = "loading Polymarket Price to beat"
            self.token_outcome.clear()
            self.books["Up"].clear()
            self.books["Down"].clear()
            self.probability_history.clear()
            self.recent_trades.clear()
        self.market_change_event.set()
        self.update_event.set()

    def set_manual_threshold(self, value: float) -> None:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("threshold must be a positive finite number")
        with self.lock:
            if self.market is None:
                return
            self.threshold = value
            self.threshold_source = "manual user input"
            self.probability_history.clear()
            market_id = self.market.market_id
        self.database.set_manual_threshold(market_id, value)
        self.update_event.set()

    def reset_auto_threshold(self) -> None:
        with self.lock:
            if self.market is None:
                return
            market = self.market
            self.threshold = market.price_to_beat
            self.threshold_source = "Polymarket US Price to beat" if market.venue == "us" else "loading Polymarket Price to beat"
        self.database.set_manual_threshold(market.market_id, None)
        self.update_event.set()

    def _us_market_loop(self) -> None:
        last_discovery = 0.0
        last_resolution_check = 0.0
        backfilled_market = ""
        last_rest_book = 0.0
        rest_book_market = ""
        retry_delay = 0.0
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                with self.lock:
                    market = self.market
                    minutes = self.market_minutes
                if market is None or time.time() * 1000 >= market.end_ms or started - last_discovery >= 5:
                    discovered = discover_us_btc_market(minutes)
                    last_discovery = started
                    if minutes != self.market_minutes:
                        continue
                    if market is None or discovered.market_id != market.market_id:
                        if market:
                            self.pending_resolutions[market.market_id] = market
                        self._activate_market(discovered)
                    else:
                        with self.lock:
                            self.market = discovered
                            if self.threshold_source != "manual user input":
                                self.threshold = discovered.price_to_beat
                                self.threshold_source = "Polymarket US Price to beat"
                    market = discovered
                    self._set_connection("market", "connected")
                with self.lock:
                    history = self.histories["brti"]
                    since = (history[-1].source_timestamp_ms - 2_000
                             if backfilled_market == market.market_id and history else None)
                book_interval = 15 if self.us_book_stream and self.us_book_stream.connected else 1.25
                include_book = rest_book_market != market.market_id or started - last_rest_book >= book_interval
                if include_book:
                    last_rest_book, rest_book_market = started, market.market_id
                update = fetch_us_update(market, since, include_book=include_book)
                backfilled_market = market.market_id
                received_ms = round(time.time() * 1000)
                with self.lock:
                    if self.market is None or self.market.market_id != market.market_id:
                        continue
                    for timestamp, price in update["history"]:
                        self._append_tick("brti", PriceTick(
                            price, timestamp, received_ms, "Polymarket US · BRTI",
                            "observed settlement feed",
                        ))
                    if update["up_book"] is not None:
                        self._apply_book_snapshot("Up", update["up_book"])
                        self._apply_book_snapshot("Down", update["down_book"])
                for name in ("price", "order_book", "chart", "settlement"):
                    self._set_connection(name, "connected")
                self.update_event.set()
                if started - last_resolution_check >= 5:
                    self._check_us_resolutions()
                    last_resolution_check = started
                retry_delay = 0.0
            except Exception as exc:
                self._set_connection("market", "reconnecting", str(exc))
                code = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
                if code == 429:
                    retry_delay = min(30, max(2, retry_delay * 2))
            self.market_change_event.wait(max(retry_delay, 0.05, 0.5 - (time.monotonic() - started)))
            self.market_change_event.clear()

    def _check_us_resolutions(self) -> None:
        for market_id, market in list(self.pending_resolutions.items()):
            try:
                winner = resolved_us_winner(market)
                if winner:
                    self._queue_record("set_outcome", market_id, winner == "Up")
                    self._queue_record("settle_market", market_id, winner)
                    del self.pending_resolutions[market_id]
            except Exception:
                continue

    def snapshot(self) -> TerminalSnapshot:
        with self.lock:
            return self.snapshot_value

    def order_book(self, outcome: str) -> core.OrderBook:
        return self.books[outcome]

    def _make_demo_market(self, now_ms: int, threshold: float) -> MarketInfo:
        duration_ms = self.market_minutes * 60_000
        start_ms = now_ms // duration_ms * duration_ms
        return MarketInfo(
            f"demo-{start_ms}", f"demo-{start_ms}", f"demo-btc-{self.market_minutes}m-{start_ms}",
            "DEMO Bitcoin Up or Down — simulated", "demo-condition", ("Up", "Down"),
            ("demo-up", "demo-down"), start_ms, start_ms + duration_ms,
            "simulated 60-second BTC/USD TWAP", "Demo: UP if final simulated price >= opening price.",
            0.07, 10_000.0, 0.0, False, "simulated", 60, True,
        )

    def _demo_loop(self) -> None:
        price = 70_000.0
        while not self.stop_event.is_set():
            now_ms = round(time.time() * 1000)
            with self.lock:
                if self.market is None or now_ms >= self.market.end_ms:
                    if self.market is not None and self.threshold is not None:
                        winner = "Up" if price >= self.threshold else "Down"
                        self.database.set_outcome(self.market.market_id, winner == "Up")
                        self.database.settle_market(self.market.market_id, winner)
                    self.market = self._make_demo_market(now_ms, price)
                    self.threshold = price
                    self.threshold_source = "simulated opening price"
                    self.token_outcome = {"demo-up": "Up", "demo-down": "Down"}
                    self._queue_record("record_market", self.market)
                market = self.market
            price += self.rng.gauss(0.0, 1.8)
            tick = PriceTick(price, now_ms, now_ms, "simulated BTC/USD", "simulated")
            self._append_tick("demo", tick)
            remaining = max(0.0, (market.end_ms - now_ms) / 1000)
            probability = core.gbm_up_probability(price, self.threshold, remaining, 0.55)
            up_mid = min(max(probability, 0.02), 0.98)
            self._set_demo_book("Up", up_mid, now_ms)
            self._set_demo_book("Down", 1.0 - up_mid, now_ms)
            if self.rng.random() < 0.12:
                outcome = "Up" if self.rng.random() < 0.5 else "Down"
                book = self.books[outcome].snapshot(1)
                side = "BUY" if self.rng.random() < 0.5 else "SELL"
                trade_price = book.best_ask if side == "BUY" else book.best_bid
                size = self.rng.uniform(5, 50)
                self.books[outcome].record_trade(side == "BUY", size)
                with self.lock:
                    self.recent_trades.append((now_ms, outcome, side, trade_price, size))
            self._set_connection("market", "connected")
            self._set_connection("order_book", "connected")
            self._set_connection("price", "connected")
            self._set_connection("settlement", "simulated")
            self.update_event.set()
            self.stop_event.wait(0.1)

    def _set_demo_book(self, outcome: str, midpoint: float, timestamp_ms: int) -> None:
        best_bid = math.floor((midpoint - 0.005) * 100) / 100
        best_ask = math.ceil((midpoint + 0.005) * 100) / 100
        bids = [core.Level(max(0.01, best_bid - level * 0.01), 100.0 + 20 * level)
                for level in range(10)]
        asks = [core.Level(min(0.99, best_ask + level * 0.01), 100.0 + 20 * level)
                for level in range(10)]
        self.books[outcome].set_snapshot(bids, asks, timestamp_ms)

    def _append_tick(self, history: str, tick: PriceTick) -> None:
        with self.lock:
            series = self.histories[history]
            if series and tick.source_timestamp_ms < series[-1].source_timestamp_ms:
                return
            if series and tick.source_timestamp_ms == series[-1].source_timestamp_ms:
                if tick.price == series[-1].price:
                    return
                series.pop()
            series.append(tick)
            market = self.market
        if market:
            self._queue_record("record_price", market.market_id, tick)
        self.update_event.set()

    def _on_coinbase_tick(self, tick: PriceTick) -> None:
        self._append_tick("coinbase", tick)

    def _on_reference_tick(self, channel: str, tick: PriceTick) -> None:
        history = "chainlink_twap" if channel.endswith("twap") else "chainlink_spot"
        self._append_tick(history, tick)
        if history != "chainlink_twap":
            return
        with self.lock:
            if (self.market and tick.source_timestamp_ms == self.market.start_ms
                    and self.threshold is None):
                self.threshold = tick.price
                self.threshold_source = "Chainlink BTC/USD TWAP 60s opening observation"
        self.update_event.set()

    def _live_supervisor_loop(self) -> None:
        while not self.stop_event.is_set():
            wait_seconds = 1.0
            try:
                minutes = self.market_minutes
                market = discover_btc_market(minutes)
                if minutes != self.market_minutes:
                    continue
                self._set_connection("market", "connected")
                with self.lock:
                    changed = self.market is None or self.market.market_id != market.market_id
                if changed:
                    with self.lock:
                        previous = self.market
                    if previous:
                        self.pending_resolutions[previous.market_id] = previous
                    self._activate_market(market)
                self._check_resolutions()
                remaining = (market.end_ms - round(time.time() * 1000)) / 1000
                wait_seconds = max(0.05, min(2.0, remaining - 1.0))
            except Exception as exc:
                self._set_connection("market", "reconnecting", str(exc))
                wait_seconds = 0.25
            self.market_change_event.wait(wait_seconds)
            self.market_change_event.clear()

    def _website_price_loop(self) -> None:
        while not self.stop_event.is_set():
            with self.lock:
                market = self.market
            if market is not None:
                try:
                    threshold, points = fetch_website_prices(market)
                    self._apply_website_prices(market, threshold, points)
                    self._set_connection("chart", "connected")
                    self.update_event.set()
                except Exception as exc:
                    self._set_connection("chart", "reconnecting", str(exc))
            self.stop_event.wait(1.0)

    def _apply_website_prices(
        self, market: MarketInfo, threshold: float | None, points: list[dict[str, Any]],
    ) -> None:
        received_ms = round(time.time() * 1000)
        with self.lock:
            if self.market is None or self.market.market_id != market.market_id:
                return
            if (threshold is not None and math.isfinite(threshold) and threshold > 0
                    and self.threshold_source != "manual user input"):
                self.threshold = threshold
                self.threshold_source = "Polymarket Price to beat"
            existing = {tick.source_timestamp_ms: tick for tick in self.histories["chainlink_twap"]}
            for point in points:
                timestamp = int(point["timestamp"])
                value = float(point["value"])
                if (market.start_ms <= timestamp <= min(market.end_ms, received_ms)
                        and math.isfinite(value) and value > 0):
                    existing.setdefault(timestamp, PriceTick(
                        value, timestamp, received_ms,
                        "Polymarket Chainlink TWAP 60s", "observed settlement feed",
                    ))
            self.histories["chainlink_twap"] = deque(
                sorted(existing.values(), key=lambda tick: tick.source_timestamp_ms)[-36_000:],
                maxlen=36_000,
            )
        self.update_event.set()

    def _check_resolutions(self) -> None:
        for market_id, market in list(self.pending_resolutions.items()):
            try:
                winner = resolved_winner(fetch_event(market.slug))
                if winner in ("Up", "Down"):
                    self._queue_record("set_outcome", market_id, winner == "Up")
                    self._queue_record("settle_market", market_id, winner)
                    del self.pending_resolutions[market_id]
            except Exception as exc:
                logger.info("resolution pending for %s: %s", market.slug, exc)

    def _activate_market(self, market: MarketInfo) -> None:
        if self.clob_stream:
            self.clob_stream.stop()
        if self.us_book_stream:
            self.us_book_stream.stop()
        with self.lock:
            if market.end_ms - market.start_ms != self.market_minutes * 60_000:
                return
            self.market = market
            manual = self.database.manual_threshold(market.market_id)
            self.threshold = manual if manual is not None else market.price_to_beat
            self.threshold_source = ("manual user input" if manual is not None else
                                     "Polymarket US Price to beat" if market.venue == "us" else
                                     "loading Polymarket Price to beat")
            self.token_outcome = dict(zip(market.token_ids, market.outcomes, strict=True))
            self.books["Up"].clear()
            self.books["Down"].clear()
            self.probability_history.clear()
            self.recent_trades.clear()
        self._queue_record("record_market", market)
        if market.venue == "us":
            self.us_book_stream = USBookStream(
                market, self._on_us_book,
                lambda state, error: self._set_connection("US stream", state, error),
            )
            self.us_book_stream.start()
            self.update_event.set()
            return
        for outcome, token_id in zip(market.outcomes, market.token_ids, strict=True):
            try:
                book = fetch_book(token_id)
                with self.lock:
                    if self.market is None or self.market.market_id != market.market_id:
                        return
                    self._apply_book_snapshot(outcome, book)
            except Exception as exc:
                self._set_connection("order_book", "reconnecting", str(exc))
        with self.lock:
            if self.market is None or self.market.market_id != market.market_id:
                return
            self.clob_stream = CLOBMarketStream(
                market.token_ids,
                self._on_clob_event,
                lambda state, error: self._set_connection("order_book", state, error),
            )
            self.clob_stream.start()
            for tick in self.histories["chainlink_twap"]:
                if tick.source_timestamp_ms == market.start_ms:
                    self.threshold = tick.price
                    self.threshold_source = "Chainlink BTC/USD TWAP 60s opening observation"
                    break
        self.update_event.set()

    def _apply_book_snapshot(self, outcome: str, payload: dict[str, Any]) -> None:
        bids = [core.Level(float(level["price"]), float(level["size"])) for level in payload.get("bids", [])]
        asks = [core.Level(float(level["price"]), float(level["size"])) for level in payload.get("asks", [])]
        timestamp = int(payload.get("timestamp") or time.time() * 1000)
        if timestamp < self.books[outcome].snapshot(1).timestamp_ms:
            return
        self.books[outcome].set_snapshot(bids, asks, timestamp)
        self.last_book_latency_ms = round(time.time() * 1000) - timestamp
        self.update_event.set()

    def _on_us_book(self, market: MarketInfo, payload: dict[str, Any]) -> None:
        with self.lock:
            if self.market is None or self.market.market_id != market.market_id:
                return
            up, down = parse_us_book(payload)
            self._apply_book_snapshot("Up", up)
            self._apply_book_snapshot("Down", down)

    def _on_clob_event(self, event: dict[str, Any]) -> None:
        receive_ms = round(time.time() * 1000)
        event_type = event.get("event_type") or event.get("type")
        payload = event.get("payload", event)
        event_timestamp = int(
            payload.get("timestamp") or event.get("timestamp") or receive_ms
        )
        changed = False
        if event_type == "book":
            token = str(payload.get("asset_id") or payload.get("assetId"))
            outcome = self.token_outcome.get(token)
            if outcome:
                self._apply_book_snapshot(outcome, payload)
                changed = True
        elif event_type == "price_change":
            changes = payload.get("price_changes") or payload.get("changes") or []
            timestamp = int(payload.get("timestamp") or event.get("timestamp") or time.time() * 1000)
            for change in changes:
                token = str(change.get("asset_id") or change.get("assetId"))
                outcome = self.token_outcome.get(token)
                if outcome:
                    side = str(change.get("side", "")).upper()
                    self.books[outcome].apply_update(
                        side in ("BUY", "BID"), float(change["price"]), float(change["size"]), timestamp
                    )
                    changed = True
        elif event_type == "last_trade_price":
            token = str(payload.get("asset_id") or payload.get("assetId"))
            outcome = self.token_outcome.get(token)
            if outcome and payload.get("size") is not None:
                side = str(payload.get("side", "BUY")).upper()
                size = float(payload["size"])
                price = float(payload.get("price") or payload.get("last_trade_price") or 0.0)
                timestamp = int(payload.get("timestamp") or event.get("timestamp") or time.time() * 1000)
                self.books[outcome].record_trade(side == "BUY", size)
                with self.lock:
                    self.recent_trades.append((timestamp, outcome, side, price, size))
                changed = True
        elif event_type == "market_resolved":
            winner = payload.get("winning_outcome") or payload.get("winningOutcome")
            with self.lock:
                market = self.market
            if market and winner in ("Up", "Down"):
                self._queue_record("set_outcome", market.market_id, winner == "Up")
                self._queue_record("settle_market", market.market_id, winner)
                changed = True
        if changed:
            self.last_book_latency_ms = receive_ms - event_timestamp
            self.update_event.set()

    def _selected_history(self) -> tuple[list[PriceTick], str, str]:
        if not self.market:
            return [], "Polymarket", "loading"
        if self.mode == "live" and not self.market.settlement_supported:
            return [], "Polymarket", "unsupported reference feed"
        key = "demo" if self.mode == "demo" else "brti" if self.market.venue == "us" else "chainlink_twap"
        history = [tick for tick in self.histories[key]
                   if self.market.start_ms <= tick.source_timestamp_ms <= self.market.end_ms]
        source = ("simulated BTC/USD" if self.mode == "demo" else
                  "Polymarket US · BRTI" if self.market.venue == "us" else
                  "Polymarket · Chainlink TWAP 60s")
        return history, source, "simulated" if self.mode == "demo" else "observed settlement feed"

    @staticmethod
    def _metric(traces: list[MetricView], name: str, default: float = 0.0) -> float:
        return next((trace.value for trace in traces if trace.name == name), default)

    def _analytics_loop(self) -> None:
        monte_carlo = None
        monte_carlo_key = None
        monte_carlo_ms = 0
        while not self.stop_event.is_set():
            self.update_event.wait(0.05)
            self.update_event.clear()
            calculation_started = time.perf_counter_ns()
            try:
                now_ms = round(time.time() * 1000)
                with self.lock:
                    market = self.market
                    threshold = self.threshold
                    threshold_source = self.threshold_source
                    history, source, quality = self._selected_history()
                    connections = dict(self.connections)
                    recent_trades = tuple(self.recent_trades)
                    up_book = self.books["Up"].snapshot(10)
                    down_book = self.books["Down"].snapshot(10)
                cutoff = now_ms - self.window_seconds * 1000
                window = [tick for tick in history if tick.source_timestamp_ms >= cutoff]
                metrics: list[MetricView] = []
                analytic_probability = None
                display_monte_carlo = None
                greeks = None
                ml_probability = None
                ml_metadata: dict[str, Any] = {"status": "unavailable", "reason": self.model.error}
                price = history[-1].price if history else None
                price_history = tuple((tick.source_timestamp_ms, tick.price) for tick in history)
                seconds_remaining = max(0.0, (market.end_ms - now_ms) / 1000) if market else 0.0
                projection, projection_metrics = self._crossing_projection(
                    history, threshold, seconds_remaining, now_ms, source,
                )

                if len(window) >= 4:
                    samples = [core.Sample(tick.price, tick.source_timestamp_ms / 1000) for tick in window]
                    metrics = [MetricView.from_cpp(item) for item in core.analyze(samples, source, quality)]
                volatility = max(self._metric(metrics, "Realized Volatility") / 100.0, 1e-9)

                if (price is not None and threshold is not None and market is not None
                        and market.settlement_supported
                        and now_ms - history[-1].source_timestamp_ms <= 15_000):
                    probability_quality = quality
                    if market.settlement_kind in ("chainlink_twap", "cf_benchmarks_twap"):
                        probability_quality = "approximate: GBM terminal proxy for final 60-second TWAP"
                    trace = MetricView.from_cpp(core.probability_trace(
                        price, threshold, seconds_remaining, volatility, 0.0,
                        history[-1].source_timestamp_ms, source + " + " + threshold_source,
                        probability_quality,
                    ))
                    metrics.append(trace)
                    analytic_probability = trace.value / 100.0
                    greeks = core.probability_greeks(
                        price, threshold, seconds_remaining, volatility, 0.0
                    )
                    monte_carlo = core.monte_carlo_gbm(
                        price, threshold, seconds_remaining, volatility, 0.0, 5_000, 30, 7
                    ) if (
                        monte_carlo is None
                        or monte_carlo_key != (market.market_id, threshold)
                        or now_ms - monte_carlo_ms >= 1_000
                    ) else monte_carlo
                    if monte_carlo_key != (market.market_id, threshold) or now_ms - monte_carlo_ms >= 1_000:
                        monte_carlo_key = (market.market_id, threshold)
                        monte_carlo_ms = now_ms
                    display_monte_carlo = monte_carlo
                    if (not self.probability_history
                            or now_ms - self.probability_history[-1][0] >= 25):
                        self.probability_history.append((now_ms, analytic_probability))
                    metrics.extend(self._probability_views(
                        now_ms, source, quality, monte_carlo, greeks
                    ))
                    features = self._features(
                        metrics, analytic_probability, price, threshold, seconds_remaining,
                        up_book, market.liquidity,
                    )
                    ml_probability, ml_metadata = self.model.predict(features)
                    if ml_probability is not None:
                        metrics.append(MetricView(
                            "ML UP Probability", ml_probability * 100, "%", "sigmoid(baseline_logit + LightGBM_residual)",
                            tuple((name, value) for name, value in features.items()), "current snapshot",
                            history[-1].source_timestamp_ms, now_ms, "trained LightGBM artifact", "",
                            quality, model_version=self.model.version,
                        ))
                    if market and now_ms - self.last_prediction_record_ms >= 1_000:
                        self._queue_record(
                            "record_prediction", market.market_id, now_ms, analytic_probability,
                            display_monte_carlo.probability_up if display_monte_carlo else None,
                            ml_probability, self.model.version, features,
                        )
                        self.last_prediction_record_ms = now_ms

                metrics.extend(self._book_views(now_ms, up_book, down_book))
                metrics.extend(projection_metrics)
                if market and now_ms - self.last_book_record_ms >= 1_000:
                    if up_book.timestamp_ms:
                        self._queue_record(
                            "record_book", market.market_id, "Up", up_book, self.mode == "live"
                        )
                    if down_book.timestamp_ms:
                        self._queue_record(
                            "record_book", market.market_id, "Down", down_book, self.mode == "live"
                        )
                    self.last_book_record_ms = now_ms

                price_stale = not history or now_ms - history[-1].source_timestamp_ms > 15_000
                book_timestamp = min(
                    value for value in (up_book.timestamp_ms, down_book.timestamp_ms) if value
                ) if up_book.timestamp_ms or down_book.timestamp_ms else 0
                book_stale = not book_timestamp or now_ms - book_timestamp > 10_000
                price_latency_ms = history[-1].latency_ms if history else None
                book_latency_ms = self.last_book_latency_ms
                calculation_latency_ms = round(
                    (time.perf_counter_ns() - calculation_started) / 1_000_000
                )
                snapshot_ms = round(time.time() * 1000)
                snapshot = TerminalSnapshot(
                    self.mode, snapshot_ms, market, price, source, quality, threshold, threshold_source,
                    seconds_remaining, analytic_probability, display_monte_carlo, greeks,
                    ml_probability, ml_metadata, tuple(metrics), price_history,
                    tuple(self.probability_history), up_book, down_book,
                    recent_trades, connections,
                    price_latency_ms, book_latency_ms, calculation_latency_ms,
                    price_stale, book_stale, projection,
                )
                with self.lock:
                    if self.market != market or self.threshold != threshold:
                        continue
                    self.snapshot_value = snapshot
            except Exception as exc:
                self._set_connection("market", "error", str(exc))
                logger.exception("analytics update failed")

    @staticmethod
    def _crossing_projection(
        history: list[PriceTick], threshold: float | None, remaining: float,
        now_ms: int, source: str,
    ) -> tuple[Any | None, list[MetricView]]:
        if not history or threshold is None or remaining <= 0:
            return None, []
        latest = history[-1]
        if now_ms - latest.source_timestamp_ms > 3_000:
            return None, []
        start = len(history) - 1
        cutoff = latest.source_timestamp_ms - 3_000
        while start > 0 and history[start].source_timestamp_ms > cutoff:
            start -= 1
        samples = [core.Sample(tick.price, tick.source_timestamp_ms / 1000)
                   for tick in history[start:]]
        try:
            projection = core.project_velocity_crossing(samples, threshold, remaining)
        except ValueError:
            return None, []
        inputs = (
            ("window_start_price", projection.window_start_price),
            ("current_price", projection.current_price),
            ("threshold", threshold), ("seconds_remaining", remaining),
            ("window_seconds", projection.window_seconds),
            ("average_velocity", projection.average_velocity),
            ("feed_age_ms", float(now_ms - latest.source_timestamp_ms)),
        )
        common = (inputs, "last exact 3 seconds", latest.source_timestamp_ms, now_ms,
                  source, "constant velocity; crossing the target is separate from TWAP settlement",
                  "straight-line estimate")
        return projection, [
            MetricView("3s Average Velocity", projection.average_velocity, "USD/s",
                       "(current_price - interpolated_price_3_seconds_ago) / 3", *common),
            MetricView("3s Projected Expiry Price", projection.projected_price, "USD",
                       "current_price + average_velocity * seconds_remaining", *common),
            MetricView("3s Time to Beat", projection.seconds_to_cross, "seconds",
                       "(threshold - current_price) / average_velocity; only toward the target", *common),
        ]

    @staticmethod
    def _probability_views(
        now_ms: int, source: str, quality: str, simulation: Any, greeks: Any,
    ) -> list[MetricView]:
        if simulation is None or greeks is None:
            return []
        common = ("to settlement", now_ms, now_ms, source, "GBM baseline", quality)
        return [
            MetricView("Monte Carlo UP Probability", simulation.probability_up * 100, "%",
                       "winning_paths / paths", (("paths", float(simulation.paths)),
                       ("seed", float(simulation.seed))), *common),
            MetricView("Probability Delta", greeks.delta, "probability/USD",
                       "dP(UP)/dSpot", (), *common),
            MetricView("Probability Gamma", greeks.gamma, "probability/USD^2",
                       "d²P(UP)/dSpot²", (), *common),
            MetricView("Probability Vega", greeks.vega, "probability/1.0 volatility",
                       "dP(UP)/dAnnualVolatility", (), *common),
            MetricView("Remaining-Time Sensitivity", greeks.remaining_time_sensitivity,
                       "probability/second", "dP(UP)/dRemainingSecond", (), *common),
        ]

    @staticmethod
    def _book_views(now_ms: int, up: Any, down: Any) -> list[MetricView]:
        result = []
        for outcome, book in (("UP", up), ("DOWN", down)):
            values = (
                ("Best Bid", book.best_bid, "USDC/share", "max(bid prices)"),
                ("Best Ask", book.best_ask, "USDC/share", "min(ask prices)"),
                ("Spread", book.spread, "USDC/share", "best_ask - best_bid"),
                ("Book Imbalance", book.imbalance, "ratio", "(bid_depth - ask_depth) / total_depth"),
                ("Microprice", book.microprice, "USDC/share", "size-weighted top-of-book price"),
                ("Trade Flow Imbalance", book.trade_flow_imbalance, "ratio", "(aggressive_buy - aggressive_sell) / total"),
            )
            for name, value, units, formula in values:
                if math.isfinite(value):
                    result.append(MetricView(
                        f"{outcome} {name}", value, units, formula,
                        (("bid_depth", book.bid_depth), ("ask_depth", book.ask_depth)),
                        "10 levels", book.timestamp_ms, now_ms, "Polymarket CLOB",
                        "execution values use displayed depth", "observed" if book.timestamp_ms else "unavailable",
                    ))
        return result

    @staticmethod
    def _features(
        metrics: list[MetricView], baseline: float, price: float, threshold: float,
        seconds_remaining: float, up_book: Any, liquidity: float,
    ) -> dict[str, float]:
        values = {metric.name: metric.value for metric in metrics}
        market_probability = up_book.midpoint if math.isfinite(up_book.midpoint) else baseline
        return {
            "baseline_probability": baseline,
            "distance_to_threshold": (price - threshold) / threshold,
            "seconds_remaining": seconds_remaining,
            "velocity": values.get("Velocity", 0.0),
            "acceleration": values.get("Acceleration", 0.0),
            "annualized_volatility": values.get("Realized Volatility", 0.0) / 100.0,
            "book_imbalance": up_book.imbalance,
            "trade_flow_imbalance": up_book.trade_flow_imbalance,
            "relative_spread": up_book.relative_spread if math.isfinite(up_book.relative_spread) else 0.0,
            "displayed_liquidity": liquidity,
            "price_zscore": values.get("Price Z-Score", 0.0),
            "market_implied_probability": market_probability,
        }
