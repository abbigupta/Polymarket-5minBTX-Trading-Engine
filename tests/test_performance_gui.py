import os
import time
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QApplication

from gui.widgets.performance import PerformancePanel
from trading.history import performance_report


def test_performance_ranges_use_epoch_milliseconds_and_custom_dates():
    app = QApplication.instance() or QApplication([])
    panel = PerformancePanel()
    requested = []
    panel.range_requested.connect(lambda start, end: requested.append((start, end)))
    for hours in (1, 6, 12, 24, 168):
        panel.range_selector.setCurrentIndex(panel.range_selector.findData(hours))
        start, end = panel.current_range()
        assert end - start == hours * 3_600_000
        assert end > 1_000_000_000_000
    panel.range_selector.setCurrentIndex(5)
    start, end = 1_800_000_000_000, 1_800_000_123_000
    panel.start_time.setDateTime(QDateTime.fromMSecsSinceEpoch(start))
    panel.end_time.setDateTime(QDateTime.fromMSecsSinceEpoch(end))
    panel._emit_range()
    assert requested[-1] == (start, end)
    assert panel.current_range() == (start, end)
    panel.close()
    app.processEvents()


def test_loading_and_error_keep_last_report_and_missing_metrics_are_dash():
    app = QApplication.instance() or QApplication([])
    panel = PerformancePanel()
    now = round(time.time() * 1000)
    report = performance_report([], now - 3_600_000, now)
    report["metrics"]["unrealized_pnl"] = None
    panel.update_us_performance(report)
    assert panel.labels["net_realized_pnl"].text() == "$0.00"
    assert panel.labels["unrealized_pnl"].text() == "—"
    assert panel.labels["win_rate"].text() == "—"
    panel.set_loading(True)
    assert not panel.refresh_button.isEnabled()
    assert panel.last_report is report
    panel.set_error("Rate limited; previous report retained.")
    assert panel.refresh_button.isEnabled()
    assert panel.labels["net_realized_pnl"].text() == "$0.00"
    assert "CDT" in panel.range_label.text() or "CST" in panel.range_label.text()
    panel.close()
    app.processEvents()


def test_history_worker_keeps_ui_responsive_and_only_displays_latest_range(tmp_path, monkeypatch):
    from gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(MainWindow, "_restore_workspace", lambda self: None)
    monkeypatch.setattr(MainWindow, "_save_workspace", lambda self: None)
    window = MainWindow("demo", str(tmp_path / "history.db"))
    window.timer.stop()
    window.mode, window.service.venue = "live", "us"
    entered, release = threading.Event(), threading.Event()

    class History:
        stop_event = threading.Event()
        calls = []

        def fetch(self, start, end, **kwargs):
            self.calls.append((start, end, threading.get_ident()))
            if len(self.calls) == 1:
                entered.set()
                assert release.wait(3)
            return performance_report([], start, end)

    window.history_service = History()
    now = round(time.time() * 1000)
    try:
        began = time.monotonic()
        window._request_performance(now - 3_600_000, now)
        assert time.monotonic() - began < .2
        assert entered.wait(1)
        window._request_performance(now - 6 * 3_600_000, now)
        release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            app.processEvents()
            if window.performance.last_report is not None:
                break
            time.sleep(.005)
        assert window.performance.last_report["start_ms"] == now - 6 * 3_600_000
        assert len(window.history_service.calls) == 2
        assert all(call[2] != threading.get_ident() for call in window.history_service.calls)
    finally:
        release.set()
        window.close()
        app.processEvents()
