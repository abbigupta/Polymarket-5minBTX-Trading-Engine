import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from gui.widgets.trading import TradingPanel


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    widget = TradingPanel()
    yield widget
    widget.close()
    app.processEvents()


def test_typed_amount_buy_uses_visible_side_and_existing_signal(panel):
    panel.show()
    assert panel.outcome.isVisible()
    assert not panel.custom.isVisible()
    panel.update_quick_state(set(), {}, set(), True, False, available_cash=10)
    panel.side.setCurrentText("SELL")
    panel.sizing.setCurrentIndex(0)
    panel.outcome.setCurrentText("Down")
    panel.amount.setValue(3.75)
    assert panel.amount_buy_button.text() == "Buy DOWN"
    assert panel.amount_buy_button.isEnabled()
    received = []
    panel.quick_requested.connect(lambda *args: received.append(args))
    panel.amount_buy_button.click()
    assert received == [("BUY", "Down", 3.75)]
    assert panel.side.currentText() == "BUY"
    assert panel.amount.value() == 3.75


def test_quick_sell_keeps_the_dollar_buy_ticket_ready(panel):
    panel.amount.setValue(.67)
    panel.update_quick_state({"Up"}, {"Up": 1}, set(), True, False, available_cash=2)
    requests = []
    panel.quick_requested.connect(lambda *args: requests.append(args))
    panel.quick_sell_buttons["Up"].click()
    assert requests == [("SELL", "Up", 0)]
    assert panel.sizing.currentIndex() == 0
    assert panel.side.currentText() == "BUY"
    assert panel.amount.value() == .67


def test_last_buy_is_visible_after_flat_without_claiming_open_holdings(panel):
    panel.show()
    panel.show_position_exit({"status": "flat"})
    panel.show_last_buy({"outcome": "Up", "price": .55, "quantity": .54})
    assert "no open position" in panel.position_exit.text()
    assert "Last buy" in panel.last_buy.text()
    assert "$0.5500/share" in panel.last_buy.text()
    assert "0.5400 shares" in panel.last_buy.text()
    assert panel.last_buy.isVisible()
    panel.show_last_buy(None)
    assert panel.last_buy.text() == ""
    assert not panel.last_buy.isVisible()


def test_typed_buy_obeys_cash_arming_positions_and_pending_guards(panel):
    panel.enable_live()
    panel.execution_mode.setCurrentText("LIVE")
    panel.amount.setValue(2)
    panel.update_quick_state(set(), {}, set(), True, False, available_cash=3)
    assert not panel.amount_buy_button.isEnabled()
    panel.quick_live_armed.setChecked(True)
    assert panel.amount_buy_button.isEnabled()
    panel.amount.setValue(4)
    assert not panel.amount_buy_button.isEnabled()
    panel.amount.setValue(2)
    panel.update_quick_state({"Down"}, {"Down": 2}, set(), True, False, available_cash=3)
    assert not panel.amount_buy_button.isEnabled()
    panel.outcome.setCurrentText("Down")
    assert panel.amount_buy_button.isEnabled()
    panel.update_quick_state({"Down"}, {"Down": 2}, {"Down"}, True, False, available_cash=3)
    assert not panel.amount_buy_button.isEnabled()
    panel.update_quick_state(set(), {}, set(), True, True, available_cash=3)
    assert not panel.amount_buy_button.isEnabled()
    panel.update_quick_state(set(), {}, set(), True, False, available_cash=3)
    panel.amount.setValue(0)
    assert not panel.amount_buy_button.isEnabled()
    panel.amount.setValue(2)
    panel.sizing.setCurrentIndex(1)
    assert not panel.amount_buy_button.isEnabled()


@pytest.mark.parametrize("profit,returned,color", [(1.25, .25, "#55d187"), (-.5, -.1, "#ff6b78")])
def test_position_exit_row_is_between_profit_and_details(panel, profit, returned, color):
    estimate = SimpleNamespace(
        profit=profit, return_fraction=returned, filled_shares=10,
        fees=.1, net_proceeds=5 + profit, complete=True,
    )
    panel.show_position_exit({"status": "position", "outcome": "Up", "quantity": 10,
                              "cost_basis": 5, "estimate": estimate, "paper": True})
    layout = panel.layout()
    assert layout.indexOf(panel.scenario) + 1 == layout.indexOf(panel.position_exit)
    assert layout.indexOf(panel.position_exit) + 1 == layout.indexOf(panel.last_buy)
    assert layout.indexOf(panel.last_buy) + 1 == layout.indexOf(panel.scenario_details)
    assert color in panel.position_exit.text()
    assert f"{returned:+.2%}" in panel.position_exit.text()
    assert "Paper" in panel.position_exit.text()
    assert "Estimated sell fees: $0.1000" in panel.position_exit.toolTip()


def test_partial_and_unknown_position_estimates_are_explicit(panel):
    estimate = SimpleNamespace(profit=.2, return_fraction=.1, filled_shares=2,
                               fees=.01, net_proceeds=2.2, complete=False)
    panel.show_position_exit({"status": "position", "outcome": "Down", "quantity": 10,
                              "cost_basis": 10, "estimate": estimate})
    assert "Partial exit · 2.00/10.00 DOWN" in panel.position_exit.text()
    assert "P/L applies only to the executable shares" in panel.position_exit.toolTip()
    panel.show_position_exit({"status": "unavailable", "reason": "Cost basis unavailable"})
    assert "estimate unavailable" in panel.position_exit.text()
    assert "$0.00" not in panel.position_exit.text()
    assert panel.position_exit.toolTip() == "Cost basis unavailable"
    panel.show_position_exit({"status": "flat"})
    assert "no open position" in panel.position_exit.text()


def test_down_entry_price_is_own_side_execution_price(panel):
    estimate = SimpleNamespace(profit=.0031, return_fraction=.0033, filled_shares=1.13,
                               fees=.001, net_proceeds=.941, complete=True)
    panel.show_position_exit({"status": "position", "outcome": "Down", "quantity": 1.13,
                              "entry_price": .83, "cost_basis": .9379, "estimate": estimate})
    assert "1.13 DOWN" in panel.position_exit.text()
    assert "Bought at $0.8300/share" in panel.position_exit.text()
    assert "$0.1700" not in panel.position_exit.text()
    assert "+$0.0031" in panel.position_exit.text()
    assert "Net proceeds $0.9410" in panel.position_exit.text()
    assert "excludes fees" in panel.position_exit.toolTip()
    assert "Remaining cost basis includes entry fees" in panel.position_exit.toolTip()


def test_entry_is_visible_when_exit_unavailable_and_cleared_when_flat(panel):
    panel.show_position_exit({"status": "unavailable", "outcome": "Up", "quantity": 2.5,
                              "entry_price": .39, "reason": "No current bids"})
    assert "estimate unavailable" in panel.position_exit.text()
    assert "2.50 UP · Bought at $0.3900/share" in panel.position_exit.text()
    panel.show_position_exit({"status": "flat"})
    assert "no open position" in panel.position_exit.text()
    assert "Bought at" not in panel.position_exit.text()
    panel.show_position_exit({"status": "unavailable", "outcome": "Up", "quantity": 2.5})
    assert "Entry price unavailable" in panel.position_exit.text()
    assert "$0.0000" not in panel.position_exit.text()
