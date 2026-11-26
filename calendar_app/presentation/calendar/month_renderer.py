# -*- coding: utf-8 -*-
import datetime
import html as _html_mod
import logging

from PyQt6.QtCore import QDate, QEvent, QLocale, QPoint, QSize, Qt, QTime, QTimer
from PyQt6.QtGui import QAction, QBrush, QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from calendar_app.application.week_planner_usecases import _timed_datetime
from calendar_app.domain.calendar_visibility import CalendarVisibility
from calendar_app.domain.date_range import (
    inclusive_end_from_exclusive,
    timed_span_last_day,
)
from calendar_app.infrastructure.google_sync.common import is_gcal_enabled
from calendar_app.infrastructure.i18n import t
from calendar_app.presentation.locale_names import (
    calendar_display_name,
    weekday_name,
)
from calendar_app.presentation.locale_names import (
    month_name as locale_month_name,
)
from calendar_app.presentation.theme.task_glyphs import event_qicon, is_completed_row
from calendar_app.presentation.theme.ui_tokens import get_ui_shape_tokens
from calendar_app.presentation.widgets.schedule_info import build_schedule_hover_html
from calendar_app.shared.calendar_display_settings import (
    next_weekday_display_mode,
    weekday_display_flags,
    weekday_display_mode_for,
)
from calendar_app.shared.color_utils import derive_ui_palette, hue_shifted_rgba, weekend_text_color
from calendar_app.shared.icon_map import ICON
from calendar_app.shared.icon_map import icon as _ic
from calendar_app.shared.icon_map import strip_leading_emoji as _se
from calendar_app.shared.qt_helpers import find_parent_dock
from calendar_app.shared.search_utils import clean_calendar_description
from calendar_app.shared.search_utils import clean_display_text as _tooltip_clean_text
from calendar_app.shared.theme_settings import (
    get_theme_color,
    get_theme_palette_inputs,
)
from calendar_app.shared.typography import get_typography_scale
from calendar_app.shared.ui_tokens import get_ui_tokens

logger = logging.getLogger(__name__)

_calendar_meta_cache = None


def _font_role(role="body"):
    """Use the applied application font without reopening settings per label."""
    app = QApplication.instance()
    base = app.font().pointSizeF() if app is not None else None
    scale = get_typography_scale(base_pt=base if base and base > 0 else 11)
    return f"{getattr(scale, role + '_pt'):g}pt"


def invalidate_calendar_meta_cache():
    global _calendar_meta_cache
    _calendar_meta_cache = None


def _build_color_icon(color_hex: str | None, size: int = 14) -> QIcon:
    """Build a circular color icon for use in menus."""
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    fallback_accent = _calendar_default_accent()
    color = QColor(str(color_hex or fallback_accent))
    if not color.isValid():
        color = QColor(fallback_accent)

    painter.setBrush(QBrush(color))
    # Subtle border to ensure visibility on all backgrounds
    border_color = color.lighter(120) if color.lightness() < 50 else color.darker(120)
    painter.setPen(QPen(border_color, 0.5))

    painter.drawEllipse(1, 1, size - 3, size - 3)
    painter.end()
    return QIcon(px)


def _ui_palette():
    text_theme, panel_base, opacity_factor = get_theme_palette_inputs()
    return derive_ui_palette(text_theme, panel_base, opacity_factor)


def _ui_tokens(settings=None):
    return get_ui_tokens(settings=settings)


def _shape_tokens(settings=None):
    return get_ui_shape_tokens(settings=settings)


def _resolve_calendar_tokens(tokens=None, settings=None):
    resolved = dict(_ui_tokens(settings=settings))
    if tokens:
        resolved.update(tokens)
    return resolved


def _resolve_calendar_shape(shape=None, settings=None):
    resolved = dict(_shape_tokens(settings=settings))
    if shape:
        resolved.update(shape)
    return resolved


def _calendar_default_accent(tokens=None) -> str:
    resolved = _resolve_calendar_tokens(tokens=tokens)
    return str(resolved.get("accent", _ui_tokens().get("accent", "#4da6ff")))


def _month_grid_start(first_day: QDate, start_monday: bool = True) -> QDate:
    weekday = first_day.dayOfWeek()
    offset = (weekday - 1) if start_monday else (weekday % 7)
    return first_day.addDays(-offset)


def _month_grid_end(last_day: QDate, start_monday: bool = True) -> QDate:
    weekday = last_day.dayOfWeek()
    if start_monday:
        trailing = 7 - weekday
    else:
        trailing = (6 - (weekday % 7)) % 7
    return last_day.addDays(trailing)


def _build_month_dates(
    target_date: QDate, *, show_weekends: bool = True, start_monday: bool = True
) -> list[QDate]:
    """Return the minimal full-week date span needed to render the selected month."""
    if not isinstance(target_date, QDate) or not target_date.isValid():
        return []

    first_day = QDate(target_date.year(), target_date.month(), 1)
    last_day = first_day.addMonths(1).addDays(-1)
    start_grid = _month_grid_start(first_day, start_monday=start_monday)
    end_grid = _month_grid_end(last_day, start_monday=start_monday)

    dates: list[QDate] = []
    day = start_grid
    while day <= end_grid:
        if show_weekends or day.dayOfWeek() < 6:
            dates.append(day)
        day = day.addDays(1)
    return dates


def _calendar_scroll_style() -> str:
    return "QScrollArea { background: transparent; border: none; }"


def refresh_week_planner_theme(app):
    """Repaint the calendar surface for the current opacity without a rebuild.

    Covers the month grid as well as the weekly time grid: before, only the
    week grid followed live opacity changes, so the month calendar kept its old
    transparency next to already repainted panels until the next re-render.
    """
    from calendar_app.presentation.calendar.week_time_grid import WeekTimeGrid

    center = getattr(app, "center_frame", None)
    if center is None:
        return
    tokens = _ui_tokens(app.settings)
    shape = _shape_tokens(app.settings)
    surface_style = _calendar_surface_style(tokens=tokens, shape=shape)
    grid = center.findChild(WeekTimeGrid)
    surfaces = list(center.findChildren(QFrame, "calendar_surface"))
    if grid is not None and grid.parentWidget() not in surfaces:
        surfaces.append(grid.parentWidget())
    for surface in surfaces:
        if surface.styleSheet() != surface_style:
            surface.setStyleSheet(surface_style)
    if grid is not None:
        grid.apply_theme({**tokens, "calendar_bg": "transparent"})
    toolbar = getattr(app, "calendar_toolbar_widget", None)
    if toolbar is not None:
        toolbar_style = _calendar_toolbar_shell_style(toolbar.is_toolbar_expanded(), tokens, shape)
        if toolbar.styleSheet() != toolbar_style:
            toolbar.setStyleSheet(toolbar_style)


def _jump_week_planner_time(app, minute):
    """Move the current grid and keep explicit jumps as the saved scroll position."""
    from calendar_app.presentation.calendar.week_time_grid import WeekTimeGrid

    grid = app.center_frame.findChild(WeekTimeGrid)
    if grid is None:
        return
    if minute is None:
        now = QTime.currentTime()
        minute = max(0, now.hour() * 60 + now.minute() - 60)
    minute = max(0, min(1440, int(minute)))
    grid.scroll_to_time(minute)
    app.settings.setValue("cal_week_scroll_minutes", minute)


def _accent_rgba(alpha: float, tokens=None):
    color = QColor(_calendar_default_accent(tokens=tokens))
    if not color.isValid():
        color = QColor(_calendar_default_accent())
    return f"rgba({color.red()},{color.green()},{color.blue()},{alpha})"


def _today_pill_colors(tokens) -> tuple[str, str]:
    """Fill and number colour for the today pill (shared accent-fill rule)."""
    from calendar_app.shared.color_utils import readable_accent_fill

    return readable_accent_fill(tokens.get("accent") or "#4da6ff")


def _calendar_surface_style(tokens=None, shape=None):
    tokens = _resolve_calendar_tokens(tokens=tokens)
    shape = _resolve_calendar_shape(shape=shape)
    surface_radius = int(shape.get("calendar_surface_radius", 8))
    selection_radius = int(shape.get("calendar_selection_badge_radius", 14))
    # Grid lines at 60 % of the divider: the cells still read as a grid, but
    # the event chips and the today mark carry the eye instead of the lines.
    from calendar_app.shared.color_utils import parse_css_color

    divider_color = parse_css_color(tokens["divider"], "#2c3246")
    cell_border = (
        f"rgba({divider_color.red()},{divider_color.green()},"
        f"{divider_color.blue()},{divider_color.alphaF() * 0.6:.3f})"
    )
    accent_hover = _accent_rgba(0.08, tokens)
    accent_selected = _accent_rgba(0.10, tokens)
    accent_selected_border = _accent_rgba(0.55, tokens)
    today_tint = _accent_rgba(0.05, tokens)
    today_fill, today_text = _today_pill_colors(tokens)
    today_pill_radius = max(4, min(10, selection_radius))
    # A light accent wash with a thin translucent outline: enough to see the
    # span over translucent panels without shouting. The ends are a touch
    # stronger and carry accent day numbers.
    range_fill = _accent_rgba(0.10, tokens)
    range_end_fill = _accent_rgba(0.16, tokens)
    range_line = _accent_rgba(0.50, tokens)
    range_edge = _calendar_default_accent(tokens=tokens)
    range_pill_text = tokens.get("text_inverse", "#ffffff")
    # Ctrl+copy drops use the accent turned 120 degrees round the colour wheel.
    copy_base = QColor(range_edge).name() if QColor(range_edge).isValid() else "#4da6ff"
    return f"""
        QFrame#calendar_surface {{
            background-color: {tokens["bg_main"]};
            border-radius: {surface_radius}px;
            border: 1px solid {tokens["divider"]};
        }}
        QWidget#calendar_weekday_header {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {cell_border};
        }}
        ClickableCell {{
            background-color: {tokens.get("cell_bg", "transparent")};
            border: none;
            border-right: 1px solid {cell_border};
            border-bottom: 1px solid {cell_border};
            border-radius: 0px;
        }}
        ClickableCell:hover {{
            background-color: {accent_hover};
            border: 1px solid {_accent_rgba(0.3, tokens)};
        }}
        ClickableCell[is_today="true"] {{
            background-color: {today_tint};
            border-top: 2px solid {tokens["accent"]};
        }}
        ClickableCell[selected_date="true"] {{
            background-color: {accent_selected};
            border: 1px solid {accent_selected_border};
            border-radius: {selection_radius}px;
        }}
        ClickableCell[keyboardFocused="true"] {{
            border: 2px dashed {tokens["accent"]};
            border-radius: {min(4, selection_radius)}px;
        }}
        QLabel#dayNumLabel {{
            color: {tokens["text_primary"]};
            background: transparent;
            border: none;
            font-size: {_font_role("section")};
            font-weight: 500;
            padding: 5px 8px;
        }}
        ClickableCell[day_of_week="7"] QLabel#dayNumLabel {{
            color: {weekend_text_color(tokens)};
        }}
        ClickableCell[is_other_month="true"] QLabel#dayNumLabel {{
            color: {tokens["text_faint"]};
        }}
        ClickableCell[selected_date="true"] QLabel#dayNumLabel {{
            color: {tokens["accent"]};
            font-weight: 700;
        }}
        ClickableCell[is_today="true"] QLabel#dayNumLabel {{
            color: {today_text};
            background-color: {today_fill};
            font-weight: 700;
            border-radius: {today_pill_radius}px;
            padding: 1px 8px;
            margin: 4px 0 4px 4px;
        }}
        /* Multi-day create range (empty-cell drag and its open dialog). It must
           live in this surface stylesheet: an ancestor stylesheet always beats
           the application one, so the global range rules never reached cells.
           Placed after selected/keyboard rules so the range wins on its days. */
        ClickableCell[create_range_preview="true"] {{
            background-color: {range_fill};
            border: none;
            border-top: 1px solid {range_line};
            border-bottom: 1px solid {range_line};
            border-radius: 0px;
        }}
        ClickableCell[create_range_preview="true"][create_range_start="true"] {{
            background-color: {range_end_fill};
            border-left: 2px solid {range_line};
            border-top-left-radius: {selection_radius}px;
            border-bottom-left-radius: {selection_radius}px;
        }}
        ClickableCell[create_range_preview="true"][create_range_end="true"] {{
            background-color: {range_end_fill};
            border-right: 2px solid {range_line};
            border-top-right-radius: {selection_radius}px;
            border-bottom-right-radius: {selection_radius}px;
        }}
        ClickableCell[create_range_preview="true"][create_range_start="true"] QLabel#dayNumLabel,
        ClickableCell[create_range_preview="true"][create_range_end="true"] QLabel#dayNumLabel {{
            color: {range_edge};
            font-weight: 700;
        }}
        /* Today keeps its pill text on a range end: the accent number above
           would vanish into the accent-filled today pill. */
        ClickableCell[is_today="true"][create_range_preview="true"][create_range_start="true"] QLabel#dayNumLabel,
        ClickableCell[is_today="true"][create_range_preview="true"][create_range_end="true"] QLabel#dayNumLabel {{
            color: {today_text};
        }}
        /* Dropping an existing task: the days it will cover after the drop... */
        ClickableCell[drag_range_preview="true"] {{
            background-color: {_accent_rgba(0.16, tokens)};
            border: none;
            border-top: 2px solid {_accent_rgba(0.6, tokens)};
            border-bottom: 2px solid {_accent_rgba(0.6, tokens)};
            border-radius: 0px;
        }}
        ClickableCell[drag_range_preview="true"][drag_range_start="true"] {{
            border-left: 2px solid {_accent_rgba(0.6, tokens)};
            border-top-left-radius: {selection_radius}px;
            border-bottom-left-radius: {selection_radius}px;
        }}
        ClickableCell[drag_range_preview="true"][drag_range_end="true"] {{
            border-right: 2px solid {_accent_rgba(0.6, tokens)};
            border-top-right-radius: {selection_radius}px;
            border-bottom-right-radius: {selection_radius}px;
        }}
        /* ...and the day under the pointer: accent for move, a hue-shifted
           colour for Ctrl+copy, pulsing while the pointer rests there. */
        ClickableCell[drag_mode="move"] {{
            background-color: {_accent_rgba(0.30, tokens)};
            border: 2px solid {range_edge};
            border-radius: {selection_radius}px;
        }}
        ClickableCell[drag_mode="move"][drag_pulse="on"] {{
            background-color: {_accent_rgba(0.42, tokens)};
        }}
        ClickableCell[drag_mode="move"] QLabel#dayNumLabel {{
            color: {range_pill_text};
            font-weight: 800;
            background-color: {range_edge};
            border-radius: 6px;
        }}
        ClickableCell[drag_mode="copy"] {{
            background-color: {hue_shifted_rgba(copy_base, 120, 0.25)};
            border: 2px solid {hue_shifted_rgba(copy_base, 120, 1.0)};
            border-radius: {selection_radius}px;
        }}
        ClickableCell[drag_mode="copy"][drag_pulse="on"],
        ClickableCell[drag_mode="copy"][drag_batch="true"] {{
            background-color: {hue_shifted_rgba(copy_base, 120, 0.36)};
        }}
        ClickableCell[drag_mode="copy"] QLabel#dayNumLabel {{
            color: {range_pill_text};
            font-weight: 800;
            background-color: {hue_shifted_rgba(copy_base, 120, 1.0)};
            border-radius: 6px;
        }}
    """


