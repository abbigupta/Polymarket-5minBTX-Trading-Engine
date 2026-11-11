from __future__ import annotations

import math

from PySide6.QtCore import Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget


class BookTable(QTableWidget):
    metric_selected = Signal(str)

    def __init__(self, outcome: str) -> None:
        super().__init__(10, 4)
        self.outcome = outcome
        self.setHorizontalHeaderLabels(["Bid Size", "Bid", "Ask", "Ask Size"])
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cellDoubleClicked.connect(self._selected)

    def _selected(self, row: int, column: int) -> None:
        del row
        self.metric_selected.emit(f"{self.outcome.upper()} {'Best Bid' if column < 2 else 'Best Ask'}")

    def update_book(self, snapshot) -> None:
        maximum_size = max(
            [level.size for level in snapshot.bids] + [level.size for level in snapshot.asks] + [1.0]
        )
        for row in range(10):
            bid = snapshot.bids[row] if row < len(snapshot.bids) else None
            ask = snapshot.asks[row] if row < len(snapshot.asks) else None
            values = (
                f"{bid.size:,.2f}" if bid else "",
                f"{bid.price:.3f}" if bid else "",
                f"{ask.price:.3f}" if ask else "",
                f"{ask.size:,.2f}" if ask else "",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                level = bid if column < 2 else ask
                if level:
                    alpha = min(150, 25 + int(125 * level.size / maximum_size))
                    color = QColor(38, 128, 88, alpha) if column < 2 else QColor(145, 62, 68, alpha)
                    item.setBackground(QBrush(color))
                self.setItem(row, column, item)
        self.resizeColumnsToContents()


class OrderBookPanel(QWidget):
    metric_selected = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.up = BookTable("UP")
        self.down = BookTable("DOWN")
        self.up.metric_selected.connect(self.metric_selected)
        self.down.metric_selected.connect(self.metric_selected)
        self.summary = QLabel()
        self.tape = QTableWidget(0, 5)
        self.tape.setHorizontalHeaderLabels(["Time", "Outcome", "Side", "Price", "Size"])
        self.tape.verticalHeader().setVisible(False)
        self.tape.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout = QVBoxLayout(self)
        books = QHBoxLayout()
        for title, table in (("UP", self.up), ("DOWN", self.down)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            column.addWidget(table)
            books.addLayout(column)
        layout.addLayout(books)
        layout.addWidget(self.summary)
        layout.addWidget(QLabel("Recent trade tape"))
        layout.addWidget(self.tape)

    def update_books(self, up, down) -> None:
        self.up.update_book(up)
        self.down.update_book(down)
        self.summary.setText(
            f"UP imbalance {up.imbalance:+.3f} | microprice {self._number(up.microprice)} | "
            f"DOWN imbalance {down.imbalance:+.3f} | microprice {self._number(down.microprice)}"
        )

    def update_trades(self, trades) -> None:
        rows = trades[-50:][::-1]
        self.tape.setRowCount(len(rows))
        for row_index, (timestamp, outcome, side, price, size) in enumerate(rows):
            values = (str(timestamp), outcome, side, f"{price:.3f}", f"{size:.2f}")
            for column, value in enumerate(values):
                self.tape.setItem(row_index, column, QTableWidgetItem(value))
        self.tape.resizeColumnsToContents()

    @staticmethod
    def _number(value: float) -> str:
        return f"{value:.3f}" if math.isfinite(value) else "—"
