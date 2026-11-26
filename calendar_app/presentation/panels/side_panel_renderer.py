# -*- coding: utf-8 -*-
import logging

from PyQt6.QtCore import QDate, QEvent, QLocale, QObject, QSize, Qt, QTimer
from PyQt6.QtGui import QActionGroup, QColor, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from calendar_app.domain.routine_cycle import cycle_display_name, cycle_order_value
from calendar_app.domain.task_constants import (
    PRIORITY_MENU_ITEMS,
    STATUS_MENU_ITEMS,
)
from calendar_app.domain.task_status_view import normalize_status as _normalize_task_status
from calendar_app.infrastructure.db import (
    calendar_repo,
    checklist_repo,
    directive_repo,
    search_repo,
)
from calendar_app.infrastructure.google_sync.common import is_gcal_enabled
from calendar_app.infrastructure.i18n import t
from calendar_app.presentation.dialogs.dialog_emoji import apply_dialog_title
from calendar_app.presentation.locale_names import calendar_display_name, weekday_name
from calendar_app.presentation.theme.task_glyphs import (
    chip_alert_color,
    chip_meta_color,
    chip_palette,
    chip_priority_qicon,
    chip_status_qicon,
    event_qicon,
    is_completed_row,
    priority_qicon,
    status_qicon,
)
from calendar_app.presentation.theme.ui_tokens import get_ui_shape_tokens
from calendar_app.presentation.widgets.schedule_info import build_schedule_hover_html
from calendar_app.presentation.widgets.ui_components import install_hover_info
from calendar_app.shared.color_utils import derive_text_palette, parse_hex_color, rgba_from_qcolor
from calendar_app.shared.icon_map import ICON
from calendar_app.shared.icon_map import icon as _ic
from calendar_app.shared.icon_map import strip_leading_emoji as _se
from calendar_app.shared.qt_helpers import find_parent_dock
from calendar_app.shared.search_utils import clean_display_text as _tooltip_text_without_tags
from calendar_app.shared.search_utils import matches_search_query
from calendar_app.shared.theme_settings import (
    get_text_theme_and_panel_base,
    get_theme_color,
)
from calendar_app.shared.theme_settings import (
    panel_palette as _panel_palette,
)
from calendar_app.shared.typography import get_typography_scale
from calendar_app.shared.ui_tokens import get_ui_tokens

logger = logging.getLogger(__name__)
_panel_calendar_cache = None  # dict | None: {calendar_id: color}


def _font_role(role="body"):
    """Keep panel text on the application's shared, point-based type ramp."""
    app = QApplication.instance()
    base = app.font().pointSizeF() if app is not None else None
    scale = get_typography_scale(base_pt=base if base and base > 0 else 11)
    return f"{getattr(scale, role + '_pt'):g}pt"


def _shape_tokens() -> dict:
    return get_ui_shape_tokens()


def _semantic_tokens(tokens=None) -> dict:
    merged = dict(get_ui_tokens())
    if tokens:
        merged.update(tokens)
    return merged


def _calendar_color_for_task(task: dict) -> str | None:
    """Resolve fallback calendar color for subscription or linked calendar tasks."""
    global _panel_calendar_cache
    if _panel_calendar_cache is None:
        try:
            from calendar_app.infrastructure.db.calendar_repo import list_calendars

            _panel_calendar_cache = {
                c["id"]: c.get("color") for c in list_calendars(include_inactive=True)
            }
        except Exception:
            _panel_calendar_cache = {}
    cal_id = task.get("calendar_id")
    if not cal_id:
        src = task.get("gcal_source_calendar_id")
        if src:
            cal_id = f"gcal::{src}"
    if cal_id:
        return _panel_calendar_cache.get(cal_id)
    return None


def invalidate_panel_calendar_cache():
    global _panel_calendar_cache
    _panel_calendar_cache = None


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------


class _PanelItemFilter(QObject):
    """Separate single-click selection from double-click open behavior."""

    def __init__(self, app, tid, is_directive, main_handler):
        super().__init__()
        self._app = app
        self._tid = tid
        self._is_directive = is_directive
        self._main_handler = main_handler
        self._pending_single_click = False
        self._pending_ctrl = False
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.timeout.connect(self._flush_single_click)

    def _flush_single_click(self):
        if self._pending_single_click:
            _handle_panel_item_click(self._app, self._tid, self._is_directive, self._pending_ctrl)
        self._pending_single_click = False

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                self._pending_single_click = True
                self._pending_ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                interval = 250
                app = QApplication.instance()
                if app is not None:
                    interval = max(200, int(app.doubleClickInterval()))
                self._single_click_timer.start(interval)
                # Keep press events flowing so Qt can still detect true double-clicks.
                return False
        elif (
            event.type() == QEvent.Type.MouseButtonDblClick
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._single_click_timer.stop()
            self._pending_single_click = False
            if self._main_handler:
                self._main_handler()
            return True
        return False


def _handle_panel_item_click(app, tid, is_directive, ctrl):
    """Update task or directive selection state from panel item clicks."""
    if not hasattr(app, "selected_task_ids"):
        app.selected_task_ids = set()
    if not hasattr(app, "selected_directive_ids"):
        app.selected_directive_ids = set()

    selected = app.selected_directive_ids if is_directive else app.selected_task_ids

    if ctrl:
        if tid in selected:
            selected.discard(tid)
        else:
            selected.add(tid)
    else:
        app.selected_task_ids.clear()
        app.selected_directive_ids.clear()
        selected.add(tid)

    if hasattr(app, "_update_selection_visuals"):
        # Keeps calendar buttons, panel cards and the selection bar in step.
        app._update_selection_visuals()
        return
    _refresh_panel_selection_visuals(app)
    if hasattr(app, "update_task_selection_status"):
        app.update_task_selection_status()


def _apply_panel_item_style(container, selected, bg_color):
    """Style a panel row as the same translucent event chip used in the calendar.

    The fill, border and left bar are tints of the event/calendar colour
    (task_glyphs.chip_palette); a selected row switches to the accent fill.
    """
    container.setProperty("panelItemSelected", bool(selected))
    container.setAccessibleDescription(t("calendar.selected_state", "선택됨") if selected else "")
    tokens = _semantic_tokens()
    chip = chip_palette(bg_color, tokens)
    agenda = bool(container.property("agendaCard"))
    if not container.objectName():
        container.setObjectName("panelEventChip")
    name = container.objectName()
    # One corner radius for every panel card (the user's shape preset), so the
    # selected-day agenda card no longer stands apart with its own rounding.
    radius = f"{int(_shape_tokens().get('panel_item_radius', 0))}px"
    margin = "3px 4px" if agenda else "1px 4px"
    _tc = get_theme_color()

    if selected:
        background = _tc_rgba(PANEL_SELECTED_FILL_ALPHA)
        hover_background = _tc_rgba(PANEL_SELECTED_HOVER_FILL_ALPHA)
        border = _tc
        hover_border = _tc
        bar_width = "4px"
    else:
        background = chip["fill"]
        hover_background = chip["hover"]
        border = chip["border"]
        hover_border = chip["bar"]
        bar_width = "3px"

    container.setStyleSheet(f"""
        QFrame#{name} {{
            background-color: {background};
            border: 1px solid {border};
            border-left: {bar_width} solid {chip["bar"]};
            border-radius: {radius};
            margin: {margin};
        }}
        QFrame#{name}:hover {{
            background-color: {hover_background};
            border: 1px solid {hover_border};
            border-left: {bar_width} solid {chip["bar"]};
        }}
    """)


def _refresh_panel_selection_visuals(app):
    """Refresh selection styling for all visible panel task and directive items."""
    task_sel = getattr(app, "selected_task_ids", set())
    dir_sel = getattr(app, "selected_directive_ids", set())
    import contextlib

    # Only cards whose state changed are restyled: setStyleSheet on every card
    # was most of the cost of a Ctrl+click toggle.
    for frames, selection in (
        (getattr(app, "_panel_task_frames", {}), task_sel),
        (getattr(app, "_panel_directive_frames", {}), dir_sel),
    ):
        for item_id, (container, bg_color) in list(frames.items()):
            with contextlib.suppress(RuntimeError):
                selected = item_id in selection
                if container.property("panelItemSelected") != selected:
                    _apply_panel_item_style(container, selected, bg_color)


def clear_panel_selections(app):
    """Clear panel selections and return whether any selection actually changed."""
    changed = bool(getattr(app, "selected_task_ids", None)) or bool(
        getattr(app, "selected_directive_ids", None)
    )
    if hasattr(app, "selected_task_ids"):
        app.selected_task_ids.clear()
    if hasattr(app, "selected_directive_ids"):
        app.selected_directive_ids.clear()
    if changed and hasattr(app, "_update_selection_visuals"):
        app._update_selection_visuals()
    elif changed:
        _refresh_panel_selection_visuals(app)
        if hasattr(app, "update_task_selection_status"):
            app.update_task_selection_status()
    return changed


PANEL_SELECTED_FILL_ALPHA = 72
PANEL_SELECTED_HOVER_FILL_ALPHA = 92


def _tc_rgba(alpha_0_to_255: int) -> str:
    """테마 컬러에 알파값을 적용한 rgba 문자열을 반환합니다."""
    c = QColor(get_theme_color())
    if not c.isValid():
        c = QColor("#4da6ff")
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha_0_to_255})"


def _box_bg(color_hex, alpha=160):
    if not color_hex:
        return "rgba(28, 28, 36, 160)"
    try:
        c = QColor(color_hex)
        if not c.isValid():
            return "rgba(28, 28, 36, 160)"
        return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"
    except Exception:
        return "rgba(28, 28, 36, 160)"


def _color_rgba(color_hex, alpha=255, fallback="#4da6ff"):
    return rgba_from_qcolor(parse_hex_color(color_hex or fallback, fallback), alpha)


def _panel_text_palette() -> dict:
    """Return panel text palette dict (primary/secondary/muted/accent)."""
    from calendar_app.shared.theme_snapshot import cached_in_scope

    def build(cfg):
        text_theme, _ = get_text_theme_and_panel_base(cfg)
        return derive_text_palette(str(text_theme), get_theme_color(cfg))

    return cached_in_scope("panel_text_palette", build)


def _panel_text_color() -> str:
    """패널 텍스트기본 색"""
    return _panel_text_palette()["text_primary"]


def _panel_text_secondary() -> str:
    """패널 蹂댁“ 텍스트 색"""
    return _panel_text_palette()["text_secondary"]