_WEEKDAY_BAND_PADDING = 8
# Qt's default layout margin around the calendar surface's content.
_SURFACE_CONTENT_MARGIN = 9


def _build_month_weekday_header(dates, tokens):
    header = QWidget()
    header.setObjectName("calendar_weekday_header")
    # A plain QWidget needs styled-background painting to render its separator
    # consistently over the Windows translucent calendar surface.
    header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    layout = QHBoxLayout(header)
    # The names sit in the band between the calendar toolbar and the grid; equal
    # padding inside the header centers them there (see the caller's margins).
    layout.setContentsMargins(0, _WEEKDAY_BAND_PADDING, 0, _WEEKDAY_BAND_PADDING)
    layout.setSpacing(0)
    for date in dates:
        label = QLabel(QLocale().dayName(date.dayOfWeek(), QLocale.FormatType.ShortFormat))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        color = weekend_text_color(tokens) if date.dayOfWeek() == 7 else tokens["text_secondary"]
        label.setStyleSheet(
            f"color: {color}; background: transparent; border: none; "
            f"font-size: {_font_role('caption')}; font-weight: 600; padding: 0px 4px;"
        )
        label.ensurePolished()
        label.setMinimumHeight(label.fontMetrics().height() + 2)
        layout.addWidget(label, 1)
    header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return header


def _weekday_display_action_text(mode):
    labels = {
        "header": t("calendar.weekday_display.header", "상단만"),
        "date": t("calendar.weekday_display.date", "날짜 옆만"),
        "both": t("calendar.weekday_display.both", "둘 다"),
        "hidden": t("calendar.weekday_display.hidden", "숨김"),
    }
    return t("calendar.weekday_display.action", "요일 표시: {mode}", mode=labels[mode])


def _calendar_toolbar_shell_style(expanded: bool, tokens=None, shape=None):
    if not expanded:
        return """
            QWidget#calendar_toolbar {
                background-color: transparent;
                border: none;
            }
        """
    tokens = _resolve_calendar_tokens(tokens=tokens)
    shape = _resolve_calendar_shape(shape=shape)
    toolbar_radius = int(shape.get("calendar_toolbar_surface_radius", 8))
    return f"""
        QWidget#calendar_toolbar {{
            background-color: {tokens["bg_main"]};
            border-radius: {toolbar_radius}px;
            border: 1px solid {tokens["divider"]};
        }}
    """


def _calendar_toolbar_style_bundle(tokens=None, shape=None):
    tokens = _resolve_calendar_tokens(tokens=tokens)
    shape = _resolve_calendar_shape(shape=shape)
    button_radius = int(shape.get("calendar_toolbar_button_radius", 8))
    menu_radius = int(shape.get("calendar_menu_radius", 6))
    menu_item_radius = int(shape.get("calendar_menu_item_radius", 4))
    date_radius = int(shape.get("calendar_date_badge_radius", 9))
    selection_radius = int(shape.get("calendar_selection_badge_radius", 10))
    more_radius = int(shape.get("calendar_more_button_radius", 4))
    btn_txt = tokens["text_primary"]
    btn_subtxt = tokens["text_secondary"]
    # The toolbar already sits on the calendar's main surface. Keeping the
    # resting controls transparent avoids stacking independently tinted alpha
    # layers, which visibly changes their colour over a desktop wallpaper.
    btn_bg = "transparent"
    btn_hover = tokens.get("bg_item_hover", tokens.get("bg_hover", btn_bg))
    # Resting buttons use the light control outline; hover returns to the
    # full border so the control still answers the pointer.
    btn_border = tokens.get("border_control", tokens.get("border_soft", tokens["border"]))
    btn_border_strong = tokens["border"]
    accent_soft = tokens.get("accent_soft", _accent_rgba(0.16, tokens))
    accent_border = tokens.get("accent_border", _accent_rgba(0.40, tokens))
    accent_soft_strong = _accent_rgba(0.24, tokens)
    accent_soft_hover = _accent_rgba(0.32, tokens)
    accent_soft_pressed = _accent_rgba(0.40, tokens)
    menu_bg = tokens.get("bg_alt", tokens["bg_main"])
    menu_txt = tokens["text_primary"]
    menu_checked = tokens["accent"]
    divider = tokens["divider"]
    return {
        "today_btn": f"""
            QPushButton {{
                color: {btn_txt};
                background: {btn_bg};
                font-weight: 600;
                font-size: {_font_role()};
                border-radius: {button_radius}px;
                padding: 4px 12px;
                border: 1px solid {btn_border};
            }}
            QPushButton:hover {{
                background: {accent_soft_hover};
                border: 1px solid {accent_border};
                color: {btn_txt};
            }}
            QPushButton:pressed {{
                background: {accent_soft_pressed};
                border: 1px solid {accent_border};
            }}
            QPushButton:disabled {{
                color: {btn_txt};
                background: {accent_soft};
                border: 1px solid {btn_border};
            }}
        """,
        "nav_group": f"""
            QWidget#calendar_month_nav {{
                background: {btn_bg};
                border: none;
                border-radius: {date_radius}px;
            }}
        """,
        "nav_btn": f"""
            QPushButton {{
                color: {btn_txt};
                background: {btn_bg};
                font-weight: bold;
                font-size: {_font_role("caption")};
                border-radius: {button_radius}px;
                padding: 3px 8px;
                border: none;
                min-width: 30px;
                max-width: 30px;
            }}
            QPushButton:hover {{
                color: {btn_txt};
                background: {accent_soft};
            }}
            QPushButton:pressed {{
                background: {accent_soft_strong};
            }}
        """,
        "menu_btn": f"""
            QPushButton {{
                color: {btn_txt};
                background: {btn_bg};
                font-weight: bold;
                font-size: {_font_role()};
                border-radius: {button_radius}px;
                padding: 4px 12px;
                border: 1px solid {btn_border};
            }}
            QPushButton:hover {{
                color: {btn_txt};
                background: {accent_soft};
                border: 1px solid {btn_border_strong};
            }}
            QPushButton:open {{
                background: {accent_soft_strong};
                border: 1px solid {accent_border};
                color: {btn_txt};
            }}
            QPushButton::menu-indicator {{
                image: none;
                width: 0px;
            }}
        """,
        "icon_btn": f"""
            QPushButton {{
                color: {btn_txt};
                background: {btn_bg};
                border: 1px solid {btn_border};
                font-size: {_font_role("caption")};
                min-width: 28px;
                max-width: 28px;
                height: 28px;
                border-radius: {button_radius}px;
                padding: 0;
            }}
            QPushButton:hover {{
                color: {btn_txt};
                background: {accent_soft_strong};
                border: 1px solid {btn_border_strong};
            }}
            QPushButton:pressed {{
                background: {accent_soft_hover};
                border: 1px solid {accent_border};
            }}
        """,
        "dropdown_menu": f"""
            QMenu {{
                background-color: {menu_bg};
                color: {menu_txt};
                border: 1px solid {btn_border};
                padding: 4px;
                border-radius: {menu_radius}px;
                font-size: {_font_role()};
            }}
            QMenu::item {{
                padding: 6px 20px 6px 12px;
                border-radius: {menu_item_radius}px;
                margin: 1px 2px;
            }}
            QMenu::item:selected {{
                background: {accent_soft_strong};
                border: 1px solid {accent_border};
                color: {menu_txt};
            }}
            QMenu::item:checked {{
                color: {menu_checked};
            }}
            QMenu::separator {{
                height: 1px;
                background: {divider};
                margin: 4px 8px;
            }}
        """,
        "date_label": f"""
            QPushButton {{
                color: {btn_txt};
                font-weight: 700;
                font-size: {_font_role()};
                padding: 5px 12px;
                border: none;
                background: {btn_bg};
                min-width: 108px;
            }}
            QPushButton:hover, QPushButton:open {{
                background: {accent_soft};
            }}
            QPushButton::menu-indicator {{
                image: none;
                width: 0px;
            }}
        """,
        "nav_divider": "background: transparent; border: none;",
        "selection_label": (
            f"color: {btn_subtxt}; padding: 2px 12px; "
            f"background: {accent_soft}; border: 1px solid {accent_border}; "
            f"border-radius: {selection_radius}px;"
        ),
        # Shown only while items are selected, so it uses the stronger accent
        # fill: the count must read as a live state, not a hint.
        "selection_chip": f"""
            QPushButton {{
                color: {btn_txt};
                background: {accent_soft_strong};
                font-weight: bold;
                font-size: {_font_role("caption")};
                border-radius: {selection_radius}px;
                padding: 3px 10px;
                border: 1px solid {accent_border};
                min-width: 0;
            }}
            QPushButton:hover, QPushButton:focus {{
                background: {accent_soft_hover};
                border: 1px solid {tokens["accent"]};
            }}
            QPushButton:open, QPushButton:pressed {{
                background: {accent_soft_pressed};
                border: 1px solid {tokens["accent"]};
            }}
            QPushButton::menu-indicator {{
                image: none;
                width: 0px;
            }}
        """,
        "more_btn": (
            f"QPushButton {{ color: {btn_subtxt}; font-size: {_font_role('caption')}; font-weight: 600; "
            f"background: {tokens.get('bg_item_hover', btn_hover)}; border: none; text-align: center; "
            f"padding: 1px 8px; margin: 1px 3px; border-radius: {max(4, more_radius)}px; }} "
            f"QPushButton:hover {{ background-color: {_accent_rgba(0.18, tokens)}; color: {btn_txt}; }}"
        ),
    }


def _format_toolbar_date(date: QDate, is_month_mode: bool, *, compact=False) -> str:
    """Return a compact, locale-aware title for the calendar toolbar."""
    if compact:
        return QLocale().toString(date, "yyyy.MM" if is_month_mode else "MM.dd")
    if is_month_mode:
        # Standalone (nominative) name: Russian "ноябрь 2026", not "ноября 2026".
        month_name = locale_month_name(date.month())
        template = t("calendar.month_title", "{month_name} {year}")
        try:
            return str(template).format(
                year=date.year(),
                month=date.month(),
                month_name=month_name,
            )
        except (KeyError, ValueError):
            return f"{month_name} {date.year()}"

    target_day_name = weekday_name(date.dayOfWeek() - 1)
    return date.toString("yyyy.MM.dd") + f" ({target_day_name})"


def _subscription_detail_style_bundle(tokens=None, shape=None):
    tokens = _resolve_calendar_tokens(tokens=tokens)
    shape = _resolve_calendar_shape(shape=shape)
    detail_radius = int(shape.get("calendar_menu_item_radius", 4))
    return {
        "title": f"font-size: {_font_role('section')}; font-weight: bold; color: {tokens['accent']}; padding-bottom: 10px;",
        "separator": f"color: {tokens['divider']}; margin-bottom: 10px;",
        "scroll": _calendar_scroll_style(),
        "inner": "background: transparent;",
        "key_label": (
            f"color: {tokens['text_secondary']}; font-size: {_font_role('caption')}; "
            "min-width: 78px; max-width: 78px;"
        ),
        "value": f"color: {tokens['text_primary']}; font-size: {_font_role()};",
        "value_muted": f"color: {tokens['text_muted']}; font-size: {_font_role()};",
        "copy_btn": (
            f"QPushButton {{ color: {tokens['text_secondary']}; font-size: {_font_role('caption')}; "
            f"border: 1px solid {tokens['border']}; "
            f"border-radius: {detail_radius}px; padding: 1px 4px; }} "
            f"QPushButton:hover {{ color: {tokens['accent']}; "
            f"border-color: {tokens.get('accent_border', _accent_rgba(0.4, tokens))}; }}"
        ),
        "divider": f"color: {tokens['divider']}; margin: 2px 0;",
    }


class _CalToolbarScroll(QScrollArea):
    """Adapt toolbar controls to the viewport before falling back to scrolling."""

    def __init__(self, content, fit_width):
        super().__init__()
        self._fit_width = fit_width
        self.setObjectName("calendar_toolbar_scroll")
        self.viewport().setObjectName("calendar_toolbar_viewport")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QScrollArea#calendar_toolbar_scroll, QWidget#calendar_toolbar_viewport "
            "{ background: transparent; border: none; }"
        )
        self.setWidget(content)
        content.installEventFilter(self)
        content.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.horizontalScrollBar().rangeChanged.connect(self._update_height)
        self._update_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_width(self.viewport().width())

    def eventFilter(self, watched, event):
        if watched is self.widget() and event.type() == QEvent.Type.LayoutRequest:
            self._fit_width(self.viewport().width())
            self._update_height()
        return super().eventFilter(watched, event)

    def _update_height(self, *_):
        content = self.widget()
        height = content.sizeHint().height() if content else 0
        if self.horizontalScrollBar().maximum() > 0:
            height += self.horizontalScrollBar().sizeHint().height()
        if self.height() != height or self.minimumHeight() != height:
            self.setFixedHeight(height)


