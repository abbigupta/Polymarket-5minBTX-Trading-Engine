import math
from datetime import datetime

import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath
from PySide6.QtWidgets import QGraphicsObject, QGraphicsPathItem


class AxisTextItem(QGraphicsObject):
    """A fixed-pixel badge; axis items do not need plot transform subscriptions."""

    def __init__(self, color, anchor, fill, border):
        super().__init__()
        self.text = ""
        self.font = QFont("Arial", 9)
        self.anchor = anchor
        self.fill = pg.mkBrush(fill)
        self.border = pg.mkPen(border)
        self.color = pg.mkColor(color)

    def boundingRect(self):
        metrics = QFontMetricsF(self.font)
        width, height = metrics.horizontalAdvance(self.text) + 8, metrics.height() + 4
        return QRectF(-self.anchor[0] * width, -self.anchor[1] * height, width, height)

    def paint(self, painter, *_arguments):
        rect = self.boundingRect()
        painter.save()
        painter.setPen(self.border)
        painter.setBrush(self.fill)
        painter.drawRect(rect)
        painter.setFont(self.font)
        painter.setPen(self.color)
        painter.drawText(QPointF(rect.left() + 4, rect.top() + 2 + QFontMetricsF(self.font).ascent()), self.text)
        painter.restore()

    def setText(self, text):
        if self.text != text:
            self.prepareGeometryChange()
            self.text = text
            self.update()

    def toPlainText(self):
        return self.text

    def setFont(self, font):
        self.prepareGeometryChange()
        self.font = font
        self.update()

    def setColor(self, color):
        self.color = pg.mkColor(color)
        self.update()

    def setAnchor(self, anchor):
        self.prepareGeometryChange()
        self.anchor = anchor
        self.update()


class AxisValueLabel(AxisTextItem):
    """An endpoint's axis badges and guides, excluded from plot bounds."""

    def __init__(self, plot, color):
        super().__init__(color=color, anchor=(1, .5), fill="#10171f", border=color)
        self.plot = plot
        self.curve = None
        self.formatter = None
        self.allow_hidden_curve = False
        self.raw_value = math.nan
        self.source_x = math.nan
        self.axis_y = 0.0
        self.setFont(QFont("Arial", 9))
        self.setParentItem(plot.getAxis("left"))
        self.setZValue(40)
        self.guide = plot.plot(pen=pg.mkPen(color, width=1, style=Qt.PenStyle.DotLine))
        self.dot = plot.plot(pen=None, symbol="o", symbolSize=6, symbolBrush=color, symbolPen=None)
        for item in (self.guide, self.dot):
            plot.removeItem(item)
            plot.addItem(item, ignoreBounds=True)
            item.setZValue(20)
        self.leader = QGraphicsPathItem(plot.getAxis("left"))
        self.leader.setPen(pg.mkPen(color, width=1))
        self.leader.setZValue(39)
        self.time_label = AxisTextItem(color=color, anchor=(.5, 0), fill="#10171f", border=color)
        self.time_label.setFont(QFont("Arial", 9))
        self.time_label.setParentItem(plot.getAxis("bottom"))
        self.time_label.setZValue(40)
        self.hide()

    def setColor(self, color):
        super().setColor(color)
        self.border = pg.mkPen(color)
        if hasattr(self, "guide"):
            self.guide.setPen(pg.mkPen(color, width=1, style=Qt.PenStyle.DotLine))
            self.dot.setSymbolBrush(color)
            self.leader.setPen(pg.mkPen(color, width=1))
            self.time_label.setColor(color)
            self.time_label.border = pg.mkPen(color)

    def hide(self):
        super().hide()
        for name in ("guide", "dot", "leader", "time_label"):
            item = getattr(self, name, None)
            if item is not None:
                item.hide()

    def place(self):
        if self.curve is None:
            return
        x, y = self.curve.getData()
        if x is None or not len(x) or not math.isfinite(float(y[-1])):
            self.hide()
            return
        self.source_x, self.raw_value = float(x[-1]), float(y[-1])
        if not math.isfinite(self.source_x):
            self.hide()
            return
        self.setText(self.formatter(self.raw_value))
        self.setToolTip(f"Raw value: {self.raw_value:.17g}\nSource timestamp: {self.source_x:.17g}")
        view = self.plot.getViewBox()
        (left, right), (bottom, top) = view.viewRange()
        if (not self.curve.isVisible() and not self.allow_hidden_curve) or not (
            left <= self.source_x <= right and bottom <= self.raw_value <= top
        ):
            self.hide()
            return
        axis = self.plot.getAxis("left")
        at_axis = axis.mapFromScene(view.mapViewToScene(QPointF(left, self.raw_value)))
        self.axis_y = at_axis.y()
        self.axis_edge = at_axis.x()
        self.setPos(self.axis_edge - 8, self.axis_y)
        self.guide.setData([left, self.source_x, self.source_x], [self.raw_value, self.raw_value, bottom])
        self.dot.setData([self.source_x], [self.raw_value])
        self.guide.show()
        self.dot.show()
        self.show()
        self.position_badge(self.axis_y)
        time_axis = self.plot.getAxis("bottom")
        point = time_axis.mapFromScene(view.mapViewToScene(QPointF(self.source_x, bottom)))
        self.time_label.setText(datetime.fromtimestamp(self.source_x).astimezone().strftime("%H:%M:%S"))
        self.time_label.setToolTip(
            datetime.fromtimestamp(self.source_x).astimezone().isoformat(timespec="milliseconds")
        )
        width = self.time_label.boundingRect().width()
        anchor = 0 if point.x() < width / 2 else 1 if point.x() > time_axis.width() - width / 2 else .5
        self.time_label.setAnchor((anchor, 0))
        self.time_label.setPos(point.x(), point.y() + 1)
        self.time_label.show()

    def position_badge(self, y):
        self.setY(y)
        path = QPainterPath(QPointF(self.axis_edge, self.axis_y))
        path.lineTo(self.axis_edge - 4, self.axis_y)
        path.lineTo(self.axis_edge - 8, y)
        self.leader.setPath(path)
        self.leader.show()


