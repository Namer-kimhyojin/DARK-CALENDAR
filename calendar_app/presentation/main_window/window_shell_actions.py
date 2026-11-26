# -*- coding: utf-8 -*-
"""Main-window shell/UI utility action mixin."""

import os

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from calendar_app.infrastructure.i18n import t
from calendar_app.infrastructure.runtime import system_manager
from calendar_app.presentation.main_window.top_bar_shelf import TopBarShelf
from calendar_app.shared.icon_map import ICON
from calendar_app.shared.icon_map import icon as _ic


class WindowShellActionsMixin:
    # ------------------------------------------------------------------ #
    # 레이아웃 유틸
    # ------------------------------------------------------------------ #
    def clear_layout(self, layout):
        """레이아웃 내부 위젯 안전 삭제"""
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            if not item:
                break
            w = item.widget()
            if w:
                w.deleteLater()
            elif item.layout():
                self.clear_layout(item.layout())

    @staticmethod
    def reset_frame(frame):
        """QFrame/QWidget의 레이아웃과 모든 자식 위젯을 완전히 제거한다.

        기존 패턴인 clear_layout() + QWidget().setLayout() 은 레이아웃을
        frame에서 실제로 분리하지 못한다 (Qt는 이미 부모가 있는 레이아웃을
        다른 QWidget으로 이동시키지 않는다).  이 메서드는 sip.delete()로
        레이아웃 C++ 객체를 즉시 파괴해 frame을 깨끗한 상태로 만든다.
        """
        import PyQt6.sip as sip

        layout = frame.layout()
        if layout is not None:
            # 자식 위젯 제거
            while layout.count():
                item = layout.takeAt(0)
                if item:
                    w = item.widget()
                    if w:
                        w.deleteLater()
            # 레이아웃 자체를 즉시 파괴 → frame.layout()이 None이 됨
            sip.delete(layout)

    def toggle_magnet_mode(self, _checked=None, show_toast=True):
        """패널 자동 도킹(자석) 모드를 토글한다.

        ON  → AllDockWidgetAreas  : 드래그 시 가장자리에 자동 흡착
        OFF → NoDockWidgetArea    : 드래그 중 자동 도킹 없음, 자유 이동
        """
        if hasattr(self, "magnet_btn"):
            is_checked = self.magnet_btn.isChecked()
        else:
            is_checked = bool(self.settings.value("magnet_enabled", True, type=bool))

        if hasattr(self, "settings"):
            self.settings.setValue("magnet_enabled", is_checked)

        if hasattr(self, "magnet_btn"):
            self.magnet_btn.setText("")  # Icon-only per user request
            _ic_color = getattr(self, "_tb_icon_color", "#aab0ba")
            if is_checked:
                self.magnet_btn.setIcon(_ic(ICON.MAGNET, color=_ic_color))
                self.magnet_btn.setToolTip(t("topbar.magnet_on_hint"))
            else:
                self.magnet_btn.setIcon(_ic(ICON.MAGNET_OFF, color=_ic_color))
                self.magnet_btn.setToolTip(t("topbar.magnet_off_hint"))

        from PyQt6.QtCore import Qt

        # ON: 모든 영역에 자동 도킹 허용 / OFF: 자동 도킹 비활성화 (자유 이동)
        areas = (
            Qt.DockWidgetArea.AllDockWidgetAreas
            if is_checked
            else Qt.DockWidgetArea.NoDockWidgetArea
        )

        for dock_name in ["left_dock", "center_dock", "routine_dock", "directive_dock"]:
            if hasattr(self, dock_name):
                dock = getattr(self, dock_name)
                dock.setAllowedAreas(areas)
                dock.setFeatures(
                    dock.features()
                    | dock.DockWidgetFeature.DockWidgetMovable
                    | dock.DockWidgetFeature.DockWidgetFloatable
                )

        if show_toast:
            title = t("magnet.toast_title")
            msg = t("magnet.toast_msg_on") if is_checked else t("magnet.toast_msg_off")
            self.show_toast(title, msg)

    def toggle_lock_mode(self, *, show_intro=True):
        """바탕화면 고정을 켜거나 끈다 (배치 고정 / 완전 고정)."""
        from PyQt6.QtCore import Qt

        from calendar_app.presentation.main_window import desktop_lock
        from calendar_app.presentation.main_window.lock_click_through import (
            click_through_enabled,
            sync_lock_click_through,
        )

        settings = getattr(self, "settings", None)
        is_checked = self.lock_btn.isChecked()
        kind = desktop_lock.lock_kind(settings)
        full = is_checked and kind == desktop_lock.KIND_FULL
        was_locked = bool(getattr(self, "is_locked", False))
        self.is_locked = is_checked

        if settings is not None:
            self.settings.setValue("is_locked", is_checked)
            self.settings.setValue("lock_enabled", is_checked)

        _ic_color = getattr(self, "_tb_icon_color", "#aab0ba")
        _ic_active = getattr(self, "_tb_icon_active_color", "#4a9eff")
        overlay_btn = getattr(self, "_lock_overlay_toggle_btn", None)
        if is_checked:
            self.lock_btn.setText("")
            self.lock_btn.setIcon(_ic(ICON.LOCK, color=_ic_active))
            self.lock_btn.setToolTip(t("lock.on_hint", "바탕화면 고정 중 · 클릭하면 해제"))
            # Full lock blocks input with the overlay; layout lock keeps the
            # calendar usable and only freezes positions and sizes.
            self.lock_overlay.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, not full
            )
            overlay_btn = self._ensure_lock_overlay_toggle_button()
            overlay_btn.blockSignals(True)
            overlay_btn.setChecked(True)
            overlay_btn.setStyleSheet("")
            overlay_btn.setText(desktop_lock.badge_text(kind))
            overlay_btn.setToolTip(
                desktop_lock.badge_tooltip(kind, full and click_through_enabled(settings))
            )
            overlay_btn.setAccessibleName(overlay_btn.text())
            overlay_btn.setAccessibleDescription(overlay_btn.toolTip())
            overlay_btn.blockSignals(False)
            self._update_lock_overlay_geometry()
            self.lock_overlay.setVisible(full)
            if full:
                self.lock_overlay.raise_()
            overlay_btn.show()
            overlay_btn.raise_()
            self._raise_lock_mode_controls()
        else:
            self.lock_btn.setText("")
            self.lock_btn.setIcon(_ic(ICON.UNLOCK, color=_ic_color))
            self.lock_btn.setToolTip(t("lock.off_hint", "바탕화면 고정 (Ctrl+Shift+L)"))
            self.lock_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.lock_overlay.hide()
            if overlay_btn is not None:
                overlay_btn.blockSignals(True)
                overlay_btn.setChecked(False)
                overlay_btn.blockSignals(False)
                overlay_btn.hide()

        # Top-bar controls are disabled only while input is blocked anyway.
        self._apply_lock_mode_ui(full)
        self._apply_lock_mode_to_docks(is_checked, block_content=full)
        size_grip = getattr(self, "size_grip", None)
        if size_grip is not None:
            size_grip.setEnabled(not is_checked)
        self._update_lock_overlay_geometry()

        self._sync_top_bar_visibility()

        # 오버레이 위젯 드래그/리사이즈 잠금
        if hasattr(self, "overlay_manager"):
            self.overlay_manager.set_all_interaction_locked(is_checked)

        # Full lock: clicks pass through to the desktop (unless turned off in the tray).
        sync_lock_click_through(self)

        if is_checked and not was_locked and show_intro:
            desktop_lock.show_intro_once(self, kind, full and click_through_enabled(settings))

        self.schedule_panel_refresh(center=True)

    def set_lock_kind(self, kind):
        """Tray / lock-button menu: choose layout lock or full lock."""
        from calendar_app.presentation.main_window import desktop_lock

        kind = (
            desktop_lock.KIND_LAYOUT
            if kind == desktop_lock.KIND_LAYOUT
            else (desktop_lock.KIND_FULL)
        )
        if hasattr(self, "settings"):
            self.settings.setValue(desktop_lock.LOCK_KIND_KEY, kind)
        if getattr(self, "is_locked", False):
            # Switch the running lock in place; the intro is per type.
            self.is_locked = False
            self.toggle_lock_mode()
        self._sync_lock_kind_actions()

    def _sync_lock_kind_actions(self):
        from calendar_app.presentation.main_window import desktop_lock

        kind = desktop_lock.lock_kind(getattr(self, "settings", None))
        for action, value in getattr(self, "_lock_kind_actions", []):
            try:
                action.setChecked(value == kind)
            except RuntimeError:
                continue

    def show_lock_menu(self, global_pos=None):
        """Right-click menu of the lock button: lock type and full-lock options."""
        from PyQt6.QtGui import QAction, QActionGroup, QCursor
        from PyQt6.QtWidgets import QMenu

        from calendar_app.presentation.main_window import desktop_lock
        from calendar_app.presentation.main_window.lock_click_through import (
            behind_icons_enabled,
            click_through_enabled,
        )

        settings = getattr(self, "settings", None)
        menu = QMenu(self)
        menu.setObjectName("lock_kind_menu")
        if hasattr(self, "apply_menu_opacity"):
            self.apply_menu_opacity(menu)
        header = menu.addAction(t("lock.kind_menu", "고정 방식"))
        header.setEnabled(False)
        group = QActionGroup(menu)
        group.setExclusive(True)
        kind = desktop_lock.lock_kind(settings)
        for value, label in (
            (desktop_lock.KIND_LAYOUT, t("lock.kind_layout", "배치만 고정 (일정은 그대로 사용)")),
            (desktop_lock.KIND_FULL, t("lock.kind_full", "완전 고정 (바탕화면처럼 보기만)")),
        ):
            action = QAction(label, menu)
            action.setCheckable(True)
            action.setChecked(value == kind)
            action.triggered.connect(lambda _c=False, v=value: self.set_lock_kind(v))
            group.addAction(action)
            menu.addAction(action)
        menu.addSeparator()
        through = menu.addAction(t("tray.lock_click_through", "고정 중 클릭 통과 (바탕화면 사용)"))
        through.setCheckable(True)
        through.setChecked(click_through_enabled(settings))
        through.toggled.connect(self.set_lock_click_through)
        behind = menu.addAction(t("tray.lock_behind_icons", "고정 중 바탕화면 아이콘 뒤로 보내기"))
        behind.setCheckable(True)
        behind.setChecked(behind_icons_enabled(settings))
        behind.toggled.connect(self.set_lock_behind_icons)
        for option in (through, behind):
            # These only apply to full lock.
            option.setEnabled(kind == desktop_lock.KIND_FULL)
        self._last_lock_menu = menu
        if global_pos is not None:
            menu.popup(global_pos)
        else:
            menu.popup(QCursor.pos())
        return menu

    def set_lock_click_through(self, enabled):
        """Tray option: let clicks reach the desktop while the calendar is locked."""
        from calendar_app.presentation.main_window.lock_click_through import (
            LOCK_CLICK_THROUGH_KEY,
            sync_lock_click_through,
        )

        if hasattr(self, "settings"):
            self.settings.setValue(LOCK_CLICK_THROUGH_KEY, bool(enabled))
        sync_lock_click_through(self)

    def set_lock_behind_icons(self, enabled):
        """Tray option: while locked, draw the calendar under the desktop icons."""
        from calendar_app.presentation.main_window.lock_click_through import (
            LOCK_BEHIND_ICONS_KEY,
            sync_lock_click_through,
        )

        if hasattr(self, "settings"):
            self.settings.setValue(LOCK_BEHIND_ICONS_KEY, bool(enabled))
        sync_lock_click_through(self)

    def _apply_lock_mode_ui(self, locked: bool):
        """고정 모드 활성 여부에 따라 lock_btn을 제외한 상단바 버튼들을 비활성화/활성화한다."""
        from PyQt6.QtWidgets import QGraphicsOpacityEffect

        _LOCKABLE = [
            "add_menu_btn",
            "view_menu_btn",
            "display_menu_btn",
            "widgets_menu_btn",
            "sys_menu_btn",
            "sync_action_btn",
            "magnet_btn",
            "slider",
            "search_edit",
            "widget_mode_btn",
        ]
        from PyQt6.QtWidgets import QToolButton

        def _dim(widget, dimmed):
            # Locked controls fade to 35 %. The effect is removed again on unlock:
            # a lingering QGraphicsOpacityEffect keeps rendering the widget through
            # an offscreen pixmap, which changes how its translucent background
            # blends with the window.
            effect = widget.graphicsEffect()
            if dimmed:
                if not isinstance(effect, QGraphicsOpacityEffect):
                    effect = QGraphicsOpacityEffect(widget)
                    widget.setGraphicsEffect(effect)
                effect.setOpacity(0.35)
            elif isinstance(effect, QGraphicsOpacityEffect):
                widget.setGraphicsEffect(None)

        for attr in _LOCKABLE:
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            widget.setEnabled(not locked)
            _dim(widget, locked)
        # The quick navigation rail stays as it looks: the lock overlay already
        # covers it (and click-through sends clicks to the desktop), so disabling
        # or fading it only greyed its icons out. Clear any fade an older build
        # or an earlier lock left on it.
        rail = getattr(self, "navigation_rail", None)
        if rail is not None:
            rail.setEnabled(True)
            _dim(rail, False)
            for button in rail.findChildren(QToolButton):
                _dim(button, False)
        lock_btn = getattr(self, "lock_btn", None)
        if lock_btn is not None:
            lock_btn.setEnabled(True)
            _dim(lock_btn, False)

    def _raise_lock_mode_controls(self):
        for attr in ("_top_bar_menu_wrapper", "top_bar_frame"):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.raise_()
        lock_btn = getattr(self, "lock_btn", None)
        if lock_btn is not None:
            lock_btn.raise_()
        overlay_btn = getattr(self, "_lock_overlay_toggle_btn", None)
        if overlay_btn is not None and overlay_btn.isVisible():
            overlay_btn.raise_()

    def _ensure_lock_overlay_toggle_button(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QPushButton

        if getattr(self, "lock_overlay", None) is None:
            return None

        # The status badge lives on the window, not on the input-blocking overlay:
        # layout lock keeps the overlay hidden but still shows the badge.
        btn = getattr(self, "_lock_overlay_toggle_btn", None)
        if btn is None or btn.parent() is not self:
            if btn is not None:
                btn.deleteLater()
            btn = QPushButton(t("lock.badge_full", "바탕화면 고정 중"), self)
            btn.setObjectName("ghost_btn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setCheckable(True)
            icon_color = getattr(self, "_tb_icon_active_color", None)
            btn.setIcon(_ic(ICON.LOCK, color=icon_color))
            btn.clicked.connect(
                lambda checked=False, _self=self: _self._on_lock_overlay_toggle_clicked(checked)
            )
            btn.hide()
            self._lock_overlay_toggle_btn = btn
        return btn

    def _on_lock_overlay_toggle_clicked(self, checked: bool):
        if hasattr(self, "lock_btn"):
            self.lock_btn.setChecked(bool(checked))
        self.toggle_lock_mode()

    def _iter_lock_mode_docks(self):
        docks = []
        seen = set()
        for dock_name in ("left_dock", "center_dock", "routine_dock", "directive_dock"):
            dock = getattr(self, dock_name, None)
            if dock is None:
                continue
            dock_id = id(dock)
            if dock_id in seen:
                continue
            seen.add(dock_id)
            docks.append(dock)
        return docks

    def _ensure_dock_lock_blocker(self, dock):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QWidget

        blocker = getattr(dock, "_lock_mode_blocker", None)
        if blocker is None:
            blocker = QWidget(dock)
            blocker.setObjectName("lockModeDockBlocker")
            blocker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            blocker.setStyleSheet("background: transparent;")
            blocker.hide()
            dock._lock_mode_blocker = blocker
        return blocker

    def _apply_lock_mode_to_docks(self, locked: bool, *, block_content: bool | None = None):
        """Freeze panel docking; block panel content only in full lock."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QDockWidget

        if not hasattr(self, "_lock_mode_saved_dock_features"):
            self._lock_mode_saved_dock_features = {}
        if not hasattr(self, "_lock_mode_saved_dock_areas"):
            self._lock_mode_saved_dock_areas = {}

        for dock in self._iter_lock_mode_docks():
            dock_key = dock.objectName() or str(id(dock))
            blocker = self._ensure_dock_lock_blocker(dock)

            if locked:
                if dock_key not in self._lock_mode_saved_dock_features:
                    self._lock_mode_saved_dock_features[dock_key] = dock.features()
                if dock_key not in self._lock_mode_saved_dock_areas:
                    self._lock_mode_saved_dock_areas[dock_key] = dock.allowedAreas()
                dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
                dock.setAllowedAreas(Qt.DockWidgetArea.NoDockWidgetArea)
                if block_content is False:
                    # Layout lock: panels stay usable, only docking is frozen.
                    blocker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    blocker.hide()
                    continue
                blocker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
                blocker.setGeometry(dock.rect())
                blocker.show()
                blocker.raise_()
            else:
                dock.setFeatures(
                    self._lock_mode_saved_dock_features.get(
                        dock_key,
                        dock.features(),
                    )
                )
                dock.setAllowedAreas(
                    self._lock_mode_saved_dock_areas.get(
                        dock_key,
                        dock.allowedAreas(),
                    )
                )
                blocker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                blocker.hide()

    def _update_lock_overlay_geometry(self):
        if hasattr(self, "lock_overlay"):
            self.lock_overlay.setGeometry(0, 0, self.width(), self.height())
            self.lock_overlay.setStyleSheet("background: transparent;")
            overlay_btn = getattr(self, "_lock_overlay_toggle_btn", None)
            if overlay_btn is not None:
                btn_w = max(96, overlay_btn.sizeHint().width() + 18)
                btn_h = max(30, overlay_btn.sizeHint().height())
                overlay_btn.setGeometry(
                    self.width() - btn_w - 18, self.height() - btn_h - 18, btn_w, btn_h
                )
                overlay_btn.raise_()
            if getattr(self, "is_locked", False):
                self._raise_lock_mode_controls()

        for dock in self._iter_lock_mode_docks():
            blocker = getattr(dock, "_lock_mode_blocker", None)
            if blocker is not None:
                blocker.setGeometry(dock.rect())

    # ------------------------------------------------------------------ #
    # 토스트 / 트레이
    # ------------------------------------------------------------------ #
    def show_toast(self, title, message, *, system=False):
        if not system:
            try:
                from calendar_app.presentation.widgets.feedback_toast import show_feedback_toast

                if show_feedback_toast(self, title, message) is not None:
                    return
            except Exception:
                # Keep notification delivery available if a transient card cannot
                # be created, including calls outside the GUI-thread boundary.
                pass
        self.show_system_toast(title, message)

    def show_system_toast(self, title, message):
        """Retain the native route for explicitly requested system notifications."""
        try:
            from winotify import Notification

            from calendar_app.app_metadata import APP_NAME
            from calendar_app.app_paths import APP_ICON_TOAST_PATH

            toast = Notification(
                app_id=APP_NAME,
                title=title,
                msg=message,
                icon=APP_ICON_TOAST_PATH if os.path.exists(APP_ICON_TOAST_PATH) else "",
            )
            toast.show()
        except Exception:
            # winotify 실패 시 트레이 아이콘으로 대체
            if hasattr(self, "tray_icon") and getattr(self.tray_icon, "isVisible", lambda: False)():
                self.tray_icon.showMessage(
                    title, message, QSystemTrayIcon.MessageIcon.Information, 5000
                )

    # ------------------------------------------------------------------ #
    # 함수 / 시스템 이벤트
    # ------------------------------------------------------------------ #
    def toggle_overlay(self):
        if self.is_widget_mode_active():
            self._ensure_widget_mode_coordinator().return_to_main()
            return
        if (
            not self.isVisible()
            and str(self.settings.value("widget_mode_resume", "false")).lower() == "true"
        ):
            self._ensure_widget_mode_coordinator().enter()
            return
        from calendar_app.infrastructure.runtime.infra_manager import toggle_overlay

        toggle_overlay(self)

    def toggle_fullscreen(self):
        from calendar_app.infrastructure.runtime.infra_manager import toggle_fullscreen

        toggle_fullscreen(self)

    def toggle_top_bar(self):
        """Ctrl+Shift+B: switch between a pinned and an auto-hidden top bar."""
        shelf = getattr(self, "_top_bar_menu_wrapper", None)
        if isinstance(shelf, TopBarShelf):
            shelf.toggle()
            self._sync_top_bar_visibility()
        else:
            self.set_top_bar_visible(not self.top_bar_frame.isVisible())

    def set_top_bar_visible(self, visible):
        """Compatibility: showing pins the bar, hiding turns on auto-hide."""
        shelf = getattr(self, "_top_bar_menu_wrapper", None)
        if isinstance(shelf, TopBarShelf):
            shelf.set_user_visible(visible)
            self._sync_top_bar_visibility()
        else:
            self.top_bar_frame.setVisible(visible)

    def toggle_navigation_rail(self):
        rail = getattr(self, "navigation_rail", None)
        if rail is not None and rail.isEnabled():
            rail.toggleViewAction().trigger()

    def set_top_bar_auto_hide(self, enabled):
        shelf = getattr(self, "_top_bar_menu_wrapper", None)
        if isinstance(shelf, TopBarShelf):
            shelf.set_auto_hide(enabled)
            self._sync_top_bar_visibility()

    def toggle_top_bar_auto_hide(self):
        shelf = getattr(self, "_top_bar_menu_wrapper", None)
        if isinstance(shelf, TopBarShelf):
            self.set_top_bar_auto_hide(not shelf.auto_hide)

    _PANEL_DOCKS = ("left_dock", "center_dock", "routine_dock", "directive_dock")

    def _on_any_dock_float_changed(self):
        self._sync_top_bar_visibility()
        self._sync_detached_panels_ui()

    def attach_all_floating_panels(self, _checked=False):
        """Put every detached panel back in the main window (works with the magnet off)."""
        from calendar_app.presentation.main_window.dock_sections.floating_dock_behavior import (
            attach_dock,
        )

        attached = False
        for attr in self._PANEL_DOCKS:
            attached = attach_dock(getattr(self, attr, None)) or attached
        if attached:
            self.raise_()
            self.activateWindow()
        self._sync_detached_panels_ui()
        return attached

    def _sync_detached_panels_ui(self):
        """Enable "attach all" while a panel floats; explain an emptied main window."""
        docks = [d for attr in self._PANEL_DOCKS if (d := getattr(self, attr, None)) is not None]
        any_floating = any(d.isFloating() for d in docks)
        action = getattr(self, "act_attach_all_panels", None)
        if action is not None:
            action.setEnabled(any_floating)
        shown = [d for d in docks if not d.isHidden()]
        all_detached = bool(shown) and all(d.isFloating() for d in shown)
        central = self.centralWidget() if hasattr(self, "centralWidget") else None
        if central is None or central.objectName() != "CentralWidget":
            return
        if all_detached:
            self._ensure_detached_hint(central)
            central.setMinimumSize(0, 0)
            central.setMaximumSize(16777215, 16777215)
            central.show()
        elif central.isVisible() or central.maximumWidth() != 0:
            central.hide()
            central.setFixedSize(0, 0)

    def _ensure_detached_hint(self, central):
        """With every panel detached the window body was an empty frame; say why and offer a way back."""
        if getattr(self, "_detached_hint", None) is not None:
            return
        from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout

        from calendar_app.shared.color_utils import contrasting_text_color
        from calendar_app.shared.ui_tokens import get_modal_ui_tokens

        tokens = get_modal_ui_tokens(settings=getattr(self, "settings", None))
        accent = tokens.get("accent", "#ffb86c")
        outer = central.layout() or QVBoxLayout(central)
        outer.setContentsMargins(24, 24, 24, 24)
        hint = QFrame(central)
        hint.setObjectName("detachedPanelsHint")
        hint.setStyleSheet(
            f"QFrame#detachedPanelsHint {{ background: {tokens.get('bg_main', '#1c140d')};"
            f" border: 1px solid {tokens.get('border', '#3a2f26')}; border-radius: 10px; }}"
            f"QLabel#detachedPanelsText {{ color: {tokens.get('text_primary', '#eeeeee')};"
            " background: transparent; border: none; font-size: 15px; }"
            f"QPushButton#detachedPanelsAttach {{ background: {accent};"
            f" color: {contrasting_text_color(accent)}; border: none; border-radius: 8px;"
            " padding: 10px 20px; font-size: 14px; font-weight: 600; }"
        )
        hint.setMinimumWidth(360)
        layout = QVBoxLayout(hint)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        text = QLabel(t("panel.all_detached", "모든 패널을 메인 창에서 떼어 놓았습니다."), hint)
        text.setObjectName("detachedPanelsText")
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(text)
        button = QPushButton(t("menu.attach_all_panels", "분리한 패널 모두 붙이기"), hint)
        button.setObjectName("detachedPanelsAttach")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self.attach_all_floating_panels)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)
        outer.addWidget(hint, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)
        self._detached_hint = hint

    def _sync_top_bar_visibility(self):
        """Keep the lock and both top-bar preferences in agreement."""
        from calendar_app.presentation.main_window.desktop_lock import full_lock_active

        # Layout lock keeps the top bar; only full lock (view only) hides it.
        # Detached panels no longer hide it: with the magnet off it held the only
        # magnet and lock buttons, so a floated panel left no way to turn docking back on.
        suppressed = full_lock_active(self)
        shelf = getattr(self, "_top_bar_menu_wrapper", None)
        if isinstance(shelf, TopBarShelf):
            shelf.set_suppressed(suppressed)
        else:
            frame = getattr(self, "top_bar_frame", None)
            if frame is not None:
                frame.setVisible(not suppressed)
        auto_hide = getattr(self, "act_topbar_auto_hide", None)
        if auto_hide is not None and isinstance(shelf, TopBarShelf):
            auto_hide.setChecked(shelf.auto_hide)
            auto_hide.setEnabled(not suppressed)

    def _ensure_widget_mode_coordinator(self):
        coordinator = getattr(self, "_widget_mode_coordinator", None)
        if coordinator is None:
            from calendar_app.presentation.widgets.widget_mode_coordinator import (
                WidgetModeCoordinator,
            )

            coordinator = WidgetModeCoordinator(self)
            self._widget_mode_coordinator = coordinator
            self._unified_widget_controller = coordinator.controller
            self._panel_widget_mode_controller = coordinator
        return coordinator

    def _ensure_unified_widget_controller(self):
        return self._ensure_widget_mode_coordinator().controller

    def toggle_unified_widget(self):
        self._ensure_widget_mode_coordinator().toggle()

    def toggle_widget_mode_panel(self):
        # Use unified widget instead of separate panels per new requirement
        self.toggle_unified_widget()

    def stop_widget_mode(self):
        controller = getattr(self, "_widget_mode_coordinator", None)
        if controller is None:
            return
        controller.exit_widget_mode()

    def is_widget_mode_active(self):
        controller = getattr(self, "_widget_mode_coordinator", None)
        if controller is None:
            return False
        return controller.is_widget_mode_active()

    def refresh_widget_mode_panels(self, schedule=True, work=True):
        controller = getattr(self, "_widget_mode_coordinator", None)
        if controller is None:
            return
        controller.refresh_visible_widgets(schedule=bool(schedule), work=bool(work))

    def close_widget_mode_panels(self):
        controller = getattr(self, "_widget_mode_coordinator", None)
        if controller is None:
            return
        controller.close_for_shutdown()

    def _calendar_toolbar_visible_setting(self):
        raw = (
            self.settings.value("calendar_toolbar_visible", True)
            if hasattr(self, "settings")
            else True
        )
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int | float):
            return raw != 0
        return str(raw).strip().lower() in {"1", "true", "t", "yes", "y", "on"}

    def set_calendar_toolbar_visible(self, visible: bool):
        visible = bool(visible)
        if hasattr(self, "settings"):
            self.settings.setValue("calendar_toolbar_visible", visible)

        tb = getattr(self, "calendar_toolbar_widget", None)
        if tb is not None and hasattr(tb, "set_toolbar_expanded"):
            tb.set_toolbar_expanded(visible)
            tb.updateGeometry()
            tb.repaint()
            if hasattr(self, "center_dock") and self.center_dock is not None:
                self.center_dock.updateGeometry()
                self.center_dock.repaint()
        elif hasattr(self, "schedule_panel_refresh"):
            self.schedule_panel_refresh(center=True)

        act = getattr(self, "act_calendar_toolbar", None)
        if act is not None:
            act.blockSignals(True)
            act.setChecked(visible)
            act.blockSignals(False)

    def toggle_calendar_toolbar(self):
        tb = getattr(self, "calendar_toolbar_widget", None)
        if tb is not None and hasattr(tb, "is_toolbar_expanded"):
            current = tb.is_toolbar_expanded()
        else:
            current = self._calendar_toolbar_visible_setting()
        self.set_calendar_toolbar_visible(not current)

    def keyPressEvent(self, event):
        """Esc leaves focus fullscreen first, otherwise clears the selection."""
        if event.key() == Qt.Key.Key_Escape:
            self.handle_escape_key()
            event.accept()
            return
        super().keyPressEvent(event)

    def handle_escape_key(self):
        from calendar_app.presentation.focus_mode import exit_focus_fullscreen

        if not exit_focus_fullscreen(self):
            self.clear_task_selection()

    def toggle_focus_mode(self):
        from calendar_app.presentation.focus_mode import toggle_focus_mode

        toggle_focus_mode(self)

    def toggle_focus_pause(self):
        from calendar_app.presentation.focus_mode import toggle_focus_pause

        toggle_focus_pause(self)

    def toggle_autostart(self, checked=None):
        """윈도우 시작 시 자동 실행 설정 토글."""
        enabled = system_manager.is_autostart_enabled()
        new_state = bool(checked) if isinstance(checked, bool) else not enabled
        changed = system_manager.set_autostart(new_state)
        actual_state = self._sync_autostart_action_state()
        if not changed or actual_state != new_state:
            self._show_autostart_settings_help(new_state)
            return
        status_text = t("autostart.enabled") if actual_state else t("autostart.disabled")
        msg = t("autostart.msg").format(status=status_text)
        QMessageBox.information(self, t("common.notification"), msg)

    def _sync_autostart_action_state(self):
        """Keep every auto-start action aligned with the current Windows state."""
        actual_state = system_manager.is_autostart_enabled()
        synced_actions = set()
        for attr_name in ("autostart_act", "autostart_menu_act", "autostart_tray_act"):
            action = getattr(self, attr_name, None)
            if action is None or id(action) in synced_actions:
                continue
            action.setChecked(actual_state)
            synced_actions.add(id(action))
        return actual_state

    def _show_autostart_settings_help(self, requested_enabled):
        state = system_manager.get_autostart_state()
        policy_blocked = state in {
            system_manager.AUTOSTART_DISABLED_BY_POLICY,
            system_manager.AUTOSTART_ENABLED_BY_POLICY,
        }

        if policy_blocked:
            message = t(
                "autostart.registration_blocked_by_policy",
                "조직 또는 Windows 정책에서 시작 앱 변경을 제한하고 있습니다.",
            )
        elif state == system_manager.AUTOSTART_DISABLED_BY_USER and requested_enabled:
            message = t(
                "autostart.registration_blocked_by_user",
                "이전에 Windows에서 꺼진 시작 앱은 사용자가 직접 다시 켜야 합니다.",
            )
        else:
            message = t(
                "autostart.registration_failed",
                "Windows 시작 앱 설정에서 Air Calendar를 직접 허용해 주세요.",
            )

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(t("common.notification", "알림"))
        box.setText(message)
        if policy_blocked:
            instructions = t(
                "autostart.policy_instructions",
                "이 설정은 시스템 관리자에게 문의해 주세요.",
            )
        else:
            instructions = t(
                "autostart.settings_instructions"
                if requested_enabled
                else "autostart.settings_instructions_disable",
                "Windows 설정의 앱 > 시작 프로그램에서 Air Calendar를 켜 주세요."
                if requested_enabled
                else "Windows 설정의 앱 > 시작 프로그램에서 Air Calendar를 꺼 주세요.",
            )
        box.setInformativeText(instructions)

        open_button = None
        if not policy_blocked:
            open_button = box.addButton(
                t("autostart.open_settings", "Windows 시작 앱 설정 열기"),
                QMessageBox.ButtonRole.ActionRole,
            )
            open_button.setObjectName("primary_btn")
            box.setDefaultButton(open_button)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()

        if open_button is not None and box.clickedButton() is open_button:
            self._open_windows_startup_settings(requested_enabled)

    def _open_windows_startup_settings(self, requested_enabled=True):
        opened = QDesktopServices.openUrl(QUrl("ms-settings:startupapps"))
        if opened:
            self._start_autostart_settings_polling(requested_enabled)
            return True
        QMessageBox.warning(
            self,
            t("common.notification", "알림"),
            t(
                "autostart.settings_open_failed",
                "Windows 시작 앱 설정을 열지 못했습니다. 설정 > 앱 > 시작 프로그램을 열어 주세요.",
            ),
        )
        return False

    def _start_autostart_settings_polling(self, requested_enabled):
        timer = getattr(self, "_autostart_settings_poll_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(750)
            timer.timeout.connect(self._poll_autostart_settings_state)
            self._autostart_settings_poll_timer = timer
        self._autostart_settings_poll_attempts = 0
        self._autostart_settings_poll_target = bool(requested_enabled)
        timer.start()

    def _poll_autostart_settings_state(self):
        self._autostart_settings_poll_attempts = (
            getattr(self, "_autostart_settings_poll_attempts", 0) + 1
        )
        enabled = self._sync_autostart_action_state()
        timer = getattr(self, "_autostart_settings_poll_timer", None)
        target = getattr(self, "_autostart_settings_poll_target", None)
        if timer is not None and (
            enabled is target or self._autostart_settings_poll_attempts >= 80
        ):
            timer.stop()

    # ------------------------------------------------------------------ #
    # 레이아웃 / 컬럼
    # ------------------------------------------------------------------ #
    def set_column_layout(self, cols):
        from calendar_app.presentation.layout_manager import set_column_layout

        set_column_layout(self, cols)

    def sync_panel_menu_state(self):
        """패널 표시 상태를 메뉴 체크 상태와 동기화.

        floating 도크는 isVisible()==True 이더라도 실제로 화면에 떠 있는 것이므로
        '표시 중'으로 간주한다. 명시적으로 hide()된 경우에만 체크 해제.
        """
        for act_attr, dock_attr in (
            ("act_today", "left_dock"),
            ("act_calendar", "center_dock"),
            ("act_routine", "routine_dock"),
            ("act_directive", "directive_dock"),
        ):
            act = getattr(self, act_attr, None)
            dock = getattr(self, dock_attr, None)
            if act is not None and dock is not None:
                # isVisible()이 False인 경우만 체크 해제 (floating + hidden 구분)
                act.setChecked(not dock.isHidden())
        # Overlay widget instances are managed by overlay_manager;
        # there are no static top-menu actions to sync here.

    # ------------------------------------------------------------------ #
    # 검색
    # ------------------------------------------------------------------ #
    def handle_search_changed(self, _text):
        self.search_debounce_timer.start()

    def _exec_search_refresh(self):
        # Search changes no data: the render signatures carry the query, so only
        # panels whose filter actually changed rebuild, and widget data stays put.
        self.schedule_panel_refresh(
            left=True, center=True, right=True, notify_data_consumers=False, mark_dirty=False
        )

    # ------------------------------------------------------------------ #
    # 입력 유틸
    # ------------------------------------------------------------------ #
    def _is_text_input_focused(self):
        from PyQt6.QtWidgets import (
            QAbstractSpinBox,
            QComboBox,
            QDateTimeEdit,
            QLineEdit,
            QPlainTextEdit,
            QTextEdit,
        )

        focus_widget = QApplication.focusWidget()
        if focus_widget is None:
            return False
        return isinstance(
            focus_widget,
            QLineEdit | QTextEdit | QPlainTextEdit | QDateTimeEdit | QAbstractSpinBox | QComboBox,
        )
