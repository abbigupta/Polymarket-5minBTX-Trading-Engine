from __future__ import annotations

import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pyqtgraph as pg
from PySide6.QtCore import QDateTime, QTimeZone, Signal, QSize
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QDateTimeEdit, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QSizePolicy,
)

LOCAL = ZoneInfo("America/Chicago")


class CompactPlot(pg.PlotWidget):
    def sizeHint(self):
        return QSize(600, 150)


class CompactTable(QTableWidget):
    def sizeHint(self):
        return QSize(600, 150)


class PerformancePanel(QWidget):
    range_requested = Signal(object, object)
    refresh_requested = Signal()
    expand_requested = Signal()
    METRICS = (
        ("net_realized_pnl", "Realized P/L", "$"), ("win_rate", "Win rate · realized markets", "%"),
        ("profit_factor", "Profit factor", ""), ("max_drawdown", "Realized drawdown", "$"),
        ("fees", "Fees paid", "$"), ("volume", "Traded notional", "$"),
        ("fills", "Fills", "#"), ("markets", "Realized markets", "#"),
        ("average_pnl", "Average P/L per market", "$"), ("roi", "Realized return on cost", "%"),
        ("unrealized_pnl", "Open P/L · now", "$"), ("settlements", "Settlements", "#"),
    )

    def __init__(self) -> None:
        super().__init__()
        self.last_report = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("BTC 5-minute history"))
        self.range_selector = QComboBox()
        for caption, hours in (("Past 1 hour", 1), ("Past 6 hours", 6), ("Past 12 hours", 12),
                               ("Past 24 hours", 24), ("Past week", 168), ("Custom dates", None)):
            self.range_selector.addItem(caption, hours)
        controls.addWidget(self.range_selector)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_requested)
        controls.addWidget(self.refresh_button)
        expand = QPushButton("Expand")
        expand.clicked.connect(self.expand_requested)
        controls.addWidget(expand)
        controls.addStretch()
        layout.addLayout(controls)
        self.custom_range = QWidget()
        custom = QHBoxLayout(self.custom_range)
        custom.setContentsMargins(0, 0, 0, 0)
        self.start_time, self.end_time = QDateTimeEdit(), QDateTimeEdit()
        for caption, widget in (("From", self.start_time), ("To", self.end_time)):
            widget.setCalendarPopup(True)
            widget.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            widget.setTimeZone(QTimeZone(b"America/Chicago"))
            custom.addWidget(QLabel(caption))
            custom.addWidget(widget)
        apply = QPushButton("Apply dates")
        apply.clicked.connect(self._emit_range)
        custom.addWidget(apply)
        custom.addWidget(QLabel("America/Chicago"))
        self.custom_range.hide()
        layout.addWidget(self.custom_range)
        self.status = QLabel("Load your Polymarket US account history to see performance.")
        self.status.setWordWrap(True)
        self.range_label = QLabel()
        self.range_label.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(self.range_label)
        self.labels = {}
        self.metric_cards = []
        self.metric_columns = 6
        grid = QGridLayout()
        self.metric_grid = grid
        for index, (key, caption, _format) in enumerate(self.METRICS):
            card = QWidget()
            box = QVBoxLayout(card)
            box.setContentsMargins(4, 2, 4, 2)
            box.setSpacing(1)
            title = QLabel(caption)
            title.setWordWrap(True)
            title.setStyleSheet("color:#8f9baa;font-size:10px;")
            value = QLabel("—")
            value.setStyleSheet("font-size:16px;font-weight:600;")
            box.addWidget(title)
            box.addWidget(value)
            self.labels[key] = value
            self.metric_cards.append(card)
            grid.addWidget(card, index // 6, index % 6)
        layout.addLayout(grid)
        tabs = QTabWidget()
        tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        tabs.setMinimumHeight(175)
        self.chart = CompactPlot(axisItems={"bottom": pg.DateAxisItem()}, title="Realized P/L · USD")
        self.chart.setMinimumHeight(140)
        self.chart.showGrid(x=True, y=True, alpha=.15)
        self.curve = self.chart.plot(pen=pg.mkPen("#55d187", width=2))
        tabs.addTab(self.chart, "P/L curve")
        self.table = CompactTable(0, 9)
        self.table.setMinimumHeight(140)
        self.table.setHorizontalHeaderLabels(
            ["Local time", "Market (UTC)", "Outcome", "Action", "Contracts", "Price", "Fees", "Realized P/L", "Type"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tabs.addTab(self.table, "Trades & settlements")
        layout.addWidget(tabs, 1)
        self.range_selector.currentIndexChanged.connect(self._preset_changed)
        self._set_dates()

    def resizeEvent(self, event):
        columns = 6 if self.width() >= 850 else 4 if self.width() >= 600 else 2
        if columns != self.metric_columns:
            self.metric_columns = columns
            for index, card in enumerate(self.metric_cards):
                self.metric_grid.removeWidget(card)
                self.metric_grid.addWidget(card, index // columns, index % columns)
        super().resizeEvent(event)

    def _set_dates(self) -> None:
        hours = self.range_selector.currentData()
        if hours is not None:
            end = round(time.time() * 1000)
            self.start_time.setDateTime(QDateTime.fromMSecsSinceEpoch(end - hours * 3_600_000))
            self.end_time.setDateTime(QDateTime.fromMSecsSinceEpoch(end))

    def current_range(self) -> tuple[int, int]:
        self._set_dates()
        return self.start_time.dateTime().toMSecsSinceEpoch(), self.end_time.dateTime().toMSecsSinceEpoch()

    def _preset_changed(self, *_arguments) -> None:
        self.custom_range.setVisible(self.range_selector.currentData() is None)
        if self.range_selector.currentData() is not None:
            self._emit_range()

    def _emit_range(self) -> None:
        start, end = self.current_range()
        if start >= end:
            self.set_error("Choose an end time after the start time.")
        else:
            self.range_requested.emit(start, end)

    def set_loading(self, loading: bool, message: str = "") -> None:
        self.refresh_button.setEnabled(not loading)
        if loading:
            self.status.setText(message or "Loading live US history… previous results stay visible until it completes.")

    def set_error(self, message: str) -> None:
        self.set_loading(False)
        self.status.setText(message)
        self.status.setStyleSheet("color:#f4b942;")

    @staticmethod
    def _format(value, kind: str) -> str:
        if value is None or math.isnan(value):
            return "—"
        if math.isinf(value):
            return "∞"
        if kind == "$":
            return f"{'−' if value < 0 else ''}${abs(value):,.2f}"
        if kind == "%":
            return f"{value:.2%}"
        return f"{value:,}" if kind == "#" else f"{value:.2f}"

    def update_us_performance(self, report: dict) -> None:
        self.last_report = report
        self.set_loading(False)
        self.status.setStyleSheet("color:#8f9baa;")
        self.status.setText(report["source"] + ("\n" + " ".join(report.get("warnings", ())) if report.get("warnings") else ""))
        start = datetime.fromtimestamp(report["start_ms"] / 1000, LOCAL)
        end = datetime.fromtimestamp(report["end_ms"] / 1000, LOCAL)
        updated = datetime.fromtimestamp(report["updated_ms"] / 1000, LOCAL)
        self.range_label.setText(f"{start:%b %d %H:%M:%S %Z} → {end:%b %d %H:%M:%S %Z} · updated {updated:%H:%M:%S %Z}")
        for key, _caption, kind in self.METRICS:
            value = report["metrics"].get(key)
            self.labels[key].setText(self._format(value, kind))
            if key in ("net_realized_pnl", "unrealized_pnl", "average_pnl", "roi"):
                color = "#55d187" if value is not None and value >= 0 else "#ff6b78" if value is not None else "#8f9baa"
                self.labels[key].setStyleSheet(f"font-size:16px;font-weight:600;color:{color};")
        self.labels["win_rate"].setToolTip("Winning realized markets / markets with realized P/L in this range; partial exits count.")
        self.labels["max_drawdown"].setToolTip("Peak-to-trough drawdown of realized P/L in this period; open-position fluctuations are separate.")
        self.labels["fees"].setToolTip("Per-fill commissions from your execution reports, including maker rebates.")
        self.labels["unrealized_pnl"].setToolTip("Current BTC 5-minute position cash value minus remaining cost, including entry fees. Independent of the historical range.")
        self.labels["net_realized_pnl"].setToolTip("Close-fill P/L uses Polymarket's reported cost basis. Settlement P/L includes remaining entry fees. Reported fill P/L may be rounded by Polymarket.")
        points = report["equity_curve"]
        self.curve.setPen(pg.mkPen("#ff6b78" if (report["metrics"].get("net_realized_pnl") or 0) < 0 else "#55d187", width=2))
        self.curve.setData([point[0] / 1000 for point in points], [point[1] for point in points])
        self.chart.setXRange(report["start_ms"] / 1000, report["end_ms"] / 1000, padding=.01)
        self.chart.enableAutoRange(axis="y", enable=True)
        rows = list(reversed(report["trades"]))
        self.table.setRowCount(len(rows))
        for index, trade in enumerate(rows):
            local = datetime.fromtimestamp(trade["timestamp_ms"] / 1000, LOCAL)
            values = (local.strftime("%m-%d %H:%M:%S %Z"), trade["market"].removeprefix("cpc-btc-updown-5m-"),
                      trade["outcome"], trade["side"], f"{trade['quantity']:,.4f}",
                      "—" if trade["price"] is None else f"${trade['price']:.4f}",
                      self._format(trade["fees"], "$"), self._format(trade["pnl"], "$"), trade["kind"])
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(trade["market"])
                if column == 7 and trade["pnl"] is not None:
                    item.setForeground(QColor("#55d187" if trade["pnl"] >= 0 else "#ff6b78"))
                self.table.setItem(index, column, item)
        self.table.resizeColumnsToContents()

    def update_performance(self, values: dict) -> None:
        self.status.setText("Paper journal · simulated performance")
        mapping = {"net_realized_pnl": "realized_pnl", "unrealized_pnl": "unrealized_pnl",
                   "win_rate": "win_rate", "average_pnl": "average_return",
                   "profit_factor": "profit_factor", "max_drawdown": "max_drawdown"}
        for key, _caption, kind in self.METRICS:
            value = len(values.get("trades", ())) if key == "fills" else values.get(mapping.get(key, ""))
            self.labels[key].setText(self._format(value, kind))
        self.curve.setData(values.get("equity_curve", ()))
