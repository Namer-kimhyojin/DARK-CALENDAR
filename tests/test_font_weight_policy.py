# -*- coding: utf-8 -*-
"""GDI draws semibold as bold; every other font engine keeps the requested weight."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QFont  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402
import pytest  # noqa: E402

from calendar_app.shared import font_weight_policy as policy  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def gdi():
    policy.enable_semibold_as_bold(True)
    yield
    policy.enable_semibold_as_bold(False)


def test_inactive_policy_keeps_weights_and_qt_methods():
    original = vars(QWidget)["setStyleSheet"]
    policy.enable_semibold_as_bold(False)
    assert policy.semibold_weight() == QFont.Weight.DemiBold
    assert policy.adjust_font_weight(QFont.Weight.DemiBold) == QFont.Weight.DemiBold
    assert policy.adjust_stylesheet("QLabel { font-weight: 600; }") == (
        "QLabel { font-weight: 600; }"
    )
    assert vars(QWidget)["setStyleSheet"] is original


@pytest.mark.usefixtures("gdi")
def test_gdi_maps_only_the_semibold_range_to_bold():
    assert policy.semibold_weight() == QFont.Weight.Bold
    assert policy.adjust_font_weight(QFont.Weight.DemiBold) == QFont.Weight.Bold
    assert policy.adjust_font_weight(650) == QFont.Weight.Bold
    for kept in (QFont.Weight.Normal, QFont.Weight.Medium, QFont.Weight.Bold, 800):
        assert policy.adjust_font_weight(kept) == kept


@pytest.mark.usefixtures("gdi")
def test_gdi_rewrites_semibold_declarations_only():
    sheet = (
        "QLabel#a { font-weight: 600; } QLabel#b { FONT-WEIGHT:650 }"
        " QLabel#c { font-weight: 500; } QLabel#d { font-weight: 700; }"
        " QLabel#e { font-weight: 6000; } QLabel#f { color: #600600; }"
    )
    assert policy.adjust_stylesheet(sheet) == (
        "QLabel#a { font-weight: 700; } QLabel#b { FONT-WEIGHT:700 }"
        " QLabel#c { font-weight: 500; } QLabel#d { font-weight: 700; }"
        " QLabel#e { font-weight: 6000; } QLabel#f { color: #600600; }"
    )


def test_gdi_patch_reaches_widgets_and_application_and_is_reversible(app):
    original_widget = vars(QWidget)["setStyleSheet"]
    original_app = vars(QApplication)["setStyleSheet"]
    previous = app.styleSheet()
    label = QLabel()
    policy.enable_semibold_as_bold(True)
    try:
        policy.enable_semibold_as_bold(True)  # idempotent: no double wrapping
        weight = 600
        label.setStyleSheet(f"font-weight: {weight}; padding: 2px;")
        assert label.styleSheet() == "font-weight: 700; padding: 2px;"
        app.setStyleSheet("QToolTip { font-weight: 600; }")
        assert app.styleSheet() == "QToolTip { font-weight: 700; }"
    finally:
        policy.enable_semibold_as_bold(False)
        app.setStyleSheet(previous)
    assert vars(QWidget)["setStyleSheet"] is original_widget
    assert vars(QApplication)["setStyleSheet"] is original_app
    label.setStyleSheet("font-weight: 600;")
    assert label.styleSheet() == "font-weight: 600;"
