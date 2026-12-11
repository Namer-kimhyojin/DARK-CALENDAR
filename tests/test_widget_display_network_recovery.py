# -*- coding: utf-8 -*-
"""Desktop widgets survive monitor changes; weather retries when the network returns."""

import os
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSettings, QSize
from PyQt6.QtNetwork import QNetworkInformation
from PyQt6.QtWidgets import QApplication, QWidget
import pytest

from calendar_app.presentation.widgets import overlay_manager as manager_module
from calendar_app.presentation.widgets.overlay_manager import OverlayWidgetManager
from calendar_app.presentation.widgets.overlay_weather import OverlayWeatherWidget


class Screen:
    def __init__(self, rect):
        self.rect = QRect(rect)

    def availableGeometry(self):  # noqa: N802
        return QRect(self.rect)


class FakeWidget:
    """The parts of an overlay widget that the manager's refit touches."""

    def __init__(self, pos, size=QSize(200, 100), visible=True):
        self._pos = QPoint(pos)
        self._size = QSize(size)
        self._visible = visible
        self._drag_offset = None
        self.saved = {}
        self.clamp_area = QRect(0, 0, 1920, 1040)

    def isVisible(self):  # noqa: N802
        return self._visible

    def pos(self):
        return QPoint(self._pos)

    def size(self):
        return QSize(self._size)

    def move(self, point):
        self._pos = QPoint(point)

    def frameGeometry(self):  # noqa: N802
        return QRect(self._pos, self._size)

    def _clamp_restored_position(self, target):
        area = self.clamp_area
        x = min(max(target.x(), area.left()), area.right() - self._size.width() + 1)
        y = min(max(target.y(), area.top()), area.bottom() - self._size.height() + 1)
        return QPoint(x, y)

    def save_position(self):
        self.saved["pos_x"], self.saved["pos_y"] = self._pos.x(), self._pos.y()

    def _set(self, key, value):
        self.saved[key] = value


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def manager(app, tmp_path):
    owner = QWidget()
    owner.settings = QSettings(str(tmp_path / "widgets.ini"), QSettings.Format.IniFormat)
    mgr = OverlayWidgetManager(owner)
    yield mgr
    mgr._stop_watching_screens()
    owner.close()


PRIMARY = QRect(0, 0, 1920, 1040)
SECOND = QRect(1920, 0, 1920, 1040)


def _use_screens(*rects):
    return patch.object(
        manager_module.QApplication, "screens", return_value=[Screen(r) for r in rects]
    )


def test_widget_on_unplugged_monitor_moves_back_and_returns_on_reconnect(manager):
    widget = FakeWidget(QPoint(2400, 300))
    manager._widgets["clock_0"] = widget
    with _use_screens(PRIMARY):
        manager.refit_widgets_to_screens()
    assert PRIMARY.contains(widget.frameGeometry())
    with _use_screens(PRIMARY, SECOND):
        manager.refit_widgets_to_screens()
    assert widget.pos() == QPoint(2400, 300)
    assert "clock_0" not in manager._displaced


def test_shutdown_while_monitor_missing_keeps_the_home_position(manager):
    widget = FakeWidget(QPoint(2400, 300))
    manager._widgets["clock_0"] = widget
    manager._meta["clock_0"] = {"_id": "clock_0", "type": "clock", "name": "c", "enabled": True}
    widget.is_enabled = lambda: True
    with _use_screens(PRIMARY):
        manager.refit_widgets_to_screens()
        manager.save_all()
    assert (widget.saved["pos_x"], widget.saved["pos_y"]) == (2400, 300)


def test_widget_moved_by_the_user_is_not_pulled_back(manager):
    widget = FakeWidget(QPoint(2400, 300))
    manager._widgets["clock_0"] = widget
    with _use_screens(PRIMARY):
        manager.refit_widgets_to_screens()
    widget.move(QPoint(100, 100))
    with _use_screens(PRIMARY, SECOND):
        manager.refit_widgets_to_screens()
    assert widget.pos() == QPoint(100, 100)
    assert "clock_0" not in manager._displaced


def test_on_screen_hidden_and_dragged_widgets_stay_put(manager):
    spanning = FakeWidget(QPoint(1800, 300))  # Centre still on the primary display.
    hidden = FakeWidget(QPoint(2400, 300), visible=False)
    dragged = FakeWidget(QPoint(2400, 300))
    dragged._drag_offset = QPoint(5, 5)
    manager._widgets.update(a_0=spanning, b_0=hidden, c_0=dragged)
    with _use_screens(PRIMARY):
        manager.refit_widgets_to_screens()
    assert spanning.pos() == QPoint(1800, 300)
    assert hidden.pos() == QPoint(2400, 300)
    assert dragged.pos() == QPoint(2400, 300)


def test_no_screens_during_sleep_leaves_widgets_alone(manager):
    widget = FakeWidget(QPoint(2400, 300))
    manager._widgets["clock_0"] = widget
    with _use_screens():
        manager.refit_widgets_to_screens()
    assert widget.pos() == QPoint(2400, 300)


def test_closed_manager_ignores_display_changes(manager):
    widget = FakeWidget(QPoint(2400, 300))
    manager._widgets["clock_0"] = widget
    manager._closed = True
    with _use_screens(PRIMARY):
        manager._schedule_screen_refit()
        manager.refit_widgets_to_screens()
    assert widget.pos() == QPoint(2400, 300)


# -- weather ----------------------------------------------------------------


@pytest.fixture
def weather(app, tmp_path):
    owner = QWidget()
    owner.settings = QSettings(str(Path(tmp_path) / "weather.ini"), QSettings.Format.IniFormat)
    with patch(
        "calendar_app.presentation.widgets.overlay_weather.get_network_manager",
        return_value=Mock(),
    ):
        widget = OverlayWeatherWidget(owner)
    widget._runtime_active = True
    widget._watch_network_reachability = lambda: None  # No OS backend in tests.
    yield widget
    widget._set_runtime_active(False)
    widget.close()
    owner.close()
    widget.deleteLater()
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


ONLINE = QNetworkInformation.Reachability.Online


def test_weather_retries_soon_after_the_network_comes_back(weather):
    weather._failure_count = 4
    weather._show_error("네트워크 오류", retry_seconds=60)
    assert weather._retry_timer.interval() == 900_000
    weather._on_network_reachability_changed(QNetworkInformation.Reachability.Disconnected)
    assert weather._retry_timer.interval() == 900_000
    weather._on_network_reachability_changed(ONLINE)
    assert weather._retry_timer.isActive()
    assert weather._retry_timer.interval() == 1500
    assert weather._failure_count == 0


def test_weather_respects_rate_limits_and_denied_access_on_reconnect(weather):
    weather._show_error("거부", retry_seconds=None)  # 403: no automatic retry at all.
    weather._on_network_reachability_changed(ONLINE)
    assert not weather._retry_timer.isActive()

    import time

    weather._rate_limited_until = time.monotonic() + 900
    weather._show_error("대기", retry_seconds=900)
    weather._on_network_reachability_changed(ONLINE)
    assert weather._retry_timer.interval() == 900_000


def test_healthy_weather_ignores_reachability(weather):
    weather._on_network_reachability_changed(ONLINE)
    assert not weather._retry_timer.isActive()
