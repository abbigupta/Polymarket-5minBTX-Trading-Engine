import math
from collections import deque

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .value_labels import make_value_label, separate_value_labels, update_value_label


class BuyPercentChart(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.market_id = ""
        self.rows = {"Up": deque(maxlen=7200), "Down": deque(maxlen=7200)}
        self.snapshot = None
        self.entry_market_id = ""
        self.entry_lines = {}
        self._entry_state = {}
        self.quotes = QLabel("UP buy — · DOWN buy —")
        self.target = QLabel("Price to beat —")
        self.follow = QCheckBox("Follow")
        self.follow.setChecked(True)
        fit = QPushButton("Fit")
        fit.clicked.connect(self.fit_market)
        header = QHBoxLayout()
        header.addWidget(self.quotes, 1)
        header.addWidget(self.target, 1)
        header.addWidget(self.follow)
        header.addWidget(fit)
        self.plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self.plot.setMinimumHeight(110)
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setLabel("left", "Buy price", units="%")
        self.plot.setYRange(0, 100, padding=0.02)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.addLegend(offset=(10, 5))
        self.up_curve = self.plot.plot(pen=pg.mkPen("#55d187", width=2), name="UP buy %")
        self.down_curve = self.plot.plot(pen=pg.mkPen("#f27b87", width=2), name="DOWN buy %")
        self.up_label = make_value_label(self.plot, "#55d187")
        self.down_label = make_value_label(self.plot, "#f27b87")
        self.plot.getViewBox().sigRangeChangedManually.connect(lambda *_: self.follow.setChecked(False))
        self.plot.getViewBox().sigRangeChanged.connect(self._arrange_entry_labels)
        self.plot.getViewBox().sigResized.connect(self._arrange_entry_labels)
        self.plot.setToolTip("Executable ask prices × 100. UP and DOWN are independent quotes; they can total more than 100%.")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.addLayout(header)
        layout.addWidget(self.plot, 1)

    def fit_market(self) -> None:
        if self.snapshot and self.snapshot.market:
            market = self.snapshot.market
            self.plot.setXRange(market.start_ms / 1000, market.end_ms / 1000, padding=0.02)
        self.plot.setYRange(0, 100, padding=0.02)

    def set_entry_levels(self, entries: list[dict], *, market_id: str = "") -> None:
        target_market = str(market_id or self.market_id)
        if self.snapshot is not None and target_market != self.market_id:
            return
        grouped = {}
        for entry in entries:
            outcome = str(entry.get("outcome", "")).title()
            try:
                price, quantity = float(entry["price"]), float(entry["quantity"])
            except (KeyError, TypeError, ValueError):
                continue
            if (outcome not in ("Up", "Down") or not math.isfinite(price) or not 0 <= price <= 1
                    or not math.isfinite(quantity) or quantity <= 1e-8):
                continue
            key = (outcome, price)
            previous = grouped.get(key, (0.0, False, ""))
            grouped[key] = (previous[0] + quantity,
                            previous[1] or bool(entry.get("is_average")),
                            str(entry.get("label") or previous[2]))
        if target_market == self.entry_market_id and grouped == self._entry_state:
            return
        self.entry_market_id = target_market
        for key in self.entry_lines.keys() - grouped.keys():
            line = self.entry_lines.pop(key)
            line.hide()
            self.plot.removeItem(line)
            line.deleteLater()
        for key, (quantity, average, custom_label) in grouped.items():
            outcome, price = key
            if key not in self.entry_lines:
                color = "#55d187" if outcome == "Up" else "#f27b87"
                line = pg.InfiniteLine(
                    pos=price * 100, angle=0,
                    pen=pg.mkPen(color, width=1.5, style=Qt.PenStyle.DashLine),
                    label="", labelOpts={"position": .98, "color": color,
                                         "fill": "#10171f", "anchors": [(1, 0), (1, 1)]},
                )
                line.setZValue(10)
                self.plot.addItem(line, ignoreBounds=True)
                line.label.setFont(QFont("Arial", 9))
                self.entry_lines[key] = line
            line = self.entry_lines[key]
            caption = "AVG entry" if average else custom_label or "bought"
            shares = f"{quantity:,.6f}".rstrip("0").rstrip(".")
            text = f"{outcome.upper()} {caption} {price * 100:.4f}% · {shares} shares"
            line.label.setFormat(text.replace("{", "{{").replace("}", "}}"))
            line.label.setText(text)
            line.setToolTip(f"{outcome.upper()} entry ${price:.10g}/share\nRemaining shares: {quantity:.10g}")
        self._entry_state = grouped
        self._arrange_entry_labels()

    def _arrange_entry_labels(self, *_arguments) -> None:
        width = max(1, self.plot.getViewBox().sceneBoundingRect().width())
        placed = []
        for line in sorted(self.entry_lines.values(), key=lambda item: item.value()):
            label = line.label
            step = (label.boundingRect().width() + 10) / width
            position = .98
            while position >= step:
                label.setPosition(position)
                rect = label.sceneBoundingRect()
                if not any(rect.adjusted(-3, -2, 3, 2).intersects(other) for other in placed):
                    break
                position -= step
            placed.append(label.sceneBoundingRect())

    def update_snapshot(self, snapshot) -> None:
        self.snapshot = snapshot
        market_id = snapshot.market.market_id if snapshot.market else ""
        if market_id != self.market_id:
            self.market_id = market_id
            if self.entry_market_id != market_id:
                self.set_entry_levels([], market_id=market_id)
            for rows in self.rows.values():
                rows.clear()
            self.up_curve.clear()
            self.down_curve.clear()
            self.follow.setChecked(True)
        up, down = snapshot.up_book.best_ask * 100, snapshot.down_book.best_ask * 100
        label = lambda value: f"{value:.4f}%" if math.isfinite(value) else "—"
        self.quotes.setText(
            f'<span style="color:#55d187">UP buy {label(up)}</span> · '
            f'<span style="color:#f27b87">DOWN buy {label(down)}</span>'
        )
        source = "Manual" if "manual" in snapshot.threshold_source.lower() else "Polymarket"
        self.target.setText("Price to beat —" if snapshot.threshold is None else
                            f"Price to beat ${snapshot.threshold:,.2f} · {source}")
        for key, curve, value, book in (
            ("Up", self.up_curve, up, snapshot.up_book),
            ("Down", self.down_curve, down, snapshot.down_book),
        ):
            if not book.timestamp_ms:
                continue
            rows = self.rows[key]
            if rows and rows[-1][0] == book.timestamp_ms:
                rows.pop()
            rows.append((book.timestamp_ms, value if not snapshot.book_stale else math.nan))
            curve.setData([row[0] / 1000 for row in rows], [row[1] for row in rows])
        if self.follow.isChecked():
            self.fit_market()
        update_value_label(self.plot, self.up_label, self.up_curve,
                           lambda value: f"UP {value:.4f}%", up < down)
        update_value_label(self.plot, self.down_label, self.down_curve,
                           lambda value: f"DOWN {value:.4f}%", down <= up)
        separate_value_labels(self.plot, (self.up_label, self.down_label))
