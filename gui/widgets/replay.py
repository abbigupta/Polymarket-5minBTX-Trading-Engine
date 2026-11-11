from __future__ import annotations

import math

import pyqtgraph as pg
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from replay import ReplaySession
from storage import Database


class ReplayPanel(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.session: ReplaySession | None = None
        self.market_id = ""
        self.timestamps: list[int] = []
        self.prices: list[float] = []
        self.latest_books: dict[str, dict] = {}
        self.markets = QComboBox()
        self.refresh_button = QPushButton("Refresh")
        self.load_button = QPushButton("Load")
        self.play_button = QPushButton("Play / Pause")
        self.rewind_button = QPushButton("Rewind")
        self.speed = QComboBox()
        self.speed.addItems(["0.5", "1", "2", "5", "10", "50"])
        self.speed.setCurrentText("1")
        controls = QHBoxLayout()
        for widget in (
            self.markets, self.refresh_button, self.load_button, self.play_button,
            self.rewind_button, self.speed,
        ):
            controls.addWidget(widget)
        self.chart = pg.PlotWidget(title="Recorded reference price")
        self.curve = self.chart.plot(pen=pg.mkPen("#43a6ff", width=2))
        self.status = QLabel("Select a recorded market.")
        self.outcome = QComboBox()
        self.outcome.addItems(["Up", "Down"])
        self.quantity = QDoubleSpinBox()
        self.quantity.setRange(0.01, 1_000_000)
        self.quantity.setValue(10)
        self.trade_button = QPushButton("Paper buy at displayed ask")
        trade_controls = QHBoxLayout()
        trade_controls.addWidget(self.outcome)
        trade_controls.addWidget(self.quantity)
        trade_controls.addWidget(self.trade_button)
        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.chart)
        layout.addWidget(self.status)
        layout.addLayout(trade_controls)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(50)
        self.refresh_button.clicked.connect(self.refresh_markets)
        self.load_button.clicked.connect(self.load_selected)
        self.play_button.clicked.connect(self.toggle_play)
        self.rewind_button.clicked.connect(self.rewind)
        self.speed.currentTextChanged.connect(self._speed_changed)
        self.trade_button.clicked.connect(self.paper_trade)
        self.refresh_markets()

    def refresh_markets(self) -> None:
        selected = self.markets.currentData()
        self.markets.clear()
        for market in self.database.market_ids():
            self.markets.addItem(market["title"], market["market_id"])
        index = self.markets.findData(selected)
        if index >= 0:
            self.markets.setCurrentIndex(index)

    def load_selected(self) -> None:
        market_id = self.markets.currentData()
        if not market_id:
            return
        try:
            self.session = ReplaySession(self.database, market_id)
            self.market_id = market_id
            self.timestamps.clear()
            self.prices.clear()
            self.latest_books.clear()
            self.curve.clear()
            self.status.setText("Replay loaded. Future events are withheld until playback reaches them.")
        except Exception as exc:
            self.status.setText(str(exc))

    def toggle_play(self) -> None:
        if not self.session:
            return
        if self.session.playing:
            self.session.pause()
        else:
            self.session.play()

    def rewind(self) -> None:
        if not self.session:
            return
        self.session.rewind()
        self.timestamps.clear()
        self.prices.clear()
        self.latest_books.clear()
        self.curve.clear()

    def _speed_changed(self, value: str) -> None:
        if self.session:
            self.session.set_speed(float(value))

    def _poll(self) -> None:
        if not self.session:
            return
        for event in self.session.poll():
            if event["kind"] == "price":
                self.timestamps.append(event["timestamp_ms"])
                self.prices.append(event["price"])
            else:
                self.latest_books[event["outcome"]] = event
        if self.timestamps:
            origin = self.timestamps[0]
            self.curve.setData([(value - origin) / 1000 for value in self.timestamps], self.prices)
        index = min(self.session.index, len(self.session.rows))
        self.status.setText(
            f"Event {index}/{len(self.session.rows)} | speed {self.session.speed:g}× | "
            f"{'playing' if self.session.playing else 'paused'}"
        )

    def paper_trade(self) -> None:
        outcome = self.outcome.currentText()
        book = self.latest_books.get(outcome)
        if not book or not book["asks"]:
            self.status.setText("No recorded ask is visible at the current replay time.")
            return
        price = float(book["asks"][0][0])
        fee = 0.0
        self.database.add_paper_trade(
            self.market_id, outcome, "BUY", self.quantity.value(), price, fee,
            self.timestamps[-1] if self.timestamps else None,
        )
        self.status.setText(
            f"Replay paper trade recorded: {self.quantity.value():.2f} {outcome} @ {price:.3f}. "
            "Fee is zero because historical fee metadata is not stored with this replay row."
        )
