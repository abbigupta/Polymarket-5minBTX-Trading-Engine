import os
import threading
import time
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import btc_quant_core as core
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from gui import main_window
from market_data.service import MarketDataService
from trading.account import AccountSnapshot
from trading.quick import QuickOrderResult


class FakeLegacyGateway:
    available = False


class FakeAccountService:
    def __init__(self, mode, gateway, demo_balance):
        self.mode = mode
        self.venue = "us"
        self.refreshes = 0
        self.value = AccountSnapshot(
            cash_balance=demo_balance, buying_power=demo_balance, portfolio_value=0,
            status="Live" if mode == "live" else "Simulated",
            positions_status="Live", orders_status="Live",
        )

    def snapshot(self):
        now = round(time.time() * 1000)
        return replace(self.value, updated_ms=now, positions_updated_ms=now, orders_updated_ms=now)

    def start(self):
        pass

    def stop(self):
        pass

    def refresh(self):
        self.refreshes += 1


class FakeUSGateway:
    def __init__(self, account):
        self.account = account
        self.available = account.mode == "live"
        self.reason = "fixture"
        self.calls = []
        self.worker_ids = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.reconciled = 0

    def buy(self, slug, outcome, budget, *, armed, current_price, slippage_ticks=3):
        self.slippage_ticks = slippage_ticks
        self.calls.append(("BUY", slug, outcome, budget, armed, current_price))
        self.worker_ids.append(threading.get_ident())
        self.entered.set()
        assert self.release.wait(3), "test must release the fake order"
        self.account.refresh()
        return QuickOrderResult("filled", "fixture-order", "Filled 2 contracts.", 2, {"id": "fixture-order"})

    def sell_all(self, *args, **kwargs):
        raise AssertionError("this fixture does not submit live sells")

    def reconcile(self, slug):
        self.reconciled += 1
        direction = 1 if self.calls[-1][2] == "Up" else -1
        self.account.value = replace(self.account.value, positions={slug: direction * 2})
        self.account.refresh()
        return None

    def close(self):
        self.release.set()


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def wait_for(app, predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    pytest.fail("GUI did not reach the expected state")


@pytest.fixture
def window_factory(monkeypatch, tmp_path, app):
    monkeypatch.setenv("POLYMARKET_VENUE", "us")
    monkeypatch.setenv("BTCQ_MARKET_MINUTES", "5")
    monkeypatch.setattr(main_window, "configure_environment", lambda: None)
    monkeypatch.setattr(main_window, "LiveOrderGateway", FakeLegacyGateway)
    monkeypatch.setattr(main_window, "AccountService", FakeAccountService)
    monkeypatch.setattr(main_window, "USOrderGateway", FakeUSGateway)
    monkeypatch.setattr(main_window.MainWindow, "_restore_workspace", lambda self: None)
    monkeypatch.setattr(main_window.MainWindow, "_save_workspace", lambda self: None)
    windows = []

    def create(mode):
        if mode == "live":
            monkeypatch.setattr(MarketDataService, "start", lambda self: None)
        window = main_window.MainWindow(mode, str(tmp_path / f"{mode}.db"))
        windows.append(window)
        if mode == "live":
            window.timer.stop()
            now = round(time.time() * 1000)
            market = replace(
                window.service._make_demo_market(now, 70_000),
                market_id="us-fixture", slug="cpc-btc-updown-fixture",
                start_ms=now - 60_000, end_ms=now + 240_000, venue="us",
            )
            window.service.market = market
            for outcome, bid, ask in (("Up", .59, .60), ("Down", .39, .40)):
                window.service.books[outcome].set_snapshot(
                    [core.Level(bid, 100)], [core.Level(ask, 100)], now,
                )
            snapshot = replace(
                window.service.snapshot(), now_ms=now, market=market, book_stale=False,
                up_book=window.service.books["Up"].snapshot(),
                down_book=window.service.books["Down"].snapshot(),
            )
            window.service.snapshot_value = snapshot
            window._refresh()
            window.trading.execution_mode.setCurrentText("LIVE")
        return window

    yield create
    for window in windows:
        window.us_gateway.release.set()
        window.close()
    app.processEvents()


def test_paper_quick_buy_and_sell_update_cash_positions_and_buttons(window_factory, app):
    window = window_factory("demo")
    wait_for(app, lambda: window.current_snapshot is not None
             and window.trading.quick_buy_buttons[("Up", 1.0)].isEnabled())
    market_id = window.current_snapshot.market.market_id
    initial_cash = window.broker.cash_balance
    window.trading.quick_buy_buttons[("Up", 1.0)].click()
    assert window.broker.cash_balance == pytest.approx(initial_cash - 1, abs=1e-7)
    assert window.broker.positions(market_id)["Up"] > 0
    assert all(not window.trading.quick_buy_buttons[("Down", amount)].isEnabled() for amount in (1, 2, 5))
    assert window.trading.quick_sell_buttons["Up"].isEnabled()
    window.trading.quick_sell_buttons["Up"].click()
    assert window.broker.positions(market_id)["Up"] == pytest.approx(0, abs=1e-8)
    assert not window.trading.quick_sell_buttons["Up"].isEnabled()
    assert window.trading.quick_buy_buttons[("Down", 1.0)].isEnabled()
    assert [row["side"] for row in window.service.database.paper_trades()] == ["BUY", "SELL"]


def test_live_quick_order_is_armed_async_and_locked_until_reconciled(window_factory, app):
    window = window_factory("live")
    button = window.trading.quick_buy_buttons[("Down", 1.0)]
    assert not button.isEnabled()
    button.click()
    assert window.us_gateway.calls == []
    window.trading.quick_live_armed.setChecked(True)
    assert button.isEnabled()
    responsive = []
    QTimer.singleShot(0, lambda: responsive.append(True))
    began = time.monotonic()
    button.click()
    assert time.monotonic() - began < 0.3
    wait_for(app, window.us_gateway.entered.is_set)
    assert window.quick_busy
    assert responsive
    assert not button.isEnabled()
    button.click()
    window._quick_trade("BUY", "Down", 1)
    assert len(window.us_gateway.calls) == 1
    assert window.us_gateway.worker_ids == [window.quick_thread.ident]
    assert window.us_gateway.worker_ids[0] != threading.get_ident()
    assert window.us_gateway.calls[0][-1] == .40
    window.us_gateway.release.set()
    wait_for(app, lambda: not window.quick_busy)
    assert window.us_gateway.reconciled == 1
    assert window.account_service.refreshes >= 1
    assert window.trading.quick_sell_buttons["Down"].isEnabled()
    assert not window.trading.quick_buy_buttons[("Up", 1.0)].isEnabled()
    rows = window.service.database.connection.execute("SELECT * FROM live_orders").fetchall()
    assert len(rows) == 1
    assert rows[0]["outcome"] == "Down"
    assert rows[0]["price"] == .40


def test_market_mode_and_emergency_reset_live_arming(window_factory):
    window = window_factory("live")
    window.trading.quick_live_armed.setChecked(True)
    next_market = replace(window.current_snapshot.market, market_id="next-market")
    next_snapshot = replace(window.current_snapshot, market=next_market)
    window._update_quick_state(next_snapshot, window.account_service.snapshot())
    assert not window.trading.quick_live_armed.isChecked()
    window.trading.quick_live_armed.setChecked(True)
    window.trading.execution_mode.setCurrentText("PAPER")
    assert not window.trading.quick_live_armed.isChecked()
    window.trading.execution_mode.setCurrentText("LIVE")
    assert not window.trading.quick_live_armed.isChecked()
    window.trading.quick_live_armed.setChecked(True)
    window._emergency_stop()
    assert not window.trading.quick_live_armed.isChecked()
    assert window.broker.emergency_stopped
    assert all(not button.isEnabled() for button in window.trading.quick_buy_buttons.values())
    assert window.us_gateway.calls == []


def test_rate_limit_keeps_recent_balance_and_quick_buttons_stable(window_factory, monkeypatch, app):
    window = window_factory("live")
    window.trading.quick_live_armed.setChecked(True)
    button = window.trading.quick_buy_buttons[("Up", 1.0)]
    window.show()
    app.processEvents()
    button_position = button.pos()
    assert button.isEnabled()
    recent = round(time.time() * 1000) - 5_000
    cached = replace(
        window.account_service.snapshot(), updated_ms=recent, positions_updated_ms=recent,
        orders_updated_ms=recent, error="429 Too Many Requests",
    )
    monkeypatch.setattr(window.account_service, "snapshot", lambda: cached)
    for _ in range(3):
        window.trading.update_account(cached)
        window._update_quick_state(window.current_snapshot, cached)
        app.processEvents()
        assert button.isEnabled()
        assert button.pos() == button_position
        assert "Unavailable" not in window.trading.account.text()
        assert "Rate limited" in window.trading.account_status.text()
        assert "-0.00" not in window.trading.positions.text()
    assert window.trading.emergency_button.text() == "Stop trading"
    assert window.us_gateway.calls == []
    expired = replace(cached, orders_updated_ms=round(time.time() * 1000) - 31_000)
    window._update_quick_state(window.current_snapshot, expired)
    assert not button.isEnabled()


def test_live_click_uses_latest_book_and_selected_slippage(window_factory, app):
    window = window_factory('live')
    now = round(time.time() * 1000)
    window.service.books['Up'].set_snapshot([core.Level(.64, 100)], [core.Level(.65, 100)], now)
    assert window.current_snapshot.up_book.best_ask == pytest.approx(.60)
    window.trading.quick_slippage.setValue(7)
    window.trading.quick_live_armed.setChecked(True)
    window.trading.quick_buy_buttons[('Up', 1.0)].click()
    assert window.us_gateway.entered.wait(1)
    assert window.us_gateway.calls[-1][-1] == pytest.approx(.65)
    assert window.us_gateway.slippage_ticks == 7
    window.us_gateway.release.set()
    wait_for(app, lambda: not window.quick_busy)


def test_async_expiry_reenables_buttons_and_journals_terminal_status(window_factory, app, monkeypatch):
    window = window_factory('live')
    pending = QuickOrderResult('pending', 'expired-order', 'Order received.')
    expired = QuickOrderResult('rejected', 'expired-order', 'No fill; order canceled.')
    monkeypatch.setattr(window.us_gateway, 'buy', lambda *args, **kwargs: pending)
    monkeypatch.setattr(window.us_gateway, 'reconcile', lambda slug: expired)
    window.trading.quick_live_armed.setChecked(True)
    window.trading.quick_buy_buttons[('Up', 1.0)].click()
    wait_for(app, lambda: not window.quick_busy)
    assert 'No fill' in window.trading.quick_status.text()
    assert window.trading.quick_buy_buttons[('Up', 1.0)].isEnabled()
    row = window.service.database.connection.execute(
        'SELECT status FROM live_orders WHERE order_id=?', ('expired-order',),
    ).fetchone()
    assert row['status'] == 'rejected'