class _CalToolbarWidget(QWidget):
    """Toolbar widget that supports dock drag and collapse/expand behavior."""

    def __init__(self):
        super().__init__()
        self._dock_ref = None
        self._content_widget = None
        self._expanded = True
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("calendar_toolbar")
        self._apply_visual_style(expanded=True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def _apply_visual_style(self, expanded: bool):
        self.setStyleSheet(_calendar_toolbar_shell_style(expanded))

    def set_content_widget(self, content: QWidget):
        self._content_widget = content

    def set_toolbar_expanded(self, expanded: bool):
        expanded = bool(expanded)
        self._expanded = expanded
        if self._content_widget is not None:
            self._content_widget.setVisible(expanded)
        self._apply_visual_style(expanded)
        if expanded:
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        else:
            self.setFixedHeight(6)
        self.updateGeometry()

    def is_toolbar_expanded(self):
        return self._expanded

    def _dock(self):
        return find_parent_dock(self, self._dock_ref)

    def bind_dock(self, dock):
        self._dock_ref = dock

    def mousePressEvent(self, event):
        dock = self._dock()
        if dock:
            dock.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        dock = self._dock()
        if dock:
            dock.mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        dock = self._dock()
        if dock:
            dock.mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        dock = self._dock()
        if dock:
            dock.mouseDoubleClickEvent(event)


class _CalendarSurfaceFrame(QFrame):
    """Background drag zone delegating to native Qt dock drag when toolbar is collapsed."""

    def __init__(self, app):
        super().__init__()
        self._app = app
        self._drag_delegating = False
        self._sys_drag_active = False
        self._sys_drag_mode = None
        self._press_global = None
        self.setMouseTracking(True)

    def _center_dock(self):
        return getattr(self._app, "center_dock", None)

    def _toolbar_collapsed(self):
        tb = getattr(self._app, "calendar_toolbar_widget", None)
        if tb is not None and hasattr(tb, "is_toolbar_expanded"):
            return not tb.is_toolbar_expanded()
        if hasattr(self._app, "_calendar_toolbar_visible_setting"):
            return not self._app._calendar_toolbar_visible_setting()
        return False

    def _floating_drag_zone(self, dock, global_pos, corner_px=16, edge_px=10):
        g = dock.frameGeometry()
        x = global_pos.x() - g.left()
        y = global_pos.y() - g.top()
        w = g.width()
        h = g.height()
        if x < 0 or y < 0 or x > w or y > h:
            return None
        if x <= corner_px and y <= corner_px:
            return "corner_tl"
        if x >= (w - corner_px) and y <= corner_px:
            return "corner_tr"
        if x <= corner_px and y >= (h - corner_px):
            return "corner_bl"
        if x >= (w - corner_px) and y >= (h - corner_px):
            return "corner_br"
        if x <= edge_px or x >= (w - edge_px) or y <= edge_px or y >= (h - edge_px):
            return "edge_move"
        return None

    def _start_system_move(self, dock):
        try:
            win = dock.windowHandle()
            if win is None or not hasattr(win, "startSystemMove"):
                return False
            return bool(win.startSystemMove())
        except Exception:
            return False

    def _start_system_resize(self, dock, edges):
        try:
            win = dock.windowHandle()
            if win is None or not hasattr(win, "startSystemResize"):
                return False
            return bool(win.startSystemResize(edges))
        except Exception:
            return False

    def _dock_under_cursor(self, global_pos):
        dock = self._center_dock()
        dm = getattr(self._app, "dock_manager", None)
        if dm is None:
            return None

        w = QApplication.widgetAt(global_pos)
        while w is not None and not isinstance(w, QDockWidget):
            w = w.parentWidget()
        if isinstance(w, QDockWidget) and w is not dock and not w.isFloating() and w.isVisible():
            return w

        # Relax hit-test: allow snapping to a nearby dock even when cursor is on splitter/gap.
        snap_px = 80
        nearest = None
        nearest_dist2 = None
        for cand in dm.findChildren(QDockWidget):
            if cand is dock or cand.isFloating() or not cand.isVisible():
                continue
            g = cand.frameGeometry()
            inflated = g.adjusted(-snap_px, -snap_px, snap_px, snap_px)
            if not inflated.contains(global_pos):
                continue
            cx = min(max(global_pos.x(), g.left()), g.right())
            cy = min(max(global_pos.y(), g.top()), g.bottom())
            dx = global_pos.x() - cx
            dy = global_pos.y() - cy
            dist2 = (dx * dx) + (dy * dy)
            if nearest is None or dist2 < nearest_dist2:
                nearest = cand
                nearest_dist2 = dist2

        if nearest is not None:
            return nearest
        return None

    def _nearest_side_in_rect(self, x, y, w, h):
        w = max(1, w)
        h = max(1, h)
        d_left = x
        d_right = w - x
        d_top = y
        d_bottom = h - y
        min_d = min(d_left, d_right, d_top, d_bottom)
        if min_d == d_left:
            return "left"
        if min_d == d_right:
            return "right"
        if min_d == d_top:
            return "top"
        return "bottom"

    def _split_side_in_rect(self, x, y, w, h):
        """Use center-line based split decision so docking triggers earlier."""
        w = max(1, w)
        h = max(1, h)
        nx = min(1.0, max(0.0, x / w))
        ny = min(1.0, max(0.0, y / h))
        dx = nx - 0.5
        dy = ny - 0.5
        # Make top/bottom split easier than left/right:
        # 1) Strong vertical zones near top/bottom always map vertically.
        # 2) Around center, apply a vertical bias factor.
        if ny <= 0.45:
            return "top"
        if ny >= 0.55:
            return "bottom"

        vertical_bias = 1.35
        if abs(dy) * vertical_bias >= abs(dx):
            return "bottom" if dy >= 0 else "top"
        return "right" if dx >= 0 else "left"

    def _relaxed_redock(self, global_pos):
        dock = self._center_dock()
        dm = getattr(self._app, "dock_manager", None)
        if dock is None or dm is None or not dock.isFloating():
            return False

        target = self._dock_under_cursor(global_pos)
        dock.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)

        try:
            if target is not None:
                local = target.mapFromGlobal(global_pos)
                # Relaxed rule: crossing target midline is enough to select docking side.
                side = self._split_side_in_rect(
                    local.x(), local.y(), target.width(), target.height()
                )
                target_area = dm.dockWidgetArea(target)
                if target_area == Qt.DockWidgetArea.NoDockWidgetArea:
                    target_area = Qt.DockWidgetArea.LeftDockWidgetArea
                dm.addDockWidget(target_area, dock)
                orientation = (
                    Qt.Orientation.Horizontal
                    if side in ("left", "right")
                    else Qt.Orientation.Vertical
                )
                dm.splitDockWidget(target, dock, orientation)
                if side in ("left", "top"):
                    dm.splitDockWidget(dock, target, orientation)
                dock.setFloating(False)
                if hasattr(self._app, "sync_panel_menu_state"):
                    self._app.sync_panel_menu_state()
                return True
        except Exception:
            pass

        # Fallback: dock by nearest side of the whole dock manager.
        top_left = dm.mapToGlobal(QPoint(0, 0))
        rel_x = global_pos.x() - top_left.x()
        rel_y = global_pos.y() - top_left.y()
        if rel_x < 0 or rel_y < 0 or rel_x > dm.width() or rel_y > dm.height():
            return False
        side = self._split_side_in_rect(rel_x, rel_y, dm.width(), dm.height())
        area_map = {
            "left": Qt.DockWidgetArea.LeftDockWidgetArea,
            "right": Qt.DockWidgetArea.RightDockWidgetArea,
            "top": Qt.DockWidgetArea.TopDockWidgetArea,
            "bottom": Qt.DockWidgetArea.BottomDockWidgetArea,
        }
        dm.addDockWidget(area_map[side], dock)
        dock.setFloating(False)
        if hasattr(self._app, "sync_panel_menu_state"):
            self._app.sync_panel_menu_state()
        return True

    def mousePressEvent(self, event):
        self._press_global = event.globalPosition().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._toolbar_collapsed():
            dock = self._center_dock()
            if dock is not None:
                if dock.isFloating():
                    zone = self._floating_drag_zone(dock, event.globalPosition().toPoint())
                    if zone and zone.startswith("corner_"):
                        edge_map = {
                            "corner_tl": Qt.Edge.TopEdge | Qt.Edge.LeftEdge,
                            "corner_tr": Qt.Edge.TopEdge | Qt.Edge.RightEdge,
                            "corner_bl": Qt.Edge.BottomEdge | Qt.Edge.LeftEdge,
                            "corner_br": Qt.Edge.BottomEdge | Qt.Edge.RightEdge,
                        }
                        self._sys_drag_active = self._start_system_resize(dock, edge_map[zone])
                        self._sys_drag_mode = "resize"
                        if self._sys_drag_active:
                            event.accept()
                            return
                    elif zone == "edge_move":
                        self._sys_drag_active = self._start_system_move(dock)
                        self._sys_drag_mode = "move"
                        if self._sys_drag_active:
                            event.accept()
                            return

                self._drag_delegating = True
                dock.mousePressEvent(event)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._toolbar_collapsed()
            and self._drag_delegating
            and (event.buttons() & Qt.MouseButton.LeftButton)
        ):
            dock = self._center_dock()
            if dock is not None:
                dock.mouseMoveEvent(event)
                event.accept()
                return
        if self._toolbar_collapsed() and not (event.buttons() & Qt.MouseButton.LeftButton):
            dock = self._center_dock()
            if dock is not None:
                if dock.isFloating():
                    zone = self._floating_drag_zone(dock, event.globalPosition().toPoint())
                    if zone in ("corner_tl", "corner_br"):
                        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                    elif zone in ("corner_tr", "corner_bl"):
                        self.setCursor(Qt.CursorShape.SizeBDiagCursor)
                    elif zone == "edge_move":
                        self.setCursor(Qt.CursorShape.SizeAllCursor)
                    else:
                        self.unsetCursor()
                else:
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.unsetCursor()

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        dock = self._center_dock()
        release_global = event.globalPosition().toPoint()
        press_global, self._press_global = self._press_global, None
        # A plain click on a day cell must not re-dock the floating calendar.
        dragged = (
            press_global is not None
            and (release_global - press_global).manhattanLength()
            >= QApplication.startDragDistance()
        )
        if dragged and self._sys_drag_active and self._sys_drag_mode == "move":
            self._relaxed_redock(release_global)
        if self._drag_delegating and dock is not None:
            dock.mouseReleaseEvent(event)
            if dragged:
                self._relaxed_redock(release_global)
            event.accept()
            self._drag_delegating = False
            self._sys_drag_active = False
            self._sys_drag_mode = None
            return
        self._drag_delegating = False
        self._sys_drag_active = False
        self._sys_drag_mode = None
        super().mouseReleaseEvent(event)


import time  # noqa: E402

from calendar_app.infrastructure.db import search_repo, task_repo  # noqa: E402
from calendar_app.presentation.widgets.ui_components import (  # noqa: E402
    ClickableCell,
    DraggableTaskButton,
    install_hover_info,
)
from calendar_app.shared.search_utils import matches_search_query  # noqa: E402


def _coerce_qdate(value):
    if value is None:
        return None
    if isinstance(value, QDate):
        return value if value.isValid() else None

    text = str(value).strip()
    if not text:
        return None

    normalized = text.replace("/", "-").replace(".", "-")
    date_part = normalized.split(" ")[0]
    if "T" in date_part:
        date_part = date_part.split("T", 1)[0]
    date_part = date_part[:10]
    qdate = QDate.fromString(date_part, "yyyy-MM-dd")
    if qdate.isValid():
        return qdate

    iso_candidate = normalized
    if iso_candidate.endswith("Z"):
        iso_candidate = f"{iso_candidate[:-1]}+00:00"
    try:
        dt = datetime.datetime.fromisoformat(iso_candidate.replace(" ", "T"))
        return QDate(dt.year, dt.month, dt.day)
    except Exception:
        pass

    qdate = QDate.fromString(normalized, Qt.DateFormat.ISODate)
    if qdate.isValid():
        return qdate
    qdate = QDate.fromString(normalized, Qt.DateFormat.ISODateWithMs)
    return qdate if qdate.isValid() else None


def _task_date_range(task_row):
    cached_start = task_row.get("_cached_start_qdate")
    cached_end = task_row.get("_cached_end_qdate")
    if (
        isinstance(cached_start, QDate)
        and cached_start.isValid()
        and isinstance(cached_end, QDate)
        and cached_end.isValid()
    ):
        return cached_start, cached_end

    start_date = _coerce_qdate(task_row.get("deadline")) or _coerce_qdate(
        task_row.get("target_date")
    )
    if not start_date:
        return None, None

    end_date = _coerce_qdate(task_row.get("end_date")) or start_date
    if not int(task_row.get("all_day") or 0):
        last_day = timed_span_last_day(task_row.get("deadline"), task_row.get("end_date"))
        if last_day is not None:
            end_date = QDate(last_day.year, last_day.month, last_day.day)
    if end_date < start_date:
        end_date = start_date
    task_row["_cached_start_qdate"] = start_date
    task_row["_cached_end_qdate"] = end_date
    return start_date, end_date


def _widget_calendar_cache_rows(local_tasks, subscription_tasks):
    """Return detached rows after the calendar has deduplicated its sources."""
    return [dict(task) for task in [*(local_tasks or []), *(subscription_tasks or [])]]


def _is_multi_day_task(task_row):
    start_date, end_date = _task_date_range(task_row)
    return bool(start_date and end_date and start_date < end_date)


def _task_matches_search(task_row, search_query):
    return matches_search_query(
        search_query,
        task_row.get("name", ""),
        task_row.get("memo") or task_row.get("description"),
        task_row.get("location"),
        task_row.get("assignee"),
    )


def _subscription_source_text(task_row):
    return str(
        task_row.get("_calendar_name")
        or task_row.get("_subscription_summary")
        or task_row.get("_subscription_calendar_id")
        or ""
    ).strip()


def _prepare_calendar_display_rows(tasks, calendar_rows, primary_gcal_id="primary"):
    """Keep the owning source readable on detached render records in every view."""
    policy = CalendarVisibility(calendar_rows, primary_gcal_id)
    records = []
    for task in policy.filter_tasks(tasks):
        row = dict(task)
        calendar = policy.calendar_for_task(row)
        if calendar:
            row["_calendar_name"] = calendar_display_name(
                calendar.get("id"), str(calendar.get("name") or "").strip()
            )
        elif not row.get("_subscription_summary"):
            google = not policy.is_visible(row, hide_gcal_items=True)
            row["_calendar_name"] = "Google Calendar" if google else t("sync_unified.local", "로컬")
        records.append(row)
    return records


def _format_subscription_datetime(raw_value) -> str:
    import re

    raw = str(raw_value or "").strip()
    if not raw:
        return ""
    if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", raw):
        return raw.replace("-", ".")
    match = re.match(
        r"^([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2})(?::[0-9]{2})?(.*)$",
        raw,
    )
    if not match:
        return raw
    date_part = match.group(1).replace("-", ".")
    time_part = match.group(2)
    timezone_part = match.group(3)
    timezone_text = ""
    timezone_match = re.match(r"([+-][0-9]{2}:[0-9]{2})", timezone_part)
    if timezone_match:
        timezone_text = f" (UTC{timezone_match.group(1)})"
    elif "Z" in timezone_part:
        timezone_text = " (UTC)"
    return f"{date_part} {time_part}{timezone_text}"


