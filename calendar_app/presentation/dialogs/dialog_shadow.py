# -*- coding: utf-8 -*-
"""A noninteractive outer shadow that leaves each dialog's client layout intact."""

from dataclasses import dataclass
from math import ceil, sqrt

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QRegion
from PyQt6.QtWidgets import QDialog, QWidget

from calendar_app.presentation.dialogs.dialog_lifetime import (
    dialog_helper,
    keep_dialog_helper,
    owning_dialog,
)
from calendar_app.shared.app_lifecycle import is_app_exiting
from calendar_app.shared.color_utils import composite_color, contrast_ratio, parse_css_color

_SPREAD = 28
_OFFSET_Y = 0
_BOTTOM_MARGIN = _SPREAD
_MAX_BUFFER_BYTES = 64 * 1024 * 1024
# Window corners are rounded by the same radius the shadow is cut with.
_MAX_CORNER_RADIUS = 20


@dataclass(frozen=True)
class ShadowStyle:
    """One elevation look. Layer alphas follow ``strength * (1 - d / S) ** exponent``."""

    color: tuple[int, int, int]
    strength: int
    exponent: float


# A near-black halo reads as dirty on a pale surface, and a soft slate one
# vanishes on a dark desktop, so each mode gets its own look:
#   light - cool slate tint, wide and gentle (about a/105 at 3px, a/20 at 20px)
#   dark  - pure black, deeper and tighter (about a/190 at 3px, a/9 at 20px).
# The edge itself is the token-derived double hairline below, not the halo.
SHADOW_STYLES = {
    "light": ShadowStyle(color=(22, 32, 56), strength=11, exponent=1.0),
    "dark": ShadowStyle(color=(0, 0, 0), strength=53, exponent=2.4),
}


def shadow_style(dark: bool) -> ShadowStyle:
    return SHADOW_STYLES["dark" if dark else "light"]


# Worst-case desktops a modal may float over. They are contrast references
# only and never painted; every painted edge color comes from theme tokens.
_REFERENCE_LIGHT_BACKDROP = QColor(255, 255, 255)
_REFERENCE_DARK_BACKDROP = QColor(0, 0, 0)
# WCAG 1.4.11: a boundary needs 3:1 against what it separates.
EDGE_CONTRAST = 3.0
_EDGE_MAX_ALPHA = 0.85


@dataclass(frozen=True)
class EdgeStyle:
    """A 1px double hairline: dark just outside the window, light just inside.

    The dark line separates the window from a bright desktop and the light line
    separates it from a dark one, so the edge reads over any wallpaper.
    """

    outer: QColor
    inner: QColor


def _ink_alpha(ink: QColor, under: QColor, against: QColor) -> float:
    """The faintest alpha at which ``ink`` over ``under`` reaches the edge contrast."""
    color = QColor(ink)
    for step in range(256):
        color.setAlpha(step)
        if contrast_ratio(composite_color(color, under), against) >= EDGE_CONTRAST:
            return min(step / 255, _EDGE_MAX_ALPHA)
    return _EDGE_MAX_ALPHA


def window_edge_style(tokens: dict) -> EdgeStyle:
    """Build the window's double hairline from the dialog's theme tokens."""
    text = parse_css_color(tokens.get("text_primary"))
    base = parse_css_color(tokens.get("base_hex"))
    base.setAlpha(255)
    surface = composite_color(tokens.get("floating_bg", base), base)
    dark_ink = min((text, base, surface), key=QColor.lightnessF)
    light_ink = max((text, surface), key=QColor.lightnessF)
    dark_ink.setAlpha(255)
    light_ink.setAlpha(255)
    outer = QColor(dark_ink)
    outer.setAlphaF(_ink_alpha(dark_ink, _REFERENCE_LIGHT_BACKDROP, _REFERENCE_LIGHT_BACKDROP))
    inner = QColor(light_ink)
    inner.setAlphaF(_ink_alpha(light_ink, surface, _REFERENCE_DARK_BACKDROP))
    return EdgeStyle(outer=outer, inner=inner)


