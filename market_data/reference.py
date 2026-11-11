from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .models import PriceTick

COINBASE_WS = "wss://advanced-trade-ws.coinbase.com"
POLYBOLT_WS = "wss://ws-live-v2.polymarket.com/ws"
RTDS_WS = "wss://ws-live-data.polymarket.com"


def _iso_ms(value: str) -> int:
    return round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


class PolymarketReferenceStream:
    """The public TWAP stream used by Polymarket's crypto chart."""

    def __init__(self, on_tick, on_status) -> None:
        self.on_tick = on_tick
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.socket = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, name="polymarket-reference", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.socket is not None:
            self.socket.close()
        if self.thread:
            self.thread.join(timeout=3)

    def _emit_payload(self, payload: dict[str, Any]) -> None:
        if payload.get("symbol") not in (None, "btc/usd"):
            return
        received_ms = round(time.time() * 1000)
        for point in payload.get("data") or [payload]:
            timestamp = int(point["timestamp"])
            value = float(point["value"])
            self.on_tick("price.crypto.twap", PriceTick(
                value, timestamp, received_ms,
                "Polymarket Chainlink TWAP 60s", "observed settlement feed",
            ))

    def run(self) -> None:
        from websockets.sync.client import connect

        delay = 0.5
        while not self.stop_event.is_set():
            try:
                self.on_status("connecting", "")
                with connect(
                    RTDS_WS, compression=None, max_queue=32, open_timeout=5, close_timeout=1,
                ) as socket:
                    self.socket = socket
                    subscription = json.dumps({
                        "action": "subscribe",
                        "subscriptions": [{
                            "topic": "crypto_prices_twap_sixty", "type": "update",
                            "filters": json.dumps({"symbol": "btc/usd"}),
                        }],
                    })
                    socket.send(subscription)
                    next_ping = time.monotonic() + 5
                    last_price = time.monotonic()
                    delay = 0.5
                    while not self.stop_event.is_set():
                        if time.monotonic() >= next_ping:
                            socket.send("PING")
                            next_ping = time.monotonic() + 5
                        if time.monotonic() - last_price > 1.25:
                            socket.send(subscription)
                            last_price = time.monotonic()
                        try:
                            raw = socket.recv(timeout=0.25)
                        except TimeoutError:
                            continue
                        if not raw or raw == "PONG":
                            continue
                        if raw == "PING":
                            socket.send("PONG")
                            continue
                        event = json.loads(raw)
                        if event.get("topic") == "crypto_prices_twap_sixty":
                            self._emit_payload(event["payload"])
                            last_price = time.monotonic()
                            self.on_status("connected", "")
            except Exception as exc:
                if not self.stop_event.is_set():
                    self.on_status("reconnecting", str(exc))
                    self.stop_event.wait(delay)
                    delay = min(delay * 2, 5)
            finally:
                self.socket = None
        self.on_status("stopped", "")


class CoinbaseBTCStream:
    def __init__(
        self,
        on_tick: Callable[[PriceTick], None],
        on_status: Callable[[str, str], None],
    ) -> None:
        self.on_tick = on_tick
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, name="coinbase-btc", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    def run(self) -> None:
        from websockets.sync.client import connect

        delay = 1.0
        while not self.stop_event.is_set():
            try:
                self.on_status("connecting", "")
                with connect(
                    COINBASE_WS, open_timeout=10, close_timeout=2,
                    compression=None, max_queue=32,
                ) as socket:
                    socket.send(json.dumps({
                        "type": "subscribe",
                        "product_ids": ["BTC-USD"],
                        "channel": "ticker",
                    }))
                    self.on_status("connected", "")
                    delay = 1.0
                    while not self.stop_event.is_set():
                        try:
                            message = json.loads(socket.recv(timeout=2.0))
                        except TimeoutError:
                            continue
                        if message.get("channel") != "ticker":
                            continue
                        source_ms = _iso_ms(message["timestamp"])
                        for event in message.get("events", []):
                            for ticker in event.get("tickers", []):
                                if ticker.get("product_id") == "BTC-USD":
                                    self.on_tick(PriceTick(
                                        float(ticker["price"]), source_ms, round(time.time() * 1000),
                                        "Coinbase BTC-USD", "approximate settlement proxy",
                                    ))
            except Exception as exc:
                self.on_status("reconnecting", str(exc))
                self.stop_event.wait(delay)
                delay = min(delay * 2.0, 30.0)
        self.on_status("stopped", "")


class PolyBoltReferenceStream:
    def __init__(
        self,
        api_key: str,
        secret: str,
        passphrase: str,
        on_tick: Callable[[str, PriceTick], None],
        on_status: Callable[[str, str], None],
    ) -> None:
        self.credentials = (api_key, secret, passphrase)
        self.on_tick = on_tick
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, name="chainlink-reference", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _emit_payload(self, channel: str, payload: dict[str, Any]) -> None:
        receive_ms = round(time.time() * 1000)
        points = payload.get("data") or [payload]
        for point in points:
            if "value" not in point or "timestamp" not in point:
                continue
            timestamp = point["timestamp"]
            source_ms = _iso_ms(timestamp) if isinstance(timestamp, str) else int(timestamp)
            if source_ms < 1_000_000_000_000:
                source_ms *= 1_000
            source = "Chainlink BTC/USD TWAP 60s" if channel.endswith("twap") else "Chainlink BTC/USD"
            self.on_tick(channel, PriceTick(float(point["value"]), source_ms, receive_ms, source))

    def run(self) -> None:
        from websockets.sync.client import connect

        api_key, secret, passphrase = self.credentials
        delay = 1.0
        while not self.stop_event.is_set():
            try:
                self.on_status("connecting", "")
                with connect(
                    POLYBOLT_WS, open_timeout=10, close_timeout=2,
                    compression=None, max_queue=32,
                ) as socket:
                    socket.send(json.dumps({
                        "op": "auth",
                        "rid": "auth",
                        "auth": {"apiKey": api_key, "secret": secret, "passphrase": passphrase},
                    }))
                    response = json.loads(socket.recv(timeout=10.0))
                    if response.get("op") != "authed":
                        raise RuntimeError("PolyBolt authentication failed")
                    socket.send(json.dumps({
                        "op": "subscribe",
                        "rid": "prices",
                        "subscriptions": [
                            {"channel": "price.crypto", "filter": {"symbol": "btcusd"}},
                            {"channel": "price.crypto.twap", "filter": {
                                "symbol": "btcusd", "window_seconds": 60,
                            }},
                        ],
                    }))
                    self.on_status("connected", "")
                    delay = 1.0
                    while not self.stop_event.is_set():
                        try:
                            message = json.loads(socket.recv(timeout=2.0))
                        except TimeoutError:
                            continue
                        channel = message.get("channel", "")
                        if channel in ("price.crypto", "price.crypto.twap"):
                            self._emit_payload(channel, message.get("payload", {}))
            except Exception as exc:
                self.on_status("reconnecting", str(exc))
                self.stop_event.wait(delay)
                delay = min(delay * 2.0, 30.0)
        self.on_status("stopped", "")
