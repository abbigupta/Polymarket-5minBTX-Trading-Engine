import time
from dataclasses import replace

from config import configure_environment, us_credentials
from market_data.polymarket_us import parse_us_book, parse_us_market
from market_data.service import MarketDataService
from trading import AccountService


def us_market_fixture():
    return parse_us_market({}, {
        "id": "us-btc-0350", "slug": "cpc-btc-updown-5m-2026-11-01-0350z",
        "question": "BTC Up or Down 5m", "feeCoefficient": 0.0695,
        "assetPriceTerms": {
            "marketType": "ASSET_PRICE_MARKET_TYPE_UP_DOWN",
            "asset": {"assetClass": "ASSET_CLASS_CRYPTO", "symbol": "btc"},
            "indexSymbol": "BRTI", "horizon": "5m",
            "windowStart": "2026-11-01T03:50:00Z", "windowEnd": "2026-11-01T03:55:00Z",
            "priceToBeat": {"value": "77661.49", "currency": "USD"},
        },
    })


def test_us_market_matches_captured_target_and_source():
    market = us_market_fixture()
    assert market.price_to_beat == 77661.49
    assert market.venue == "us" and market.reference_symbol == "BRTI"
    assert market.settlement_supported
    assert "cfbenchmarks" in market.resolution_source


def test_us_book_down_quotes_are_complementary_not_normalized():
    up, down = parse_us_book({
        "transactTime": "2026-11-01T03:51:00Z",
        "bids": [{"px": {"value": "0.47"}, "qty": "10"}],
        "offers": [{"px": {"value": "0.49"}, "qty": "20"}],
    })
    assert up["asks"][0]["price"] == .49
    assert down["asks"][0]["price"] == .53
    assert down["bids"][0]["price"] == .51


def test_us_balance_uses_current_balance_and_separate_buying_power():
    snapshot = AccountService.parse_us_balance({"balances": [{
        "currency": "USD", "currentBalance": .7193, "displayedCash": 0,
        "buyingPower": .5, "assetNotional": 0, "openOrders": .2193,
    }]})
    assert snapshot.cash_balance == .7193
    assert snapshot.buying_power == .5
    assert snapshot.total_equity == .7193
    zero = AccountService.parse_us_balance({"balances": [{
        "currency": "USD", "currentBalance": 0, "buyingPower": 0, "assetNotional": 0,
    }]})
    assert zero.cash_balance == 0


def test_env_file_is_loaded_without_overriding_shell(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("POLYMARKET_US_API_KEY", raising=False)
    monkeypatch.delenv("POLYMARKET_KEY_ID", raising=False)
    monkeypatch.delenv("POLYMARKET_US_API_SECRET", raising=False)
    monkeypatch.delenv("POLYMARKET_SECRET_KEY", raising=False)
    monkeypatch.setenv("POLYMARKET_API_KEY", "shell-key")
    monkeypatch.delenv("POLYMARKET_API_SECRET", raising=False)
    (tmp_path / ".env").write_text("POLYMARKET_API_KEY=file-key\nPOLYMARKET_API_SECRET=file-secret\n")
    configure_environment()
    assert us_credentials() == ("shell-key", "file-secret")


def test_manual_target_persists_for_one_market_and_resets_to_us_value(monkeypatch, tmp_path):
    monkeypatch.setattr("market_data.service.USBookStream.start", lambda self: None)
    path = str(tmp_path / "manual.db")
    now = round(time.time() * 1000)
    market = replace(us_market_fixture(), start_ms=now - 10_000, end_ms=now + 290_000)
    service = MarketDataService("live", path, market_minutes=5, venue="us")
    service._activate_market(market)
    service.set_manual_threshold(77_650)
    service.stop()
    reopened = MarketDataService("live", path, market_minutes=5, venue="us")
    reopened._activate_market(market)
    assert reopened.threshold == 77_650
    assert reopened.threshold_source == "manual user input"
    reopened.reset_auto_threshold()
    assert reopened.threshold == 77661.49
    assert reopened.database.manual_threshold(market.market_id) is None
    reopened.stop()