def _subscription_period_text(task_row) -> str:
    """Return a user-facing period, honoring inclusive all-day end dates."""
    all_day = bool(task_row.get("all_day"))
    if all_day:
        start_raw = str(task_row.get("deadline") or task_row.get("_start_raw") or "").strip()
        end_raw = str(task_row.get("end_date") or "").strip()
        if not end_raw:
            raw_exclusive_end = str(task_row.get("_end_raw") or "").strip()
            try:
                start_date = datetime.datetime.strptime(start_raw[:10], "%Y-%m-%d").date()
                exclusive_end = datetime.datetime.strptime(
                    raw_exclusive_end[:10], "%Y-%m-%d"
                ).date()
                end_raw = inclusive_end_from_exclusive(start_date, exclusive_end).isoformat()
            except (TypeError, ValueError):
                end_raw = raw_exclusive_end
        start_disp = _format_subscription_datetime(start_raw[:10])
        end_disp = _format_subscription_datetime(end_raw[:10])
        all_day_label = t("subscription.all_day", "(종일)")
        if start_disp and end_disp and start_disp != end_disp:
            return f"{start_disp} ~ {end_disp}  {all_day_label}"
        return f"{start_disp or end_disp}  {all_day_label}".strip()

    start_raw = str(task_row.get("_start_raw") or task_row.get("deadline") or "").strip()
    end_raw = str(task_row.get("_end_raw") or task_row.get("end_date") or "").strip()
    start_disp = _format_subscription_datetime(start_raw)
    end_disp = _format_subscription_datetime(end_raw)
    if start_disp == end_disp or not end_disp:
        return start_disp
    if start_raw[:10] and start_raw[:10] == end_raw[:10]:
        end_time_only = end_disp.split(" ")[1] if " " in end_disp else end_disp
        return f"{start_disp} ~ {end_time_only}"
    return f"{start_disp} ~ {end_disp}"


def _normalize_subscription_event(subscription_row, event, index):
    all_day = bool(
        str(getattr(event, "start_time", "")).strip()
        and "T" not in str(getattr(event, "start_time", ""))
    )
    start_value = str(getattr(event, "start_time", "") or "").strip()
    end_value = str(getattr(event, "end_time", "") or "").strip()
    if all_day:
        start_str = f"{start_value[:10]} 00:00:00" if start_value else ""
        end_str = start_str
        if end_value:
            try:
                exclusive = datetime.datetime.strptime(end_value[:10], "%Y-%m-%d").date()
                start_date = datetime.datetime.strptime(start_value[:10], "%Y-%m-%d").date()
                inclusive = inclusive_end_from_exclusive(start_date, exclusive)
                end_str = f"{inclusive.isoformat()} 00:00:00"
            except Exception:
                end_str = f"{end_value[:10]} 00:00:00"
    else:
        # Google sends the event's own offset; show it in local wall time like the week view.
        start_dt = _timed_datetime(start_value, None)
        end_dt = _timed_datetime(end_value, None)
        start_str = (
            start_dt.strftime("%Y-%m-%d %H:%M:%S")
            if start_dt
            else start_value.replace("T", " ")[:19]
        )
        end_str = (
            end_dt.strftime("%Y-%m-%d %H:%M:%S") if end_dt else end_value.replace("T", " ")[:19]
        )

    summary = (
        subscription_row.get("summary") or subscription_row.get("calendar_id") or "Subscription"
    )
    synthetic_id = -1 * (
        abs(hash((subscription_row.get("calendar_id"), getattr(event, "id", ""), index)))
        % 2_000_000_000
        + 1
    )
    return {
        "id": synthetic_id,
        "name": getattr(event, "summary", "") or t("common.no_title"),
        "deadline": start_str,
        "end_date": end_str,
        "_start_raw": str(getattr(event, "start_time", "") or "").strip(),
        "_end_raw": str(getattr(event, "end_time", "") or "").strip(),
        "description": getattr(event, "description", "") or "",
        "memo": getattr(event, "description", "") or "",
        "location": getattr(event, "location", "") or "",
        "assignee": "",
        "all_day": int(all_day),
        "priority": "",
        "bg_color": None,
        "is_subscription": True,
        "read_only": True,
        "_subscription_summary": summary,
        "_subscription_calendar_id": subscription_row.get("calendar_id") or "",
        "_gcal_event_id": getattr(event, "id", "") or "",
        "_gcal_status": getattr(event, "status", "") or "",
        "_gcal_updated": getattr(event, "updated_time", "") or "",
    }


def _get_subscription_events(app, start_date_str, end_date_str):
    if not getattr(app, "gcal_sync", None):
        return []
    if (
        not getattr(app.gcal_sync, "is_authenticated", False)
        or getattr(app.gcal_sync, "service", None) is None
    ):
        return []

    primary_calendar_id = ""
    if hasattr(app, "settings"):
        try:
            primary_calendar_id = str(
                app.settings.value("gcal_calendar_id", "primary") or ""
            ).strip()
        except Exception:
            primary_calendar_id = ""

    # calendar 테이블 기반: is_visible=0 → 숨김, 등록된 gcal_id → unified_task 경로 사용(중복 방지)
    _hidden_gcal_ids: set[str] = set()
    _registered_gcal_ids: set[str] = set()
    try:
        from calendar_app.infrastructure.db.calendar_repo import list_calendars as _list_cals

        for _cal in _list_cals(include_inactive=True):
            _gid = str(_cal.get("gcal_calendar_id") or "").strip()
            if not _gid:
                continue
            if not bool(_cal.get("is_visible", 1)):
                _hidden_gcal_ids.add(_gid)
            # calendar 테이블에 등록된 gcal 캘린더는 unified_task로 관리 → subscription 경로 제외
            _registered_gcal_ids.add(_gid)
    except Exception:
        pass

    subscriptions = [
        row
        for row in task_repo.list_gcal_subscriptions(include_inactive=False)
        if int(row.get("is_active") or 0) == 1
        and str(row.get("calendar_id") or "").strip() != primary_calendar_id
        and str(row.get("calendar_id") or "").strip() not in _hidden_gcal_ids
        and str(row.get("calendar_id") or "").strip() not in _registered_gcal_ids
    ]
    if not subscriptions:
        return []

    cache_key = (
        start_date_str,
        end_date_str,
        tuple(sorted(row.get("calendar_id") or "" for row in subscriptions)),
    )
    cache = getattr(app, "_gcal_subscription_events_cache", {})
    cached = cache.get(cache_key)
    if cached and (time.time() - cached["ts"]) < 300:
        return list(cached["rows"])

    rows = []
    for subscription in subscriptions:
        events = app.gcal_sync.fetch_events(
            start_date_str,
            end_date_str,
            calendar_id=subscription.get("calendar_id") or "",
        )
        if not events:
            continue
        for index, event in enumerate(events):
            rows.append(_normalize_subscription_event(subscription, event, index))

    cache[cache_key] = {"ts": time.time(), "rows": list(rows)}
    app._gcal_subscription_events_cache = cache
    return rows


def _connect_task_button_signals(app, btn):
    btn.taskStatusChanged.connect(app.handle_task_status_changed)
    btn.taskPriorityChanged.connect(app.handle_task_priority_changed)
    btn.taskDeleted.connect(app.handle_task_deleted)
    btn.taskClicked.connect(app.handle_task_clicked)
    btn.doubleClicked.connect(app.open_modify_task_dialog)
    btn.colorAutoAssignRequested.connect(app.handle_color_auto_assign_requested)
    btn.colorChangeRequested.connect(app.handle_color_change_requested)
    btn.colorClearRequested.connect(app.handle_color_clear_requested)
    btn.checklistRequested.connect(app.handle_checklist_requested)
    btn.alarmClearRequested.connect(app.handle_alarm_clear_requested)
    btn.taskRenameRequested.connect(app.handle_task_rename_requested)
    btn.taskResized.connect(app.handle_task_resized)


def _connect_calendar_cell_signals(app, cell):
    """Keep modal-opening slots outside the originating mouse event stack."""
    cell.doubleClicked.connect(app.open_task_dialog, Qt.ConnectionType.QueuedConnection)
    cell.clicked.connect(app.handle_cell_click)
    cell.shiftClicked.connect(app.handle_cell_shift_click, Qt.ConnectionType.QueuedConnection)
    cell.rangeSelected.connect(app.handle_cell_drag_range, Qt.ConnectionType.QueuedConnection)
    cell.taskDropped.connect(app.handle_task_dropped)


def _format_task_period_text(task_row):
    start_date, end_date = _task_date_range(task_row)
    if not start_date:
        return ""
    if start_date == end_date:
        return start_date.toString("yyyy.MM.dd")
    return f"{start_date.toString('yyyy.MM.dd')} ~ {end_date.toString('yyyy.MM.dd')}"


def _tooltip_html_text(value):
    cleaned = _tooltip_clean_text(value)
    if not cleaned:
        return ""
    return _html_mod.escape(cleaned).replace("\n", "<br>")


def _tooltip_time_range(task_row):
    start_raw = str(task_row.get("deadline") or "").strip()
    end_raw = str(task_row.get("end_date") or "").strip()

    def _extract_hhmm(raw):
        parts = raw.split()
        if len(parts) < 2:
            return ""
        hhmm = parts[1][:5]
        return hhmm if len(hhmm) == 5 else ""

    start_hhmm = _extract_hhmm(start_raw)
    end_hhmm = _extract_hhmm(end_raw)

    if start_hhmm and end_hhmm and start_hhmm != end_hhmm:
        return f"{start_hhmm} - {end_hhmm}"
    return start_hhmm or end_hhmm


def _month_start_time(task_row):
    if task_row.get("all_day"):
        return ""
    deadline = str(task_row.get("deadline") or "").strip()
    if len(deadline) < 16 or deadline[10] not in " T":
        return ""
    time = QTime.fromString(deadline[11:16], "HH:mm")
    return time.toString("HH:mm") if time.isValid() else ""


def _build_tooltip_rows(rows):
    pal = _ui_palette()
    if not rows:
        return ""

    html_rows = []
    for label, value, extra_style in rows:
        if not value:
            continue
        label_style = (
            "width:74px; min-width:74px; padding:0 8px 2px 0; "
            f"vertical-align:top; color:{pal['text_secondary']}; white-space:nowrap;"
        )
        value_style = f"padding:0 0 2px 0; vertical-align:top; color:{pal['text_primary']};"
        if extra_style:
            label_style += extra_style
            value_style += extra_style
        html_rows.append(
            f"<tr><td style='{label_style}'>{label}</td><td style='{value_style}'>{value}</td></tr>"
        )
    if not html_rows:
        return ""
    return (
        "<table cellspacing='0' cellpadding='0' style='margin-top:5px; border-collapse:collapse;'>"
        + "".join(html_rows)
        + "</table>"
    )


def _theme_harmonized_color(theme_hex, seed_value, tokens=None):
    """Generate a deterministic, theme-harmonized accent color for multiday bars."""
    from PyQt6.QtGui import QColor

    base = QColor(theme_hex)
    if not base.isValid():
        base = QColor(_calendar_default_accent(tokens=tokens))

    # Deterministic "random" hue shifts around theme color.
    shifts = [-42, -30, -20, -10, 8, 18, 28, 40, 52]
    idx = abs(int(seed_value)) % len(shifts)
    hue_shift = shifts[idx]

    h, s, v, _ = base.getHsvF()
    if h < 0:
        h = 0.58  # fallback blue-ish hue
    h = (h + (hue_shift / 360.0)) % 1.0
    s = min(1.0, max(0.42, s + 0.08))
    v = min(1.0, max(0.66, v + 0.04))
    return QColor.fromHsvF(h, s, v).name()


def _build_multiday_tooltip_html(task_row, theme_color):
    html, _info = build_schedule_hover_html(
        task_row,
        theme_color,
        context="calendar",
        source_text=_subscription_source_text(task_row),
    )
    return html


def _build_single_task_tooltip_html(task_row, theme_color):
    """Build rich hover tooltip HTML for single-day events."""
    html, _info = build_schedule_hover_html(
        task_row,
        theme_color,
        context="calendar",
        source_text=_subscription_source_text(task_row),
    )
    return html


def _show_subscription_detail(task_row, parent=None):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (
        QApplication,
        QDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )

    from calendar_app.presentation.dialogs.dialog_emoji import apply_dialog_title
    from calendar_app.presentation.dialogs.dialog_styles import apply_common_dialog_style

    dlg = QDialog(parent)
    apply_dialog_title(dlg, t("subscription.detail_title", "일정 상세 정보"))
    apply_common_dialog_style(dlg, size=(460, 440))
    dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 16, 20, 16)
    root.setSpacing(0)

    tokens = _resolve_calendar_tokens()
    detail_styles = _subscription_detail_style_bundle(tokens=tokens)

    title = str(task_row.get("name") or t("common.no_title", "(제목 없음)")).strip()
    title_lbl = QLabel()
    title_lbl.setTextFormat(Qt.TextFormat.PlainText)
    title_lbl.setText(title)
    title_lbl.setWordWrap(True)
    title_lbl.setStyleSheet(detail_styles["title"])
    root.addWidget(title_lbl)

    sep = QFrame()
    sep.setFrameShape(QFrame.Shape.HLine)
    sep.setStyleSheet(detail_styles["separator"])
    root.addWidget(sep)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setStyleSheet(detail_styles["scroll"])
    inner = QWidget()
    inner.setStyleSheet(detail_styles["inner"])
    form = QVBoxLayout(inner)
    form.setContentsMargins(0, 0, 0, 0)
    form.setSpacing(8)

    def _add_row(icon_label, value, copyable=False, muted=False):
        if not value or not str(value).strip():
            return
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl_key = QLabel(icon_label)
        lbl_key.setStyleSheet(detail_styles["key_label"])
        lbl_key.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        val_text = str(value).strip()
        lbl_val = QLabel()
        lbl_val.setTextFormat(Qt.TextFormat.PlainText)
        lbl_val.setText(val_text)
        lbl_val.setWordWrap(True)
        lbl_val.setStyleSheet(detail_styles["value_muted" if muted else "value"])
        lbl_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(lbl_key)
        row.addWidget(lbl_val, 1)
        if copyable:
            copy_btn = QPushButton(t("common.copy", "복사"))
            copy_btn.setObjectName("ghostBtn")
            copy_btn.setStyleSheet(detail_styles["copy_btn"])
            copy_btn.ensurePolished()
            copy_btn.setMinimumSize(44, max(28, copy_btn.sizeHint().height()))
            copy_btn.clicked.connect(lambda *_, v=val_text: QApplication.clipboard().setText(v))
            row.addWidget(copy_btn)
        form.addLayout(row)

    def _add_divider():
        d = QFrame()
        d.setFrameShape(QFrame.Shape.HLine)
        d.setStyleSheet(detail_styles["divider"])
        form.addWidget(d)

    time_str = _subscription_period_text(task_row)

    _lbl = t("tooltip.label_period", "기간")
    _add_row(_lbl, time_str)

    source = _subscription_source_text(task_row)
    _lbl = t("tooltip.label_calendar", "캘린더")
    _add_row(_lbl, source)

    location = str(task_row.get("location") or "").strip()
    _lbl = t("tooltip.label_location", "장소")
    _add_row(_lbl, location)

    assignee = str(task_row.get("assignee") or "").strip()
    if assignee:
        _lbl = t("tooltip.label_assignee", "담당")
        _add_row(_lbl, assignee)

    desc = clean_calendar_description(
        task_row.get("description") or task_row.get("memo"),
        source_calendar_id=task_row.get("_subscription_calendar_id")
        or task_row.get("gcal_source_calendar_id"),
        sync_mode=task_row.get("gcal_sync_mode"),
    )
    _lbl = t("tooltip.label_description", "설명")
    _add_row(_lbl, desc)

    status_raw = str(task_row.get("_gcal_status") or "").strip()
    _STATUS_LABEL = {
        "confirmed": t("subscription.status_confirmed", "확정"),
        "tentative": t("subscription.status_tentative", "미정"),
        "cancelled": t("subscription.status_cancelled", "취소됨"),
    }
    if status_raw and status_raw != "confirmed":
        _lbl = t("subscription.label_status", "상태")
        _add_row(_lbl, _STATUS_LABEL.get(status_raw, status_raw))

    updated_raw = str(task_row.get("_gcal_updated") or "").strip()
    if updated_raw:
        _add_divider()
        _lbl = t("subscription.label_updated", "수정일")
        _add_row(_lbl, _format_subscription_datetime(updated_raw), muted=True)

    event_id = str(task_row.get("_gcal_event_id") or "").strip()
    if event_id:
        _lbl = t("subscription.label_event_id", "이벤트 ID")
        _add_row(_lbl, event_id, copyable=True, muted=True)

    form.addStretch(1)
    scroll.setWidget(inner)
    root.addWidget(scroll, 1)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(10)

    # Copy button
    copy_btn = QPushButton(t("subscription.action_copy", "내 일정으로 복사"))
    copy_btn.setObjectName("ghost_btn")  # Secondary accent color
    copy_btn.setMinimumWidth(130)
    copy_btn.setMinimumHeight(36)

    def _do_copy():
        if hasattr(parent, "copy_subscription_to_local"):
            parent.copy_subscription_to_local(task_row)
            dlg.accept()

    copy_btn.clicked.connect(_do_copy)
    btn_row.addWidget(copy_btn)

    btn_row.addStretch()

    # Close button
    close_btn = QPushButton(t("common.close", "닫기"))
    close_btn.setObjectName("primary_btn")
    close_btn.setMinimumWidth(80)
    close_btn.setMinimumHeight(36)
    close_btn.clicked.connect(dlg.accept)
    btn_row.addWidget(close_btn)

    root.addSpacing(15)
    root.addLayout(btn_row)

    dlg.exec()