def rounded_window_region(width: int, height: int, radius: int) -> QRegion:
    """A rounded rectangle mask that keeps every pixel the true curve touches.

    A mask cannot be antialiased. Built from pixel centres within half a pixel
    of the curve, it covers the whole antialiased outline, so no desktop shows
    through the stepped corner; the hairlines painted over the edge then give
    the corner its smooth look.
    """
    width, height = int(width), int(height)
    r = max(0, min(int(radius), width // 2, height // 2))
    if r <= 0:
        return QRegion(0, 0, width, height)
    reach = (r + 0.5) ** 2
    region = QRegion(0, r, width, height - 2 * r)
    for row in range(r):
        dy = r - (row + 0.5)
        left = max(0, ceil(r - sqrt(max(0.0, reach - dy * dy)) - 0.5))
        span = width - 2 * left
        if span > 0:
            region = region.united(QRegion(left, row, span, 1))
            region = region.united(QRegion(left, height - 1 - row, span, 1))
    return region


def _shadow_buffer_fits(width: int, height: int, ratio: float) -> bool:
    """Bound the tool's ARGB backing allocation before creating/resizing it."""
    try:
        physical_width, physical_height = ceil(width * ratio), ceil(height * ratio)
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        physical_width > 0
        and physical_height > 0
        and physical_width * physical_height * 4 <= _MAX_BUFFER_BYTES
    )


class _DialogShadowSurface(QWidget):
    """An owned tool surface paints only outside its owner's window rectangle."""

    def __init__(self, dialog):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint
        )
        super().__init__(dialog, flags)
        self.setObjectName("CommonDialogShadow")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.radius = 12
        self.dark = False
        clear = QColor(Qt.GlobalColor.transparent)
        self.edge = EdgeStyle(outer=clear, inner=QColor(clear))
        self.setStyleSheet("QWidget#CommonDialogShadow { background: transparent; border: none; }")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        owner_rect = QRectF(
            _SPREAD,
            _SPREAD,
            max(0, self.width() - 2 * _SPREAD),
            max(0, self.height() - _SPREAD - _BOTTOM_MARGIN),
        )
        cast = owner_rect.translated(0, _OFFSET_Y)
        style = shadow_style(self.dark)
        # The window itself is rounded with this radius, so the shadow is cut
        # along the same curve and also fills the notch outside each corner.
        window_path = QPainterPath()
        window_path.addRoundedRect(owner_rect, self.radius, self.radius)
        # Paint the perimeter only, rather than repeatedly filling the client's
        # much larger reading area before clearing it again.
        outside = QPainterPath()
        outside.addRect(QRectF(self.rect()))
        outside.addPath(window_path)
        painter.setClipPath(outside)
        red, green, blue = style.color
        for spread in range(_SPREAD, 0, -1):
            alpha = round(style.strength * (1 - spread / (_SPREAD + 1)) ** style.exponent)
            if alpha:
                painter.setBrush(QColor(red, green, blue, alpha))
                painter.drawRoundedRect(
                    cast.adjusted(-spread, -spread, spread, spread),
                    self.radius + spread,
                    self.radius + spread,
                )
        # The tool is above its owner on Windows. Clear the whole rounded window
        # so no text, controls or existing alpha changes...
        painter.setClipping(False)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.fillPath(window_path, Qt.GlobalColor.transparent)
        # ...except the outermost pixel ring. A shadow alone disappears against a
        # desktop of the same lightness, so two antialiased hairlines straddle
        # the edge: light on the window's first pixel, dark on the first pixel
        # outside. Together they also smooth the window mask's stepped corners.
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        radius = float(self.radius)
        if self.edge.inner.alpha():
            painter.setPen(QPen(self.edge.inner, 1.0))
            painter.drawRoundedRect(
                owner_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                max(0.0, radius - 0.5),
                max(0.0, radius - 0.5),
            )
        if self.edge.outer.alpha():
            painter.setPen(QPen(self.edge.outer, 1.0))
            painter.drawRoundedRect(
                owner_rect.adjusted(-0.5, -0.5, 0.5, 0.5), radius + 0.5, radius + 0.5
            )