def _panel_text_muted() -> str:
    """패널 흐릿한 보조 텍스트 색"""
    return _panel_text_palette()["text_muted"]


def _panel_text_faint() -> str:
    """패널 가장 희미한 텍스트/비활성 텍스트 색"""
    return _panel_text_palette()["text_faint"]


def _app_locale() -> QLocale:
    # QLocale default is set by I18nManager._apply_qt_locale() at startup
    return QLocale()


def _localized_weekday_short(qd: QDate) -> str:
    return weekday_name(qd.dayOfWeek() - 1, locale=_app_locale())


def _panel_surface_style(tokens=None, shape=None):
    pal = _panel_palette()
    semantic = _semantic_tokens(tokens)
    if tokens:
        pal.update({"surface_bg": semantic.get("bg_main", pal["surface_bg"])})
    shape = dict(shape or _shape_tokens())
    surface_radius = int(shape.get("panel_surface_radius", 0))
    # The gaps between docks share the panels' surface, so this outline is what
    # separates one panel from the next; the calendar surface draws the same one.
    return f"""
        QFrame#panel_surface {{
            background-color: {pal["surface_bg"]};
            border-radius: {surface_radius}px;
            border: 1px solid {semantic.get("divider", "rgba(255,255,255,0.08)")};
        }}
    """


def _panel_toolbar_style():
    pal = _panel_palette()
    shape = _shape_tokens()
    toolbar_radius = int(shape.get("panel_toolbar_radius", 0))
    return f"""
        QWidget#panel_toolbar {{
            background-color: {pal["surface_bg"]};
            border-radius: {toolbar_radius}px;
            border: none;
        }}
    """


def refresh_panel_surfaces(app):
    """Repaint every side panel's surface and title bar for the current opacity.

    Called in the same pass as the top bar and calendar surface, so an opacity
    or wallpaper-floor change never leaves one panel lighter than the others
    while it waits for its scheduled re-render.
    """
    from PyQt6.QtWidgets import QWidget

    if not hasattr(app, "findChildren"):
        return 0
    changed = 0
    surface_style = _panel_surface_style()
    toolbar_style = _panel_toolbar_style()
    for widget, style in [
        *((w, surface_style) for w in app.findChildren(QFrame, "panel_surface")),
        *((w, toolbar_style) for w in app.findChildren(QWidget, "panel_toolbar")),
    ]:
        try:
            if widget.styleSheet() != style:
                widget.setStyleSheet(style)
                changed += 1
        except RuntimeError:
            continue
    return changed


def _panel_scroll_style():
    return "QScrollArea { background: transparent; border: none; }"


def _toolbar_button_style(tokens=None, shape=None):
    tokens = _semantic_tokens(tokens) if tokens else {}
    txt = tokens.get("text_secondary", _panel_text_secondary())
    shape = dict(shape or _shape_tokens())
    btn_radius = int(shape.get("panel_toolbar_button_radius", 0))
    hover_bg = tokens.get("bg_item_hover", "rgba(255, 255, 255, 0.08)")
    hover_border = tokens.get("border", "rgba(255, 255, 255, 0.06)")
    hover_txt = tokens.get("text_primary", _panel_text_color())
    return f"""
        QPushButton {{
            color: {txt};
            background-color: transparent;
            font-weight: bold;
            font-size: {_font_role()};
            border-radius: {btn_radius}px;
            padding: 2px 7px;
            border: none;
            min-width: 24px;
            min-height: 22px;
        }}
        QPushButton:hover {{
            background-color: {hover_bg};
            border: 1px solid {hover_border};
            color: {hover_txt};
        }}
    """


def _panel_menu_style(tokens=None, shape=None):
    tokens = _semantic_tokens(tokens) if tokens else {}
    from PyQt6.QtCore import QSettings

    if tokens:
        menu_bg = tokens.get("bg_alt", _panel_palette()["surface_bg"])
        menu_txt = tokens.get("text_secondary", _panel_text_secondary())
        menu_muted = tokens.get("text_muted", _panel_text_muted())
        menu_disabled = tokens.get("text_faint", _panel_text_faint())
        menu_border = tokens.get("accent_border", tokens.get("border", "rgba(255, 255, 255, 18)"))
    else:
        s = QSettings("kimhyojin", "Dark Calendar")
        base = QColor(str(s.value("panel_base_color", "#1c1c1c")))
        if not base.isValid():
            base = QColor("#1c1c1c")
        opacity_raw = s.value("last_opacity", 200, type=int)
        if opacity_raw <= 100:
            opacity_raw = int(opacity_raw * 255 / 100)
        opacity = max(0.0, min(1.0, opacity_raw / 255.0))
        menu_bg = (
            f"rgba({base.red()}, {base.green()}, {base.blue()}, {max(210, int(242 * opacity))})"
        )
        menu_txt = _panel_text_secondary()
        menu_muted = _panel_text_muted()
        menu_disabled = _panel_text_faint()
        menu_border = "rgba(255, 255, 255, 18)"
    sep_color = "rgba(255,255,255,20)"
    sel_txt = _panel_text_color()
    shape = dict(shape or _shape_tokens())
    menu_radius = int(shape.get("panel_menu_radius", 0))
    menu_item_radius = int(shape.get("panel_menu_item_radius", 0))
    return f"""
        QMenu {{
            background-color: {menu_bg};
            color: {menu_txt};
            border: 1px solid {menu_border};
            padding: 4px;
            border-radius: {menu_radius}px;
        }}
        QMenu::item {{
            padding: 6px 24px 6px 10px;
            border-radius: {menu_item_radius}px;
            margin: 2px;
            color: {menu_txt};
        }}
        QMenu::item:selected {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {_tc_rgba(40)}, stop:1 {_tc_rgba(78)});
            border: 1px solid {_tc_rgba(120)};
            color: {sel_txt};
        }}
        QMenu::item:disabled {{
            color: {menu_disabled};
        }}
        QMenu::right-arrow {{
            color: {menu_muted};
        }}
        QMenu::separator {{
            height: 1px;
            background: {sep_color};
            margin: 4px 10px;
        }}
    """


def _directive_group_header(receiver_name):
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(2, 8, 2, 4)
    row.setSpacing(8)

    # The group key is the recipient (dialog field "수신자/담당부서"), so the badge says TO.
    badge = QLabel(t("panel.directive_receiver_badge", "TO"))
    shape = _shape_tokens()
    badge_radius = int(shape.get("panel_group_badge_radius", 0))
    badge.setFixedSize(20, 20)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background-color: {_tc_rgba(30)}; "
        f"border: 1px solid {_tc_rgba(80)}; "
        f"border-radius: {badge_radius}px; "
        f"color: {get_theme_color()}; font-size: {_font_role('caption')};"
    )
    # The square fits "TO"; text wider than its inside (1px border each side) widens
    # it instead of being clipped.
    badge.ensurePolished()
    badge.setFixedWidth(max(20, badge.fontMetrics().horizontalAdvance(badge.text()) + 2))
    row.addWidget(badge)

    name = QLabel(receiver_name)
    name.setStyleSheet(
        f"color: {_panel_text_color()}; font-size: {_font_role('caption')}; font-weight: bold; "
        "background: transparent; border: none; padding: 0 2px 0 0;"
    )
    row.addWidget(name)

    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(
        f"background-color: {_tc_rgba(55)}; border: none; min-height: 1px; max-height: 1px;"
    )
    row.addWidget(line, 1)

    return wrap


def _tip_glyph(glyph: str) -> str:
    """Muted vector glyph for the icon column of a panel tooltip."""
    from calendar_app.presentation.theme.task_glyphs import chip_meta_color, glyph_html

    return glyph_html(glyph, chip_meta_color(_semantic_tokens()), 12)


def _set_glyph(label: QLabel, glyph: str, size: int = 12, color=None):
    """Paint a Font Awesome glyph id on a label (accent colour by default)."""
    from calendar_app.presentation.theme.task_glyphs import glyph_pixmap

    label.setText("")
    pixmap = glyph_pixmap(glyph, color or get_theme_color(), size)
    if pixmap.isNull():
        return
    label.setPixmap(pixmap)


def _deadline_group_header(deadline_text):
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(2, 8, 2, 4)
    row.setSpacing(8)

    badge = QLabel()
    _set_glyph(badge, "fa6s.calendar-day")
    shape = _shape_tokens()
    badge_radius = int(shape.get("panel_group_badge_radius", 0))
    badge.setFixedSize(20, 20)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background-color: {_tc_rgba(30)}; "
        f"border: 1px solid {_tc_rgba(80)}; "
        f"border-radius: {badge_radius}px; "
        f"color: {get_theme_color()}; font-size: {_font_role('caption')};"
    )
    row.addWidget(badge)

    name = QLabel(f"{deadline_text}{t('panel.deadline_suffix', ' 마감')}")
    name.setStyleSheet(
        f"color: {_panel_text_color()}; font-size: {_font_role('caption')}; font-weight: bold; "
        "background: transparent; border: none; padding: 0 2px 0 0;"
    )
    row.addWidget(name)

    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(
        f"background-color: {_tc_rgba(55)}; border: none; min-height: 1px; max-height: 1px;"
    )
    row.addWidget(line, 1)

    return wrap


def _schedule_group_header(label_text, icon="fa6s.calendar-day"):
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(2, 8, 2, 4)
    row.setSpacing(8)

    badge = QLabel()
    _set_glyph(badge, icon)
    shape = _shape_tokens()
    badge_radius = int(shape.get("panel_group_badge_radius", 0))
    badge.setFixedSize(20, 20)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background-color: {_tc_rgba(30)}; "
        f"border: 1px solid {_tc_rgba(80)}; "
        f"border-radius: {badge_radius}px; "
        f"color: {get_theme_color()}; font-size: {_font_role('caption')};"
    )
    row.addWidget(badge)

    name = QLabel(label_text)
    name.setStyleSheet(
        f"color: {_panel_text_color()}; font-size: {_font_role('caption')}; font-weight: bold; "
        "background: transparent; border: none; padding: 0 2px 0 0;"
    )
    row.addWidget(name)

    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(
        f"background-color: {_tc_rgba(55)}; border: none; min-height: 1px; max-height: 1px;"
    )
    row.addWidget(line, 1)

    return wrap


