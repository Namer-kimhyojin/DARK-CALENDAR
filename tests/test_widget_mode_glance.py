# -*- coding: utf-8 -*-
"""Widget-only mode at a glance: the date always fits, and days with items get a dot."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QDate, QPoint
from PyQt6.QtWidgets import QApplication, QMenu

from tests.test_widget_mode_ux import _APP, workspace  # noqa: F401  (pytest fixture)


def _settle():
    for _ in range(3):
        QApplication.processEvents()


def test_narrow_window_keeps_the_whole_date_and_moves_buttons_to_the_menu(workspace):  # noqa: F811
    _host, _coordinator, widget = workspace
    widget.resize(340, 560)
    _settle()
    widget._update_toolbar_labels()
    date_btn = widget.date_picker_btn
    text_width = date_btn.fontMetrics().horizontalAdvance(date_btn.text())
    # The date is never squeezed below its own text (it used to read "…").
    assert date_btn.minimumWidth() >= text_width
    hidden = widget._toolbar_overflow
    assert hidden, "some toolbar buttons should leave a 340px toolbar"
    assert all(not button.isVisible() for button in hidden)
    # The customize button leaves before the main-window button.
    assert widget.customize_btn in hidden

    captured = []

    def fake_exec(menu, *args, **kwargs):
        captured.extend(action.text() for action in menu.actions() if action.text())
        return None

    original = QMenu.exec
    QMenu.exec = fake_exec
    try:
        widget._open_menu(QPoint(0, 0))
    finally:
        QMenu.exec = original
    labels = {button: button.text() for button in hidden}
    for button in hidden:
        assert labels[button] in captured, f"{labels[button]} missing from 더 보기"


def test_wide_window_shows_every_toolbar_button(workspace):  # noqa: F811
    _host, _coordinator, widget = workspace
    widget.resize(1080, 560)
    _settle()
    widget._update_toolbar_labels()
    assert widget._toolbar_overflow == ()
    for button in widget._toolbar_overflow_order():
        assert not button.isHidden()


def test_days_with_schedules_get_a_dot_in_week_strip_and_month(workspace):  # noqa: F811
    host, coordinator, widget = workspace
    today = QDate.currentDate()
    other = today.addDays(2)
    host._latest_calendar_range_data["rows"].append(
        {
            "id": 9,
            "name": "출장",
            "deadline": other.toString("yyyy-MM-dd") + " 09:00:00",
            "end_date": other.addDays(1).toString("yyyy-MM-dd") + " 18:00:00",
        }
    )
    marked = coordinator.controller._marked_schedule_dates()
    assert today.toString("yyyy-MM-dd") in marked
    # A two-day schedule marks both days.
    assert other.toString("yyyy-MM-dd") in marked
    assert other.addDays(1).toString("yyyy-MM-dd") in marked
    assert today.addDays(1).toString("yyyy-MM-dd") not in marked

    grid = widget.cal_grid
    grid.set_marked_dates(marked)
    week = {d.toString("yyyy-MM-dd"): b for d, b in zip(grid._dates, grid._buttons, strict=True)}
    assert week[today.toString("yyyy-MM-dd")]._marked

    month = grid.month_calendar
    # Week mode defers the month grid; showing it renders with the kept marks.
    month.set_render_deferred(False)
    month.update_month(today, force=True)
    cells = {
        d.toString("yyyy-MM-dd"): b for d, b in zip(month._dates, month.day_buttons, strict=True)
    }
    assert cells[other.toString("yyyy-MM-dd")].is_marked()
    assert not cells[today.addDays(1).toString("yyyy-MM-dd")].is_marked()
    assert "항목 있음" in cells[other.toString("yyyy-MM-dd")].accessibleName()


def test_without_a_calendar_cache_nothing_is_marked(workspace):  # noqa: F811
    host, coordinator, _widget = workspace
    host._latest_calendar_range_data = None
    assert coordinator.controller._marked_schedule_dates() == frozenset()
