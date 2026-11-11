import time
from dataclasses import replace

import btc_quant_core as core
import pytest
from PySide6.QtCore import QPoint

from storage import Database
from trading import AccountService, PaperBroker
from test_quick_gui import app, wait_for, window_factory


def live_account(slug, quantity=2.46, cost=.9994):
    row = {"netPositionDecimal": str(quantity), "marketMetadata": {"slug": slug},
           "baseCost": {"value": ".9594"}, "fees": {"value": ".04"},
           "avgPx": {"value": ".83" if quantity < 0 else ".39"}}
    if cost is not None:
        row["cost"] = {"value": str(cost), "currency": "USD"}
    return AccountService.parse_us_balance(
        {"balances": [{"currency": "USD", "currentBalance": 20, "buyingPower": 20}]},
        {"positions": {slug: row}}, {"orders": []},
    )


@pytest.fixture
def position_window(window_factory):
    window = window_factory("live")
    snapshot = window.current_snapshot
    market = replace(snapshot.market, slug="cpc-btc-updown-5m-fixture", fee_rate=.0695)
    window.service.market = market
    now = round(time.time() * 1000)
    window.service.books["Up"].set_snapshot([core.Level(.39, 100)], [core.Level(.80, 100)], now)
    window.service.books["Down"].set_snapshot([core.Level(.07, 100)], [core.Level(.20, 100)], now)
    window.current_snapshot = replace(
        snapshot, market=market, now_ms=now, book_stale=False,
        up_book=window.service.books["Up"].snapshot(),
        down_book=window.service.books["Down"].snapshot(),
    )
    window.account_service.value = live_account(market.slug)
    return window


def test_live_exit_uses_held_up_bids_and_remaining_cost_including_entry_fees(position_window):
    window = position_window
    account = window.account_service.snapshot()
    assert account.positions == {window.current_snapshot.market.slug: 2.46}
    assert account.position_costs == {window.current_snapshot.market.slug: .9994}
    assert account.position_entry_prices == {window.current_snapshot.market.slug: .39}
    window.trading.outcome.setCurrentText("Down")
    window._update_position_exit(window.current_snapshot, account)
    text = window.trading.position_exit.text()
    assert "2.46 UP · sell now" in text
    assert "−$0.08" in text and "(-8.00%)" in text
    assert "$0.9194" in text
    assert "Bought at $0.3900/share" in text
    assert "#ff6b78" in text
    assert "Estimated sell fees: $0.0400" in window.trading.position_exit.toolTip()
    assert window.us_gateway.calls == []


def test_exit_clears_immediately_when_confirmed_position_is_zero(position_window):
    window = position_window
    window._update_position_exit(window.current_snapshot, window.account_service.snapshot())
    flat = live_account(window.current_snapshot.market.slug, quantity=0)
    assert flat.positions == flat.position_costs == {}
    window._update_position_exit(window.current_snapshot, flat)
    assert "no open position" in window.trading.position_exit.text()
    assert "$0.08" not in window.trading.position_exit.text()


def test_partial_exit_uses_only_executable_shares_cost_and_labels_it(position_window):
    window = position_window
    window.service.books["Up"].set_snapshot(
        [core.Level(.39, 1.23)], [core.Level(.80, 100)], round(time.time() * 1000),
    )
    window._update_position_exit(window.current_snapshot, window.account_service.snapshot())
    text = window.trading.position_exit.text()
    assert "Partial exit · 1.23/2.46 UP" in text
    assert "−$0.04" in text and "(-8.00%)" in text
    assert "$0.4597" in text
    assert "P/L applies only to the executable shares." in window.trading.position_exit.toolTip()


@pytest.mark.parametrize("condition", ["missing-cost", "stale-book", "pending", "busy"])
def test_exit_waits_for_cost_fresh_books_and_confirmed_orders(position_window, condition):
    window = position_window
    snapshot = window.current_snapshot
    account = window.account_service.snapshot()
    if condition == "missing-cost":
        account = live_account(snapshot.market.slug, cost=None)
    elif condition == "stale-book":
        snapshot = replace(snapshot, book_stale=True)
    elif condition == "pending":
        account = replace(account, pending={snapshot.market.slug: frozenset({"Up"})})
    else:
        window.quick_busy = True
    window._update_position_exit(snapshot, account)
    assert "estimate unavailable" in window.trading.position_exit.text()
    assert window.trading.position_exit.toolTip()
    assert "−$" not in window.trading.position_exit.text()
    assert window.us_gateway.calls == []


def test_zero_entry_cost_never_invents_a_percentage_return(position_window):
    window = position_window
    account = live_account(window.current_snapshot.market.slug, cost=0)
    window._update_position_exit(window.current_snapshot, account)
    assert "return unavailable" in window.trading.position_exit.text()
    assert "nan" not in window.trading.position_exit.text().lower()
    assert "inf" not in window.trading.position_exit.text().lower()


def test_down_entry_price_is_already_the_down_outcome_price(position_window):
    window = position_window
    account = live_account(window.current_snapshot.market.slug, quantity=-1.13, cost=.9479)
    assert account.position_entry_prices[window.current_snapshot.market.slug] == .83
    window._update_position_exit(window.current_snapshot, account)
    assert "DOWN" in window.trading.position_exit.text()
    assert "Bought at $0.8300/share" in window.trading.position_exit.text()


