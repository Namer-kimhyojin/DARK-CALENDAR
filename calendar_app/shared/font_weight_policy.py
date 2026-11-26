# -*- coding: utf-8 -*-
"""Draw semibold as bold while Qt uses the Windows GDI font engine.

Under ``windows:fontengine=gdi`` Qt cannot reach separate semibold faces such
as "Segoe UI Semibold". A weight-600 label then mixes synthetic-bold Hangul
(Malgun Gothic fallback) with regular Latin text and digits, and some CJK UI
fonts lose bold Latin entirely. Bold faces resolve the same way for every
script, so semibold (600-699) becomes bold only while GDI is active.
Evidence: docs/maintenance/font-engine-gdi-verification-20261127.md.
"""

import re

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QWidget

_active = False
_SEMIBOLD_QSS = re.compile(r"(font-weight\s*:\s*)6\d\d\b", re.IGNORECASE)
_PATCHED = {}


def semibold_as_bold_active() -> bool:
    return _active


def adjust_font_weight(weight):
    """Return ``weight`` unchanged unless GDI would draw it as mixed semibold."""
    if _active and 600 <= int(getattr(weight, "value", weight)) < 700:
        return QFont.Weight.Bold
    return weight


def semibold_weight():
    return adjust_font_weight(QFont.Weight.DemiBold)


def adjust_stylesheet(style_sheet):
    if not _active or not isinstance(style_sheet, str) or "font-weight" not in style_sheet:
        return style_sheet
    return _SEMIBOLD_QSS.sub(r"\g<1>700", style_sheet)


def _wrap(owner):
    original = owner.setStyleSheet

    def setStyleSheet(self, style_sheet):  # noqa: N802 - Qt method name
        return original(self, adjust_stylesheet(style_sheet))

    # Keep the class's own descriptor: restoring the unbound method would stop
    # binding ``self`` on instances.
    _PATCHED[owner] = vars(owner).get("setStyleSheet")
    owner.setStyleSheet = setStyleSheet


def _unwrap(owner):
    own = _PATCHED.pop(owner)
    if own is None:
        del owner.setStyleSheet
    else:
        owner.setStyleSheet = own


def enable_semibold_as_bold(enabled: bool) -> None:
    """Switch the policy once at startup, before any widget gets a stylesheet.

    Templates build ``font-weight: {weight}`` in about 30 modules, so the
    stylesheet setters are the single point that sees every final value.
    """
    global _active
    _active = bool(enabled)
    for owner in (QWidget, QApplication):
        if _active and owner not in _PATCHED:
            _wrap(owner)
        elif not _active and owner in _PATCHED:
            _unwrap(owner)


__all__ = [
    "adjust_font_weight",
    "adjust_stylesheet",
    "enable_semibold_as_bold",
    "semibold_as_bold_active",
    "semibold_weight",
]
