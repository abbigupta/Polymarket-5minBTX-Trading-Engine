from types import SimpleNamespace

import pytest

from trading.account import AccountService
from trading.positions import entry_levels


SLUG = "cpc-btc-updown-5m-fixture"


def event(identifier, side, quantity, price, at=1, outcome="Up", market=SLUG):
    return {"id": "trade:" + identifier, "market": market, "timestamp_ms": at,
            "outcome": outcome, "side": side, "quantity": quantity, "price": price}


def test_different_actual_buy_prices_remain_distinct_and_duplicates_merge():
    rows = [event("one", "BUY", 2, .3), event("two", "BUY", 1, .5, 2),
            event("three", "BUY", 1, .3, 3)]
    levels = entry_levels(rows + [rows[0]], SLUG, 4, .35)
    assert levels == [
        {"outcome": "Up", "price": .3, "quantity": 3, "is_average": False},
        {"outcome": "Up", "price": .5, "quantity": 1, "is_average": False},
    ]


def test_partial_sell_reduces_all_price_levels_proportionally():
    rows = [event("one", "BUY", 2, .3), event("two", "BUY", 2, .5, 2),
            event("sell", "SELL", 2, .6, 3)]
    levels = entry_levels(list(reversed(rows)), SLUG, 2, .4)
    assert [row["price"] for row in levels] == [.3, .5]
    assert [row["quantity"] for row in levels] == pytest.approx([1, 1])
    assert all(not row["is_average"] for row in levels)


@pytest.mark.parametrize("closing", ["SELL", "SETTLE"])
def test_full_exit_clears_old_prices_before_rebuy(closing):
    rows = [event("old", "BUY", 2, .3), event("close", closing, 2, .6, 2)]
    assert entry_levels(rows, SLUG, 0, .3) == []
    rows.append(event("new", "BUY", 3, .7, 3))
    assert entry_levels(rows, SLUG, 3, .7) == [
        {"outcome": "Up", "price": .7, "quantity": 3, "is_average": False},
    ]


def test_down_fill_prices_are_already_own_side_prices_and_other_markets_are_ignored():
    rows = [event("up", "BUY", 10, .9), event("other", "BUY", 10, .8, market="other"),
            event("down1", "BUY", 1, .2, outcome="Down"),
            event("down2", "BUY", 2, .4, 2, outcome="Down")]
    levels = entry_levels(rows, SLUG, -3, .3333)
    assert [(row["outcome"], row["price"], row["quantity"]) for row in levels] == [
        ("Down", .2, 1), ("Down", .4, 2),
    ]
    assert all(not row["is_average"] for row in levels)


@pytest.mark.parametrize("rows, quantity, average", [
    ([], 2, .4),
    ([event("missing-buy", "BUY", 1, .3)], 2, .4),
    ([event("wrong-average", "BUY", 2, .3)], 2, .4),
    ([event("missing-price", "BUY", 2, None)], 2, .4),
    ([event("unknown-side", "BUY", 2, .3, outcome="—")], 2, .4),
])
def test_incomplete_or_inconsistent_history_uses_explicit_api_average(rows, quantity, average):
    assert entry_levels(rows, SLUG, quantity, average) == [
        {"outcome": "Up", "price": average, "quantity": quantity, "is_average": True},
    ]


def test_missing_history_and_missing_average_do_not_invent_a_fill_price():
    assert entry_levels([], SLUG, -2) == []
    assert entry_levels([event("old", "BUY", 1, .4)], SLUG, 2) == []


def test_down_api_average_is_already_an_own_side_price():
    assert entry_levels([], SLUG, -2, .83) == [
        {"outcome": "Down", "price": .83, "quantity": 2, "is_average": True},
    ]


