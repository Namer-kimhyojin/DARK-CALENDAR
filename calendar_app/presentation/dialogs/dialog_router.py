# -*- coding: utf-8 -*-
"""Dialog-related action handlers mixin."""

import logging
import time

from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from calendar_app.app_metadata import APP_AUTHOR, APP_EMAIL, APP_VERSION
from calendar_app.infrastructure.i18n import (
    get_locale_display_name,
    i18n,
    list_available_locale_codes,
    t,
)

logger = logging.getLogger(__name__)


def _database_change_marker():
    from calendar_app.infrastructure.db.database_unified import db_manager

    try:
        return db_manager.change_marker()
    except Exception:
        return None


def _bind_task_dialog_modal_owner(dialog, app_context):
    """Keep business callbacks on the app while stacking above the invoking modal."""
    if not isinstance(dialog, QDialog) or not isinstance(app_context, QWidget):
        return
    owner = QApplication.activeModalWidget()
    if owner is None or owner is dialog or owner is app_context or not owner.isVisible():
        return
    ancestor = owner
    while ancestor is not None and ancestor is not app_context:
        ancestor = ancestor.parentWidget()
    if ancestor is not app_context:
        return
    # QWindow's transient parent is the native top-level owner. QObject/QWidget
    # parenting stays on app_context for editing locks, settings and callbacks.
    dialog.winId()
    owner.winId()
    handle, owner_handle = dialog.windowHandle(), owner.windowHandle()
    if handle is not None and owner_handle is not None:
        handle.setTransientParent(owner_handle)


_DIALOG_ROUTE_MAP = {
    "task_dialog": "open_task_dialog",
    "work_management_dialog": "open_work_management_dialog",
    "task_management_dialog": "open_task_management_dialog",
    "directive_management_dialog": "open_directive_management_dialog",
    "routine_management_dialog": "open_routine_management_dialog",
    "gcal_settings_dialog": "open_gcal_settings_dialog",
    "calendar_sync_hub": "open_calendar_sync_hub",
    "calendar_management": "open_calendar_management",
    "calendar_sync_issues": "open_calendar_sync_issues",
    "outlook_settings_dialog": "open_outlook_settings_dialog",
    "caldav_settings_dialog": "open_caldav_settings_dialog",
    "gcal_sync_issues_dialog": "open_gcal_sync_issues_dialog",
    "daily_summary_dialog": "open_daily_summary_dialog",
    "calendar_print_dialog": "open_calendar_print_dialog",
    "backup_dialog": "open_backup_dialog",
    "modify_task_dialog": "open_modify_task_dialog",
    "directive_dialog": "open_directive_dialog",
    "routine_add_dialog": "open_routine_add_dialog",
    "focus_log_dialog": "open_focus_log_dialog",
    "checklist_manager_dialog": "open_checklist_manager",
}


def _panel_shortcut_help_html(panel_name: str) -> str:
    from calendar_app.infrastructure.runtime.keyboard_shortcuts import get_key

    quick_title = t("panel.help.quick_title", "{panel} Quick Help", panel=panel_name)
    intro = t(
        "panel.help.recovery_intro",
        "If the menu bar is hidden, use these shortcuts to recover quickly.",
    )
    # Each label holds a {key} field. t() names its first parameter "key", so the
    # shortcut cannot be passed as key=; fill the field here so it never shows literally.
    rows = (
        ("magnet_mode", t("panel.help.magnet", "{key}: toggle magnet mode")),
        ("topbar", t("panel.help.topbar", "{key}: show or hide the top bar")),
        ("lock_mode", t("panel.help.lock", "{key}: toggle lock mode")),
    )
    items = "".join(
        "<li>" + str(label).replace("{key}", f"<b>{get_key(shortcut_id)}</b>") + "</li>"
        for shortcut_id, label in rows
    )
    return f"<h3>{quick_title}</h3><p>{intro}</p><ul>{items}</ul>"


