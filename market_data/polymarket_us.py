from __future__ import annotations

import asyncio
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from config import us_credentials

from .models import MarketInfo
from .polymarket import http_json

US_GATEWAY = "https://gateway.polymarket.us"
US_API = "https://api.polymarket.us"


def _timestamp_ms(value: str) -> int:
    return round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def parse_us_market(event: dict[str, Any], market: dict[str, Any]) -> MarketInfo:
    terms = market.get("assetPriceTerms") or {}
    asset = terms.get("asset") or {}
    if (terms.get("marketType") != "ASSET_PRICE_MARKET_TYPE_UP_DOWN"
            or asset.get("assetClass") != "ASSET_CLASS_CRYPTO"
            or asset.get("symbol", "").lower() != "btc"
            or terms.get("indexSymbol") != "BRTI"):
        raise ValueError("market is not a supported Polymarket US BTC Up/Down contract")
    slug = market["slug"]
    opening = terms.get("priceToBeat")
    return MarketInfo(
        event_id=str(event.get("id", market["id"])),
        market_id=str(market["id"]),
        slug=slug,
        title=market.get("question") or event.get("title") or slug,
        condition_id=slug,
        outcomes=("Up", "Down"),
        token_ids=(slug + ":long", slug + ":short"),
        start_ms=_timestamp_ms(terms["windowStart"]),
        end_ms=_timestamp_ms(terms["windowEnd"]),
        resolution_source="https://www.cfbenchmarks.com/data/indices/BRTI",
        rules=market.get("description", ""),
        fee_rate=(float(market["feeCoefficient"])
                  if market.get("feeCoefficient") is not None else None),
        liquidity=float(market.get("liquidityNum") or market.get("liquidity") or 0),
        volume=float(market.get("volumeNum") or market.get("volume") or 0),
        settlement_kind="cf_benchmarks_twap",
        twap_window_seconds=60,
        inclusive_up=True,
        venue="us",
        reference_symbol="BRTI",
        price_to_beat=float(opening["value"]) if opening else None,
    )


def discover_us_btc_market(minutes: int, now_seconds: float | None = None) -> MarketInfo:
    if minutes not in (5, 15):
        raise ValueError("market duration must be 5 or 15 minutes")
    now_ms = round((time.time() if now_seconds is None else now_seconds) * 1000)
    response = http_json(f"{US_GATEWAY}/v2/tags/bitcoin-{minutes}m/events?limit=50")
    for event in response.get("events", []):
        for payload in event.get("markets", []):
            terms = payload.get("assetPriceTerms") or {}
            if terms.get("horizon") != f"{minutes}m":
                continue
            try:
                market = parse_us_market(event, payload)
            except (KeyError, ValueError, TypeError):
                continue
            if market.start_ms <= now_ms < market.end_ms and not payload.get("closed"):
                return market
    raise RuntimeError(f"no active Polymarket US BTC {minutes}-minute market in the current window")


def fetch_us_market(market_slug: str) -> MarketInfo:
    slug = urllib.parse.quote(market_slug, safe="")
    response = http_json(f"{US_GATEWAY}/v1/market/slug/{slug}")
    payload = response.get("market", response)
    return parse_us_market({}, payload)


def resolved_us_winner(market: MarketInfo) -> str | None:
    response = http_json(f"{US_GATEWAY}/v1/market/slug/{urllib.parse.quote(market.slug, safe='')}")
    payload = response.get("market", response)
    terms = payload.get("assetPriceTerms") or {}
    settlement = terms.get("settlementPrice")
    opening = terms.get("priceToBeat")
    if not payload.get("closed") or not settlement or not opening:
        return None
    return "Up" if float(settlement["value"]) >= float(opening["value"]) else "Down"