def test_actual_fill_prices_reach_chart_and_last_buy_remains_after_sell(position_window):
    window = position_window
    market = window.current_snapshot.market
    events = (
        {"id": "trade:one", "market": market.slug, "timestamp_ms": 1000,
         "side": "BUY", "outcome": "Up", "quantity": 1, "price": .3},
        {"id": "trade:two", "market": market.slug, "timestamp_ms": 2000,
         "side": "BUY", "outcome": "Up", "quantity": 1, "price": .5},
    )
    account = replace(window.account_service.snapshot(), positions={market.slug: 2},
                      position_entry_prices={market.slug: .4}, entry_fills=events)
    window.buy_percent.update_snapshot(window.current_snapshot)
    window._update_trade_entries(window.current_snapshot, account)
    assert set(window.buy_percent.entry_lines) == {("Up", .3), ("Up", .5)}
    assert "$0.5000/share" in window.trading.last_buy.text()
    assert "Last buy" in window.trading.last_buy.text()
    window._update_trade_entries(window.current_snapshot, replace(account, positions={}))
    assert not window.buy_percent.entry_lines
    assert "$0.5000/share" in window.trading.last_buy.text()


def test_stale_market_cannot_use_next_markets_bids(position_window):
    window = position_window
    window.service.market = replace(window.current_snapshot.market, market_id="next")
    window._update_position_exit(window.current_snapshot, window.account_service.snapshot())
    assert "estimate unavailable" in window.trading.position_exit.text()
    assert "Market changed" in window.trading.position_exit.toolTip()


def test_live_border_uses_all_btc_positions_in_paper_mode_and_keeps_cached_holdings(
    position_window, app,
):
    window = position_window
    window.trading.execution_mode.setCurrentText("PAPER")
    window.show()
    app.processEvents()
    recent = round(time.time() * 1000) - 5_000
    account = replace(
        window.account_service.snapshot(), error="429 Too Many Requests",
        positions={"cpc-btc-updown-15m-other": 1, "cpc-btc-updown-5m-other": -2,
                   "other-market": 7},
        updated_ms=recent, positions_updated_ms=recent, orders_updated_ms=recent,
    )
    window._update_position_alert(account)
    assert window.position_border.active_sides == {"Up", "Down"}
    assert window.position_border.isVisible()
    assert window.position_border.timer.isActive()
    window._update_position_alert(replace(account, positions={"cpc-btc-updown-5m-other": -2}))
    assert window.position_border.active_sides == {"Down"}
    picture = window.position_border.grab().toImage()
    ratio = picture.devicePixelRatio()
    color = picture.pixelColor(QPoint(round(3 * ratio), round(window.height() / 2 * ratio)))
    assert color.red() > color.green()
    window._update_position_alert(replace(account, positions={}))
    assert not window.position_border.isVisible()
    assert not window.position_border.timer.isActive()
    assert window.us_gateway.calls == []


def test_typed_amount_button_sends_exact_67_cents_only_after_armed_click(window_factory, app):
    window = window_factory("live")
    window.account_service.value = replace(window.account_service.value, buying_power=.67)
    window.trading.outcome.setCurrentText("Down")
    window.trading.amount.setValue(.67)
    window._update_quick_state(window.current_snapshot, window.account_service.snapshot())
    button = window.trading.amount_buy_button
    assert button.text() == "Buy DOWN"
    assert not button.isEnabled()
    assert window.us_gateway.calls == []
    window.trading.quick_live_armed.setChecked(True)
    assert button.isEnabled()
    assert window.us_gateway.calls == []
    button.click()
    wait_for(app, window.us_gateway.entered.is_set)
    assert window.us_gateway.calls == [(
        "BUY", window.current_snapshot.market.slug, "Down", .67, True, .40,
    )]
    assert window.quick_busy and not button.isEnabled()
    window.us_gateway.release.set()
    wait_for(app, lambda: not window.quick_busy)
    assert window.us_gateway.reconciled == 1
    assert window.service.database.paper_trades() == []


def test_paper_remaining_cost_includes_buy_fees_and_releases_average_cost_on_partial_sell(tmp_path):
    database = Database(tmp_path / "paper-cost.db")
    broker = PaperBroker(database)
    try:
        database.add_paper_trade("market", "Up", "BUY", 2, .30, .02, timestamp_ms=1)
        database.add_paper_trade("market", "Up", "BUY", 3, .50, .03, timestamp_ms=2)
        assert broker.position_costs("market")["Up"] == pytest.approx(2.15)
        assert broker.position_entry_prices("market")["Up"] == pytest.approx(.42)
        database.add_paper_trade("market", "Up", "SELL", 2, .70, .04, timestamp_ms=3)
        assert broker.positions("market")["Up"] == 3
        assert broker.position_costs("market")["Up"] == pytest.approx(1.29)
        assert broker.position_entry_prices("market")["Up"] == pytest.approx(.42)
        database.add_paper_trade("market", "Up", "SELL", 3, .70, .05, timestamp_ms=4)
        assert broker.positions("market")["Up"] == 0
        assert broker.position_costs("market")["Up"] == pytest.approx(0)
    finally:
        database.close()
