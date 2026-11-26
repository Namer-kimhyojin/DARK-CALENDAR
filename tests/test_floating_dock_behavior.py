import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication, QDockWidget, QFrame, QMainWindow, QWidget

from calendar_app.presentation.main_window.dock_sections.floating_dock_behavior import (
    _SIDE_PANEL_MAX,
    DockAttachButton,
    _prepare_floating_dock_visuals,
    attach_floating_dock_behavior,
)
from calendar_app.presentation.main_window.window_shell_actions import WindowShellActionsMixin


class _DockHost(WindowShellActionsMixin, QMainWindow):
    """The main window's dock layout: a hidden 0x0 central widget and magnet-off docks."""

    def __init__(self, settings_path):
        super().__init__()
        self.settings = QSettings(settings_path, QSettings.Format.IniFormat)
        central = QWidget(self)
        central.setObjectName("CentralWidget")
        central.setFixedSize(0, 0)
        self.setCentralWidget(central)
        central.hide()
        self.act_attach_all_panels = QAction("attach all", self)
        self.act_attach_all_panels.setEnabled(False)
        for attr, area in (
            ("left_dock", Qt.DockWidgetArea.LeftDockWidgetArea),
            ("routine_dock", Qt.DockWidgetArea.RightDockWidgetArea),
        ):
            dock = QDockWidget(attr, self)
            dock.setObjectName(attr)
            dock.setWidget(QFrame(dock))
            self.addDockWidget(area, dock)
            # Magnet off: no area accepts a dragged panel.
            dock.setAllowedAreas(Qt.DockWidgetArea.NoDockWidgetArea)
            attach_floating_dock_behavior(
                dock, on_float_changed=lambda _f: self._on_any_dock_float_changed(), app=self
            )
            setattr(self, attr, dock)
        self.resize(900, 600)


class FloatingDockBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_prepare_floating_dock_visuals_keeps_dock_and_root_transparent(self):
        host = QMainWindow()
        self.addCleanup(host.close)

        dock = QDockWidget("Test Dock", host)
        frame = QFrame()
        dock.setWidget(frame)
        self.addCleanup(dock.close)

        _prepare_floating_dock_visuals(dock)

        self.assertTrue(dock.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertTrue(dock.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground))
        self.assertIn("QDockWidget", dock.styleSheet())
        self.assertIn("background: transparent", dock.styleSheet())

        self.assertTrue(frame.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertIn("background: transparent", frame.styleSheet())


class DetachedPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.host = _DockHost(self._tmp.name + "/settings.ini")
        self.addCleanup(self.host.deleteLater)
        self.addCleanup(self.host.close)
        self.host.show()
        self._app.processEvents()

    def test_attach_button_shows_only_while_floating_and_redocks_with_magnet_off(self):
        dock = self.host.routine_dock
        button = DockAttachButton(self.host)
        button.bind(dock)
        self.assertTrue(button.isHidden())
        dock.setFloating(True)
        self._app.processEvents()
        self.assertFalse(button.isHidden())
        button.click()
        self._app.processEvents()
        self.assertFalse(dock.isFloating())
        self.assertTrue(button.isHidden())

    def test_detached_side_panel_keeps_a_panel_size(self):
        dock = self.host.routine_dock
        dock.setFloating(True)
        dock.resize(1340, 900)
        dock._floating_behavior._fit_floating_geometry()
        self.assertLessEqual(dock.width(), _SIDE_PANEL_MAX.width())
        self.assertLessEqual(dock.height(), _SIDE_PANEL_MAX.height())

    def test_all_detached_window_explains_itself_and_attach_all_restores(self):
        host = self.host
        host.left_dock.setFloating(True)
        self._app.processEvents()
        # One panel still docked: the window body is that panel, no hint.
        self.assertTrue(host.act_attach_all_panels.isEnabled())
        self.assertTrue(host.centralWidget().isHidden())
        host.routine_dock.setFloating(True)
        self._app.processEvents()
        self.assertFalse(host.centralWidget().isHidden())
        self.assertIsNotNone(host._detached_hint)
        self.assertTrue(host.attach_all_floating_panels())
        self._app.processEvents()
        self.assertFalse(host.left_dock.isFloating() or host.routine_dock.isFloating())
        self.assertTrue(host.centralWidget().isHidden())
        self.assertEqual(0, host.centralWidget().maximumWidth())
        self.assertFalse(host.act_attach_all_panels.isEnabled())


if __name__ == "__main__":
    unittest.main()