def _routine_group_header(label_text, icon="fa6s.arrows-rotate"):
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(2, 8, 2, 4)
    row.setSpacing(8)

    badge = QLabel()
    _set_glyph(badge, icon)
    shape = _shape_tokens()
    badge_radius = int(shape.get("panel_group_badge_radius", 0))
    badge.setFixedSize(20, 20)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background-color: {_tc_rgba(30)}; "
        f"border: 1px solid {_tc_rgba(80)}; "
        f"border-radius: {badge_radius}px; "
        f"color: {get_theme_color()}; font-size: {_font_role('caption')};"
    )
    row.addWidget(badge)

    name = QLabel(label_text)
    name.setStyleSheet(
        f"color: {_panel_text_color()}; font-size: {_font_role('caption')}; font-weight: bold; "
        "background: transparent; border: none; padding: 0 2px 0 0;"
    )
    row.addWidget(name)

    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(
        f"background-color: {_tc_rgba(55)}; border: none; min-height: 1px; max-height: 1px;"
    )
    row.addWidget(line, 1)

    return wrap


def _normalized_directive_status(status):
    return _normalize_task_status(status)


def _build_checklist_items(app, steps):
    """Return (display_type, items).

    items = [(raw_text, is_completed, handler)] — 번호 prefix는 붙이지 않는다.
    목록형/프로세스형 구분은 렌더러(create_task_box)가 인디케이터로 표현한다.
    """
    if not steps:
        return ("list", [])
    display_type = steps[0].get("display_type", "list")
    items = []
    for step in steps:
        items.append(
            (
                step["item_text"],
                step["is_completed"],
                lambda *args, sid=step["id"]: app.toggle_checklist_item(sid),
            )
        )
    return (display_type, items)


def _toolbar_glyph(glyph: str):
    from calendar_app.presentation.theme.task_glyphs import glyph_icon
    from calendar_app.shared.color_utils import parse_css_color

    color = parse_css_color(_panel_text_color(), "#d8dce4").name(QColor.NameFormat.HexArgb)
    return glyph_icon(glyph, color)


class DockTitleBar(QWidget):
    """Panel title bar with draggable dock behavior."""

    def __init__(
        self,
        title_text,
        title_style=None,
        add_handler=None,
        manage_handler=None,
        help_handler=None,
        icon_text="fa6s.table-list",
        trailing_widget=None,
    ):
        super().__init__()
        self._help_handler = help_handler
        self._dock_ref = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("panel_toolbar")
        self.setStyleSheet(_panel_toolbar_style())
        self.setCursor(Qt.CursorShape.SizeAllCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 8, 4)
        layout.setSpacing(6)

        if trailing_widget is not None and trailing_widget.property("panelTitleControl"):
            layout.addWidget(trailing_widget)
            trailing_widget = None
        else:
            icon = QLabel(icon_text)
            icon.setObjectName("panelTitleGlyph")
            icon.setStyleSheet(
                f"QLabel#panelTitleGlyph {{ color: {get_theme_color()}; font-size: {_font_role('caption')}; "
                "background: transparent; border: none; }"
            )
            if str(icon_text).startswith("fa6s."):
                icon.ensurePolished()
                _set_glyph(icon, icon_text, max(12, min(16, icon.fontMetrics().ascent() + 2)))
            layout.addWidget(icon)

            title = QLabel(title_text)
            if not title_style:
                title_style = f"color: {_panel_text_color()}; font-weight: bold; font-size: {_font_role()}; background: transparent; border: none;"
            title.setStyleSheet(title_style)
            layout.addWidget(title)
        layout.addStretch(1)

        if trailing_widget is not None:
            layout.addWidget(trailing_widget)

        icon_btn_style = (
            _toolbar_button_style()
            + """
            QPushButton {
                min-width: 28px;
                max-width: 28px;
                min-height: 28px;
                max-height: 28px;
                padding: 0px;
            }
            """
        )

        from calendar_app.presentation.main_window.dock_sections.floating_dock_behavior import (
            DockAttachButton,
        )

        # Shown only while the panel floats: the visible way back into the window.
        self._attach_btn = DockAttachButton(
            self, icon=_toolbar_glyph("fa6s.down-left-and-up-right-to-center")
        )
        self._attach_btn.setStyleSheet(icon_btn_style)
        layout.addWidget(self._attach_btn)

        if add_handler:
            add_btn = QPushButton()
            add_btn.setObjectName("panelAddButton")
            add_btn.setIcon(_toolbar_glyph("fa6s.plus"))
            add_btn.setIconSize(QSize(13, 13))
            add_btn.setFixedSize(28, 28)
            add_label = t("panel.toolbar.add")
            add_btn.setToolTip(add_label)
            add_btn.setAccessibleName(add_label)
            add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_btn.setStyleSheet(icon_btn_style)
            add_btn.clicked.connect(add_handler)
            layout.addWidget(add_btn)

        if manage_handler:
            manage_btn = QPushButton()
            manage_btn.setObjectName("panelManageButton")
            manage_btn.setIcon(_toolbar_glyph("fa6s.ellipsis"))
            manage_btn.setIconSize(QSize(14, 14))
            manage_btn.setFixedSize(28, 28)
            manage_label = t("panel.toolbar.manage")
            manage_btn.setToolTip(manage_label)
            manage_btn.setAccessibleName(manage_label)
            manage_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            manage_btn.setStyleSheet(icon_btn_style)
            manage_btn.clicked.connect(manage_handler)
            layout.addWidget(manage_btn)

    def _dock(self):
        return find_parent_dock(self, self._dock_ref)

    def bind_dock(self, dock):
        self._dock_ref = dock
        self._attach_btn.bind(dock)

    def mousePressEvent(self, event: QMouseEvent):
        dock = self._dock()
        if dock:
            dock.mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        dock = self._dock()
        if dock:
            dock.mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        dock = self._dock()
        if dock:
            dock.mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        dock = self._dock()
        if dock:
            # Explicitly toggle floating so double-click works even when tabified.
            dock.setFloating(not dock.isFloating())


def _install_dock_title_bar(dock, title_bar):
    """Put ``title_bar`` on ``dock`` and delete the title bar it replaces.

    QDockWidget.setTitleBarWidget does not delete the previous widget, so every
    panel render used to leave a hidden title bar, its buttons and menu behind.
    """
    old = dock.titleBarWidget()
    dock.setTitleBarWidget(title_bar)
    title_bar.bind_dock(dock)
    if old is not None and old is not title_bar:
        old.deleteLater()


def create_panel(
    app,
    title_text,
    items,
    hotkey_hint=None,
    add_handler=None,
    manage_handler=None,
    title_style=None,
    trailing_widget=None,
):
    icon_map = {
        t("panel.today_schedule", "Today's Schedule"): "fa6s.calendar-day",
        t("panel.this_week_schedule", "이번 주 일정"): "fa6s.calendar-week",
        t("panel.selected_day_schedule", "선택일 일정"): "fa6s.calendar-check",
        t("panel.routine", "Routine Tasks"): "fa6s.arrows-rotate",
        t("panel.directive", "Directions"): "fa6s.bullhorn",
    }
    title_bar = DockTitleBar(
        title_text,
        title_style=title_style,
        add_handler=add_handler,
        manage_handler=manage_handler,
        icon_text=icon_map.get(title_text, "fa6s.table-list"),
        trailing_widget=trailing_widget,
    )

    frame = QFrame()
    frame.setObjectName("panel_surface")
    frame.setStyleSheet(_panel_surface_style())

    if add_handler:

        def dbl_click(_event):
            add_handler()

        frame.mouseDoubleClickEvent = dbl_click

    layout = QVBoxLayout()
    layout.setContentsMargins(8, 8, 8, 8)
    layout.setSpacing(7)

    search_query = (
        getattr(app, "search_edit", None).text() if getattr(app, "search_edit", None) else ""
    )
    for item in items:
        if isinstance(item, QWidget):
            layout.addWidget(item)
            continue

        if isinstance(item, tuple):
            text, handler = item
            if not matches_search_query(search_query, text):
                continue

            btn = QPushButton(text)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            _btn_txt = _panel_text_color()
            _btn_bg = "rgba(255,255,255,0.07)"
            _btn_hover_txt = _panel_text_color()
            btn.setStyleSheet(f"""
                QPushButton {{
                    color: {_btn_txt}; text-align: left; padding: 4px 8px;
                    border: none;
                    border-radius: 0px;
                    background: {_btn_bg};
                    font-size: {_font_role()};
                }}
            """)
            btn.clicked.connect(handler)
            layout.addWidget(btn)
        else:
            lbl = QLabel(str(item))
            _empty_txt = _panel_text_faint()
            lbl.setStyleSheet(
                f"color: {_empty_txt}; padding: 6px 8px; font-size: {_font_role('caption')}; font-style: italic;"
            )
            lbl.setWordWrap(True)
            layout.addWidget(lbl)

    layout.addStretch(1)
    frame.setLayout(layout)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    scroll.setWidget(frame)

    return scroll, title_bar


def _build_panel_empty_state(message, action_label, action_handler):
    tokens = _semantic_tokens()
    frame = QFrame()
    frame.setObjectName("panel_empty_state")
    frame.setStyleSheet(
        f"""
        QFrame#panel_empty_state {{
            background: transparent;
            border: none;
        }}
        QLabel#panel_empty_message {{
            color: {tokens.get("text_muted", tokens.get("text_secondary", "#a8afbb"))};
            background: transparent;
            border: none;
        }}
        QPushButton#panel_empty_action {{
            color: {tokens.get("text_secondary", "#3f4650")};
            background: transparent;
            border: 1px solid transparent;
            border-radius: {tokens.get("button_radius", "8px")};
            padding: 4px 6px;
            margin-left: -6px;
            font-weight: 500;
        }}
        QPushButton#panel_empty_action:hover {{
            color: {tokens.get("text_primary", "#ffffff")};
            background: {tokens.get("bg_hover", "rgba(255,255,255,0.06)")};
            border-color: {tokens.get("border_strong", tokens.get("text_muted", "#a8afbb"))};
        }}
        QPushButton#panel_empty_action:focus {{
            color: {tokens.get("text_secondary", "#c5cfda")};
            border-color: {tokens.get("text_muted", "#a8afbb")};
        }}
        """
    )
    # A quiet note instead of a bordered card: an empty list should not
    # outweigh the calendar next to it. Message and action stack so a
    # narrow dock never clips the action.
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(4, 2, 0, 2)
    layout.setSpacing(0)

    label = QLabel(message)
    label.setObjectName("panel_empty_message")
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    label.setAccessibleName(message)
    layout.addWidget(label)

    button = QPushButton(action_label)
    button.setObjectName("panel_empty_action")
    button.setMinimumHeight(32)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setAccessibleName(action_label)
    button.clicked.connect(action_handler)
    layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
    return frame


