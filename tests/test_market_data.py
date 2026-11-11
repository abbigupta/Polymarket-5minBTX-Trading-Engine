import tempfile
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pytest

from market_data.models import PriceTick
from market_data.polymarket import (
    discover_btc_market, fetch_website_prices, parse_market, website_price_query,
)
from market_data.reference import PolymarketReferenceStream
from market_data.service import MarketDataService


def event_fixture() -> dict:
    return {
        "id": "event-1",
        "slug": "btc-updown-5m-100",
        "title": "Bitcoin Up or Down",
        "startTime": "2026-10-30T05:30:00Z",
        "resolutionSource": "https://data.chain.link/streams/btc-usd-twap-60s-streams",
        "description": "Chainlink TWAP rule",
        "markets": [{
            "id": "market-1",
            "conditionId": "0xabc",
            "outcomes": '["Up", "Down"]',
            "clobTokenIds": '["up-token", "down-token"]',
            "eventStartTime": "2026-10-30T05:30:00Z",
            "endDate": "2026-10-30T05:35:00Z",
            "liquidityNum": 1000,
            "volumeNum": 500,
            "feeSchedule": {"rate": 0.07},
            "cryptoMarketConfig": {
                "twapEnabled": True,
                "twapLookbackSeconds": 60,
            },
        }],
    }


def test_current_market_schema_is_parsed_without_assumptions() -> None:
    market = parse_market(event_fixture())
    assert market.outcomes == ("Up", "Down")
    assert market.token_for("Down") == "down-token"
    assert market.fee_rate == 0.07
    assert "chain.link" in market.resolution_source
    assert market.settlement_supported
    assert market.twap_window_seconds == 60


def test_unrecognized_market_is_rejected() -> None:
    event = event_fixture()
    event["markets"][0]["outcomes"] = '["Yes", "No"]'
    with pytest.raises(ValueError):
        parse_market(event)


def test_demo_service_builds_complete_background_snapshot() -> None:
    with tempfile.TemporaryDirectory() as directory:
        service = MarketDataService("demo", f"{directory}/terminal.db")
        service.start()
        time.sleep(0.7)
        snapshot = service.snapshot()
        service.stop()
    assert snapshot.market is not None
    assert snapshot.price is not None
    assert snapshot.analytic_probability is not None
    assert snapshot.monte_carlo is not None
    assert len(snapshot.metrics) >= 25
    assert snapshot.up_book.best_ask > snapshot.up_book.best_bid


def test_chart_history_uses_only_polymarkets_market_and_reference(tmp_path) -> None:
    service = MarketDataService("live", str(tmp_path / "terminal.db"))
    now = round(time.time() * 1000)
    market = replace(parse_market(event_fixture()), start_ms=now - 60_000, end_ms=now + 840_000)
    service.market = market
    service.histories["coinbase"].append(PriceTick(999_999, now, now, "Coinbase"))
    service.histories["chainlink_spot"].append(PriceTick(888_888, now, now, "Chainlink spot"))
    service.histories["chainlink_twap"].append(PriceTick(70_002, now - 1000, now, "live TWAP"))
    service._apply_website_prices(market, 70_000, [
        {"timestamp": market.start_ms, "value": 70_000},
        {"timestamp": now - 1000, "value": 70_001},
        {"timestamp": now - 61_000, "value": 60_000},
        {"timestamp": now + 10_000, "value": 80_000},
    ])
    history, source, quality = service._selected_history()
    assert [tick.price for tick in history] == [70_000, 70_002]
    assert service.threshold == 70_000
    assert service.threshold_source == "Polymarket Price to beat"
    assert "Polymarket" in source
    assert quality == "observed settlement feed"
    service.set_market_minutes(5)
    assert service.market is None and service.threshold is None
    assert service._selected_history()[0] == []
    service.stop()


def test_market_discovery_uses_selected_duration_and_strict_interval(monkeypatch) -> None:
    from market_data import polymarket

    market = parse_market(event_fixture())
    requested = []
    event = event_fixture()
    event["markets"][0]["endDate"] = "2026-10-30T05:45:00Z"
    monkeypatch.setattr(polymarket, "http_json", lambda url: requested.append(url) or event)
    selected = discover_btc_market(15, market.start_ms / 1000 + 1)
    assert selected.market_id == market.market_id
    assert "btc-updown-15m-" in requested[0]
    assert "variant=fiveminute" in website_price_query(market)
    assert "variant=fifteen" in website_price_query(replace(market, end_ms=market.start_ms + 900_000))


def test_public_twap_snapshot_and_updates_keep_source_values() -> None:
    ticks = []
    stream = PolymarketReferenceStream(lambda channel, tick: ticks.append(tick), lambda *_: None)
    stream._emit_payload({
        "symbol": "btc/usd", "window_s": 60,
        "data": [{"timestamp": 1_793_504_406_000, "value": 77689.98983781427}],
    })
    stream._emit_payload({
        "symbol": "btc/usd", "timestamp": 1_793_504_407_000, "value": 77690.8622193659,
        "full_accuracy_value": "77690862219365890129920",
    })
    assert ticks[-1].price == 77690.8622193659
    assert ticks[-1].source_timestamp_ms == 1_793_504_407_000
    assert ticks[-1].source_timestamp_ms > ticks[0].source_timestamp_ms


def test_five_minute_target_uses_verified_website_request(monkeypatch) -> None:
    from market_data import polymarket

    market = replace(
        parse_market(event_fixture()),
        start_ms=1_793_505_000_000, end_ms=1_793_505_300_000,
    )
    requests = []

    def recorded_response(url: str, timeout: float) -> object:
        requests.append(parse_qs(urlparse(url).query))
        if "/crypto-price?" in url:
            return {"openPrice": 77669.56197792938, "closePrice": None}
        return [{"timestamp": market.start_ms, "value": 77669.56197792938}]

    monkeypatch.setattr(polymarket, "http_json", recorded_response)
    target, points = fetch_website_prices(market)
    assert target == points[0]["value"]
    for query in requests:
        assert query["variant"] == ["fiveminute"]
        assert query["eventStartTime"] == ["2026-11-01T03:50:00Z"]
        assert query["endDate"] == ["2026-11-01T03:55:00Z"]
        assert query["twapEnabled"] == ["true"]
    with pytest.raises(ValueError, match="unsupported"):
        website_price_query(replace(market, end_ms=market.start_ms + 60_000))
