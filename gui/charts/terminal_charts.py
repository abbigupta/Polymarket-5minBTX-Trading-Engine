from __future__ import annotations

import math
from collections import deque
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from market_data.candles import build_candles
from market_data.service import TerminalSnapshot

from .candlestick import CandlestickItem
from .value_labels import make_value_label, separate_value_labels, update_value_label

GREEN = "#55d187"
RED = "#f27b87"
BLUE = "#43a6ff"


class TerminalCharts(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet(
            "QSplitter::handle { background: #1b2633; }"
            "QSplitter::handle:hover { background: #43a6ff; }"
        )
        self.snapshot: TerminalSnapshot | None = None
        self.market_id = ""
        self.points: tuple[tuple[int, float], ...] = ()
        self.derivative_history = deque(maxlen=3_000)
        self.probability_rows = deque(maxlen=3_000)
        self.probability_series = {"analytic": self.probability_rows,
                                   "mc": deque(maxlen=3_000), "market": deque(maxlen=3_000),
                                   "ml": deque(maxlen=3_000)}
        self.last_sample_ms = 0
        self.target_key = None
        self.reference_labels: dict[str, QLabel] = {}
        self.reference_changes: dict[str, QLabel] = {}
        self.chart_values: dict[str, QLabel] = {}
        self.price_label = QLabel("BTC price  —")
        self.price_label.setStyleSheet("font-size: 25px; font-weight: 600;")
        self.beat_label = QLabel("Price to beat  —")
        self.change_label = QLabel("Waiting for Polymarket price")
        self.source_label = QLabel()
        self.source_label.setWordWrap(True)
        self.beat_label.setWordWrap(True)
        self.change_label.setWordWrap(True)
        summary = QVBoxLayout()
        summary.addWidget(self.price_label)
        details = QHBoxLayout()
        details.addWidget(self.beat_label, 1)
        details.addWidget(self.change_label, 1)
        summary.addLayout(details)

        controls = QHBoxLayout()
        self.fit_button = QPushButton("Fit market")
        self.center_button = QPushButton("Center price")
        self.follow = QCheckBox("Follow live")
        self.follow.setChecked(True)
        self.style_selector = QComboBox()
        self.style_selector.addItems(["Line", "5s candles"])
        controls.addWidget(self.fit_button)
        controls.addWidget(self.center_button)
        controls.addWidget(self.follow)
        controls.addStretch()
        tools = QHBoxLayout()
        tools.addWidget(self.style_selector)
        hint = QLabel("Drag to pan · Scroll to zoom · Double-click to fit")
        hint.setWordWrap(True)
        tools.addWidget(hint, 1)
        self.layout_selector = QComboBox()
        self.layout_selector.addItems(["Single", "Side by side", "Grid"])
        self.layout_selector.setCurrentText("Side by side")
        self.chart_selector = QComboBox()
        self.chart_selector.addItems(["BTC price", "Analytics", "Probability"])
        view_controls = QHBoxLayout()
        view_controls.addWidget(QLabel("Layout"))
        view_controls.addWidget(self.layout_selector)
        view_controls.addWidget(self.chart_selector, 1)
        self.visible_charts = QWidget()
        visible_layout = QHBoxLayout(self.visible_charts)
        visible_layout.setContentsMargins(0, 0, 0, 0)
        self.chart_checks: dict[str, QCheckBox] = {}
        for key, title in (("price", "BTC price"), ("analytics", "Analytics"), ("probability", "Probability")):
            check = QCheckBox(title)
            check.setChecked(True)
            check.toggled.connect(self._rebuild_layout)
            self.chart_checks[key] = check
            visible_layout.addWidget(check)
        visible_layout.addStretch()
        self.price = self._plot("BTC price", "USD")
        self.price_curve = self.price.plot(pen=pg.mkPen(BLUE, width=2))
        self.up_curve = self.price.plot(pen=pg.mkPen(GREEN, width=2.5), connect="finite")
        self.down_curve = self.price.plot(pen=pg.mkPen(RED, width=2.5), connect="finite")
        self.last_point = self.price.plot(pen=None, symbol="o", symbolSize=7, symbolBrush=BLUE)
        self.candles = CandlestickItem()
        self.price.addItem(self.candles)
        self.candles.hide()
        self.threshold_line = pg.InfiniteLine(
            angle=0, pen=pg.mkPen("#b7bec9", width=1, style=Qt.PenStyle.DashLine),
            label="Price to beat  {value:,.2f}",
            labelOpts={"position": 0.02, "color": "#b7bec9", "fill": "#10171f",
                       "anchors": [(0, 0), (0, 1)]},
        )
        self.start_line = pg.InfiniteLine(
            angle=90, pen=pg.mkPen("#7c8ca0", style=Qt.PenStyle.DashLine),
            label="Market opened", labelOpts={"position": 0.95, "color": "#9ba8b8"},
        )
        self.end_line = pg.InfiniteLine(
            angle=90, pen=pg.mkPen("#516071", style=Qt.PenStyle.DotLine),
            label="Close", labelOpts={"position": 0.95, "color": "#7c8ca0",
                                      "anchors": [(1, 0.5), (1, 0.5)]},
        )
        self.current_line = pg.InfiniteLine(angle=0, pen=pg.mkPen(BLUE, style=Qt.PenStyle.DotLine))
        for item in (self.threshold_line, self.start_line, self.end_line, self.current_line):
            self.price.addItem(item, ignoreBounds=True)
            item.hide()

        self.derivative_selector = QComboBox()
        self.derivative_selector.addItems([
            "Velocity", "Acceleration", "Realized Volatility", "Moving Average Slope",
        ])
        self.derivatives = self._plot("Velocity", "USD/s")
        self.derivative_curve = self.derivatives.plot(pen=pg.mkPen(BLUE, width=2))
        self.probability = self._plot("UP probability", "Probability (%)")
        self.probability.addLegend()
        self.probability.setYRange(0, 100, padding=0.03)
        self.analytic_curve = self.probability.plot(pen=pg.mkPen(GREEN, width=2), name="Analytical")
        self.mc_curve = self.probability.plot(pen=pg.mkPen(BLUE))
        self.market_curve = self.probability.plot(pen=pg.mkPen("#f4b942"), name="Market midpoint")
        self.ml_curve = self.probability.plot(pen=pg.mkPen("#bb99ff"))
        self.mc_curve.hide()
        self.ml_curve.hide()
        self.extra_models = QCheckBox("Extra models")
        self.extra_models.toggled.connect(self._show_extra_models)
        self.probability.addItem(pg.InfiniteLine(
            pos=50, angle=0, pen=pg.mkPen("#596678", style=Qt.PenStyle.DotLine),
            label="50%", labelOpts={"position": 0.95, "color": "#8794a6"},
        ), ignoreBounds=True)
        self.cards = {
            "price": self._card("price", "BTC PRICE", self.price),
            "analytics": self._card("analytics", "ANALYTICS", self.derivatives, self.derivative_selector),
            "probability": self._card("probability", "UP PROBABILITY", self.probability, self.extra_models),
        }
        self.end_labels = {
            "price": make_value_label(self.price, BLUE),
            "analytics": make_value_label(self.derivatives, BLUE),
            "analytic": make_value_label(self.probability, GREEN),
            "market": make_value_label(self.probability, "#f4b942"),
            "mc": make_value_label(self.probability, BLUE),
            "ml": make_value_label(self.probability, "#bb99ff"),
        }
        self.plots = (self.price, self.derivatives, self.probability)
        self.market_lines = [(self.start_line, self.end_line)]
        for plot in (self.derivatives, self.probability):
            start_line = pg.InfiniteLine(
                angle=90, pen=pg.mkPen("#7c8ca0", style=Qt.PenStyle.DashLine),
            )
            end_line = pg.InfiniteLine(
                angle=90, pen=pg.mkPen("#516071", style=Qt.PenStyle.DotLine),
            )
            for line in (start_line, end_line):
                plot.addItem(line, ignoreBounds=True)
                line.hide()
            self.market_lines.append((start_line, end_line))
        self.viewport = QScrollArea()
        self.viewport.setWidgetResizable(True)
        self.viewport.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.viewport.setMinimumSize(0, 180)
        self.hover_label = QLabel("Move over the chart to inspect price and time.")
        self.hover_label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 6)
        self.summary_widget = QWidget()
        self.summary_widget.setLayout(summary)
        summary.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.summary_widget)
        layout.addWidget(self.source_label)
        layout.addLayout(controls)
        layout.addLayout(tools)
        layout.addLayout(view_controls)
        layout.addWidget(self.visible_charts)
        layout.addWidget(self.viewport, 1)
        layout.addWidget(self.hover_label)
        self.fit_button.clicked.connect(self.fit_market)
        self.center_button.clicked.connect(self.center_price)
        self.follow.toggled.connect(self._follow_changed)
        self.style_selector.currentIndexChanged.connect(self._style_changed)
        self.derivative_selector.currentTextChanged.connect(self._update_derivative)
        self.layout_selector.currentTextChanged.connect(self._rebuild_layout)
        self.chart_selector.currentIndexChanged.connect(self._rebuild_layout)
        self.mouse_proxies = []
        for plot in self.plots:
            self.mouse_proxies.append(pg.SignalProxy(
                plot.scene().sigMouseMoved, rateLimit=30,
                slot=lambda arguments, chart=plot: self._hover(arguments, chart),
            ))
            plot.getViewBox().sigRangeChangedManually.connect(self._manual_range)
        self._rebuild_layout()

    def _card(
        self, key: str, title: str, plot: pg.PlotWidget, selector: QWidget | None = None,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("chart_card")
        card.setStyleSheet("QFrame#chart_card { border: 1px solid #2a3542; border-radius: 5px; }")
        card.setMinimumSize(245, 230)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 8, 8, 5)
        layout.setSpacing(5)
        heading = QHBoxLayout()
        heading.addWidget(QLabel(title))
        value = QLabel("—")
        value.setAlignment(Qt.AlignmentFlag.AlignRight)
        value.setStyleSheet("font-size: 16px; font-weight: 600;")
        heading.addWidget(value, 1)
        layout.addLayout(heading)
        reference = QLabel("Price to beat  unavailable")
        reference.setWordWrap(True)
        reference.setStyleSheet("color: #b7bec9;")
        change = QLabel("Waiting for reference price")
        change.setWordWrap(True)
        layout.addWidget(reference)
        layout.addWidget(change)
        if selector:
            layout.addWidget(selector)
        layout.addWidget(plot, 1)
        self.reference_labels[key] = reference
        self.reference_changes[key] = change
        self.chart_values[key] = value
        return card

    def _rebuild_layout(self, *_arguments) -> None:
        if not hasattr(self, "cards"):
            return
        old = self.viewport.takeWidget()
        for card in self.cards.values():
            card.hide()
            card.setParent(self)
        if old:
            old.deleteLater()
        mode = self.layout_selector.currentText()
        single = mode == "Single"
        self.chart_selector.setVisible(single)
        self.visible_charts.setVisible(not single)
        self.summary_widget.hide()
        keys = (
            [list(self.cards)[self.chart_selector.currentIndex()]] if single
            else [key for key, check in self.chart_checks.items() if check.isChecked()]
        )
        if not keys:
            self.chart_checks["price"].blockSignals(True)
            self.chart_checks["price"].setChecked(True)
            self.chart_checks["price"].blockSignals(False)
            keys = ["price"]
        orientation = Qt.Orientation.Vertical if mode == "Grid" and len(keys) > 2 else Qt.Orientation.Horizontal
        self.chart_splitter = QSplitter(orientation)
        self.chart_splitter.setChildrenCollapsible(False)
        self.chart_splitter.setHandleWidth(6)
        if orientation == Qt.Orientation.Vertical:
            self.chart_splitter.addWidget(self.cards[keys[0]])
            row = QSplitter(Qt.Orientation.Horizontal)
            row.setChildrenCollapsible(False)
            row.setHandleWidth(6)
            for key in keys[1:]:
                row.addWidget(self.cards[key])
            self.chart_splitter.addWidget(row)
        else:
            for key in keys:
                self.chart_splitter.addWidget(self.cards[key])
        for key in keys:
            self.cards[key].show()
        self.chart_splitter.setSizes([1_000] * self.chart_splitter.count())
        self.viewport.setWidget(self.chart_splitter)

    def workspace_state(self) -> dict:
        return {
            "layout": self.layout_selector.currentText(),
            "single": self.chart_selector.currentIndex(),
            "visible": [key for key, check in self.chart_checks.items() if check.isChecked()],
            "sizes": self.chart_splitter.sizes(),
        }

    def restore_workspace(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        self.layout_selector.setCurrentText(state.get("layout", "Side by side"))
        self.chart_selector.setCurrentIndex(int(state.get("single", 0)))
        for key, check in self.chart_checks.items():
            check.blockSignals(True)
            check.setChecked(key in state.get("visible", self.cards))
            check.blockSignals(False)
        self._rebuild_layout()
        if state.get("sizes"):
            self.chart_splitter.setSizes([int(size) for size in state["sizes"]])

    def _plot(self, title: str, units: str) -> pg.PlotWidget:
        plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        plot.setToolTip(title)
        plot.setMinimumSize(225, 145)
        plot.setLabel("left", units)
        plot.getAxis("left").enableAutoSIPrefix(False)
        plot.showGrid(x=True, y=True, alpha=0.15)
        plot.setMenuEnabled(False)
        plot.hideButtons()
        view = plot.getViewBox()
        view.setMouseMode(pg.ViewBox.PanMode)
        view.disableAutoRange()
        view.setLimits(minXRange=2, minYRange=0.01)
        original_double_click = view.mouseDoubleClickEvent

        def double_click(event):
            if event.button() == Qt.MouseButton.LeftButton:
                self.follow.setChecked(False)
                self._fit_plots((plot,))
                event.accept()
            else:
                original_double_click(event)

        view.mouseDoubleClickEvent = double_click
        return plot

    def _manual_range(self, *_arguments) -> None:
        self.follow.setChecked(False)

    def _show_extra_models(self, visible: bool) -> None:
        for curve, name in ((self.mc_curve, "Monte Carlo"), (self.ml_curve, "ML")):
            curve.setVisible(visible)
            if visible:
                self.probability.plotItem.legend.addItem(curve, name)
            else:
                self.probability.plotItem.legend.removeItem(curve)
        self._update_end_labels()

    def _follow_changed(self, checked: bool) -> None:
        if checked:
            self.fit_market()

    def fit_market(self) -> None:
        self._fit_plots(self.plots)

    def _fit_plots(self, plots) -> None:
        snapshot = self.snapshot
        if snapshot is None:
            return
        if snapshot.market:
            start = snapshot.market.start_ms / 1000
            end = snapshot.market.end_ms / 1000
        elif self.points:
            start, end = self.points[0][0] / 1000, self.points[-1][0] / 1000
        else:
            return
        for plot in plots:
            plot.setXRange(start, max(start + 10, end), padding=0.025)
        values = [price for _, price in self.points]
        values.extend(value for value in (snapshot.price, snapshot.threshold) if value is not None)
        if values and self.price in plots:
            low, high = min(values), max(values)
            padding = max((high - low) * 0.15, max(values) * 0.0001, 1.0)
            self.price.setYRange(low - padding, high + padding, padding=0)
        if self.derivatives in plots:
            self.derivatives.enableAutoRange(axis="y", enable=True)
        if self.probability in plots:
            self.probability.setYRange(0, 100, padding=0.03)

    def center_price(self) -> None:
        if self.snapshot is None or self.snapshot.price is None:
            return
        self.follow.setChecked(False)
        x_range, y_range = self.price.getViewBox().viewRange()
        x = (self.points[-1][0] if self.points else self.snapshot.now_ms) / 1000
        half_x = max((x_range[1] - x_range[0]) / 2, 5)
        half_y = max((y_range[1] - y_range[0]) / 2, 1)
        self.price.setXRange(x - half_x, x + half_x, padding=0)
        self.price.setYRange(self.snapshot.price - half_y, self.snapshot.price + half_y, padding=0)

    def _style_changed(self, *_arguments) -> None:
        candles = self.style_selector.currentIndex() == 1
        self.candles.setVisible(candles)
        for curve in (self.price_curve, self.up_curve, self.down_curve):
            curve.setVisible(not candles)
        self._update_end_labels()

    def _hover(self, arguments, plot: pg.PlotWidget) -> None:
        position = arguments[0]
        if plot.sceneBoundingRect().contains(position):
            point = plot.getViewBox().mapSceneToView(position)
            try:
                timestamp = datetime.fromtimestamp(point.x()).astimezone().strftime("%H:%M:%S %Z")
            except (ValueError, OSError):
                return
            values = []
            for name, curve in self._plot_curves(plot):
                x, y = curve.getData()
                if x is None or not len(x) or not curve.isVisible():
                    continue
                index = int(np.argmin(np.abs(x - point.x())))
                if not math.isfinite(float(y[index])):
                    continue
                timestamp = datetime.fromtimestamp(float(x[index])).astimezone().strftime("%H:%M:%S.%f")[:-3]
                value = (f"${y[index]:,.2f}" if plot is self.price else
                         f"{y[index]:.6f}%" if plot is self.probability else f"{y[index]:.10g}")
                values.append(f"{name} {value}")
            self.hover_label.setText(f"{timestamp}   {' · '.join(values) or 'No recorded sample'}")

    def _plot_curves(self, plot):
        if plot is self.price:
            return [("BTC", self.price_curve)]
        if plot is self.derivatives:
            return [(self.derivative_selector.currentText(), self.derivative_curve)]
        return [("Model", self.analytic_curve), ("Market", self.market_curve),
                ("Monte Carlo", self.mc_curve), ("ML", self.ml_curve)]

    def _update_end_labels(self) -> None:
        self.end_labels["price"].allow_hidden_curve = self.style_selector.currentIndex() == 1
        update_value_label(self.price, self.end_labels["price"], self.price_curve,
                           lambda value: f"${value:,.2f}")
        update_value_label(self.derivatives, self.end_labels["analytics"], self.derivative_curve,
                           lambda value: f"{value:+.8g}")
        for key, name, curve in (
            ("analytic", "Model", self.analytic_curve),
            ("market", "Market", self.market_curve),
            ("mc", "MC", self.mc_curve),
            ("ml", "ML", self.ml_curve),
        ):
            update_value_label(self.probability, self.end_labels[key], curve,
                               lambda value, caption=name: f"{caption} {value:.4f}%")
        separate_value_labels(self.probability, [self.end_labels[key] for key in ("analytic", "market", "mc", "ml")])

    def update_snapshot(self, snapshot: TerminalSnapshot, metrics: dict) -> None:
        changed_market = (snapshot.market.market_id if snapshot.market else "") != self.market_id
        self.snapshot = snapshot
        if changed_market:
            self.market_id = snapshot.market.market_id if snapshot.market else ""
            self.derivative_history.clear()
            for series in self.probability_series.values():
                series.clear()
            for curve in (self.analytic_curve, self.mc_curve, self.market_curve, self.ml_curve):
                curve.clear()
            self.last_sample_ms = 0
            self.follow.setChecked(True)
        target_key = (snapshot.market.market_id if snapshot.market else "", snapshot.threshold)
        if target_key != self.target_key:
            for series in self.probability_series.values():
                series.clear()
            for curve in (self.analytic_curve, self.mc_curve, self.market_curve, self.ml_curve):
                curve.clear()
            self.last_sample_ms = 0
            self.target_key = target_key
        market = snapshot.market
        self.points = tuple(
            (timestamp, price) for timestamp, price in snapshot.price_history
            if market is None or market.start_ms <= timestamp <= market.end_ms
        )
        x = np.asarray([timestamp / 1000 for timestamp, _ in self.points])
        y = np.asarray([price for _, price in self.points])
        self.price_curve.setPen(pg.mkPen(BLUE if snapshot.threshold is None else "#728291", width=1.5))
        self.price_curve.setData(x, y)
        if snapshot.threshold is not None:
            self.up_curve.setData(x, np.where(y >= snapshot.threshold, y, np.nan))
            self.down_curve.setData(x, np.where(y < snapshot.threshold, y, np.nan))
        else:
            self.up_curve.clear()
            self.down_curve.clear()
        origin = market.start_ms if market else (self.points[0][0] if self.points else 0)
        if self.style_selector.currentIndex() == 1:
            self.candles.set_candles(build_candles(self.points, 5_000), origin, 5_000)
        if self.points:
            self.last_point.setData([x[-1]], [y[-1]])
        else:
            self.last_point.clear()
        if snapshot.threshold is not None:
            self.threshold_line.setValue(snapshot.threshold)
            self.threshold_line.label.setText(f"Price to beat  ${snapshot.threshold:,.2f}")
        self.threshold_line.setVisible(snapshot.threshold is not None)
        for start_line, end_line in self.market_lines:
            if market:
                start_line.setValue(market.start_ms / 1000)
                end_line.setValue(market.end_ms / 1000)
            start_line.setVisible(market is not None)
            end_line.setVisible(market is not None)
        if market:
            opened = datetime.fromtimestamp(market.start_ms / 1000).astimezone().strftime("%H:%M %Z")
            self.start_line.label.setFormat(f"Opened {opened}")
            self.start_line.label.setText(f"Opened {opened}")
        self.current_line.hide()
        if snapshot.price is not None:
            self.current_line.setValue(snapshot.price)
        self._update_summary(snapshot)
        if snapshot.now_ms - self.last_sample_ms >= 100:
            self.last_sample_ms = snapshot.now_ms
            sample_ms = self.points[-1][0] if self.points else snapshot.now_ms
            if self.derivative_history and self.derivative_history[-1][0] == sample_ms / 1000:
                self.derivative_history.pop()
            self.derivative_history.append((sample_ms / 1000, {
                name: (metric.value, metric.units, getattr(metric, "source_timestamp_ms", sample_ms))
                for name, metric in metrics.items()
            }))
            self._update_derivative()
            for key, curve, value, timestamp in (
                ("analytic", self.analytic_curve, snapshot.analytic_probability, sample_ms),
                ("mc", self.mc_curve, snapshot.monte_carlo.probability_up if snapshot.monte_carlo else None, sample_ms),
                ("market", self.market_curve, snapshot.up_book.midpoint, snapshot.up_book.timestamp_ms),
                ("ml", self.ml_curve, snapshot.ml_probability, sample_ms),
            ):
                if not timestamp:
                    continue
                rows = self.probability_series[key]
                if rows and rows[-1][0] == timestamp / 1000:
                    rows.pop()
                rows.append((timestamp / 1000, value * 100 if value is not None else math.nan))
                curve.setData([row[0] for row in rows], [row[1] for row in rows])
        if changed_market or self.follow.isChecked():
            self.fit_market()
        self._update_end_labels()

    def _update_derivative(self, *_arguments) -> None:
        name = self.derivative_selector.currentText()
        values_by_time = {values[name][2] / 1000: values[name][:2]
                          for _timestamp, values in self.derivative_history if name in values}
        rows = sorted(values_by_time.items())
        self.derivative_curve.setData([row[0] for row in rows], [row[1][0] for row in rows])
        if rows:
            self.derivatives.setLabel("left", rows[-1][1][1])
            value, units = rows[-1][1]
            self.chart_values["analytics"].setText(f"{value:+.8g} {units}")
            self.chart_values["analytics"].setStyleSheet(
                f"font-size: 15px; font-weight: 600; color: {GREEN if value >= 0 else RED};"
            )
        else:
            self.chart_values["analytics"].setText("Unavailable")

    def _update_summary(self, snapshot: TerminalSnapshot) -> None:
        self.price_label.setText("BTC price  —" if snapshot.price is None else f"${snapshot.price:,.2f}")
        self.beat_label.setText(
            "Price to beat  unavailable" if snapshot.threshold is None
            else f"Price to beat  ${snapshot.threshold:,.2f}"
        )
        color = "#9ba8b8"
        if snapshot.price is not None and snapshot.threshold is not None:
            change = snapshot.price - snapshot.threshold
            percent = change / snapshot.threshold * 100
            color = GREEN if change >= 0 else RED
            self.change_label.setText(f"{change:+,.2f} USD  ({percent:+.3f}%)")
        else:
            self.change_label.setText("Waiting for Price to beat")
        self.change_label.setStyleSheet(f"color: {color}; font-size: 16px; font-weight: 600;")
        self.chart_values["price"].setText(
            "—" if snapshot.price is None else f"${snapshot.price:,.2f}"
        )
        probability = snapshot.ml_probability if snapshot.ml_probability is not None else snapshot.analytic_probability
        self.chart_values["probability"].setText(
            "Model unavailable" if probability is None else f"{probability:.4%}"
        )
        source = (
            "Manual" if "manual" in snapshot.threshold_source.lower() else
            "Demo" if snapshot.mode == "demo" else "Automatic"
        )
        target_text = (
            "Price to beat  unavailable" if snapshot.threshold is None else
            f"Price to beat  ${snapshot.threshold:,.2f} · {source}"
        )
        for key in self.cards:
            self.reference_labels[key].setText(target_text)
            self.reference_labels[key].setToolTip(snapshot.threshold_source)
            self.reference_changes[key].setText(self.change_label.text())
            self.reference_changes[key].setStyleSheet(f"color: {color}; font-weight: 600;")
        self.current_line.setPen(pg.mkPen(color, style=Qt.PenStyle.DotLine))
        self.end_labels["price"].setColor(color)
        self.last_point.setSymbolBrush(color)
        stale = " · STALE" if snapshot.price_stale else ""
        observation = ""
        if self.points:
            timestamp = self.points[-1][0]
            updated = datetime.fromtimestamp(timestamp / 1000).astimezone().strftime("%H:%M:%S")
            age = max(0, snapshot.now_ms - timestamp) / 1000
            observation = f" · {updated} ({age:.1f}s ago)"
        self.source_label.setText(
            f"{snapshot.price_source}{stale}{observation}  ·  {snapshot.price_quality}"
        )
