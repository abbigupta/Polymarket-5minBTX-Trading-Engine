import math
import os
import time
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from gui.widgets.overview import OverviewPanel
from market_data.models import PriceTick
from market_data.service import MarketDataService


NOW = 1_800_000_005_000


def history(prices=(100.0, 104.0, 108.0), latest_ms=NOW):
    return [
        PriceTick(price, latest_ms + offset, latest_ms, "fixture reference")
        for price, offset in zip(prices, (-4_000, -2_000, 0), strict=True)
    ]


@pytest.fixture
def service(tmp_path):
    instance = MarketDataService("demo", str(tmp_path / "projection.db"))
    yield instance
    instance.stop()


def projection(prices=(100.0, 104.0, 108.0), threshold=110.0, remaining=2.0):
    value, _metrics = MarketDataService._crossing_projection(
        history(prices), threshold, remaining, NOW, "fixture reference",
    )
    assert value is not None
    return value


def test_exact_three_second_interpolation_and_inspector_precision() -> None:
    values = (70_000.123456789, 70_000.223456789, 70_000.323456789)
    value, metrics = MarketDataService._crossing_projection(
        history(values), 70_000.373456789, 2.0, NOW + 250, "Polymarket reference",
    )
    assert value is not None
    expected_start = (values[0] + values[1]) / 2
    expected_velocity = (values[2] - expected_start) / 3
    assert value.window_start_price == pytest.approx(expected_start, abs=1e-10)
    assert value.average_velocity == pytest.approx(expected_velocity, abs=1e-11)
    assert value.projected_price == pytest.approx(values[2] + expected_velocity * 2, abs=1e-10)
    assert {metric.name for metric in metrics} == {
        "3s Average Velocity", "3s Projected Expiry Price", "3s Time to Beat",
    }
    for metric in metrics:
        inputs = dict(metric.inputs)
        assert inputs["window_start_price"] == value.window_start_price
        assert inputs["current_price"] == values[-1]
        assert inputs["threshold"] == 70_000.373456789
        assert inputs["window_seconds"] == 3
        assert inputs["feed_age_ms"] == 250
        assert metric.lookback == "last exact 3 seconds"
        assert metric.source_timestamp_ms == NOW
        assert metric.calculation_timestamp_ms == NOW + 250
        assert metric.data_source == "Polymarket reference"
        assert metric.precision == 15


@pytest.mark.parametrize(
    ("prices", "threshold", "remaining", "crosses", "crossing_time"),
    [
        ((100, 104, 108), 110, 2, True, 1),
        ((110, 106, 102), 100, 2, True, 1),
        ((100, 104, 108), 110, 1, False, 1),
        ((100, 104, 108), 100, 2, False, math.nan),
        ((108, 108, 108), 110, 2, False, math.nan),
    ],
)
def test_crossing_verdicts(prices, threshold, remaining, crosses, crossing_time) -> None:
    value = projection(prices, threshold, remaining)
    assert value.crosses_before_expiry is crosses
    if math.isnan(crossing_time):
        assert math.isnan(value.seconds_to_cross)
    else:
        assert value.seconds_to_cross == pytest.approx(crossing_time)


@pytest.mark.parametrize(
    ("ticks", "threshold", "remaining", "now_ms"),
    [
        ([], 110, 2, NOW),
        (history(), None, 2, NOW),
        (history(), 110, 0, NOW),
        (history(), 110, 2, NOW + 3_001),
        ([PriceTick(100, NOW - 2_999, NOW, "fixture"), history()[-1]], 110, 2, NOW),
    ],
)
def test_projection_unavailable_for_stale_missing_or_incomplete_data(ticks, threshold, remaining, now_ms) -> None:
    assert MarketDataService._crossing_projection(
        ticks, threshold, remaining, now_ms, "fixture",
    ) == (None, [])


def test_projection_uses_full_history_independent_of_analytics_window_and_manual_target(service) -> None:
    now = round(time.time() * 1000)
    service.market = replace(service._make_demo_market(now, 110), start_ms=now - 60_000, end_ms=now + 10_000)
    service.threshold = 110
    service.histories["demo"].extend(history(latest_ms=now - 1_000))
    service.set_window(1)
    service._start_thread(service._analytics_loop, "projection-test")

    def wait_for(predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            snapshot = service.snapshot()
            if predicate(snapshot):
                return snapshot
            time.sleep(0.005)
        pytest.fail("analytics did not publish the expected projection")

    initial = wait_for(lambda snapshot: snapshot.velocity_projection is not None)
    assert initial.velocity_projection.average_velocity == pytest.approx(2)
    assert initial.velocity_projection.crosses_before_expiry
    service.set_manual_threshold(100)
    manual = wait_for(lambda snapshot: snapshot.threshold_source == "manual user input")
    assert manual.velocity_projection.threshold == 100
    assert manual.velocity_projection.average_velocity == pytest.approx(2)
    assert not manual.velocity_projection.crosses_before_expiry
    assert math.isnan(manual.velocity_projection.seconds_to_cross)
    metric = next(metric for metric in manual.metrics if metric.name == "3s Average Velocity")
    assert dict(metric.inputs)["threshold"] == 100
    service._append_tick("demo", PriceTick(107, now, now, "fixture reference"))
    updated = wait_for(lambda snapshot: snapshot.price == 107)
    assert updated.velocity_projection.average_velocity == pytest.approx(1)
    assert updated.velocity_projection.threshold == 100


@pytest.mark.parametrize(
    ("prices", "threshold", "remaining", "text"),
    [
        ((100, 104, 108), 110, 2, "YES → UP in 1.00s"),
        ((110, 106, 102), 100, 2, "YES → DOWN in 1.00s"),
        ((100, 104, 108), 110, 1, "NO · needs 1.00s / 1.0s left"),
        ((100, 104, 108), 100, 2, "NO · flat or moving away"),
        ((108, 108, 108), 110, 2, "NO · flat or moving away"),
    ],
)
def test_overview_crossing_text_and_inspector_click(service, prices, threshold, remaining, text) -> None:
    app = QApplication.instance() or QApplication([])
    panel = OverviewPanel()
    value = projection(prices, threshold, remaining)
    panel._update_crossing(replace(service.snapshot(), velocity_projection=value))
    assert text in panel.crossing.text()
    assert f"{value.average_velocity:+.4f} $/s" in panel.crossing.text()
    selected = []
    panel.metric_selected.connect(selected.append)
    panel.crossing.click()
    assert selected == ["3s Average Velocity"]
    panel._update_crossing(replace(service.snapshot(), velocity_projection=None))
    assert "Waiting for 3 seconds" in panel.crossing.text()
    assert "YES" not in panel.crossing.text()
    panel.close()
    app.processEvents()
