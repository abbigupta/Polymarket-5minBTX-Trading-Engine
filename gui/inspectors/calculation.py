from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLineEdit, QListWidget, QPlainTextEdit, QSplitter, QVBoxLayout, QWidget

from market_data.models import MetricView


class CalculationInspector(QWidget):
    metric_selected = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.metrics: dict[str, MetricView] = {}
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search metrics…")
        self.list = QListWidget()
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        splitter = QSplitter()
        splitter.addWidget(self.list)
        splitter.addWidget(self.details)
        splitter.setSizes([220, 420])
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(splitter)
        self.search.textChanged.connect(self._filter)
        self.list.currentTextChanged.connect(self.select)

    def set_metrics(self, metrics: dict[str, MetricView]) -> None:
        selected = self.list.currentItem().text() if self.list.currentItem() else ""
        self.metrics = metrics
        self._filter(self.search.text())
        matches = self.list.findItems(selected, Qt.MatchFlag.MatchExactly)
        if matches:
            self.list.setCurrentItem(matches[0])

    def _filter(self, text: str) -> None:
        selected = self.list.currentItem().text() if self.list.currentItem() else ""
        self.list.clear()
        needle = text.casefold()
        for name in sorted(self.metrics):
            if needle in name.casefold():
                self.list.addItem(name)
        matches = self.list.findItems(selected, Qt.MatchFlag.MatchExactly)
        if matches:
            self.list.setCurrentItem(matches[0])

    def select(self, name: str) -> None:
        metric = self.metrics.get(name)
        if not metric:
            return
        inputs = "\n".join(f"  {key}: {value:.15g}" for key, value in metric.inputs) or "  none"
        source_time = self._time(metric.source_timestamp_ms)
        calculation_time = self._time(metric.calculation_timestamp_ms)
        model = metric.model_version or "not applicable"
        self.details.setPlainText(
            f"Metric: {metric.name}\n"
            f"Value: {metric.value:.15g}\n"
            f"Units: {metric.units}\n\n"
            f"Formula / steps:\n  {metric.formula}\n\n"
            f"Raw inputs:\n{inputs}\n\n"
            f"Lookback: {metric.lookback}\n"
            f"Data source: {metric.data_source}\n"
            f"Source timestamp: {source_time}\n"
            f"Calculation timestamp: {calculation_time}\n"
            f"Assumptions: {metric.assumptions or 'none'}\n"
            f"Model version: {model}\n"
            f"Numerical precision: {metric.precision} significant digits\n"
            f"Data quality: {metric.data_quality}"
        )
        self.metric_selected.emit(name)

    @staticmethod
    def _time(timestamp_ms: int) -> str:
        if not timestamp_ms:
            return "unavailable"
        return datetime.fromtimestamp(timestamp_ms / 1000).astimezone().isoformat()