def _panel_empty_items(app, message, action_label, action_handler, *, search_query=""):
    if str(search_query or "").strip():
        search_edit = getattr(app, "search_edit", None)
        if search_edit is not None:
            return [
                _build_panel_empty_state(
                    t("panel.empty.search", "검색 결과가 없습니다."),
                    t("panel.empty.clear_search", "검색 지우기"),
                    search_edit.clear,
                )
            ]
    return [_build_panel_empty_state(message, action_label, action_handler)]


def left_panel_mode(app):
    mode = getattr(app, "left_panel_mode", None)
    if mode is None and hasattr(app, "settings"):
        mode = app.settings.value("left_panel_mode", "today")
    return mode if mode in ("today", "week", "selected") else "today"


def set_left_panel_mode(app, mode):
    mode = mode if mode in ("today", "week", "selected") else "today"
    app.left_panel_mode = mode
    if hasattr(app, "settings"):
        app.settings.setValue("left_panel_mode", mode)
    if hasattr(app, "schedule_panel_refresh"):
        app.schedule_panel_refresh(left=True)


def selected_schedule_date(app):
    for date in (getattr(app, "_last_clicked_date", None), getattr(app, "current_date", None)):
        if isinstance(date, QDate) and date.isValid():
            return date
    return QDate.currentDate()


def _build_left_panel_mode_switch(app, mode):
    modes = (
        ("today", t("panel.today_schedule", "Today's Schedule")),
        ("week", t("panel.this_week_schedule", "This Week Schedule")),
        ("selected", t("panel.selected_day_schedule", "선택일 일정")),
    )
    tokens = _semantic_tokens()
    label = next(label for value, label in modes if value == mode)
    button = QToolButton()
    button.setObjectName("schedulePanelMode")
    button.setProperty("panelTitleControl", True)
    # It stands where other panels show their title, so it reads as one: same left
    # edge, color, size and weight, with the menu cue right after the words.
    # The leading space matches the icon-to-title gap of the label-based titles.
    button.setText(f" {label} ▾")
    button.setAccessibleName(label)
    button.setToolTip(label)
    button.setIcon(_ic(ICON.ALL_SCHEDULES, color=tokens["accent"]))
    button.setIconSize(QSize(16, 16))
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    radius = int(_shape_tokens().get("panel_toolbar_button_radius", 0))
    button.setStyleSheet(
        f"""
        QToolButton#schedulePanelMode {{
            color: {_panel_text_color()}; background: transparent;
            border: 1px solid transparent; border-radius: {radius}px;
            font-weight: bold; font-size: {_font_role()};
            padding: 2px 6px 2px 0px; margin-left: -1px;
        }}
        QToolButton#schedulePanelMode:hover {{
            background: {tokens.get("bg_item_hover", "rgba(255, 255, 255, 0.08)")};
        }}
        QToolButton#schedulePanelMode::menu-indicator {{ image: none; width: 0px; }}
        """
    )
    menu = QMenu(button)
    menu.setStyleSheet(_panel_menu_style())
    group = QActionGroup(menu)
    group.setExclusive(True)
    for value, label in modes:
        action = menu.addAction(label)
        action.setCheckable(True)
        action.setChecked(value == mode)
        action.setData(value)
        group.addAction(action)
        action.triggered.connect(
            lambda _checked=False, selected=value: set_left_panel_mode(app, selected)
        )
    button.setMenu(menu)
    return button


def _selected_day_header(app, date):
    from calendar_app.presentation.calendar.month_renderer import _jump_to_daily_view

    tokens = _semantic_tokens()
    header = QFrame()
    header.setObjectName("selectedDayAgendaHeader")
    layout = QVBoxLayout(header)
    layout.setContentsMargins(12, 16, 12, 12)
    layout.setSpacing(8)
    label = QLabel(_app_locale().toString(date, QLocale.FormatType.LongFormat))
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setStyleSheet(
        f"color: {tokens['text_primary']}; font-size: {_font_role('section')}; "
        "font-weight: 700; background: transparent; border: none;"
    )
    layout.addWidget(label)
    button = QToolButton()
    button.setText(t("panel.open_day_timetable", "시간표 보기"))
    button.setStyleSheet(_toolbar_button_style().replace("QPushButton", "QToolButton"))
    button.clicked.connect(lambda: _jump_to_daily_view(app, date))
    layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
    return header


def _selected_day_subscription_rows(app, date):
    from calendar_app.presentation.calendar.month_renderer import _task_date_range

    # The visible calendar already fetched and deduplicated legacy remote-only rows.
    # Reuse them so changing the agenda date does not make another network request.
    calendar_data = getattr(app, "_latest_calendar_range_data", None) or {}
    rows = []
    for task in calendar_data.get("rows", ()):
        task_id = task.get("id")
        if not task.get("is_subscription") or not isinstance(task_id, int) or task_id >= 0:
            continue
        start, end = _task_date_range(task)
        if start and start <= date <= end:
            rows.append(task)
    return rows


def show_side_panel_context_menu(app, widget, pos, tid, task_name, is_routine=False):
    from PyQt6.QtWidgets import QMenu

    task_sel = getattr(app, "selected_task_ids", set())
    if tid not in task_sel:
        task_sel.clear()
        getattr(app, "selected_directive_ids", set()).clear()
        task_sel.add(tid)
        _refresh_panel_selection_visuals(app)
        if hasattr(app, "update_task_selection_status"):
            app.update_task_selection_status()
    sel_count = len(getattr(app, "selected_task_ids", set()))

    menu_style = _panel_menu_style()
    menu = QMenu(widget)
    menu.setStyleSheet(menu_style)

    act_edit = menu.addAction(_se(t("dialog.common.modify")))
    act_edit.setIcon(_ic(ICON.EDIT))
    del_label = (
        t("dialog.common.delete_n", n=sel_count) if sel_count > 1 else t("dialog.common.delete")
    )
    act_delete = menu.addAction(del_label)
    act_delete.setIcon(_ic(ICON.DELETE))

    # 체크리스트는 일반업무(routine)에만 존재
    act_checklist = None
    if is_routine:
        act_checklist = menu.addAction(_se(t("context_menu.view_checklist", "체크리스트 보기")))
        act_checklist.setIcon(_ic(ICON.CHECKLIST))
    menu.addSeparator()

    priority_menu = menu.addMenu(_se(t("menu.priority_change")))
    priority_menu.setIcon(_ic(ICON.SORT_BY_PRIORITY))
    priority_menu.setStyleSheet(menu_style)
    priority_map = {}
    for label, value in PRIORITY_MENU_ITEMS:
        if value == "none":
            priority_menu.addSeparator()
        priority_map[priority_menu.addAction(priority_qicon(value), _se(label))] = value

    status_menu = menu.addMenu(_se(t("menu.status_change")))
    status_menu.setIcon(_ic(ICON.STATUS_IN_PROGRESS))
    status_menu.setStyleSheet(menu_style)
    action_map = {}
    for label, value in STATUS_MENU_ITEMS:
        if value == "none":
            status_menu.addSeparator()
        action_map[status_menu.addAction(status_qicon(value), _se(label))] = value
    menu.addSeparator()

    # Same labels as the calendar's item menu: the shortcut guide quotes this path.
    color_menu = menu.addMenu(_se(t("context_menu.color_tag")))
    color_menu.setIcon(_ic(ICON.COLOR_PICKER))
    color_menu.setStyleSheet(menu_style)
    act_color_auto = color_menu.addAction(_se(t("context_menu.color_auto")))
    act_color_change = color_menu.addAction(_se(t("dialog.common.modify")))
    act_color_clear = color_menu.addAction(_se(t("menu.color_clear")))

    action = menu.exec(widget.mapToGlobal(pos))
    if act_checklist is not None and action == act_checklist:
        if hasattr(app, "handle_checklist_requested"):
            app.handle_checklist_requested(tid)
    elif action == act_edit:
        if hasattr(app, "open_modify_task_dialog"):
            app.open_modify_task_dialog(tid)
    elif action == act_delete:
        if hasattr(app, "handle_task_deleted"):
            app.handle_task_deleted(tid)
    elif action in priority_map and hasattr(app, "handle_task_priority_changed"):
        app.handle_task_priority_changed(tid, priority_map[action])
    elif action in action_map:
        app.handle_task_status_changed(tid, action_map[action])
    elif action == act_color_auto and hasattr(app, "handle_color_auto_assign_requested"):
        app.handle_color_auto_assign_requested(tid)
    elif action == act_color_change and hasattr(app, "handle_color_change_requested"):
        app.handle_color_change_requested(tid)
    elif action == act_color_clear and hasattr(app, "handle_color_clear_requested"):
        app.handle_color_clear_requested(tid)


