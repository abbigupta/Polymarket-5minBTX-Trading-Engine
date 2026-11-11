import os
import time
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from gui.charts.terminal_charts import TerminalCharts
from market_data.service import MarketDataService


def test_multiple_charts_keep_target_context_and_independent_time_ranges(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    service = MarketDataService("demo", str(tmp_path / "charts.db"))
    now = round(time.time() * 1000)
    market = service._make_demo_market(now, 70_000)
    snapshot = replace(
        service.snapshot(), market=market, now_ms=now, price=70_005, threshold=70_000,
        threshold_source="manual user input", analytic_probability=0.6,
        price_history=((market.start_ms, 70_000), (now, 70_005)),
    )
    chart = TerminalCharts()
    chart.resize(1_100, 760)
    chart.show()
    chart.update_snapshot(snapshot, {})
    app.processEvents()
    for mode in ("Side by side", "Grid"):
        chart.layout_selector.setCurrentText(mode)
        app.processEvents()
        assert all(card.isVisible() for card in chart.cards.values())
        assert all("70,000.00" in label.text() for label in chart.reference_labels.values())
        assert all("Manual" in label.text() for label in chart.reference_labels.values())
    chart.follow.setChecked(False)
    chart.layout_selector.setCurrentText("Single")
    chart.chart_selector.setCurrentText("Analytics")
    app.processEvents()
    assert chart.cards["analytics"].isVisible()
    assert not chart.cards["price"].isVisible()
    price_range = chart.price.getViewBox().viewRange()
    probability_range = chart.probability.getViewBox().viewRange()
    start, end = now / 1000 - 25, now / 1000 + 10
    chart.derivatives.setXRange(start, end, padding=0)
    assert chart.price.getViewBox().viewRange() == price_range
    assert chart.probability.getViewBox().viewRange() == probability_range
    chart.update_snapshot(replace(snapshot, now_ms=now + 1_000, threshold=70_010), {})
    assert all("70,010.00" in label.text() for label in chart.reference_labels.values())
    assert chart.derivatives.getViewBox().viewRange()[0] == pytest.approx([start, end])
    assert chart.probability.getViewBox().viewRange()[1] == pytest.approx([-3, 103])
    chart.resize(360, 500)
    chart.layout_selector.setCurrentText("Grid")
    app.processEvents()
    assert chart.size().width() == 360
    chart.close()
    service.stop()
