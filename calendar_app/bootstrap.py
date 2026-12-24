# -*- coding: utf-8 -*-
"""Application bootstrap/runtime entry helpers."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
import weakref

from PyQt6 import sip
from PyQt6.QtCore import (
    QCoreApplication,
    QEvent,
    QProcess,
    QSettings,
    QSharedMemory,
    QThread,
    QTimer,
    QtMsgType,
    qInstallMessageHandler,
)
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

from calendar_app.app_metadata import APP_NAME, APP_VERSION
from calendar_app.app_paths import APP_ICON_PATH
from calendar_app.domain.i18n import set_translator as set_domain_translator
from calendar_app.infrastructure.i18n import i18n, t
from calendar_app.infrastructure.runtime.crash_bootstrap import (
    is_database_corruption as _is_database_corruption,
)
from calendar_app.infrastructure.runtime.crash_bootstrap import (
    show_database_restore_failure as _show_database_restore_failure,
)
from calendar_app.infrastructure.runtime.crash_bootstrap import (
    show_database_startup_error as _show_database_startup_error,
)
from calendar_app.infrastructure.runtime.qt_startup_options import resolve_qt_startup_options
from calendar_app.shared.font_weight_policy import enable_semibold_as_bold
from calendar_app.shared.typography import DEFAULT_UI_FONT
from calendar_app.shared.value_parsers import as_int

set_domain_translator(t)

_STARTUP_PHASE_SPECS = (
    ("preparing_runtime", 2, False),
    ("loading_ui_modules", 4, False),
    ("loading_font", 2, False),
    ("initializing_db", 7, True),
    ("migrating_data", 4, True),
    ("loading_labels", 2, True),
    ("starting_ui", 5, False),
    ("ready", 1, False),
)
# Phases end as soon as their work does: the splash stays up until the main
# window's first paint and animates its own finish, so no phase is held open.
_STARTUP_PHASE_SOFT_CAP_RATIO = 0.84


def _install_qt_message_handler() -> None:
    qt_logger = logging.getLogger("Qt")

    def _qt_message_handler(msg_type, _, msg):
        if "Point size" in msg and "<=" in msg:
            return
        if "QWidgetWindow(" in msg and "must be a top level window" in msg:
            return
        # Qt6 + Windows high-DPI: Tool windows briefly report a geometry mismatch
        # while layout sizes are being negotiated during resize/init.  These are
        # harmless and extremely noisy, so suppress them entirely.
        if "QWindowsWindow::setGeometry: Unable to set geometry" in msg:
            return
        if msg_type == QtMsgType.QtDebugMsg:
            qt_logger.debug(msg)
        elif msg_type == QtMsgType.QtWarningMsg:
            qt_logger.warning(msg)
        elif msg_type == QtMsgType.QtCriticalMsg:
            qt_logger.error(msg)
        elif msg_type == QtMsgType.QtFatalMsg:
            qt_logger.critical("Qt FATAL: %s", msg)

    qInstallMessageHandler(_qt_message_handler)


def _acquire_single_instance_lock() -> tuple[bool, QSharedMemory]:
    import time

    shared_memory = QSharedMemory("DarkCalendar_SingleInstance_Lock")
    # Try for up to 2 seconds to allow previous process to exit (for restarts)
    for _ in range(20):
        if shared_memory.create(1):
            return True, shared_memory
        time.sleep(0.1)
    return False, shared_memory


def _apply_saved_font(app: QApplication, build_ui_font) -> None:
    settings = QSettings("kimhyojin", "Dark Calendar")
    family = settings.value("font_family", DEFAULT_UI_FONT)
    if not isinstance(family, str) or not family.strip():
        family = DEFAULT_UI_FONT
        settings.setValue("font_family", family)
    raw_size = settings.value("font_size", 11)
    size = as_int(raw_size, 11, maximum=256)
    if size <= 0:
        size = 11
    if raw_size != size:
        settings.setValue("font_size", size)
    app.setFont(build_ui_font(family, size))


def _finalize_runtime(app: QApplication, window) -> None:
    """Run the complete shutdown sequence once, including non-Qt resources."""

    if getattr(app, "_runtime_shutdown_complete", False):
        return
    app._runtime_shutdown_complete = True
    from calendar_app.shared.app_lifecycle import mark_app_exiting

    mark_app_exiting(app)

    sigint_pump = getattr(app, "_sigint_pump", None)
    if sigint_pump is not None:
        with contextlib.suppress(AttributeError, RuntimeError):
            sigint_pump.stop()
            sigint_pump.deleteLater()
        app._sigint_pump = None

    shutdown_ready = True
    if window is not None:
        shutdown = getattr(window, "shutdown_background_workers", None)
        if callable(shutdown):
            try:
                stopped = shutdown()
                if stopped is False:
                    logging.getLogger(__name__).warning(
                        "Background shutdown was incomplete; retrying before database close"
                    )
                    stopped = shutdown(wait_ms=1000)
                shutdown_ready = stopped is not False
            except Exception:
                shutdown_ready = False
                logging.getLogger(__name__).exception("Final application shutdown failed")
        try:
            from calendar_app.presentation.main_window.action_handlers import (
                _save_window_layout_for_shutdown,
            )

            _save_window_layout_for_shutdown(window)
        except Exception:
            logging.getLogger(__name__).exception("Final window layout save failed")

    if shutdown_ready:
        try:
            _dispose_runtime_qobjects(app)
        except Exception:
            logging.getLogger(__name__).exception("Failed to dispose application Qt objects")
    else:
        logging.getLogger(__name__).warning(
            "Skipping Qt object disposal because background shutdown is incomplete"
        )

    try:
        from calendar_app.infrastructure.db.database_unified import db_manager

        db_manager.close_all_connections()
    except Exception:
        logging.getLogger(__name__).exception("Failed to close database connections")

    try:
        from calendar_app.presentation.main_window.action_handlers import (
            _release_single_instance_lock,
        )

        _release_single_instance_lock(app)
    except Exception:
        logging.getLogger(__name__).exception("Failed to release single-instance lock")


def _dispose_runtime_qobjects(app: QApplication) -> bool:
    """Delete stopped UI trees before Python's atexit wrapper-map traversal.

    aboutToQuit still supports DeferredDelete delivery. Do not process unrelated
    queued work, remove widget settings, or destroy a running QThread's parent.
    """
    if not isinstance(app, QCoreApplication) or QCoreApplication.closingDown():
        return False
    windows = list(QApplication.topLevelWidgets())
    threads = list(app.findChildren(QThread))
    for widget in windows:
        if not sip.isdeleted(widget):
            threads.extend(widget.findChildren(QThread))
    if any(not sip.isdeleted(thread) and thread.isRunning() for thread in threads):
        logging.getLogger(__name__).warning(
            "Skipping Qt object disposal while a child QThread is still running"
        )
        return False
    for widget in windows:
        if not sip.isdeleted(widget):
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    # Client destroyed callbacks may release shared forecast replies. Keep the
    # network service alive until those clients have finished their teardown.
    from calendar_app.infrastructure.runtime.network import NetworkManager

    NetworkManager.release()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return True


def _build_startup_phase_ranges(specs=_STARTUP_PHASE_SPECS) -> dict[str, tuple[float, float]]:
    total_weight = sum(max(0, int(weight)) for _, weight, _ in specs) or 1
    ranges: dict[str, tuple[float, float]] = {}
    consumed = 0

    for phase_name, weight, _threaded in specs:
        phase_weight = max(0, int(weight))
        start = consumed / total_weight
        consumed += phase_weight
        end = consumed / total_weight
        ranges[phase_name] = (start, end)

    return ranges


def _phase_soft_cap(start: float, end: float) -> float:
    span = max(0.0, end - start)
    if span <= 0.0:
        return end
    soft_ratio = 0.90 if end >= 1.0 else _STARTUP_PHASE_SOFT_CAP_RATIO
    soft_cap = start + (span * soft_ratio)
    soft_cap = min(end - 0.008, soft_cap)
    soft_cap = max(start + min(0.02, span), soft_cap)
    return min(end, max(start, soft_cap))


def _advance_phase_progress(progress: float, soft_cap: float) -> float:
    delta = soft_cap - progress
    if delta <= 0.0005:
        return soft_cap
    step = max(0.0025, min(0.012, delta * 0.22))
    return min(soft_cap, progress + step)


def _settle_splash_phase(app: QApplication, splash, *, text: str, end: float) -> None:
    splash.set_status(text, end)
    app.processEvents()


def _run_splash_phase(
    app: QApplication,
    splash,
    *,
    text: str,
    start: float,
    end: float,
    work=None,
    threaded: bool = True,
):
    progress = max(0.0, start)
    soft_cap = _phase_soft_cap(start, end)
    splash.set_status(text, progress)
    app.processEvents()

    if work is None:
        _settle_splash_phase(app, splash, text=text, end=end)
        return None

    if not threaded:
        result = work()
        _settle_splash_phase(app, splash, text=text, end=end)
        return result

    state = {"result": None, "exc": None, "tb": None}

    def _runner():
        try:
            state["result"] = work()
        except BaseException as exc:  # pragma: no cover - re-raised on main thread
            state["exc"] = exc
            state["tb"] = exc.__traceback__

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    while thread.is_alive():
        progress = _advance_phase_progress(progress, soft_cap)
        splash.set_status(text, progress)
        app.processEvents()
        thread.join(0.015)
        time.sleep(0.005)

    _settle_splash_phase(app, splash, text=text, end=end)
    if state["exc"] is not None:
        raise state["exc"].with_traceback(state["tb"])
    return state["result"]


RESTORE_RESULT_KEY = "backup_restore_result"
_DATABASE_SNAPSHOT_CHECK_MS = 6 * 60 * 60 * 1000


def _create_daily_database_snapshot() -> None:
    """Keep a verified daily copy; a snapshot failure never blocks the app."""
    from calendar_app.infrastructure.db import database_unified, db_backup

    try:
        db_backup.create_daily_backup(database_unified.DB_PATH)
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).warning("Daily database snapshot skipped", exc_info=True)


def _start_database_snapshot_worker() -> None:
    # Tray sessions can run for weeks, so the daily check repeats off the UI thread.
    threading.Thread(
        target=_create_daily_database_snapshot, name="database-snapshot", daemon=True
    ).start()


def _restore_database_from_snapshot(database_path) -> bool:
    from calendar_app.infrastructure.db import db_backup
    from calendar_app.infrastructure.db.database_unified import db_manager

    db_manager.close_all_connections()
    try:
        restored = db_backup.restore_latest_backup(database_path)
    except (sqlite3.Error, OSError) as error:
        logging.getLogger(__name__).exception("Database restore from snapshot failed")
        _show_database_restore_failure(error)
        return False
    if restored is None:
        _show_database_restore_failure(None)
        return False
    return True


def _apply_prepared_restore(database_path, settings) -> bool:
    """Apply a restore the user prepared; on failure the current data stays in use."""
    from calendar_app.infrastructure.db import db_backup

    try:
        applied = db_backup.apply_pending_restore(database_path)
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).exception("Prepared database restore failed")
        with contextlib.suppress(OSError):
            db_backup.discard_pending_restore(database_path)
        settings.setValue(RESTORE_RESULT_KEY, "failed")
        return False
    if applied:
        from calendar_app.infrastructure.google_sync.common import reset_google_sync_tokens

        # The tokens describe the replaced database and would hide older changes.
        reset_google_sync_tokens(settings)
        settings.setValue(RESTORE_RESULT_KEY, "restored")
    return applied


def _show_restore_result(window, settings) -> None:
    result = settings.value(RESTORE_RESULT_KEY, "")
    if not result:
        return
    settings.remove(RESTORE_RESULT_KEY)
    message = (
        t("backup.restored", "백업에서 복원했습니다.")
        if result == "restored"
        else t("backup.restore_failed", "복원하지 못했습니다. 기존 데이터를 그대로 사용합니다.")
    )
    window.show_toast(t("backup.title", "백업 및 복원"), message)


def _relaunch_application() -> None:
    # A frozen build's argv[0] is its own executable; a source run needs main.py.
    arguments = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
    started = QProcess.startDetached(sys.executable, list(arguments), os.getcwd())
    if not (started[0] if isinstance(started, tuple) else started):
        logging.getLogger(__name__).error("Relaunch after database restore failed")


def run(overlay_cls=None, build_ui_font=None) -> int:
    startup_options = resolve_qt_startup_options(sys.argv, os.environ, sys.platform)
    logging.getLogger(__name__).info(
        "Qt startup policy=%s reason=%s",
        startup_options.source,
        startup_options.reason,
    )
    # GDI cannot reach separate semibold faces; draw 600 as bold before any
    # splash, font metric or stylesheet uses it.
    enable_semibold_as_bold(startup_options.font_engine == "gdi")
    QCoreApplication.setOrganizationName("kimhyojin")
    QCoreApplication.setApplicationName(APP_NAME)

    # Font-database initialization happens at the first font query/paint. Select
    # the Windows compatibility backend before constructing QApplication, while
    # leaving explicit Qt options and saved family/size/DPI settings untouched.
    app = QApplication(list(startup_options.argv))
    i18n.apply_application_locale()
    _install_qt_message_handler()
    from calendar_app.presentation.dialogs.dialog_styles import (
        install_common_dialog_style_filter,
    )

    install_common_dialog_style_filter(app)

    if os.path.exists(APP_ICON_PATH):
        app.setWindowIcon(QIcon(APP_ICON_PATH))

    locked, shared_memory = _acquire_single_instance_lock()
    if not locked:
        QMessageBox.warning(None, APP_NAME, t("system_msg.already_running"))
        return 0

    # Keep references alive for whole process lifecycle.
    app._shared_memory = shared_memory

    # Show splash screen before heavy initialisation.
    from calendar_app.presentation.splash_screen import SplashScreen

    splash = SplashScreen()
    splash.show()
    splash.set_status(t("splash.preparing_runtime", "런타임 준비 중..."), 0.01)
    app.processEvents()
    phase_ranges = _build_startup_phase_ranges()

    runtime_box: dict[str, object | None] = {
        "overlay_cls": overlay_cls,
        "build_ui_font": build_ui_font,
    }

    def _resolve_runtime_ui():
        if runtime_box["overlay_cls"] is None or runtime_box["build_ui_font"] is None:
            from calendar_app.presentation.main_window.app_window import OverlayApp
            from calendar_app.presentation.main_window.app_window import (
                build_ui_font as default_build_ui_font,
            )

            runtime_box["overlay_cls"] = OverlayApp
            runtime_box["build_ui_font"] = default_build_ui_font
        return runtime_box["overlay_cls"], runtime_box["build_ui_font"]

    def _prepare_runtime_services():
        from calendar_app.infrastructure.runtime.network import NetworkManager

        NetworkManager.instance()

    # calendar 테이블 마이그레이션 (gcal_subscription → calendar, 최초 1회)
    startup_settings = QSettings("kimhyojin", "Dark Calendar")

    # "primary" 는 Google API 별칭 — DB에 저장하면 안 되므로 None 으로 정규화한다.

    class _StartupSettingsView:
        def __init__(self, values):
            self._values = dict(values)

        def value(self, key, default=None):
            return self._values.get(key, default)

    def _initialize_database():
        from calendar_app.app_paths import DB_PATH
        from calendar_app.infrastructure.db.database_unified import initialize_unified_database

        logging.getLogger(__name__).info(
            "Database startup: pid=%s app_version=%s sqlite=%s db=%s",
            os.getpid(),
            APP_VERSION,
            sqlite3.sqlite_version,
            DB_PATH,
        )
        _apply_prepared_restore(DB_PATH, startup_settings)
        if not initialize_unified_database(raise_on_error=True):
            raise RuntimeError("Database initialization failed")
        _create_daily_database_snapshot()
        return True

    def _migrate_calendar_data():
        from calendar_app.infrastructure.db.calendar_repo import migrate_from_gcal_subscription
        from calendar_app.infrastructure.google_sync.common import infer_initial_gcal_enabled

        raw_gcal_id = startup_settings.value("gcal_calendar_id", "primary") or "primary"
        settings_values = {
            "gcal_calendar_id": None if raw_gcal_id == "primary" else raw_gcal_id,
            "gcal_enabled": "true" if infer_initial_gcal_enabled(startup_settings) else "false",
        }
        if not migrate_from_gcal_subscription(settings=_StartupSettingsView(settings_values)):
            raise RuntimeError("Calendar migration failed")
        return True

    def _load_custom_task_labels():
        from calendar_app.domain.task_constants import load_custom_labels

        return load_custom_labels()

    window_box: dict[str, object | None] = {"window": None}
    previous_sigint_handler = None
    sigint_handler = None
    quit_handler = None
    relaunch_after_restore = False

    def _start_ui():
        app.setQuitOnLastWindowClosed(False)
        resolved_overlay_cls, _resolved_build_ui_font = _resolve_runtime_ui()
        window = resolved_overlay_cls()
        # Do NOT call window.show() here — the splash is still visible.
        # Showing the main window during the splash phase can surface the dock_manager
        # as a white top-level window before it is embedded into the parent layout.
        # window.show() is called after all phases complete (below the phase loop).
        window_box["window"] = window
        return window

    phase_plan = {
        "preparing_runtime": {
            "text": t("splash.preparing_runtime", "런타임 준비 중..."),
            "work": _prepare_runtime_services,
        },
        "loading_ui_modules": {
            "text": t("splash.loading_ui_modules", "Loading UI modules..."),
            "work": _resolve_runtime_ui,
        },
        "loading_font": {
            "text": t("splash.loading_font"),
            "work": lambda: _apply_saved_font(app, _resolve_runtime_ui()[1]),
        },
        "initializing_db": {
            "text": t("splash.initializing_db"),
            "work": _initialize_database,
        },
        "migrating_data": {
            "text": t("splash.migrating_data"),
            "work": _migrate_calendar_data,
        },
        "loading_labels": {
            "text": t("splash.loading_labels"),
            "work": _load_custom_task_labels,
        },
        "starting_ui": {
            "text": t("splash.starting_ui"),
            "work": _start_ui,
        },
        "ready": {
            "text": t("splash.ready"),
            "work": None,
        },
    }

    try:
        for phase_name, _weight, threaded in _STARTUP_PHASE_SPECS:
            phase = phase_plan[phase_name]
            start, end = phase_ranges[phase_name]
            _run_splash_phase(
                app,
                splash,
                text=phase["text"],
                start=start,
                end=end,
                work=phase.get("work"),
                threaded=threaded,
            )

        window = window_box["window"]
        if window is None:
            raise RuntimeError("UI startup phase did not produce a main window")

        # Connect splash finish to main window's first actual paint event
        # to ensure the transition is seamless when the app UI is actually ready.
        window.first_paint.connect(splash.finish)
        window_ref = weakref.ref(window)
        app_ref = weakref.ref(app)

        def _restore_widget_workspace():
            from calendar_app.presentation.widgets.widget_mode_coordinator import (
                restore_saved_widget_workspace,
            )

            def restore():
                target = window_ref()
                if target is not None and not sip.isdeleted(target):
                    restore_saved_widget_workspace(target)
                    _show_restore_result(target, startup_settings)

            QTimer.singleShot(0, restore)

        window.first_paint.connect(_restore_widget_workspace)
        window.show()

        def _handle_sigint(*_):
            from calendar_app.shared.app_lifecycle import finish_application_exit

            target, application = window_ref(), app_ref()
            if target is not None and not sip.isdeleted(target):
                target._exit_requested = True
                target.close()
            if application is not None and not sip.isdeleted(application):
                finish_application_exit(application)

        previous_sigint_handler = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, _handle_sigint)
        sigint_handler = _handle_sigint
        app._sigint_pump = QTimer(app)
        app._sigint_pump.timeout.connect(lambda: None)
        app._sigint_pump.start(200)
        app._database_snapshot_timer = QTimer(app)
        app._database_snapshot_timer.timeout.connect(_start_database_snapshot_worker)
        app._database_snapshot_timer.start(_DATABASE_SNAPSHOT_CHECK_MS)

        def finalize():
            application = app_ref()
            if application is not None and not sip.isdeleted(application):
                _finalize_runtime(application, window_ref())

        quit_handler = finalize
        app.aboutToQuit.connect(quit_handler)
        return app.exec()
    except (sqlite3.Error, OSError) as error:
        if phase_name not in ("initializing_db", "migrating_data"):
            raise
        logging.getLogger(__name__).exception(
            "Database startup aborted: code=%s",
            getattr(error, "sqlite_errorname", type(error).__name__),
        )
        with contextlib.suppress(RuntimeError):
            splash.close()
        from calendar_app.app_paths import DB_PATH
        from calendar_app.infrastructure.db import db_backup

        offer_restore = (
            _is_database_corruption(error) and db_backup.find_restorable_backup(DB_PATH) is not None
        )
        if (
            _show_database_startup_error(error, database_path=DB_PATH, offer_restore=offer_restore)
            is True
        ):
            relaunch_after_restore = _restore_database_from_snapshot(DB_PATH)
        return 1
    finally:
        # Startup failures must release the same resources as event-loop exit.
        _finalize_runtime(app, window_box["window"])
        if relaunch_after_restore or getattr(app, "_relaunch_after_exit", False) is True:
            # Only now is the single-instance lock released for the new process.
            _relaunch_application()
        if quit_handler is not None:
            with contextlib.suppress(TypeError, RuntimeError):
                app.aboutToQuit.disconnect(quit_handler)
        if sigint_handler is not None and signal.getsignal(signal.SIGINT) is sigint_handler:
            signal.signal(signal.SIGINT, previous_sigint_handler)
        with contextlib.suppress(RuntimeError):
            splash.close()
