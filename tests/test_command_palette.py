# -*- coding: utf-8 -*-
import os
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QDate, QSettings
from PyQt6.QtWidgets import QApplication, QWidget

from calendar_app.infrastructure.db import database_unified, search_repo, task_repo
from calendar_app.presentation.dialogs.task_dialog_unified import UnifiedTaskDialog
from calendar_app.presentation.main_window.app_window import OverlayApp
from calendar_app.presentation.widgets.command_palette import CommandPalette
from tests.support import TemporaryDatabaseTestCase


class _PaletteHost(QWidget):
    _method_names = {
        "open_task_dialog",
        "open_routine_add_dialog",
        "open_directive_dialog",
        "open_checklist_manager",
        "open_work_management_dialog",
        "jump_to_today",
        "prev_day",
        "next_day",
        "toggle_focus_mode",
        "toggle_focus_pause",
        "open_focus_log_dialog",
        "open_pomodoro_settings_dialog",
        "toggle_top_bar",
        "toggle_calendar_toolbar",
        "toggle_fullscreen",
        "toggle_widget_mode_panel",
        "open_widget_manager",
        "open_schedule_widget_panel",
        "open_work_widget_panel",
        "open_all_widget_panels",
        "change_text_theme",
        "set_system_default_theme",
        "open_panel_background_color_dialog",
        "open_label_settings_dialog",
        "open_away_settings_dialog",
        "open_font_settings_dialog",
        "sync_google_calendar",
        "sync_calendars",
        "open_calendar_sync_hub",
        "open_calendar_sync_issues",
        "open_gcal_settings_dialog",
        "open_gcal_sync_issues_dialog",
        "apply_layout_preset",
        "toggle_lock_mode",
        "toggle_magnet_mode",
        "toggle_idle_lock",
        "restore_window_to_safe_area",
        "move_to_next_monitor",
        "toggle_autostart",
        "open_language_settings_dialog",
        "show_shortcut_guide",
        "request_app_exit",
        "open_modify_task_dialog",
    }

    def __init__(self):
        super().__init__()
        self.settings = QSettings("CodexTests", "CommandPaletteBehavior")
        self.settings.clear()
        self.command_calls = []
        self.preset_manager = types.SimpleNamespace(
            _save_with_prompt=lambda: self.command_calls.append(("save_layout", (), {}))
        )

    def __getattr__(self, name):
        if name in self._method_names:

            def _recorder(*args, **kwargs):
                self.command_calls.append((name, args, kwargs))

            return _recorder
        raise AttributeError(name)


class _ActionHost:
    def __init__(self):
        self.current_date = QDate(2026, 4, 1)
        self.modify_calls = []
        self.directive_calls = []
        self.refresh_calls = []
        self.toast_calls = []

    def open_modify_task_dialog(self, task_id, tab_index=0):
        self.modify_calls.append((task_id, tab_index))

    def open_directive_dialog(self, task_id=None, checked=False):
        self.directive_calls.append(task_id)

    def schedule_panel_refresh(self, left=False, center=False, right=False):
        self.refresh_calls.append((left, center, right))

    def show_toast(self, title, message):
        self.toast_calls.append((title, message))


