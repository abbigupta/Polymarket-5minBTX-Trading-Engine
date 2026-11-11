from __future__ import annotations

from datetime import datetime
import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from market_data.service import TerminalSnapshot


class MetricCard(QPushButton):
    selected = Signal(str)

    def __init__(self, name: str) -> None:
        super().__init__(f"{name}\n—")
        self.name = name
        self.caption = {
            "Settlement Threshold": "Price to beat", "Distance to Threshold": "Change",
            "BTC Price": "Bitcoin price", "GBM UP Probability": "Model UP",
            "Time Remaining": "Time left", "UP Best Ask": "Buy UP", "DOWN Best Ask": "Buy DOWN",
        }.get(name, name)
        self.setMinimumHeight(50)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: self.selected.emit(self.name))

    def set_value(self, value: str, warning: bool = False, direction: str = "") -> None:
        text = f"{self.caption}\n{value}"
        if text != self.text():
            self.setText(text)
        if warning != self.property("warning") or direction != self.property("direction"):
            self.setProperty("warning", warning)
            self.setProperty("direction", direction)
            self.style().unpolish(self)
            self.style().polish(self)


class OverviewPanel(QWidget):
    metric_selected = Signal(str)
    threshold_submitted = Signal(float)
    window_changed = Signal(int)
    market_minutes_changed = Signal(int)
    auto_threshold_requested = Signal()

    NAMES = (
        "BTC Price", "Settlement Threshold", "Distance to Threshold", "Time Remaining",
        "UP Best Ask", "DOWN Best Ask", "UP Best Bid", "DOWN Best Bid",
        "Realized Volatility", "GBM UP Probability",
    )

    def __init__(self) -> None:
        super().__init__()
        self.cards: dict[str, MetricCard] = {}
        self._threshold_dirty = False
        self._threshold_market = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        controls = QHBoxLayout()
        self.market_minutes = QComboBox()
        self.market_minutes.addItem("BTC · 5 minutes", 5)
        self.market_minutes.addItem("BTC · 15 minutes", 15)
        self.market_minutes.setCurrentIndex(1)
        self.market_minutes.currentIndexChanged.connect(
            lambda index: self.market_minutes_changed.emit(self.market_minutes.itemData(index))
        )
        controls.addWidget(self.market_minutes, 1)
        layout.addLayout(controls)
        self.market_time = QLabel("Connecting to active market…")
        self.market_time.setWordWrap(True)
        layout.addWidget(self.market_time)

        self.threshold_source = QLabel("Automatic · waiting for Price to beat")
        self.threshold_source.setWordWrap(True)
        layout.addWidget(self.threshold_source)
        self.threshold_input = QDoubleSpinBox()
        self.threshold_input.setRange(1.0, 10_000_000.0)
        self.threshold_input.setDecimals(2)
        self.threshold_input.setGroupSeparatorShown(True)
        self.threshold_input.setPrefix("$")
        self.threshold_input.setToolTip("Copy Polymarket’s Price to beat here and Apply to pin it for this market.")
        self.threshold_input.lineEdit().textEdited.connect(self._threshold_edited)
        self.threshold_input.lineEdit().returnPressed.connect(self._apply_threshold)
        self.threshold_input.valueChanged.connect(self._threshold_value_changed)
        self.threshold_button = QPushButton("Apply")
        self.threshold_button.clicked.connect(self._apply_threshold)
        target_row = QHBoxLayout()
        target_row.addWidget(self.threshold_input, 1)
        target_row.addWidget(self.threshold_button)
        layout.addLayout(target_row)
        self.threshold_reset_button = QPushButton("Use Polymarket automatically")
        self.threshold_reset_button.clicked.connect(self._use_auto_threshold)
        layout.addWidget(self.threshold_reset_button)
        self.crossing = QPushButton("3s velocity → opposite side\nWaiting for 3 seconds of live prices…")
        self.crossing.setMinimumHeight(78)
        self.crossing.setMinimumWidth(0)
        self.crossing.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.crossing.clicked.connect(lambda: self.metric_selected.emit("3s Average Velocity"))
        layout.addWidget(self.crossing)
        grid = QGridLayout()
        for index, name in enumerate(self.NAMES):
            card = MetricCard(name)
            card.selected.connect(self.metric_selected)
            grid.addWidget(card, index // 2, index % 2)
            self.cards[name] = card
        layout.addLayout(grid)
        settings_button = QPushButton("Settings ▸")
        settings_button.setCheckable(True)
        self.settings = QWidget()
        settings_form = QFormLayout(self.settings)
        settings_form.setContentsMargins(0, 0, 0, 0)
        self.window = QComboBox()
        self.window.addItems(["1", "5", "10", "15", "30", "60", "120", "300"])
        self.window.setCurrentText("60")
        self.window.currentTextChanged.connect(lambda value: self.window_changed.emit(int(value)))
        settings_form.addRow("Window (s)", self.window)
        self.settings.hide()
        settings_button.toggled.connect(self.settings.setVisible)
        settings_button.toggled.connect(
            lambda shown: settings_button.setText("Settings ▾" if shown else "Settings ▸")
        )
        layout.addWidget(settings_button)
        layout.addWidget(self.settings)
        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()

    def _threshold_edited(self, _text: str) -> None:
        self._threshold_dirty = True

    def _threshold_value_changed(self, _value: float) -> None:
        if self.threshold_input.hasFocus():
            self._threshold_dirty = True

    def _apply_threshold(self) -> None:
        self._threshold_dirty = True
        self.threshold_submitted.emit(self.threshold_input.value())

    def _use_auto_threshold(self) -> None:
        self._threshold_dirty = False
        self.auto_threshold_requested.emit()

    def update_snapshot(self, snapshot: TerminalSnapshot, formatted: dict[str, str]) -> None:
        self.threshold_button.setEnabled(snapshot.market is not None)
        self.threshold_reset_button.setEnabled(snapshot.market is not None)
        market_id = snapshot.market.market_id if snapshot.market else ""
        if market_id != self._threshold_market:
            self._threshold_market = market_id
            self._threshold_dirty = False
        manual = "manual" in snapshot.threshold_source.lower()
        self.threshold_source.setText(
            "Manual Price to beat · pinned for this market" if manual
            else f"Automatic Price to beat · {'Demo' if snapshot.mode == 'demo' else 'Polymarket'}"
            if snapshot.threshold is not None else "Automatic · waiting for Price to beat"
        )
        self.threshold_source.setToolTip(snapshot.threshold_source)
        self._update_crossing(snapshot)
        if snapshot.threshold is not None and not self.threshold_input.hasFocus() and not self._threshold_dirty:
            self.threshold_input.blockSignals(True)
            self.threshold_input.setValue(snapshot.threshold)
            self.threshold_input.blockSignals(False)
        for name, card in self.cards.items():
            value = formatted.get(name, "unavailable")
            direction = ""
            if name == "Distance to Threshold" and snapshot.price is not None and snapshot.threshold is not None:
                change = snapshot.price - snapshot.threshold
                value = f"{'+' if change >= 0 else '−'}${abs(change):,.2f}"
                direction = "positive" if change > 0 else "negative" if change < 0 else ""
            card.set_value(value, "unavailable" in value, direction)
        if snapshot.market:
            start = datetime.fromtimestamp(snapshot.market.start_ms / 1000).astimezone()
            end = datetime.fromtimestamp(snapshot.market.end_ms / 1000).astimezone()
            interval = snapshot.market.title.removeprefix("Bitcoin Up or Down - ")
            self.market_time.setText(f"{interval}\nLocal: {start:%H:%M}–{end:%H:%M %Z}")
            self.market_time.setToolTip(snapshot.market.slug)
        connection_text = "\n".join(
            f"{name.replace('_', ' ').title()}: {status.state}" for name, status in snapshot.connections.items()
        )
        warnings = []
        if snapshot.price_stale:
            warnings.append("STALE PRICE")
        if snapshot.book_stale:
            warnings.append("STALE BOOK")
        if snapshot.price_quality not in ("observed settlement feed", "simulated"):
            warnings.append("SETTLEMENT APPROXIMATION")
        price_latency = "unavailable" if snapshot.price_latency_ms is None else f"{snapshot.price_latency_ms}ms"
        book_latency = "unavailable" if snapshot.book_latency_ms is None else f"{snapshot.book_latency_ms}ms"
        self.status.setText(
            f"{snapshot.mode.upper()} · {snapshot.price_source}\n"
            + (" • ".join(warnings) if warnings else "Connected · data current")
        )
        self.status.setStyleSheet("color: #f4b942;" if warnings else "color: #8f9baa;")
        self.status.setToolTip(
            f"{connection_text}\nFeed latency: price {price_latency}, book {book_latency}\n"
            f"Calculation: {snapshot.calculation_latency_ms}ms"
        )

    def _update_crossing(self, snapshot: TerminalSnapshot) -> None:
        projection = snapshot.velocity_projection
        if projection is None:
            self.crossing.setText("3s velocity → opposite side\nWaiting for 3 seconds of live prices…")
            self.crossing.setStyleSheet("color:#8f9baa;")
            return
        if projection.current_price == projection.threshold:
            verdict = "At the Price to beat now"
        elif projection.crosses_before_expiry:
            side = "DOWN" if projection.current_price > projection.threshold else "UP"
            verdict = f"YES → {side} in {projection.seconds_to_cross:.2f}s"
        elif math.isfinite(projection.seconds_to_cross):
            verdict = f"NO · needs {projection.seconds_to_cross:.2f}s / {projection.seconds_remaining:.1f}s left"
        else:
            verdict = "NO · flat or moving away"
        velocity = projection.average_velocity
        color = "#55d187" if velocity > 0 else "#ff6b78" if velocity < 0 else "#8f9baa"
        self.crossing.setText(
            f"3s velocity → opposite side\n{verdict}\n"
            f"{velocity:+.4f} $/s · expiry ${projection.projected_price:,.2f}"
        )
        self.crossing.setStyleSheet(f"color:{color};")
        self.crossing.setToolTip(
            "Straight-line estimate using the last exact 3 seconds, with interpolation at the start.\n"
            "Assumes velocity stays constant until expiry. Click to inspect inputs.\n"
            "This measures crossing the target; settlement uses the market's reference-price rule."
        )