def route_dialog(app, dialog_key: str, *args, **kwargs):
    """Route a dialog key to the corresponding app dialog opener method."""
    if app is None:
        logger.warning("route_dialog called with app=None key=%s", dialog_key)
        return None

    key = str(dialog_key or "").strip()
    method_name = _DIALOG_ROUTE_MAP.get(key, key)
    target = getattr(app, method_name, None)

    # Fallback: when a method name is given without "open_" prefix.
    if target is None and key and not key.startswith("open_"):
        alt_method = f"open_{key}"
        target = getattr(app, alt_method, None)
        if callable(target):
            method_name = alt_method

    if not callable(target):
        logger.error("route_dialog target not found: key=%s method=%s", key, method_name)
        return None

    try:
        return target(*args, **kwargs)
    except Exception:
        logger.exception("route_dialog failed: key=%s method=%s", key, method_name)
        raise


def _current_lang() -> str:
    return str(getattr(i18n, "lang", "en") or "en")


def _default_calendar_help_title() -> str:
    return "How to Use Calendar"


def _default_calendar_help_content() -> str:
    return """
        <h3>How to Use Calendar</h3>
        <hr>
        <b>1) Add Schedule</b><br>
        Double-click a date or press <b>Ctrl + N</b>.<br><br>

        <b>2) Modify Schedule</b><br>
        Double-click a schedule to edit details.<br><br>

        <b>3) Delete Schedule</b><br>
        Select a schedule and press <b>Delete</b>.<br><br>

        <b>4) Navigation</b><br>
        Use <b>Ctrl + Arrow Keys</b> to change dates rapidly.
    """.strip()


