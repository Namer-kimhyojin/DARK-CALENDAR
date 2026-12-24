# -*- coding: utf-8 -*-
"""Main application window shell."""

from PyQt6.QtCore import QDate
from PyQt6.QtWidgets import QApplication, QMainWindow

from calendar_app.presentation.main_window.action_handlers import ActionHandlersMixin
from calendar_app.presentation.main_window.app_initializer import initialize_overlay_app
from calendar_app.presentation.main_window.window_events import WindowEventsMixin
from calendar_app.presentation.main_window.window_ui_actions import (
    MainWindowUiActionsMixin,
    build_ui_font,
)


class OverlayApp(MainWindowUiActionsMixin, ActionHandlersMixin, WindowEventsMixin, QMainWindow):
    def __init__(self):
        super().__init__()
        initialize_overlay_app(self)

    def show_command_palette(self):
        if not hasattr(self, "command_palette"):
            return
        active = QApplication.activeWindow()
        target = active if active is not None and active is not self.command_palette else self
        try:
            rect = target.frameGeometry()
        except Exception:
            rect = target.geometry()
        self.command_palette.show_at_center(rect)

    def handle_palette_command(self, cmd_id: str, params: dict):
        """Execute commands from the palette."""
        params = params or {}
        if cmd_id == "theme_dark":
            self.change_text_theme("dark")
        elif cmd_id == "theme_light":
            self.change_text_theme("light")
        elif cmd_id in {"sync_google", "sync_calendars"}:
            self.sync_calendars()
        elif cmd_id == "toggle_top_bar":
            self.toggle_top_bar()
        elif cmd_id == "toggle_top_bar_auto_hide":
            self.toggle_top_bar_auto_hide()
        elif cmd_id == "toggle_navigation_rail":
            self.toggle_navigation_rail()
        elif cmd_id == "open_checklist_manager":
            self.open_checklist_manager()
        elif cmd_id == "toggle_routine":
            if hasattr(self, "routine_dock"):
                self.routine_dock.setVisible(not self.routine_dock.isVisible())
        elif cmd_id == "toggle_schedule":
            if hasattr(self, "left_dock"):
                self.left_dock.setVisible(not self.left_dock.isVisible())
            if hasattr(self, "center_dock"):
                self.center_dock.setVisible(not self.center_dock.isVisible())
        elif cmd_id in {"exit_app", "request_app_exit"}:
            self.request_app_exit()
        elif cmd_id == "create_task_nlp":
            # NLP task creation logic
            try:
                from calendar_app.infrastructure.db import task_repo
                from calendar_app.infrastructure.i18n import t

                title = params.get("title", t("dialog.task.untitled", "제목 없음"))
                date_value = params.get("date")
                time_value = params.get("time") or "00:00:00"
                if hasattr(date_value, "toString"):
                    date_str = date_value.toString("yyyy-MM-dd")
                else:
                    date_str = str(date_value or QDate.currentDate().toString("yyyy-MM-dd"))[:10]
                if hasattr(time_value, "toString"):
                    time_str = time_value.toString("HH:mm:ss")
                else:
                    time_str = str(time_value or "00:00:00")
                    if len(time_str) == 5:
                        time_str = f"{time_str}:00"

                repeat = params.get("repeat")
                if repeat:
                    # A series is many rows, so the user confirms it in the editor.
                    self.open_task_dialog(
                        QDate.fromString(date_str, "yyyy-MM-dd"),
                        task_type="routine",
                        prefill_dict={"name": title, **repeat},
                    )
                    return

                end_value = None
                if params.get("all_day"):
                    time_str = "00:00:00"
                    end_value = f"{params.get('end_date') or date_str} 00:00:00"
                elif params.get("end_time"):
                    end_value = f"{params.get('end_date') or date_str} {params['end_time']}:00"
                elif params.get("end_date"):
                    end_value = f"{params['end_date']} {time_str}"

                from calendar_app.shared.alarm_defaults import default_alarm_time

                # Create as task
                task_id = task_repo.create_unified_task(
                    {
                        "name": title,
                        "deadline": f"{date_str} {time_str}",
                        "end_date": end_value,
                        "all_day": int(bool(params.get("all_day"))),
                        "status": "todo",
                        "type": "schedule",
                        "calendar_id": "local::기본",
                        "alarm_time": default_alarm_time(),
                    }
                )
                if hasattr(self, "schedule_panel_refresh"):
                    self.schedule_panel_refresh(left=True, center=True, right=True)

                # Show localized feedback
                if hasattr(self, "show_toast"):
                    msg = t("palette.task_registered", "Registered: {title}").format(title=title)
                    self.show_toast(t("palette.title", "Command Palette"), msg)
            except Exception as e:
                print(f"Failed to create task via NLP: {e}")
        elif cmd_id == "open_task_record":
            task_id = params.get("task_id")
            if task_id is not None and hasattr(self, "open_modify_task_dialog"):
                self.open_modify_task_dialog(int(task_id), 0)
        elif cmd_id == "open_directive_record":
            directive_id = params.get("directive_id")
            if directive_id is not None and hasattr(self, "open_directive_dialog"):
                self.open_directive_dialog(int(directive_id))
        elif cmd_id == "jump_to_date":
            date_str = str(params.get("date") or "")
            qdate = QDate.fromString(date_str[:10], "yyyy-MM-dd")
            if qdate.isValid():
                self.current_date = qdate
                if hasattr(self, "schedule_panel_refresh"):
                    self.schedule_panel_refresh(left=True, center=True, right=True)


__all__ = ["OverlayApp", "build_ui_font"]
