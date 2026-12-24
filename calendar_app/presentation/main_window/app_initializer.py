# -*- coding: utf-8 -*-
"""OverlayApp initialization helpers."""

from __future__ import annotations

import logging

from PyQt6.QtCore import QDate, QSettings, Qt, QTimer

from calendar_app.app_metadata import APP_NAME
from calendar_app.application.calendar_provider_catalog import CALDAV_SERVICES
from calendar_app.infrastructure.google_sync.common import (
    ensure_gcal_startup_defaults,
    fetch_google_meeting_links_once,
)
from calendar_app.presentation.main_window.ui_builder import setup_idle_lock_ui, setup_main_ui
from calendar_app.preset_manager import PresetManager
from calendar_app.shared.calendar_display_settings import (
    read_weekday_display_mode,
    weekday_display_flags,
)

logger = logging.getLogger(__name__)


def initialize_overlay_app(app) -> None:
    app.settings = QSettings("kimhyojin", "Dark Calendar")
    app.setWindowTitle(APP_NAME)
    ensure_gcal_startup_defaults(app.settings)
    fetch_google_meeting_links_once(app.settings)
    _initialize_focus_timer_defaults(app)
    app.old_pos_drag = None
    app._native_window_drag = False
    app.is_visible = True
    app._exit_requested = False
    app._tray_available = False
    app.tray_icon = None
    app.autostart_act = None
    app.autostart_menu_act = None
    app.autostart_tray_act = None
    app._autostart_settings_poll_timer = None
    app._autostart_settings_poll_attempts = 0
    app._autostart_settings_poll_target = None
    app.is_focus_mode = False
    app.is_fullscreen = False
    app._focus_saved_dock_visibility = None
    app._focus_saved_chrome_visibility = None
    app._focus_entry_was_fullscreen = False
    app._focus_entry_was_maximized = False
    app._focus_windowed_was_maximized = False
    app._focus_fullscreen_btn = None
    app._focus_task_type = None  # 'schedule' | 'directive' for the focus target
    app._global_hotkeys = None  # keyboard_shortcuts.GlobalHotkeys (RegisterHotKey)
    app._top_bar_menu_wrapper = None
    app.act_topbar_auto_hide = None
    app._resize_dir = None
    app._screen_fill_active = False
    app._last_clicked_date = None
    app._calendar_keyboard_date = None
    app.left_panel_mode = app.settings.value("left_panel_mode", "today", type=str)
    app.cal_show_weekends = app.settings.value("cal_show_weekends", True, type=bool)
    app.cal_start_monday = app.settings.value("cal_start_monday", True, type=bool)
    app.cal_show_month = app.settings.value("cal_show_month", False, type=bool)
    app.cal_weekday_display_mode = read_weekday_display_mode(app.settings)
    app.cal_show_weekday = weekday_display_flags(app.cal_weekday_display_mode)[1]
    app.view_mode_state = app.settings.value("view_mode_state", "monthly", type=str)
    app.cal_week_layout = app.settings.value("cal_week_layout", "time", type=str)
    app.setMouseTracking(True)
    app.preset_manager = PresetManager(app)
    app.selected_task_ids = set()
    app.selected_directive_ids = set()
    app.active_editing_task_ids = set()
    app._panel_task_frames = {}
    app._panel_directive_frames = {}
    import json as _json

    _raw_exp = app.settings.value("expanded_task_ids", "[]")
    try:
        app.expanded_tids = set(_json.loads(str(_raw_exp)))
    except Exception:
        app.expanded_tids = set()
    del _json
    app._latest_agenda_data = None
    app._latest_calendar_range_data = None
    app._latest_directive_data = None
    app._right_panel_render_deferred = False
    app._right_panel_show_watch = None
    app._last_clicked_task_id = None
    app._widget_mode_coordinator = None
    app._unified_widget_controller = None
    app._panel_widget_mode_controller = None
    app._welcome_banner = None
    app.navigation_rail = None

    app.gcal_sync = None
    app._gcal_sync_issue_count = 0
    app._gcal_waiting_for_auth = False
    app._bg_workers = []
    app._outlook_sync_controller = None
    app.outlook_sync_timer = None
    app._caldav_sync_controllers = {}
    for service in CALDAV_SERVICES:
        setattr(app, service + "_sync_timer", None)
        setattr(app, service + "_startup_sync_timer", None)
    app._calendar_sync_coordinator = None
    app._wake_sync_timer = None
    app.icloud_sync_timer = None
    app.naver_sync_timer = None
    app.icloud_startup_sync_timer = None
    app.naver_startup_sync_timer = None
    app._sync_worker = None
    app._auth_worker = None
    app._is_shutting_down = False
    app._shutdown_in_progress = False
    app._shutdown_complete = False
    app._layout_saved = False
    app._layout_restore_succeeded = False
    app._layout_restore_source = "none"
    app._is_dragging = False
    app._drag_pending_refresh = False
    app._task_dialog_refresh_depth = 0
    app._presentation_refresh_depth = 0
    app._task_dialog_pending_refresh = {"left": False, "center": False, "right": False}
    app._task_dialog_pending_data_refresh = False
    app._is_calendar_range_dragging = False
    app._active_calendar_range_drag_cell = None
    app._create_range_preview_cells = []
    app._last_drop_blocked_readonly_ids = []
    app._last_drop_failed_ids = []
    app._system_theme_style_hints = None
    app._system_theme_refresh_timer = None
    app._last_system_text_theme = None
    app._last_applied_system_text_theme = None
    app._pending_system_text_theme = None
    app._system_theme_apply_count = 0

    from calendar_app.domain.task_constants import load_custom_labels

    load_custom_labels()

    app.is_locked = app.settings.value("is_locked", False, type=bool)
    last_date_str = app.settings.value("last_working_date")
    app.current_date = QDate.currentDate()
    if isinstance(last_date_str, str):
        saved_date = QDate.fromString(last_date_str, Qt.DateFormat.ISODate)
        if saved_date.isValid():
            app.current_date = saved_date

    setup_main_ui(app)
    setup_idle_lock_ui(app)
    app.initialize_system_theme_listener()
    _setup_command_palette(app)
    app.init_overlay_manager()
    _initialize_routine_rollover(app)

    if hasattr(app, "lock_btn"):
        app.lock_btn.setChecked(app.is_locked)
        # 고정 상태는 패널 렌더 결과에 들어가지 않는다.
        with app.presentation_refresh_only():
            app.toggle_lock_mode()

    app.generate_today_routines()
    app.init_gcal_sync_timer()
    from calendar_app.presentation.main_window.outlook_sync_controller import OutlookSyncController

    app._outlook_sync_controller = OutlookSyncController(app)
    app.outlook_sync_timer = app._outlook_sync_controller.timer
    from calendar_app.presentation.main_window.caldav_sync_controller import CalDAVSyncController

    for service in CALDAV_SERVICES:
        controller = CalDAVSyncController(app, service)
        app._caldav_sync_controllers[service] = controller
        setattr(app, service + "_sync_timer", controller.timer)
        setattr(app, service + "_startup_sync_timer", controller.startup_timer)
    from calendar_app.presentation.main_window.calendar_sync_coordinator import (
        CalendarSyncCoordinator,
    )

    app._calendar_sync_coordinator = CalendarSyncCoordinator(app)
    _initialize_alarm_checker(app)
    _initialize_daily_summary(app)

    from calendar_app.infrastructure.runtime import infra_manager

    infra_manager.setup_app_infrastructure(app)
    app.check_first_time_setup()
    app.refresh_gcal_sync_state(authenticate_silently=True)

    # Global icon is now set in bootstrap.py

    # Final post-startup recovery: re-dock/refresh panels if legacy window state was broken.
    QTimer.singleShot(0, lambda: _force_restore_docks_and_panels(app))


