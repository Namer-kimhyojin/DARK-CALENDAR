# -*- coding: utf-8 -*-
"""Month chips: long titles take a spare second line and the glyph follows the title."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QDate, QEvent, QSettings
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from calendar_app.infrastructure.db import task_repo
from calendar_app.presentation.calendar import month_renderer
from calendar_app.presentation.panels.side_panel_renderer import _panel_empty_items
from calendar_app.presentation.widgets.ui_components import DraggableTaskButton
from tests.support import TemporaryDatabaseTestCase
from tests.test_week_planner_integration import CalendarRenderHost

LONG = "11월 월간회의 및 아동 돌봄 사업 추진 계획 보고"


def _icon():
    pixmap = QPixmap(12, 12)
    pixmap.fill()
    return QIcon(pixmap)


class TitleLabelTests(TemporaryDatabaseTestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _label(self, text, width, lines=1):
        button = DraggableTaskButton(1, text)
        # Keep the button alive; the label is its child.
        self._buttons = [*getattr(self, "_buttons", []), button]
        button.set_title_lines(lines)
        label = button.title_label
        label.resize(width, label.sizeHint().height())
        return label

    def test_one_line_title_is_unchanged(self):
        label = self._label("Review", 200)
        self.assertEqual(label._title_lines(200), ["Review"])
        self.assertEqual(label.max_lines(), 1)

    def test_long_title_breaks_between_words_and_elides_the_second_line(self):
        label = self._label(LONG, 60, lines=2)
        first, second = label._title_lines(60)
        fm = label.fontMetrics()
        self.assertTrue(LONG.startswith(first))
        self.assertFalse(first.endswith(" "))
        # The break lands on a word boundary, never inside "월간회의".
        self.assertEqual(LONG[len(first)], " ")
        # Qt's elision rounds; allow a pixel either way.
        self.assertLessEqual(fm.horizontalAdvance(second), 62)
        # The rest of the title does not fit, so the second line is cut short.
        rest = LONG[len(first) + 1 :]
        self.assertGreater(fm.horizontalAdvance(rest), 60)
        self.assertNotEqual(second, rest)

    def test_two_line_label_asks_for_two_lines_of_height(self):
        one = self._label(LONG, 90)
        two = self._label(LONG, 90, lines=2)
        line = two.fontMetrics().lineSpacing()
        self.assertGreaterEqual(two.sizeHint().height(), line * 2)
        self.assertLess(one.sizeHint().height(), line * 2)

    def test_trailing_glyph_drops_out_of_a_narrow_title(self):
        label = self._label("Review", 200)
        label.set_leading_icon(_icon())
        fm = label.fontMetrics()
        label.set_glyph_trailing(True, fm.horizontalAdvance("가나다라"))
        self.assertTrue(label._glyph_shown())
        label.resize(fm.horizontalAdvance("가나다"), label.height())
        self.assertFalse(label._glyph_shown())
        self.assertEqual(label._reserved_glyph_width(), 0)


class MonthChipRenderTests(TemporaryDatabaseTestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.settings = QSettings(
            str(Path(self._tmpdir.name) / "chips.ini"), QSettings.Format.IniFormat
        )
        self.settings.setValue("text_theme", "dark")
        self.host = CalendarRenderHost(self.settings)
        self.host.resize(1100, 900)
        self.host.current_date = QDate(2026, 10, 1)
        patches = [
            patch("calendar_app.shared.theme_settings.QSettings", return_value=self.settings),
            patch("calendar_app.shared.theme_snapshot.QSettings", return_value=self.settings),
            patch.object(month_renderer, "_get_subscription_events", return_value=[]),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        month_renderer.invalidate_calendar_meta_cache()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        self.qt_app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        month_renderer.invalidate_calendar_meta_cache()
        super().tearDown()

    def _task(self, name, day, priority="high"):
        date = f"2026-10-{day:02d}"
        self.assertIsNotNone(
            task_repo.create_unified_task(
                {
                    "name": name,
                    "type": "schedule",
                    "priority": priority,
                    "status": "in_progress",
                    "deadline": date,
                    "end_date": date,
                    "target_date": date,
                    "all_day": 1,
                }
            )
        )

    def _chips(self):
        self.host.view_mode_state = "monthly"
        self.host.show()
        self.qt_app.processEvents()
        month_renderer.render_calendar(self.host)
        self.qt_app.processEvents()
        return {
            chip.raw_text: chip for chip in self.host.center_frame.findChildren(DraggableTaskButton)
        }

    def test_long_title_gets_a_second_line_and_short_title_stays_on_one(self):
        self._task(LONG, 7)
        self._task("회의", 8)
        chips = self._chips()
        self.assertEqual(chips[LONG].title_label.max_lines(), 2)
        self.assertEqual(chips["회의"].title_label.max_lines(), 1)
        # The priority glyph follows the title instead of leading it.
        self.assertTrue(chips[LONG].title_label._glyph_trailing)

    def test_full_cell_keeps_every_title_on_one_line(self):
        for index in range(12):
            self._task(f"{LONG} {index}", 14)
        chips = self._chips()
        self.assertTrue(chips)
        self.assertTrue(all(chip.title_label.max_lines() == 1 for chip in chips.values()))


class EmptyPanelNoteTests(TemporaryDatabaseTestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_empty_list_is_a_quiet_note_without_a_card_border(self):
        host = QWidget()
        self.addCleanup(host.close)
        item = _panel_empty_items(host, "등록된 일반업무가 없습니다.", "루틴 만들기", lambda: None)[
            0
        ]
        style = item.styleSheet()
        self.assertIn("QFrame#panel_empty_state {\n            background: transparent;", style)
        self.assertIn("border: none;", style)
        action = item.findChild(QPushButton, "panel_empty_action")
        # The action stays a full-size click target even as a text button.
        self.assertGreaterEqual(action.minimumHeight(), 32)