class DialogActionsMixin:
    """Mixin providing dialog-opening action methods for the main window."""

    def open_calendar_sync_hub(self, checked=False, section="calendars"):
        from calendar_app.presentation.dialogs.calendar_sync_hub import open_calendar_sync_hub

        if self._acquire_dialog_guard("calendar_sync_hub"):
            return open_calendar_sync_hub(self, section)

    def open_calendar_management(self, checked=False):
        return self.open_calendar_sync_hub(section="calendars")

    def open_calendar_sync_issues(self, checked=False):
        return self.open_calendar_sync_hub(section="issues")

    def open_outlook_settings_dialog(self, checked=False):
        from calendar_app.presentation.main_window.outlook_sync_controller import (
            open_outlook_settings,
        )

        if self._acquire_dialog_guard("outlook_settings"):
            return open_outlook_settings(self)

    def open_caldav_settings_dialog(self, checked=False, service="icloud"):
        from calendar_app.presentation.main_window.caldav_sync_controller import (
            open_caldav_settings,
        )

        if self._acquire_dialog_guard("caldav_settings"):
            return open_caldav_settings(self, service)

    # ------------------------------------------------------------------
    # Guard: prevent duplicate dialogs opened within 500ms
    # ------------------------------------------------------------------
    def _acquire_dialog_guard(self, key: str) -> bool:
        if not hasattr(self, "_dialog_guards"):
            self._dialog_guards = {}
        now = time.monotonic()
        last = self._dialog_guards.get(key, 0.0)
        if now - last < 0.5:
            return False
        self._dialog_guards[key] = now
        return True

    def open_backup_dialog(self, checked=False):
        """Save all data to a file or bring it back, also from another PC."""
        if not self._acquire_dialog_guard("open_backup_dialog"):
            return None

        from calendar_app.presentation.dialogs.backup_dialog import BackupDialog

        return BackupDialog(self).exec()

    def open_daily_summary_dialog(self, checked=False):
        """Open the daily briefing settings manually, even when auto-display is disabled."""
        if not self._acquire_dialog_guard("open_daily_summary_dialog"):
            return None

        from calendar_app.presentation.dialogs.daily_summary_dialog import DailySummaryDialog

        dialog = DailySummaryDialog(parent=self, show_settings=True)
        return dialog.exec()

    # ------------------------------------------------------------------
    # Schedule / Task dialogs
    # ------------------------------------------------------------------
    def open_calendar_print_dialog(self, checked=False):
        if not self._acquire_dialog_guard("open_calendar_print_dialog"):
            return

        from calendar_app.presentation.dialogs.calendar_print_dialog import (
            CalendarPrintDialog,
        )

        dialog = CalendarPrintDialog(self)
        dialog.exec()

    def open_task_dialog(
        self, initial_date=None, task_type=None, end_date=None, initial_time=None, **kwargs
    ):
        end_time = kwargs.pop("end_time", None)

        if isinstance(initial_date, bool):
            initial_date = None

        # Legacy convenience: open existing task from callers that pass task_id only.
        if (
            isinstance(initial_date, int)
            and not isinstance(initial_date, bool)
            and task_type is None
            and end_date is None
            and initial_time is None
            and end_time is None
            and not kwargs
        ):
            if hasattr(self, "open_modify_task_dialog"):
                return self.open_modify_task_dialog(initial_date)
            return None

        # ClickableCell.doubleClicked emits (QDate, target_time) as a tuple;
        # handle_cell_shift_click calls open_task_dialog(start_d, None, end_d) positionally.
        if isinstance(initial_date, tuple):
            pack = initial_date
            initial_date = pack[0] if len(pack) > 0 else None
            if initial_time is None and len(pack) > 1:
                initial_time = pack[1]

        # Legacy positional API compatibility:
        # open_task_dialog(start_date, start_time, end_date, end_time)
        try:
            from PyQt6.QtCore import QDate, QTime

            if isinstance(task_type, QTime) and (end_date is None or isinstance(end_date, QDate)):
                if end_time is None and isinstance(initial_time, QTime):
                    end_time = initial_time
                initial_time = task_type
                task_type = None
        except Exception:
            pass

        if end_time is not None:
            kwargs["end_time"] = end_time

        from calendar_app.presentation.dialogs.task_dialog_unified import UnifiedTaskDialog

        guard_started = hasattr(self, "begin_task_dialog_refresh_guard")
        if guard_started:
            self.begin_task_dialog_refresh_guard()
        try:
            dlg = UnifiedTaskDialog(
                self,
                initial_date=initial_date,
                initial_time=initial_time,
                task_type=task_type,
                end_date=end_date,
                **kwargs,
            )
            if hasattr(dlg, "task_added"):
                dlg.task_added.connect(self.handle_task_added)
            _bind_task_dialog_modal_owner(dlg, self)
            bind_range_preview = getattr(self, "_bind_create_range_preview", None)
            if callable(bind_range_preview):
                bind_range_preview(dlg)
            return dlg.exec()
        finally:
            if guard_started:
                self.end_task_dialog_refresh_guard()

    def open_modify_task_dialog(self, task_id, tab_index=0):
        from PyQt6.QtWidgets import QDialog

        if not self._acquire_dialog_guard(f"open_modify_task_dialog:{task_id}"):
            return

        refresh_guard_started = hasattr(self, "begin_task_dialog_refresh_guard")
        if refresh_guard_started:
            self.begin_task_dialog_refresh_guard()
        try:
            from calendar_app.infrastructure.db import task_repo as _task_repo

            task_data = _task_repo.get_unified_task(task_id)
            task_type = (task_data or {}).get("type", "schedule")

            # 일정/일반업무 모두 UnifiedTaskDialog modify 모드 사용 — 등록 창과 구성 통일
            from calendar_app.presentation.dialogs.modify_task_dialog_unified import (
                UnifiedModifyTaskDialog,
            )

            dlg = UnifiedModifyTaskDialog(task_id, self)

            if hasattr(dlg, "tabs") and tab_index > 0:
                dlg.tabs.setCurrentIndex(tab_index)

            _bind_task_dialog_modal_owner(dlg, self)
            before = _database_change_marker()
            result = dlg.exec()
            # Closing without saving used to redraw every panel (about 0.4 s).
            # Skip it only when nothing at all was written while the dialog was open.
            if (
                result == QDialog.DialogCode.Accepted
                or before is None
                or _database_change_marker() != before
            ):
                self._refresh_all_panels()
            if result == QDialog.DialogCode.Accepted and task_type != "routine":
                if hasattr(self, "wake_calendar_sync"):
                    self.wake_calendar_sync()
                if getattr(dlg, "post_commit_gcal_delete_queued", False) and hasattr(
                    self, "wake_gcal_sync"
                ):
                    self.wake_gcal_sync()
            if (
                result == QDialog.DialogCode.Accepted
                and task_type != "routine"
                and self.settings.value("gcal_enabled", "true") == "true"
            ):
                from calendar_app.infrastructure.google_sync.push_queue import gcal_push_queue

                task = _task_repo.get_unified_task(task_id)
                if task and not getattr(dlg, "skip_post_commit_gcal_sync", False):
                    task.update(getattr(dlg, "post_commit_gcal_sync_overrides", {}) or {})
                    gcal_push_queue.enqueue(self, task, create_if_missing=True)
            return result
        except Exception:
            logger.exception("open_modify_task_dialog failed for task_id=%s", task_id)
            return None
        finally:
            if refresh_guard_started:
                self.end_task_dialog_refresh_guard()

    # ------------------------------------------------------------------
    # Work management (tabbed) dialogs
    # ------------------------------------------------------------------
    def open_work_management_dialog(self, checked=False, start_tab="schedule"):
        from calendar_app.presentation.dialogs.management_dialogs import WorkManagementTabbedDialog

        dlg = WorkManagementTabbedDialog(self, start_tab=start_tab)
        dlg.exec()
        self.schedule_panel_refresh(left=True, center=True, right=True)

    def open_task_management_dialog(self, checked=False):
        from calendar_app.presentation.dialogs.management_dialogs import TaskManagementDialog

        dlg = TaskManagementDialog(self)
        dlg.exec()
        self.schedule_panel_refresh(left=True, center=True)

    def open_directive_management_dialog(self, checked=False):
        from calendar_app.presentation.dialogs.management_dialogs import DirectiveManagementDialog

        dlg = DirectiveManagementDialog(self)
        dlg.exec()
        self.schedule_panel_refresh(right=True)

    def open_routine_management_dialog(self, checked=False):
        from calendar_app.presentation.dialogs.management_dialogs import RoutineManagementDialog

        dlg = RoutineManagementDialog(self)
        dlg.exec()
        self.schedule_panel_refresh(right=True)

    # ------------------------------------------------------------------
    # Register dialogs
    # ------------------------------------------------------------------
    def open_directive_dialog(self, checked=False, task_id=None, initial_date=None):
        from calendar_app.presentation.dialogs.directive_dialog import DirectiveDialog

        # triggered passes checked=False as first arg if no other args bound.
        # If called with task_id positionally, task_id is the first arg.
        if isinstance(checked, int) and not isinstance(checked, bool):
            # Likely called as open_directive_dialog(task_id)
            task_id = checked

        dlg = DirectiveDialog(self, task_id=task_id, initial_date=initial_date)
        if dlg.exec():
            self.schedule_panel_refresh(right=True)

    def open_routine_add_dialog(self, checked=False):
        return self.open_task_dialog(task_type="routine")

    # ------------------------------------------------------------------
    # Checklist / Focus log
    # ------------------------------------------------------------------
    def open_checklist_manager(self, checked=False):
        from calendar_app.presentation.dialogs.checklist_manager_dialog_advanced import (
            ChecklistManagerDialog,
        )

        dlg = ChecklistManagerDialog(self)
        dlg.exec()

    def open_focus_log_dialog(self, checked=False):
        try:
            from calendar_app.presentation.dialogs.focus_log_dialog import FocusLogDialog

            dlg = FocusLogDialog(self)
            dlg.exec()
        except Exception:
            logger.exception("open_focus_log_dialog failed")

    # ------------------------------------------------------------------
    # Help / Info
    # ------------------------------------------------------------------
    def show_shortcut_guide(self, checked=False):
        if not self._acquire_dialog_guard("show_shortcut_guide"):
            return

        from calendar_app.presentation.dialogs.help_center_dialog import HelpCenterDialog

        dialog = HelpCenterDialog(
            self,
            app_version=APP_VERSION,
            app_author=APP_AUTHOR,
            app_email=APP_EMAIL,
        )
        dialog.exec()

    def show_calendar_help(self, checked=False):
        from PyQt6.QtCore import Qt

        title = t("help.title") or _default_calendar_help_title()
        content = t("help.content") or _default_calendar_help_content()
        # The window title already names the help; drop the same heading and rule
        # at the top of the body so it is not said twice.
        import re

        heading = re.match(r"\s*<h3>(.*?)</h3>\s*(?:<hr\s*/?>)?\s*", content, re.S)
        if heading and re.sub(r"<[^>]+>", "", heading.group(1)).strip() == title.strip():
            content = content[heading.end() :]
        range_help = (
            f"<br><br><b>{t('calendar.range_create_help_title', '여러 날 일정 빠르게 만들기')}</b><br>"
            f"{t('calendar.range_create_hint', '빈 날짜를 드래그해 여러 날의 종일 일정을 만드세요.')}<br>"
            f"{t('calendar.range_create_shift_hint', '시작 날짜 클릭 후 Shift+종료 날짜 클릭으로도 범위를 등록할 수 있습니다.')}"
        )
        content = (
            f"{content}{range_help}"
            f"{_panel_shortcut_help_html(t('panel.main_calendar', 'Main Calendar'))}"
        )
        msg = QMessageBox(self)
        msg.setWindowTitle(title)
        msg.setText(content)
        msg.setTextFormat(Qt.TextFormat.RichText)
        msg.exec()

    def show_panel_shortcut_help(self, panel_name):
        from PyQt6.QtCore import Qt

        # The caller names the panel; panel.help.title is "{panel} shortcuts".
        panel = str(panel_name or "").strip() or t("panel.help.default_name", "Panel")
        msg = QMessageBox(self)
        msg.setWindowTitle(t("panel.help.title", "{panel} shortcuts", panel=panel))
        msg.setText(_panel_shortcut_help_html(panel))
        msg.setTextFormat(Qt.TextFormat.RichText)
        msg.exec()

    # ------------------------------------------------------------------
    # Language settings (tray shortcut)
    # ------------------------------------------------------------------
    def open_language_settings_dialog(self, checked=False):
        from PyQt6.QtWidgets import QInputDialog

        lang_names = []
        lang_codes = []
        lang_codes_all = sorted(list_available_locale_codes())
        lang_set = set(lang_codes_all)
        for code in lang_codes_all:
            if code == "zh" and ("zh-CN" in lang_set or "zh-TW" in lang_set):
                continue
            lang_names.append(get_locale_display_name(code))
            lang_codes.append(code)
        if not lang_codes:
            return
        current = self.settings.value("language", "ko")
        current_idx = lang_codes.index(current) if current in lang_codes else 0
        chosen, ok = QInputDialog.getItem(
            self,
            t("menu.language", "Language"),
            t("dialog.language.prompt", "Select a language:"),
            lang_names,
            current_idx,
            False,
        )
        if ok and chosen:
            idx = lang_names.index(chosen)
            self.set_language(lang_codes[idx])

    def open_pomodoro_settings_dialog(self, checked=False):
        """Open the Pomodoro/Focus timer settings dialog."""
        from calendar_app.presentation.dialogs.pomodoro_settings_dialog import (
            PomodoroSettingsDialog,
        )

        dlg = PomodoroSettingsDialog(self)
        if dlg.exec() and hasattr(self, "refresh_focus_timer_settings"):
            self.refresh_focus_timer_settings()
