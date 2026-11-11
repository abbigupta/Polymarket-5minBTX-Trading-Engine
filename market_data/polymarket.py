from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .models import MarketInfo

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
DATA_API_URL = "https://data-api.polymarket.com"


def _json_field(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _timestamp_ms(value: str) -> int:
    return round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def http_json(url: str, timeout: float = 10.0) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "btc-quant-terminal/0.1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def parse_market(event: dict[str, Any]) -> MarketInfo:
    market = event["markets"][0]
    outcomes = tuple(_json_field(market["outcomes"]))
    token_ids = tuple(_json_field(market["clobTokenIds"]))
    if outcomes != ("Up", "Down") or len(token_ids) != 2:
        raise ValueError("event is not a binary UP/DOWN CLOB market")
    fee_schedule = market.get("feeSchedule") or {}
    crypto_config = market.get("cryptoMarketConfig") or {}
    resolution_source = market.get("resolutionSource") or event.get("resolutionSource", "")
    settlement_kind = (
        "chainlink_twap"
        if crypto_config.get("twapEnabled") is True and "data.chain.link" in resolution_source
        else "unknown"
    )
    start = market.get("eventStartTime") or event.get("startTime")
    if not start:
        raise ValueError("market has no event start time")
    return MarketInfo(
        event_id=str(event["id"]),
        market_id=str(market["id"]),
        slug=event["slug"],
        title=event["title"],
        condition_id=market["conditionId"],
        outcomes=(outcomes[0], outcomes[1]),
        token_ids=(str(token_ids[0]), str(token_ids[1])),
        start_ms=_timestamp_ms(start),
        end_ms=_timestamp_ms(market["endDate"]),
        resolution_source=resolution_source,
        rules=market.get("description") or event.get("description", ""),
        fee_rate=float(fee_schedule["rate"]) if "rate" in fee_schedule else None,
        liquidity=float(market.get("liquidityNum") or market.get("liquidity") or 0.0),
        volume=float(market.get("volumeNum") or market.get("volume") or 0.0),
        settlement_kind=settlement_kind,
        twap_window_seconds=(
            int(crypto_config["twapLookbackSeconds"])
            if crypto_config.get("twapLookbackSeconds") is not None else None
        ),
        inclusive_up="greater than or equal" in (market.get("description") or event.get("description", "")).lower(),
    )


def discover_btc_market(minutes: int = 15, now_seconds: float | None = None) -> MarketInfo:
    if minutes not in (5, 15):
        raise ValueError("market duration must be 5 or 15 minutes")
    now_seconds = time.time() if now_seconds is None else now_seconds
    duration = minutes * 60
    start = int(now_seconds // duration * duration)
    errors: list[str] = []
    for candidate in (start, start - duration, start + duration):
        slug = f"btc-updown-{minutes}m-{candidate}"
        try:
            event = http_json(f"{GAMMA_URL}/events/slug/{slug}")
            market = parse_market(event)
            if (market.start_ms <= round(now_seconds * 1000) < market.end_ms
                    and market.end_ms - market.start_ms == duration * 1000):
                return market
        except Exception as exc:
            errors.append(f"{slug}: {exc}")
    raise RuntimeError(f"active BTC {minutes}-minute market not found: " + "; ".join(errors))


def discover_btc_5m(now_seconds: float | None = None) -> MarketInfo:
    return discover_btc_market(5, now_seconds)


def website_price_query(market: MarketInfo) -> str:
    def iso(timestamp_ms: int) -> str:
        return datetime.fromtimestamp(timestamp_ms / 1000, UTC).isoformat().replace("+00:00", "Z")

    variants = {300_000: "fiveminute", 900_000: "fifteen"}
    duration = market.end_ms - market.start_ms
    if duration not in variants:
        raise ValueError("unsupported Polymarket chart interval")
    return urllib.parse.urlencode({
        "symbol": "BTC",
        "eventStartTime": iso(market.start_ms),
        "variant": variants[duration],
        "endDate": iso(market.end_ms),
        "twapEnabled": str(market.settlement_kind == "chainlink_twap").lower(),
        "twapLookbackSeconds": market.twap_window_seconds or 60,
    })


def fetch_website_prices(market: MarketInfo) -> tuple[float | None, list[dict[str, Any]]]:
    query = website_price_query(market)
    opening = http_json(f"https://polymarket.com/api/crypto/crypto-price?{query}", timeout=5)
    history = http_json(f"https://polymarket.com/api/crypto/price-history?{query}", timeout=5)
    threshold = opening.get("openPrice")
    return float(threshold) if threshold is not None else None, history


def fetch_event(slug: str) -> dict[str, Any]:
    return http_json(f"{GAMMA_URL}/events/slug/{urllib.parse.quote(slug)}")


def resolved_winner(event: dict[str, Any]) -> str | None:
    market = event.get("markets", [{}])[0]
    if not market.get("closed"):
        return None
    prices = _json_field(market.get("outcomePrices", []))
    outcomes = _json_field(market.get("outcomes", []))
    if len(prices) != 2 or len(outcomes) != 2:
        return None
    numeric = [float(value) for value in prices]
    if max(numeric) < 0.999:
        return None
    return str(outcomes[numeric.index(max(numeric))])


def fetch_book(token_id: str) -> dict[str, Any]:
    query = urllib.parse.urlencode({"token_id": token_id})
    return http_json(f"{CLOB_URL}/book?{query}")


def fetch_price_history(token_id: str, start_ts: int, end_ts: int, fidelity: int = 1) -> Any:
    query = urllib.parse.urlencode(
        {"market": token_id, "startTs": start_ts, "endTs": end_ts, "fidelity": fidelity}
    )
    return http_json(f"{CLOB_URL}/prices-history?{query}")


def fetch_portfolio_value(wallet: str) -> float:
    query = urllib.parse.urlencode({"user": wallet})
    response = http_json(f"{DATA_API_URL}/v2/value?{query}")
    return float(response["data"]["value"])


class CLOBMarketStream:
    def __init__(
        self,
        token_ids: tuple[str, str],
        on_event: Callable[[dict[str, Any]], None],
        on_status: Callable[[str, str], None],
    ) -> None:
        self.token_ids = token_ids
        self.on_event = on_event
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, name="clob-market", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)

    def run(self) -> None:
        from websockets.sync.client import connect

        delay = 1.0
        while not self.stop_event.is_set():
            try:
                self.on_status("connecting", "")
                with connect(
                    CLOB_WS, open_timeout=10, close_timeout=2, compression=None, max_queue=32,
                ) as socket:
                    socket.send(json.dumps({
                        "assets_ids": list(self.token_ids),
                        "type": "market",
                        "custom_feature_enabled": True,
                    }))
                    self.on_status("connected", "")
                    delay = 1.0
                    next_ping = time.monotonic() + 10.0
                    last_event: dict[str, int] = {}
                    while not self.stop_event.is_set():
                        if time.monotonic() >= next_ping:
                            socket.send("PING")
                            next_ping = time.monotonic() + 10.0
                        try:
                            message = socket.recv(timeout=1.0)
                        except TimeoutError:
                            continue
                        if message in ("PING", "PONG"):
                            if message == "PING":
                                socket.send("PONG")
                            continue
                        decoded = json.loads(message)
                        events = decoded if isinstance(decoded, list) else [decoded]
                        for event in events:
                            payload = event.get("payload", event)
                            asset_id = str(payload.get("asset_id") or payload.get("assetId") or "")
                            timestamp = int(payload.get("timestamp") or event.get("timestamp") or time.time() * 1000)
                            if asset_id and timestamp < last_event.get(asset_id, 0):
                                continue
                            if asset_id:
                                last_event[asset_id] = timestamp
                            self.on_event(event)
            except Exception as exc:
                self.on_status("reconnecting", str(exc))
                self.stop_event.wait(delay)
                delay = min(delay * 2.0, 30.0)
        self.on_status("stopped", "")