def _initialize_focus_timer_defaults(app) -> None:
    defaults = {
        "focus_mode_type": "pomodoro",
        "pomodoro_focus_minutes": 25,
        "pomodoro_short_break_minutes": 5,
        "pomodoro_long_break_minutes": 15,
        "pomodoro_long_break_every": 4,
        "pomodoro_auto_start_break": True,
        "pomodoro_auto_start_focus": True,
        "pomodoro_daily_goal_cycles": 8,
    }
    for key, default in defaults.items():
        if app.settings.value(key, None) is None:
            app.settings.setValue(key, default)

    migration_key = "pomodoro_auto_start_transition_defaults_v2"
    if app.settings.value(migration_key, None) is None:
        app.settings.setValue("pomodoro_auto_start_break", True)
        app.settings.setValue("pomodoro_auto_start_focus", True)
        app.settings.setValue(migration_key, True)


def _initialize_alarm_checker(app) -> None:
    try:
        from calendar_app.presentation.widgets.alarm_checker import TaskAlarmChecker

        app.task_alarm_checker = TaskAlarmChecker(app, parent=app)
    except Exception:
        logger.exception("Failed to initialize TaskAlarmChecker")


def _initialize_routine_rollover(app) -> None:
    try:
        from calendar_app.application import routine_advanced_service as routine_service

        created = routine_service.ensure_overdue_routines_rollover()
        if created:
            app.schedule_panel_refresh(left=True, center=True, right=True)
    except Exception:
        logger.exception("Failed initial overdue routine rollover")