def show_directive_context_menu(app, widget, pos, did, task_name):
    from PyQt6.QtWidgets import QMenu

    dir_sel = getattr(app, "selected_directive_ids", set())
    if did not in dir_sel:
        dir_sel.clear()
        getattr(app, "selected_task_ids", set()).clear()
        dir_sel.add(did)
        _refresh_panel_selection_visuals(app)
        if hasattr(app, "update_task_selection_status"):
            app.update_task_selection_status()
    sel_count = len(getattr(app, "selected_directive_ids", set()))

    menu_style = _panel_menu_style()
    menu = QMenu(widget)
    menu.setStyleSheet(menu_style)

    act_edit = menu.addAction(_se(t("dialog.common.modify")))
    act_edit.setIcon(_ic(ICON.EDIT))
    del_label = (
        t("dialog.common.delete_n", n=sel_count) if sel_count > 1 else t("dialog.common.delete")
    )
    act_delete = menu.addAction(del_label)
    act_delete.setIcon(_ic(ICON.DELETE))
    menu.addSeparator()

    priority_menu = menu.addMenu(_se(t("menu.priority_change")))
    priority_menu.setIcon(_ic(ICON.SORT_BY_PRIORITY))
    priority_menu.setStyleSheet(menu_style)
    priority_map = {}
    for label, value in PRIORITY_MENU_ITEMS:
        if value == "none":
            priority_menu.addSeparator()
        priority_map[priority_menu.addAction(priority_qicon(value), _se(label))] = value

    status_menu = menu.addMenu(_se(t("menu.status_change")))
    status_menu.setIcon(_ic(ICON.STATUS_IN_PROGRESS))
    status_menu.setStyleSheet(menu_style)
    action_map = {}
    for label, value in STATUS_MENU_ITEMS:
        if value == "none":
            status_menu.addSeparator()
        action_map[status_menu.addAction(status_qicon(value), _se(label))] = value
    menu.addSeparator()

    # Same labels as the calendar's item menu: the shortcut guide quotes this path.
    color_menu = menu.addMenu(_se(t("context_menu.color_tag")))
    color_menu.setIcon(_ic(ICON.COLOR_PICKER))
    color_menu.setStyleSheet(menu_style)
    act_color_auto = color_menu.addAction(_se(t("context_menu.color_auto")))
    act_color_change = color_menu.addAction(_se(t("dialog.common.modify")))
    act_color_clear = color_menu.addAction(_se(t("menu.color_clear")))

    action = menu.exec(widget.mapToGlobal(pos))
    if action == act_edit:
        if hasattr(app, "open_directive_dialog"):
            app.open_directive_dialog(did)
    elif action == act_delete:
        if hasattr(app, "delete_selected_directives"):
            app.delete_selected_directives()
    elif action in priority_map and hasattr(app, "handle_directive_priority_changed"):
        app.handle_directive_priority_changed(did, priority_map[action])
    elif action in action_map and hasattr(app, "handle_directive_status_changed"):
        app.handle_directive_status_changed(did, action_map[action])
    elif action == act_color_auto and hasattr(app, "handle_directive_color_auto_assign_requested"):
        app.handle_directive_color_auto_assign_requested(did)
    elif action == act_color_change and hasattr(app, "handle_directive_color_change_requested"):
        app.handle_directive_color_change_requested(did)
    elif action == act_color_clear and hasattr(app, "handle_directive_color_clear_requested"):
        app.handle_directive_color_clear_requested(did)


def create_task_box(
    app,
    title_text,
    main_handler,
    info_items=None,
    checklist_items=None,
    tid=None,
    is_routine=False,
    is_directive=False,
    tooltip_title=None,
    hover_html=None,
    bg_color=None,
    checklist_display_type="list",
    agenda_time=None,
    agenda_source=None,
    title_icon=None,
    title_meta=None,
    completed=False,
    meta_alert=False,
):
    """Create a task item box used in side panels.

    title_icon is the priority/status glyph painted before the title and
    title_meta a short muted suffix (deadline) on the right of the row.
    """
    _tc = get_theme_color()
    container = QFrame()
    agenda = agenda_time is not None
    if agenda:
        container.setObjectName("selectedDayAgendaCard")
        container.setProperty("agendaCard", True)

    is_selected = False
    if tid is not None:
        selected_set = (
            getattr(app, "selected_directive_ids", set())
            if is_directive
            else getattr(app, "selected_task_ids", set())
        )
        is_selected = tid in selected_set
    _apply_panel_item_style(container, is_selected, bg_color)

    box_layout = QVBoxLayout(container)
    if agenda:
        box_layout.setContentsMargins(12, 10, 12, 10)
    else:
        box_layout.setContentsMargins(4, 2, 5, 2)
    box_layout.setSpacing(6 if agenda else 0)

    if agenda:
        tokens = _semantic_tokens()
        metadata = QLabel(" · ".join(part for part in (agenda_time, agenda_source) if part))
        metadata.setObjectName("selectedDayAgendaTime")
        metadata.setTextFormat(Qt.TextFormat.PlainText)
        metadata.setWordWrap(True)
        metadata.setMinimumWidth(0)
        metadata.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        metadata.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        metadata.setStyleSheet(
            f"color: {chip_meta_color(tokens)}; font-size: {_font_role('caption')}; "
            "font-weight: 500; border: none; background: transparent;"
        )
        box_layout.addWidget(metadata)

    top_layout = QHBoxLayout()
    top_layout.setContentsMargins(0, 0, 0, 0)
    top_layout.setSpacing(5)
    title_btn = QPushButton(title_text)
    title_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    _title_txt = _panel_text_color()
    _title_hover_txt = _panel_text_color()
    _title_hover_bg = _semantic_tokens()["bg_item_hover"] if agenda else "rgba(255,255,255,0.04)"
    shape = _shape_tokens()
    inline_hover_radius = int(shape.get("panel_inline_hover_radius", 0))
    if completed:
        _title_txt = _title_hover_txt = chip_meta_color(_semantic_tokens())
    _title_decoration = "text-decoration: line-through;" if completed else ""
    title_btn.setStyleSheet(f"""
        QPushButton {{
            color: {_title_txt}; text-align: left; padding: 3px 5px 3px 4px; border: none;
            background: transparent; font-weight: normal; font-size: {_font_role()};
            {_title_decoration}
        }}
        QPushButton:hover {{ color: {_title_hover_txt}; background: {_title_hover_bg}; border-radius: {inline_hover_radius}px; }}
    """)
    if tid is None and main_handler:
        title_btn.clicked.connect(lambda checked=False: main_handler(checked))

    if tid is not None:
        title_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        if is_directive:
            title_btn.customContextMenuRequested.connect(
                lambda pos, w=title_btn, id_=tid, name=title_text: show_directive_context_menu(
                    app, w, pos, id_, name
                )
            )
        else:
            title_btn.customContextMenuRequested.connect(
                lambda pos, w=title_btn, id_=tid, name=title_text, rt=is_routine: (
                    show_side_panel_context_menu(app, w, pos, id_, name, is_routine=rt)
                )
            )

    title_btn.setSizePolicy(
        QSizePolicy.Policy.Ignored if agenda else QSizePolicy.Policy.Expanding,
        QSizePolicy.Policy.Fixed,
    )
    if agenda:
        title_btn.setMinimumWidth(0)
    title_btn.setMinimumHeight(28 if agenda else 24)
    if title_icon is not None and not title_icon.isNull():
        title_btn.setIcon(title_icon)
        title_btn.ensurePolished()
        glyph = max(10, min(16, title_btn.fontMetrics().ascent()))
        title_btn.setIconSize(QSize(glyph, glyph))

    if hover_html:
        install_hover_info(title_btn, hover_html)
    elif tooltip_title or info_items:
        heading = tooltip_title if tooltip_title else title_text
        _sep_color = _tc_rgba(115)
        _title_color = get_theme_color()
        tooltip_lines = [
            f"<div style='font-size: {_font_role()};'><b style='color:{_title_color};'>{heading}</b></div>"
        ]
        if info_items:
            _tip_icon_color = _panel_text_muted()
            _tip_text_color = _panel_text_secondary()
            tooltip_lines.append(
                f"<div style='border-bottom: 1px solid {_sep_color}; margin:5px 0 4px 0;'></div>"
                "<table cellspacing='0' cellpadding='0' style='margin-top:1px;'>"
            )
            for icon, text in info_items:
                tooltip_lines.append(
                    f"<tr>"
                    f"<td style='width:16px; padding:2px 0; vertical-align:top; color:{_tip_icon_color};'>{icon}</td>"
                    f"<td style='padding:2px 0 2px 6px; white-space: normal; color:{_tip_text_color};'>{text}</td>"
                    f"</tr>"
                )
            tooltip_lines.append("</table>")

        tooltip_html = f"<div style='text-align: left;'>{''.join(tooltip_lines)}</div>"
        install_hover_info(title_btn, tooltip_html)

    top_layout.addWidget(title_btn)
    if title_meta:
        _meta_color = (
            chip_alert_color(_semantic_tokens())
            if meta_alert
            else chip_meta_color(_semantic_tokens())
        )
        meta_label = QLabel(title_meta)
        meta_label.setObjectName("panelEventChipMeta")
        meta_label.setTextFormat(Qt.TextFormat.PlainText)
        meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        meta_label.setStyleSheet(
            f"QLabel#panelEventChipMeta {{ color: {_meta_color}; "
            f"font-size: {_font_role('caption')}; background: transparent; border: none; "
            "padding: 0 4px; }"
        )
        top_layout.addWidget(meta_label, 0, Qt.AlignmentFlag.AlignVCenter)

    checklist_container = QFrame()
    checklist_container.setObjectName("ChecklistContainer")
    chk_layout = QVBoxLayout(checklist_container)
    chk_layout.setContentsMargins(2, 1, 4, 4)
    chk_layout.setSpacing(1)

    if checklist_items:
        total_cnt = len(checklist_items)
        done_cnt = sum(1 for _, sis_c, _ in checklist_items if sis_c)
        is_process = checklist_display_type == "process"

        exp_tids = getattr(app, "expanded_tids", set())
        app.expanded_tids = exp_tids
        is_initially_visible = (tid is not None) and (is_routine or (tid in app.expanded_tids))

        _tc_hex = get_theme_color()

        def _toggle_label(visible, d=done_cnt, tot=total_cnt):
            arr = "▾" if visible else "▸"
            return f"{arr}  {d}/{tot}"

        # ── Toggle button — quiet text style (테두리/배경 없음) ───────────
        toggle_btn = QPushButton(_toggle_label(is_initially_visible))
        toggle_btn.setObjectName("panel_checklist_toggle")
        toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle_btn.setToolTip(t("panel.checklist_tooltip"))
        _pill_txt = _panel_text_muted()
        toggle_btn.setStyleSheet(f"""
            QPushButton {{
                color: {_pill_txt};
                background: transparent;
                border: none;
                font-size: {_font_role("caption")};
                padding: 0 4px;
                font-weight: 600;
            }}
            QPushButton:hover {{ color: {_tc_hex}; }}
        """)
        toggle_btn.ensurePolished()
        toggle_btn.setMinimumHeight(max(24, toggle_btn.fontMetrics().height() + 4))
        top_layout.addWidget(toggle_btn)

        # ── Progress bar — slim & subtle ──────────────────────────────────
        prog_bar = QProgressBar()
        prog_bar.setRange(0, max(total_cnt, 1))
        prog_bar.setValue(done_cnt)
        prog_bar.setFixedHeight(2)
        prog_bar.setTextVisible(False)
        prog_bar.setToolTip(
            t(
                "panel.checklist.progress_tooltip",
                "완료 {done}개 / 전체 {total}개",
                done=done_cnt,
                total=total_cnt,
            )
        )
        prog_bar.setStyleSheet(f"""
            QProgressBar {{
                background: rgba(255,255,255,0.08);
                border: none;
                border-radius: 1px;
                margin: 2px 0px 5px 0px;
            }}
            QProgressBar::chunk {{
                background: {_tc_hex};
                border-radius: 1px;
            }}
        """)
        chk_layout.addWidget(prog_bar)

        # ── Item rows ─────────────────────────────────────────────────────
        # 목록형(list): 작은 사각 체크박스 / 프로세스형(process): 원형 번호 단계
        _chk_done_txt = _panel_text_muted()
        _chk_pend_txt = _panel_text_secondary()

        for idx, (stext, sis_c, chandler) in enumerate(checklist_items):
            clickable = callable(chandler)
            _locked = False
            _lock_reason = ""
            if is_process and clickable:
                if not sis_c:
                    # 완료 청루: 이전 항목이 모두 완료되어야 함
                    _locked = not all(checklist_items[i][1] for i in range(idx))
                    if _locked:
                        _lock_reason = t(
                            "panel.checklist.locked_previous", "이전 단계를 먼저 완료하세요"
                        )
                else:
                    # 취소: 이후 항목이 모두 미완료여야 함
                    _locked = not all(
                        not checklist_items[i][1] for i in range(idx + 1, len(checklist_items))
                    )
                    if _locked:
                        _lock_reason = t(
                            "panel.checklist.locked_next", "이후 단계를 먼저 취소하세요"
                        )
                if _locked:
                    clickable = False

            item_w = QWidget()
            item_w.setObjectName("panel_checklist_row")
            item_w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            item_w.setStyleSheet(
                "QWidget { background: transparent; border: none; outline: none; }"
                " QWidget:hover { background: rgba(255,255,255,0.03); border-radius: 3px; }"
            )
            item_l = QHBoxLayout(item_w)
            item_l.setContentsMargins(0, 0, 2, 0)
            item_l.setSpacing(1)

            ind = QPushButton()
            ind.setObjectName("panel_checklist_indicator")
            ind.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            ind.setFlat(True)
            # 항목별 박스/색상 태그 제거 — 번호/체크 글리프만 (무배경·무테두리·무테마색)
            _ind_style = (
                "QPushButton {{ background: transparent; border: none;"
                f" padding: 0; font-size: {_font_role('caption')}; "
                "color: {color}; font-weight: {weight}; }}"
            )
            if is_process:
                if sis_c:
                    ind.setText("✓")
                    ind.setStyleSheet(_ind_style.format(color=_chk_done_txt, weight=700))
                else:
                    ind.setText(str(idx + 1))
                    _num_clr = "rgba(255,255,255,0.30)" if _locked else _chk_pend_txt
                    ind.setStyleSheet(_ind_style.format(color=_num_clr, weight=600))
            else:
                if sis_c:
                    ind.setText("✓")
                    ind.setStyleSheet(_ind_style.format(color=_chk_done_txt, weight=700))
                else:
                    ind.setText("–")
                    ind.setStyleSheet(_ind_style.format(color=_chk_pend_txt, weight=400))
            ind.ensurePolished()
            ind.setFixedSize(
                max(16, ind.fontMetrics().horizontalAdvance(ind.text()) + 4),
                max(22, ind.fontMetrics().height() + 4),
            )
            if clickable:
                ind.setCursor(Qt.CursorShape.PointingHandCursor)
                ind.clicked.connect(chandler)
            elif _locked:
                ind.setCursor(Qt.CursorShape.ForbiddenCursor)
                ind.setToolTip(_lock_reason)

            # Text label
            text_lbl = QLabel(stext)
            text_lbl.setObjectName("panel_checklist_text")
            text_lbl.setWordWrap(False)
            text_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            if sis_c:
                text_lbl.setStyleSheet(
                    f"color: {_chk_done_txt}; font-size: {_font_role('caption')};"
                    " text-decoration: line-through; background: transparent; border: none;"
                )
            else:
                _txt_clr = "rgba(255,255,255,0.35)" if _locked else _chk_pend_txt
                text_lbl.setStyleSheet(
                    f"color: {_txt_clr}; font-size: {_font_role('caption')}; background: transparent; border: none;"
                )
            if clickable:
                text_lbl.setCursor(Qt.CursorShape.PointingHandCursor)

            item_l.addWidget(ind, 0, Qt.AlignmentFlag.AlignVCenter)
            item_l.addWidget(text_lbl, 1)
            text_lbl.ensurePolished()
            item_w.setMinimumHeight(
                max(24, text_lbl.fontMetrics().height() + 4, ind.minimumHeight())
            )

            # Whole row clickable (text area → same handler)
            if clickable:
                item_w.setCursor(Qt.CursorShape.PointingHandCursor)

                def _make_handler(h, iw):
                    def _press(ev):
                        if ev.button() == Qt.MouseButton.LeftButton:
                            h()
                        # don't block right-click

                    iw.mousePressEvent = _press

                _make_handler(chandler, item_w)
            elif _locked:
                item_w.setCursor(Qt.CursorShape.ForbiddenCursor)
                item_w.setToolTip(_lock_reason)

            chk_layout.addWidget(item_w)

        # ── Container — 무테두리/무배경, 패널과 자연스럽게 어울림 ──────────
        checklist_container.setStyleSheet("""
            QFrame#ChecklistContainer {
                background: transparent;
                border: none;
                margin-left: 0px;
            }
        """)

        if is_process and tid is not None:
            checklist_container.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

            def _show_ctx_menu(pos, c_tid=tid):
                from PyQt6.QtWidgets import QMenu

                menu = QMenu(checklist_container)
                reset_act = menu.addAction(t("context_menu.reset_all_checklist", "↺  전체 초기화"))
                reset_act.triggered.connect(lambda: app.reset_checklist_items(c_tid))
                menu.exec(checklist_container.mapToGlobal(pos))

            checklist_container.customContextMenuRequested.connect(_show_ctx_menu)

        def toggle_checklist(
            checked=False,
            c_widget=checklist_container,
            t_btn=toggle_btn,
            t_id=tid,
            lbl_fn=_toggle_label,
        ):
            new_visible = not c_widget.isVisible()
            c_widget.setVisible(new_visible)
            t_btn.setText(lbl_fn(new_visible))
            if new_visible:
                if t_id is not None:
                    app.expanded_tids.add(t_id)
            else:
                if t_id is not None:
                    app.expanded_tids.discard(t_id)
            import json as _json

            app.settings.setValue("expanded_task_ids", _json.dumps(list(app.expanded_tids)))

        toggle_btn.clicked.connect(toggle_checklist)

    box_layout.addLayout(top_layout)
    if checklist_items:
        box_layout.addWidget(checklist_container)
        # Set visibility only after addWidget parents the frame. Showing it while it is
        # still parentless creates a native top-level window that the reparent destroys.
        checklist_container.setVisible(is_initially_visible)

    if tid is not None:
        filter_obj = _PanelItemFilter(app, tid, is_directive, main_handler)
        title_btn.installEventFilter(filter_obj)
        container.installEventFilter(filter_obj)
        title_btn._panel_filter = filter_obj
        frames = getattr(
            app, "_panel_directive_frames" if is_directive else "_panel_task_frames", {}
        )
        frames[tid] = (container, bg_color)
        if is_directive:
            app._panel_directive_frames = frames
        else:
            app._panel_task_frames = frames

    return container