class CommandPaletteTests(TemporaryDatabaseTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._app = QApplication.instance() or QApplication([])

    def _insert_directive(self, content: str, deadline: str) -> int:
        conn = database_unified.db_manager.get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO task_directive (content, receiver_name, deadline, status, priority, memo) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (content, "Team", deadline, "in_progress", "normal", "Follow-up"),
        )
        conn.commit()
        return int(cur.lastrowid)

    def test_palette_record_prefix_filters_to_existing_items(self):
        task_repo.create_unified_task(
            {
                "name": "Alpha Review",
                "type": "schedule",
                "deadline": "2026-04-04 10:00:00",
            }
        )
        self._insert_directive("Alpha Directive", "2026-04-05 11:00:00")

        host = _PaletteHost()
        self.addCleanup(host.close)
        palette = CommandPalette(parent=host)
        self.addCleanup(palette.close)

        palette._on_search_changed("/alpha")

        self.assertTrue(palette._result_entries)
        self.assertTrue(all(entry["kind"] == "record" for entry in palette._result_entries))
        result_ids = {entry["id"] for entry in palette._result_entries}
        self.assertIn("task:1", result_ids)
        self.assertIn("directive:1", result_ids)

    def test_palette_has_single_widget_mode_command(self):
        host = _PaletteHost()
        palette = CommandPalette(parent=host)
        ids = {entry["id"] for entry in palette._commands}
        self.assertIn("toggle_widget_mode_panel", ids)
        for retired in (
            "open_schedule_widget_panel",
            "open_work_widget_panel",
            "open_all_widget_panels",
        ):
            self.assertNotIn(retired, ids)
        palette.deleteLater()
        host.deleteLater()

    def test_palette_command_prefix_filters_to_commands(self):
        host = _PaletteHost()
        self.addCleanup(host.close)
        palette = CommandPalette(parent=host)
        self.addCleanup(palette.close)

        palette._on_search_changed(">focus")

        self.assertTrue(palette._result_entries)
        self.assertTrue(all(entry["kind"] == "command" for entry in palette._result_entries))
        self.assertIn("toggle_focus_mode", [entry["id"] for entry in palette._result_entries])

    def test_palette_create_mode_emits_nlp_command(self):
        host = _PaletteHost()
        self.addCleanup(host.close)
        palette = CommandPalette(parent=host)
        self.addCleanup(palette.close)

        emitted = []
        palette.execute_command.connect(lambda cmd_id, params: emitted.append((cmd_id, params)))

        palette._on_search_changed("+tomorrow planning 3pm")

        self.assertTrue(palette._result_entries)
        self.assertEqual("create", palette._result_entries[0]["kind"])
        palette._dispatch_entry(palette._result_entries[0])

        self.assertEqual(1, len(emitted))
        self.assertEqual("create_task_nlp", emitted[0][0])
        self.assertEqual("planning", emitted[0][1]["title"].casefold())
        self.assertTrue(emitted[0][1]["time"].startswith("15:00"))

    def test_handle_palette_command_creates_schedule_from_nlp_payload(self):
        host = _ActionHost()

        OverlayApp.handle_palette_command(
            host,
            "create_task_nlp",
            {"title": "Quarterly Planning", "date": "2026-04-06", "time": "14:30"},
        )

        rows = search_repo.search_unified_tasks("Quarterly")
        self.assertEqual(1, len(rows))
        self.assertEqual("2026-04-06 14:30:00", rows[0]["deadline"])
        self.assertTrue(host.refresh_calls)
        self.assertTrue(host.toast_calls)

    def test_nlp_default_time_preview_matches_the_created_schedule(self):
        host = _PaletteHost()
        self.addCleanup(host.close)
        palette = CommandPalette(parent=host)
        self.addCleanup(palette.close)
        action_host = _ActionHost()
        palette.execute_command.connect(
            lambda command_id, params: OverlayApp.handle_palette_command(
                action_host, command_id, params
            )
        )
        palette._on_search_changed("+tomorrow default time review")
        entry = palette._result_entries[0]
        self.assertEqual(entry["kind"], "create")
        self.assertIn("09:00", entry["subtitle"])

        palette._dispatch_entry(entry)

        rows = search_repo.search_unified_tasks("default time review")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["deadline"], f"{entry['params']['date']} 09:00:00")

    def _create_from_text(self, text):
        host = _PaletteHost()
        self.addCleanup(host.close)
        palette = CommandPalette(parent=host)
        self.addCleanup(palette.close)
        action_host = _ActionHost()
        palette.execute_command.connect(
            lambda command_id, params: OverlayApp.handle_palette_command(
                action_host, command_id, params
            )
        )
        palette._on_search_changed(f"+{text}")
        entry = palette._result_entries[0]
        self.assertEqual("create", entry["kind"])
        palette._dispatch_entry(entry)
        return entry, action_host

    def test_time_range_is_previewed_and_saved(self):
        entry, _host = self._create_from_text("내일 오후 3시~5시 범위회의")
        self.assertIn("15:00 ~ 17:00", entry["subtitle"])
        [row] = search_repo.search_unified_tasks("범위회의")
        day = entry["params"]["date"]
        self.assertEqual((f"{day} 15:00:00", f"{day} 17:00:00"), (row["deadline"], row["end_date"]))

    def test_day_range_is_saved_as_an_all_day_schedule(self):
        entry, _host = self._create_from_text("내일부터 3일간 출장여행")
        self.assertIn("종일", entry["subtitle"])
        [row] = search_repo.search_unified_tasks("출장여행")
        self.assertEqual(1, row["all_day"])
        self.assertEqual(f"{entry['params']['end_date']} 00:00:00", row["end_date"])

    def test_repeat_opens_the_routine_editor_and_saves_nothing_yet(self):
        calls = []
        with patch.object(
            _ActionHost,
            "open_task_dialog",
            lambda _self, *args, **kwargs: calls.append((args, kwargs)),
            create=True,
        ):
            entry, _host = self._create_from_text("매주 월요일 10시 팀회의")
        self.assertIn("월", entry["subtitle"])
        [(args, kwargs)] = calls
        self.assertEqual(1, args[0].dayOfWeek())
        self.assertEqual("routine", kwargs["task_type"])
        self.assertEqual(
            {
                "name": "10:00 팀회의",
                "cycle_type": "weekly",
                "recurrence": "mode=weekly;weekday=0",
            },
            kwargs["prefill_dict"],
        )
        self.assertEqual([], search_repo.search_unified_tasks("팀회의"))

    def test_routine_editor_takes_the_prefilled_repeat(self):
        dialog = UnifiedTaskDialog(
            initial_date=QDate(2026, 12, 25),
            task_type="routine",
            prefill_dict={
                "name": "정산",
                "cycle_type": "monthly",
                "recurrence": "mode=day_of_month;slot=1;day=25",
            },
        )
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.repeat_task_radio.isChecked())
        self.assertEqual("monthly", dialog._routine_cycle_type)
        self.assertIn("day=25", dialog._routine_recurrence)

    def test_palette_exit_commands_use_confirmed_application_exit_path(self):
        exit_calls = []
        host = types.SimpleNamespace(request_app_exit=lambda: exit_calls.append("exit"))

        OverlayApp.handle_palette_command(host, "request_app_exit", {})
        OverlayApp.handle_palette_command(host, "exit_app", {})

        self.assertEqual(["exit", "exit"], exit_calls)

    def test_handle_palette_command_opens_records_and_jumps_date(self):
        host = _ActionHost()

        OverlayApp.handle_palette_command(host, "open_task_record", {"task_id": 42})
        OverlayApp.handle_palette_command(host, "open_directive_record", {"directive_id": 77})
        OverlayApp.handle_palette_command(host, "jump_to_date", {"date": "2026-04-08"})

        self.assertEqual([(42, 0)], host.modify_calls)
        self.assertEqual([77], host.directive_calls)
        self.assertEqual("2026-04-08", host.current_date.toString("yyyy-MM-dd"))
        self.assertEqual((True, True, True), host.refresh_calls[-1])


if __name__ == "__main__":
    unittest.main()
