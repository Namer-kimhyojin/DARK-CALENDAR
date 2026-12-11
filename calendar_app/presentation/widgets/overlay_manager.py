# -*- coding: utf-8 -*-
"""OverlayWidgetManager — manages multiple instances of each overlay widget type.

Each widget type can have N simultaneous instances.  Instance metadata (id, name,
enabled state, position, settings-prefix) is persisted to QSettings as a JSON list
under the key  "overlay_instances".

Instance ID format:  "<type>_<n>"   e.g.  "clock_0", "clock_1", "text_2"
Settings prefix:     "oi_<id>"       e.g.  "oi_clock_0"

Public API (called from MainWindowUiActionsMixin / menus):
    manager.add_instance(widget_type)   → id str
    manager.remove_instance(inst_id)
    manager.rename_instance(inst_id, new_name)
    manager.show_instance(inst_id)
    manager.hide_instance(inst_id)
    manager.toggle_instance(inst_id)
    manager.instances_of(widget_type)  → list of (id, name, widget)
    manager.all_instances()            → list of (id, name, widget_type, widget)
    manager.instance_records()         → list of (id, name, widget_type, enabled), builds nothing
    manager.live_instances()           → all_instances() rows of widgets already built
    manager.build_widgets_menu(parent_menu, menu_style) — rebuilds the Widgets submenu
    manager.restore_all()              — called at startup; a disabled instance is
                                         built when first shown or looked up
    manager.save_all()                 — called at shutdown (also auto-called on changes)
    manager.refresh_theme()            — called after a theme change; redraws built widgets
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import threading
from typing import TYPE_CHECKING
import weakref

from PyQt6.QtCore import QPoint, QRect, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QInputDialog, QLineEdit, QMenu, QMessageBox

from calendar_app.infrastructure.i18n import t
from calendar_app.presentation.main_window.top_menus.common import set_themed_icon
from calendar_app.presentation.widgets.overlay_base import _overlay_menu_style
from calendar_app.shared.icon_map import ICON
from calendar_app.shared.icon_map import strip_leading_emoji as _se
from calendar_app.shared.theme_snapshot import build_theme_snapshot

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget as _QWidget

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Widget type registry
# ---------------------------------------------------------------------------

_WIDGET_TYPES: dict[str, dict] = {
    "clock": {
        "label_key": "menu.widget_clock",
        "label_default": "Digital Clock",
        "class": "OverlayClockWidget",
        "icon": ICON.WIDGET_CLOCK,
        "default_offset": QPoint(-230, 40),
        "init_method": "_init_clock_instance",
    },
    "weather": {
        "label_key": "menu.widget_weather",
        "label_default": "Weather Info",
        "class": "OverlayWeatherWidget",
        "icon": ICON.WIDGET_WEATHER,
        "default_offset": QPoint(-230, 160),
        "init_method": "_init_weather_instance",
    },
    "stopwatch": {
        "label_key": "menu.widget_stopwatch",
        "label_default": "Stopwatch",
        "class": "OverlayStopwatchWidget",
        "icon": ICON.WIDGET_STOPWATCH,
        "default_offset": QPoint(-230, 240),
        "init_method": "_init_stopwatch_instance",
    },
    "date_card": {
        "label_key": "menu.widget_date_card",
        "label_default": "Date Card",
        "class": "OverlayDateCardWidget",
        "icon": ICON.WIDGET_DATECARD,
        "default_offset": QPoint(-200, 320),
        "init_method": "_init_date_card_instance",
    },
    "countdown": {
        "label_key": "menu.widget_countdown",
        "label_default": "Countdown",
        "class": "OverlayCountdownWidget",
        "icon": ICON.WIDGET_COUNTDOWN,
        "default_offset": QPoint(-230, 400),
        "init_method": "_init_countdown_instance",
    },
    "dday": {
        "label_key": "menu.widget_dday",
        "label_default": "D-Day",
        "class": "OverlayDDayWidget",
        "icon": ICON.WIDGET_DDAY,
        "default_offset": QPoint(-230, 480),
        "init_method": "_init_dday_instance",
    },
    "text": {
        "label_key": "menu.widget_text",
        "label_default": "Text Label",
        "class": "OverlayTextWidget",
        "icon": ICON.WIDGET_TEXT,
        "default_offset": QPoint(-230, 560),
        "init_method": "_init_text_instance",
    },
    "launcher_deck": {
        "label_key": "menu.widget_launcher_deck",
        "label_default": "Launcher Deck",
        "class": "OverlayLauncherDeckWidget",
        "icon": ICON.WIDGET_LAUNCHER,
        "default_offset": QPoint(-520, 120),
        "init_method": "_init_launcher_deck_instance",
    },
    "loop_deck": {
        "label_key": "menu.widget_loop_deck",
        "label_default": "루프 믹서",
        "class": "OverlayLoopDeckWidget",
        "icon": ICON.WIDGET_LAUNCHER,
        "default_offset": QPoint(-520, 120),
        "init_method": "_init_loop_deck_instance",
    },
}

_SETTINGS_KEY = "overlay_instances"
_AUDIO_COUNTERS_KEY = "overlay_audio_instance_counters"
_AUDIO_WIDGET_TYPES = frozenset({"launcher_deck", "loop_deck"})
_MAX_AUDIO_COUNTER = 2**31 - 1
# Types whose value a Text template can reference ({stopwatch:id}, {countdown:id}, {dday:id}).
_TEMPLATE_SOURCE_TYPES = frozenset({"stopwatch", "countdown", "dday"})


def widget_type_label(widget_type: str) -> str:
    info = _WIDGET_TYPES.get(widget_type, {})
    return _se(t(info.get("label_key", ""), info.get("label_default", widget_type)))


def _prompt_widget_name(parent, title: str, label: str, default_name: str):
    """Show a comfortably sized widget-name prompt and return ``(text, accepted)``."""
    dialog = QInputDialog(parent)
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setWindowTitle(_se(title))
    dialog.setLabelText(label)
    dialog.setTextValue(_se(default_name))

    metrics = dialog.fontMetrics()
    content_width = max(
        metrics.horizontalAdvance(str(value))
        for value in (dialog.windowTitle(), label, dialog.textValue())
    )
    dialog_width = max(380, min(640, content_width + 120))
    dialog.setMinimumWidth(dialog_width)

    name_edit = dialog.findChild(QLineEdit)
    if name_edit is not None:
        name_edit.setMinimumWidth(dialog_width - 56)
        name_edit.setAccessibleName(label)
        name_edit.selectAll()

    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    return dialog.textValue(), accepted


class OverlayWidgetManager:
    """Manages a collection of overlay widget instances across all types."""

    def __init__(self, owner):
        """
        owner: the main window (has .settings QSettings, .frameGeometry(), etc.)
        """
        self._owner = owner
        # id → widget instance
        self._widgets: dict[str, _QWidget] = {}
        # id → { "type": str, "name": str, "enabled": bool }
        self._meta: dict[str, dict] = {}
        # counters per type for id generation
        self._counters: dict[str, int] = {}
        # id → default-offset index of a saved disabled instance not built yet
        self._pending: dict[str, int] = {}
        self._interaction_locked = False
        self._closed = False
        self._id_lock = threading.Lock()
        self._listeners: list = []
        self._workspace_service = None
        self._counters.update(self._read_audio_counters())
        # id → (home position, position we moved it to) while its monitor is missing
        self._displaced: dict[str, tuple[QPoint, QPoint]] = {}
        self._screen_refit_timer: QTimer | None = None
        self._screen_signals: list[tuple[object, object]] = []
        self._watch_screens()

    # ------------------------------------------------------------------
    # Monitor changes (unplug, resolution, taskbar) while widgets are shown
    # ------------------------------------------------------------------

    _SCREEN_REFIT_DELAY_MS = 400

    def _watch_screens(self) -> None:
        app = QApplication.instance()
        if app is None or not hasattr(app, "screenAdded"):
            return
        timer = QTimer()
        timer.setSingleShot(True)
        timer.setInterval(self._SCREEN_REFIT_DELAY_MS)
        timer.timeout.connect(self._weak_slot(self.refit_widgets_to_screens))
        self._screen_refit_timer = timer
        self._connect_screen_signal(app.screenAdded, self._on_screen_added)
        self._connect_screen_signal(app.screenRemoved, self._schedule_screen_refit)
        for screen in app.screens():
            self._watch_screen_area(screen)

    @staticmethod
    def _weak_slot(method):
        # Qt would otherwise keep a replaced or closed manager alive through the app object.
        ref = weakref.WeakMethod(method)

        def relay(*args):
            target = ref()
            if target is not None:
                target(*args)

        return relay

    def _connect_screen_signal(self, signal, slot) -> None:
        slot = self._weak_slot(slot)
        try:
            signal.connect(slot)
        except (RuntimeError, TypeError):
            return
        self._screen_signals.append((signal, slot))

    def _watch_screen_area(self, screen) -> None:
        signal = getattr(screen, "availableGeometryChanged", None)
        if signal is not None:
            self._connect_screen_signal(signal, self._schedule_screen_refit)

    def _on_screen_added(self, screen) -> None:
        self._watch_screen_area(screen)
        self._schedule_screen_refit()

    def _schedule_screen_refit(self, *_args) -> None:
        # Windows reports a display change as several add/remove/area signals; settle first.
        if self._screen_refit_timer is not None and not self._closed:
            self._screen_refit_timer.start()

    def _stop_watching_screens(self) -> None:
        if self._screen_refit_timer is not None:
            self._screen_refit_timer.stop()
        for signal, slot in self._screen_signals:
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)
        self._screen_signals.clear()

    @staticmethod
    def _screen_areas() -> list[QRect]:
        areas = []
        for screen in QApplication.screens():
            with contextlib.suppress(RuntimeError):
                area = QRect(screen.availableGeometry())
                if not area.isEmpty():
                    areas.append(area)
        return areas

    def refit_widgets_to_screens(self) -> None:
        """Bring widgets left on a missing monitor back, and return them when it reappears.

        The saved position stays the home position until the user moves the widget,
        so reconnecting the monitor puts it back where it was.
        """
        if self._closed:
            return
        areas = self._screen_areas()
        if not areas:
            return  # All displays are off (sleep or lid); keep everything where it is.
        for iid, widget in list(self._widgets.items()):
            try:
                if not widget.isVisible() or getattr(widget, "_drag_offset", None) is not None:
                    continue
                pos = widget.pos()
                displaced = self._displaced.get(iid)
                if displaced is not None and pos != displaced[1]:
                    self._displaced.pop(iid, None)  # The user placed it on purpose.
                    displaced = None
                if displaced is not None:
                    home = QRect(displaced[0], widget.size())
                    if any(area.contains(home) for area in areas):
                        widget.move(displaced[0])
                        self._displaced.pop(iid, None)
                    continue
                center = widget.frameGeometry().center()
                if any(area.contains(center) for area in areas):
                    continue
                target = widget._clamp_restored_position(pos)
                if target != pos:
                    widget.move(target)
                    self._displaced[iid] = (QPoint(pos), QPoint(widget.pos()))
            except RuntimeError:
                self._displaced.pop(iid, None)  # Deleted while the display changed.
            except Exception:
                logger.exception("Failed to keep overlay widget %r on screen", iid)

    def _save_home_positions(self) -> None:
        for iid, (home, placed) in list(self._displaced.items()):
            widget = self._widgets.get(iid)
            if widget is None:
                continue
            with contextlib.suppress(Exception):
                if widget.pos() == placed:
                    widget._set("pos_x", home.x())
                    widget._set("pos_y", home.y())

    def workspace_service(self):
        """One owner-scoped workspace runtime, shared by every management entry."""
        if self._workspace_service is None:
            from calendar_app.presentation.widgets.widget_workspace_runtime import (
                WidgetWorkspaceService,
            )

            self._workspace_service = WidgetWorkspaceService(self)
            self._workspace_service.start()
        return self._workspace_service

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _settings(self):
        return self._owner.settings

    def _gen_id(self, widget_type: str) -> str:
        """Generate a unique id for a new instance of widget_type."""
        with self._id_lock:
            if widget_type in _AUDIO_WIDGET_TYPES:
                for kind, counter in self._read_audio_counters().items():
                    self._counters[kind] = max(self._counters.get(kind, 0), counter)
            used = {m["_id"] for m in self._meta.values()} if self._meta else set()
            n = self._counters.get(widget_type, 0)
            while f"{widget_type}_{n}" in used:
                n += 1
            if widget_type in _AUDIO_WIDGET_TYPES and n >= _MAX_AUDIO_COUNTER:
                raise ValueError("Audio widget instance ID counter is exhausted")
            self._counters[widget_type] = n + 1
            if widget_type in _AUDIO_WIDGET_TYPES:
                self._persist_audio_counters()
            return f"{widget_type}_{n}"

    def _read_audio_counters(self) -> dict[str, int]:
        raw = self._settings().value(_AUDIO_COUNTERS_KEY, "")
        if not raw:
            return {}
        try:
            if not isinstance(raw, str) or len(raw) > 1024:
                raise ValueError("invalid audio instance counters")
            values = json.loads(raw)
            if not isinstance(values, dict):
                raise ValueError("invalid audio instance counters")
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid audio widget instance counters")
            return {}
        return {
            kind: value
            for kind, value in values.items()
            if kind in _AUDIO_WIDGET_TYPES
            and type(value) is int
            and 0 <= value <= _MAX_AUDIO_COUNTER
        }

    def _persist_audio_counters(self) -> None:
        """Reserve audio identities across deletion, restart and older-instance restore."""
        stored = self._read_audio_counters()
        counters = {
            kind: max(stored.get(kind, 0), self._counters.get(kind, 0))
            for kind in _AUDIO_WIDGET_TYPES
        }
        for item in self._meta.values():
            kind = item.get("type")
            identity = item.get("_id", "")
            if kind not in _AUDIO_WIDGET_TYPES or not identity.startswith(f"{kind}_"):
                continue
            try:
                number = int(identity.rsplit("_", 1)[1])
            except ValueError:
                continue
            counters[kind] = max(counters[kind], number + 1)
        counters = {kind: min(value, _MAX_AUDIO_COUNTER) for kind, value in counters.items()}
        self._counters.update(counters)
        if counters == stored or not any(counters.values()) and not stored:
            return
        settings = self._settings()
        settings.setValue(_AUDIO_COUNTERS_KEY, json.dumps(counters, sort_keys=True))
        sync = getattr(settings, "sync", None)
        if callable(sync):
            sync()

    def _settings_prefix(self, inst_id: str) -> str:
        return f"oi_{inst_id}"

    def _create_widget(self, widget_type: str, inst_id: str):
        """Instantiate and return the widget for the given type/id."""
        info = _WIDGET_TYPES.get(widget_type)
        if info is None:
            raise ValueError(f"Unknown widget type: {widget_type!r}")

        # overlay_widgets imports a class's module on first access, so only this
        # type's module is loaded. The class is read from sys.modules because a
        # `from ... import overlay_widgets` would return the package attribute and
        # bypass a module substituted in sys.modules (tests do that).
        import calendar_app.presentation.widgets.overlay_widgets  # noqa: F401

        module = sys.modules["calendar_app.presentation.widgets.overlay_widgets"]
        cls = getattr(module, info["class"])

        # Create a lightweight settings proxy so each instance has its own prefix
        widget = cls(_SettingsProxy(self._owner, self._settings_prefix(inst_id)))
        return widget

    def _build_pending(self, inst_id: str):
        """Build a saved disabled instance the first time something needs its widget."""
        if inst_id not in self._pending or self._closed:
            return self._widgets.get(inst_id)
        index = self._pending.pop(inst_id)
        meta = self._meta[inst_id]
        try:
            widget = self._create_widget(meta["type"], inst_id)
            self._attach_widget_callbacks(widget, inst_id)
            widget.apply_initial_settings()
            widget.restore_position(self._default_offset_for_type(meta["type"], index))
            widget.set_enabled(meta["enabled"])
            if self._interaction_locked and hasattr(widget, "set_interaction_locked"):
                widget.set_interaction_locked(True)
        except Exception:
            # Same outcome as a failed restore: the entry is dropped from the saved list.
            # Listeners merge notifications on timers, so this is safe mid-iteration.
            logger.exception("Failed to restore overlay instance %r", inst_id)
            self._meta.pop(inst_id, None)
            self._save()
            self._notify_listeners()
            return None
        self._widgets[inst_id] = widget
        return widget

    def _default_offset_for_type(self, widget_type: str, index: int) -> QPoint:
        base = _WIDGET_TYPES[widget_type]["default_offset"]
        # Stack instances 80px apart vertically
        return QPoint(base.x(), base.y() + index * 80)

    def _instance_count_of(self, widget_type: str) -> int:
        return sum(1 for m in self._meta.values() if m["type"] == widget_type)

    def _notify_listeners(self):
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:
                logger.exception("Overlay manager listener failed")

    def _sync_widget_enabled(self, inst_id: str):
        widget = self._widgets.get(inst_id)
        if widget is None or inst_id not in self._meta:
            return
        self._meta[inst_id]["enabled"] = bool(widget.is_enabled())
        self._save()
        self._notify_listeners()

    def _attach_widget_callbacks(self, widget, inst_id: str) -> None:
        manager_ref = weakref.ref(self)
        widget._overlay_manager_sync = lambda iid=inst_id, ref=manager_ref: (
            (manager := ref()) and manager._sync_widget_enabled(iid)
        )
        widget._overlay_manager_remove = lambda iid=inst_id, ref=manager_ref: (
            (manager := ref()) and manager._ui_remove_with_confirm(iid, parent_widget=None)
        )
        widget._overlay_manager_duplicate = lambda iid=inst_id, ref=manager_ref: (
            (manager := ref()) and manager.duplicate_instance(iid)
        )
        widget._overlay_manager_snap = lambda pos, iid=inst_id, ref=manager_ref: (
            manager.snap_widget_position(iid, pos) if (manager := ref()) else pos
        )
        widget._overlay_manager_snap_setting = lambda ref=manager_ref: (
            manager._settings().value("overlay_snap_enabled", True, type=bool)
            if (manager := ref())
            else True
        )
        widget._overlay_manager_set_snap = lambda enabled, ref=manager_ref: (
            manager._settings().setValue("overlay_snap_enabled", bool(enabled))
            if (manager := ref())
            else None
        )
        widget._overlay_inst_id = inst_id
        widget._overlay_manager_stack_state = lambda iid=inst_id, ref=manager_ref: (
            manager._workspace_service.stacks.group_for(iid)
            if (manager := ref()) and manager._workspace_service is not None
            else None
        )
        widget._overlay_manager_graphic_collection = (
            lambda collection, motion, contrast, iid=inst_id, ref=manager_ref: (
                manager.apply_graphic_collection(
                    iid, collection, motion=motion, auto_contrast=contrast
                )
                if (manager := ref())
                else None
            )
        )

    def apply_graphic_collection(
        self, source_id: str, collection_id: str, *, motion=True, auto_contrast=True
    ) -> None:
        """A group action touches the source and visible widgets, never hidden instances."""
        for inst_id, widget in list(self._widgets.items()):
            if self._meta.get(inst_id, {}).get("type") == "loop_deck":
                continue
            if inst_id == source_id or widget.isVisible():
                widget.apply_graphic_collection(
                    collection_id, motion=motion, auto_contrast=auto_contrast
                )
        self._notify_listeners()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_instance(self, widget_type: str, name: str | None = None) -> str:
        """Create a new instance. Returns the new instance id."""
        if widget_type not in _WIDGET_TYPES:
            raise ValueError(f"Unknown widget type: {widget_type!r}")

        inst_id = self._gen_id(widget_type)
        idx = self._instance_count_of(widget_type)
        if name is None:
            type_label = widget_type_label(widget_type)
            name = f"{type_label} {idx + 1}" if idx > 0 else type_label

        widget = self._create_widget(widget_type, inst_id)
        self._attach_widget_callbacks(widget, inst_id)
        widget.apply_initial_settings()
        widget.restore_position(self._default_offset_for_type(widget_type, idx))

        self._widgets[inst_id] = widget
        self._meta[inst_id] = {"_id": inst_id, "type": widget_type, "name": name, "enabled": False}
        self._save()
        self._notify_listeners()
        return inst_id

    def duplicate_instance(self, inst_id: str) -> str | None:
        """Duplicate one widget's persisted appearance/content and offset its position."""
        source_meta = self._meta.get(inst_id)
        source_widget = self.get_widget(inst_id)
        if source_meta is None or source_widget is None:
            return None
        copy_name = t(
            "widget_manager.copy_name",
            "{name} 복사본",
            name=str(source_meta.get("name") or widget_type_label(source_meta["type"])),
        )
        new_id = self.add_instance(source_meta["type"], copy_name)
        source_prefix = f"{self._settings_prefix(inst_id)}_"
        destination_prefix = f"{self._settings_prefix(new_id)}_"
        settings = self._settings()
        for key in list(settings.allKeys()):
            key_text = str(key)
            if not key_text.startswith(source_prefix):
                continue
            suffix = key_text[len(source_prefix) :]
            if suffix in {"pos_x", "pos_y"} or (
                source_meta["type"] == "loop_deck" and suffix == "overlay_loop_deck_project_path"
            ):
                continue
            settings.setValue(f"{destination_prefix}{suffix}", settings.value(key_text))

        copy_widget = self._widgets[new_id]
        copy_widget.apply_initial_settings()
        if source_meta["type"] == "loop_deck":
            clone = getattr(copy_widget, "clone_project_from", None)
            try:
                if not callable(clone) or clone(source_widget) is False:
                    self.remove_instance(new_id)
                    return None
            except Exception:
                self.remove_instance(new_id)
                raise
        copy_widget.move(source_widget.pos() + QPoint(24, 24))
        copy_widget.save_position()
        if source_widget.is_enabled():
            self.show_instance(new_id)
        self._save()
        self._notify_listeners()
        return new_id

    def snap_widget_position(self, inst_id: str, proposed: QPoint, threshold: int = 12) -> QPoint:
        """Snap a moved widget to screen edges or neighboring widget edges."""
        if not self._settings().value("overlay_snap_enabled", True, type=bool):
            return QPoint(proposed)
        widget = self._widgets.get(inst_id)
        if widget is None:
            return QPoint(proposed)
        screen = (
            QApplication.screenAt(proposed + QPoint(widget.width() // 2, widget.height() // 2))
            or widget.screen()
            or QApplication.primaryScreen()
        )
        if screen is None:
            return QPoint(proposed)
        area = screen.availableGeometry()
        width, height = widget.width(), widget.height()
        x_candidates = [area.left(), area.right() - width + 1]
        y_candidates = [area.top(), area.bottom() - height + 1]
        for other_id, other in self._widgets.items():
            if other_id == inst_id or not other.isVisible():
                continue
            rect = other.frameGeometry()
            # A distant widget must not pull this one along an unrelated axis.
            if (
                proposed.y() <= rect.bottom() + threshold
                and proposed.y() + height >= rect.top() - threshold
            ):
                x_candidates.extend(
                    (rect.left(), rect.right() + 1, rect.left() - width, rect.right() - width + 1)
                )
            if (
                proposed.x() <= rect.right() + threshold
                and proposed.x() + width >= rect.left() - threshold
            ):
                y_candidates.extend(
                    (rect.top(), rect.bottom() + 1, rect.top() - height, rect.bottom() - height + 1)
                )

        def _nearest(value: int, candidates: list[int]) -> int:
            nearest = min(candidates, key=lambda candidate: abs(candidate - value))
            return nearest if abs(nearest - value) <= max(1, int(threshold)) else value

        return QPoint(_nearest(proposed.x(), x_candidates), _nearest(proposed.y(), y_candidates))

    def remove_instance(self, inst_id: str):
        """Hide and destroy the instance."""
        if self._meta.get(inst_id, {}).get("type") in _AUDIO_WIDGET_TYPES:
            self._persist_audio_counters()
        self._pending.pop(inst_id, None)
        self._displaced.pop(inst_id, None)
        widget = self._widgets.pop(inst_id, None)
        if widget is not None:
            widget.set_enabled(False)
            if self._meta.get(inst_id, {}).get("type") == "loop_deck":
                widget.shutdown()
            widget.deleteLater()
        self._meta.pop(inst_id, None)
        self._remove_instance_settings(inst_id)
        self._save()
        self._notify_listeners()

    def _remove_instance_settings(self, inst_id: str) -> None:
        """Remove every QSettings value owned by a deleted instance."""
        prefix = f"{self._settings_prefix(inst_id)}_"
        settings = self._settings()
        for key in list(settings.allKeys()):
            if str(key).startswith(prefix):
                settings.remove(key)

    def rename_instance(self, inst_id: str, new_name: str):
        if inst_id in self._meta:
            self._meta[inst_id]["name"] = new_name
            self._save()
            self._notify_listeners()

    def show_instance(self, inst_id: str):
        widget = self.get_widget(inst_id)
        if widget:
            widget.set_enabled(True)
        if inst_id in self._meta:
            self._meta[inst_id]["enabled"] = True
        self._save()
        self._notify_listeners()

    def hide_instance(self, inst_id: str):
        widget = self._widgets.get(inst_id)
        if widget:
            widget.set_enabled(False)
        if inst_id in self._meta:
            self._meta[inst_id]["enabled"] = False
        self._save()
        self._notify_listeners()

    def show_all(self):
        """Show every registered instance."""
        for iid in list(self._meta):
            self.show_instance(iid)

    def hide_all(self):
        """Hide every registered instance."""
        for iid in list(self._meta):
            self.hide_instance(iid)

    def remove_all(self):
        """Permanently destroy every instance (no confirmation)."""
        for iid in list(self._meta):
            self.remove_instance(iid)

    @staticmethod
    def _make_topmost_msgbox(parent_widget=None) -> QMessageBox:
        """QMessageBox that always appears above overlay widgets."""
        from PyQt6.QtCore import Qt as _Qt

        box = QMessageBox(parent_widget)
        box.setWindowFlag(_Qt.WindowType.WindowStaysOnTopHint, True)
        return box

    def _ui_remove_with_confirm(self, inst_id: str, parent_widget=None):
        """Show confirmation dialog then remove. Safe to call from widget context menu."""
        meta = self._meta.get(inst_id)
        name = meta["name"] if meta else inst_id
        box = self._make_topmost_msgbox(parent_widget)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(t("widget_manager.confirm_delete_title", "위젯 삭제"))
        box.setText(
            t("widget_manager.confirm_delete_msg", "'{name}' 위젯을 삭제할까요?", name=name)
        )
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.remove_instance(inst_id)

    def _ui_remove_all_with_confirm(self, parent_widget=None):
        """Show confirmation then destroy all instances."""
        count = len(self._meta)
        if count == 0:
            return
        box = self._make_topmost_msgbox(parent_widget)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(t("widget_manager.confirm_delete_all_title", "전체 위젯 삭제"))
        box.setText(
            t(
                "widget_manager.confirm_delete_all_msg",
                "위젯 {count}개를 모두 삭제할까요? 되돌릴 수 없습니다.",
                count=count,
            )
        )
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.remove_all()

    def toggle_instance(self, inst_id: str):
        widget = self.get_widget(inst_id)
        if widget is None:
            return
        enabled = not widget.is_enabled()
        widget.set_enabled(enabled)
        if inst_id in self._meta:
            self._meta[inst_id]["enabled"] = enabled
        self._save()
        self._notify_listeners()

    def instances_of(self, widget_type: str) -> list[tuple[str, str, object]]:
        """Return [(id, name, widget), ...] for the given type."""
        for iid in [i for i in self._pending if self._meta[i]["type"] == widget_type]:
            self._build_pending(iid)
        return [
            (iid, m["name"], self._widgets[iid])
            for iid, m in self._meta.items()
            if m["type"] == widget_type and iid in self._widgets
        ]

    def all_instances(self) -> list[tuple[str, str, str, object]]:
        """Return [(id, name, widget_type, widget), ...] in insertion order.

        Builds every disabled instance not built yet; for names, types or enabled
        state use instance_records(), for widgets already on screen live_instances().
        """
        for iid in list(self._pending):
            self._build_pending(iid)
        return self.live_instances()

    def live_instances(self) -> list[tuple[str, str, str, object]]:
        """all_instances() rows for widgets already built; builds nothing."""
        return [
            (iid, m["name"], m["type"], self._widgets[iid])
            for iid, m in self._meta.items()
            if iid in self._widgets
        ]

    def instance_records(self) -> list[tuple[str, str, str, bool]]:
        """Return [(id, name, widget_type, enabled), ...] without building any widget."""
        return [
            (iid, m["name"], m["type"], bool(m.get("enabled"))) for iid, m in self._meta.items()
        ]

    def get_widget(self, inst_id: str):
        return self._build_pending(inst_id)

    def get_widgets_of_type(self, widget_type: str) -> list:
        """Built widgets of one type (a disabled instance is built when first used)."""
        return [
            self._widgets[iid]
            for iid, m in self._meta.items()
            if m["type"] == widget_type and iid in self._widgets
        ]

    # ------------------------------------------------------------------
    # Widget registry — id → widget (for cross-widget template references)
    # ------------------------------------------------------------------

    def widget_registry(self) -> dict:
        """Return {inst_id: widget} in instance order for Text template references.

        A disabled stopwatch, countdown or D-Day keeps a value ({stopwatch:id}
        etc.), so it is built here; other disabled types are not referenced.
        """
        for iid in [i for i in self._pending if self._meta[i]["type"] in _TEMPLATE_SOURCE_TYPES]:
            self._build_pending(iid)
        return {iid: self._widgets[iid] for iid in self._meta if iid in self._widgets}

    # ------------------------------------------------------------------
    # App data provider (optional callback for {task_count} etc.)
    # ------------------------------------------------------------------

    def set_app_data_provider(self, callback):
        """Register a zero-argument callable that returns a dict with app data.

        Expected keys (all optional):
            task_count       int   — number of today's tasks
            directive_count  int   — number of active directives
            next_event       str   — next scheduled event summary
            custom_var       str   — user-defined value
        """
        self._app_data_provider = callback

    def _get_app_data(self) -> dict:
        provider = getattr(self, "_app_data_provider", None)
        if callable(provider):
            try:
                return provider() or {}
            except Exception:
                pass
        return {}

    # ------------------------------------------------------------------
    # Tiered text refresh
    # ------------------------------------------------------------------

    def refresh_all_texts(
        self,
        countdown_remaining: str = "",
        stopwatch_text: str = "",
        tier: str = "fast",
        app_data: dict | None = None,
    ):
        """Push live data into text widgets that need a refresh at the given tier.

        tier values (from fastest to slowest):
            'fast'  — refresh widgets that use {stopwatch} or {time} (100 ms)
            'med'   — refresh widgets that use {countdown} or faster  (1 s)
            'slow'  — refresh all widgets that have any template var  (60 s)
        """
        _tier_rank = {"fast": 3, "med": 2, "slow": 1}
        caller_rank = _tier_rank.get(tier, 1)

        _ad = app_data if app_data is not None else (self._get_app_data() if tier == "slow" else {})
        # Built once per refresh call, and only when a Text widget refreshes.
        registry = None

        for w in self.get_widgets_of_type("text"):
            if not (hasattr(w, "refresh_template") and w.is_enabled()):
                continue
            if hasattr(w, "refresh_tier"):
                widget_rank = _tier_rank.get(w.refresh_tier(), 0)
                # Each tier has its own timer. Refreshing slower tiers from the
                # 100 ms timer both wastes work and replaces app data with defaults.
                if widget_rank <= 0 or caller_rank != widget_rank:
                    continue
            if registry is None:
                registry = self.widget_registry()
            w.refresh_template(countdown_remaining, stopwatch_text, _ad, registry)

    def refresh_theme(self) -> None:
        """Redraw built widgets in the current app theme (colours only; geometry kept).

        A disabled widget not built yet takes the current theme when it is first built.
        """
        if self._closed:
            return
        for widget in list(self._widgets.values()):
            try:
                widget._apply_appearance()
            except Exception:
                # One broken or deleted widget must not stop the rest of a theme apply.
                logger.exception("Overlay theme refresh failed")
        if not self.get_widgets_of_type("text"):
            return
        # A Text widget's _apply_appearance resolves its template without live data;
        # push it back now, or {task_count} would read 0 until the 60 s slow timer.
        for tier in ("fast", "med", "slow"):
            try:
                self.refresh_all_texts(tier=tier)
            except Exception:
                logger.exception("Overlay theme refresh failed")

    # ------------------------------------------------------------------
    # Dynamic menu builder
    # ------------------------------------------------------------------

    def build_widgets_menu(self, parent_menu: QMenu, menu_style: str = ""):
        """Rebuild the Widgets submenu in-place."""
        if menu_style:
            parent_menu.setStyleSheet(menu_style)
        parent_menu.clear()
        locked = bool(getattr(self._owner, "is_locked", False))
        icon_color = getattr(self._owner, "_tb_icon_color", None)
        if not icon_color:
            icon_color = build_theme_snapshot(self._settings()).text_palette["text_primary"]

        # ── 위젯 관리자 (고정) ────────────────────────────────────────
        act_mgr = parent_menu.addAction(
            _se(t("widget_manager.open_manager", "위젯 관리자...")),
            lambda: self._open_manager_dialog(),
        )
        set_themed_icon(act_mgr, ICON.WIDGET_MGR, icon_color)
        act_mgr.setEnabled(not locked)

        # ── 기존 인스턴스 목록 ────────────────────────────────────────
        # 체크 가능 항목에 별도 type 아이콘을 같이 붙이면 체크 인디케이터와
        # 위젯 아이콘이 함께 보여 중복처럼 보인다. 아이콘 생략 — 체크 인디케이터로 충분.
        instances = self.instance_records()
        if instances:
            parent_menu.addSeparator()
            for iid, name, wtype, enabled in instances:
                display = _se(name) if name else _se(widget_type_label(wtype))
                act_inst = parent_menu.addAction(display)

                # Apply matching monochromatic qtawesome icon to the created widget instance
                info = _WIDGET_TYPES.get(wtype, {})
                if "icon" in info:
                    set_themed_icon(act_inst, info["icon"], icon_color)

                act_inst.setCheckable(True)
                widget = self._widgets.get(iid)
                act_inst.setChecked(widget.is_enabled() if widget is not None else enabled)
                act_inst.setEnabled(not locked)
                act_inst.triggered.connect(lambda checked, iid=iid: self.toggle_instance(iid))

        # ── 전체 제어 ─────────────────────────────────────────────────
        any_instances = bool(instances)
        parent_menu.addSeparator()
        act_show_all = parent_menu.addAction(
            _se(t("widget_manager.menu_show_all", "모두 표시")),
            self.show_all,
        )
        set_themed_icon(act_show_all, ICON.SHOW, icon_color)
        act_show_all.setEnabled(not locked and any_instances)

        act_hide_all = parent_menu.addAction(
            _se(t("widget_manager.menu_hide_all", "모두 숨김")),
            self.hide_all,
        )
        set_themed_icon(act_hide_all, ICON.HIDE, icon_color)
        act_hide_all.setEnabled(not locked and any_instances)

        act_del_all = parent_menu.addAction(
            _se(t("widget_manager.menu_delete_all", "모두 삭제...")),
            lambda: self._ui_remove_all_with_confirm(),
        )
        set_themed_icon(act_del_all, ICON.DELETE, icon_color, role="danger")
        act_del_all.setEnabled(not locked and any_instances)

        # ── 위젯 추가 ─────────────────────────────────────────────────
        parent_menu.addSeparator()
        for wtype, info in _WIDGET_TYPES.items():
            type_label = _se(widget_type_label(wtype))
            act = parent_menu.addAction(
                t("widget_manager.add_widget_menu", "{label} 추가", label=type_label),
                lambda *_, wt=wtype: self._ui_add_instance(wt),
            )
            if "icon" in info:
                set_themed_icon(act, info["icon"], icon_color)
            act.setEnabled(not locked)

    def _ui_add_instance(self, widget_type: str):
        """Ask for a name and create a new instance."""
        type_label = widget_type_label(widget_type)
        idx = self._instance_count_of(widget_type)
        default_name = f"{type_label} {idx + 1}" if idx > 0 else type_label
        name, ok = _prompt_widget_name(
            self._owner,
            t("widget_manager.add_widget_title", "Add {label}", label=type_label),
            t("widget_manager.widget_name", "Widget name:"),
            default_name,
        )
        if not ok:
            return
        inst_id = self.add_instance(widget_type, name.strip() or default_name)
        # Show immediately after adding
        self.show_instance(inst_id)

    def _ui_rename(self, inst_id: str):
        meta = self._meta.get(inst_id)
        if meta is None:
            return
        name, ok = QInputDialog.getText(
            None,
            t("widget_manager.rename_title", "Rename"),
            t("widget_manager.new_name", "New name:"),
            text=meta["name"],
        )
        if ok and name.strip():
            self.rename_instance(inst_id, name.strip())

    def _ui_remove(self, inst_id: str):
        self.remove_instance(inst_id)

    def _open_manager_dialog(self):
        """위젯 관리자 다이얼로그 열기 — owner의 open_widget_manager() 위임."""
        if hasattr(self._owner, "open_widget_manager"):
            self._owner.open_widget_manager()

    def _rebuild_widgets_menu(self):
        """Re-populate the widgets submenu if accessible from owner.

        The add, rename and remove slots above do not call this: the owner's
        widgets_menu rebuilds itself from current state on every aboutToShow
        (top_menus/widgets_menu.py), so an eager rebuild of the hidden menu was
        duplicate work.
        """
        widgets_menu = getattr(self._owner, "widgets_menu", None)
        if widgets_menu is not None:
            style = (
                getattr(self._owner, "_last_menu_style", "")
                or widgets_menu.styleSheet()
                or _default_menu_style()
            )
            self.build_widgets_menu(widgets_menu, style)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _save(self):
        """Persist instance list to QSettings."""
        data = []
        for iid, m in self._meta.items():
            widget = self._widgets.get(iid)
            data.append(
                {
                    "id": iid,
                    "type": m["type"],
                    "name": m["name"],
                    "enabled": widget.is_enabled() if widget else m.get("enabled", False),
                }
            )
        self._settings().setValue(_SETTINGS_KEY, json.dumps(data))

    def restore_all(self):
        """Restore all instances from QSettings at startup."""
        raw = self._settings().value(_SETTINGS_KEY, None)
        # _had_saved_instances=True 이면 key가 존재 → 사용자가 의도적으로 비운 것
        self._had_saved_instances = raw is not None
        if raw is None:
            if self._settings().value("widget_studio_state", ""):
                self.workspace_service()
            return  # 진짜 첫 실행 — 키가 없음
        needs_repair = False
        try:
            parsed = json.loads(str(raw))
        except Exception:
            logger.warning("Invalid overlay instance settings; starting with an empty list")
            parsed = []
            needs_repair = True
        if not isinstance(parsed, list):
            logger.warning("Overlay instance settings must be a list; ignoring %s", type(parsed))
            parsed = []
            needs_repair = True
        items = [item for item in parsed if isinstance(item, dict)]
        if len(items) != len(parsed):
            needs_repair = True

        # Determine highest counter per type from saved ids
        valid_items: list[dict] = []
        for item in items:
            iid = item.get("id", "")
            wtype = item.get("type", "")
            if not isinstance(iid, str) or not isinstance(wtype, str) or wtype not in _WIDGET_TYPES:
                needs_repair = True
                continue
            parts = iid.rsplit("_", 1)
            if len(parts) != 2 or parts[0] != wtype:
                needs_repair = True
                continue
            try:
                number = int(parts[1])
            except ValueError:
                needs_repair = True
                continue
            if number < 0:
                needs_repair = True
                continue
            self._counters[wtype] = max(self._counters.get(wtype, 0), number + 1)
            valid_items.append(item)

        restored_ids: set[str] = set()
        for item in valid_items:
            iid = item.get("id", "")
            wtype = item.get("type", "")
            name = str(item.get("name", iid) or iid)
            enabled = item.get("enabled", False) is True

            if not isinstance(iid, str) or not iid or iid in restored_ids or iid in self._meta:
                logger.warning("Invalid or duplicate overlay instance id %r, skipping", iid)
                needs_repair = True
                continue
            if wtype not in _WIDGET_TYPES:
                logger.warning("Unknown overlay widget type %r in saved data, skipping", wtype)
                needs_repair = True
                continue

            if not enabled:
                # Built when first shown or looked up (get_widget/all_instances): a
                # hidden loop mixer alone cost 0.15-0.22 s of every start.
                self._pending[iid] = self._instance_count_of(wtype)
                self._meta[iid] = {"_id": iid, "type": wtype, "name": name, "enabled": False}
                restored_ids.add(iid)
                continue
            try:
                widget = self._create_widget(wtype, iid)
                self._attach_widget_callbacks(widget, iid)
                idx = self._instance_count_of(wtype)
                widget.apply_initial_settings()
                widget.restore_position(self._default_offset_for_type(wtype, idx))
                widget.set_enabled(enabled)

                self._widgets[iid] = widget
                self._meta[iid] = {"_id": iid, "type": wtype, "name": name, "enabled": enabled}
                restored_ids.add(iid)
            except Exception:
                logger.exception("Failed to restore overlay instance %r", iid)
                needs_repair = True
        if needs_repair:
            self._save()
        # An older restored deck may be deleted before the first new allocation.
        self._persist_audio_counters()
        self._notify_listeners()
        if self._settings().value("widget_studio_state", ""):
            self.workspace_service()

    def save_all(self):
        """Persist live widget positions and metadata, then flush at shutdown."""
        for widget in self._widgets.values():
            with contextlib.suppress(Exception):
                widget.save_position()
        self._save_home_positions()
        self._save()
        with contextlib.suppress(Exception):
            self._settings().sync()

    def shutdown(self):
        """Persist widgets, then stop their timers/network work without disabling them."""

        self._closed = True
        self._stop_watching_screens()
        if self._workspace_service is not None:
            self._workspace_service.shutdown()
        self.save_all()
        for iid, widget in self._widgets.items():
            with contextlib.suppress(Exception):
                widget._set_runtime_active(False)
            if self._meta.get(iid, {}).get("type") == "loop_deck":
                with contextlib.suppress(Exception):
                    widget.shutdown()
            with contextlib.suppress(RuntimeError):
                widget.hide()

    def set_all_interaction_locked(self, locked: bool):
        """고정 모드 시 모든 위젯의 드래그/리사이즈를 잠금/해제."""
        self._interaction_locked = bool(locked)
        for widget in self._widgets.values():
            if hasattr(widget, "set_interaction_locked"):
                widget.set_interaction_locked(locked)

    def add_listener(self, callback):
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback):
        with contextlib.suppress(ValueError):
            self._listeners.remove(callback)


# ---------------------------------------------------------------------------
# _SettingsProxy — gives each widget instance its own prefix namespace
# ---------------------------------------------------------------------------


class _SettingsProxy:
    """Wraps the real QSettings but prepends `prefix_` to all keys.

    This makes each widget instance store its data under e.g. "oi_clock_1_font_size"
    while the widget only sees "font_size".

    The proxy also exposes `.settings` so that owner.settings still works when
    accessed from within widget code that does `self.owner.settings`.
    """

    def __init__(self, real_owner, prefix: str):
        self._real = real_owner
        self._prefix = prefix

    # --- QSettings forwarding ---

    @property
    def settings(self):
        return self  # widgets do owner.settings.value(…) — return self

    def value(self, key, default=None, type=None):  # noqa: A002
        full = f"{self._prefix}_{key}"
        if type is not None:
            return self._real.settings.value(full, default, type=type)
        return self._real.settings.value(full, default)

    def setValue(self, key, value):
        self._real.settings.setValue(f"{self._prefix}_{key}", value)

    def remove(self, key):
        self._real.settings.remove(f"{self._prefix}_{key}")

    # --- Proxy all other owner attributes transparently ---

    def __getattr__(self, name):
        return getattr(self._real, name)

    def frameGeometry(self):
        return self._real.frameGeometry()


def _default_menu_style() -> str:
    return _overlay_menu_style()