def load_left_panel(app):
    app.reset_frame(app.left_frame)

    today_items = []
    panel_mode = left_panel_mode(app)
    selected_mode = panel_mode == "selected"
    base_date = selected_schedule_date(app) if selected_mode else QDate.currentDate()
    start_qdate = base_date
    end_qdate = base_date
    if panel_mode == "week":
        start_qdate = base_date.addDays(1 - base_date.dayOfWeek())
        end_qdate = start_qdate.addDays(6)

    start_date_str = start_qdate.toString("yyyy-MM-dd")
    end_date_str = end_qdate.toString("yyyy-MM-dd")

    search_query = (
        getattr(app, "search_edit", None).text() if getattr(app, "search_edit", None) else ""
    )
    # Includes schedules whose period overlaps today (middle dates of multi-day schedules too).
    if selected_mode:
        gcal_enabled = is_gcal_enabled(app.settings)
        rows = search_repo.get_schedule_tasks_overlapping_range_with_progress(
            start_date_str, end_date_str, hide_gcal_items=not gcal_enabled
        )
        if gcal_enabled:
            rows.extend(_selected_day_subscription_rows(app, start_qdate))
        rows.sort(key=lambda task: str(task.get("deadline") or task.get("target_date") or ""))
    else:
        rows = search_repo.get_schedule_tasks_overlapping_range_with_progress(
            start_date_str, end_date_str
        )
    checklist_map = checklist_repo.get_task_checklist_items_for_owners(
        [task["id"] for task in rows]
    )
    left_group_by_date = (
        str(
            getattr(app, "left_group_by_date", app.settings.value("left_group_by_date", "false"))
        ).lower()
        == "true"
    )
    current_group_label = None

    for task in rows:
        t_id = task["id"]
        name = task["name"]
        deadline = task.get("deadline") or task.get("target_date") or ""
        location = task.get("location")
        assignee = task.get("assignee")
        memo = task.get("memo") or task.get("description")

        if not matches_search_query(search_query, name, location, assignee, memo):
            continue

        deadline_parts = deadline.split()
        date_part = deadline_parts[0] if deadline_parts else start_date_str  # yyyy-MM-dd

        try:
            qd = QDate.fromString(date_part, "yyyy-MM-dd")
            date_label = f"{qd.month()}.{qd.day()} ({_localized_weekday_short(qd)})"
        except Exception:
            date_label = date_part

        title_icon = event_qicon(task)
        task_completed = is_completed_row(task)
        # Same muted meta as the month chip: start time, plus the day in the
        # week list unless rows are already grouped under date headers.
        row_meta = None
        if not selected_mode:
            start_time = ""
            if len(deadline_parts) > 1 and not _truthy_all_day(task):
                start_time = deadline_parts[1][:5]
            if panel_mode == "week" and not left_group_by_date:
                row_meta = " ".join(part for part in (date_label, start_time) if part)
            else:
                row_meta = start_time or None

        total = task.get("checklist_total", 0) or 0
        comp = task.get("checklist_completed", 0) or 0
        progress_suffix = ""
        if total > 0:
            progress_suffix = f" ({comp}/{total})"

        main_title = f"{name}{progress_suffix}"

        def main_handler(checked=False, _tid=t_id):
            app.open_modify_task_dialog(_tid)

        calendar_id = str(
            task.get("calendar_id")
            or task.get("gcal_source_calendar_id")
            or task.get("gcal_target_calendar_id")
            or ""
        ).strip()
        try:
            calendar_data = calendar_repo.get_calendar(calendar_id) if calendar_id else None
        except Exception:
            calendar_data = None
        calendar_type = str((calendar_data or {}).get("type") or "").strip().lower()
        source_text = str(
            task.get("_calendar_name")
            or task.get("_subscription_summary")
            or task.get("calendar_name")
            or (
                calendar_display_name(calendar_id, calendar_data.get("name"))
                if calendar_data and (selected_mode or calendar_type in {"gcal", "shared", "ics"})
                else ""
            )
            or task.get("_subscription_calendar_id")
            or ""
        ).strip()
        hover_html, hover_info = build_schedule_hover_html(
            task,
            get_theme_color(),
            context="week" if panel_mode == "week" else "today",
            source_text=source_text,
        )

        readonly = selected_mode and (
            task.get("is_subscription") or calendar_repo.is_calendar_row_read_only(calendar_data)
        )
        agenda_time = None
        if selected_mode:
            when = next((row for row in hover_info.rows if row.key in ("time", "all_day")), None)
            agenda_time = when.value if when else ""
        if readonly:
            from calendar_app.presentation.calendar.month_renderer import _show_subscription_detail

            def main_handler(checked=False, _task=task):
                _show_subscription_detail(_task, app)

        steps = checklist_map.get(t_id, [])
        checklist_display_type, checklist_items = _build_checklist_items(app, steps)

        if left_group_by_date and not selected_mode and date_label != current_group_label:
            current_group_label = date_label
            today_items.append(_schedule_group_header(date_label, "fa6s.calendar-day"))

        task_box = create_task_box(
            app,
            main_title,
            main_handler,
            None,
            checklist_items,
            tid=None if readonly else t_id,
            hover_html=hover_html if hover_info.has_more_than_all_day else None,
            bg_color=task.get("bg_color") or _calendar_color_for_task(task),
            checklist_display_type=checklist_display_type,
            agenda_time=agenda_time,
            agenda_source=source_text if selected_mode else None,
            title_icon=title_icon,
            title_meta=row_meta,
            completed=task_completed,
        )
        today_items.append(task_box)

    def add_schedule():
        if selected_mode:
            app.open_task_dialog(initial_date=start_qdate)
        else:
            app.open_task_dialog()

    if not today_items:
        if selected_mode:
            empty_message = t("panel.empty.selected_day", "선택한 날짜에 일정이 없습니다.")
        elif panel_mode == "week":
            empty_message = t("panel.empty.week", "No schedules registered for this week.")
        else:
            empty_message = t("panel.empty.today", "No items for today.")
        today_items = _panel_empty_items(
            app,
            empty_message,
            t("panel.empty.add_schedule", "일정 만들기"),
            add_schedule,
            search_query=search_query,
        )

    if selected_mode:
        panel_title = t("panel.selected_day_schedule", "선택일 일정")
        today_items.insert(0, _selected_day_header(app, start_qdate))
    elif panel_mode == "week":
        panel_title = t("panel.this_week_schedule", "This Week Schedule")
    else:
        panel_title = t("panel.today_schedule", "Today's Schedule")
    new_panel, title_bar = create_panel(
        app,
        panel_title,
        today_items,
        add_handler=add_schedule,
        manage_handler=lambda: app.open_work_management_dialog(start_tab="schedule"),
        trailing_widget=_build_left_panel_mode_switch(app, panel_mode),
    )
    if selected_mode:
        new_panel.setMinimumWidth(216)
    apply_dialog_title(app.left_dock, panel_title)
    _install_dock_title_bar(app.left_dock, title_bar)
    new_layout = QVBoxLayout()
    new_layout.setContentsMargins(0, 0, 0, 0)
    new_layout.addWidget(new_panel)
    app.left_frame.setLayout(new_layout)


