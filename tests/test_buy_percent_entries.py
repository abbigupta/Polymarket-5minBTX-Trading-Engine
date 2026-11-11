import os
import time
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gui.charts.buy_percent import BuyPercentChart
from market_data.service import MarketDataService


@pytest.fixture
def chart():
    app = QApplication.instance() or QApplication([])
    widget = BuyPercentChart()
    widget.resize(900, 300)
    widget.show()
    widget.follow.setChecked(False)
    widget.plot.setXRange(0, 10, padding=0)
    widget.plot.setYRange(20, 90, padding=0)
    app.processEvents()
    yield widget
    widget.close()
    app.processEvents()


def test_entry_lines_use_each_outcomes_own_price_without_changing_manual_view(chart):
    before = chart.plot.getViewBox().viewRange()
    chart.set_entry_levels([
        {"outcome": "Up", "price": .45, "quantity": 1.25},
        {"outcome": "Down", "price": .83, "quantity": 1.13},
    ])
    up, down = chart.entry_lines[("Up", .45)], chart.entry_lines[("Down", .83)]
    assert up.value() == 45
    assert down.value() == 83
    assert up.label.toPlainText() == "UP bought 45.0000% · 1.25 shares"
    assert down.label.toPlainText() == "DOWN bought 83.0000% · 1.13 shares"
    assert up.pen.color().name() == "#55d187"
    assert down.pen.color().name() == "#f27b87"
    assert up.pen.style() == down.pen.style() == Qt.PenStyle.DashLine
    assert chart.plot.getViewBox().viewRange() == before


def test_duplicate_prices_combine_and_unchanged_refresh_reuses_lines(chart):
    entries = [{"outcome": "Up", "price": .45, "quantity": 1},
               {"outcome": "Up", "price": .45, "quantity": .25},
               {"outcome": "Up", "price": .55, "quantity": 2}]
    chart.set_entry_levels(entries)
    first = chart.entry_lines[("Up", .45)]
    second = chart.entry_lines[("Up", .55)]
    assert "1.25 shares" in first.label.toPlainText()
    assert len(chart.entry_lines) == 2
    item_count = len(chart.plot.items())
    for _ in range(20):
        chart.set_entry_levels(entries)
    assert chart.entry_lines[("Up", .45)] is first
    assert chart.entry_lines[("Up", .55)] is second
    assert len(chart.plot.items()) == item_count
    chart.set_entry_levels([{"outcome": "Up", "price": .45, "quantity": .75}])
    assert list(chart.entry_lines) == [("Up", .45)]
    assert chart.entry_lines[("Up", .45)] is first
    assert "0.75 shares" in first.label.toPlainText()


def test_average_entries_are_explicit_and_flat_removes_all_lines(chart):
    chart.set_entry_levels([{"outcome": "Down", "price": .83, "quantity": 1.13, "is_average": True}])
    assert "DOWN AVG entry 83.0000%" in chart.entry_lines[("Down", .83)].label.toPlainText()
    assert "bought" not in chart.entry_lines[("Down", .83)].label.toPlainText()
    chart.set_entry_levels([])
    assert chart.entry_lines == {}
    chart.set_entry_levels([
        {"outcome": "Up", "price": None, "quantity": 1},
        {"outcome": "Down", "price": float("nan"), "quantity": 1},
        {"outcome": "Up", "price": .5, "quantity": 0},
    ])
    assert chart.entry_lines == {}


def test_market_roll_clears_old_levels_and_ignores_old_market_updates(chart, tmp_path):
    service = MarketDataService("demo", str(tmp_path / "entries.db"))
    try:
        now = round(time.time() * 1000)
        market = service._make_demo_market(now, 70_000)
        snapshot = replace(service.snapshot(), market=market, now_ms=now)
        chart.update_snapshot(snapshot)
        entries = [{"outcome": "Up", "price": .45, "quantity": 1}]
        chart.set_entry_levels(entries, market_id=market.market_id)
        assert chart.entry_lines
        next_market = replace(market, market_id="next-market")
        chart.update_snapshot(replace(snapshot, market=next_market, now_ms=now + 100))
        assert chart.entry_lines == {}
        chart.set_entry_levels(entries, market_id=market.market_id)
        assert chart.entry_lines == {}
        chart.set_entry_levels(entries, market_id=next_market.market_id)
        assert chart.entry_lines
        chart.update_snapshot(replace(snapshot, market=None, now_ms=now + 200))
        assert chart.entry_lines == {}
    finally:
        service.stop()
