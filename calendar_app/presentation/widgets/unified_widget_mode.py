# -*- coding: utf-8 -*-
from collections import Counter
import contextlib
import logging
import re
import sys

from PyQt6 import sip
from PyQt6.QtCore import (
    QDate,
    QEvent,
    QLocale,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTime,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QTextLayout,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from calendar_app.domain.task_status_view import can_transition_status
from calendar_app.infrastructure.i18n import t
from calendar_app.infrastructure.runtime.keyboard_shortcuts import SHORTCUTS
from calendar_app.presentation.locale_names import weekday_names
from calendar_app.presentation.widgets.panel_widget_common import (
    _format_compact_date_with_weekday,
    _format_widget_datetime_label,
    _normalize_status,
    _parse_qdate,
    _parse_quick_add_text,
)
from calendar_app.presentation.widgets.panel_widget_style import (
    css_to_qcolor,
    int_token,
    menu_stylesheet,
)
from calendar_app.presentation.widgets.panel_widget_theme import (
    _resolve_widget_mode_tokens,
)
from calendar_app.presentation.widgets.schedule_info import _is_all_day as _schedule_is_all_day
from calendar_app.presentation.widgets.week_day_button import ModernWeekDayButton
from calendar_app.presentation.widgets.widget_mode_clock import (
    ClockOptions,
    format_clock_date,
    format_clock_time,
    ms_until_next_tick,
    read_clock_options,
)
from calendar_app.presentation.widgets.widget_mode_density import (
    DENSITIES,
    DENSITY_KEY,
    read_widget_density,
)
from calendar_app.presentation.widgets.widget_mode_display import read_layout_display
from calendar_app.presentation.widgets.widget_mode_geometry import (
    best_available_geometry,
    clamp_rect,
    deserialize_geometry,
    geometry_key,
    legacy_rect,
    restore_rect,
    serialize_geometry,
)
from calendar_app.presentation.widgets.widget_mode_migration import migrate_widget_mode_settings
from calendar_app.presentation.widgets.widget_mode_opacity import (
    apply_widget_opacity,
    read_widget_opacities,
)
from calendar_app.presentation.widgets.widget_mode_skins import (
    get_widget_mode_layout,
    read_widget_mode_layout_id,
    widget_layout_calendar_mode,
    widget_layout_has_columns,
    widget_layout_is_compact,
    widget_mode_layouts,
    write_widget_mode_layout_id,
)
from calendar_app.presentation.widgets.widget_mode_surfaces import (
    get_widget_mode_surface,
    read_widget_mode_surface,
    write_widget_mode_surface,
)
from calendar_app.presentation.widgets.widget_mode_typography import (
    read_widget_typography,
)
from calendar_app.presentation.widgets.widget_mode_visibility import (
    read_widget_calendar_visibility,
    write_widget_calendar_visibility,
)
from calendar_app.presentation.widgets.widget_placement import (
    PlacementSizeGrip,
    WidgetPlacementDialog,
    drag_distance_reached,
)
from calendar_app.shared.icon_map import ICON
from calendar_app.shared.icon_map import icon as _ic

# Windows posts this when its modal move/size loop ends (startSystemMove).
_WM_EXITSIZEMOVE = 0x0232
# A completed task cannot go straight back to pending; it reopens as in progress.
_REOPEN_STATUS = "in_progress"
# Undo record key: the completion time an untick cleared, put back by undo.
_COMPLETED_AT_BEFORE = "completed_at_before"

logger = logging.getLogger(__name__)


def _safe_text(value) -> str:
    return str(value or "").strip()


def _widget_theme_tokens(host: QWidget) -> dict[str, str]:
    return _resolve_widget_mode_tokens(app=host)


def _format_long_date_with_weekday(date: QDate) -> str:
    """The date spelled out without the year, e.g. "11월 27일 금요일"."""
    from calendar_app.presentation.widgets.panel_widget_common import (
        _active_locale,
        _strip_year_from_qt_date_format,
    )

    if not isinstance(date, QDate) or not date.isValid():
        return ""
    loc = _active_locale()
    pattern = _strip_year_from_qt_date_format(loc.dateFormat(QLocale.FormatType.LongFormat))
    return loc.toString(date, pattern).strip(" ,")


def _relative_widget_day(date: QDate) -> str:
    if not isinstance(date, QDate) or not date.isValid():
        return t("widget_mode.today", "Today")
    today = QDate.currentDate()
    delta = today.daysTo(date)
    if delta == 0:
        return t("widget_mode.today", "Today")
    if delta == 1:
        return t("widget_mode.tomorrow", "Tomorrow")
    if delta == -1:
        return t("widget_mode.yesterday", "Yesterday")
    return _format_compact_date_with_weekday(date)


def _unified_widget_stylesheet(tokens: dict[str, str]) -> str:
    tk = tokens
    surface_radius = int_token(tk, "widget_surface_radius", 10)
    header_radius = int_token(tk, "widget_header_radius", 8)
    item_radius = int_token(tk, "widget_entry_radius", 8)
    control_radius = int_token(tk, "widget_control_radius", 8)
    return f"""
        QFrame#unified_container {{
            background: qlineargradient(
                x1: 0, y1: 0, x2: 1, y2: 1,
                stop: 0 {tk.get("panel_bg_start", tk["panel_bg"])},
                stop: 0.48 {tk.get("panel_bg_mid", tk["panel_bg"])},
                stop: 1 {tk.get("panel_bg_end", tk["panel_bg"])}
            );
            border: 1px solid {tk.get("panel_border", "rgba(255,255,255,22)")};
            border-radius: {surface_radius}px;
        }}
        QFrame#unified_hero {{
            background: transparent;
            border: none;
            border-radius: {header_radius}px;
        }}
        QFrame#unified_filter_section,
        QFrame#unified_agenda_section {{
            background: transparent;
            border: none;
        }}
        QFrame#unified_filter_choices,
        QFrame#unified_filter_actions {{
            background: transparent;
            border: none;
        }}
        QFrame#unified_container[widgetLayout="dashboard"] QFrame#unified_agenda_section,
        QFrame#unified_container[widgetLayout="magazine"] QFrame#unified_agenda_section {{
            background: {tk.get("card_bg", tk["section_bg"])};
            border: 1px solid {tk.get("card_border", tk.get("panel_border_soft", tk["panel_border"]))};
            border-radius: {item_radius}px;
        }}
        QFrame#unified_container[widgetLayout="agenda_first"] QFrame#unified_agenda_section,
        QFrame#unified_container[widgetLayout="minimal"] QFrame#unified_agenda_section {{
            background: {tk.get("section_bg", tk["surface_bg"])};
            border: 1px solid {tk.get("section_border_soft", tk.get("panel_border_soft", tk["panel_border"]))};
            border-radius: {item_radius}px;
        }}
        QFrame#unified_container[widgetLayout="dashboard"] QWidget#unified_calendar_section,
        QFrame#unified_container[widgetLayout="magazine"] QWidget#unified_calendar_section,
        QFrame#unified_container[widgetLayout="agenda_first"] QWidget#unified_calendar_section {{
            background: {tk.get("surface_alt", tk["section_bg"])};
            border: 1px solid {tk.get("section_border_soft", tk.get("panel_border_soft", tk["panel_border"]))};
            border-radius: {item_radius}px;
        }}
        QFrame#unified_container[widgetLayout="dashboard"] QFrame#unified_filter_section,
        QFrame#unified_container[widgetLayout="magazine"] QFrame#unified_filter_section,
        QFrame#unified_container[widgetLayout="minimal"] QFrame#unified_filter_section {{
            background: {tk.get("hero_bg", tk["section_bg"])};
            border: 1px solid {tk.get("hero_border", tk.get("panel_border_soft", tk["panel_border"]))};
            border-radius: {item_radius}px;
        }}
        QFrame#unified_container[widgetLayout="minimal"] QFrame#unified_hero {{
            border-radius: {header_radius}px;
        }}
        QLabel#unified_eyebrow {{
            color: {tk.get("text_faint", tk["text_secondary"])};
            font-size: 8pt;
            font-weight: 800;
            letter-spacing: 1.7px;
            background: transparent;
        }}
        QLabel#unified_clock {{
            color: {tk.get("text_primary", "#ffffff")};
            font-size: 15pt;
            font-weight: 800;
            letter-spacing: 0px;
            background: transparent;
        }}
        QLabel#unified_date {{
            color: {tk.get("text_primary", "#ffffff")};
            font-size: 10.4pt;
            font-weight: 700;
            letter-spacing: 0.2px;
            background: transparent;
        }}
        QLabel#unified_caption {{
            color: {tk.get("text_faint", tk["text_secondary"])};
            font-size: 8.7pt;
            font-weight: 500;
            letter-spacing: 0.1px;
            background: transparent;
        }}
        QToolButton#unified_action_btn,
        QToolButton#unified_primary_action,
        QToolButton#unified_filter_btn,
        QToolButton#unified_filter_compact {{
            color: {tk.get("button_text", tk["text_secondary"])};
            background: {tk.get("button_bg", tk["section_bg"])};
            border: 1px solid {tk.get("section_border_soft", tk.get("panel_border_soft", "rgba(255,255,255,14)"))};
            border-radius: {control_radius}px;
            padding: 7px 12px;
            font-size: 8.8pt;
            font-weight: 700;
            letter-spacing: 0.2px;
        }}
        QToolButton#unified_action_btn:hover,
        QToolButton#unified_filter_btn:hover,
        QToolButton#unified_filter_compact:hover {{
            color: {tk.get("text_primary", "#ffffff")};
            background: {tk.get("button_hover", tk["section_bg_alt"])};
            border: 1px solid {tk.get("hero_border", tk["panel_border"])};
        }}
        QToolButton#unified_filter_btn {{
            border-radius: {control_radius}px;
            padding: 5px 11px;
            font-size: 8.1pt;
        }}
        QToolButton#unified_filter_btn:checked {{
            color: {tk.get("accent_deep", tk.get("text_primary", "#ffffff"))};
            background: {tk.get("chip_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("chip_border", tk.get("hero_border", tk["panel_border"]))};
        }}
        QToolButton#unified_filter_btn[emptyFilter="true"]:!checked {{
            color: {tk.get("text_faint", tk["text_secondary"])};
            font-weight: 500;
        }}
        QToolButton#unified_filter_compact {{
            text-align: left;
            padding: 5px 10px;
        }}
        QToolButton#unified_footer_toggle {{
            color: {tk.get("text_secondary", "#c0cade")};
            background: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
            padding: 4px 7px;
        }}
        QToolButton#unified_footer_toggle:hover {{
            color: {tk.get("text_primary", "#ffffff")};
            background: {tk.get("button_hover", tk["section_bg_alt"])};
        }}
        QToolButton#unified_footer_toggle:checked {{
            color: {tk.get("accent_deep", tk.get("text_primary", "#ffffff"))};
            background: {tk.get("chip_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("chip_border", tk.get("hero_border", tk["panel_border"]))};
        }}
        QToolButton#unified_primary_action {{
            color: {tk.get("button_primary_text", tk.get("accent_deep", tk["text_primary"]))};
            background: {tk.get("button_primary_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("button_primary_border", tk.get("hero_border", tk["panel_border"]))};
        }}
        QToolButton#unified_primary_action:hover {{
            color: {tk.get("button_primary_hover_text", tk.get("text_primary", "#ffffff"))};
            background: {tk.get("button_primary_hover_bg", tk.get("hero_bg_strong", tk["section_bg_alt"]))};
            border: 1px solid {tk.get("button_primary_hover_border", tk.get("hero_border", tk["panel_border"]))};
        }}
        QLabel#unified_chip,
        QLabel#unified_chip_accent {{
            border-radius: {control_radius}px;
            padding: 3px 9px;
            font-size: 7.8pt;
            font-weight: 700;
            letter-spacing: 0.8px;
        }}
        QLabel#unified_chip {{
            color: {tk.get("text_secondary", "#c0cade")};
            background: {tk.get("surface_alt", tk["section_bg"])};
            border: 1px solid {tk.get("section_border_soft", tk.get("panel_border_soft", "rgba(255,255,255,14)"))};
        }}
        QLabel#unified_chip_accent {{
            color: {tk.get("accent_deep", tk["text_primary"])};
            background: {tk.get("chip_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("chip_border", tk.get("hero_border", tk["panel_border"]))};
        }}
        QLabel#unified_hint {{
            color: {tk.get("text_faint", tk["text_secondary"])};
            font-size: 8.3pt;
            font-weight: 500;
            letter-spacing: 0.1px;
            background: transparent;
        }}
        QLabel#unified_section {{
            color: {tk.get("accent_deep", tk["text_secondary"])};
            font-size: 7.4pt;
            font-weight: 800;
            letter-spacing: 1.7px;
            background: transparent;
            padding: 2px 0 4px 2px;
        }}
        QLabel#unified_empty {{
            color: {tk.get("text_faint", tk["text_secondary"])};
            font-size: 9pt;
            font-weight: 500;
            background: transparent;
            padding: 10px 2px;
        }}
        QFrame#unified_feedback_progress {{
            background: {tk.get("accent", "#ffb86c")};
            border: none;
            border-radius: 1px;
        }}
        QFrame#unified_empty_state {{
            background: {tk.get("surface_alt", tk["section_bg"])};
            border: 1px solid {tk.get("section_border_soft", tk.get("panel_border_soft", tk["panel_border"]))};
            border-radius: {item_radius}px;
        }}
        QFrame#agenda_item_schedule,
        QFrame#agenda_item_task {{
            background: qlineargradient(
                x1: 0, y1: 0, x2: 1, y2: 1,
                stop: 0 {tk.get("card_bg", tk["section_bg"])},
                stop: 1 {tk.get("surface_alt", tk["section_bg_alt"])}
            );
            border: 1px solid {tk.get("card_border", tk.get("section_border_soft", "rgba(255,255,255,14)"))};
            border-radius: {item_radius}px;
        }}
        QFrame#agenda_item_schedule:hover,
        QFrame#agenda_item_task:hover {{
            border: 1px solid {tk.get("hero_border", tk["panel_border"])};
        }}
        QFrame#agenda_item_task[completed="true"] {{
            background: {tk.get("surface_alt", tk["section_bg_alt"])};
        }}
        QFrame#agenda_item_marker_schedule {{
            background: {tk.get("accent_deep", tk.get("accent", "#4da6ff"))};
            border-radius: 5px;
        }}
        QFrame#agenda_item_marker_task {{
            background: {tk.get("hero_bg_strong", tk["section_bg_alt"])};
            border: 1px solid {tk.get("hero_border", tk["panel_border"])};
            border-radius: 5px;
        }}
        QLabel#agenda_item_title {{
            color: {tk.get("card_text_primary", tk["text_primary"])};
            font-size: 9.6pt;
            font-weight: 700;
            background: transparent;
        }}
        QLabel#agenda_item_meta {{
            color: {tk.get("card_text_secondary", tk["text_secondary"])};
            font-size: 8pt;
            font-weight: 500;
            background: transparent;
        }}
        QLabel#agenda_item_time {{
            color: {tk.get("accent_deep", tk["text_primary"])};
            background: {tk.get("chip_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("chip_border", tk.get("hero_border", tk["panel_border"]))};
            border-radius: 10px;
            padding: 3px 9px;
            font-size: 7.8pt;
            font-weight: 700;
            background-clip: padding;
        }}
        QLabel#agenda_item_status {{
            color: {tk.get("accent_deep", tk.get("text_secondary", "#c0cade"))};
            background: {tk.get("chip_bg", tk.get("hero_bg", tk["section_bg"]))};
            border: 1px solid {tk.get("chip_border", tk.get("hero_border", tk["panel_border"]))};
            border-radius: 8px;
            padding: 2px 6px;
            font-size: 7.4pt;
            font-weight: 700;
        }}
        QScrollArea#unified_scroll,
        QWidget#unified_scroll_viewport,
        QWidget#unified_scroll_content {{
            background: transparent;
            border: none;
        }}
        QScrollBar:vertical {{
            background: {tk.get("scroll_track", "transparent")};
            width: 10px;
            border-radius: 5px;
            margin: 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {tk.get("scroll_thumb", tk.get("hero_border", "rgba(0,0,0,0)"))};
            min-height: 28px;
            border-radius: 5px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {tk.get("scroll_thumb_hover", tk.get("hero_border", "rgba(0,0,0,0)"))};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: transparent;
            border: none;
        }}
    """


class _CompletionCheckBox(QCheckBox):
    """Theme-aware indicator retaining native checkbox keyboard/accessibility behavior."""

    def __init__(self, controller, parent):
        super().__init__(parent)
        self._controller = controller
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        # apply_theme caches the resolved tokens on the controller; resolving them
        # again here cost ~4 ms and ~140 settings reads per hover or focus repaint.
        tokens = getattr(self._controller, "_theme_tokens", None)
        if not isinstance(tokens, dict) or not tokens:
            tokens = _widget_theme_tokens(self._controller.main_window)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(
            QPen(
                css_to_qcolor(tokens["accent"] if self.isChecked() else tokens["text_secondary"]),
                1.5,
            )
        )
        background = css_to_qcolor(tokens["section_bg"])
        if tokens.get("_main_theme_linked") != "true":
            background.setAlpha(
                round(
                    background.alpha()
                    * read_widget_opacities(self._controller.main_window.settings)[1]
                    / 100
                )
            )
        painter.setBrush(background)
        painter.drawRoundedRect(3, 3, 18, 18, 5, 5)
        if self.isChecked():
            painter.drawPixmap(5, 5, _ic(ICON.CHECK, color=tokens["accent"]).pixmap(14, 14))
        if self.hasFocus():
            painter.setPen(QPen(css_to_qcolor(tokens["accent"]), 1, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(1, 1, 22, 22, 6, 6)
        painter.end()


class _AgendaTitleButton(QPushButton):
    """Keep the full accessible title while fitting long text into a small row."""

    def __init__(self, title, parent, *, max_lines=1):
        super().__init__(title, parent)
        self._full_title = title
        self._max_lines = max_lines

    def resizeEvent(self, event):
        super().resizeEvent(event)
        metrics = self.fontMetrics()
        width = max(1, self.width() - 8)
        text = self._full_title.replace("\n", " ")
        lines = []
        if self._max_lines > 1 and metrics.horizontalAdvance(text) > width:
            text_layout = QTextLayout(text, self.font())
            text_layout.beginLayout()
            line = text_layout.createLine()
            if line.isValid():
                line.setLineWidth(width)
                length = line.textLength()
                lines.append(text[:length].rstrip())
                text = text[length:].lstrip()
            text_layout.endLayout()
        lines.append(metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))
        self.setText("\n".join(lines))
        height = max(28, metrics.height() * len(lines) + 6)
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)
            # The row has an explicit minimum; update it when wrapping adds a line.
            row = self.parentWidget()
            if row is not None and row.layout() is not None:
                row.layout().invalidate()
                row.setMinimumHeight(row.layout().minimumSize().height())
                row.updateGeometry()
                # Construction later sets the initial row minimum, so repeat after it finishes.
                QTimer.singleShot(0, row._sync_minimum_height)


class AgendaItemWidget(QFrame):
    _more_btn = None
    _glyph_label = None
    _has_glyph = False

    def _show_more_button(self, visible: bool) -> None:
        # The ⋯ button takes the glyph's place at the end of the row, so a hidden
        # button leaves no gap and the title keeps the width.
        button = self._more_btn
        if button is None or sip.isdeleted(button):
            return
        button.setVisible(visible)
        glyph = self._glyph_label
        if glyph is not None and not sip.isdeleted(glyph):
            glyph.setVisible(self._has_glyph and not visible)

    def _sync_more_button(self) -> None:
        focus = QApplication.focusWidget()
        focused = focus is not None and (focus is self or self.isAncestorOf(focus))
        self._show_more_button(self.underMouse() or focused)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._show_more_button(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._sync_more_button()

    def _on_focus_changed(self, old, new) -> None:
        # Keyboard focus on any of the row's controls also reveals the button.
        if sip.isdeleted(self):
            return
        for widget in (old, new):
            if widget is not None and (widget is self or self.isAncestorOf(widget)):
                self._sync_more_button()
                return

    def _sync_minimum_height(self):
        if sip.isdeleted(self):
            return
        self.layout().invalidate()
        self.setMinimumHeight(self.layout().minimumSize().height())
        self.updateGeometry()

    def __init__(
        self,
        title: str,
        time_text: str,
        *,
        is_task: bool = False,
        item=None,
        controller=None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("agenda_item_task" if is_task else "agenda_item_schedule")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        density = read_widget_density(controller.main_window.settings if controller else None)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, density.vertical_margin, 10, density.vertical_margin)
        layout.setSpacing(8)

        marker = QFrame(self)
        marker.setObjectName(
            "agenda_item_marker_task" if is_task else "agenda_item_marker_schedule"
        )
        marker.setFixedSize(10, 10)
        marker_slot = QWidget(self)
        marker_slot.setObjectName("agenda_item_marker_slot")
        marker_slot.setFixedSize(24, 28)
        marker_layout = QVBoxLayout(marker_slot)
        marker_layout.setContentsMargins(0, 0, 0, 0)
        marker_layout.addWidget(marker, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(marker_slot, 0, Qt.AlignmentFlag.AlignTop)
        item = item or {}
        self.item_key = (item.get("source"), item.get("item_id"))
        self.setProperty("completed", bool(item.get("completed")))
        if is_task and item.get("item_id") and controller is not None:
            marker_slot.hide()
            check = _CompletionCheckBox(controller, self)
            check.setObjectName("agenda_complete")
            check.setChecked(bool(item.get("completed")))
            check.setAccessibleName(
                t("widget_mode.complete_named", "완료 상태 변경: {name}", name=title)
            )
            check.setToolTip(check.accessibleName())
            check.clicked.connect(lambda checked: controller.set_item_completed(item, checked))
            layout.insertWidget(0, check, 0, Qt.AlignmentFlag.AlignTop)

        glyph_label = QLabel(self)
        glyph_label.setObjectName("agenda_item_glyph")
        glyph_label.setVisible(False)

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(3)
        layout.addLayout(body, 1)
        # The title leads; the priority/status glyph follows it (as on month chips).
        layout.addWidget(glyph_label, 0, Qt.AlignmentFlag.AlignTop)
        if item.get("color") and not item.get("is_task"):
            # The calendar colour is the left bar; a dot of the same colour said it twice.
            marker_slot.hide()

        title_label = (
            _AgendaTitleButton(title, self, max_lines=1 if density.key == "compact" else 2)
            if item.get("item_id") and controller
            else QLabel(title, self)
        )
        title_label.setObjectName("agenda_item_title")
        if isinstance(title_label, QPushButton):
            title_label.setFlat(True)
            title_label.setCursor(Qt.CursorShape.PointingHandCursor)
            title_label.clicked.connect(lambda: controller.open_item(item))
            title_label.setAccessibleName(t("widget_mode.open_named", "열기: {name}", name=title))
            title_label.setMinimumWidth(0)
            typography = read_widget_typography(controller.main_window.settings)
            title_label.setMinimumHeight(
                max(28, int(typography.title * 1.5 + density.title_padding))
            )
            title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        else:
            title_label.setWordWrap(True)
        title_label.setToolTip(title)
        if item.get("read_only"):
            title_label.setAccessibleDescription(
                t("dialog.task.calendar_read_only", "읽기 전용 캘린더")
            )
        body.addWidget(title_label)

        # The time leads the row in its own column, so the list reads like a timetable.
        time_label = QLabel(_safe_text(time_text), self)
        time_label.setObjectName("agenda_item_time")
        time_label.setVisible(bool(_safe_text(time_text)))
        if _safe_text(time_text):
            # Every row measures the same shape ("오후 00:00"), so the column lines up.
            shape = re.sub(r"\d", "0", re.sub(r"\d+(?=:)", "00", _safe_text(time_text)))
            sample = time_label.fontMetrics().horizontalAdvance(shape)
            time_label.setFixedWidth(sample + 6)
            time_label.setMinimumHeight(title_label.minimumHeight())
            time_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            layout.insertWidget(
                layout.indexOf(marker_slot) + 1, time_label, 0, Qt.AlignmentFlag.AlignTop
            )
        if bool(item.get("completed")):
            # A struck title plus the check glyph mark done items; no separate badge.
            done_font = title_label.font()
            done_font.setStrikeOut(True)
            title_label.setFont(done_font)
            title_label.setAccessibleDescription(
                " · ".join(
                    part
                    for part in (title_label.accessibleDescription(), t("status.completed", "완료"))
                    if part
                )
            )
        if item.get("item_id") and controller is not None:
            more_btn = QToolButton(self)
            more_btn.setObjectName("agenda_item_more")
            more_btn.setText("⋯")
            more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            more_btn.setFixedSize(30, 30)
            more_btn.setAccessibleName(
                t("widget_mode.item_more_named", "항목 작업: {name}", name=title)
            )
            more_btn.setToolTip(more_btn.accessibleName())
            more_btn.clicked.connect(
                lambda _checked=False, anchor=more_btn: controller.open_item_menu(
                    item, anchor.mapToGlobal(anchor.rect().bottomLeft())
                )
            )
            layout.addWidget(more_btn, 0, Qt.AlignmentFlag.AlignTop)
            # Shown on hover or keyboard focus only, in place of the glyph.
            more_btn.hide()
            self._more_btn = more_btn
            QApplication.instance().focusChanged.connect(self._on_focus_changed)

            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(
                lambda pos: controller.open_item_menu(item, self.mapToGlobal(pos))
            )
            # Native keyboard context-menu events are sent to the focused child.
            for control in self.findChildren(QWidget):
                if isinstance(control, (QPushButton, QToolButton, QCheckBox)):
                    control.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                    control.customContextMenuRequested.connect(
                        lambda _pos, anchor=control: controller.open_item_menu(
                            item, anchor.mapToGlobal(anchor.rect().bottomLeft())
                        )
                    )
        self.setMinimumHeight(body.minimumSize().height() + density.vertical_margin * 2)
        self._apply_event_identity(item, title_label, glyph_label, marker)
        self._glyph_label = glyph_label
        self._has_glyph = not glyph_label.isHidden()

    def _apply_event_identity(self, item, title_label, glyph_label, marker):
        """Same event grammar as the main window: colour bar plus meaning glyph.

        The widget keeps its own card surface (widget theme presets); only the
        left bar, the schedule dot and the glyph take the event identity.
        """
        from calendar_app.presentation.theme.task_glyphs import chip_palette, event_qicon

        color = item.get("color")
        rules = []
        if color:
            bar = chip_palette(color)["bar"]
            rules.append(f"QFrame#{self.objectName()} {{ border-left: 3px solid {bar}; }}")
            rules.append(f"QFrame#agenda_item_marker_schedule {{ background: {bar}; }}")
        if rules:
            self.setStyleSheet(" ".join(rules))

        title_label.ensurePolished()
        text = title_label.palette().color(title_label.foregroundRole())
        dark_text = text.lightnessF() < 0.5
        card_tokens = {
            "text_primary": text.name(),
            "text_secondary": text.name(),
            "bg_main": "#f4f5f7" if dark_text else "#1b2030",
        }
        status_row = dict(item)
        status_row["status"] = "completed" if item.get("completed") else item.get("status")
        glyph = event_qicon(status_row, card_tokens)
        if glyph is None and item.get("source") == "directive":
            from calendar_app.presentation.theme.task_glyphs import chip_status_qicon

            glyph = chip_status_qicon(item.get("status") or "pending", card_tokens)
        if glyph is None or glyph.isNull():
            return
        size = max(12, min(16, title_label.fontMetrics().ascent()))
        glyph_label.setPixmap(glyph.pixmap(size, size))
        glyph_label.setFixedWidth(size + 2)
        glyph_label.setContentsMargins(0, max(0, (title_label.minimumHeight() - size) // 2), 0, 0)
        glyph_label.setVisible(True)


def _row_event_color(row) -> str | None:
    """Event colour, then its calendar colour (as the main window chips)."""
    color = row.get("bg_color") if isinstance(row, dict) else None
    if color:
        return color
    try:
        from calendar_app.presentation.panels.side_panel_renderer import (
            _calendar_color_for_task,
        )

        return _calendar_color_for_task(row)
    except Exception:
        return None


class _MonthDayButton(QToolButton):
    """Month cell that marks days with items by a small dot under the number."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._marked = False
        self._dot_color = QColor()

    def set_marked(self, marked: bool, color: QColor) -> None:
        marked = bool(marked)
        if marked != self._marked or color != self._dot_color:
            self._marked = marked
            self._dot_color = QColor(color)
            self.update()

    def is_marked(self) -> bool:
        return self._marked

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._marked:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._dot_color)
        size = 4.0
        painter.drawEllipse(QRectF((self.width() - size) / 2, self.height() - size - 3, size, size))
        painter.end()


class _CompactMonthCalendar(QWidget):
    """Transparent six-week month grid using the widget's semantic tokens."""

    dateClicked = pyqtSignal(QDate)
    titleClicked = pyqtSignal()

    def __init__(self, parent=None, *, defer_render: bool = False):
        super().__init__(parent)
        # While deferred (the grid is hidden in week mode) styling and the 42-cell
        # render are only recorded; set_render_deferred(False) replays them.
        self._render_deferred = bool(defer_render)
        self._render_pending = False
        self._style_pending = False
        self.setObjectName("unified_month_calendar")
        self.setAccessibleName(t("widget_mode.month_calendar", "월간 날짜 선택"))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._tokens: dict[str, str] = {}
        self._selected_date = QDate.currentDate()
        self._dates: list[QDate] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        navigation = QHBoxLayout()
        navigation.setContentsMargins(0, 0, 0, 0)
        navigation.setSpacing(4)
        self.previous_btn = QToolButton(self)
        self.previous_btn.setObjectName("unified_month_nav")
        self.previous_btn.setArrowType(Qt.ArrowType.LeftArrow)
        self.previous_btn.setAccessibleName(t("widget_mode.month_prev", "이전 달"))
        self.previous_btn.setToolTip(self.previous_btn.accessibleName())
        self.previous_btn.clicked.connect(lambda: self._navigate_month(-1))
        navigation.addWidget(self.previous_btn)
        navigation.addStretch(1)
        self.month_label = QLabel(self)
        self.month_label.setObjectName("unified_month_title")
        self.month_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.month_label.setMinimumWidth(110)
        self.month_label.setFixedHeight(30)
        # The title opens the year/month picker, the fastest way to jump far.
        self.month_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.month_label.setToolTip(t("widget_mode.picker_open_help", "눌러서 연도·월 선택"))
        self.month_label.installEventFilter(self)
        navigation.addWidget(self.month_label)
        navigation.addStretch(1)
        self.next_btn = QToolButton(self)
        self.next_btn.setObjectName("unified_month_nav")
        self.next_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.next_btn.setAccessibleName(t("widget_mode.month_next", "다음 달"))
        self.next_btn.setToolTip(self.next_btn.accessibleName())
        self.next_btn.clicked.connect(lambda: self._navigate_month(1))
        navigation.addWidget(self.next_btn)
        root.addLayout(navigation)
        self._sync_nav_arrows()

        self.weekday_row = QHBoxLayout()
        self.weekday_row.setContentsMargins(0, 0, 0, 0)
        self.weekday_row.setSpacing(2)
        self.weekday_labels: list[QLabel] = []
        for name in weekday_names(narrow=True):
            label = QLabel(self)
            label.setObjectName("unified_month_weekday")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedHeight(24)
            label.setText(name)
            self.weekday_row.addWidget(label, 1)
            self.weekday_labels.append(label)
        root.addLayout(self.weekday_row)

        self.day_grid = QGridLayout()
        self.day_grid.setContentsMargins(0, 0, 0, 0)
        self.day_grid.setHorizontalSpacing(2)
        self.day_grid.setVerticalSpacing(2)
        self.day_buttons: list[_MonthDayButton] = []
        self._marked_dates: frozenset[str] = frozenset()
        for index in range(42):
            button = _MonthDayButton(self)
            button.setObjectName("unified_month_day")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, idx=index: self._emit_clicked(idx))
            self.day_grid.addWidget(button, index // 7, index % 7)
            self.day_buttons.append(button)
        root.addLayout(self.day_grid, 1)
        self.update_month(self._selected_date)

    def selectedDate(self) -> QDate:
        return QDate(self._selected_date)

    def setSelectedDate(self, selected: QDate) -> None:
        if not isinstance(selected, QDate) or not selected.isValid():
            return
        self._selected_date = QDate(selected)
        self.update_month(selected)

    def set_marked_dates(self, marked) -> None:
        """Days (yyyy-MM-dd) that have items; each gets a dot."""
        marked = frozenset(marked)
        if marked != self._marked_dates:
            self._marked_dates = marked
            self.update_month(self._selected_date, force=True)

    def set_theme_tokens(
        self,
        tokens: dict[str, str],
        *,
        opacities=(100, 100),
        font_size: float = 9.4,
    ) -> None:
        normalized = dict(tokens or {})
        normalized["_text_opacity"], normalized["_background_opacity"] = opacities
        normalized["_font_size"] = float(font_size)
        if normalized == self._tokens:
            return
        self._tokens = normalized
        self._apply_style()
        self.update_month(self._selected_date, force=True)

    def apply_layout_metrics(self, *, cell_height: int, spacing: int) -> None:
        height = max(25, int(cell_height * 0.62))
        for button in self.day_buttons:
            button.setMinimumSize(24, height)
            button.setMaximumHeight(height)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        gap = max(1, min(4, int(spacing)))
        self.day_grid.setHorizontalSpacing(gap)
        self.day_grid.setVerticalSpacing(gap)
        self.setMinimumHeight(62 + (height * 6) + (gap * 5))

    def set_render_deferred(self, deferred: bool) -> None:
        deferred = bool(deferred)
        if deferred == self._render_deferred:
            return
        self._render_deferred = deferred
        if deferred:
            return
        if self._style_pending:
            self._style_pending = False
            self._apply_style()
        if self._render_pending:
            self._render_pending = False
            self.update_month(self._selected_date, force=True)

    def _apply_style(self) -> None:
        if self._render_deferred:
            self._style_pending = True
            return
        tk = self._tokens
        if not tk:
            return
        font_size = float(tk.get("_font_size", 9.4))
        self.setStyleSheet(
            apply_widget_opacity(
                f"""
                QWidget#unified_month_calendar {{ background: transparent; border: none; }}
                QLabel#unified_month_title {{ color: {tk["text_primary"]};
                    background: transparent; font-size: {font_size:.1f}pt;
                    font-weight: 700; }}
                QLabel#unified_month_weekday {{ color: {tk["text_secondary"]};
                    background: transparent; font-size: {max(7.5, font_size - 1.2):.1f}pt;
                    font-weight: 600; padding: 2px 0; }}
                QToolButton#unified_month_nav {{ color: {tk["text_secondary"]};
                    background: transparent; border: 1px solid transparent;
                    border-radius: 6px; min-width: 28px; min-height: 26px; }}
                QToolButton#unified_month_nav:hover {{ color: {tk["text_primary"]};
                    background: {tk.get("button_hover", tk["surface_alt"])}; }}
                """,
                tk.get("_text_opacity", 100),
                tk.get("_background_opacity", 100),
            )
        )

    def _day_stylesheet(self, day: QDate, *, current_month: int, today: QDate) -> str:
        tk = self._tokens
        if not tk:
            return ""
        text = (
            tk.get("text_faint", tk["text_secondary"])
            if day.month() != current_month
            else tk["text_secondary"]
        )
        if day.month() == current_month and day.dayOfWeek() in {
            Qt.DayOfWeek.Saturday.value,
            Qt.DayOfWeek.Sunday.value,
        }:
            text = tk.get(
                "calendar_weekday_sat" if day.dayOfWeek() == 6 else "calendar_weekday_sun",
                tk.get("accent_deep", tk["text_primary"]),
            )
        background = "transparent"
        border = "transparent"
        weight = 500
        if day == today:
            border = tk.get("hero_border", tk["accent"])
            text = tk["text_primary"]
        if day == self._selected_date:
            background = tk.get("hero_bg_strong", tk["surface_alt"])
            border = tk.get("hero_border", tk["accent"])
            text = tk.get("accent_deep", tk["text_primary"])
            weight = 700
        font_size = float(tk.get("_font_size", 9.4))
        return apply_widget_opacity(
            f"""
            QToolButton {{ color: {text}; background: {background};
                border: 1px solid {border}; border-radius: 7px;
                font-size: {font_size:.1f}pt; font-weight: {weight}; padding: 2px; }}
            QToolButton:hover {{ color: {tk["text_primary"]};
                background: {tk.get("button_hover", tk["surface_alt"])}; }}
            """,
            tk.get("_text_opacity", 100),
            tk.get("_background_opacity", 100),
        )

    def _sync_nav_arrows(self) -> None:
        # The navigation row mirrors under right-to-left, so "previous" sits on the
        # right edge; Qt does not mirror arrow types, so point each arrow outward.
        rtl = self.isRightToLeft()
        self.previous_btn.setArrowType(Qt.ArrowType.RightArrow if rtl else Qt.ArrowType.LeftArrow)
        self.next_btn.setArrowType(Qt.ArrowType.LeftArrow if rtl else Qt.ArrowType.RightArrow)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.LayoutDirectionChange and hasattr(self, "next_btn"):
            self._sync_nav_arrows()
        super().changeEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.month_label
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.titleClicked.emit()
            return True
        return super().eventFilter(watched, event)

    def _navigate_month(self, delta: int) -> None:
        self.dateClicked.emit(self._selected_date.addMonths(int(delta)))

    def _emit_clicked(self, index: int) -> None:
        if 0 <= index < len(self._dates):
            self.dateClicked.emit(self._dates[index])

    def update_month(self, selected: QDate, *, force: bool = False) -> None:
        if not isinstance(selected, QDate) or not selected.isValid():
            return
        self._selected_date = QDate(selected)
        if self._render_deferred:
            self._render_pending = True
            return
        first = QDate(selected.year(), selected.month(), 1)
        grid_start = first.addDays(1 - first.dayOfWeek())
        self.month_label.setText(f"{selected.year()}. {selected.month():02d}")
        weekday_keys = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        names = weekday_names(narrow=True)
        long_names = weekday_names(long=True)
        for key, name, long_name, label in zip(
            weekday_keys, names, long_names, self.weekday_labels, strict=True
        ):
            label.setText(name)
            # Narrow letters are ambiguous ("T" is Tue and Thu); screen readers get the full name.
            label.setAccessibleName(long_name)
            color = self._tokens.get(
                f"calendar_weekday_{key}", self._tokens.get("text_secondary", "")
            )
            label.setStyleSheet(f"color: {color};")
        self._dates = []
        today = QDate.currentDate()
        for index, button in enumerate(self.day_buttons):
            day = grid_start.addDays(index)
            self._dates.append(day)
            button.setText(str(day.day()))
            button.setToolTip(_format_compact_date_with_weekday(day))
            button.setAccessibleName(button.toolTip())
            button.setStyleSheet(
                self._day_stylesheet(day, current_month=selected.month(), today=today)
            )
            marked = day.toString("yyyy-MM-dd") in self._marked_dates
            button.set_marked(marked, self._dot_color(day, selected))
            if marked:
                button.setAccessibleName(
                    f"{button.toolTip()} · {t('widget_mode.day_has_items', '항목 있음')}"
                )

    def _dot_color(self, day: QDate, selected: QDate) -> QColor:
        tk = self._tokens
        key = "accent_deep" if day == selected else "text_secondary"
        return css_to_qcolor(tk.get(key, tk.get("text_secondary", "#71809a")))


class CompactCalendarGrid(QWidget):
    dateClicked = pyqtSignal(QDate)
    titleClicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tokens: dict[str, str] = {}
        self._buttons = []
        self._last_render_state = None
        self._display_mode = "week"
        self._selected_date = QDate.currentDate()
        self._marked_dates: frozenset[str] = frozenset()
        self.setObjectName("unified_calendar_section")
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(6)

        self._week_strip = QWidget(self)
        self._week_strip.setObjectName("unified_week_strip")
        self._row_layout = QHBoxLayout(self._week_strip)
        self._row_layout.setContentsMargins(0, 0, 0, 0)
        self._row_layout.setSpacing(6)
        self._root_layout.addWidget(self._week_strip)

        for index in range(7):
            button = ModernWeekDayButton(self)
            button.setObjectName("unified_day_btn")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setFixedSize(42, 54)
            button.clicked.connect(lambda _checked=False, idx=index: self._emit_clicked(idx))
            self._row_layout.addWidget(button, 1)
            self._buttons.append(button)

        # The 42-cell month grid is built on first use (see month_calendar); until
        # then the calls it would receive are kept and replayed on creation.
        self._month_calendar: _CompactMonthCalendar | None = None
        self._month_metrics: tuple[int, int] | None = None
        self._month_theme: tuple[dict[str, str], tuple, float] | None = None

        self._dates = []
        self.update_grid()

    @property
    def month_calendar(self) -> _CompactMonthCalendar:
        if self._month_calendar is None:
            month = _CompactMonthCalendar(self, defer_render=True)
            month.dateClicked.connect(self.dateClicked)
            month.titleClicked.connect(self.titleClicked)
            month.hide()
            # Appended after the week strip, as when it was built eagerly.
            self._root_layout.addWidget(month, 1)
            self._month_calendar = month
            if self._month_metrics is not None:
                height, spacing = self._month_metrics
                month.apply_layout_metrics(cell_height=height, spacing=spacing)
            if self._month_theme is not None:
                tokens, opacities, font_size = self._month_theme
                month.set_theme_tokens(tokens, opacities=opacities, font_size=font_size)
            month._marked_dates = self._marked_dates
            month.setSelectedDate(self._selected_date)
            month.set_render_deferred(self._display_mode != "month")
        return self._month_calendar

    @property
    def display_mode(self) -> str:
        return self._display_mode

    def set_display_mode(self, mode: str) -> None:
        normalized = "month" if str(mode).lower() == "month" else "week"
        if normalized == self._display_mode:
            return
        self._display_mode = normalized
        if normalized == "month":
            # Render before it becomes visible, so it never shows unstyled.
            self.month_calendar.set_render_deferred(False)
        self._week_strip.setVisible(normalized == "week")
        self.month_calendar.setVisible(normalized == "month")
        if normalized == "week":
            self.month_calendar.set_render_deferred(True)
        self._last_render_state = None
        self.update_grid(self._selected_date)

    def apply_layout_metrics(
        self,
        *,
        cell_size: tuple[int, int],
        spacing: int,
        margins: tuple[int, int, int, int],
    ) -> None:
        width, height = cell_size
        for button in self._buttons:
            button.setMinimumSize(28, max(38, height))
            button.setMaximumSize(16777215, max(38, height))
        self._month_metrics = (height, spacing)
        if self._month_calendar is not None:
            self._month_calendar.apply_layout_metrics(cell_height=height, spacing=spacing)
        self._row_layout.setSpacing(max(0, spacing))
        self._root_layout.setContentsMargins(*margins)

    def set_theme_tokens(
        self,
        tokens: dict[str, str],
        *,
        opacities=(100, 100),
        font_size: float = 9.4,
    ) -> None:
        normalized = dict(tokens or {})
        normalized["_text_opacity"], normalized["_background_opacity"] = opacities
        normalized["_font_size"] = float(font_size)
        if normalized == self._tokens:
            return
        self._tokens = normalized
        self._last_render_state = None
        self._month_theme = (dict(tokens or {}), opacities, font_size)
        if self._month_calendar is not None:
            self._month_calendar.set_theme_tokens(
                tokens,
                opacities=opacities,
                font_size=font_size,
            )

    def _button_stylesheet(self, day: QDate, today: QDate, selected: QDate) -> str:
        # Native font and inherited semantic text color; the tile's separate
        # weekday/number hierarchy and interaction states are painted by the button.
        tk = self._tokens
        text = (
            tk.get("accent_deep", "#168d99")
            if day == selected
            else tk.get("text_primary", "#27344d")
        )
        return apply_widget_opacity(
            (
                "QToolButton {"
                "background: transparent; border: 0; padding: 0;"
                f"color: {text};"
                f"font-size: {float(tk.get('_font_size', 9.4)):.1f}pt;"
                "}"
            ),
            tk.get("_text_opacity", 100),
            tk.get("_background_opacity", 100),
        )

    def _emit_clicked(self, index: int) -> None:
        if 0 <= index < len(self._dates):
            date = self._dates[index]
            if isinstance(date, QDate) and date.isValid():
                self.dateClicked.emit(date)

    def set_marked_dates(self, marked) -> None:
        """Days (yyyy-MM-dd) with items: a dot in the week strip and the month grid."""
        marked = frozenset(marked)
        if marked == self._marked_dates:
            return
        self._marked_dates = marked
        if self._month_calendar is not None:
            self._month_calendar.set_marked_dates(marked)
        self.update_grid(self._selected_date)

    def update_grid(self, selected_date: QDate | None = None) -> None:
        selected = (
            selected_date
            if isinstance(selected_date, QDate) and selected_date.isValid()
            else QDate.currentDate()
        )
        self._selected_date = selected
        today = QDate.currentDate()
        week_start = selected.addDays(1 - selected.dayOfWeek())
        locale = QLocale()
        state = (
            self._display_mode,
            selected.toString("yyyy-MM-dd"),
            today.toString("yyyy-MM-dd"),
            week_start.toString("yyyy-MM-dd"),
            locale.name(),
            self._marked_dates,
        )
        if state == self._last_render_state:
            return
        self._last_render_state = state
        if self._month_calendar is not None:
            self._month_calendar.setSelectedDate(selected)

        self._dates = []
        for offset, button in enumerate(self._buttons):
            day = week_start.addDays(offset)
            self._dates.append(day)
            weekday = locale.dayName(
                day.dayOfWeek(), QLocale.FormatType.ShortFormat
            ).strip() or day.toString("ddd")
            button.configure(
                weekday,
                day.day(),
                self._tokens,
                today=day == today,
                selected=day == selected,
                marked=day.toString("yyyy-MM-dd") in self._marked_dates,
            )
            button.setAccessibleName(_format_compact_date_with_weekday(day))
            button.setToolTip(_format_compact_date_with_weekday(day))
            button.setProperty(
                "dateState",
                "selected" if day == selected else "today" if day == today else "default",
            )
            button.setStyleSheet(self._button_stylesheet(day, today, selected))


class _EdgeResizeHandle(QWidget):
    """Invisible strip on a window edge that starts an OS resize from that edge.

    The OS resize loop (``startSystemResize``) keeps the window steady across
    monitors with different scaling, like the toolbar move. Without a native
    handle (offscreen tests) the strip resizes the window itself.
    """

    THICKNESS = 6
    _CURSORS = {
        Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor,
        Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
    }

    def __init__(self, window: "UnifiedWidgetWindow", edges: Qt.Edge):
        super().__init__(window)
        self._window = window
        self.edges = edges
        self._origin = None
        self._rect_origin = None
        self.setObjectName("unified_edge_resize")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setCursor(self._cursor_for(edges))

    @classmethod
    def _cursor_for(cls, edges: Qt.Edge) -> Qt.CursorShape:
        if edges in cls._CURSORS:
            return cls._CURSORS[edges]
        diagonal = (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge)
        return (
            Qt.CursorShape.SizeFDiagCursor if edges in diagonal else Qt.CursorShape.SizeBDiagCursor
        )

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._window.placement_is_locked():
            super().mousePressEvent(event)
            return
        self._window._begin_placement_edit()
        if self._window._try_start_system_resize(self.edges):
            event.accept()
            return
        self._origin = event.globalPosition().toPoint()
        self._rect_origin = QRect(self._window.geometry())
        event.accept()

    def mouseMoveEvent(self, event):
        if self._origin is None or self._rect_origin is None:
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition().toPoint() - self._origin
        rect = QRect(self._rect_origin)
        minimum = self._window.minimumSize()
        if self.edges & Qt.Edge.LeftEdge:
            rect.setLeft(min(rect.left() + delta.x(), rect.right() - minimum.width() + 1))
        if self.edges & Qt.Edge.RightEdge:
            rect.setRight(max(rect.right() + delta.x(), rect.left() + minimum.width() - 1))
        if self.edges & Qt.Edge.TopEdge:
            rect.setTop(min(rect.top() + delta.y(), rect.bottom() - minimum.height() + 1))
        if self.edges & Qt.Edge.BottomEdge:
            rect.setBottom(max(rect.bottom() + delta.y(), rect.top() + minimum.height() - 1))
        self._window.setGeometry(rect)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._origin = None
            self._rect_origin = None
            self._window._finish_placement_edit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class UnifiedWidgetWindow(QWidget):
    def __init__(self, controller):
        super().__init__(None)
        self.setProperty("airCalendarOverlayWindow", True)
        self.controller = controller
        settings = controller.main_window.settings
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setWindowFlag(
            Qt.WindowType.WindowStaysOnTopHint,
            str(settings.value("widget_mode_always_top", "true")).lower() == "true",
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(320)
        self.resize(360, 560)
        self._last_render_key = None
        self._last_items = []
        self._agenda_context = None
        self._agenda_rows = []
        self._agenda_revision = 0
        self._last_today = QDate.currentDate()
        self._style_signature = None
        self._active_layout_id = ""
        self._free_runtime = None
        self._free_layout_active = False
        self._workspace_board = None
        self._workspace_board_active = False
        self._active_filter = "all"
        self._filter_buttons: dict[str, QToolButton] = {}
        self._compact_filter_actions = {}
        self._filter_layout_mode = ""
        self._filter_layout_signature = None
        self._data_state = "ready"
        self._drag_offset = None
        self._placement_origin = None
        self._last_placement = None
        self._placement_drag_active = False
        self._placement_press_global = None
        self._system_move_active = False
        self._system_move_alt = False
        self._system_resize_active = False
        self._edge_handles: list[_EdgeResizeHandle] = []
        self._date_picker_popup = None
        self._clock_options = read_clock_options(settings)
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._expire_feedback)

        self._build_ui()
        self._setup_refresh_timer()
        self._install_layout_shortcuts()

    def _install_layout_shortcuts(self) -> None:
        """Ctrl+1-9 switch layouts in the order of the 더 보기 > 배치 menu."""
        from PyQt6.QtGui import QShortcut

        self._layout_shortcuts = []
        for number in range(1, 10):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{number}"), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda index=number - 1: self._apply_layout_shortcut(index))
            self._layout_shortcuts.append(shortcut)

    def _apply_layout_shortcut(self, index: int) -> None:
        from calendar_app.presentation.widgets.widget_mode_skins import LAYOUT_SELECTION_ENABLED

        if not LAYOUT_SELECTION_ENABLED:
            return
        choices = self.controller.layout_choices()
        if not 0 <= index < len(choices):
            return
        kind, choice_id, label = choices[index]
        if self.controller.apply_layout_choice(kind, choice_id):
            self.show_feedback(t("widget_mode.layout_switched", "배치: {name}").format(name=label))

    def _main_window_key_handler(self, event):
        """F12 and show/hide reach this window only while the hidden main window cannot."""
        pressed = QKeySequence(event.keyCombination())
        for entry in SHORTCUTS:
            if entry["id"] in ("widget_mode", "show_hide") and pressed == QKeySequence(
                entry["key"]
            ):
                handler = getattr(self.controller.main_window, entry["action"], None)
                return handler if callable(handler) else None
        return None

    def _build_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        # Responsive sections must shrink before yesterday's wide layout can clamp resizing.
        main_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        main_layout.setContentsMargins(0, 0, 0, 0)
        self.surface = QFrame(self)
        self.surface.setObjectName("unified_surface")
        main_layout.addWidget(self.surface)
        surface_layout = QVBoxLayout(self.surface)
        surface_layout.setContentsMargins(14, 10, 14, 8)
        surface_layout.setSpacing(4)

        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("unified_toolbar")
        bar = QHBoxLayout(self.toolbar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(2)
        self.toolbar.installEventFilter(self)
        self.toolbar.setMouseTracking(True)
        self.toolbar.setToolTip(
            t(
                "widget.placement.move_help",
                "빈 상단 영역을 끌어 이동하세요. 우클릭에서 위치·크기를 조정할 수 있습니다.",
            )
        )
        self.toolbar.setCursor(Qt.CursorShape.OpenHandCursor)
        if self.placement_is_locked():
            self.toolbar.setCursor(Qt.CursorShape.ArrowCursor)
        self.restore_btn = self._button(
            t("widget_mode.return_main", "메인 화면으로"), self.controller.return_to_main
        )
        bar.addWidget(self.restore_btn)
        bar.addStretch(1)
        self.pin_btn = self._button(t("widget_mode.pin", "항상 위"), self._toggle_pin)
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        bar.addWidget(self.pin_btn)
        self.customize_btn = self._button(
            t("widget_mode.customize", "꾸미기"), self.open_customization
        )
        bar.addWidget(self.customize_btn)
        self.more_btn = self._button("", self._show_more_menu)
        self.more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        bar.addWidget(self.more_btn)
        surface_layout.addWidget(self.toolbar)

        # Large clock option: a time + date block under the toolbar (moves the window too).
        self.clock_hero = QFrame(self)
        self.clock_hero.setObjectName("unified_clock_hero")
        clock_hero_layout = QVBoxLayout(self.clock_hero)
        clock_hero_layout.setContentsMargins(2, 2, 2, 6)
        clock_hero_layout.setSpacing(0)
        self.clock_big_label = QLabel("", self.clock_hero)
        self.clock_big_label.setObjectName("unified_clock_big")
        self.clock_date_label = QLabel("", self.clock_hero)
        self.clock_date_label.setObjectName("unified_clock_date")
        clock_hero_layout.addWidget(self.clock_big_label)
        clock_hero_layout.addWidget(self.clock_date_label)
        self.clock_hero.installEventFilter(self)
        self.clock_hero.hide()
        surface_layout.addWidget(self.clock_hero)

        self.container = QFrame(self)
        self.container.setObjectName("unified_container")
        self.container_layout = QGridLayout(self.container)

        self.hero = QFrame(self.container)
        self.hero.setObjectName("unified_hero")
        self.hero_layout = QVBoxLayout(self.hero)
        self.hero_layout.setContentsMargins(16, 16, 16, 16)
        self.hero_layout.setSpacing(12)

        self.eyebrow_label = QLabel(t("widget_mode.hero_eyebrow", "FOCUS WIDGET"), self.hero)
        self.eyebrow_label.setObjectName("unified_eyebrow")
        self.hero_layout.addWidget(self.eyebrow_label)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.hero_layout.addLayout(header)

        self.clock_label = QLabel(QTime.currentTime().toString("HH:mm"), self.hero)
        self.clock_label.setObjectName("unified_clock")
        header.addWidget(self.clock_label, 0, Qt.AlignmentFlag.AlignTop)

        date_box = QVBoxLayout()
        date_box.setContentsMargins(0, 2, 0, 0)
        date_box.setSpacing(2)
        self.date_label = QLabel("", self.hero)
        self.date_label.setObjectName("unified_date")
        self.caption_label = QLabel("", self.hero)
        self.caption_label.setObjectName("unified_caption")
        date_box.addWidget(self.date_label)
        date_box.addWidget(self.caption_label)
        header.addLayout(date_box, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.hero_layout.addLayout(actions)

        self.previous_week_btn = self._button("", lambda: self._step_period(-1))
        self.previous_week_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        actions.addWidget(self.previous_week_btn)
        self.date_picker_btn = self._button(
            t("widget_mode.pick_date", "날짜 선택"), self._pick_date
        )
        actions.addWidget(self.date_picker_btn)
        self.next_week_btn = self._button("", lambda: self._step_period(1))
        self.next_week_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        actions.addWidget(self.next_week_btn)
        actions.addStretch(1)

        self.today_btn = QToolButton(self.hero)
        self.today_btn.setObjectName("unified_action_btn")
        self.today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.today_btn.clicked.connect(lambda: self.controller.set_target_date(QDate.currentDate()))
        actions.addWidget(self.today_btn)

        self.add_btn = QToolButton(self.hero)
        self.add_btn.setObjectName("unified_primary_action")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.clicked.connect(self._add_item)

        info_row = QHBoxLayout()
        info_row.setSpacing(6)
        self.hero_layout.addLayout(info_row)

        self.status_chip = QLabel("", self.hero)
        self.status_chip.setObjectName("unified_chip_accent")
        info_row.addWidget(self.status_chip)

        self.count_chip = QLabel("", self.hero)
        self.count_chip.setObjectName("unified_chip")
        info_row.addWidget(self.count_chip)

        self.hint_label = QLabel("", self.hero)
        self.hint_label.setObjectName("unified_hint")
        info_row.addWidget(self.hint_label, 1)

        self.cal_grid = CompactCalendarGrid(self)
        self.cal_grid.dateClicked.connect(self.controller.set_target_date)
        self.cal_grid.titleClicked.connect(self._pick_date)

        self.filter_section = QFrame(self.container)
        self.filter_section.setObjectName("unified_filter_section")
        self.filter_row = QGridLayout(self.filter_section)
        self.filter_row.setContentsMargins(0, 0, 0, 0)
        self.filter_row.setSpacing(6)

        self.filter_choices = QFrame(self.filter_section)
        self.filter_choices.setObjectName("unified_filter_choices")
        filter_choices_row = QHBoxLayout(self.filter_choices)
        filter_choices_row.setContentsMargins(0, 0, 0, 0)
        filter_choices_row.setSpacing(6)

        for mode, label in (
            ("all", t("widget_mode.filter_all", "All")),
            ("schedule", t("widget_mode.filter_schedule", "Schedule")),
            ("work", t("widget_mode.filter_work", "Work")),
            ("directive", t("widget_mode.filter_directive", "지시")),
        ):
            btn = QToolButton(self.filter_choices)
            btn.setObjectName("unified_filter_btn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setText(label)
            btn.setToolTip(label)
            btn.setAccessibleName(label)
            btn.setMinimumWidth(44)
            btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked=False, m=mode: self._set_filter(m))
            filter_choices_row.addWidget(btn, 1)
            self._filter_buttons[mode] = btn

        self.compact_filter_btn = self._button("", lambda: None)
        self.compact_filter_btn.setObjectName("unified_filter_compact")
        self.compact_filter_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.compact_filter_menu = QMenu(self.compact_filter_btn)
        self.compact_filter_btn.setMenu(self.compact_filter_menu)
        for mode, label in (
            ("all", t("widget_mode.filter_all", "전체")),
            ("schedule", t("widget_mode.filter_schedule", "일정")),
            ("work", t("widget_mode.filter_work", "업무")),
            ("directive", t("widget_mode.filter_directive", "지시")),
        ):
            action = self.compact_filter_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, m=mode: self._set_filter(m))
            self._compact_filter_actions[mode] = action

        self.filter_actions = QFrame(self.filter_section)
        self.filter_actions.setObjectName("unified_filter_actions")
        filter_actions_row = QHBoxLayout(self.filter_actions)
        filter_actions_row.setContentsMargins(0, 0, 0, 0)
        filter_actions_row.setSpacing(6)
        filter_actions_row.addStretch(1)
        self.week_toggle_btn = self._button(t("widget_mode.week_toggle", "주간"), self._toggle_week)
        self.week_toggle_btn.setCheckable(True)
        filter_actions_row.addWidget(self.week_toggle_btn)
        filter_actions_row.addWidget(self.add_btn)

        self.filter_row.addWidget(self.filter_choices, 0, 0)
        self.filter_row.addWidget(self.filter_actions, 0, 1)
        self.filter_row.setColumnStretch(0, 1)

        self.agenda_section = QFrame(self.container)
        self.agenda_section.setObjectName("unified_agenda_section")
        self.agenda_layout = QVBoxLayout(self.agenda_section)
        self.agenda_layout.setContentsMargins(0, 0, 0, 0)
        self.agenda_layout.setSpacing(8)

        self.agenda_header = QLabel(t("widget_mode.focus_list", "FOCUS LIST"), self.agenda_section)
        self.agenda_header.setObjectName("unified_section")
        self.agenda_layout.addWidget(self.agenda_header)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("unified_scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setObjectName("unified_scroll_viewport")
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("unified_scroll_content")
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self.scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_layout.setSpacing(8)
        self.scroll_layout.addStretch()
        self.scroll.setWidget(self.scroll_content)
        self.agenda_layout.addWidget(self.scroll, 1)
        self._build_workspace_features()

        surface_layout.addWidget(self.container, 1)
        footer = QHBoxLayout()
        self.footer_layout = footer
        self.completed_btn = self._button(
            t("widget_mode.show_completed", "완료 포함"), self._toggle_completed
        )
        self.completed_btn.setObjectName("unified_footer_toggle")
        self.completed_btn.setCheckable(True)
        self.completed_btn.setToolTip(
            t("widget_mode.show_completed_help", "완료된 업무와 지시·협조도 목록에 표시합니다.")
        )
        self.completed_btn.setAccessibleDescription(self.completed_btn.toolTip())
        self.completed_btn.setChecked(
            str(
                self.controller.main_window.settings.value("widget_mode_show_completed", "false")
            ).lower()
            == "true"
        )
        footer.addWidget(self.completed_btn)
        footer.addStretch(1)
        self.undo_btn = self._button(
            t("widget_mode.undo", "실행 취소"), self.controller.undo_completion
        )
        self.undo_btn.hide()
        footer.addWidget(self.undo_btn)
        footer.addWidget(self.count_chip)
        footer.addWidget(self.clock_label)
        self.size_grip = PlacementSizeGrip(self)
        self.size_grip.setEnabled(not self.placement_is_locked())
        self.size_grip.editStarted.connect(self._begin_placement_edit)
        self.size_grip.editFinished.connect(self._finish_placement_edit)
        self.size_grip.editCanceled.connect(self._cancel_placement_edit)
        footer.addWidget(self.size_grip)
        surface_layout.addLayout(footer)
        # Results and undo take the footer's place instead of adding a row below it.
        self.feedback_label = QLabel(self)
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setObjectName("unified_hint")
        self.feedback_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.feedback_label.hide()
        footer.insertWidget(footer.indexOf(self.undo_btn), self.feedback_label, 1)
        # Time left before the undo offer goes away.
        self.feedback_progress = QFrame(self)
        self.feedback_progress.setObjectName("unified_feedback_progress")
        self.feedback_progress.setFixedHeight(2)
        self.feedback_progress.hide()
        surface_layout.addWidget(self.feedback_progress)
        self._feedback_tick = QTimer(self)
        self._feedback_tick.setInterval(100)
        self._feedback_tick.timeout.connect(self._update_feedback_progress)
        # Reuse existing routes/controls while removing the separate hero/navigation rows.
        # Toolbar: [main] [prev] [date] [next] ... [today] [pin] [customize] [more]
        bar.insertWidget(1, self.previous_week_btn)
        bar.insertWidget(2, self.date_picker_btn)
        bar.insertWidget(3, self.next_week_btn)
        bar.insertWidget(5, self.today_btn)
        self.date_picker_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.date_picker_btn.setMinimumWidth(0)
        self.date_picker_btn.setProperty("datePicker", True)
        self.today_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for button in (
            self.restore_btn,
            self.pin_btn,
            self.customize_btn,
            self.more_btn,
            self.previous_week_btn,
            self.next_week_btn,
            self.today_btn,
        ):
            button.setProperty("compactControl", True)
        self.date_label.hide()
        self._apply_button_help()
        # Leave empty toolbar space to grab: the date button no longer takes it all.
        self.date_picker_btn.setMaximumWidth(240)
        self._build_edge_handles()
        self.apply_selected_layout(resize_to_layout=True)
        self.apply_theme()
        self._sync_filter_buttons()
        self._apply_filter_responsive_layout()
        self._update_toolbar_labels()
        self._update_tab_order()

    def _build_workspace_features(self):
        from calendar_app.presentation.widgets.widget_workspace_ui import WorkspaceOverview

        self.workspace_overview = WorkspaceOverview(self)
        self.workspace_overview.hide()
        self.hero_layout.addWidget(self.workspace_overview)
        self.search_input = QLineEdit(self.agenda_section)
        self.search_input.setObjectName("workspace_search")
        self.search_input.setPlaceholderText(
            t("widget_workspace.search", "선택한 날짜에서 검색 · Ctrl+F")
        )
        self.search_input.setAccessibleName(
            t("widget_workspace.search_name", "선택한 날짜의 항목 검색")
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.hide()
        self.agenda_layout.insertWidget(0, self.search_input)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(lambda: self.update_agenda(self._last_items))
        self.search_input.textChanged.connect(self._workspace_search_changed)

    def _workspace_search_changed(self, text):
        if text.strip():
            self._search_timer.start()
        else:
            self._search_timer.stop()
            self.update_agenda(self._last_items)

    def _configure_workspace(self, spec, *, free=False):
        from calendar_app.presentation.widgets.widget_workspace_ui import WorkspaceBoard

        board = not free and spec.presentation == "board"
        if board != self._workspace_board_active:
            self._last_render_key = None
        self._workspace_board_active = board
        display = read_layout_display(self.controller.main_window.settings, spec)
        # Board columns already show 일정 · 업무 · 지시 with their counts, so the
        # count cards and the filter tabs would repeat them.
        self.workspace_overview.setVisible(not free and not board and display.show_overview)
        self.search_input.setVisible(not free and display.search_pinned)
        if board and self._workspace_board is None:
            self._workspace_board = WorkspaceBoard(self)
            self.agenda_layout.addWidget(self._workspace_board, 1)
        self.scroll.setVisible(not board)
        if self._workspace_board is not None:
            self._workspace_board.setVisible(board)
        self._filter_layout_signature = None
        if board and self._active_filter != "all":
            self._active_filter = "all"
            self._sync_filter_buttons()

    def _button(self, text, callback):
        button = QToolButton(self)
        button.setObjectName("unified_action_btn")
        button.setText(text)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setToolTip(text)
        button.setAccessibleName(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumHeight(32)
        button.clicked.connect(callback)
        return button

    def _period_is_month(self) -> bool:
        return not self.cal_grid.isHidden() and self.cal_grid.display_mode == "month"

    def _step_period(self, delta: int) -> None:
        """Move by the period the calendar shows: a month in month view, else a week."""
        current = self.controller._current_date()
        if self._period_is_month():
            target = current.addMonths(int(delta))
        else:
            target = current.addDays(7 * int(delta))
        self.controller.set_target_date(target)

    def _sync_period_buttons(self) -> None:
        if self._period_is_month():
            previous = t("widget_mode.month_prev", "이전 달")
            following = t("widget_mode.month_next", "다음 달")
        else:
            previous = t("widget_mode.previous_week", "이전 주")
            following = t("widget_mode.next_week", "다음 주")
        for button, label in ((self.previous_week_btn, previous), (self.next_week_btn, following)):
            button.setToolTip(label)
            button.setAccessibleName(label)

    def _apply_button_help(self) -> None:
        """Icon buttons keep a short accessible name and a tooltip that says what they do."""
        widget_key = next(
            (entry["key"] for entry in SHORTCUTS if entry["id"] == "widget_mode"), "F12"
        )
        helps = (
            (
                self.restore_btn,
                t("widget_mode.return_main", "메인 화면으로"),
                t("widget_mode.return_main_help", "메인 화면으로 돌아갑니다 ({key})").format(
                    key=widget_key
                ),
            ),
            (
                self.pin_btn,
                t("widget_mode.pin", "항상 위"),
                t("widget_mode.pin_help", "다른 창보다 항상 위에 표시합니다"),
            ),
            (
                self.customize_btn,
                t("widget_mode.customize", "꾸미기"),
                t("widget_mode.customize_help", "배치·표면 모양·시계·글꼴을 바꿉니다"),
            ),
            (
                self.more_btn,
                t("widget_mode.more", "더 보기"),
                t(
                    "widget_mode.more_help",
                    "날짜 이동·업무 관리·창 위치와 모니터 설정 (창을 오른쪽 클릭해도 열립니다)",
                ),
            ),
            (
                self.date_picker_btn,
                t("widget_mode.pick_date", "날짜 선택"),
                t(
                    "widget_mode.pick_date_help",
                    "날짜를 고릅니다. 제목을 누르면 연도·월을 바로 선택합니다",
                ),
            ),
            (
                self.today_btn,
                t("widget_mode.today", "오늘"),
                t("widget_mode.today_help", "오늘 날짜로 돌아갑니다"),
            ),
            (
                self.undo_btn,
                t("widget_mode.undo", "실행 취소"),
                t("widget_mode.undo_help", "방금 바꾼 완료 상태를 되돌립니다"),
            ),
        )
        for button, name, help_text in helps:
            button.setAccessibleName(name)
            button.setAccessibleDescription(help_text)
            # The tooltip names an icon-only button first, then says what it does.
            button.setToolTip(f"{name} — {help_text}")
        self._sync_period_buttons()

    def _toggle_pin(self):
        self.controller.set_always_top(self.pin_btn.isChecked())

    def _toggle_week(self):
        if self._free_layout_active:
            from calendar_app.presentation.widgets.widget_free_layout import read_free_layout

            data = read_free_layout(self.controller.main_window.settings)
            for block in data["blocks"]:
                if block["id"] == "calendar":
                    block["enabled"] = self.week_toggle_btn.isChecked()
            self.controller.apply_free_layout(data)
            return
        self.controller._save_geometry()
        self.controller._restoring_geometry = True
        try:
            write_widget_calendar_visibility(
                self.controller.main_window.settings,
                self._active_layout_id or "stacked",
                self.week_toggle_btn.isChecked(),
            )
            self.apply_selected_layout(force=True)
        finally:
            self.controller._restoring_geometry = False
        self.controller._restore_geometry(preserve_position_if_new=True)

    def set_density(self, key):
        if key not in {density.key for density in DENSITIES}:
            return
        self.controller.main_window.settings.setValue(DENSITY_KEY, key)
        self.apply_selected_layout(force=True)
        self.apply_theme()

    def _toggle_completed(self):
        self.controller.main_window.settings.setValue(
            "widget_mode_show_completed", self.completed_btn.isChecked()
        )
        self.controller.force_refresh()

    def _add_item(self):
        if self._active_filter == "work":
            self.controller._open_task_dialog("", default_task_type="routine")
        elif self._active_filter == "schedule":
            self.controller.open_quick_add_dialog()
        elif self._active_filter == "directive":
            self.controller._open_directive_dialog()
        else:
            menu = QMenu(self)
            for kind, label in (
                ("schedule", t("widget_mode.action_add_schedule", "일정 추가")),
                ("routine", t("widget_mode.add_work", "업무 추가")),
                ("directive", t("widget_mode.add_directive", "지시·협조 추가")),
            ):
                menu.addAction(
                    label,
                    lambda selected=kind: (
                        self.controller._open_task_dialog("", default_task_type=selected)
                        if selected != "directive"
                        else self.controller._open_directive_dialog()
                    ),
                )
            menu.addSeparator()
            menu.addAction(
                t("menu.directive_status", "지시·협조 관리"),
                lambda: self.controller.open_work_management("directive"),
            )
            menu.addAction(
                t("menu.work_management", "전체 업무 관리"),
                lambda: self.controller.open_work_management("schedule"),
            )
            menu.exec(self.add_btn.mapToGlobal(self.add_btn.rect().bottomLeft()))

    def _pick_date(self, anchor=None):
        """Open the year/month/day picker under the date button (or ``anchor``)."""
        from calendar_app.presentation.widgets.widget_date_picker import WidgetDatePickerPopup

        # Button signals pass their ``checked`` flag here; only a widget is an anchor.
        if not isinstance(anchor, QWidget) or not anchor.isVisible():
            anchor = self.date_picker_btn if self.date_picker_btn.isVisible() else self.toolbar
        popup = WidgetDatePickerPopup(
            self.controller._current_date(), _widget_theme_tokens(self.controller.main_window), self
        )
        popup.setFont(self.font())
        popup.dateSelected.connect(self.controller.set_target_date)
        self._date_picker_popup = popup
        popup.popup_below(anchor)
        return popup

    def open_customization(self):
        from calendar_app.presentation.dialogs.widget_customization_dialog import (
            WidgetCustomizationDialog,
        )

        dialog = WidgetCustomizationDialog(self.controller, self)
        dialog.exec()
        dialog.deleteLater()

    def _show_more_menu(self):
        self._open_menu(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    def eventFilter(self, watched, event):
        if watched is self.toolbar or watched is self.clock_hero:
            if self.placement_is_locked():
                return super().eventFilter(watched, event)
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._drag_offset = event.globalPosition().toPoint() - self.pos()
                self._placement_press_global = event.globalPosition().toPoint()
                self._placement_drag_active = False
                self._begin_placement_edit()
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
                if not event.buttons() & Qt.MouseButton.LeftButton:
                    self._cancel_placement_edit()
                    return True
                if not self._placement_drag_active:
                    if not drag_distance_reached(
                        self._placement_press_global, event.globalPosition().toPoint()
                    ):
                        return True
                    self._placement_drag_active = True
                    self.toolbar.setCursor(Qt.CursorShape.ClosedHandCursor)
                    # Let the OS move the window. Qt's logical coordinates are not
                    # continuous between monitors with different scaling, so moving
                    # to "cursor - offset" made the window jump and flip DPI on every
                    # mouse event near the boundary (stalls and size creep).
                    if self._try_start_system_move():
                        self._system_move_active = True
                        self._system_move_alt = bool(
                            event.modifiers() & Qt.KeyboardModifier.AltModifier
                        )
                        self._drag_offset = None
                        return True
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            if (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
                and self._system_move_active
            ):
                self._complete_placement_move(
                    snap=not event.modifiers() & Qt.KeyboardModifier.AltModifier
                )
                return True
            if (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
                and self._drag_offset is not None
            ):
                self._drag_offset = None
                if self._placement_drag_active:
                    self._complete_placement_move(
                        snap=not event.modifiers() & Qt.KeyboardModifier.AltModifier
                    )
                else:
                    self._placement_origin = None
                self.toolbar.setCursor(Qt.CursorShape.OpenHandCursor)
                self._placement_drag_active = False
                return True
        return super().eventFilter(watched, event)

    def _build_edge_handles(self) -> None:
        edges = (
            Qt.Edge.LeftEdge,
            Qt.Edge.RightEdge,
            Qt.Edge.TopEdge,
            Qt.Edge.BottomEdge,
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
            Qt.Edge.RightEdge | Qt.Edge.TopEdge,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
        )
        self._edge_handles = [_EdgeResizeHandle(self, edge) for edge in edges]
        self._layout_edge_handles()
        self._sync_edge_handles()

    def _layout_edge_handles(self) -> None:
        size = _EdgeResizeHandle.THICKNESS
        corner = size * 2
        width, height = self.width(), self.height()
        for handle in self._edge_handles:
            edges = handle.edges
            left = bool(edges & Qt.Edge.LeftEdge)
            right = bool(edges & Qt.Edge.RightEdge)
            top = bool(edges & Qt.Edge.TopEdge)
            bottom = bool(edges & Qt.Edge.BottomEdge)
            if (left or right) and (top or bottom):
                x = 0 if left else width - corner
                y = 0 if top else height - corner
                handle.setGeometry(x, y, corner, corner)
            elif left or right:
                handle.setGeometry(0 if left else width - size, corner, size, height - corner * 2)
            else:
                handle.setGeometry(corner, 0 if top else height - size, width - corner * 2, size)
            handle.raise_()

    def _sync_edge_handles(self) -> None:
        locked = self.placement_is_locked()
        for handle in self._edge_handles:
            handle.setVisible(not locked)

    def _try_start_system_resize(self, edges) -> bool:
        try:
            handle = self.windowHandle()
            started = handle is not None and bool(handle.startSystemResize(edges))
        except RuntimeError:
            return False
        if started:
            self._system_resize_active = True
        return started

    def _try_start_system_move(self) -> bool:
        try:
            handle = self.windowHandle()
            return handle is not None and bool(handle.startSystemMove())
        except RuntimeError:
            # The native handle can disappear; keep the logical-coordinate fallback.
            return False

    def nativeEvent(self, event_type, message):
        if (self._system_move_active or self._system_resize_active) and sys.platform == "win32":
            with contextlib.suppress(Exception):
                if bytes(event_type) == b"windows_generic_MSG":
                    import ctypes.wintypes

                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message == _WM_EXITSIZEMOVE:
                        # Finish after Windows has fully left its move loop.
                        QTimer.singleShot(0, self._complete_system_move)
        # QWidget's default declines every message. Calling super() here crashes
        # PyQt6 6.12 with an access violation, so return the default directly.
        return False, 0

    def _complete_system_move(self) -> None:
        if self._system_move_active:
            self._complete_placement_move(snap=not self._system_move_alt)
        elif self._system_resize_active:
            self._system_resize_active = False
            self._finish_placement_edit()

    def _complete_placement_move(self, *, snap: bool) -> None:
        """Settle a toolbar move: keep size, fit the destination screen, snap, save."""
        self._system_move_active = False
        self._system_move_alt = False
        self._drag_offset = None
        self._placement_drag_active = False
        self.toolbar.setCursor(Qt.CursorShape.OpenHandCursor)
        state = self._placement_origin
        screen = QApplication.screenAt(self.frameGeometry().center()) or self.screen()
        if screen is not None:
            area = screen.availableGeometry()
            rect = QRect(self.geometry())
            if state is not None and state[0] == self.active_layout_id():
                # Moving never resizes. A DPI hop can round the size by a pixel
                # each way; restore the size the drag started with.
                rect.setSize(state[1].size())
            rect = clamp_rect(rect, area)
            if snap and self.controller.main_window.settings.value(
                "widget_mode_snap_enabled", True, type=bool
            ):
                for value in (area.left(), area.right() - rect.width() + 1):
                    if abs(value - rect.x()) <= 12:
                        rect.moveLeft(value)
                        break
                for value in (area.top(), area.bottom() - rect.height() + 1):
                    if abs(value - rect.y()) <= 12:
                        rect.moveTop(value)
                        break
            if rect != self.geometry():
                self.setGeometry(rect)
        self._finish_placement_edit()

    def placement_is_locked(self):
        return self.controller.main_window.settings.value(
            "widget_mode_placement_locked", False, type=bool
        )

    def _set_placement_locked(self, locked):
        self._cancel_placement_edit()
        self.controller.main_window.settings.setValue("widget_mode_placement_locked", bool(locked))
        self.size_grip.setEnabled(not locked)
        self._sync_edge_handles()
        self.toolbar.setCursor(
            Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.OpenHandCursor
        )

    def _begin_placement_edit(self):
        self._placement_origin = (self.active_layout_id(), QRect(self.geometry()))

    def _finish_placement_edit(self):
        state = self._placement_origin
        self._placement_origin = None
        if state is not None and state[1] != self.geometry():
            # The user placed the window: this screen is now its home.
            self.controller._displaced_home = None
            self._last_placement = state
            self.controller.save_position(self.pos())
            self.controller.save_size(self.size())

    def _cancel_placement_edit(self):
        state = self._placement_origin
        self._placement_origin = None
        self._drag_offset = None
        self._placement_drag_active = False
        self._system_move_active = False
        self._system_move_alt = False
        self._system_resize_active = False
        self.toolbar.setCursor(Qt.CursorShape.OpenHandCursor)
        self.size_grip.cancel_edit()
        if (
            state is not None
            and state[0] == self.active_layout_id()
            and state[1] != self.geometry()
        ):
            self.setGeometry(state[1])
            self.controller.save_position(self.pos())
            self.controller.save_size(self.size())

    def _undo_placement(self):
        state = self._last_placement
        self._last_placement = None
        if state is not None and state[0] == self.active_layout_id():
            self.setGeometry(state[1])
            self.controller.save_position(self.pos())
            self.controller.save_size(self.size())

    def _open_placement_dialog(self):
        settings = self.controller.main_window.settings
        dialog = WidgetPlacementDialog(
            self,
            locked=self.placement_is_locked(),
            snap=settings.value("widget_mode_snap_enabled", True, type=bool),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._begin_placement_edit()
            self.setGeometry(dialog.placement_rect())
            self._finish_placement_edit()
            self._set_placement_locked(dialog.lock.isChecked())
            settings.setValue("widget_mode_snap_enabled", dialog.snap.isChecked())
        dialog.deleteLater()

    def keyPressEvent(self, event):
        handler = self._main_window_key_handler(event)
        if handler is not None:
            handler()
            event.accept()
            return
        if (
            not self._free_layout_active
            and event.key() == Qt.Key.Key_F
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.search_input.show()
            self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.search_input.selectAll()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._placement_origin is not None:
            self._cancel_placement_edit()
            event.accept()
            return
        super().keyPressEvent(event)

    def active_layout_id(self) -> str:
        return "free" if self._free_layout_active else self._active_layout_id

    def apply_selected_layout(self, *, resize_to_layout: bool = False, force: bool = False) -> None:
        settings = self.controller.main_window.settings
        layout_spec = get_widget_mode_layout(read_widget_mode_layout_id(settings))
        from calendar_app.presentation.widgets.widget_free_layout import (
            FREE_LAYOUT_MODE_KEY,
            read_free_layout,
        )

        if str(settings.value(FREE_LAYOUT_MODE_KEY, "preset")) == "free":
            self._configure_workspace(layout_spec, free=True)
            self._apply_free_layout(read_free_layout(settings, preset_id=layout_spec.layout_id))
            return
        if self._free_runtime is not None:
            self._free_runtime.detach_existing()
            self.container_layout.removeWidget(self._free_runtime)
            self._free_runtime.deleteLater()
            self._free_runtime = None
            self._free_layout_active = False
            force = True
        if self._active_layout_id == layout_spec.layout_id and not force:
            return

        sections = {
            "hero": self.hero,
            "calendar": self.cal_grid,
            "filters": self.filter_section,
            "agenda": self.agenda_section,
        }
        for section in sections.values():
            self.container_layout.removeWidget(section)
            section.setVisible(False)
        for index in range(8):
            self.container_layout.setRowStretch(index, 0)
            self.container_layout.setColumnStretch(index, 0)

        self.container_layout.setContentsMargins(0, 4, 0, 4)
        self.container_layout.setHorizontalSpacing(min(10, layout_spec.spacing))
        self.container_layout.setVerticalSpacing(min(8, layout_spec.spacing))
        # Keep saved layout identity; only its presentation adapts to narrow windows.
        target_width = (
            self.controller.saved_size_for_layout(layout_spec).width()
            if resize_to_layout
            else self.width()
        )
        compact = widget_layout_is_compact(layout_spec, target_width)
        self._configure_workspace(layout_spec)
        calendar_supported = any(
            section == "calendar" for section, *_placement in layout_spec.placements
        )
        calendar_visible = calendar_supported and read_widget_calendar_visibility(
            settings, layout_spec.layout_id
        )
        calendar_collapsed = calendar_supported and not calendar_visible
        if calendar_collapsed:
            placements = (
                ("hero", 0, 0, 1, 1),
                ("filters", 1, 0, 1, 1),
                ("agenda", 2, 0, 1, 1),
            )
        else:
            placements = (
                get_widget_mode_layout("stacked").placements if compact else layout_spec.placements
            )
        self._compact_layout = compact
        for section_name, row, column, row_span, column_span in placements:
            section = sections[section_name]
            self.container_layout.addWidget(section, row, column, row_span, column_span)
            section.setVisible(True)
        active_row_stretches = (
            ((2, 1),) if calendar_collapsed else ((3, 1),) if compact else layout_spec.row_stretches
        )
        active_column_stretches = (
            ((0, 1),) if calendar_collapsed or compact else layout_spec.column_stretches
        )
        for row, stretch in active_row_stretches:
            self.container_layout.setRowStretch(row, stretch)
        for column, stretch in active_column_stretches:
            self.container_layout.setColumnStretch(column, stretch)

        self.hero_layout.setContentsMargins(0, 8, 0, 8)
        self.hero_layout.setSpacing(6)
        self.filter_row.setContentsMargins(0, 4, 0, 4)
        self.filter_row.setSpacing(layout_spec.filter_spacing)
        self.agenda_layout.setContentsMargins(0, 8, 0, 0)
        self.agenda_layout.setSpacing(layout_spec.agenda_spacing)
        self.scroll_layout.setSpacing(read_widget_density(settings).row_spacing)
        self.cal_grid.apply_layout_metrics(
            cell_size=layout_spec.calendar_cell_size,
            spacing=layout_spec.calendar_spacing,
            margins=layout_spec.calendar_margins,
        )
        display = read_layout_display(settings, layout_spec)
        calendar_mode = widget_layout_calendar_mode(layout_spec, target_width, display)
        self.cal_grid.set_display_mode(calendar_mode)
        if not calendar_visible:
            self.cal_grid.hide()
        self._sync_period_buttons()
        self.week_toggle_btn.setChecked(calendar_visible)
        self.week_toggle_btn.setVisible(calendar_supported)
        calendar_action = (
            t("widget_mode.calendar_collapse", "달력 접기")
            if calendar_visible
            else t("widget_mode.calendar_expand", "달력 펼치기")
        )
        self.week_toggle_btn.setText(calendar_action)
        self.week_toggle_btn.setToolTip(calendar_action)
        self.week_toggle_btn.setAccessibleName(calendar_action)
        self.eyebrow_label.setVisible(
            layout_spec.show_eyebrow and layout_spec.layout_id.startswith("user_layout_")
        )
        self.status_chip.hide()
        self._clock_options = read_clock_options(settings)
        show_clock = str(settings.value("widget_mode_show_clock", "true")).lower() == "true"
        self.clock_label.setVisible(show_clock and not self._clock_options.large)
        self.clock_hero.setVisible(show_clock and self._clock_options.large)
        self.update_time()
        self.hint_label.setVisible(
            str(settings.value("widget_mode_show_hint", "false")).lower() == "true"
        )
        self.caption_label.hide()
        self.hero.setVisible(
            not self.eyebrow_label.isHidden()
            or not self.hint_label.isHidden()
            or display.show_overview
        )

        self._active_layout_id = layout_spec.layout_id
        self._last_render_key = None
        self.container.setProperty("widgetLayout", layout_spec.layout_id)
        if resize_to_layout:
            self.resize(self.controller.saved_size_for_layout(layout_spec))
        self.container.updateGeometry()
        self.updateGeometry()
        self._apply_filter_responsive_layout(self._responsive_filter_width())
        self._update_tab_order()

    def _apply_free_layout(self, data):
        from calendar_app.presentation.widgets.widget_free_layout_runtime import FreeLayoutCanvas

        if self._free_runtime is None:
            for section in (self.hero, self.cal_grid, self.filter_section, self.agenda_section):
                self.container_layout.removeWidget(section)
                section.hide()
            self.footer_layout.removeWidget(self.clock_label)
            self.clock_hero.hide()
            for index in range(8):
                self.container_layout.setRowStretch(index, 0)
                self.container_layout.setColumnStretch(index, 0)
            self.container_layout.setContentsMargins(0, 0, 0, 0)
            self._free_runtime = FreeLayoutCanvas(self)
            self.container_layout.addWidget(self._free_runtime, 0, 0)
            self.container_layout.setRowStretch(0, 1)
            self.container_layout.setColumnStretch(0, 1)
        self._free_layout_active = True
        self._free_runtime.show()
        self._free_runtime.apply_data(data)
        calendar_layout = get_widget_mode_layout(
            read_widget_mode_layout_id(self.controller.main_window.settings)
        )
        self.cal_grid.apply_layout_metrics(
            cell_size=calendar_layout.calendar_cell_size,
            spacing=calendar_layout.calendar_spacing,
            margins=calendar_layout.calendar_margins,
        )
        self.cal_grid.set_display_mode(data.get("calendar_mode", "week"))
        self.filter_section.setAccessibleName(
            t("widget_mode.free_filter_heading", "통합 목록 필터")
        )
        self._compact_layout = False
        calendar_visible = "calendar" in self._free_runtime.enabled_block_ids()
        self.week_toggle_btn.setChecked(calendar_visible)
        self.week_toggle_btn.show()
        action = (
            t("widget_mode.calendar_collapse", "달력 접기")
            if calendar_visible
            else t("widget_mode.calendar_expand", "달력 펼치기")
        )
        self.week_toggle_btn.setText(action)
        self.week_toggle_btn.setToolTip(action)
        self.week_toggle_btn.setAccessibleName(action)
        self._last_render_key = None
        self.update_agenda(self._last_items)
        self._update_tab_order()

    def apply_skin_layout(self, *, resize_to_layout: bool = False, force: bool = False) -> None:
        """Compatibility shim for callers from the initial combined skin/layout rollout."""
        self.apply_selected_layout(resize_to_layout=resize_to_layout, force=force)

    def apply_theme(self) -> None:
        from calendar_app.presentation.widgets.widget_workspace_styles import workspace_styles

        tokens = _widget_theme_tokens(self.controller.main_window)
        # Completion checkboxes paint from these; stored before the early return so
        # every apply_theme (show, refresh_data, refresh_theme) keeps them current.
        self.controller._theme_tokens = tokens
        settings = self.controller.main_window.settings
        workspace_surface = get_widget_mode_surface(read_widget_mode_surface(settings))
        opacities = (
            (100, 100)
            if tokens.get("_main_theme_linked") == "true"
            else read_widget_opacities(settings)
        )
        family = str(settings.value("widget_mode_font_family", QApplication.font().family()))
        try:
            weight = int(settings.value("widget_mode_font_weight", 500))
        except (TypeError, ValueError, OverflowError):
            weight = 500
        weight = weight if weight in {400, 500, 600, 700} else 500
        typography = read_widget_typography(settings)
        signature = (
            tuple(sorted(tokens.items())),
            family,
            weight,
            typography,
            read_widget_density(settings).key,
            workspace_surface.key,
            opacities,
        )
        if signature == self._style_signature:
            return
        self._style_signature = signature
        base_font = QFont(family, int(round(typography.body)))
        self.setFont(base_font)
        css_family = (
            family.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")
        )
        self.setStyleSheet(
            apply_widget_opacity(
                _unified_widget_stylesheet(tokens)
                + f"""
            QWidget {{ font-family: "{css_family}"; }}
            QFrame#unified_surface {{ background: {tokens["panel_bg"]};
                border: 1px solid {tokens["panel_border_soft"]};
                border-radius: {int_token(tokens, "widget_surface_radius", 10)}px; }}
            QFrame#unified_toolbar, QFrame#unified_container, QFrame#unified_hero {{
                background: transparent; border: none; border-radius: 0; }}
            QFrame#unified_container[widgetLayout] QFrame#unified_agenda_section,
            QFrame#unified_container[widgetLayout] QFrame#unified_filter_section,
            QFrame#unified_container[widgetLayout] QWidget#unified_calendar_section {{
                background: transparent; border: none; border-radius: 0; }}
            QLabel#unified_eyebrow {{ font-size: {typography.secondary:.1f}pt; }}
            QLabel#unified_date {{ font-size: {typography.date:.1f}pt; }}
            QLabel#unified_caption, QLabel#unified_hint,
            QLabel#unified_chip, QLabel#unified_chip_accent {{
                font-size: {typography.secondary:.1f}pt; }}
            QLabel#unified_section {{ letter-spacing: 0; font-size: {typography.section:.1f}pt; font-weight: 600;
                color: {tokens["text_secondary"]}; }}
            QLabel#unified_clock {{ font-size: {typography.control:.1f}pt; font-weight: 500; letter-spacing: 0; }}
            QFrame#unified_clock_hero {{ background: transparent; border: none; }}
            QLabel#unified_clock_big {{ color: {tokens["text_primary"]}; background: transparent;
                font-size: {max(22.0, typography.date * 2.4):.1f}pt; font-weight: 600; letter-spacing: 0; }}
            QLabel#unified_clock_date {{ color: {tokens["text_secondary"]}; background: transparent;
                font-size: {typography.secondary:.1f}pt; }}
            QLabel#unified_empty {{ font-size: {typography.body:.1f}pt; }}
            QToolButton#unified_action_btn, QToolButton#unified_filter_btn,
            QToolButton#unified_filter_compact, QToolButton#unified_footer_toggle,
            QToolButton#unified_primary_action {{ border-radius: 7px; letter-spacing: 0;
                font-size: {typography.control:.1f}pt; font-weight: 500; }}
            QToolButton#unified_action_btn {{ background: transparent; border: 1px solid transparent; }}
            QToolButton#unified_action_btn:hover {{ background: {tokens["section_bg"]}; }}
            QToolButton#unified_primary_action:hover,
            QToolButton#unified_primary_action:pressed {{
                color: {tokens["text_primary"]};
                background: {tokens.get("button_primary_hover_bg", tokens["section_bg_alt"])};
                border: 1px solid {tokens.get("button_primary_hover_border", tokens["accent"])}; }}
            QFrame#agenda_item_task, QFrame#agenda_item_schedule {{
                background: {tokens["card_bg"]}; border: 1px solid {tokens["card_border"]};
                border-radius: {int_token(tokens, "widget_entry_radius", 8)}px; }}
            QPushButton#agenda_item_title {{ color: {tokens["text_primary"]}; text-align: left;
                background: transparent; border: none; padding: 0; font-size: {typography.title:.1f}pt; font-weight: {weight}; }}
            QLabel#agenda_item_title {{ font-size: {typography.title:.1f}pt; font-weight: {weight}; }}
            QLabel#agenda_item_time {{ background: transparent; border: none; padding: 0;
                color: {tokens["text_secondary"]}; font-size: {typography.secondary:.1f}pt; }}
            QLabel#agenda_item_status {{ font-size: {typography.secondary:.1f}pt; }}
            QFrame[completed="true"] QPushButton#agenda_item_title {{ color: {tokens["text_secondary"]}; text-decoration: line-through; }}
            QPushButton#agenda_item_title:hover {{ color: {tokens["accent"]}; }}
            QToolButton#agenda_item_more {{ color: {tokens["text_secondary"]}; background: transparent;
                border: 1px solid transparent; border-radius: 6px; font-size: {typography.control:.1f}pt; }}
            QToolButton#agenda_item_more:hover, QToolButton#agenda_item_more:focus {{
                color: {tokens["text_primary"]}; background: {tokens["section_bg_alt"]};
                border: 1px solid {tokens["hero_border"]}; }}
            QToolButton:focus, QPushButton#agenda_item_title:focus {{ border: 2px solid {tokens["accent"]}; }}
            QToolButton#unified_action_btn {{ padding: 4px 8px; }}
            QToolButton[compactControl="true"] {{ padding: 2px; }}
            QToolButton#unified_action_btn[datePicker="true"] {{
                color: {tokens["text_primary"]}; background: {tokens["section_bg"]};
                border: 1px solid {tokens["panel_border"]}; text-align: left;
                padding: 4px 10px; font-size: {typography.date:.1f}pt; font-weight: 600; }}
            QToolButton#unified_action_btn:checked {{ border: 2px solid {tokens["accent"]}; color: {tokens["text_primary"]}; }}
            QCheckBox {{ color: {tokens["text_primary"]}; }}
            QCheckBox#agenda_complete {{ background: transparent; border: none; }}
            QCheckBox::indicator {{ width: 20px; height: 20px; }}
        """
                + workspace_styles(tokens, workspace_surface),
                *opacities,
            )
        )
        color = tokens.get("text_primary", "#ffffff")
        # tokens already holds every key menu_stylesheet reads.
        menu_qss = menu_stylesheet(tokens)
        secondary = tokens.get("text_secondary", color)
        rtl = self.isRightToLeft()
        for button, key, tint in (
            (self.customize_btn, ICON.DISPLAY_STYLE, color),
            (self.restore_btn, ICON.CALENDAR, color),
            (self.pin_btn, ICON.ALWAYS_ON_TOP, color),
            (self.more_btn, ICON.MORE, color),
            (self.date_picker_btn, ICON.VIEW_MONTHLY, secondary),
            (self.today_btn, ICON.GOTO_TODAY, color),
            (self.previous_week_btn, ICON.NAV_NEXT if rtl else ICON.NAV_PREV, color),
            (self.next_week_btn, ICON.NAV_PREV if rtl else ICON.NAV_NEXT, color),
            (self.week_toggle_btn, ICON.VIEW_CALENDAR, color),
            (self.completed_btn, ICON.STATUS_COMPLETED, secondary),
            (self.undo_btn, ICON.UNDO, color),
        ):
            button.setIcon(_ic(key, color=tint))
            button.setIconSize(QSize(16, 16))
        # The palette glyph is cropped at 16px; it keeps its own size.
        self.customize_btn.setIconSize(QSize(18, 18))
        for button in (self.more_btn, self.previous_week_btn, self.next_week_btn):
            button.setFixedWidth(32)
        self._update_toolbar_labels()
        self.compact_filter_menu.setStyleSheet(menu_qss)
        self.setWindowOpacity(1.0)
        self.cal_grid.set_theme_tokens(
            tokens,
            opacities=opacities,
            font_size=typography.calendar,
        )
        self.cal_grid.update_grid(self.controller._current_date())
        self._last_render_key = None
        self._refresh_locale_texts()

    def _filter_counts_from(self, items) -> dict[str, int]:
        counts = {"all": 0, "schedule": 0, "work": 0, "directive": 0}
        for item in items:
            if item.get("is_section"):
                continue
            counts["all"] += 1
            if _safe_text(item.get("source")) == "directive":
                counts["directive"] += 1
            elif _safe_text(item.get("item_kind")).lower() == "schedule":
                counts["schedule"] += 1
            else:
                counts["work"] += 1
        return counts

    def _sync_filter_buttons(self) -> None:
        labels = self._filter_labels()
        counts = getattr(self, "_filter_counts", None)
        for mode, btn in self._filter_buttons.items():
            btn.setChecked(mode == self._active_filter)
            # Each tab carries its own count, replacing separate count cards.
            text = labels[mode] if counts is None else f"{labels[mode]} {counts[mode]}"
            btn.setText(text)
            btn.setToolTip(text)
            btn.setAccessibleName(text)
            btn.setProperty("emptyFilter", counts is not None and counts[mode] == 0)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        for mode, action in self._compact_filter_actions.items():
            action.setText(labels[mode])
            action.setChecked(mode == self._active_filter)
        compact_label = labels.get(self._active_filter, labels["all"])
        self.compact_filter_btn.setText(compact_label)
        self.compact_filter_btn.setToolTip(compact_label)
        self.compact_filter_btn.setAccessibleName(compact_label)
        text = (
            t("widget_mode.add_work", "업무 추가")
            if self._active_filter == "work"
            else t("widget_mode.add_directive", "지시·협조 추가")
            if self._active_filter == "directive"
            else t("widget_mode.action_add_schedule", "일정 추가")
            if self._active_filter == "schedule"
            else t("widget_mode.add_any", "+ 추가")
        )
        self.add_btn.setText(text)
        self.add_btn.setToolTip(text)
        self.add_btn.setAccessibleName(text)
        self._apply_filter_responsive_layout(self._responsive_filter_width())

    def _update_toolbar_labels(self) -> None:
        """Measure real translated labels before exposing the wider toolbar."""
        buttons = (self.restore_btn, self.customize_btn, self.pin_btn, self.today_btn)
        label_widths = [
            button.fontMetrics().horizontalAdvance(button.text()) + 40 for button in buttons
        ]
        short_label = getattr(self, "_date_label_short", "") or self.date_picker_btn.text()
        date_width = max(
            110,
            self.date_picker_btn.fontMetrics().horizontalAdvance(short_label) + 38,
        )
        # +64 for the previous/next icon buttons beside the date.
        required = sum(label_widths) + date_width + 70 + 64
        wide = self.width() >= max(560, required)
        for button, label_width in zip(buttons, label_widths, strict=True):
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
                if wide
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )
            button.setMinimumWidth(32)
            button.setMaximumWidth(label_width if wide else 32)
        self._fit_toolbar_date(wide, date_width)

    # Icon buttons that leave the toolbar first when the date would not fit;
    # the 더 보기 menu offers them instead (_add_toolbar_overflow_actions).
    def _toolbar_overflow_order(self):
        return (self.customize_btn, self.restore_btn, self.pin_btn, self.today_btn)

    def _fit_toolbar_date(self, wide: bool, date_width: int) -> None:
        """Keep the whole date readable: move icon buttons into 더 보기 instead."""
        movable = self._toolbar_overflow_order()
        hidden: list[QToolButton] = []
        short = getattr(self, "_date_label_short", "") or self.date_picker_btn.text()
        long = getattr(self, "_date_label_long", "") or short
        metrics = self.date_picker_btn.fontMetrics()
        long_width = max(date_width, metrics.horizontalAdvance(long) + 38)
        use_long = wide
        if not wide:
            available = self.toolbar.width() or self.width()
            spacing = self.toolbar.layout().spacing() if self.toolbar.layout() else 2
            # 꾸미기 and 메인 화면으로 live in 더 보기 below the wide toolbar.
            hidden = [self.customize_btn, self.restore_btn]
            # prev, next and 더 보기 always stay; every button also takes a spacing.
            fixed = 3 * (32 + spacing)
            need = fixed + date_width + (len(movable) - len(hidden)) * (32 + spacing)
            for button in movable[len(hidden) :]:
                if need <= available:
                    break
                hidden.append(button)
                need -= 32 + spacing
            # Spell the date out ("11월 27일 금요일") when the room allows it.
            use_long = need + (long_width - date_width) <= available
            if use_long:
                date_width = long_width
        self.date_picker_btn.setText(long if use_long else short)
        for button in movable:
            button.setVisible(button not in hidden)
        self._toolbar_overflow = tuple(hidden)
        self.date_picker_btn.setMinimumWidth(0 if wide else min(date_width, 260))

    def _update_tab_order(self) -> None:
        controls = [
            self.restore_btn,
            self.previous_week_btn,
            self.date_picker_btn,
            self.next_week_btn,
            self.today_btn,
            self.pin_btn,
            self.customize_btn,
            self.more_btn,
        ]
        controls += self.cal_grid.findChildren(QToolButton)
        controls += list(self._filter_buttons.values()) + [
            self.compact_filter_btn,
            self.week_toggle_btn,
            self.add_btn,
        ]
        controls.append(self.search_input)
        rows = self._workspace_board.rows() if self._workspace_board_active else self._agenda_rows
        for row in rows:
            controls += (
                row.findChildren(QCheckBox)
                + row.findChildren(QPushButton)
                + row.findChildren(QToolButton)
            )
        if self._free_runtime is not None:
            controls += [self._free_runtime.date_button]
            for panel in self._free_runtime.panels.values():
                for row in panel.rows:
                    controls += (
                        row.findChildren(QCheckBox)
                        + row.findChildren(QPushButton)
                        + row.findChildren(QToolButton)
                    )
        controls += [self.completed_btn, self.undo_btn]
        controls = [
            control for control in controls if control.isVisibleTo(self) and control.isEnabled()
        ]
        for first, second in zip(controls, controls[1:], strict=False):
            QWidget.setTabOrder(first, second)

    @staticmethod
    def _filter_labels() -> dict[str, str]:
        return {
            "all": t("widget_mode.filter_all", "전체"),
            "schedule": t("widget_mode.filter_schedule", "일정"),
            "work": t("widget_mode.filter_work", "업무"),
            "directive": t("widget_mode.filter_directive", "지시"),
        }

    def _apply_filter_responsive_layout(self, width: int | None = None) -> None:
        available_width = int(width or self.filter_section.width() or self.width())
        board_column = widget_layout_has_columns(
            get_widget_mode_layout(self._active_layout_id)
        ) and not getattr(self, "_compact_layout", False)
        choices_width = (
            sum(max(44, btn.sizeHint().width()) for btn in self._filter_buttons.values()) + 18
        )
        actions_width = (
            self.week_toggle_btn.sizeHint().width() + self.add_btn.sizeHint().width() + 6
        )
        if available_width >= max(520, choices_width + actions_width + 6):
            mode = "inline"
        elif board_column or available_width < max(360, choices_width):
            mode = "compact"
        else:
            mode = "stacked"
        compact_stacked = (
            mode == "compact"
            and available_width < self.compact_filter_btn.sizeHint().width() + actions_width + 6
        )
        if mode == "stacked":
            self.filter_row.setContentsMargins(0, 0, 0, 0)
            self.filter_row.setSpacing(4)
        else:
            self.filter_row.setContentsMargins(0, 4, 0, 4)
            self.filter_row.setSpacing(6)
        # The board's columns are the filter: no filter tabs or list heading there.
        board = bool(getattr(self, "_workspace_board_active", False))
        self.agenda_header.setVisible(mode == "inline" and not board)
        signature = (mode, compact_stacked, board)
        if signature == self._filter_layout_signature:
            return
        self._filter_layout_signature = signature
        self._filter_layout_mode = mode
        for widget in (self.filter_choices, self.compact_filter_btn, self.filter_actions):
            self.filter_row.removeWidget(widget)
        for index in range(2):
            self.filter_row.setRowStretch(index, 0)
            self.filter_row.setColumnStretch(index, 0)

        if mode == "inline":
            self.filter_choices.show()
            self.compact_filter_btn.hide()
            self.filter_row.addWidget(self.filter_choices, 0, 0)
            self.filter_row.addWidget(self.filter_actions, 0, 1)
            self.filter_row.setColumnStretch(0, 1)
        elif mode == "stacked":
            self.filter_choices.show()
            self.compact_filter_btn.hide()
            self.filter_row.addWidget(self.filter_choices, 0, 0, 1, 2)
            self.filter_row.addWidget(self.filter_actions, 1, 0, 1, 2)
        else:
            self.filter_choices.hide()
            self.compact_filter_btn.show()
            if compact_stacked:
                self.filter_row.addWidget(self.compact_filter_btn, 0, 0, 1, 2)
                self.filter_row.addWidget(self.filter_actions, 1, 0, 1, 2)
            else:
                self.filter_row.addWidget(self.compact_filter_btn, 0, 0)
                self.filter_row.addWidget(self.filter_actions, 0, 1)
            self.filter_row.setColumnStretch(0, 1)
        if board:
            self.filter_choices.hide()
            self.compact_filter_btn.hide()
        self.filter_actions.show()
        self.filter_section.updateGeometry()
        self._update_tab_order()

    def _responsive_filter_width(self) -> int:
        if self._free_layout_active:
            return max(0, self.filter_section.width())
        board_column = widget_layout_has_columns(
            get_widget_mode_layout(self._active_layout_id)
        ) and not getattr(self, "_compact_layout", False)
        if board_column:
            return max(0, self.filter_section.width())
        return max(0, self.width() - 28)

    def _set_filter(self, mode: str) -> None:
        target = str(mode or "all").strip().lower()
        if target not in {"all", "schedule", "work", "directive"}:
            target = "all"
        if target == self._active_filter:
            self._sync_filter_buttons()
            return
        self._active_filter = target
        self.controller.main_window.settings.setValue("widget_mode_filter", target)
        self.clear_feedback()
        self._sync_filter_buttons()
        self._last_render_key = None
        self.update_agenda(self._last_items)

    def set_filter(self, mode: str) -> None:
        self._set_filter(mode)

    def _filter_items(self, items: list[dict[str, object]]) -> list[dict[str, object]]:
        query = (
            self.search_input.text().strip().casefold() if not self.search_input.isHidden() else ""
        )
        if query:
            items = [
                item
                for item in items
                if not item.get("is_section")
                and query
                in " ".join(
                    str(item.get(key, "")) for key in ("title", "time", "status")
                ).casefold()
            ]
        if self._active_filter == "all":
            return [dict(item) for item in items]

        filtered: list[dict[str, object]] = []
        active_section: dict[str, object] | None = None
        buffered_items: list[dict[str, object]] = []

        for item in items:
            if item.get("is_section"):
                if buffered_items:
                    if active_section is not None:
                        filtered.append(dict(active_section))
                    filtered.extend(dict(entry) for entry in buffered_items)
                active_section = dict(item)
                buffered_items = []
                continue

            item_kind = _safe_text(item.get("item_kind")).lower()
            source = _safe_text(item.get("source")).lower()
            include = (
                (self._active_filter == "schedule" and item_kind == "schedule")
                or (self._active_filter == "work" and item_kind == "work" and source != "directive")
                or (self._active_filter == "directive" and source == "directive")
            )
            if include:
                buffered_items.append(dict(item))

        if buffered_items:
            if active_section is not None:
                filtered.append(dict(active_section))
            filtered.extend(dict(entry) for entry in buffered_items)

        return filtered

    def _setup_refresh_timer(self) -> None:
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.update_time)

    def _ms_until_next_clock_tick(self) -> int:
        return ms_until_next_tick(QTime.currentTime(), self._clock_options)

    def _schedule_next_clock_tick(self) -> None:
        if self.isVisible():
            self.timer.start(self._ms_until_next_clock_tick())

    def _refresh_locale_texts(self) -> None:
        self.search_input.setPlaceholderText(
            t("widget_workspace.search", "선택한 날짜에서 검색 · Ctrl+F")
        )
        self.search_input.setAccessibleName(
            t("widget_workspace.search_name", "선택한 날짜의 항목 검색")
        )
        self.eyebrow_label.setText(t("widget_mode.hero_eyebrow", "집중 위젯"))
        self.today_btn.setText(t("widget_mode.today", "오늘"))
        self._apply_button_help()
        self._sync_filter_buttons()
        self.completed_btn.setText(t("widget_mode.show_completed", "완료 포함"))
        self.completed_btn.setToolTip(
            t("widget_mode.show_completed_help", "완료된 업무와 지시·협조도 목록에 표시합니다.")
        )
        self.completed_btn.setAccessibleName(self.completed_btn.text())
        self.completed_btn.setAccessibleDescription(self.completed_btn.toolTip())
        self.update_header(self.controller._current_date())
        self.update_agenda(self._last_items)

    def _clear_items(self, retained=()) -> None:
        retained = set(retained)
        while self.scroll_layout.count() > 1:
            item = self.scroll_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget not in retained:
                widget.hide()
                widget.deleteLater()
        self._agenda_rows = []

    def _capture_agenda_anchor(self):
        rows = self._agenda_rows
        focused = QApplication.focusWidget()
        focus_row = (
            next((row for row in rows if focused is row or row.isAncestorOf(focused)), None)
            if focused
            else None
        )
        anchor = next(
            (
                row
                for row in rows
                if row.mapTo(self.scroll.viewport(), QPoint()).y() + row.height() > 0
            ),
            None,
        )
        return {
            "order": [row.item_key for row in rows],
            "anchor": anchor.item_key if anchor else None,
            "offset": anchor.mapTo(self.scroll.viewport(), QPoint()).y() if anchor else 0,
            "focus": focus_row.item_key if focus_row else None,
            "role": focused.objectName() if focus_row else None,
        }

    def _restore_agenda_anchor(self, saved, *, same_context):
        self._agenda_revision += 1
        revision = self._agenda_revision
        expected_focus = QApplication.focusWidget()

        def restore():
            if sip.isdeleted(self) or revision != self._agenda_revision:
                return
            rows = {row.item_key: row for row in self._agenda_rows}

            def neighbor(key):
                if key in rows:
                    return rows[key]
                order = saved["order"]
                if key in order:
                    index = order.index(key)
                    for candidate in order[index + 1 :] + list(reversed(order[:index])):
                        if candidate in rows:
                            return rows[candidate]
                return self._agenda_rows[0] if self._agenda_rows else None

            focus_row = (
                neighbor(saved["focus"])
                if same_context
                else (self._agenda_rows[0] if self._agenda_rows else None)
            )
            current_focus = QApplication.focusWidget()
            owns_focus = current_focus is expected_focus
            if saved["focus"] is not None and owns_focus:
                if focus_row:
                    control = focus_row.findChild(QWidget, saved["role"] or "agenda_item_title")
                    if control is None:
                        control = focus_row.findChild(QWidget, "agenda_item_title")
                    if control is not None:
                        control.setFocus(Qt.FocusReason.OtherFocusReason)
                else:
                    self.add_btn.setFocus(Qt.FocusReason.OtherFocusReason)
            self.scroll_layout.activate()
            anchor = neighbor(saved["anchor"]) if same_context else None
            self.scroll.verticalScrollBar().setValue(anchor.y() - saved["offset"] if anchor else 0)

        QTimer.singleShot(0, restore)

    def update_header(self, target_date: QDate) -> None:
        label = _format_compact_date_with_weekday(target_date)
        self._date_label_short = label
        self._date_label_long = _format_long_date_with_weekday(target_date) or label
        self.date_label.setText(label)
        self.date_picker_btn.setText(label)
        self.date_picker_btn.setToolTip(t("widget_mode.pick_date", "날짜 선택"))
        self.date_picker_btn.setAccessibleName(
            f"{label} · {t('widget_mode.pick_date', '날짜 선택')}"
        )
        self.caption_label.setText(t("widget_mode.header_caption", "Selected day agenda and work"))
        self.status_chip.setText(_relative_widget_day(target_date))
        self.cal_grid.update_grid(target_date)
        if self._free_runtime is not None:
            self._free_runtime.update_date()
        self._update_toolbar_labels()

    def update_agenda(self, items: list[dict[str, object]]) -> None:
        self._update_main_agenda(items)
        if self._free_runtime is not None:
            self._free_runtime.update_items(self._last_items)
            self._update_tab_order()

    @staticmethod
    def _done_items_last(items: list[dict[str, object]]) -> list[dict[str, object]]:
        """Within each section, open items first and done items after them."""
        ordered: list[dict[str, object]] = []
        group: list[dict[str, object]] = []

        def flush():
            ordered.extend(item for item in group if not item.get("completed"))
            ordered.extend(item for item in group if item.get("completed"))
            group.clear()

        for item in items:
            if item.get("is_section"):
                flush()
                ordered.append(item)
            else:
                group.append(item)
        flush()
        return ordered

    def _update_main_agenda(self, items: list[dict[str, object]]) -> None:
        context = (self.controller._current_date().toJulianDay(), self._active_filter)
        self._last_items = self._done_items_last([dict(item) for item in items])
        filtered_items = self._filter_items(self._last_items)
        if self._active_filter == "schedule":
            filtered_items = [item for item in filtered_items if not item.get("is_section")]
        render_key = tuple(
            [
                context,
                read_widget_density(self.controller.main_window.settings).key,
                self.completed_btn.isChecked(),
                self._data_state,
            ]
            + [tuple(sorted(item.items(), key=lambda pair: pair[0])) for item in filtered_items]
        )
        if self._last_render_key == render_key:
            return
        saved = self._capture_agenda_anchor()
        same_context = self._agenda_context == context
        self._agenda_context = context
        self._last_render_key = render_key
        visible_items = [item for item in filtered_items if not item.get("is_section")]
        total_items = [item for item in self._last_items if not item.get("is_section")]
        counts = self._filter_counts_from(self._last_items)
        if counts != getattr(self, "_filter_counts", None):
            self._filter_counts = counts
            self._sync_filter_buttons()
        summary = t(
            "widget_mode.context_summary",
            "{date} · {filter} · {completed} · {count}/{total}개",
            date=self.controller._current_date().toString("yyyy-MM-dd"),
            filter=self._filter_labels()[self._active_filter],
            completed=t("widget_mode.completed_included", "완료 포함")
            if self.completed_btn.isChecked()
            else t("widget_mode.completed_excluded", "미완료만"),
            count=len(visible_items),
            total=len(total_items),
        )
        self.count_chip.setToolTip(summary)
        self.count_chip.setAccessibleName(summary)
        self.agenda_header.setAccessibleDescription(summary)
        self.date_picker_btn.setAccessibleDescription(summary)
        if self._active_filter == "all":
            self.count_chip.setText(
                t("widget_mode.item_count_chip", "{count} items", count=len(visible_items))
            )
            self.agenda_header.setText(t("widget_mode.focus_list", "FOCUS LIST"))
        else:
            self.count_chip.setText(
                t(
                    "widget_mode.filtered_count_chip",
                    "{count}/{total}",
                    count=len(visible_items),
                    total=len(total_items),
                )
            )
            self.agenda_header.setText(
                t("widget_mode.filter_schedule", "Schedule")
                if self._active_filter == "schedule"
                else t("widget_mode.filter_directive", "지시")
                if self._active_filter == "directive"
                else t("widget_mode.filter_work", "Work")
            )
        # The optional hint line carries a glance summary instead of usage
        # instructions ("날짜를 탭하면…") that never changed.
        remaining = sum(1 for item in total_items if not item.get("completed"))
        day = _relative_widget_day(self.controller._current_date())
        if not total_items:
            hint = t("widget_mode.hint_none", "{day} · 항목 없음", day=day)
        elif remaining:
            hint = t(
                "widget_mode.hint_remaining",
                "{day} · 남은 항목 {count}개",
                day=day,
                count=remaining,
            )
        else:
            hint = t("widget_mode.hint_all_done", "{day} · 모두 완료", day=day)
        self.hint_label.setText(hint)
        self.workspace_overview.update_items(total_items, data_state=self._data_state)
        if self._workspace_board_active:
            if self._agenda_rows:
                self._clear_items()
            self._workspace_board.update_items(filtered_items, data_state=self._data_state)
            self._update_tab_order()
            return

        settings = self.controller.main_window.settings
        row_style = (
            self._style_signature,
            read_widget_density(settings).key,
            read_widget_typography(settings),
            settings.value("widget_mode_font_family", ""),
            settings.value("widget_mode_font_weight", 500),
        )
        existing_rows = {row.item_key: row for row in self._agenda_rows}
        old_keys = Counter(row.item_key for row in self._agenda_rows)
        new_keys = Counter((item.get("source"), item.get("item_id")) for item in visible_items)
        duplicate_keys = {key for key, count in old_keys.items() if count > 1}
        duplicate_keys.update(key for key, count in new_keys.items() if count > 1)
        reusable = {}
        for item in visible_items:
            key = (item.get("source"), item.get("item_id"))
            row = existing_rows.get(key)
            signature = (dict(item), row_style)
            if (
                all(key)
                and key not in duplicate_keys
                and row is not None
                and row.item_signature == signature
            ):
                reusable[key] = row
        self._clear_items(tuple(reusable.values()))
        if self._data_state != "ready":
            text = (
                t("widget_mode.loading", "일정을 불러오는 중…")
                if self._data_state == "loading"
                else t(
                    "widget_mode.load_delayed",
                    "일정을 아직 불러오지 못했습니다. 다시 시도해 주세요.",
                )
            )
            state_frame = QFrame(self.scroll_content)
            state_frame.setObjectName("unified_empty_state")
            state_layout = QVBoxLayout(state_frame)
            state_layout.setContentsMargins(16, 16, 16, 16)
            state_label = QLabel(text, state_frame)
            state_label.setObjectName("unified_empty")
            state_label.setWordWrap(True)
            state_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            state_layout.addWidget(state_label)
            self.scroll_layout.insertWidget(0, state_frame)
            if self._data_state == "delayed":
                retry = self._button(
                    t("widget_mode.retry", "다시 시도"), self.controller.retry_refresh
                )
                state_layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignLeft)
            if not filtered_items:
                self._restore_agenda_anchor(saved, same_context=same_context)
                return
        if not filtered_items:
            empty_text = (
                t("widget_mode.empty_schedule_filter", "No schedules for this date.")
                if self._active_filter == "schedule"
                else t("widget_mode.empty_directive_filter", "이 날짜에 지시·협조사항이 없습니다.")
                if self._active_filter == "directive"
                else t("widget_mode.empty_work_filter", "No work for this date.")
                if self._active_filter == "work"
                else t("widget_mode.empty_panel", "No items for this date.")
            )
            empty_state = QFrame(self.scroll_content)
            empty_state.setObjectName("unified_empty_state")
            empty_layout = QVBoxLayout(empty_state)
            empty_layout.setContentsMargins(14, 12, 14, 12)
            empty_layout.setSpacing(8)

            if not self.search_input.isHidden() and self.search_input.text().strip():
                empty_text = t(
                    "widget_workspace.search_empty",
                    "검색 결과가 없습니다. 검색어를 지우면 전체 항목이 표시됩니다.",
                )
            empty = QLabel(empty_text, empty_state)
            empty.setWordWrap(True)
            empty.setObjectName("unified_empty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setAccessibleName(empty_text)
            empty_layout.addWidget(empty)
            searching = not self.search_input.isHidden() and self.search_input.text().strip()
            upcoming = (
                self.controller.next_schedule_after(self.controller._current_date())
                if self._active_filter in {"all", "schedule"} and not searching
                else None
            )
            if upcoming is not None:
                # An empty day still answers "what is next?" from the loaded range.
                day, when, name = upcoming
                text = t(
                    "widget_mode.next_schedule",
                    "다음 일정 · {date} {time} {name}",
                    date=_format_compact_date_with_weekday(day),
                    time=when,
                    name=name,
                ).replace("  ", " ")
                next_btn = QToolButton(empty_state)
                next_btn.setObjectName("unified_action_btn")
                next_btn.setText(text)
                next_btn.setToolTip(text)
                next_btn.setAccessibleName(text)
                next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                next_btn.clicked.connect(
                    lambda _checked=False, target=QDate(day): self.controller.set_target_date(
                        target
                    )
                )
                empty_layout.addWidget(next_btn, 0, Qt.AlignmentFlag.AlignHCenter)
            if total_items and self._active_filter != "all":
                explanation = QLabel(
                    t(
                        "widget_mode.empty_filter_context",
                        "이 유형에는 항목이 없습니다. 다른 유형에는 {count}개가 있습니다.",
                        count=len(total_items),
                    ),
                    empty_state,
                )
                explanation.setObjectName("unified_hint")
                explanation.setWordWrap(True)
                explanation.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_layout.addWidget(explanation)

            actions = QHBoxLayout()
            actions.setSpacing(7)
            actions.addStretch(1)

            add_action = QToolButton(empty_state)
            # The toolbar already has the primary add button; this one stays secondary.
            add_action.setObjectName("unified_action_btn")
            if self._active_filter == "work":
                action_label = t("panel.empty.add_routine", "루틴 만들기")
                add_action.clicked.connect(
                    lambda _checked=False: self.controller._open_task_dialog(
                        "", default_task_type="routine"
                    )
                )
            elif self._active_filter == "directive":
                action_label = t("widget_mode.add_directive", "지시·협조 추가")
                add_action.clicked.connect(
                    lambda _checked=False: self.controller._open_directive_dialog()
                )
            else:
                action_label = t("panel.empty.add_schedule", "일정 만들기")
                add_action.clicked.connect(
                    lambda _checked=False: self.controller.open_quick_add_dialog()
                )
            add_action.setText(action_label)
            add_action.setToolTip(action_label)
            add_action.setAccessibleName(action_label)
            add_action.setCursor(Qt.CursorShape.PointingHandCursor)
            add_action.setMinimumHeight(32)
            actions.addWidget(add_action)

            if self._active_filter != "all":
                show_all = QToolButton(empty_state)
                show_all.setObjectName("unified_action_btn")
                show_all_label = t("widget_mode.show_all", "전체 보기")
                show_all.setText(show_all_label)
                show_all.setToolTip(show_all_label)
                show_all.setAccessibleName(show_all_label)
                show_all.setCursor(Qt.CursorShape.PointingHandCursor)
                show_all.setMinimumHeight(32)
                show_all.clicked.connect(lambda _checked=False: self.set_filter("all"))
                actions.addWidget(show_all)

            actions.addStretch(1)
            empty_layout.addLayout(actions)
            self.scroll_layout.insertWidget(0, empty_state)
            self._restore_agenda_anchor(saved, same_context=same_context)
            self._update_tab_order()
            return

        for insert_at, item in enumerate(filtered_items, start=int(self._data_state != "ready")):
            if item.get("is_section"):
                section = QLabel(_safe_text(item.get("title")), self.scroll_content)
                section.setObjectName("unified_section")
                self.scroll_layout.insertWidget(insert_at, section)
            else:
                key = (item.get("source"), item.get("item_id"))
                widget = reusable.get(key)
                if widget is None:
                    widget = AgendaItemWidget(
                        _safe_text(item.get("title")) or t("widget_mode.untitled", "Untitled"),
                        _safe_text(item.get("time")),
                        is_task=bool(item.get("is_task")),
                        item=item,
                        controller=self.controller,
                        parent=self.scroll_content,
                    )
                    widget.item_signature = (dict(item), row_style)
                else:
                    check = widget.findChild(QCheckBox, "agenda_complete")
                    if check is not None:
                        was_blocked = check.blockSignals(True)
                        check.setChecked(bool(item.get("completed")))
                        check.blockSignals(was_blocked)
                self.scroll_layout.insertWidget(insert_at, widget)
                self._agenda_rows.append(widget)
        self._restore_agenda_anchor(saved, same_context=same_context)
        self._update_tab_order()

    def showEvent(self, event):
        super().showEvent(event)
        # isVisible() is already true here, so refresh_data() starts with
        # apply_theme() for the controller's own window; theming twice per show
        # only repeated the token resolution.
        if self.controller.widget is not self:
            self.apply_theme()
        self.update_time()
        self.controller.refresh_data()

    def hideEvent(self, event):
        self._search_timer.stop()
        super().hideEvent(event)
        self.timer.stop()
        self.controller.notify_hidden()

    def update_time(self) -> None:
        options: ClockOptions = self._clock_options
        now = QTime.currentTime()
        today = QDate.currentDate()
        time_text = format_clock_time(now, options)
        if options.large and not self._free_layout_active:
            if self.clock_big_label.text() != time_text:
                self.clock_big_label.setText(time_text)
            date_text = format_clock_date(today, options) if options.show_date else ""
            if self.clock_date_label.text() != date_text:
                self.clock_date_label.setText(date_text)
            self.clock_date_label.setVisible(bool(date_text))
        current_text = (
            f"{format_clock_date(today, ClockOptions(size='small'))}  {time_text}"
            if options.show_date and not options.large
            else time_text
        )
        if self.clock_label.text() != current_text:
            self.clock_label.setText(current_text)
        if today != self._last_today and self.isVisible():
            follow_today = self.controller._current_date() == self._last_today
            self._last_today = today
            if follow_today:
                self.controller.set_target_date(today)
            else:
                self.controller.refresh_data()
        self._schedule_next_clock_tick()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self._open_menu(event.globalPos())

    def _add_toolbar_overflow_actions(self, menu: QMenu, icon_color) -> None:
        """Offer the toolbar buttons that a narrow window moved out of the toolbar."""
        hidden = getattr(self, "_toolbar_overflow", ())
        if not hidden:
            return
        entries = {
            self.today_btn: (ICON.GOTO_TODAY, t("widget_mode.today", "오늘")),
            self.pin_btn: (ICON.ALWAYS_ON_TOP, t("widget_mode.pin", "항상 위")),
            self.customize_btn: (ICON.DISPLAY_STYLE, t("widget_mode.customize", "꾸미기")),
            self.restore_btn: (ICON.CALENDAR, t("widget_mode.return_main", "메인 화면으로")),
        }
        # Same order as the toolbar, left to right.
        for button in (self.restore_btn, self.today_btn, self.pin_btn, self.customize_btn):
            if button not in hidden:
                continue
            icon_key, label = entries[button]
            action = menu.addAction(_ic(icon_key, color=icon_color), label)
            if button.isCheckable():
                action.setCheckable(True)
                action.setChecked(button.isChecked())
            # click() keeps one code path: the toolbar button's own handler.
            action.triggered.connect(lambda _checked=False, b=button: b.click())
        menu.addSeparator()

    def _open_menu(self, global_pos) -> None:
        """Right-click / 더 보기 menu (2026-11-23 A안).

        Only what the toolbar does not already offer: date moves, 꾸미기 and
        메인 화면으로 live on the toolbar; density and surface live in 꾸미기;
        desktop widgets live in 위젯 관리자. Window placement is one submenu.
        """
        tokens = _widget_theme_tokens(self.controller.main_window)
        menu_qss = menu_stylesheet(tokens)
        icon_color = tokens.get("text_primary")
        menu = QMenu(self)
        menu.setStyleSheet(menu_qss)
        self._add_toolbar_overflow_actions(menu, icon_color)

        self._add_menu_section(menu, t("widget_mode.menu_section_work", "업무"), tokens)
        directive_management_action = menu.addAction(
            _ic(ICON.DIRECTIVE, color=icon_color), t("menu.directive_status", "지시·협조 관리")
        )
        work_management_action = menu.addAction(
            _ic(ICON.ALL_SCHEDULES, color=icon_color), t("menu.work_management", "전체 업무 관리")
        )
        refresh_action = menu.addAction(
            _ic(ICON.REFRESH, color=icon_color), t("widget_mode.menu_refresh", "새로고침")
        )
        self._add_layout_menu(menu, tokens)

        self._add_menu_section(menu, t("widget_mode.menu_section_window", "창"), tokens)
        window_menu = menu.addMenu(
            _ic(ICON.SCREEN_MGMT, color=icon_color), t("widget_mode.menu_window", "창 관리")
        )
        window_menu.setStyleSheet(menu_qss)
        window_menu.addAction(
            t("widget.placement.title", "위치·크기 조정"), self._open_placement_dialog
        )
        placement_lock = window_menu.addAction(t("widget.placement.lock", "위치·크기 고정"))
        placement_lock.setCheckable(True)
        placement_lock.setChecked(self.placement_is_locked())
        placement_lock.toggled.connect(self._set_placement_locked)
        undo_placement = window_menu.addAction(
            t("widget.placement.undo", "최근 배치 되돌리기"), self._undo_placement
        )
        undo_placement.setEnabled(
            self._last_placement is not None and self._last_placement[0] == self.active_layout_id()
        )
        recover_action = window_menu.addAction(
            t("widget_mode.recover_position", "화면 안으로 이동")
        )
        screens = QApplication.screens()
        if len(screens) > 1:
            monitor_menu = window_menu.addMenu(
                _ic(ICON.NEXT_MONITOR, color=icon_color),
                t("widget_mode.move_to_monitor", "다른 모니터로 이동"),
            )
            monitor_menu.setStyleSheet(menu_qss)
            current_screen = self.screen()
            for index, screen in enumerate(screens, start=1):
                size = screen.geometry().size()
                label = t("widget_mode.monitor_label", "모니터 {index} ({width}×{height})").format(
                    index=index, width=size.width(), height=size.height()
                )
                if screen is QApplication.primaryScreen():
                    label += " · " + t("widget_mode.monitor_primary", "주 모니터")
                action = monitor_menu.addAction(label)
                action.setCheckable(True)
                action.setChecked(screen is current_screen)
                action.triggered.connect(
                    lambda _checked=False, target=screen: self.controller.move_to_screen(target)
                )
        hide_action = menu.addAction(
            _ic(ICON.HIDE, color=icon_color), t("widget_mode.hide_tray", "트레이로 숨기기")
        )

        open_manager = getattr(self.controller.main_window, "open_widget_manager", None)
        if callable(open_manager):
            menu.addSeparator()
            menu.addAction(
                _ic(ICON.WIDGET_MGR, color=icon_color),
                t("widget_manager.title", "위젯 관리자"),
                open_manager,
            )
        selected = menu.exec(global_pos)
        if selected == directive_management_action:
            self.controller.open_work_management("directive")
        elif selected == work_management_action:
            self.controller.open_work_management("schedule")
        elif selected == refresh_action:
            self.controller.force_refresh()
        elif selected == hide_action:
            self.controller.hide_to_tray()
        elif selected == recover_action:
            self.controller._handle_screen_change()

    @staticmethod
    def _add_menu_section(menu: QMenu, text: str, tokens) -> None:
        """A small muted heading that names a group of menu items."""
        from PyQt6.QtWidgets import QWidgetAction

        label = QLabel(text, menu)
        label.setObjectName("unified_menu_section")
        label.setStyleSheet(
            f"color: {tokens.get('text_faint', tokens.get('text_secondary', '#999'))};"
            "font-size: 8pt; font-weight: 600; padding: 6px 12px 2px 12px;"
            "background: transparent;"
        )
        action = QWidgetAction(menu)
        action.setDefaultWidget(label)
        action.setEnabled(False)
        menu.addAction(action)

    def _add_layout_menu(self, menu: QMenu, tokens=None) -> None:
        """배치 > quick switch (Ctrl+1-9), only while layout selection is enabled."""
        from calendar_app.presentation.widgets.widget_layout_presets import (
            SELECTED_LAYOUT_PRESET_KEY,
            get_layout_preset,
            read_layout_presets,
        )
        from calendar_app.presentation.widgets.widget_mode_skins import LAYOUT_SELECTION_ENABLED
        from calendar_app.presentation.widgets.widget_saved_layouts import (
            SELECTED_SETUP_KEY,
            find_setup,
            read_saved_setups,
            setup_matches,
        )

        if not LAYOUT_SELECTION_ENABLED:
            return
        settings = self.controller.main_window.settings
        if tokens is not None:
            self._add_menu_section(menu, t("widget_mode.menu_section_view", "보기"), tokens)
        layout_title = t("widget_mode.preferences_layout", "배치")
        layout_menu = menu.addMenu(layout_title)
        current_layout = read_widget_mode_layout_id(settings)
        selected_setup = find_setup(
            read_saved_setups(settings), str(settings.value(SELECTED_SETUP_KEY, "") or "")
        )
        if selected_setup is not None and not setup_matches(
            settings, selected_setup, current_layout
        ):
            selected_setup = None
        active_preset = str(settings.value(SELECTED_LAYOUT_PRESET_KEY, "") or "")
        presets = read_layout_presets(settings)
        working = None
        if self._free_layout_active:
            from calendar_app.presentation.widgets.widget_free_layout import read_free_layout

            working = read_free_layout(settings)
        section_added = False
        for index, (kind, choice_id, label) in enumerate(self.controller.layout_choices()):
            if kind != "layout" and not section_added:
                layout_menu.addSection(t("widget_mode.user_layouts", "내 배치"))
                section_added = True
            text = f"{label}\tCtrl+{index + 1}" if index < 9 else label
            action = layout_menu.addAction(text)
            action.setCheckable(True)
            if kind == "layout":
                checked = (
                    not self._free_layout_active
                    and selected_setup is None
                    and current_layout == choice_id
                )
            elif kind == "setup":
                checked = (
                    not self._free_layout_active
                    and selected_setup is not None
                    and selected_setup["id"] == choice_id
                )
            else:
                preset = get_layout_preset(presets, choice_id)
                checked = bool(
                    self._free_layout_active
                    and preset is not None
                    and active_preset == choice_id
                    and working == preset["layout"]
                )
            action.setChecked(checked)
            action.triggered.connect(
                lambda _checked=False, k=kind, c=choice_id: self.controller.apply_layout_choice(
                    k, c
                )
            )
        # The submenu names the layout in use ("배치 · 세로형").
        current_label = next(
            (a.text().split("\t")[0] for a in layout_menu.actions() if a.isChecked()), ""
        )
        if current_label:
            layout_menu.setTitle(f"{layout_title} · {current_label}")

    def set_data_state(self, state):
        if state != self._data_state:
            self._data_state = state
            self._last_render_key = None

    def show_feedback(self, text, *, undo=False):
        self.feedback_label.setText(text)
        self.feedback_label.setAccessibleName(text)
        self.feedback_label.setToolTip(text)
        self.feedback_label.setMaximumHeight(self.feedback_label.fontMetrics().height() * 2 + 4)
        self.feedback_label.show()
        self.undo_btn.setVisible(undo)
        # The message stands in for the footer's own controls while it is shown.
        self.completed_btn.hide()
        self.count_chip.hide()
        duration = 8000 if undo else 4500
        self._feedback_duration = duration
        self._feedback_timer.start(duration)
        self.feedback_progress.setVisible(undo)
        if undo:
            self._update_feedback_progress()
            self._feedback_tick.start()

    def _update_feedback_progress(self) -> None:
        remaining = max(0, self._feedback_timer.remainingTime())
        duration = max(1, getattr(self, "_feedback_duration", 1))
        ratio = remaining / duration
        host = self.feedback_progress.parentWidget() or self
        self.feedback_progress.setMaximumWidth(max(0, int(host.width() * ratio)))
        if not self._feedback_timer.isActive():
            self._feedback_tick.stop()

    def _expire_feedback(self) -> None:
        if self.undo_btn.isVisible() and self.undo_btn.hasFocus():
            self._feedback_timer.start(1000)
            return
        self.clear_feedback()

    def clear_feedback(self) -> None:
        self._feedback_timer.stop()
        self._feedback_tick.stop()
        self.feedback_label.hide()
        self.feedback_progress.hide()
        self.undo_btn.hide()
        self.completed_btn.show()
        self.count_chip.show()
        if hasattr(self, "controller"):
            self.controller._undo_completion = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._edge_handles:
            self._layout_edge_handles()
        compact = widget_layout_is_compact(
            get_widget_mode_layout(self._active_layout_id), self.width()
        )
        layout_spec = get_widget_mode_layout(self._active_layout_id)
        calendar_mode = widget_layout_calendar_mode(
            layout_spec,
            self.width(),
            read_layout_display(self.controller.main_window.settings, layout_spec),
        )
        if (
            not self._free_layout_active
            and hasattr(self, "_compact_layout")
            and (compact != self._compact_layout or calendar_mode != self.cal_grid.display_mode)
        ):
            self.apply_selected_layout(force=True)
        if hasattr(self, "filter_section"):
            self._apply_filter_responsive_layout(self._responsive_filter_width())
            self._update_toolbar_labels()
        if not self.isMinimized() and self.isVisible():
            self.controller.save_size(self.size())


class UnifiedWidgetController:
    POSITION_KEY = "unified_widget_pos"
    SIZE_KEY = "unified_widget_size"

    def __init__(self, main_window, *, on_hidden=None):
        self.main_window = main_window
        self.widget = None
        # Last tokens resolved by the window's apply_theme (read by checkbox paints).
        self._theme_tokens = None
        self._on_hidden = on_hidden
        self._restoring_geometry = False
        self._changing_window_flags = False
        self._cache_refresh_pending = False
        self._last_display_signature = None
        self._items_cache = {}
        self._status_overrides = {}
        self._undo_completion = None
        self._load_timer = QTimer(main_window)
        self._load_timer.setSingleShot(True)
        self._load_timer.timeout.connect(self._loading_delayed)
        # Screen name whose saved position is kept while that monitor is unplugged;
        # the window returns there when it comes back (None = on its home screen).
        self._displaced_home: str | None = None
        self._screen_return_timer = QTimer(main_window)
        self._screen_return_timer.setSingleShot(True)
        self._screen_return_timer.setInterval(800)  # let Windows finish laying out screens
        self._screen_return_timer.timeout.connect(self._return_to_home_screen)
        app = QApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self._handle_screen_change)
            app.screenAdded.connect(self._handle_screen_added)
            for screen in app.screens():
                self._watch_screen(screen)
            main_window.destroyed.connect(self._disconnect_screen_change)

    def _watch_screen(self, screen) -> None:
        # Resolution, scaling or taskbar changes shrink the usable area in place.
        with contextlib.suppress(TypeError, RuntimeError):
            screen.availableGeometryChanged.connect(self._handle_screen_area_change)

    def _disconnect_screen_change(self, *_args) -> None:
        app = QApplication.instance()
        if app is None:
            return
        # Already disconnected, or the application is shutting down.
        with contextlib.suppress(TypeError, RuntimeError):
            app.screenRemoved.disconnect(self._handle_screen_change)
        with contextlib.suppress(TypeError, RuntimeError):
            app.screenAdded.disconnect(self._handle_screen_added)
        for screen in app.screens():
            with contextlib.suppress(TypeError, RuntimeError):
                screen.availableGeometryChanged.disconnect(self._handle_screen_area_change)

    def _current_date(self) -> QDate:
        target = getattr(self.main_window, "current_date", None)
        if isinstance(target, QDate) and target.isValid():
            return target
        return QDate.currentDate()

    def _sync_main_context_date(self, target: QDate) -> None:
        if isinstance(target, QDate) and target.isValid():
            self.main_window.current_date = target

    def _cache_bounds(self, cache) -> tuple[QDate, QDate]:
        if not isinstance(cache, dict):
            return QDate(), QDate()
        return _parse_qdate(cache.get("range_start")), _parse_qdate(cache.get("range_end"))

    def _cache_covers_date(self, cache, target: QDate) -> bool:
        if not isinstance(target, QDate) or not target.isValid():
            return False
        start, end = self._cache_bounds(cache)
        return start.isValid() and end.isValid() and start <= target <= end

    def _directive_cache_matches_date(self, target: QDate) -> bool:
        cache = getattr(self.main_window, "_latest_directive_data", None)
        if not isinstance(cache, dict):
            return False
        context_date = _parse_qdate(cache.get("context_date"))
        return context_date.isValid() and context_date == target

    def toggle_widget(self):
        if self.is_visible():
            self.hide_widget()
        else:
            self.show_widget()

    def ensure_widget(self):
        """Create the workspace for editing without entering or resuming widget mode."""
        if self.widget is None:
            try:
                migrate_widget_mode_settings(
                    self.main_window.settings,
                    preserved_name=t("widget_mode.preserved_free_layout", "이전 자유 구성"),
                )
            except Exception:
                logger.exception("Widget mode settings migration failed; continuing")
            self.widget = UnifiedWidgetWindow(self)
            self._restore_geometry()
        return self.widget

    def show_widget(self, filter_mode: str | None = None) -> None:
        self.ensure_widget()
        if filter_mode is None:
            filter_mode = str(self.main_window.settings.value("widget_mode_filter", "all"))
        self.widget.set_filter(filter_mode)
        self.widget.show()
        self.widget.raise_()

    def hide_widget(self) -> None:
        if self.widget is not None:
            self._save_geometry()
            self.widget.hide()

    def prepare_shutdown(self) -> None:
        """Cancel delayed UI work before the Qt event loop begins teardown."""

        self._load_timer.stop()

    def is_visible(self) -> bool:
        return self.widget is not None and self.widget.isVisible()

    def notify_hidden(self) -> None:
        if getattr(self, "_changing_window_flags", False):
            return
        self._load_timer.stop()
        if self._on_hidden is not None:
            self._on_hidden()

    def return_to_main(self):
        coordinator = getattr(self.main_window, "_widget_mode_coordinator", None)
        if coordinator is not None:
            coordinator.return_to_main()
        else:
            self.hide_widget()
            self.main_window.showNormal()

    def hide_to_tray(self):
        coordinator = getattr(self.main_window, "_widget_mode_coordinator", None)
        if coordinator is not None:
            coordinator.hide_to_tray()
        else:
            self.hide_widget()

    def set_always_top(self, enabled, *, persist=True):
        if persist:
            self.main_window.settings.setValue("widget_mode_always_top", bool(enabled))
        if self.widget is None:
            return
        visible = self.widget.isVisible()
        geometry = self.widget.geometry()
        self._changing_window_flags = True
        try:
            self.widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(enabled))
            self.widget.setGeometry(geometry)
            self.widget.pin_btn.setChecked(bool(enabled))
            if visible:
                self.widget.show()
        finally:
            self._changing_window_flags = False

    def _run_main_dialog(self, callback, *args, **kwargs):
        pinned = self.is_visible() and bool(
            self.widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        )
        if pinned:
            self.set_always_top(False, persist=False)
        try:
            return callback(*args, **kwargs)
        finally:
            if pinned and self.is_visible():
                self.set_always_top(True, persist=False)

    def open_item(self, item):
        item_id = int(item.get("item_id") or 0)
        if item_id <= 0:
            return
        if item.get("read_only"):
            if self.widget is not None:
                self.widget.show_feedback(t("dialog.task.calendar_read_only", "읽기 전용 캘린더"))
            return
        if item.get("source") == "directive":
            callback = getattr(self.main_window, "open_directive_dialog", None)
            if callback:
                self._run_main_dialog(callback, task_id=item_id)
        else:
            callback = getattr(self.main_window, "open_modify_task_dialog", None)
            if callback:
                self._run_main_dialog(callback, item_id)

    def open_item_menu(self, item, global_pos) -> None:
        item_id = int(item.get("item_id") or 0)
        if item_id <= 0 or self.widget is None:
            return
        read_only = bool(item.get("read_only"))
        tokens = _widget_theme_tokens(self.main_window)
        menu = QMenu(self.widget)
        menu.setStyleSheet(menu_stylesheet(tokens))
        icon_color = tokens.get("text_primary")
        open_action = menu.addAction(
            _ic(ICON.EDIT, color=icon_color),
            t(
                "widget_mode.menu_edit_directive"
                if item.get("source") == "directive"
                else "widget_mode.menu_edit_task",
                "열기/수정",
            ),
        )
        if read_only:
            open_action.setText(t("dialog.task.calendar_read_only", "읽기 전용 캘린더"))
            open_action.setEnabled(False)
        completion_action = None
        if item.get("is_task") and not read_only:
            completion_action = menu.addAction(
                _ic(
                    ICON.UNDO if item.get("completed") else ICON.STATUS_COMPLETED, color=icon_color
                ),
                t("widget_mode.menu_reopen", "다시 진행")
                if item.get("completed")
                else t(
                    "widget_mode.menu_complete_directive"
                    if item.get("source") == "directive"
                    else "widget_mode.menu_complete_task",
                    "완료 처리",
                ),
            )

        priority_actions = {}
        delete_action = None
        if not read_only:
            menu.addSeparator()
            from calendar_app.presentation.theme.task_glyphs import priority_qicon

            choices = (
                ("urgent", t("widget_mode.priority_urgent", "긴급")),
                ("high", t("widget_mode.priority_high", "높음")),
                ("normal", t("widget_mode.priority_normal", "보통")),
                ("low", t("widget_mode.priority_low", "낮음")),
            )
            current = _safe_text(item.get("priority")).lower()
            current_label = dict(choices).get(current)
            title = t("widget_mode.menu_priority", "우선순위")
            # The submenu names the current value and checks it inside.
            priority_menu = menu.addMenu(
                priority_qicon(current, tokens) if current_label else QIcon(),
                f"{title} · {current_label}" if current_label else title,
            )
            for key, label in choices:
                action = priority_menu.addAction(priority_qicon(key, tokens), label)
                action.setCheckable(True)
                action.setChecked(key == current)
                priority_actions[action] = key
            menu.addSeparator()
            delete_action = menu.addAction(
                _ic(ICON.DELETE, color=tokens.get("danger", icon_color)),
                t(
                    "widget_mode.menu_delete_directive"
                    if item.get("source") == "directive"
                    else "widget_mode.menu_delete_task",
                    "삭제",
                ),
            )

        selected = menu.exec(global_pos)
        if selected is None:
            return
        if selected == open_action:
            self.open_item(item)
        elif selected == completion_action:
            self.set_item_completed(item, not bool(item.get("completed")))
        elif selected == delete_action:
            self._delete_item(item)
        elif selected in priority_actions:
            self._set_item_priority(item, priority_actions[selected])

    def _set_item_priority(self, item, priority: str) -> None:
        callback = getattr(
            self.main_window,
            "handle_directive_priority_changed"
            if item.get("source") == "directive"
            else "handle_task_priority_changed",
            None,
        )
        if callable(callback):
            callback(int(item["item_id"]), priority)
            self.force_refresh()

    def _delete_item(self, item) -> None:
        item_id = int(item.get("item_id") or 0)
        if item_id <= 0:
            return
        if item.get("source") == "directive":
            callback = getattr(self.main_window, "delete_selected_directives", None)
            if not callable(callback):
                return
            previous = set(getattr(self.main_window, "selected_directive_ids", set()))
            try:
                self.main_window.selected_directive_ids = {item_id}
                self._run_main_dialog(callback)
            finally:
                # The callback clears the selection only after it deleted the row.
                deleted = not self.main_window.selected_directive_ids
                if deleted:
                    previous.discard(item_id)
                self.main_window.selected_directive_ids = previous
                update_status = getattr(self.main_window, "update_task_selection_status", None)
                if deleted and callable(update_status):
                    update_status()
        else:
            callback = getattr(self.main_window, "handle_task_deleted", None)
            if callable(callback):
                self._run_main_dialog(callback, item_id)

    def _write_status(self, item, status, *, refresh=True):
        callback = getattr(
            self.main_window,
            "handle_directive_status_changed"
            if item.get("source") == "directive"
            else "handle_task_status_changed",
            None,
        )
        try:
            success = callback and callback(int(item["item_id"]), status)
        except Exception:
            success = False
        if not success:
            # The list re-renders below; the free layout and board lanes skip unchanged
            # data, so their checkboxes are put back here.
            for surface in (self.widget._free_runtime, self.widget._workspace_board):
                if surface is not None:
                    surface.restore_item_check(item)
            pending = self._undo_completion
            recovering_undo = pending is not None and (
                pending[0].get("source"),
                pending[0].get("item_id"),
            ) == (item.get("source"), item.get("item_id"))
            if not recovering_undo:
                # This message replaces the earlier one; its undo would revert another item.
                self._undo_completion = None
            self.widget.show_feedback(
                t(
                    "widget_mode.save_failed_named",
                    "저장에 실패했습니다. 다시 시도해 주세요. · “{name}”",
                    name=_safe_text(item.get("title")) or t("widget_mode.untitled", "제목 없음"),
                ),
                undo=recovering_undo,
            )
            self.widget._last_render_key = None
            self.widget.update_agenda(self.widget._last_items)
            return False
        self._status_overrides[(item["source"], item["item_id"])] = status
        if refresh:
            self.force_refresh()
        return True

    @staticmethod
    def _blocks_direct_status(item, current, target) -> bool:
        """True when the task status policy forbids going from current straight to target.

        Unified tasks may not go from completed to pending (domain/task_status_view.py);
        reopening goes through in progress. Directives have no such policy.
        """
        if item.get("source") == "directive" or not current:
            return False
        return not can_transition_status(current, target)

    def _reopened_status(self, item) -> str:
        """Status an unticked item gets: a completed task reopens as in progress."""
        current = str(item.get("status") or "pending")
        if self._blocks_direct_status(item, current, "pending"):
            return _REOPEN_STATUS
        return "pending"

    @staticmethod
    def _stored_completed_at(item) -> dict:
        """{_COMPLETED_AT_BEFORE: value} as stored now, or {} when it cannot be read."""
        try:
            item_id = int(item["item_id"])
            if item.get("source") == "directive":
                from calendar_app.infrastructure.db import directive_repo

                return {_COMPLETED_AT_BEFORE: directive_repo.get_directive_completed_at(item_id)}
            from calendar_app.infrastructure.db import task_repo

            task = task_repo.get_unified_task(item_id)
        except Exception:
            logger.exception("Failed to read completed_at for %s", item.get("item_id"))
            return {}
        return {_COMPLETED_AT_BEFORE: task.get("completed_at")} if task else {}

    @staticmethod
    def _restore_completed_at(item) -> None:
        """Put back the completion time an untick cleared, so undo keeps the original day."""
        try:
            item_id = int(item["item_id"])
            value = item[_COMPLETED_AT_BEFORE]
            if item.get("source") == "directive":
                from calendar_app.infrastructure.db import directive_repo

                restored = directive_repo.restore_directive_completed_at(item_id, value)
            else:
                from calendar_app.infrastructure.db import task_repo

                restored = task_repo.restore_task_completed_at(item_id, value)
        except Exception:
            logger.exception("Failed to restore completed_at for %s", item.get("item_id"))
            return
        if not restored:
            # The status is back; only the completion time keeps the undo time.
            logger.warning("completed_at was not restored for %s", item.get("item_id"))

    def set_item_completed(self, item, completed):
        if not item.get("item_id"):
            return
        previous = str(item.get("status") or "pending")
        status = "completed" if completed else self._reopened_status(item)
        # The untick clears completed_at; without it undo would stamp the undo time and an
        # item completed on another day would count as completed today.
        stamp = {}
        if not completed and previous == "completed":
            stamp = self._stored_completed_at(item)
        if self._write_status(item, status):
            # Keep the item as written, so undo knows the current status and a failed
            # undo puts the check back to what the database still holds.
            self._undo_completion = (
                dict(item, status=status, completed=completed, **stamp),
                previous,
            )
            status_labels = {
                "completed": t("status.completed", "완료"),
                _REOPEN_STATUS: t("status.in_progress", "진행 중"),
            }
            self.widget.show_feedback(
                t(
                    "widget_mode.saved_status_named",
                    "{status} 상태로 저장했습니다. · “{name}”",
                    name=_safe_text(item.get("title")) or t("widget_mode.untitled", "제목 없음"),
                    status=status_labels.get(status, t("status.pending", "대기")),
                ),
                undo=True,
            )

    def _restore_status(self, item, previous) -> bool:
        """Undo: write the previous status, through in progress when the policy forbids the jump."""
        current = str(item.get("status") or "")
        via_reopen = self._blocks_direct_status(item, current, previous) and not (
            self._blocks_direct_status(item, current, _REOPEN_STATUS)
            or self._blocks_direct_status(item, _REOPEN_STATUS, previous)
        )
        if via_reopen:
            if not self._write_status(item, _REOPEN_STATUS, refresh=False):
                return False
            # The database now holds in progress: a failed second step or a retried
            # undo must start from there.
            item = dict(item, status=_REOPEN_STATUS, completed=False)
            self._undo_completion = (item, previous)
        if self._write_status(item, previous, refresh=False):
            if previous == "completed" and _COMPLETED_AT_BEFORE in item:
                self._restore_completed_at(item)
            self.force_refresh()
            return True
        if via_reopen:
            self.force_refresh()
        return False

    def undo_completion(self):
        if self._undo_completion is None:
            return
        item, previous = self._undo_completion
        if self._restore_status(item, previous):
            self._undo_completion = None
            self.widget.show_feedback(
                t(
                    "widget_mode.undone_named",
                    "이전 상태로 되돌렸습니다. · “{name}”",
                    name=_safe_text(item.get("title")) or t("widget_mode.untitled", "제목 없음"),
                )
            )

    def _effective_status(self, source, item_id, status):
        key = (source, item_id)
        override = self._status_overrides.get(key)
        if override == status:
            self._status_overrides.pop(key, None)
        return override if override is not None else status

    def _loading_delayed(self):
        if self.is_visible() and self._cache_refresh_pending:
            self.widget.set_data_state("delayed")
            self.widget.update_agenda(self.widget._last_items)

    def retry_refresh(self):
        self._load_timer.stop()
        self.main_window.schedule_panel_refresh(center=True, right=True)
        self.force_refresh()

    def save_position(self, pos: QPoint) -> None:
        del pos
        self._save_geometry()

    def save_size(self, size: QSize) -> None:
        if self._restoring_geometry:
            return
        layout_id = self.widget.active_layout_id() if self.widget is not None else "stacked"
        self.main_window.settings.setValue(
            self._layout_size_key(layout_id, self._calendar_visible_for_layout(layout_id)), size
        )
        self._save_geometry(size_override=size)

    def _save_geometry(self, *, size_override: QSize | None = None) -> None:
        if self.widget is None or self._restoring_geometry:
            return
        if self._displaced_home is not None:
            # Keep the home monitor's position until the user places the window.
            return
        screen = self.widget.screen()
        if screen is None:
            screen_info = best_available_geometry(
                QApplication.screens(), point=self.widget.frameGeometry().center()
            )
            if screen_info is None:
                return
            available, screen_name = screen_info
        else:
            available, screen_name = screen.availableGeometry(), screen.name()
        rect = self.widget.geometry()
        if size_override is not None:
            rect.setSize(size_override)
        raw = serialize_geometry(rect, available, screen_name)
        layout_id = self.widget.active_layout_id()
        self.main_window.settings.setValue(
            geometry_key(
                self._geometry_layout_id(layout_id, self._calendar_visible_for_layout(layout_id))
            ),
            raw,
        )

    def _restore_geometry(self, *, preserve_position_if_new: bool = False) -> None:
        if self.widget is None:
            return
        layout_id = self.widget.active_layout_id()
        calendar_visible = self._calendar_visible_for_layout(layout_id)
        payload = deserialize_geometry(
            self.main_window.settings.value(
                geometry_key(self._geometry_layout_id(layout_id, calendar_visible))
            )
        )
        screen_info = best_available_geometry(
            QApplication.screens(),
            screen_name=str(payload.get("screen") or "") if payload else "",
        )
        if screen_info is None:
            return
        available, _screen_name = screen_info
        if payload is not None:
            target = restore_rect(payload, available)
        else:
            stored_pos = self.main_window.settings.value(self.POSITION_KEY)
            if layout_id == "free":
                from calendar_app.presentation.widgets.widget_free_layout import read_free_layout

                stored_size = self.main_window.settings.value(self._layout_size_key("free"))
                if not isinstance(stored_size, QSize):
                    stored_size = QSize(*read_free_layout(self.main_window.settings)["canvas"])
            else:
                stored_size = self.saved_size_for_layout(
                    get_widget_mode_layout(layout_id), calendar_visible=calendar_visible
                )
            if preserve_position_if_new:
                target = self.widget.geometry()
                target.setSize(stored_size)
                target = clamp_rect(target, available)
            elif isinstance(stored_pos, QPoint):
                target = legacy_rect(stored_pos, stored_size, available)
            else:
                target = self.widget.geometry()
                if layout_id == "free":
                    target.setSize(stored_size)
                target.moveTopLeft(
                    QPoint(available.right() - target.width() - 39, available.top() + 40)
                )
                target = clamp_rect(target, available)
        self._restoring_geometry = True
        try:
            self.widget.setGeometry(target)
            # Layout changes can queue a stale size hint while a collapsed calendar is
            # being expanded. Reapply the persisted size so the restored layout does
            # not grow merely because its internal rows were rearranged.
            self.widget.resize(target.size())
        finally:
            self._restoring_geometry = False

    def _saved_screen_name(self) -> str:
        if self.widget is None:
            return ""
        layout_id = self.widget.active_layout_id()
        payload = deserialize_geometry(
            self.main_window.settings.value(
                geometry_key(
                    self._geometry_layout_id(
                        layout_id, self._calendar_visible_for_layout(layout_id)
                    )
                )
            )
        )
        return str(payload.get("screen") or "") if payload else ""

    def _handle_screen_change(self, _screen=None) -> None:
        if not self.is_visible():
            return
        # The removed screen can still be listed while its signal is delivered.
        screens = [screen for screen in QApplication.screens() if screen is not _screen]
        home = self._saved_screen_name()
        if _screen is not None and home and home not in {screen.name() for screen in screens}:
            # A monitor was unplugged: show the window on a remaining screen but
            # keep its saved place so reconnecting brings it back.
            self._displaced_home = home
        self._fit_widget_on_screen(screens)

    def _fit_widget_on_screen(self, screens=None) -> None:
        screen_info = best_available_geometry(
            QApplication.screens() if screens is None else screens,
            point=self.widget.frameGeometry().center(),
        )
        if screen_info is None:
            return
        available, _screen_name = screen_info
        fitted = clamp_rect(self.widget.geometry(), available)
        if fitted != self.widget.geometry():
            self._restoring_geometry = True
            try:
                self.widget.setGeometry(fitted)
            finally:
                self._restoring_geometry = False
        self._save_geometry()

    def _handle_screen_added(self, screen) -> None:
        self._watch_screen(screen)
        if self._displaced_home is not None:
            self._screen_return_timer.start()

    def _handle_screen_area_change(self, _area=None) -> None:
        if self.is_visible():
            self._fit_widget_on_screen()

    def _return_to_home_screen(self) -> None:
        home = self._displaced_home
        if home is None or not self.is_visible():
            return
        if home not in {screen.name() for screen in QApplication.screens()}:
            return
        self._displaced_home = None
        self._restore_geometry()

    def move_to_screen(self, screen) -> None:
        """Move the window to ``screen`` keeping its relative place and size, then save."""
        if self.widget is None or screen is None:
            return
        current = self.widget.screen()
        source = current.availableGeometry() if current is not None else screen.availableGeometry()
        payload = deserialize_geometry(
            serialize_geometry(self.widget.geometry(), source, current.name() if current else "")
        )
        if payload is None:
            return
        self._displaced_home = None
        self.widget.setGeometry(restore_rect(payload, screen.availableGeometry()))
        self._save_geometry()

    def _calendar_visible_for_layout(self, layout_id: str) -> bool:
        if layout_id == "free":
            return True
        layout_spec = get_widget_mode_layout(layout_id)
        if not any(section == "calendar" for section, *_ in layout_spec.placements):
            return True
        return read_widget_calendar_visibility(self.main_window.settings, layout_spec.layout_id)

    @staticmethod
    def _geometry_layout_id(layout_id: str, calendar_visible: bool) -> str:
        if layout_id == "free":
            return "free"
        return layout_id if calendar_visible else f"{layout_id}_calendar_hidden"

    def _layout_size_key(self, layout_id: str, calendar_visible: bool = True) -> str:
        suffix = "" if calendar_visible or layout_id == "free" else "_calendar_hidden"
        return f"{self.SIZE_KEY}_{layout_id}{suffix}"

    def saved_size_for_layout(self, layout_spec, *, calendar_visible: bool | None = None) -> QSize:
        if calendar_visible is None:
            calendar_visible = self._calendar_visible_for_layout(layout_spec.layout_id)
        stored = self.main_window.settings.value(
            self._layout_size_key(layout_spec.layout_id, calendar_visible)
        )
        if stored is None and layout_spec.layout_id == "stacked" and calendar_visible:
            stored = self.main_window.settings.value(self.SIZE_KEY)
        if isinstance(stored, QSize) and stored.width() > 40 and stored.height() > 40:
            return stored
        width, height = layout_spec.preferred_size
        if not calendar_visible and any(
            section == "calendar" for section, *_ in layout_spec.placements
        ):
            if widget_layout_has_columns(layout_spec):
                width = min(width, 420)
            else:
                height = max(360, height - 170)
        return QSize(width, height)

    def set_surface(self, key: str) -> None:
        write_widget_mode_surface(self.main_window.settings, key)
        if self.widget is not None:
            self.widget._style_signature = None
            self.widget.apply_theme()

        legacy = getattr(self.main_window, "_panel_widget_mode_controller", None)
        panel = getattr(legacy, "_panel", None)
        if panel is not None:
            panel._theme_cache.clear()
            panel.apply_palette(panel._last_scale or 1.0)

    def refresh_theme(self) -> None:
        """Restyle existing rows without changing mode, geometry or data caches."""
        if self.widget is not None:
            self.widget.apply_theme()
            self.widget.update_agenda(self.widget._last_items)
        legacy = getattr(self.main_window, "_panel_widget_mode_controller", None)
        panel = getattr(legacy, "_panel", None)
        if panel is not None:
            panel._theme_cache.clear()
            panel.apply_palette(panel._last_scale or 1.0)

    def set_layout(self, layout_id: str) -> None:
        self._save_geometry()
        from calendar_app.presentation.widgets.widget_free_layout import FREE_LAYOUT_MODE_KEY
        from calendar_app.presentation.widgets.widget_layout_presets import (
            SELECTED_LAYOUT_PRESET_KEY,
        )

        self.main_window.settings.setValue(FREE_LAYOUT_MODE_KEY, "preset")
        self.main_window.settings.setValue(SELECTED_LAYOUT_PRESET_KEY, "")
        write_widget_mode_layout_id(self.main_window.settings, layout_id)
        if self.widget is None:
            return
        self._restoring_geometry = True
        try:
            self.widget.apply_selected_layout(resize_to_layout=True)
        finally:
            self._restoring_geometry = False
        self._restore_geometry()
        self.widget._style_signature = None
        self.widget.apply_theme()

    def apply_saved_setup(self, setup_id: str) -> bool:
        """Switch to a saved layout setup: its layout plus its display options."""
        from calendar_app.presentation.widgets.widget_saved_layouts import (
            SELECTED_SETUP_KEY,
            find_setup,
            read_saved_setups,
            write_setup_options,
        )

        settings = self.main_window.settings
        setup = find_setup(read_saved_setups(settings), setup_id)
        if setup is None:
            return False
        self._save_geometry()
        write_setup_options(settings, setup)
        same_layout = (
            read_widget_mode_layout_id(settings) == setup["layout_id"]
            and self.widget is not None
            and not self.widget._free_layout_active
        )
        if same_layout:
            self._restoring_geometry = True
            try:
                self.widget.apply_selected_layout(resize_to_layout=True, force=True)
            finally:
                self._restoring_geometry = False
            self._restore_geometry()
        else:
            self.set_layout(setup["layout_id"])
        settings.setValue(SELECTED_SETUP_KEY, setup["id"])
        return True

    def layout_choices(self) -> list[tuple[str, str, str]]:
        """Ordered (kind, id, label) for the 배치 menu and Ctrl+1-9.

        Built-in layouts first, then saved setups, then older free-layout presets.
        """
        from calendar_app.presentation.widgets.widget_layout_presets import read_layout_presets
        from calendar_app.presentation.widgets.widget_saved_layouts import read_saved_setups

        settings = self.main_window.settings
        choices = [
            ("layout", spec.layout_id, t(spec.label_key, spec.label_default))
            for spec in widget_mode_layouts()
            if not spec.layout_id.startswith("user_layout_")
        ]
        choices += [("setup", item["id"], item["name"]) for item in read_saved_setups(settings)]
        choices += [("preset", item["id"], item["name"]) for item in read_layout_presets(settings)]
        return choices

    def apply_layout_choice(self, kind: str, choice_id: str) -> bool:
        if kind == "layout":
            from calendar_app.presentation.widgets.widget_saved_layouts import SELECTED_SETUP_KEY

            self.set_layout(choice_id)
            self.main_window.settings.setValue(SELECTED_SETUP_KEY, "")
            return True
        if kind == "setup":
            return self.apply_saved_setup(choice_id)
        return bool(self.apply_layout_preset(choice_id))

    def apply_layout_preset(self, preset_id):
        from calendar_app.presentation.widgets.widget_layout_presets import (
            SELECTED_LAYOUT_PRESET_KEY,
            get_layout_preset,
            read_layout_presets,
        )

        settings = self.main_window.settings
        preset = get_layout_preset(read_layout_presets(settings), preset_id)
        if preset is None:
            return False
        self.apply_free_layout(preset["layout"])
        settings.setValue(SELECTED_LAYOUT_PRESET_KEY, preset["id"])
        if hasattr(settings, "sync"):
            settings.sync()
        return True

    def apply_free_layout(self, data):
        from calendar_app.presentation.widgets.widget_free_layout import (
            FREE_LAYOUT_MODE_KEY,
            write_free_layout,
        )

        self._save_geometry()
        validated = write_free_layout(self.main_window.settings, data)
        self.main_window.settings.setValue(FREE_LAYOUT_MODE_KEY, "free")
        if self.widget is not None:
            self._restoring_geometry = True
            try:
                self.widget.apply_selected_layout(force=True)
                self.widget._style_signature = None
                self.widget.apply_theme()
            finally:
                self._restoring_geometry = False
            if self.main_window.settings.value(geometry_key("free")) is not None:
                self._restore_geometry(preserve_position_if_new=True)
            self.save_size(self.widget.size())
        return validated

    def force_refresh(self) -> None:
        self._cache_refresh_pending = False
        if self.widget is not None:
            self.widget.set_data_state("ready")
        self._last_display_signature = None
        self._items_cache.clear()
        self.refresh_data()

    def open_quick_add_dialog(self) -> None:
        self._open_task_dialog("", default_task_type="schedule")

    def _open_directive_dialog(self) -> None:
        callback = getattr(self.main_window, "open_directive_dialog", None)
        if callable(callback):
            self._run_main_dialog(callback, initial_date=self._current_date())

    def open_work_management(self, start_tab: str = "schedule") -> None:
        callback = getattr(self.main_window, "open_work_management_dialog", None)
        if callable(callback):
            self._run_main_dialog(callback, start_tab=start_tab)

    def handle_quick_add(self, text: str) -> None:
        self._open_task_dialog(text)

    def _open_task_dialog(self, text: str, *, default_task_type: str = "directive") -> None:
        if default_task_type == "directive":
            self._open_directive_dialog()
            return
        if not hasattr(self.main_window, "open_task_dialog"):
            return
        target_date = self._current_date()
        time_str, name = _parse_quick_add_text(text) if text else (None, "")
        kwargs = {
            "initial_date": target_date,
            "task_type": "schedule" if time_str else default_task_type,
            "prefill_dict": {"name": name} if name else {},
        }
        if time_str:
            kwargs["initial_time"] = time_str
        self._run_main_dialog(self.main_window.open_task_dialog, **kwargs)

    def set_target_date(self, target: QDate) -> None:
        if not isinstance(target, QDate) or not target.isValid():
            return
        if self.widget is not None:
            self.widget.clear_feedback()
        self._sync_main_context_date(target)
        self._cache_refresh_pending = False
        self.refresh_data()

    def _cache_signature(self, cache, *row_keys: str) -> tuple:
        if not isinstance(cache, dict):
            return (None,)
        parts = [
            id(cache),
            cache.get("range_start"),
            cache.get("range_end"),
            cache.get("context_date"),
        ]
        for key in row_keys:
            rows = cache.get(key)
            if rows is None:
                rows = ()
            try:
                count = len(rows)
            except Exception:
                count = 0
            parts.extend((key, id(rows), count))
        return tuple(parts)

    def _display_signature(self, target: QDate) -> tuple:
        return (
            target.toString("yyyy-MM-dd"),
            str(self.main_window.settings.value("widget_mode_calendar_scope", "")),
            self._cache_signature(
                getattr(self.main_window, "_latest_calendar_range_data", None), "rows"
            ),
            self._cache_signature(getattr(self.main_window, "_latest_agenda_data", None), "rows"),
            self._cache_signature(
                getattr(self.main_window, "_latest_directive_data", None),
                "routine_rows",
                "directive_rows",
            ),
        )

    def _get_cached_items(self, signature: tuple) -> list[dict[str, object]] | None:
        items = self._items_cache.get(signature)
        if items is None:
            return None
        self._items_cache.pop(signature, None)
        self._items_cache[signature] = items
        return [dict(item) for item in items]

    def _remember_items(self, signature: tuple, items: list[dict[str, object]]) -> None:
        self._items_cache.pop(signature, None)
        self._items_cache[signature] = [dict(item) for item in items]
        while len(self._items_cache) > 21:
            oldest_key = next(iter(self._items_cache))
            self._items_cache.pop(oldest_key, None)

    def next_schedule_after(self, target: QDate):
        """The first schedule after ``target`` in the loaded calendar range, or None.

        Returns ``(date, time_text, name)``. Only the cached range is searched, so an
        empty day never triggers a database query.
        """
        from calendar_app.domain.widget_workspace import (
            CALENDAR_SCOPE_KEY,
            calendar_matches,
            calendar_scope,
        )

        cache = getattr(self.main_window, "_latest_calendar_range_data", None)
        first, last = self._cache_bounds(cache)
        if not (first.isValid() and last.isValid()) or not isinstance(target, QDate):
            return None
        selected_calendars = calendar_scope(self.main_window.settings.value(CALENDAR_SCOPE_KEY, ""))
        best = None
        for row in cache.get("rows", []):
            if not isinstance(row, dict) or not calendar_matches(row, selected_calendars):
                continue
            start_qd = _parse_qdate(row.get("deadline") or row.get("target_date"))
            if not start_qd.isValid() or start_qd <= target:
                continue
            key = (
                _safe_text(row.get("deadline")) or start_qd.toString("yyyy-MM-dd"),
                int(row.get("id") or 0),
            )
            if best is None or key < best[0]:
                best = (key, start_qd, row)
        if best is None:
            return None
        _key, day, row = best
        all_day = row.get("all_day") is not None and _schedule_is_all_day(row)
        when = (
            t("widget_mode.all_day", "종일")
            if all_day
            else _format_widget_datetime_label(row.get("deadline"), reference_date=day)
        )
        name = _safe_text(row.get("name")) or t("widget_mode.untitled", "제목 없음")
        return day, when, name

    def _marked_schedule_dates(self) -> frozenset[str]:
        """Days in the cached calendar range that have schedules (yyyy-MM-dd)."""
        from calendar_app.domain.widget_workspace import (
            CALENDAR_SCOPE_KEY,
            calendar_matches,
            calendar_scope,
        )

        cache = getattr(self.main_window, "_latest_calendar_range_data", None)
        first, last = self._cache_bounds(cache)
        if not (first.isValid() and last.isValid()):
            return frozenset()
        selected_calendars = calendar_scope(self.main_window.settings.value(CALENDAR_SCOPE_KEY, ""))
        marked: set[str] = set()
        for row in cache.get("rows", []):
            if not isinstance(row, dict) or not calendar_matches(row, selected_calendars):
                continue
            start_qd = _parse_qdate(row.get("deadline") or row.get("target_date"))
            if not start_qd.isValid():
                continue
            end_qd = _parse_qdate(
                row.get("end_date")
                or row.get("end_time")
                or row.get("deadline")
                or row.get("target_date")
            )
            if not end_qd.isValid() or end_qd < start_qd:
                end_qd = start_qd
            day = max(start_qd, first)
            stop = min(end_qd, last)
            while day <= stop:
                marked.add(day.toString("yyyy-MM-dd"))
                day = day.addDays(1)
        return frozenset(marked)

    def _schedule_rows_for_date(self, target: QDate) -> list[dict]:
        from calendar_app.domain.widget_workspace import (
            CALENDAR_SCOPE_KEY,
            calendar_matches,
            calendar_scope,
        )

        selected_calendars = calendar_scope(self.main_window.settings.value(CALENDAR_SCOPE_KEY, ""))
        calendar_cache = getattr(self.main_window, "_latest_calendar_range_data", None)
        agenda_cache = getattr(self.main_window, "_latest_agenda_data", None)
        if self._cache_covers_date(calendar_cache, target):
            rows = calendar_cache.get("rows", [])
        elif self._cache_covers_date(agenda_cache, target):
            rows = agenda_cache.get("rows", [])
        else:
            rows = []

        matched = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if not calendar_matches(row, selected_calendars):
                continue
            start_qd = _parse_qdate(row.get("deadline") or row.get("target_date"))
            end_qd = _parse_qdate(
                row.get("end_date")
                or row.get("end_time")
                or row.get("deadline")
                or row.get("target_date")
            )
            if not start_qd.isValid():
                continue
            if not end_qd.isValid() or end_qd < start_qd:
                end_qd = start_qd
            if start_qd <= target <= end_qd:
                matched.append(row)
        return sorted(
            matched,
            key=lambda row: (
                _safe_text(row.get("deadline")) or "9999-99-99 99:99",
                int(row.get("id") or 0),
            ),
        )

    def _work_items_for_date(self, target: QDate) -> list[dict[str, object]]:
        cache = getattr(self.main_window, "_latest_directive_data", None)
        if not self._directive_cache_matches_date(target) or not isinstance(cache, dict):
            return []

        items = []
        routine_items = []
        show_completed = (
            str(self.main_window.settings.value("widget_mode_show_completed", "false")).lower()
            == "true"
        )
        for row in cache.get("routine_rows", []) or []:
            if not isinstance(row, dict):
                continue
            raw_status = _normalize_status(row.get("status"))
            if row.get("is_completed") in (1, True):
                raw_status = "completed"
            status = self._effective_status("task", row.get("id"), raw_status)
            completed = status in {"done", "completed"}
            if completed and not show_completed:
                continue
            due_qd = _parse_qdate(
                row.get("period_end") or row.get("deadline") or row.get("target_date")
            )
            target_qd = _parse_qdate(row.get("target_date"))
            if (due_qd.isValid() and due_qd == target) or (
                target_qd.isValid() and target_qd == target
            ):
                routine_items.append(
                    {
                        "title": _safe_text(row.get("name"))
                        or t("widget_mode.untitled", "Untitled"),
                        "time": "",
                        "is_task": True,
                        "item_kind": "work",
                        "item_id": row.get("id"),
                        "source": "task",
                        "status": status,
                        "completed": completed,
                        "color": _row_event_color(row),
                        "priority": row.get("priority"),
                    }
                )

        directive_items = []
        overdue_directive_items = []
        undated_directive_items = []
        done_statuses = {"done", "completed", "deferred", "canceled", "cancelled"}
        # Directives completed on this day stay in the overdue and no-deadline sections.
        completed_today = cache.get("completed_directive_ids") or ()
        for row in cache.get("directive_rows", []) or []:
            if not isinstance(row, (tuple, list)) or len(row) < 5:
                continue
            raw_status = _normalize_status(row[2])
            status = self._effective_status("directive", row[0], raw_status)
            completed = status in {"done", "completed"}
            if status in done_statuses and not (completed and show_completed):
                continue
            deadline_qd = _parse_qdate(row[4])
            directive_item = {
                "title": _safe_text(row[1]) or t("widget_mode.untitled", "Untitled"),
                "time": "",
                "is_task": True,
                "item_kind": "work",
                "item_id": row[0],
                "source": "directive",
                "status": status,
                "completed": completed,
                "color": row[6] if len(row) > 6 else None,
            }
            if deadline_qd.isValid() and deadline_qd == target:
                directive_items.append(directive_item)
            elif target == QDate.currentDate() and (
                not completed
                or row[0] in completed_today
                # Just completed here: the cache holds the old row until it is republished.
                or raw_status not in {"done", "completed"}
            ):
                if deadline_qd.isValid() and deadline_qd < target:
                    directive_item["time"] = _format_compact_date_with_weekday(deadline_qd)
                    overdue_directive_items.append(directive_item)
                elif not deadline_qd.isValid():
                    undated_directive_items.append(directive_item)

        if routine_items:
            items.append(
                {
                    "title": t("widget_mode.section_routine_today", "Work"),
                    "is_section": True,
                    "section_kind": "work",
                }
            )
            items.extend(routine_items)
        if directive_items:
            items.append(
                {
                    "title": t("widget_mode.section_directive_today", "Directive"),
                    "is_section": True,
                    "section_kind": "work",
                }
            )
            items.extend(directive_items)
        if overdue_directive_items:
            items.append(
                {
                    "title": t("widget_mode.section_directive_overdue", "기한 지난 지시·협조"),
                    "is_section": True,
                    "section_kind": "work",
                }
            )
            items.extend(overdue_directive_items)
        if undated_directive_items:
            items.append(
                {
                    "title": t("widget_mode.section_directive_no_deadline", "기한 없는 지시·협조"),
                    "is_section": True,
                    "section_kind": "work",
                }
            )
            items.extend(undated_directive_items)
        return items

    def _schedule_items_for_date(self, target: QDate) -> list[dict[str, object]]:
        rows = self._schedule_rows_for_date(target)
        if not rows:
            return []
        items = [
            {
                "title": t("widget_mode.filter_schedule", "일정"),
                "is_section": True,
                "section_kind": "schedule",
            }
        ]
        from calendar_app.presentation.theme.task_glyphs import is_completed_row

        # Done schedules follow the 완료 포함 toggle like work items (they used to
        # look identical to open ones).
        show_completed = (
            str(self.main_window.settings.value("widget_mode_show_completed", "false")).lower()
            == "true"
        )
        for row in rows:
            completed = is_completed_row(row)
            if completed and not show_completed:
                continue
            explicit_all_day = row.get("all_day") is not None and _schedule_is_all_day(row)
            items.append(
                {
                    "title": _safe_text(row.get("name")) or t("widget_mode.untitled", "Untitled"),
                    "time": (
                        t("widget_mode.all_day", "종일")
                        if explicit_all_day
                        else _format_widget_datetime_label(
                            row.get("deadline"), reference_date=target
                        )
                    ),
                    "is_task": False,
                    "item_kind": "schedule",
                    "item_id": row.get("id"),
                    "source": "task",
                    "read_only": bool(row.get("read_only") or row.get("is_subscription")),
                    "color": _row_event_color(row),
                    "priority": row.get("priority"),
                    "is_subscription": bool(row.get("is_subscription")),
                    "completed": completed,
                }
            )
        if len(items) == 1:
            return []
        return items

    def _ensure_cache_coverage(self, target: QDate) -> bool:
        self._sync_main_context_date(target)
        has_schedule = self._cache_covers_date(
            getattr(self.main_window, "_latest_calendar_range_data", None), target
        ) or self._cache_covers_date(getattr(self.main_window, "_latest_agenda_data", None), target)
        has_work = self._directive_cache_matches_date(target)
        if has_schedule and has_work:
            self._cache_refresh_pending = False
            self._load_timer.stop()
            return True
        if self._cache_refresh_pending:
            return False
        if hasattr(self.main_window, "schedule_panel_refresh"):
            self.main_window.schedule_panel_refresh(center=not has_schedule, right=not has_work)
        self._cache_refresh_pending = True
        self._load_timer.start(10000)
        return False

    def refresh_data(self):
        if self.widget is None or not self.widget.isVisible():
            return

        self.widget.apply_theme()
        target = self._current_date()
        self.widget.update_header(target)
        self.widget.cal_grid.set_marked_dates(self._marked_schedule_dates())
        if not self._ensure_cache_coverage(target):
            if self.widget._data_state != "delayed":
                self.widget.set_data_state("loading")
        else:
            self.widget.set_data_state("ready")

        signature = self._display_signature(target)
        if signature == self._last_display_signature and self.widget._last_render_key is not None:
            return

        items = self._get_cached_items(signature)
        if items is None:
            items = []
            items.extend(self._schedule_items_for_date(target))
            items.extend(self._work_items_for_date(target))
            self._remember_items(signature, items)

        self._last_display_signature = signature
        self.widget.update_agenda(items)