def _truthy_all_day(row) -> bool:
    return str(row.get("all_day") or "").strip().lower() in ("1", "true", "yes")


def _is_completed_routine(row):
    status = str(row.get("status") or "").lower()
    if status in ("done", "completed"):
        return True
    return row.get("is_completed") in (1, True)


def _routine_due_date(row):
    """The due date the widget also lists a routine on: period end, deadline or target date."""
    return str(row.get("period_end") or row.get("deadline") or row.get("target_date") or "")[:10]


def _merged_routine_rows(today_str):
    """Return (panel_rows, widget_rows): the routines of the selected day.

    The panel lists that day's routines and every open routine. The widget also lists a
    routine on its due date, so widget_rows keep the routines due that day and completed
    that day or today (ticked while viewing that day): completing one must not drop it
    while widget_mode_show_completed is on. Older completions stay out.
    """
    completed_days = {today_str, QDate.currentDate().toString("yyyy-MM-dd")}
    rt_today_rows = search_repo.get_tasks_by_type_with_progress("routine", today_str)
    rt_all_rows = search_repo.get_tasks_by_type_with_progress("routine")
    merged_rows = []
    seen_ids = set()
    for row in rt_today_rows:
        rid = row.get("id")
        if rid in seen_ids:
            continue
        seen_ids.add(rid)
        merged_rows.append(row)
    widget_rows = list(merged_rows)
    for row in rt_all_rows:
        rid = row.get("id")
        if rid in seen_ids:
            continue
        if not _is_completed_routine(row):
            seen_ids.add(rid)
            merged_rows.append(row)
            widget_rows.append(row)
        elif (
            _routine_due_date(row) == today_str
            and str(row.get("completed_at") or "")[:10] in completed_days
        ):
            widget_rows.append(row)
    return merged_rows, widget_rows


def _publish_directive_data(app, today_str, routine_rows, di_rows):
    # Publish unfiltered source data for the widget workspace. Main-panel search
    # and status filters must not hide rows from the widget's independent view.
    # The database returns sqlite3.Row; the widget reads directive rows as tuples.
    app._latest_directive_data = {
        "context_date": today_str,
        "routine_rows": [dict(row) for row in routine_rows],
        "directive_rows": [tuple(row) for row in di_rows or []],
        # Completed on context_date: the widget keeps them in its overdue and
        # no-deadline sections for the rest of that day.
        "completed_directive_ids": directive_repo.directive_ids_completed_on(today_str),
    }


def publish_right_panel_data(app):
    """Publish the widget's work data exactly as load_right_panel() does, without the panel."""
    today_str = app.current_date.toString("yyyy-MM-dd")
    _, widget_rows = _merged_routine_rows(today_str)
    _publish_directive_data(app, today_str, widget_rows, directive_repo.get_recent_directives())


