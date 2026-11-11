import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton

from gui.widgets.position_border import PositionBorder


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_position_border_pulses_without_geometry_or_layout_changes_and_stops_flat(app):
    window = QMainWindow()
    button = QPushButton("Trade")
    window.setCentralWidget(button)
    window.resize(640, 400)
    border = PositionBorder(window)
    window.show()
    app.processEvents()
    before = button.geometry()
    border.set_sides({"Up"})
    assert border.isVisible()
    assert border.active_sides == {"Up"}
    assert border.timer.isActive()
    assert border.timer.interval() >= 500
    geometry = border.geometry()
    border.pulse()
    assert not border.bright
    border.set_sides({"Up"})
    assert not border.bright
    assert border.geometry() == geometry
    assert button.geometry() == before
    border.set_sides(set())
    assert not border.isVisible()
    assert not border.timer.isActive()
    assert border.active_sides == set()
    window.close()


def test_position_border_is_mouse_transparent_and_tracks_parent_resize(app):
    window = QMainWindow()
    button = QPushButton("Trade")
    window.setCentralWidget(button)
    window.resize(500, 300)
    border = PositionBorder(window)
    border.set_sides({"Down"})
    window.show()
    app.processEvents()
    assert border.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert border.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    target = window.childAt(button.geometry().center())
    assert target is button
    clicks = []
    button.clicked.connect(lambda: clicks.append(True))
    QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.rect().center())
    assert clicks == [True]
    window.resize(720, 460)
    app.processEvents()
    assert border.geometry() == window.rect()
    window.close()


@pytest.mark.parametrize("sides", [{"Up"}, {"Down"}, {"Up", "Down"}])
def test_border_colors_match_all_held_sides(app, sides):
    window = QMainWindow()
    window.resize(500, 300)
    window.setStyleSheet("QMainWindow, QWidget { background:#0c1117; }")
    border = PositionBorder(window)
    window.show()
    border.set_sides(sides)
    app.processEvents()
    picture = border.grab().toImage()
    ratio = picture.devicePixelRatio()
    left = picture.pixelColor(QPoint(round(3 * ratio), round(150 * ratio)))
    right = picture.pixelColor(QPoint(round(496 * ratio), round(150 * ratio)))
    assert picture.pixelColor(QPoint(round(250 * ratio), round(150 * ratio))).alpha() == 0
    if sides == {"Up"}:
        assert left.green() > left.red() and right.green() > right.red()
    elif sides == {"Down"}:
        assert left.red() > left.green() and right.red() > right.green()
    else:
        assert left.green() > left.red()
        assert right.red() > right.green()
    window.close()