def _force_restore_docks_and_panels(app) -> None:
    try:
        # dock_manager is now self (OverlayApp), no separate show() needed.
        if hasattr(app, "focus_frame"):
            app.focus_frame.hide()

        # A successful QMainWindow.restoreState() is authoritative.  During a
        # language-change restart this callback may run before the main window
        # is visible, when isVisible() is false for every correctly restored
        # dock.  Re-adding them at that moment destroys the saved splitter tree.
        if not getattr(app, "_layout_restore_succeeded", False):
            dock_specs = [
                ("left_dock", Qt.DockWidgetArea.LeftDockWidgetArea),
                ("center_dock", Qt.DockWidgetArea.LeftDockWidgetArea),
                ("routine_dock", Qt.DockWidgetArea.RightDockWidgetArea),
                ("directive_dock", Qt.DockWidgetArea.RightDockWidgetArea),
            ]
            for attr, area in dock_specs:
                dock = getattr(app, attr, None)
                if dock is None:
                    continue
                if not dock.isFloating():
                    app.dock_manager.addDockWidget(area, dock)
                dock.show()

        if hasattr(app, "sync_panel_menu_state"):
            app.sync_panel_menu_state()
        if hasattr(app, "_on_any_dock_float_changed"):
            app._on_any_dock_float_changed()
        if hasattr(app, "schedule_panel_refresh"):
            # Construction rendered every panel from current data.  Re-render only the
            # panels whose render signature (theme, date, filters, calendar height) changed.
            app.schedule_panel_refresh(left=True, center=True, right=True, mark_dirty=False)
    except Exception:
        logger.exception("Failed post-startup dock/panel recovery")


def _initialize_daily_summary(app) -> None:
    try:
        from calendar_app.presentation.dialogs.daily_summary_dialog import (
            maybe_show_daily_summary,
            schedule_daily_summary_timer,
        )

        app._daily_summary_timer = schedule_daily_summary_timer(app)

        def _show_after_startup():
            # 스플래시가 완전히 사라지고 메인 창이 자리 잡은 뒤에만 브리핑을 띄운다.
            # first_paint 시점에 바로 열면 splash.finish()보다 먼저 실행되어
            # 모달 dialog가 splash와 겹치며 부팅을 막을 수 있다.
            QTimer.singleShot(400, lambda: maybe_show_daily_summary(app))

        app.first_paint.connect(_show_after_startup)
    except Exception:
        logger.exception("Failed to initialize daily summary")


def _setup_command_palette(app) -> None:
    try:
        from calendar_app.presentation.widgets.command_palette import CommandPalette

        app.command_palette = CommandPalette(app)
        app.command_palette.execute_command.connect(app.handle_palette_command)
    except Exception:
        logger.exception("Failed to initialize CommandPalette")
