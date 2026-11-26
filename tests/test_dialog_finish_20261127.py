# -*- coding: utf-8 -*-
"""Dialog finish: user font in message boxes, named destructive buttons, readable footers."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

from calendar_app.presentation.dialogs import confirm_dialogs
from tests.support import TemporaryDatabaseTestCase


class MessageBoxFontTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_message_box_text_names_the_app_font(self):
        # Windows keeps a separate system font for QMessageBox (Malgun Gothic),
        # so the dialog style names the app font for the message labels.
        from calendar_app.presentation.dialogs.dialog_styles import (
            _build_dialog_visual_system,
            get_dialog_metric_tokens,
            get_dialog_theme_tokens,
        )

        family = QApplication.font().family()
        css = _build_dialog_visual_system(get_dialog_theme_tokens(), get_dialog_metric_tokens())
        label_rule = next(
            line
            for line in css.splitlines()
            if line.startswith("QMessageBox QLabel#qt_msgbox_label")
        )
        self.assertIn(f'font-family: "{family}"', label_rule)


class DestructiveConfirmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _run(self, click_confirm):
        seen = {}

        def fake_exec(box):
            buttons = box.buttons()
            seen["roles"] = {box.buttonRole(b): b.text() for b in buttons}
            seen["default"] = box.defaultButton().text()
            seen["escape"] = box.escapeButton().text()
            target = next(
                b
                for b in buttons
                if (box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole) == click_confirm
            )
            target.click()
            return 0

        with patch.object(QMessageBox, "exec", fake_exec):
            result = confirm_dialogs.question_destructive(None, "삭제 확인", "'회의'를 삭제할까요?")
        return result, seen

    def test_confirm_button_names_the_action_and_cancel_is_the_safe_default(self):
        result, seen = self._run(click_confirm=True)
        self.assertEqual(result, QMessageBox.StandardButton.Yes)
        self.assertEqual(seen["roles"][QMessageBox.ButtonRole.DestructiveRole], "삭제")
        self.assertEqual(seen["default"], seen["roles"][QMessageBox.ButtonRole.RejectRole])
        self.assertEqual(seen["escape"], seen["roles"][QMessageBox.ButtonRole.RejectRole])

    def test_cancel_returns_no(self):
        result, _seen = self._run(click_confirm=False)
        self.assertEqual(result, QMessageBox.StandardButton.No)

    def test_custom_action_label(self):
        captured = {}

        def fake_exec(box):
            captured["labels"] = [b.text() for b in box.buttons()]
            return 0

        with patch.object(QMessageBox, "exec", fake_exec):
            confirm_dialogs.question_destructive(None, "t", "x", action_label="지우기")
        self.assertIn("지우기", captured["labels"])


class SyncIssuesFooterTests(TemporaryDatabaseTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._app = QApplication.instance() or QApplication([])

    def test_footer_buttons_keep_their_whole_labels(self):
        from calendar_app.presentation.dialogs.gcal_sync_issues_dialog import GCalSyncIssuesDialog

        dialog = GCalSyncIssuesDialog(None)
        self.addCleanup(dialog.deleteLater)
        dialog.resize(1100, 720)
        dialog.show()
        QApplication.processEvents()
        buttons = [
            dialog.refresh_btn,
            dialog.retry_btn,
            dialog.keep_local_btn,
            dialog.use_remote_btn,
            dialog.scan_orphan_btn,
            dialog.delete_remote_btn,
            dialog.clear_btn,
            dialog.force_ignore_btn,
            dialog.clear_healed_btn,
            dialog.close_btn,
        ]
        for button in buttons:
            self.assertIsInstance(button, QPushButton)
            # Never squeezed below the width its label and icon need.
            self.assertGreaterEqual(button.width(), button.minimumSizeHint().width(), button.text())
        # The selected-item actions sit on their own row above the list-wide ones.
        self.assertLess(dialog.retry_btn.y(), dialog.refresh_btn.y())
        dialog.close()


if __name__ == "__main__":
    unittest.main()