def fetch_us_history(market: MarketInfo, since_ms: int | None = None) -> list[tuple[int, float]]:
    query = urllib.parse.urlencode({
        "assets": "crypto:btc",
        "from": (market.start_ms if since_ms is None else since_ms) // 1000,
        "to": min(int(time.time()), market.end_ms // 1000),
        "bucket": "ASSET_PRICE_BUCKET_1S",
    })
    response = http_json(f"{US_GATEWAY}/v1/asset-prices/history?{query}")
    for series in response.get("series", []):
        asset = series.get("asset") or {}
        if (asset.get("assetClass") != "ASSET_CLASS_CRYPTO"
                or asset.get("symbol", "").lower() != "btc"):
            continue
        return [
            (int(candle["timestamp"]) * 1000, float(candle["close"]))
            for candle in series.get("candles", [])
            if candle.get("tickCount", 0) > 0
        ]
    return []


def fetch_us_book(market: MarketInfo) -> tuple[dict[str, Any], dict[str, Any]]:
    slug = urllib.parse.quote(market.slug, safe="")
    response = http_json(f"{US_API}/v1/markets/{slug}/book")
    return parse_us_book(response["marketData"])


def parse_us_book(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    timestamp = _timestamp_ms(payload["transactTime"])
    bids = [{"price": float(level["px"]["value"]), "size": float(level["qty"])}
            for level in payload.get("bids", [])]
    asks = [{"price": float(level["px"]["value"]), "size": float(level["qty"])}
            for level in payload.get("offers", [])]
    up = {"bids": bids, "asks": asks, "timestamp": timestamp}
    down = {
        "bids": [{"price": round(1 - level["price"], 8), "size": level["size"]}
                 for level in asks],
        "asks": [{"price": round(1 - level["price"], 8), "size": level["size"]}
                 for level in bids],
        "timestamp": timestamp,
    }
    return up, down


class USBookStream:
    def __init__(self, market: MarketInfo, on_book, on_status) -> None:
        self.market = market
        self.on_book = on_book
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.last_book_event = 0.0

    @property
    def connected(self) -> bool:
        return not self.stop_event.is_set() and self.last_book_event > 0 and time.monotonic() - self.last_book_event < 5

    def _on_book(self, message) -> None:
        self.last_book_event = time.monotonic()
        self.on_book(self.market, message["marketData"])

    def start(self) -> None:
        if not all(us_credentials()):
            return
        self.thread = threading.Thread(
            target=lambda: asyncio.run(self._run()), name="us-book-stream", daemon=True,
        )
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    async def _run(self) -> None:
        from polymarket_us import PolymarketUS

        key, secret = us_credentials()
        with PolymarketUS(key_id=key, secret_key=secret) as client:
            while not self.stop_event.is_set():
                stream = client.ws.markets()
                stream.on("market_data", self._on_book)
                try:
                    self.on_status("connecting", "")
                    await asyncio.wait_for(stream.connect(), timeout=4)
                    await stream.subscribe_market_data("btc-book", [self.market.slug])
                    self.on_status("connected", "")
                    while not self.stop_event.is_set() and stream.is_connected:
                        await asyncio.sleep(0.1)
                except Exception:
                    self.on_status("reconnecting", "US book stream disconnected; using public book updates")
                finally:
                    self.last_book_event = 0.0
                    try:
                        await asyncio.wait_for(stream.close(), timeout=2)
                    except Exception:
                        pass
                if not self.stop_event.is_set():
                    await asyncio.sleep(0.5)


def fetch_us_update(market: MarketInfo, since_ms: int | None = None, include_book: bool = True) -> dict[str, Any]:
    up_book = down_book = None
    if include_book:
        with ThreadPoolExecutor(max_workers=2) as executor:
            history_result = executor.submit(fetch_us_history, market, since_ms)
            book_result = executor.submit(fetch_us_book, market)
            history = history_result.result()
            up_book, down_book = book_result.result()
    else:
        history = fetch_us_history(market, since_ms)
    return {
        "price": history[-1][1] if history else None,
        "timestamp_ms": history[-1][0] if history else 0,
        "history": history,
        "up_book": up_book,
        "down_book": down_book,
    }