class _DialogShadowController(QObject):
    def __init__(self, dialog, *, settings=None):
        super().__init__(dialog)
        self._settings = settings
        self.surface = _DialogShadowSurface(dialog)
        dialog.installEventFilter(self)
        self.refresh_style(settings=settings)
        self.sync_geometry()

    def refresh_style(self, *, settings=None):
        if settings is not None:
            self._settings = settings
        dialog = owning_dialog(self)
        if dialog is None or sip.isdeleted(self.surface) or is_app_exiting():
            return
        from calendar_app.presentation.dialogs.dialog_styles import (
            _dialog_settings,
            dialog_theme_tokens,
            get_dialog_metric_tokens,
        )

        profile = _dialog_settings(dialog, self._settings)
        tokens = dialog_theme_tokens(dialog, self._settings)
        metrics = get_dialog_metric_tokens(settings=profile)
        self.surface.radius = max(0, min(_MAX_CORNER_RADIUS, int(metrics["group_radius"])))
        self.surface.dark = QColor(tokens["base_hex"]).lightnessF() < 0.5
        self.surface.edge = window_edge_style(tokens)
        self.surface.update()
        self._sync_window_mask(dialog)

    def _sync_window_mask(self, dialog):
        """Round the real window, not just the shadow around it."""
        radius = int(self.surface.radius)
        # A maximized or full-screen window fills the display edge to edge.
        square = radius <= 1 or dialog.isMaximized() or dialog.isFullScreen()
        key = None if square else (dialog.width(), dialog.height(), radius)
        if key == getattr(self, "_mask_key", None):
            return
        self._mask_key = key
        if key is None:
            dialog.clearMask()
        else:
            dialog.setMask(rounded_window_region(dialog.width(), dialog.height(), radius))

    def sync_geometry(self):
        dialog = owning_dialog(self)
        if dialog is None or sip.isdeleted(self.surface) or is_app_exiting():
            return
        if not dialog.isVisible() or dialog.isMinimized() or not dialog.isWindow():
            self.surface.hide()
            return
        self._sync_window_mask(dialog)
        geometry = dialog.geometry()
        target = geometry.adjusted(-_SPREAD, -_SPREAD, _SPREAD, _BOTTOM_MARGIN)
        if not _shadow_buffer_fits(target.width(), target.height(), dialog.devicePixelRatioF()):
            self.surface.hide()
            return
        resized = self.surface.size() != target.size()
        if self.surface.geometry() != target:
            self.surface.setGeometry(target)
        if not self.surface.isVisible():
            # ShowWithoutActivating + WindowDoesNotAcceptFocus preserve the
            # modal's focus; the tool has no global AlwaysOnTop hint.
            self.surface.show()
        if resized:
            self.surface.update()

    def eventFilter(self, watched, event):
        surface = getattr(self, "surface", None)
        if surface is None or is_app_exiting():
            return False
        dialog = owning_dialog(self)
        if dialog is None or sip.isdeleted(surface):
            return False
        kind = event.type()
        if kind == QEvent.Type.Hide:
            surface.hide()
        elif kind in (
            QEvent.Type.Show,
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.WindowStateChange,
            QEvent.Type.DevicePixelRatioChange,
        ):
            self.sync_geometry()
        elif kind in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self.refresh_style()
        return False


def ensure_dialog_shadow(dialog, *, settings=None) -> bool:
    """Install one outer surface for eligible, independently shown dialogs only."""
    if (
        not isinstance(dialog, QDialog)
        or sip.isdeleted(dialog)
        or not dialog.isWindow()
        or dialog.property("dcSkipDialogChrome")
        or not dialog.property("dcCommonChrome")
        or dialog.windowType() in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
        or is_app_exiting()
    ):
        return False
    controller = dialog_helper(dialog, "shadow")
    if controller is None:
        controller = keep_dialog_helper(
            dialog, "shadow", _DialogShadowController(dialog, settings=settings)
        )
        # Python-created dialogs keep this attribute; existing callers read it.
        dialog._dc_dialog_shadow_controller = controller
    else:
        controller.refresh_style(settings=settings)
        controller.sync_geometry()
    return True