def load_right_panel(app):
    app.reset_frame(app.routine_frame)

    app.reset_frame(app.directive_frame)

    routine_items = []
    directive_items = []

    today_str = app.current_date.toString("yyyy-MM-dd")
    search_query = (
        getattr(app, "search_edit", None).text() if getattr(app, "search_edit", None) else ""
    )
    merged_rows, widget_routine_rows = _merged_routine_rows(today_str)

    routine_status_filter = (
        str(
            getattr(
                app, "routine_status_filter", app.settings.value("routine_status_filter", "all")
            )
        ).lower()
        or "all"
    )
    routine_sort_mode = (
        str(
            getattr(app, "routine_sort_mode", app.settings.value("routine_sort_mode", "deadline"))
        ).lower()
        or "deadline"
    )
    routine_group_by_cycle = (
        str(
            getattr(
                app, "routine_group_by_cycle", app.settings.value("routine_group_by_cycle", "false")
            )
        ).lower()
        == "true"
    )
    routine_group_by_deadline = (
        str(
            getattr(
                app,
                "routine_group_by_deadline",
                app.settings.value("routine_group_by_deadline", "false"),
            )
        ).lower()
        == "true"
    )

    _priority_order = {"urgent": 0, "high": 1, "normal": 2, "low": 3, "none": 4}

    def _routine_sort_key(r):
        cycle_k = cycle_order_value(r.get("cycle_type"), default=9)
        deadline_k = str(
            r.get("period_end") or r.get("deadline") or r.get("target_date") or "9999-12-31"
        )
        if routine_group_by_cycle:
            if routine_sort_mode == "priority":
                return (
                    cycle_k,
                    _priority_order.get(str(r.get("priority") or "normal").lower(), 2),
                    deadline_k,
                    int(r.get("id") or 0),
                )
            else:
                return (cycle_k, deadline_k, int(r.get("id") or 0))
        elif routine_group_by_deadline:
            if routine_sort_mode == "priority":
                return (
                    deadline_k,
                    _priority_order.get(str(r.get("priority") or "normal").lower(), 2),
                    int(r.get("id") or 0),
                )
            else:
                return (deadline_k, int(r.get("id") or 0))
        elif routine_sort_mode == "priority":
            return (
                _priority_order.get(str(r.get("priority") or "normal").lower(), 2),
                deadline_k,
                int(r.get("id") or 0),
            )
        elif routine_sort_mode == "registration":
            return (int(r.get("id") or 0),)
        else:  # deadline (default)
            return (
                0 if str(r.get("target_date") or "")[:10] == today_str else 1,
                deadline_k,
                int(r.get("id") or 0),
            )

    rt_rows = sorted(merged_rows, key=_routine_sort_key)
    routine_checklist_map = checklist_repo.get_task_checklist_items_for_owners(
        [task["id"] for task in rt_rows]
    )

    _cur_routine_group = None
    _cycle_label_map = {
        key: cycle_display_name(key, scope="panel")
        for key in ("daily", "weekly", "monthly", "quarterly", "half_yearly", "yearly", "single")
    }
    _cycle_icon_map = {
        "single": "fa6s.clipboard-list",
        "daily": "fa6s.sun",
        "weekly": "fa6s.calendar-week",
        "monthly": "fa6s.calendar-days",
        "quarterly": "fa6s.chart-column",
        "half_yearly": "fa6s.circle-half-stroke",
        "yearly": "fa6s.bullseye",
    }

    for r in rt_rows:
        is_today_routine = str(r.get("target_date") or "")[:10] == today_str
        is_completed_r = _is_completed_routine(r)
        _deadline_r = r.get("period_end") or r.get("deadline")
        is_overdue_r = False
        if _deadline_r and not is_completed_r:
            is_overdue_r = str(_deadline_r)[:10] < today_str

        if routine_status_filter == "in_progress":
            if is_completed_r or is_overdue_r:
                continue
        elif routine_status_filter == "overdue":
            if not is_overdue_r:
                continue
        elif routine_status_filter == "completed":
            if not is_completed_r:
                continue
        else:
            if (not is_today_routine) and is_completed_r:
                continue

        rid = r["id"]
        rname = r["name"]
        location = r.get("location")
        assignee = r.get("assignee")
        memo = r.get("memo") or r.get("description")

        if not matches_search_query(search_query, rname, location, assignee, memo):
            continue

        priority = r.get("priority", "normal")

        cycle_lab = _cycle_label_map.get(str(r.get("cycle_type") or "").lower(), "")

        period_end = r.get("period_end") or r.get("deadline")
        deadline_suffix = ""
        if period_end:
            try:
                # '2026-03-31' -> '3.31'
                date_part = period_end.split()[0]
                y, m, d = date_part.split("-")
                mm_dd = f"{int(m)}.{int(d)}"
                deadline_suffix = f"~{mm_dd}"
            except Exception:
                pass

        _cycle_type_str = str(r.get("cycle_type") or "").lower()
        _cycle_prefix = "" if _cycle_type_str == "single" else f"{cycle_lab} "
        main_title = f"{_cycle_prefix}{rname}"

        def main_handler(checked=False, _rid=rid):
            app.open_modify_task_dialog(_rid)

        info_items = []
        tags_val = r.get("tags") or ""
        if tags_val:
            tag_list = [tg.strip() for tg in tags_val.split(",") if tg.strip()]
            if tag_list:
                info_items.append((_tip_glyph("fa6s.tag"), " · ".join(tag_list)))
        clean_location = _tooltip_text_without_tags(location)
        if clean_location:
            info_items.append((_tip_glyph("fa6s.location-dot"), clean_location))
        clean_assignee = _tooltip_text_without_tags(assignee)
        if clean_assignee:
            info_items.append((_tip_glyph("fa6s.user"), clean_assignee))

        clean_memo = _tooltip_text_without_tags(memo)
        if clean_memo and clean_memo not in ["none", "None", "-"]:
            import html as _html_mod

            _memo_html = _html_mod.escape(clean_memo).replace("\n", "<br>")
            info_items.append((_tip_glyph("fa6s.note-sticky"), _memo_html))

        steps = routine_checklist_map.get(rid, [])
        checklist_display_type, checklist_items = _build_checklist_items(app, steps)

        routine_tooltip_title = _tooltip_text_without_tags(main_title) or main_title

        # 洹몃９?ㅻ뜑 ?쎌엯 (二쇨린蹂??먮뒗 마감?쇰퀎)
        if routine_group_by_cycle:
            cycle_key = str(r.get("cycle_type") or "other").lower()
            cycle_lbl = _cycle_label_map.get(cycle_key, cycle_key.capitalize())
            cycle_ico = _cycle_icon_map.get(cycle_key, "fa6s.arrows-rotate")
            if cycle_lbl != _cur_routine_group:
                _cur_routine_group = cycle_lbl
                routine_items.append(_routine_group_header(cycle_lbl, cycle_ico))
        elif routine_group_by_deadline:
            _dl_raw = r.get("period_end") or r.get("deadline") or r.get("target_date") or ""
            _dl_date = str(_dl_raw)[:10]
            try:
                _y, _m, _d = _dl_date.split("-")
                _dl_label = f"{int(_m)}.{int(_d)}"
            except Exception:
                _dl_label = _dl_date or t("common.no_deadline", "마감 없음")
            if _dl_label != _cur_routine_group:
                _cur_routine_group = _dl_label
                routine_items.append(_routine_group_header(_dl_label, "fa6s.calendar-day"))

        task_box = create_task_box(
            app,
            main_title,
            main_handler,
            info_items,
            checklist_items,
            tid=rid,
            is_routine=True,
            tooltip_title=routine_tooltip_title,
            bg_color=r.get("bg_color") or _calendar_color_for_task(r),
            checklist_display_type=checklist_display_type,
            title_icon=(
                status_qicon("completed") if is_completed_r else chip_priority_qicon(priority)
            ),
            title_meta=deadline_suffix or None,
            completed=is_completed_r,
            meta_alert=is_overdue_r and not is_completed_r,
        )
        routine_items.append(task_box)

    di_rows = directive_repo.get_recent_directives()
    _publish_directive_data(app, today_str, widget_routine_rows, di_rows)
    status_filter = (
        str(
            getattr(
                app, "directive_status_filter", app.settings.value("directive_status_filter", "all")
            )
        ).lower()
        or "all"
    )
    group_by_receiver = (
        str(
            getattr(
                app,
                "directive_group_by_receiver",
                app.settings.value("directive_group_by_receiver", "false"),
            )
        ).lower()
        == "true"
    )
    group_by_deadline = (
        str(
            getattr(
                app,
                "directive_group_by_deadline",
                app.settings.value("directive_group_by_deadline", "false"),
            )
        ).lower()
        == "true"
    )
    sort_mode = (
        getattr(app, "directive_sort_mode", app.settings.value("directive_sort_mode", "deadline"))
        or "deadline"
    )
    today = app.current_date if hasattr(app, "current_date") else QDate.currentDate()

    normalized_rows = []
    for r in di_rows:
        if len(r) == 7:
            did, content, status, receiver, deadline, memo, bg_color = r
        elif len(r) == 6:
            did, content, status, receiver, deadline, memo = r
            bg_color = None
        else:
            did, content, status, receiver, deadline = r
            memo = None
            bg_color = None

        status = _normalized_directive_status(status)
        is_completed = status == "completed"
        is_in_progress = status == "in_progress"
        is_overdue = False
        if deadline and status not in ("completed", "deferred"):
            due = QDate.fromString(str(deadline)[:10], "yyyy-MM-dd")
            is_overdue = due.isValid() and due < today

        if status_filter == "in_progress" and not (is_in_progress and not is_overdue):
            continue
        if status_filter == "overdue" and not is_overdue:
            continue
        if status_filter == "completed" and not is_completed:
            continue
        # status_filter == "all": show everything

        normalized_rows.append(
            (did, content, status, receiver, deadline, memo, bg_color, is_overdue)
        )

    if sort_mode == "deadline":

        def _directive_sort_key(row):
            deadline = row[4] or "9999-12-31"
            receiver = (row[3] or "").strip().lower()
            if group_by_receiver:
                return (receiver or "zzz", deadline, row[0])
            if group_by_deadline:
                return (deadline, receiver, row[0])
            return (deadline, receiver, row[0])

        normalized_rows.sort(key=_directive_sort_key)

    current_receiver = None
    current_deadline_group = None
    for did, content, status, receiver, deadline, memo, bg_color, is_overdue in normalized_rows:
        if not matches_search_query(search_query, content, receiver, memo):
            continue

        if group_by_receiver:
            unspecified = t("dialog.common.unspecified", "Unspecified")
            receiver_label = (receiver or unspecified).strip() or unspecified
            if receiver_label != current_receiver:
                directive_items.append(_directive_group_header(receiver_label))
                current_receiver = receiver_label

        # An overdue directive is flagged in red; it was shown as a muted pause.
        status_glyph = status_qicon("overdue") if is_overdue else chip_status_qicon(status)

        di_info = []
        clean_receiver = _tooltip_text_without_tags(receiver)
        if clean_receiver:
            di_info.append((_tip_glyph("fa6s.user"), clean_receiver))
        clean_memo = _tooltip_text_without_tags(memo)
        if clean_memo and clean_memo not in ["none", "None", "-"]:
            import html as _html_mod

            _memo_html = _html_mod.escape(clean_memo).replace("\n", "<br>")
            di_info.append((_tip_glyph("fa6s.note-sticky"), _memo_html))

        deadline_part = ""
        if deadline:
            try:
                # deadline format: 'yyyy-MM-dd HH:mm' or 'yyyy-MM-dd'
                parts = str(deadline).split()
                date_str = parts[0]
                _time_str = parts[1] if len(parts) > 1 else ""

                y, m, d = date_str.split("-")
                m = str(int(m))
                d = str(int(d))
                formatted_date = f"{m}.{d}"

                deadline_part = t("panel.deadline_label", "(~{deadline})").replace(
                    "{deadline}", formatted_date
                )

                if group_by_deadline:
                    current_group_label = f"{formatted_date}"
                    if current_group_label != current_deadline_group:
                        directive_items.append(_deadline_group_header(current_group_label))
                        current_deadline_group = current_group_label
            except Exception:
                deadline_part = f" (~{str(deadline).split()[0]})"

        display_text = content

        def handler(checked=False, _did=did):
            app.open_directive_dialog(_did)

        directive_tooltip_title = _tooltip_text_without_tags(display_text) or display_text
        directive_items.append(
            create_task_box(
                app,
                display_text,
                handler,
                info_items=di_info,
                tid=did,
                is_directive=True,
                tooltip_title=directive_tooltip_title,
                bg_color=bg_color,
                title_icon=status_glyph,
                title_meta=deadline_part.strip().strip("()") or None,
                completed=_normalized_directive_status(status) == "completed",
                meta_alert=is_overdue,
            )
        )

    if not routine_items:
        routine_items = _panel_empty_items(
            app,
            t("panel.empty.routine", "No routine tasks found."),
            t("panel.empty.add_routine", "루틴 만들기"),
            app.open_routine_add_dialog,
            search_query=search_query,
        )

    if not directive_items:
        directive_items = _panel_empty_items(
            app,
            t("panel.empty.directive", "No directions found."),
            t("panel.empty.add_directive", "지시사항 만들기"),
            app.open_directive_dialog,
            search_query=search_query,
        )

    panel_1, title_bar_1 = create_panel(
        app,
        t("panel.routine", "Routine Tasks"),
        routine_items,
        add_handler=lambda: app.open_routine_add_dialog(),
        manage_handler=lambda: app.open_work_management_dialog(start_tab="routine"),
    )
    _install_dock_title_bar(app.routine_dock, title_bar_1)

    panel_2, title_bar_2 = create_panel(
        app,
        t("panel.directive", "Directions"),
        directive_items,
        add_handler=lambda: app.open_directive_dialog(),
        manage_handler=lambda: app.open_work_management_dialog(start_tab="directive"),
    )
    _install_dock_title_bar(app.directive_dock, title_bar_2)

    lay1 = QVBoxLayout()
    lay1.setContentsMargins(0, 0, 0, 0)
    lay1.addWidget(panel_1)
    app.routine_frame.setLayout(lay1)

    lay2 = QVBoxLayout()
    lay2.setContentsMargins(0, 0, 0, 0)
    lay2.addWidget(panel_2)
    app.directive_frame.setLayout(lay2)
