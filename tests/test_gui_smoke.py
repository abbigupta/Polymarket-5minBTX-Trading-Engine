import os
import time
from dataclasses import replace
from types import SimpleNamespace

import btc_quant_core as core

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QPointF

from gui.main_window import MainWindow
from gui.charts.terminal_charts import TerminalCharts
from gui.charts.buy_percent import BuyPercentChart
from market_data.service import MarketDataService


def test_window_starts(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow("demo", str(tmp_path / "terminal.db"))
    assert "DEMO" in window.windowTitle()
    window.close()
    app.processEvents()


def test_chart_marks_exact_target_and_preserves_manual_zoom(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    service = MarketDataService("demo", str(tmp_path / "chart.db"))
    now = round(time.time() * 1000)
    market = service._make_demo_market(now, 70_000)
    snapshot = replace(
        service.snapshot(), market=market, now_ms=now, price=70_005, threshold=70_000,
        price_stale=False, price_history=((market.start_ms, 70_000), (now, 70_005)),
    )
    chart = TerminalCharts()
    chart.resize(800, 600)
    chart.show()
    chart.update_snapshot(snapshot, {})
    assert chart.start_line.value() == market.start_ms / 1000
    assert chart.threshold_line.value() == 70_000
    assert "70,000.00" in chart.threshold_line.label.toPlainText()
    chart.follow.setChecked(False)
    chart.price.setXRange(now / 1000 - 20, now / 1000 + 10, padding=0)
    chart.price.setYRange(69_980, 70_020, padding=0)
    app.processEvents()
    before = chart.price.getViewBox().viewRange()
    chart.update_snapshot(replace(snapshot, now_ms=now + 1000, price=69_999), {})
    assert chart.price.getViewBox().viewRange() == before
    assert "-1.00" in chart.change_label.text()
    chart.fit_market()
    assert chart.price.getViewBox().viewRange()[0][0] <= market.start_ms / 1000
    chart.close()
    service.stop()


def test_precise_curve_labels_and_live_buy_quotes(tmp_path):
    app = QApplication.instance() or QApplication([])
    service = MarketDataService("demo", str(tmp_path / "labels.db"))
    now = round(time.time() * 1000)
    market = service._make_demo_market(now, 70_000)
    up = core.OrderBook()
    down = core.OrderBook()
    up.set_snapshot([core.Level(.47, 10)], [core.Level(.49, 10)], now)
    down.set_snapshot([core.Level(.51, 10)], [core.Level(.53, 10)], now)
    snapshot = replace(
        service.snapshot(), market=market, now_ms=now, price=70_005, threshold=70_000,
        threshold_source="manual user input", analytic_probability=.51234567,
        price_stale=False, book_stale=False, up_book=up.snapshot(), down_book=down.snapshot(),
        price_history=((market.start_ms, 70_000), (now, 70_005)),
    )
    charts = TerminalCharts()
    charts.show()
    charts.update_snapshot(snapshot, {"Velocity": SimpleNamespace(value=.123456789, units="USD/s")})
    assert "51.2346%" in charts.end_labels["analytic"].toPlainText()
    assert "+0.12345679" in charts.end_labels["analytics"].toPlainText()
    assert all("70,000.00" in label.text() and "Manual" in label.text()
               for label in charts.reference_labels.values())
    app.processEvents()
    position = charts.probability.getViewBox().mapViewToScene(QPointF(now / 1000, 51.234567))
    charts._hover((position,), charts.probability)
    assert "51.234567%" in charts.hover_label.text()
    charts.layout_selector.setCurrentText("Grid")
    assert charts.workspace_state()["layout"] == "Grid"
    quotes = BuyPercentChart()
    quotes.show()
    quotes.update_snapshot(snapshot)
    assert quotes.up_label.toPlainText() == "UP 49.0000%"
    assert quotes.down_label.toPlainText() == "DOWN 53.0000%"
    assert "70,000.00" in quotes.target.text()
    charts.close()
    quotes.close()
    service.stop()
    app.processEvents()