def test_api_four_decimal_quantity_and_average_rounding_is_tolerated():
    rows = [event("one", "BUY", 1, .1), event("two", "BUY", 2, .2, 2)]
    levels = entry_levels(rows, SLUG, 3.00004, .1667)
    assert all(not row["is_average"] for row in levels)
    assert sum(row["quantity"] for row in levels) == pytest.approx(3.00004)
    assert [row["price"] for row in levels] == [.1, .2]


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setenv("POLYMARKET_VENUE", "us")
    service = AccountService("live", SimpleNamespace(authenticated=False))
    service._apply_us_data("balances", {"balances": [{"currency": "USD", "currentBalance": 20}]})
    service._apply_us_data("positions", {"positions": {SLUG: {
        "netPositionDecimal": "2", "cost": {"value": ".84"}, "avgPx": {"value": ".4"},
        "marketMetadata": {"slug": SLUG},
    }}})
    service._apply_us_data("orders", {"orders": []})
    service.refresh_event.clear()
    return service


def execution(intent="ORDER_INTENT_BUY_LONG", trade_id="fill-1", state="ORDER_STATE_FILLED"):
    return {"type": "EXECUTION_TYPE_FILL", "tradeId": trade_id, "lastShares": "2.0000",
            "lastPx": {"value": ".4", "currency": "USD"},
            "transactTime": "2026-11-01T05:00:00Z", "order": {
                "id": "order-1", "marketSlug": SLUG, "intent": intent, "state": state,
            }}


def deliver(service, value):
    service._on_us_message({"orderSubscriptionUpdate": {"execution": value}})


@pytest.mark.parametrize("intent, side, outcome, price", [
    ("ORDER_INTENT_BUY_LONG", "BUY", "Up", .4),
    ("ORDER_INTENT_SELL_LONG", "SELL", "Up", .4),
    ("ORDER_INTENT_BUY_SHORT", "BUY", "Down", .6),
    ("ORDER_INTENT_SELL_SHORT", "SELL", "Down", .6),
])
def test_websocket_fills_publish_immediately_using_own_side_prices(account, intent, side, outcome, price):
    deliver(account, execution(intent))
    fill, = account.snapshot().entry_fills
    assert fill["id"] == "trade:fill-1"
    assert fill["market"] == SLUG
    assert fill["side"] == side and fill["outcome"] == outcome
    assert fill["price"] == price and fill["quantity"] == 2
    assert fill["timestamp_ms"] == 1_793_509_200_000
    assert account.snapshot().position_costs == {SLUG: .84}
    assert account.snapshot().position_entry_prices == {SLUG: .4}
    assert not account.refresh_event.is_set()


def test_partial_fill_decimal_quantity_cache_survives_other_account_updates_and_deduplicates_history(account):
    value = execution(state="ORDER_STATE_PARTIALLY_FILLED")
    value["type"] = "EXECUTION_TYPE_PARTIAL_FILL"
    value.pop("lastShares")
    value["qtyDecimal"] = ".1250"
    deliver(account, value)
    deliver(account, value)
    fills = account.snapshot().entry_fills
    assert len(fills) == 1 and fills[0]["quantity"] == .125
    account._apply_us_data("balances", {"balances": [{"currency": "USD", "currentBalance": 19}]})
    assert account.snapshot().entry_fills == fills
    history = event("fill-1", "BUY", .125, .4)
    assert entry_levels([history, *fills], SLUG, .125, .4) == [
        {"outcome": "Up", "price": .4, "quantity": .125, "is_average": False},
    ]


@pytest.mark.parametrize("missing", ["tradeId", "lastPx", "lastShares", "transactTime"])
def test_incomplete_execution_does_not_invent_a_fill(account, missing):
    value = execution()
    value.pop(missing)
    deliver(account, value)
    assert account.snapshot().entry_fills == ()


def test_unknown_intent_and_non_fill_execution_are_not_entry_prices(account):
    deliver(account, execution(intent="ORDER_INTENT_UNSPECIFIED"))
    value = execution()
    value["type"] = "EXECUTION_TYPE_NEW"
    deliver(account, value)
    assert account.snapshot().entry_fills == ()


def test_websocket_fill_cache_keeps_only_recent_2000_trades(account):
    for index in range(2001):
        deliver(account, execution(trade_id=str(index)))
    fills = account.snapshot().entry_fills
    assert len(fills) == 2000
    assert fills[0]["id"] == "trade:1"
    assert fills[-1]["id"] == "trade:2000"
