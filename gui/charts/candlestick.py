from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainter, QPicture

import pyqtgraph as pg

from market_data.candles import Candle


class CandlestickItem(pg.GraphicsObject):
    def __init__(self) -> None:
        super().__init__()
        self.picture = QPicture()

    def set_candles(self, candles: list[Candle], origin_ms: int, interval_ms: int) -> None:
        picture = QPicture()
        painter = QPainter(picture)
        width = interval_ms / 1000 * 0.7
        for candle in candles:
            x = (candle.start_ms - origin_ms) / 1000
            rising = candle.close >= candle.open
            color = "#55d187" if rising else "#e36a6a"
            painter.setPen(pg.mkPen(color))
            painter.setBrush(pg.mkBrush(color))
            painter.drawLine(QPointF(x, candle.low), QPointF(x, candle.high))
            top = max(candle.open, candle.close)
            bottom = min(candle.open, candle.close)
            painter.drawRect(QRectF(x - width / 2, bottom, width, max(top - bottom, 0.01)))
        painter.end()
        self.prepareGeometryChange()
        self.picture = picture
        self.setPos(origin_ms / 1000, 0)
        self.update()

    def paint(self, painter, option, widget=None) -> None:
        del option, widget
        painter.drawPicture(0, 0, self.picture)

    def boundingRect(self) -> QRectF:
        return QRectF(self.picture.boundingRect())