class _AxisLabels:
    def __init__(self, plot):
        self.plot = plot
        self.labels = []
        self.refreshing = False
        plot.getAxis("left").setWidth(122)
        plot.getAxis("bottom").setHeight(44)
        view = plot.getViewBox()
        view.sigRangeChanged.connect(self.refresh)
        view.sigResized.connect(self.refresh)
        plot.destroyed.connect(self.close)

    def close(self, *_arguments):
        from shiboken6 import isValid

        for label in self.labels:
            for item in (label, label.leader, label.time_label):
                if isValid(item):
                    scene = item.scene()
                    item.setParentItem(None)
                    if scene is not None:
                        scene.removeItem(item)
        self.labels.clear()

    def refresh(self, *_arguments):
        if self.refreshing:
            return
        self.refreshing = True
        try:
            for label in self.labels:
                label.place()
            visible = sorted((label for label in self.labels if label.isVisible()), key=lambda label: label.axis_y)
            if not visible:
                return
            axis = self.plot.getAxis("left")
            bounds = self.plot.getViewBox().sceneBoundingRect()
            top = axis.mapFromScene(bounds.topLeft()).y()
            bottom = axis.mapFromScene(bounds.bottomLeft()).y()
            centers = []
            previous_height = 0
            for label in visible:
                height = label.boundingRect().height()
                center = max(label.axis_y, top + height / 2)
                if centers:
                    center = max(center, centers[-1] + (previous_height + height) / 2 + 2)
                centers.append(center)
                previous_height = height
            overflow = max(0, centers[-1] + previous_height / 2 - bottom)
            for label, center in zip(visible, centers):
                label.position_badge(center - overflow)
            times = []
            for label in visible:
                badge = label.time_label
                if any(text == badge.toPlainText() for text, _rect in times):
                    badge.hide()
                    continue
                rect = badge.sceneBoundingRect()
                if any(rect.intersects(other) for _text, other in times):
                    badge.setY(badge.y() + badge.boundingRect().height() + 2)
                times.append((badge.toPlainText(), badge.sceneBoundingRect()))
        finally:
            self.refreshing = False


def make_value_label(plot, color):
    if not hasattr(plot, "_axis_value_labels"):
        plot._axis_value_labels = _AxisLabels(plot)
    label = AxisValueLabel(plot, color)
    plot._axis_value_labels.labels.append(label)
    return label


def update_value_label(plot, label, curve, formatter, below=False):
    del below
    label.curve = curve
    label.formatter = formatter
    plot._axis_value_labels.refresh()


def separate_value_labels(plot, labels):
    del labels
    plot._axis_value_labels.refresh()
