import os
import time
from dataclasses import replace
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import btc_quant_core as core
import pyqtgraph as pg
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from gui.charts.buy_percent import BuyPercentChart
from gui.charts.terminal_charts import TerminalCharts
from gui.charts.value_labels import make_value_label, separate_value_labels, update_value_label
from market_data.service import MarketDataService


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_live_badge_is_on_axis_and_guides_keep_exact_endpoint_without_changing_zoom(app):
    plot = pg.PlotWidget()
    plot.resize(800, 420)
    plot.setXRange(0, 10, padding=0)
    plot.setYRange(0, 100, padding=0)
    curve = plot.plot([1, 4.25], [10, 51.23456789])
    badge = make_value_label(plot, "#55d187")
    plot.show()
    update_value_label(plot, badge, curve, lambda value: f"Model {value:.4f}%")
    app.processEvents()
    view = plot.getViewBox()
    assert badge.parentItem() is plot.getAxis("left")
    assert badge.sceneBoundingRect().right() <= view.sceneBoundingRect().left()
    assert badge.raw_value == 51.23456789
    assert badge.source_x == 4.25
    assert badge.guide.getData()[0] == pytest.approx([0, 4.25, 4.25])
    assert badge.guide.getData()[1] == pytest.approx([51.23456789, 51.23456789, 0])
    assert badge.time_label.isVisible()
    plot.setXRange(3, 8, padding=0)
    before = view.viewRange()
    update_value_label(plot, badge, curve, lambda value: f"Model {value:.4f}%")
    assert view.viewRange() == before
    assert badge.guide.getData()[0] == pytest.approx([3, 4.25, 4.25])
    expected_y = plot.getAxis("left").mapFromScene(view.mapViewToScene(QPointF(3, 51.23456789))).y()
    assert badge.axis_y == pytest.approx(expected_y)
    plot.setYRange(60, 100, padding=0)
    assert not badge.isVisible()
    assert not badge.guide.isVisible()
    assert not badge.time_label.isVisible()
    plot.close()


def test_close_probability_badges_use_axis_leaders_without_moving_actual_values(app):
    plot = pg.PlotWidget()
    plot.resize(750, 400)
    plot.setXRange(0, 10, padding=0)
    plot.setYRange(0, 100, padding=0)
    badges = []
    for name, value in (("Model", 50), ("Market", 50.000001), ("MC", 50.001), ("ML", 50.01)):
        curve = plot.plot([1, 5], [value, value])
        badge = make_value_label(plot, "#55d187")
        update_value_label(plot, badge, curve, lambda number, caption=name: f"{caption} {number:.4f}%")
        badges.append(badge)
    plot.show()
    app.processEvents()
    separate_value_labels(plot, badges)
    boxes = [badge.sceneBoundingRect() for badge in badges]
    assert all(not first.intersects(second) for i, first in enumerate(boxes) for second in boxes[i + 1:])
    assert all(box.right() <= plot.getViewBox().sceneBoundingRect().left() for box in boxes)
    for badge in badges:
        assert badge.guide.getData()[1][0] == badge.raw_value
        assert badge.dot.getData()[1][-1] == badge.raw_value
        assert badge.leader.path().elementAt(0).y == pytest.approx(badge.axis_y)
    assert sum(badge.time_label.isVisible() for badge in badges) == 1
    plot.close()


def test_all_chart_badges_follow_source_observations_and_pan_independently(app, tmp_path):
    service = MarketDataService("demo", str(tmp_path / "axis.db"))
    now = round(time.time() * 1000)
    source_ms = now - 1_500
    market = service._make_demo_market(now, 70_000)
    up, down = core.OrderBook(), core.OrderBook()
    up.set_snapshot([core.Level(.50, 10)], [core.Level(.52, 10)], now - 200)
    down.set_snapshot([core.Level(.48, 10)], [core.Level(.50, 10)], now - 100)
    snapshot = replace(
        service.snapshot(), market=market, now_ms=now, price=70_005, threshold=70_000,
        price_history=((market.start_ms, 70_000), (source_ms, 70_005)),
        analytic_probability=.51234567, monte_carlo=SimpleNamespace(probability_up=.5124),
        ml_probability=.5125, up_book=up.snapshot(), down_book=down.snapshot(), book_stale=False,
    )
    chart = TerminalCharts()
    chart.resize(1_300, 720)
    chart.show()
    chart.extra_models.setChecked(True)
    chart.update_snapshot(snapshot, {"Velocity": SimpleNamespace(
        value=.123456789, units="USD/s", source_timestamp_ms=source_ms - 100,
    )})
    app.processEvents()
    for key, curve in (("price", chart.price_curve), ("analytics", chart.derivative_curve),
                       ("analytic", chart.analytic_curve), ("market", chart.market_curve),
                       ("mc", chart.mc_curve), ("ml", chart.ml_curve)):
        assert chart.end_labels[key].source_x == curve.getData()[0][-1]
    assert chart.analytic_curve.getData()[0][-1] == pytest.approx(source_ms / 1000)
    assert chart.market_curve.getData()[0][-1] == pytest.approx((now - 200) / 1000)
    assert chart.derivative_curve.getData()[0][-1] == pytest.approx((source_ms - 100) / 1000)
    chart.follow.setChecked(False)
    untouched = [plot.getViewBox().viewRange() for plot in (chart.derivatives, chart.probability)]
    chart.price.setXRange(now / 1000 - 60, now / 1000 + 10, padding=0)
    assert [plot.getViewBox().viewRange() for plot in (chart.derivatives, chart.probability)] == untouched
    chart.price.getViewBox().mouseDoubleClickEvent(SimpleNamespace(
        button=lambda: Qt.MouseButton.LeftButton, accept=lambda: None,
    ))
    assert [plot.getViewBox().viewRange() for plot in (chart.derivatives, chart.probability)] == untouched
    quote_chart = BuyPercentChart()
    quote_chart.resize(800, 280)
    quote_chart.show()
    quote_chart.update_snapshot(snapshot)
    app.processEvents()
    assert quote_chart.up_label.source_x == pytest.approx((now - 200) / 1000)
    assert quote_chart.down_label.source_x == pytest.approx((now - 100) / 1000)
    assert quote_chart.up_label.guide.getData()[0][-1] == quote_chart.up_curve.getData()[0][-1]
    chart.close()
    quote_chart.close()
    service.stop()
