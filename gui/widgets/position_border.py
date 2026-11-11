from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


class PositionBorder(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.active_sides: set[str] = set()
        self.bright = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.timer = QTimer(self)
        self.timer.setInterval(550)
        self.timer.timeout.connect(self.pulse)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.hide()

    def set_sides(self, sides: set[str]) -> None:
        sides = {side.title() for side in sides if isinstance(side, str)} & {"Up", "Down"}
        if sides == self.active_sides:
            return
        self.active_sides = sides
        if not sides:
            self.timer.stop()
            self.hide()
            return
        self.bright = True
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.timer.start()
        self.update()

    def pulse(self) -> None:
        self.bright = not self.bright
        self.update()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.WindowActivate,
        ):
            self.setGeometry(watched.rect())
            if self.active_sides:
                self.raise_()
        return False

    def paintEvent(self, event) -> None:
        del event
        if not self.active_sides:
            return
        painter = QPainter(self)
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        for side, hex_color in (("Up", "#55d187"), ("Down", "#f27b87")):
            if side not in self.active_sides:
                continue
            color = QColor(hex_color)
            color.setAlpha(245 if self.bright else 85)
            painter.setPen(QPen(color, 6))
            if len(self.active_sides) == 1:
                painter.drawRect(rect)
            else:
                edge = rect.left() if side == "Up" else rect.right()
                path = QPainterPath(QPointF(rect.center().x(), rect.top()))
                path.lineTo(edge, rect.top())
                path.lineTo(edge, rect.bottom())
                path.lineTo(rect.center().x(), rect.bottom())
                painter.drawPath(path)