def _assign_lane(start_col: int, end_col: int, lane_occupancy: list) -> int:
    """Find the first free lane for [start_col, end_col] and record occupancy.

    ``lane_occupancy`` is a list of lists of (start_col, end_col) tuples,
    one sublist per lane.  A new lane is appended when no existing lane fits.
    Returns the assigned lane index.
    """
    for idx, occ_ranges in enumerate(lane_occupancy):
        conflict = any(
            not (end_col < occ_start or start_col > occ_end) for occ_start, occ_end in occ_ranges
        )
        if not conflict:
            lane_occupancy[idx].append((start_col, end_col))
            return idx
    lane_occupancy.append([(start_col, end_col)])
    return len(lane_occupancy) - 1


# Month chip chrome around the title: container margins (3 + 3), title padding
# (8 + 8) and the 3px colour strip, plus the cell border.
_CHIP_HORIZONTAL_CHROME = 26
# Room a trailing glyph takes from the title (glyph plus gap).
_CHIP_GLYPH_ROOM = 21


def render_calendar(app):
    focused = QApplication.focusWidget()
    restore_month_focus = bool(focused and focused.property("monthKeyboardCell"))
    raw_mode = str(getattr(app, "view_mode_state", "") or "")

    # Normalization & Backward compatibility mapping
    mode_map = {
        "월간보기": "monthly",
        "주간보기": "weekly_1",
        "주간보기(1주)": "weekly_1",
        "주간보기(2주)": "weekly_2",
        "주간보기(3주)": "weekly_3",
    }

    normalized_mode = mode_map.get(raw_mode, raw_mode)
    if normalized_mode not in {"monthly", "weekly_1", "weekly_2", "weekly_3"}:
        normalized_mode = "monthly"

    if app.view_mode_state != normalized_mode:
        app.view_mode_state = normalized_mode

    active_range_cell = getattr(app, "_active_calendar_range_drag_cell", None)
    if active_range_cell is not None:
        try:
            active_range_cell._cancel_create_range_drag()
        except RuntimeError:
            app._active_calendar_range_drag_cell = None
            app._is_calendar_range_dragging = False
            ClickableCell._clear_create_range_preview_for_app(app)

    app.reset_frame(app.center_frame)
    new_layout = QVBoxLayout()
    # center_frame은 반드시 0 마진 — resizeEvent 체인 cascade 방지
    new_layout.setContentsMargins(0, 0, 0, 0)
    app.center_frame.setLayout(new_layout)

    tokens = _ui_tokens(getattr(app, "settings", None))
    shape = _shape_tokens(getattr(app, "settings", None))
    toolbar_styles = _calendar_toolbar_style_bundle(tokens=tokens, shape=shape)
    _icon_color = tokens.get("text_primary", "#f4f7fb")

    frame = _CalendarSurfaceFrame(app)
    frame.setObjectName("calendar_surface")
    frame.setStyleSheet(_calendar_surface_style(tokens=tokens, shape=shape))

    inner_v = QVBoxLayout()
    view_mode = app.view_mode_state
    search_query = (
        getattr(app, "search_edit", None).text() if getattr(app, "search_edit", None) else ""
    )
    is_week_mode = view_mode.startswith("weekly")
    is_month_mode = view_mode == "monthly"
    is_time_week = view_mode == "weekly_1" and getattr(app, "cal_week_layout", "time") != "date"

    # 캘린더전용 툴바 (내비게이션+ 날짜 표시 + 보기 모드)
    cal_toolbar = QHBoxLayout()
    cal_toolbar.setSpacing(8)
    cal_toolbar.setContentsMargins(4, 2, 4, 2)

    _tc = get_theme_color(app.settings)

    # 캘린더 색상 캐시 로딩 (calendar_id → color)
    global _calendar_meta_cache
    if _calendar_meta_cache is None:
        try:
            from calendar_app.infrastructure.db.calendar_repo import list_calendars as _lc

            _calendar_meta_cache = {c["id"]: c.get("color") for c in _lc(include_inactive=True)}
        except Exception:
            _calendar_meta_cache = {}

    # 툴바 버튼 기본 색상
    # 드롭다운 메뉴
    # 선택 상태 레이블

    today_btn_style = toolbar_styles["today_btn"]
    nav_btn_style = toolbar_styles["nav_btn"]
    menu_btn_style = toolbar_styles["menu_btn"]
    icon_btn_style = toolbar_styles["icon_btn"]
    dropdown_menu_style = toolbar_styles["dropdown_menu"]

    today_btn = QPushButton(t("calendar.today"))
    today_btn.setObjectName("calendar_today")
    today_btn.setStyleSheet(today_btn_style)
    today_btn.setMinimumWidth(64)
    today_btn.setAccessibleName(t("calendar.today"))
    today_btn.setToolTip(t("calendar.today_hint", "오늘 날짜로 이동"))
    today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    today_btn.clicked.connect(app.jump_to_today)
    today_btn.setEnabled(app.current_date != QDate.currentDate())

    prev_btn = QPushButton()
    prev_btn.setObjectName("calendar_previous")
    # The nav row is mirrored right-to-left, so "previous" sits on the right and its
    # chevron has to point right (and "next" left) to point away from the date.
    prev_icon, next_icon = (
        (ICON.NAV_NEXT, ICON.NAV_PREV)
        if prev_btn.isRightToLeft()
        else (ICON.NAV_PREV, ICON.NAV_NEXT)
    )
    prev_btn.setIcon(_ic(prev_icon, color=_icon_color))
    prev_btn.setIconSize(QSize(14, 14))
    prev_btn.setStyleSheet(nav_btn_style)
    prev_btn.setAccessibleName(t("calendar.previous_period", "이전 기간"))
    prev_btn.setToolTip(prev_btn.accessibleName())
    prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    prev_btn.clicked.connect(app.prev_day)

    next_btn = QPushButton()
    next_btn.setObjectName("calendar_next")
    next_btn.setIcon(_ic(next_icon, color=_icon_color))
    next_btn.setIconSize(QSize(14, 14))
    next_btn.setStyleSheet(nav_btn_style)
    next_btn.setAccessibleName(t("calendar.next_period", "다음 기간"))
    next_btn.setToolTip(next_btn.accessibleName())
    next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    next_btn.clicked.connect(app.next_day)

    date_text = _format_toolbar_date(app.current_date, is_month_mode)

    date_btn = QPushButton(date_text)
    date_btn.setObjectName("calendar_date_selector")
    date_btn.setAccessibleName(date_text)
    date_btn.setToolTip(date_text)
    date_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    date_label_style = toolbar_styles["date_label"]
    if is_month_mode:
        date_label_style += f"QPushButton {{ font-size: {_font_role('display')}; }}"
    date_btn.setStyleSheet(date_label_style)

    date_menu = QMenu(date_btn)
    date_menu.setStyleSheet(dropdown_menu_style)

    def _select_month(year, month):
        day = min(app.current_date.day(), QDate(year, month, 1).daysInMonth())
        app.current_date = QDate(year, month, day)
        app.schedule_panel_refresh(left=True, center=True)

    current_year = app.current_date.year()
    current_month = app.current_date.month()
    locale = QLocale()
    for year in range(current_year - 1, current_year + 2):
        year_menu = date_menu.addMenu(str(year))
        for month in range(1, 13):
            month_name = locale_month_name(month, locale=locale)
            action = year_menu.addAction(month_name)
            action.setCheckable(year == current_year)
            action.setChecked(year == current_year and month == current_month)
            action.triggered.connect(lambda _checked=False, y=year, m=month: _select_month(y, m))
    date_btn.setMenu(date_menu)

    nav_group = QWidget()
    nav_group.setObjectName("calendar_month_nav")
    nav_group.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    nav_group.setStyleSheet(toolbar_styles["nav_group"])
    nav_layout = QHBoxLayout(nav_group)
    nav_layout.setContentsMargins(0, 0, 0, 0)
    nav_layout.setSpacing(0)

    def _nav_divider():
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.NoFrame)
        divider.setFixedWidth(1)
        divider.setStyleSheet(toolbar_styles["nav_divider"])
        return divider

    nav_layout.addWidget(prev_btn)
    nav_layout.addWidget(_nav_divider())
    nav_layout.addWidget(date_btn)
    nav_layout.addWidget(_nav_divider())
    nav_layout.addWidget(next_btn)

    # Determine display label for the current view mode
    display_name_map = {
        "monthly": t("view_mode.monthly"),
        "weekly_1": t("view_mode.weekly_1"),
        "weekly_2": t("view_mode.weekly_2"),
        "weekly_3": t("view_mode.weekly_3"),
    }
    view_btn_label = display_name_map.get(view_mode, view_mode)

    view_btn = QPushButton(f"  {view_btn_label}")
    view_btn.setObjectName("calendar_view")
    view_btn.setIcon(_ic(ICON.VIEW_CALENDAR, color=_icon_color))
    view_btn.setStyleSheet(menu_btn_style)
    view_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    view_btn.setAccessibleName(view_btn_label)
    view_btn.setToolTip(view_btn_label)

    view_menu = QMenu(view_btn)
    view_menu.setStyleSheet(dropdown_menu_style)
    mode_list = [
        ("weekly_1", t("view_mode.weekly_1")),
        ("weekly_2", t("view_mode.weekly_2")),
        ("weekly_3", t("view_mode.weekly_3")),
        ("monthly", t("view_mode.monthly")),
    ]
    for internal_mode, display_name in mode_list:
        act = QAction(display_name, view_menu, checkable=True)
        act.setChecked(internal_mode == view_mode)

        def _make_view_handler(mode, a):
            def _handler(checked):
                if checked:
                    for other in view_menu.actions():
                        if other is not a:
                            other.setChecked(False)
                    app.change_view_mode(mode)

            return _handler

        act.toggled.connect(_make_view_handler(internal_mode, act))
        view_menu.addAction(act)
    view_btn.setMenu(view_menu)

    opt_btn = QPushButton(_se(t("calendar.options")))
    opt_btn.setObjectName("calendar_options")
    opt_btn.setIcon(_ic(ICON.SETTINGS, color=_icon_color))
    opt_btn.setStyleSheet(menu_btn_style)
    opt_btn.setCursor(Qt.CursorShape.PointingHandCursor)

    opt_menu = QMenu(_se(t("calendar.options")), opt_btn)
    opt_menu.setStyleSheet(dropdown_menu_style)
    opt_menu.setToolTipsVisible(True)

    wknd_action = QAction(t("calendar.opt_weekend"), opt_menu, checkable=True)
    wknd_action.setChecked(app.cal_show_weekends)
    wknd_action.toggled.connect(app.toggle_weekends)

    show_month_action = QAction(t("calendar.opt_month"), opt_menu, checkable=True)
    show_month_action.setChecked(getattr(app, "cal_show_month", False))
    show_month_action.toggled.connect(app.toggle_show_month)

    weekday_mode = weekday_display_mode_for(app)
    show_weekday_header, show_weekday_beside_date = weekday_display_flags(weekday_mode)
    show_weekday_action = QAction(_weekday_display_action_text(weekday_mode), opt_menu)
    show_weekday_action.setObjectName("calendar_weekday_display")
    show_weekday_action.setData(weekday_mode)
    show_weekday_action.setToolTip(
        t(
            "calendar.weekday_display.cycle_hint",
            "클릭할 때마다 상단만 → 날짜 옆만 → 둘 다 → 숨김 순서로 변경됩니다.",
        )
    )

    def cycle_weekday_display():
        mode = next_weekday_display_mode(weekday_display_mode_for(app))
        show_weekday_action.setText(_weekday_display_action_text(mode))
        show_weekday_action.setData(mode)
        app.cycle_weekday_display_mode()

    show_weekday_action.triggered.connect(cycle_weekday_display)

    # 한 주 시작 요일 (월요일 시작 / 일요일 시작) 토글
    start_monday_action = QAction(
        t("calendar.opt_week_start_monday", "월요일부터 시작"), opt_menu, checkable=True
    )
    start_monday_action.setChecked(bool(getattr(app, "cal_start_monday", True)))
    start_monday_action.setToolTip(
        t(
            "calendar.opt_week_start_tooltip",
            "체크 시 월요일부터, 해제 시 일요일부터 한 주를 시작합니다.",
        )
    )
    start_monday_action.toggled.connect(app.toggle_start_day)

    opt_menu.addAction(wknd_action)
    opt_menu.addAction(start_monday_action)
    opt_menu.addSeparator()
    opt_menu.addAction(show_month_action)
    opt_menu.addAction(show_weekday_action)
    opt_menu.addSeparator()

    from calendar_app.infrastructure.runtime.keyboard_shortcuts import get_key

    print_action = QAction(
        f"{t('print.menu', '인쇄...')}\t{get_key('calendar_print', 'Ctrl+P')}", opt_menu
    )
    print_action.setIcon(_ic(ICON.VIEW_CALENDAR, color=_icon_color))
    print_action.triggered.connect(app.open_calendar_print_dialog)
    opt_menu.addAction(print_action)

    # 캘린더 보기/숨기기 토글
    def _rebuild_calendar_visibility_actions():
        for act in list(opt_menu.actions()):
            if getattr(act, "_cal_vis_action", False):
                opt_menu.removeAction(act)
                act.deleteLater()
        try:
            from calendar_app.infrastructure.db.calendar_repo import (
                is_calendar_row_read_only,
                list_calendars,
                set_calendar_visible,
            )

            calendars = list_calendars(include_inactive=True)
        except Exception:
            calendars = []

        sep_cal = opt_menu.addSeparator()
        sep_cal._cal_vis_action = True

        def _make_toggle(cal_id):
            def _fn(checked):
                try:
                    set_calendar_visible(cal_id, checked)
                    from calendar_app.presentation.calendar.calendar_controls import (
                        refresh_calendar_preferences,
                    )

                    refresh_calendar_preferences(app)
                except Exception:
                    pass

            return _fn

        _TYPE_ICON = {
            "gcal": ICON.GCAL,
            "ics": ICON.LINK,
            "local": ICON.ALL_SCHEDULES,
            "shared": ICON.ALL_SCHEDULES,
        }
        _READ_ONLY_ICON = ICON.LOCK
        for cal in calendars:
            is_read_only = is_calendar_row_read_only(cal)
            type_icon = (
                _READ_ONLY_ICON
                if is_read_only
                else _TYPE_ICON.get(cal.get("type", "local"), ICON.ALL_SCHEDULES)
            )

            # Create a professional icon using the type icon and the calendar's color
            cal_color = cal.get("color")
            # If read-only, we could potentially stack icons, but for now we prioritize visibility
            final_icon = _ic(type_icon, color=cal_color)

            act = QAction(calendar_display_name(cal["id"], cal["name"]), opt_menu, checkable=True)
            act.setIcon(final_icon)
            act.setChecked(bool(cal.get("is_visible", 1)))
            if is_read_only:
                act.setToolTip(t("dialog.task.calendar_read_only", "Read-only calendar"))

            act._cal_vis_action = True
            act.toggled.connect(_make_toggle(cal["id"]))
            opt_menu.addAction(act)

        sep2 = opt_menu.addSeparator()
        sep2._cal_vis_action = True
        manage_act = QAction(t("menu.calendar_manage", "캘린더 관리..."), opt_menu)
        manage_act.setIcon(_ic(ICON.CHECKLIST))
        manage_act._cal_vis_action = True

        def _open_manage():
            app.open_calendar_management()

        manage_act.triggered.connect(_open_manage)
        opt_menu.addAction(manage_act)

    _rebuild_calendar_visibility_actions()
    opt_menu.aboutToShow.connect(_rebuild_calendar_visibility_actions)
    opt_btn.setMenu(opt_menu)

    add_btn = QPushButton()
    add_btn.setObjectName("calendar_add")
    add_btn.setIcon(_ic(ICON.ADD, color=_icon_color))
    add_btn.setIconSize(QSize(15, 15))
    add_btn.setToolTip(t("calendar.add_hint"))
    add_btn.setAccessibleName(add_btn.toolTip())
    add_btn.setStyleSheet(icon_btn_style)
    add_btn.setFixedWidth(32)
    add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    add_btn.clicked.connect(app.open_task_dialog)

    sync_btn = QPushButton()
    sync_btn.setObjectName("calendar_sync")
    sync_btn.setIcon(_ic(ICON.SYNC, color=_icon_color))
    sync_btn.setIconSize(QSize(15, 15))
    sync_btn.setToolTip(t("sync_unified.sync_all", "연결된 모든 캘린더 동기화"))
    sync_btn.setAccessibleName(sync_btn.toolTip())
    sync_btn.setStyleSheet(icon_btn_style)
    sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    sync_btn.clicked.connect(app.sync_calendars)

    # 선택 상태 표시 라벨 (캘린더 툴바 우측 배치)
    from PyQt6.QtGui import QFont as _QFont
    from PyQt6.QtWidgets import QLabel as _QLabel

    app.selection_status_lbl = _QLabel(t("calendar.selection_hint"))
    app.selection_status_lbl.setAlignment(
        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
    )
    _lbl_font = _QFont(QApplication.instance().font())
    _lbl_font.setPointSizeF(
        get_typography_scale(base_pt=QApplication.instance().font().pointSizeF()).caption_pt
    )
    app.selection_status_lbl.setFont(_lbl_font)
    app.selection_status_lbl.setStyleSheet(toolbar_styles["selection_label"])
    app.selection_status_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    cal_toolbar.addWidget(nav_group)
    if is_month_mode:
        cal_toolbar.addStretch(1)
    cal_toolbar.addWidget(today_btn)
    cal_toolbar.addWidget(add_btn)
    cal_toolbar.addWidget(view_btn)
    if not is_month_mode:
        cal_toolbar.addStretch(1)

    more_btn = QPushButton("⋯")
    more_btn.setObjectName("calendar_toolbar_more")
    more_btn.setAccessibleName(t("calendar.toolbar_more", "캘린더 작업 더 보기"))
    more_btn.setToolTip(more_btn.accessibleName())
    more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    compact_icon_style = icon_btn_style + "QPushButton::menu-indicator { image: none; width: 0; }"
    more_btn.setStyleSheet(
        compact_icon_style + f"QPushButton {{ font-size: {_font_role('section')}; }}"
    )
    more_btn.setFixedWidth(32)
    more_menu = QMenu(more_btn)
    more_menu.setStyleSheet(dropdown_menu_style)
    more_btn.setMenu(more_menu)

    optional_controls = [sync_btn, opt_btn]
    sync_action = more_menu.addAction(sync_btn.icon(), sync_btn.accessibleName())
    sync_action.triggered.connect(sync_btn.click)
    more_menu.addMenu(opt_menu)
    if is_time_week:
        cal_toolbar.addWidget(app.selection_status_lbl)
        app.selection_status_lbl.setProperty("toolbarSuppressed", True)
        app.selection_status_lbl.hide()
        for object_name, label, hint, minute in (
            (
                "week_jump_now",
                t("week_planner.current_time", "현재 시간"),
                t(
                    "week_planner.current_time_hint",
                    "날짜를 유지하고 현재 시간대가 보이도록 이동합니다.",
                ),
                None,
            ),
            (
                "week_jump_work_start",
                "09:00",
                t("week_planner.work_start_hint", "오전 9시로 이동합니다."),
                540,
            ),
        ):
            button = QPushButton(label)
            button.setObjectName(object_name)
            button.setStyleSheet(menu_btn_style)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.clicked.connect(
                lambda _checked=False, target=minute: _jump_week_planner_time(app, target)
            )
            optional_controls.append(button)
            more_menu.addAction(hint).triggered.connect(button.click)
    else:
        selection_label = app.selection_status_lbl
        optional_controls.insert(0, selection_label)
        hint_action = more_menu.addAction(selection_label.text())
        hint_action.setEnabled(False)
        more_menu.aboutToShow.connect(lambda: hint_action.setText(selection_label.text()))
    if view_mode == "weekly_1":
        from calendar_app.presentation.calendar.week_planner_controller import set_week_layout

        time_view_btn = QPushButton(t("week_planner.time_view", "시간표"))
        time_view_btn.setObjectName("week_layout_toggle")
        time_view_btn.setCheckable(True)
        time_view_btn.setChecked(getattr(app, "cal_week_layout", "time") != "date")
        time_view_btn.setStyleSheet(menu_btn_style)
        time_view_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        time_view_btn.setToolTip(
            t("week_planner.toggle_hint", "시간표와 날짜별 목록을 전환합니다.")
        )
        time_view_btn.setAccessibleName(time_view_btn.toolTip())
        time_view_btn.toggled.connect(
            lambda checked: set_week_layout(app, "time" if checked else "date")
        )
        optional_controls.append(time_view_btn)
        time_view_action = more_menu.addAction(time_view_btn.text())
        time_view_action.setCheckable(True)
        time_view_action.setChecked(time_view_btn.isChecked())
        time_view_btn.toggled.connect(time_view_action.setChecked)
        time_view_action.triggered.connect(time_view_btn.click)
    for control in optional_controls:
        cal_toolbar.addWidget(control)
    from calendar_app.presentation.calendar.selection_bar import (
        build_selection_bar,
        sync_selection_bar,
        sync_selection_label_visibility,
    )

    # Outside optional_controls: the count and its actions stay reachable in
    # the compact toolbar too.
    cal_toolbar.addWidget(build_selection_bar(app, toolbar_styles, icon_color=_icon_color))
    sync_selection_bar(app)
    cal_toolbar.addWidget(more_btn)
    more_btn.hide()
    from calendar_app.presentation.main_window.dock_sections.floating_dock_behavior import (
        DockAttachButton,
    )

    # Shown only while the calendar floats: the visible way back into the window.
    attach_btn = DockAttachButton(icon=_ic(ICON.DOCK_ATTACH, color=_icon_color), size=32)
    attach_btn.setStyleSheet(icon_btn_style)
    cal_toolbar.addWidget(attach_btn)
    attach_btn.bind(getattr(app, "center_dock", None))

    cal_toolbar_content = QWidget()
    cal_toolbar_vbox = QVBoxLayout(cal_toolbar_content)
    cal_toolbar_vbox.setContentsMargins(6, 8 if is_month_mode else 4, 6, 6)
    cal_toolbar_vbox.setSpacing(0)
    cal_toolbar_vbox.addLayout(cal_toolbar)
    compact = False
    full_width = 0

    def _fit_toolbar(width):
        nonlocal compact, full_width
        if not compact:
            full_width = cal_toolbar_vbox.sizeHint().width()
        use_compact = width < full_width
        if use_compact == compact:
            return
        compact = use_compact
        for control in optional_controls:
            if control is app.selection_status_lbl:
                control.setProperty("toolbarCompact", compact)
                continue
            control.setVisible(not compact)
        sync_selection_label_visibility(app)
        more_btn.setVisible(compact)
        cal_toolbar.setSpacing(4 if compact else 8)
        today_btn.setMinimumWidth(0 if compact else 64)
        today_btn.setStyleSheet(
            today_btn_style + "QPushButton { min-width: 0; padding: 4px 7px; }"
            if compact
            else today_btn_style
        )
        compact_nav = "QPushButton { min-width: 18px; max-width: 18px; padding: 3px 4px; }"
        for button in (prev_btn, next_btn):
            button.setStyleSheet(nav_btn_style + compact_nav if compact else nav_btn_style)
        date_btn.setProperty("calendar_compact", compact)
        date_btn.setText(_format_toolbar_date(app.current_date, is_month_mode, compact=compact))
        date_style = date_label_style
        date_btn.setStyleSheet(
            date_style
            + f"QPushButton {{ min-width: 0; padding: 2px 6px; font-size: {_font_role()}; }}"
            if compact
            else date_style
        )
        view_btn.setText("" if compact else f"  {view_btn_label}")
        view_btn.setStyleSheet(compact_icon_style if compact else menu_btn_style)
        view_btn.setMaximumWidth(32 if compact else 16777215)

    toolbar_scroll = _CalToolbarScroll(cal_toolbar_content, _fit_toolbar)

    cal_toolbar_widget = _CalToolbarWidget()
    host_layout = QVBoxLayout(cal_toolbar_widget)
    host_layout.setContentsMargins(0, 0, 0, 0)
    host_layout.setSpacing(0)
    host_layout.addWidget(toolbar_scroll)
    cal_toolbar_widget.set_content_widget(toolbar_scroll)
    cal_toolbar_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
    cal_toolbar_widget.setMinimumWidth(100)
    # Explicitly delete the previous title bar widget before replacing it.
    # If the old widget is still alive when setTitleBarWidget is called, Qt may
    # render both simultaneously, producing a duplicate toolbar row.
    # Skip when the dock is float-wrapped — FloatingDockBehavior manages the
    # wrapper layout and replacing titleBarWidget on a wrapped floating dock
    # corrupts the layout and produces duplicate rows.
    from calendar_app.presentation.main_window.dock_sections.floating_dock_behavior import (
        is_dock_float_wrapped,
    )

    app.calendar_toolbar_widget = cal_toolbar_widget
    if not is_dock_float_wrapped(app.center_dock):
        old_tb = app.center_dock.titleBarWidget()
        if old_tb is not None and old_tb is not cal_toolbar_widget:
            app.center_dock.setTitleBarWidget(None)
            old_tb.deleteLater()
        app.center_dock.setTitleBarWidget(cal_toolbar_widget)
    cal_toolbar_widget.bind_dock(app.center_dock)
    if hasattr(app, "_calendar_toolbar_visible_setting"):
        cal_toolbar_widget.set_toolbar_expanded(app._calendar_toolbar_visible_setting())

    # 초기 상태 반영
    if hasattr(app, "update_task_selection_status"):
        app.update_task_selection_status()

    days_layout = QVBoxLayout()
    days_layout.setSpacing(0 if is_month_mode else 6)
    toolbar_visible = True
    if hasattr(app, "_calendar_toolbar_visible_setting"):
        toolbar_visible = app._calendar_toolbar_visible_setting()
    days_layout.setContentsMargins(6, 4 if toolbar_visible else 0, 6, 6)

    is_grid_view = is_week_mode or is_month_mode
    cols = 7 if app.cal_show_weekends else 5

    dates_to_render = []
    if is_month_mode:
        dates_to_render = _build_month_dates(
            app.current_date,
            show_weekends=bool(getattr(app, "cal_show_weekends", True)),
            start_monday=bool(getattr(app, "cal_start_monday", True)),
        )

    elif is_week_mode:
        days_offset = (
            app.current_date.dayOfWeek() - 1
            if getattr(app, "cal_start_monday", True)
            else app.current_date.dayOfWeek() % 7
        )
        monday = app.current_date.addDays(-days_offset)

        span = 7
        if "weekly_1" in view_mode:
            span = 7
        elif "weekly_2" in view_mode:
            span = 14
        elif "weekly_3" in view_mode:
            monday = monday.addDays(-7)
            span = 21

        for i in range(span):
            idx_date = monday.addDays(i)
            if not app.cal_show_weekends and idx_date.dayOfWeek() >= 6:
                continue
            dates_to_render.append(idx_date)
    else:
        dates_to_render.append(app.current_date)

    app._calendar_cells_by_date = {}
    app._drag_range_preview_cells = []
    app._create_range_preview_cells = []

    if not is_grid_view:
        # 일간 모드 등 기타 너비 처리
        pass
    else:
        weeks = []
        current_week = []
        for d in dates_to_render:
            current_week.append(d)
            if len(current_week) == cols:
                weeks.append(current_week)
                current_week = []
        if current_week:
            weeks.append(current_week)

        if not dates_to_render:
            inner_v.addLayout(days_layout, 1)
            frame.setLayout(inner_v)
            app._multiday_bridge_overlay = None
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setStyleSheet(_calendar_scroll_style())
            scroll.setWidget(frame)
            new_layout.addWidget(scroll)
            return

        range_start = dates_to_render[0].toString("yyyy-MM-dd")
        range_end = dates_to_render[-1].toString("yyyy-MM-dd")
        gcal_enabled = True
        try:
            if hasattr(app, "settings"):
                raw_enabled = app.settings.value("gcal_enabled", None)
                gcal_enabled = is_gcal_enabled(app.settings)
                logger.debug(
                    "render range=%s~%s gcal=%s (raw=%s)",
                    range_start,
                    range_end,
                    gcal_enabled,
                    raw_enabled,
                )
        except Exception:
            gcal_enabled = True

        all_tasks = search_repo.get_schedule_tasks_overlapping_range_with_progress(
            range_start,
            range_end,
            hide_gcal_items=not gcal_enabled,
        )
        from calendar_app.infrastructure.db.calendar_repo import list_calendars
        from calendar_app.infrastructure.db.db_repository_unified import (
            _resolved_primary_gcal_id_for_query,
        )

        calendar_rows = list_calendars(include_inactive=True)
        primary_gcal_id = _resolved_primary_gcal_id_for_query()
        all_tasks = _prepare_calendar_display_rows(all_tasks, calendar_rows, primary_gcal_id)
        logger.debug("fetched %d tasks from repo", len(all_tasks))
        for task in all_tasks:
            if str(task.get("calendar_id") or "").startswith("ics::"):
                task["is_subscription"] = True
                task["read_only"] = True

        subscription_tasks = (
            _get_subscription_events(app, range_start, range_end) if gcal_enabled else []
        )
        subscription_tasks = _prepare_calendar_display_rows(
            subscription_tasks, calendar_rows, primary_gcal_id
        )

        # Deduplicate: synced Google events are in all_tasks, direct fetch in subscription_tasks.
        # Prefer synced items (all_tasks) as they might have local edits/priorities.
        seen_gcal_ids = set()
        seen_content_keys = set()  # (name, start_date)

        for tk in all_tasks:
            # 1. Track IDs
            gid = tk.get("gcal_event_id") or tk.get("_gcal_event_id")
            if gid:
                seen_gcal_ids.add(str(gid).strip())

            # 2. Track Content (Name + StartDate) as fallback
            name = (tk.get("name") or "").strip()
            s_date, _ = _task_date_range(tk)
            if name and s_date:
                seen_content_keys.add((name, s_date.toString("yyyy-MM-dd")))

        unique_subs = []
        for sk in subscription_tasks:
            # 1. ID check
            sgid = sk.get("gcal_event_id") or sk.get("_gcal_event_id")
            if sgid and str(sgid).strip() in seen_gcal_ids:
                continue

            # 2. Content check (Fallback for holidays or inconsistent IDs)
            s_name = (sk.get("name") or "").strip()
            ss_date, _ = _task_date_range(sk)
            if s_name and ss_date:
                ckey = (s_name, ss_date.toString("yyyy-MM-dd"))
                if ckey in seen_content_keys:
                    continue

            unique_subs.append(sk)

        # Publish the same deduplicated source set used by the visible calendar.
        # Publishing before subscription merging made Google/ICS-only rows disappear
        # from widget mode even though they were visible in the main calendar.
        app._latest_calendar_range_data = {
            "range_start": range_start,
            "range_end": range_end,
            "rows": _widget_calendar_cache_rows(all_tasks, unique_subs),
        }

        filtered_all = [
            task for task in [*all_tasks, *unique_subs] if _task_matches_search(task, search_query)
        ]
        logger.debug("filtered_all count: %d (deduplicated)", len(filtered_all))

        # When weekends are hidden, surface how many events are currently hidden
        # so users can quickly understand why Saturday/Sunday events are missing.
        hidden_weekend_events = 0
        if not app.cal_show_weekends:
            visible_range_start = QDate.fromString(range_start, "yyyy-MM-dd")
            visible_range_end = QDate.fromString(range_end, "yyyy-MM-dd")
            if visible_range_start.isValid() and visible_range_end.isValid():
                seen_hidden = set()
                for task in filtered_all:
                    start_qdate, end_qdate = _task_date_range(task)
                    if not start_qdate:
                        continue
                    if end_qdate < visible_range_start or start_qdate > visible_range_end:
                        continue
                    day = start_qdate if start_qdate > visible_range_start else visible_range_start
                    last_day = end_qdate if end_qdate < visible_range_end else visible_range_end
                    while day <= last_day:
                        if day.dayOfWeek() >= 6:
                            seen_hidden.add(str(task.get("id")))
                            break
                        day = day.addDays(1)
                hidden_weekend_events = len(seen_hidden)

        if hidden_weekend_events > 0:
            base_weekend_label = t("calendar.opt_weekend", "Show Weekends")
            wknd_action.setText(
                t(
                    "calendar.opt_weekend_hidden",
                    "{label} ({count} hidden)",
                    label=base_weekend_label,
                    count=hidden_weekend_events,
                )
            )
            opt_btn.setText(
                _se(
                    t(
                        "calendar.options_with_hidden",
                        "{label} ({count})",
                        label=_se(t("calendar.options", "Options")),
                        count=hidden_weekend_events,
                    )
                )
            )
            opt_btn.setToolTip(
                t(
                    "calendar.opt_weekend_hidden_hint",
                    "{count} weekend event(s) are hidden. Enable 'Show Weekends' in Options.",
                    count=hidden_weekend_events,
                )
            )
        else:
            wknd_action.setText(t("calendar.opt_weekend"))
            opt_btn.setText(_se(t("calendar.options")))
            opt_btn.setToolTip("")

        if view_mode == "weekly_1" and getattr(app, "cal_week_layout", "time") != "date":
            app.selection_status_lbl.setProperty("toolbarSuppressed", True)
            app.selection_status_lbl.hide()
            from calendar_app.presentation.calendar.week_planner_controller import (
                create_week_schedule,
                edit_week_schedule,
                prepare_week_tasks,
                reschedule_week_schedule,
                set_week_interaction,
            )
            from calendar_app.presentation.calendar.week_time_grid import WeekTimeGrid

            time_grid = WeekTimeGrid(frame)
            time_grid.set_week(
                dates_to_render[0],
                prepare_week_tasks(filtered_all, calendar_rows, primary_gcal_id),
                dates=dates_to_render,
                tokens={**tokens, "calendar_bg": "transparent"},
                weekday_display_mode=weekday_mode,
            )
            time_grid.set_selected_date(app.current_date)
            time_grid.set_multi_selection(getattr(app, "selected_task_ids", ()))
            # Resolved when the signal fires, so hosts without selection
            # handlers (previews, tests) can still render the grid.
            time_grid.selection_toggled.connect(
                lambda task_id: getattr(app, "handle_task_clicked", lambda *_a: None)(
                    task_id, Qt.KeyboardModifier.ControlModifier
                )
            )
            time_grid.selection_clear_requested.connect(
                lambda: getattr(app, "clear_task_selection", lambda: None)()
            )
            time_grid.create_requested.connect(
                lambda date, start, duration: create_week_schedule(app, date, start, duration),
                type=Qt.ConnectionType.QueuedConnection,
            )
            time_grid.reschedule_requested.connect(
                lambda task, date, start, duration: reschedule_week_schedule(
                    app, task, date, start, duration
                )
            )
            time_grid.edit_requested.connect(
                lambda task: edit_week_schedule(app, task),
                type=Qt.ConnectionType.QueuedConnection,
            )
            time_grid.day_selected.connect(lambda date: _select_week_planner_day(app, date))
            time_grid.interaction_changed.connect(lambda active: set_week_interaction(app, active))
            top_minute = app.settings.value("cal_week_scroll_minutes", 480, type=int)
            time_grid.scroll_to_time(top_minute)
            time_grid.scroll_position_changed.connect(
                lambda minute: app.settings.setValue("cal_week_scroll_minutes", minute)
            )
            days_layout.addWidget(time_grid, 1)
            inner_v.setContentsMargins(0, 0, 0, 0)
            inner_v.addLayout(days_layout, 1)
            frame.setLayout(inner_v)
            app._multiday_bridge_overlay = None
            new_layout.addWidget(frame)
            return

        weekday_height = 0
        if show_weekday_header:
            weekday_header = _build_month_weekday_header(dates_to_render[:cols], tokens)
            # Space above the header used to stack up outside it (surface 9px + days
            # 4px), pushing the names toward the grid. The header's own padding now
            # holds all of it, evenly above and below.
            day_margins = days_layout.contentsMargins()
            days_layout.setContentsMargins(
                day_margins.left(), 0, day_margins.right(), day_margins.bottom()
            )
            inner_v.setContentsMargins(
                _SURFACE_CONTENT_MARGIN, 0, _SURFACE_CONTENT_MARGIN, _SURFACE_CONTENT_MARGIN
            )
            days_layout.addWidget(weekday_header)
            weekday_height = weekday_header.sizeHint().height()

        week_count = max(1, len(weeks))
        center_height = max(
            0,
            getattr(app, "center_frame", QWidget()).height() if hasattr(app, "center_frame") else 0,
        )
        days_spacing = days_layout.spacing()
        day_margins = days_layout.contentsMargins()
        date_font = QFont(QApplication.instance().font())
        date_font.setPointSizeF(
            get_typography_scale(base_pt=QApplication.instance().font().pointSizeF()).section_pt
        )
        chrome_height = max(34 if is_month_mode else 28, QFontMetrics(date_font).height() + 10)
        if center_height > 0:
            available_days_height = max(
                120,
                center_height
                - weekday_height
                - day_margins.top()
                - day_margins.bottom()
                - (days_spacing * max(0, week_count - 1)),
            )
            week_height_hint = max(80, available_days_height // week_count)
        else:
            week_height_hint = 140 if is_month_mode else 220
        event_slot_height = max(26, QFontMetrics(date_font).height() + 6) if is_month_mode else 24
        if is_month_mode:
            # Preserve user dock arrangements; expose every column through scrolling
            # when the selected font no longer fits in the available calendar width.
            frame.setMinimumWidth(cols * max(84, round(QFontMetrics(date_font).height() * 3.2)))
        total_event_slots = max(
            1, (max(0, week_height_hint - chrome_height - 8)) // event_slot_height
        )
        # Text room inside one month chip: the cell minus the chip container,
        # the title padding and the colour strip. 0 while the frame has no size.
        chip_text_width = 0
        if is_month_mode and cols:
            center_width = (
                getattr(app, "center_frame", QWidget()).width()
                if hasattr(app, "center_frame")
                else 0
            )
            if center_width > 0:
                usable = center_width - day_margins.left() - day_margins.right()
                chip_text_width = max(0, usable // cols - _CHIP_HORIZONTAL_CHROME)

        for _week_idx, week_dates in enumerate(weeks):
            week_start_qdate = week_dates[0]
            week_end_qdate = week_dates[-1]

            # 주 단위 컨테이너 (그리드 레이아웃)
            week_widget = QWidget()
            week_widget.setObjectName("week_grid_container")
            week_widget.setMinimumHeight(
                chrome_height + event_slot_height + 8 if is_month_mode else 0
            )
            week_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
            week_grid = QGridLayout(week_widget)
            week_grid.setSpacing(0)
            week_grid.setContentsMargins(0, 0, 0, 0)

            # 오늘 날짜 — 루프 밖에서 한 번만 계산 (is_today 판정은 항상 실제 오늘 기준)
            today_qdate = QDate.currentDate()
            show_month = getattr(app, "cal_show_month", False)

            for col_idx, target_date in enumerate(week_dates):
                day_str = target_date.toString("M/d") if show_month else target_date.toString("d")
                if show_weekday_beside_date:
                    day_name = QLocale().dayName(
                        target_date.dayOfWeek(), QLocale.FormatType.ShortFormat
                    )
                    day_str = f"{day_str} ({day_name})"

                is_today = target_date == today_qdate

                cell_frame = ClickableCell(target_date)
                _connect_calendar_cell_signals(app, cell_frame)
                cell_frame.setAccessibleName(
                    t(
                        "calendar.date_cell_accessible",
                        "{date} 날짜 셀",
                        date=target_date.toString("yyyy-MM-dd"),
                    )
                )
                cell_frame.setAccessibleDescription(
                    t(
                        "calendar.range_create_hint",
                        "빈 영역을 드래그하면 여러 날의 종일 일정을 만들 수 있습니다.",
                    )
                )

                cell_frame.setProperty("is_today", is_today)
                cell_frame.setProperty(
                    "is_other_month",
                    is_month_mode and target_date.month() != app.current_date.month(),
                )
                cell_frame.setProperty(
                    "selected_date", getattr(app, "_last_clicked_date", None) == target_date
                )
                cell_frame.setProperty("day_of_week", target_date.dayOfWeek())
                cell_frame.setProperty("drag_range_preview", False)
                cell_frame.setProperty("drag_range_start", False)
                cell_frame.setProperty("drag_range_end", False)
                cell_frame.setProperty("create_range_preview", False)
                cell_frame.setProperty("create_range_start", False)
                cell_frame.setProperty("create_range_end", False)
                app._calendar_cells_by_date[target_date.toString("yyyy-MM-dd")] = cell_frame

                # 내부 수직 레이아웃 (배경용)
                bg_v = QVBoxLayout(cell_frame)
                bg_v.setContentsMargins(0, 0, 0, 0)
                bg_v.setSpacing(0)
                bg_v.setAlignment(Qt.AlignmentFlag.AlignTop)

                # 날짜 라벨 (첫 줄 고정)
                day_lbl = QLabel(day_str)
                day_lbl.setObjectName("dayNumLabel")
                day_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                day_lbl.setFixedHeight(chrome_height)
                bg_v.addWidget(day_lbl, 0, Qt.AlignmentFlag.AlignLeft)

                # 배경 셀을 크게 배치 (Row Span 최대)
                # 실제 일정이 추가될 때마다 Grid의 Row가 늘어나지만
                # 배경 셀은 항상 Row 0부터 끝까지 확장되도록 큰 Row Span을 준다.
                week_grid.addWidget(cell_frame, 0, col_idx, 999, 1)
                cell_frame.lower()
                week_grid.setColumnStretch(col_idx, 1)

            # 2. 이 주차(Week)에 속한 일정을 필터링 및 할당
            week_multi_tasks = []
            week_single_tasks = {}  # col_idx -> list
            for c in range(cols):
                week_single_tasks[c] = []

            for task in filtered_all:
                s_date, e_date = _task_date_range(task)
                if not s_date:
                    continue

                # 해당 주차와 겹치는지 확인
                if e_date < week_start_qdate or s_date > week_end_qdate:
                    continue

                if _is_multi_day_task(task):
                    week_multi_tasks.append(task)
                else:
                    # 단일 일정은 어느 열(Col)인지 찾는다
                    try:
                        col_idx = week_dates.index(s_date)
                        week_single_tasks[col_idx].append(task)
                    except ValueError:
                        pass  # 주말 숨김 등으로 목록에 없을 수 있음

            # 3. 다중 일정 배치 계산 (Lane 할당)
            # 연속 막대가 겹치지 않도록 Lane(줄)을 할당한다.
            lanes = []  # list of lists, each sublist contains (start_col, end_col)
            multiday_placements = []  # list of dicts

            # 일정을 시작일 순, 그다음 긴 기간 순으로 정렬하여 배치
            sorted_multi = sorted(
                week_multi_tasks,
                key=lambda t: (
                    max(week_start_qdate, _task_date_range(t)[0]),
                    -(
                        min(week_end_qdate, _task_date_range(t)[1]).toJulianDay()
                        - max(week_start_qdate, _task_date_range(t)[0]).toJulianDay()
                    ),
                ),
            )

            for task in sorted_multi:
                s_date, e_date = _task_date_range(task)

                # 현재 표시 중인 주의 열(Col) 인덱스로 변환
                display_s_date = max(s_date, week_start_qdate)
                display_e_date = min(e_date, week_end_qdate)

                try:
                    start_col = week_dates.index(display_s_date)
                except ValueError:
                    # 평일만 표시하는 모드에서 시작일이 주말이라 보이지 않으면 가장 가까운 표시 요일을 찾는다
                    found = False
                    for c_idx, wd in enumerate(week_dates):
                        if wd >= display_s_date:
                            start_col = c_idx
                            found = True
                            break
                    if not found:
                        continue

                try:
                    end_col = week_dates.index(display_e_date)
                except ValueError:
                    found = False
                    for c_idx in reversed(range(len(week_dates))):
                        if week_dates[c_idx] <= display_e_date:
                            end_col = c_idx
                            found = True
                            break
                    if not found:
                        continue

                if start_col > end_col:
                    continue

                # 빈 Lane 찾기
                lane_idx = _assign_lane(start_col, end_col, lanes)

                multiday_placements.append(
                    {
                        "task": task,
                        "lane": lane_idx,
                        "start_col": start_col,
                        "end_col": end_col,
                        "is_start": s_date == display_s_date,
                        "is_end": e_date == display_e_date,
                    }
                )

            # 최대 Lane 수 제한 처리 + 현재 셀 높이에 맞는 표시 가능 수 반영
            static_multiday_limit = 5 if is_month_mode else 15
            hidden_multiday_exists = len(lanes) > min(static_multiday_limit, total_event_slots)
            lane_budget = (
                max(0, total_event_slots - 1) if hidden_multiday_exists else total_event_slots
            )
            max_multiday_lanes = min(static_multiday_limit, lane_budget)
            visible_multiday = [p for p in multiday_placements if p["lane"] < max_multiday_lanes]
            hidden_multiday = [p for p in multiday_placements if p["lane"] >= max_multiday_lanes]

            hidden_counts_by_col = {c: 0 for c in range(cols)}
            for hm in hidden_multiday:
                for c in range(hm["start_col"], hm["end_col"] + 1):
                    hidden_counts_by_col[c] += 1

            # Reserve row 0 for day-number breathing room and start events from row 1.
            week_grid.setRowMinimumHeight(0, chrome_height)
            event_base_row = 1

            def _task_glyph(task_row):
                return event_qicon(task_row, tokens)

            def _build_task_button(task_row, label_text, is_multiday, is_origin):
                tid = task_row["id"]
                _tprio = task_row["priority"]
                tcol = task_row.get("bg_color")

                # task 자체 색상 없으면 캘린더 색상을 fallback으로 사용
                if not tcol:
                    cal_id = task_row.get("calendar_id")
                    if not cal_id:
                        src = task_row.get("gcal_source_calendar_id")
                        if src:
                            cal_id = f"gcal::{src}"
                    if cal_id and _calendar_meta_cache:
                        tcol = _calendar_meta_cache.get(cal_id)

                btn = DraggableTaskButton(tid, label_text)
                btn.set_completed(is_completed_row(task_row))
                is_subscription = bool(task_row.get("is_subscription"))

                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

                if is_subscription:

                    def _on_sub_click(e, tr=task_row, b=btn):
                        if e.button() == Qt.MouseButton.LeftButton:
                            from calendar_app.presentation.widgets.ui_components import (
                                hide_hover_info,
                            )

                            hide_hover_info(b)
                            _show_subscription_detail(tr, b.window())
                            e.accept()

                    btn.mousePressEvent = _on_sub_click
                    btn.setProperty("is_subscription", True)
                    if tid in app.selected_task_ids:
                        btn.set_selected(True)

                if not tcol and is_multiday:
                    tcol = _theme_harmonized_color(_tc, tid)
                if not tcol and is_subscription:
                    tcol = _theme_harmonized_color(_tc, tid)
                if not tcol and is_month_mode:
                    tcol = tokens["accent"]

                # Always apply tag frame style (even when color is None) so the
                # local stylesheet overrides the global border-radius/padding rules.
                btn.set_tag_color(tcol)
                if is_month_mode:
                    title_font = btn.title_label.font()
                    title_font.setPointSizeF(
                        get_typography_scale(
                            base_pt=QApplication.instance().font().pointSizeF()
                        ).body_pt
                    )
                    btn.title_label.setFont(title_font)

                if not is_subscription:
                    _connect_task_button_signals(app, btn)

                if tid in app.selected_task_ids:
                    btn.set_selected(True)

                if is_multiday:
                    btn.setProperty("is_multiday_bar", True)
                    btn.setProperty("hide_tag_strip", not is_origin)
                    install_hover_info(
                        btn, _build_multiday_tooltip_html(task_row, _tc), mode="inline_center"
                    )

                return btn

            # 다중 일정 위젯 추가
            visible_lane_count = min(len(lanes), max_multiday_lanes)
            for lane_idx in range(visible_lane_count):
                # 이 lane_idx에 해당하는 일정들
                lane_tasks = [p for p in visible_multiday if p["lane"] == lane_idx]
                for p in lane_tasks:
                    task = p["task"]
                    span = p["end_col"] - p["start_col"] + 1

                    label = task["name"]
                    if not p["is_start"]:
                        label = f"... {label}"
                    if not p["is_end"]:
                        label = f"{label} ..."

                    is_origin = p["is_start"]
                    btn = _build_task_button(task, label, True, is_origin)
                    if is_origin:
                        btn.set_leading_icon(_task_glyph(task))
                    btn.set_multiday_segment_shape(not p["is_start"], not p["is_end"])
                    if not is_origin:
                        btn.set_title_watermark(True)

                    # 약간의 상하 여백과 좌우 틈을 위해 컨테이너 사용
                    container = QWidget()
                    vbox = QVBoxLayout(container)
                    vbox.setContentsMargins(3, 0, 3, 3)
                    vbox.setSpacing(0)
                    vbox.addWidget(btn)

                    # 그리드 배치: 열(start_col), 행(event_base_row + lane_idx)
                    week_grid.addWidget(
                        container, event_base_row + lane_idx, p["start_col"], 1, span
                    )

            # 각 열이 실제로 겹치는 멀티데이 lane 수를 계산해
            # 다른 열의 멀티데이 때문에 불필요한 빈 줄이 생기지 않게 한다.
            lane_count_by_col = {c: 0 for c in range(cols)}
            for c in range(cols):
                lane_ids = {
                    p["lane"] for p in visible_multiday if p["start_col"] <= c <= p["end_col"]
                }
                lane_count_by_col[c] = max(lane_ids) + 1 if lane_ids else 0

            # 단일 일정/더보기는 열별로 시작 행을 독립 계산한다.
            max_row_used = event_base_row + visible_lane_count - 1
            for c in range(cols):
                tasks_for_col = week_single_tasks[c]
                multiday_rows = lane_count_by_col[c]

                single_capacity = max(0, total_event_slots - multiday_rows)
                visible_single_tasks = tasks_for_col[:single_capacity]
                remaining_single = len(tasks_for_col) - len(visible_single_tasks)
                total_hidden = hidden_counts_by_col[c] + remaining_single
                if (
                    total_hidden > 0
                    and visible_single_tasks
                    and (multiday_rows + len(visible_single_tasks) >= total_event_slots)
                ):
                    visible_single_tasks = visible_single_tasks[:-1]

                remaining_single = len(tasks_for_col) - len(visible_single_tasks)
                total_hidden = hidden_counts_by_col[c] + remaining_single
                # Empty slots below the last chip let long titles take a second line.
                spare_slots = (
                    single_capacity - len(visible_single_tasks)
                    if is_month_mode and total_hidden == 0
                    else 0
                )
                extra_rows = 0
                for idx, task in enumerate(visible_single_tasks):
                    title = str(task.get("name") or "").strip()
                    row = event_base_row + multiday_rows + idx + extra_rows
                    logger.debug(
                        "rendering task %s (%s) at r=%d c=%d", task.get("id"), title, row, c
                    )
                    btn = _build_task_button(task, title, False, True)
                    glyph = _task_glyph(task)
                    btn.set_leading_icon(glyph)
                    row_span = 1
                    if is_month_mode:
                        # The title has priority over the time in narrow cells.
                        # Hover details retain time, priority and source information.
                        btn.set_title_time_hint(_month_start_time(task))
                        title_metrics = QFontMetrics(btn.title_label.font())
                        # The title leads; the glyph follows it and drops out first.
                        btn.set_glyph_trailing(True, title_metrics.horizontalAdvance("가나다라"))
                        if (
                            spare_slots > 0
                            and chip_text_width > 0
                            and title_metrics.horizontalAdvance(title)
                            > chip_text_width - (_CHIP_GLYPH_ROOM if glyph is not None else 0)
                        ):
                            btn.set_title_lines(2)
                            row_span = 2
                            spare_slots -= 1
                    install_hover_info(
                        btn, _build_single_task_tooltip_html(task, _tc), mode="inline_center"
                    )

                    container = QWidget()
                    vbox = QVBoxLayout(container)
                    vbox.setContentsMargins(3, 0, 3, 3)
                    vbox.setSpacing(0)
                    vbox.addWidget(btn)
                    vbox.addStretch(1)

                    week_grid.addWidget(container, row, c, row_span, 1)
                    extra_rows += row_span - 1
                    last_row = row + row_span - 1
                    if last_row > max_row_used:
                        max_row_used = last_row

                if total_hidden > 0:
                    more_btn = QPushButton(
                        t("calendar.more_count_short", "+{count}", count=total_hidden)
                    )
                    more_label = t("calendar.more_items", "+ {count} more", count=total_hidden)
                    more_btn.setToolTip(more_label)
                    more_btn.setAccessibleName(more_label)
                    more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    more_btn.setStyleSheet(toolbar_styles["more_btn"])
                    more_btn.clicked.connect(
                        lambda _, d=week_dates[c]: app.show_month_day_agenda(d)
                    )

                    container = QWidget()
                    vbox = QVBoxLayout(container)
                    vbox.setContentsMargins(0, 0, 0, 0)  # 좌우 패딩 제거하여 정렬
                    vbox.addWidget(more_btn, 0, Qt.AlignmentFlag.AlignLeft)

                    more_row = (
                        event_base_row + multiday_rows + len(visible_single_tasks) + extra_rows
                    )
                    week_grid.addWidget(container, more_row, c, 1, 1)
                    if more_row > max_row_used:
                        max_row_used = more_row

            # 그리드의 남는 공간을 최하단 투명 행으로 채워 위젯들이 위로 정렬되도록 한다
            week_grid.setRowStretch(max_row_used + 1, 1)

            days_layout.addWidget(week_widget, 1)

            # 구분선 없이 셀 경계만 사용해 실제 달력에 가까운 시각 구조를 유지한다.

    inner_v.addLayout(days_layout, 1)
    frame.setLayout(inner_v)
    app._multiday_bridge_overlay = None

    scroll = QScrollArea()
    scroll.setObjectName("calendar_grid_scroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded
        if is_month_mode
        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setStyleSheet(_calendar_scroll_style())
    if is_month_mode:
        scroll.setStyleSheet(
            _calendar_scroll_style()
            + f"""
            QScrollBar:horizontal {{
                background: {tokens["bg_main"]}; height: 12px; border: none;
            }}
            QScrollBar::handle:horizontal {{
                background: {tokens["text_muted"]}; min-width: 40px; border-radius: 5px;
            }}
            QScrollBar::handle:horizontal:hover {{ background: {tokens["accent"]}; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}
            QScrollBar:vertical {{
                background: {tokens["bg_main"]}; width: 12px; border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {tokens["text_muted"]}; min-height: 40px; border-radius: 5px;
            }}
            QScrollBar::handle:vertical:hover {{ background: {tokens["accent"]}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
            QScrollArea::corner {{ background: {tokens["bg_main"]}; }}
        """
        )
    scroll.setWidget(frame)

    new_layout.addWidget(scroll)
    if is_month_mode and app._calendar_cells_by_date:
        from calendar_app.presentation.calendar.month_navigation import MonthGridNavigation

        navigation = MonthGridNavigation(app, scroll)
        if restore_month_focus:
            QTimer.singleShot(0, navigation.restore_focus)


def _jump_to_daily_view(app, target_qdate):
    app.current_date = QDate(target_qdate)
    app.view_mode_state = "weekly_1"
    app.cal_week_layout = "time"
    app.load_left_panel()
    app.load_center_panel()


def _select_week_planner_day(app, date):
    """Update the side panel without rebuilding a canvas under the pointer."""
    app._last_clicked_date = QDate(date)
    app.current_date = QDate(date)
    from calendar_app.presentation.calendar.week_time_grid import WeekTimeGrid

    grid = app.center_frame.findChild(WeekTimeGrid)
    if grid is not None:
        grid.set_selected_date(date)
    toolbar = getattr(app, "calendar_toolbar_widget", None)
    if toolbar is not None:
        date_button = toolbar.findChild(QPushButton, "calendar_date_selector")
        if date_button is not None:
            label = _format_toolbar_date(date, False)
            date_button.setText(
                _format_toolbar_date(date, False, compact=date_button.property("calendar_compact"))
            )
            date_button.setAccessibleName(label)
            date_button.setToolTip(label)
        today_button = toolbar.findChild(QPushButton, "calendar_today")
        if today_button is not None:
            today_button.setEnabled(date != QDate.currentDate())
    app.schedule_panel_refresh(left=True)
