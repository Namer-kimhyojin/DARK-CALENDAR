# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QDate, QSettings, Qt, QTime
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QDateTimeEdit,
    QDialog,
    QFrame,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QWidget,
)

from calendar_app.application import focus_usecases
from calendar_app.presentation.dialogs.checklist_manager_dialog_advanced import (
    BulkOperationsDialog,
    ChecklistItemEditDialog,
)
from calendar_app.presentation.dialogs.color_swatch_widget import (
    ColorSwatchPopup,
    GoogleColorSwatch,
    _color_swatch_button_shell_stylesheet,
    _color_swatch_popup_stylesheet,
    _color_swatch_theme_bundle,
)
from calendar_app.presentation.dialogs.dialog_editor_styles import build_task_editor_stylesheet
from calendar_app.presentation.dialogs.dialog_styles import (
    build_dialog_stylesheet,
    get_dialog_theme_tokens,
    install_common_dialog_style_filter,
)
from calendar_app.presentation.dialogs.dialog_token_editor_dialog import DialogTokenEditorDialog
from calendar_app.presentation.dialogs.directive_dialog import DirectiveDialog
from calendar_app.presentation.dialogs.focus_log_dialog import FocusLogDialog
from calendar_app.presentation.dialogs.focus_task_selector import FocusTaskSelectorDialog
from calendar_app.presentation.dialogs.gcal_settings_dialog import GCalSettingsDialog
from calendar_app.presentation.dialogs.label_settings_dialog import LabelSettingsDialog
from calendar_app.presentation.dialogs.time_picker_widget import (
    DatePickerWidget,
    TimePickerWidget,
    _time_picker_metric_bundle,
)
from calendar_app.presentation.widgets.alarm_popup import AlarmPopupWindow
from calendar_app.presentation.widgets.command_palette import CommandPalette
from calendar_app.presentation.widgets.overlay_base import _apply_span
from calendar_app.presentation.widgets.overlay_manager_dialog import OverlayManagerDialog
from calendar_app.presentation.widgets.overlay_text import OverlayTextWidget
from calendar_app.shared.color_utils import contrasting_text_color as _accent_text


def _safe_close(widget):
    import contextlib

    with contextlib.suppress(RuntimeError):
        widget.close()


class DialogEditorWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_time_picker_uses_dialog_metric_bundle(self):
        metrics = {"field_height": 40, "field_padding_x": 12}

        bundle = _time_picker_metric_bundle(metrics)
        widget = TimePickerWidget(metrics=metrics)
        self.addCleanup(widget.close)

        self.assertEqual(bundle["min_height"], 40)
        self.assertEqual(bundle["max_height"], 44)
        self.assertEqual(bundle["min_width"], 104)
        self.assertEqual(widget.minimumHeight(), 40)
        self.assertEqual(widget.maximumHeight(), 44)
        self.assertEqual(widget.minimumWidth(), 104)
        self.assertEqual(widget.objectName(), "TaskTimeEdit")
        self.assertEqual(widget.buttonSymbols(), QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self.assertEqual(widget.property("controlAffordance"), "stepper")

    def test_time_picker_steps_minutes_in_five_minute_increments(self):
        widget = TimePickerWidget(QTime(9, 0))
        self.addCleanup(widget.close)
        widget.setCurrentSection(QDateTimeEdit.Section.MinuteSection)

        widget.stepBy(1)

        self.assertEqual(widget.time(), QTime(9, 5))

    def test_time_picker_accepts_continuous_numeric_keypad_entry(self):
        widget = TimePickerWidget(QTime(12, 0))
        self.addCleanup(widget.close)

        for key in (Qt.Key.Key_0, Qt.Key.Key_9, Qt.Key.Key_3, Qt.Key.Key_0):
            QTest.keyClick(widget, key, Qt.KeyboardModifier.KeypadModifier)

        self.assertEqual(widget.time(), QTime(9, 30))
        self.assertTrue(widget.toolTip())
        self.assertEqual(widget.toolTip(), widget.accessibleDescription())

    def test_date_picker_accepts_continuous_numeric_keypad_entry(self):
        widget = DatePickerWidget(QDate(2025, 1, 1))
        self.addCleanup(widget.close)

        QTest.keyClicks(widget, "20260804")

        self.assertEqual(widget.date(), QDate(2026, 8, 4))
        self.assertEqual(widget.displayFormat(), "yyyy-MM-dd")
        self.assertTrue(widget.calendarPopup())
        self.assertEqual(widget.property("controlAffordance"), "calendar")

    def test_directive_dialog_uses_requested_initial_date(self):
        selected_date = QDate(2026, 9, 18)
        dialog = DirectiveDialog(initial_date=selected_date)
        self.addCleanup(dialog.close)

        self.assertEqual(dialog.deadline_date.date(), selected_date)

    def test_standard_message_box_receives_common_theme_on_show(self):
        install_common_dialog_style_filter(self._app)
        box = QMessageBox()
        self.addCleanup(box.close)
        box.setWindowTitle("Theme safety net")
        box.setText("Readable modal text")

        box.show()
        self._app.processEvents()

        self.assertTrue(box.property("_dc_common_style_applied"))
        self.assertEqual(box.accessibleName(), "Theme safety net")
        self.assertIn("DC_DIALOG_BASE", box.styleSheet())
        self.assertTrue(all(button.height() >= 44 for button in box.buttons()))

    def test_light_dialog_tokens_and_bright_accent_keep_text_readable(self):
        tokens = get_dialog_theme_tokens(
            theme_color="#50fa7b",
            text_theme="light",
            panel_base_color="#fefefe",
            apply_overrides=False,
        )
        stylesheet = build_task_editor_stylesheet(tokens=tokens)
        common_stylesheet = build_dialog_stylesheet(
            theme_color="#50fa7b",
            text_theme="light",
            panel_base_color="#fefefe",
        )

        self.assertEqual(tokens["accent_text"], _accent_text("#50fa7b"))
        self.assertNotIn(tokens["accent_text"], {"#101318", "#000000"})
        self.assertTrue(tokens["border"].startswith("rgba(0,0,0,"))
        self.assertTrue(tokens["border_soft"].startswith("rgba(0,0,0,"))
        self.assertIn(f"color: {_accent_text('#50fa7b')};", stylesheet)
        self.assertIn("background-color: #fefefe;", common_stylesheet)

    def test_color_swatch_and_popup_follow_dialog_tokens(self):
        tokens = {
            "accent": "#22c3ca",
            "accent_soft_border": "rgba(34,195,202,110)",
            "surface_alt": "rgba(12,24,36,220)",
            "surface_item": "rgba(18,30,42,220)",
            "border": "rgba(255,255,255,0.16)",
            "text_primary": "#eff4fa",
            "danger_hex": "#d25a66",
        }
        metrics = {
            "field_radius": 9,
            "field_padding_x": 14,
            "field_padding_y": 5,
            "button_height": 42,
        }
        shape = {"context_menu_radius": 12}

        theme = _color_swatch_theme_bundle(tokens=tokens, metrics=metrics, shape=shape)
        popup_qss = _color_swatch_popup_stylesheet(theme)
        swatch = GoogleColorSwatch(tokens=tokens, metrics=metrics, shape=shape)
        popup = ColorSwatchPopup("#a4bdfc", tokens=tokens, metrics=metrics, shape=shape)
        self.addCleanup(swatch.close)
        self.addCleanup(popup.close)

        self.assertEqual(theme["popup_bg"], "rgba(12,24,36,220)")
        self.assertEqual(theme["popup_border"], "rgba(34,195,202,110)")
        self.assertEqual(theme["popup_radius"], 12)
        self.assertEqual(theme["swatch_diameter"], 24)
        self.assertIn("min-width: 0px;", theme["button_shell"])
        self.assertIn("padding: 0px;", theme["button_shell"])
        self.assertIn("background: rgba(12,24,36,220);", popup_qss)
        self.assertIn("border-radius: 12px;", popup_qss)
        self.assertEqual(popup.styleSheet(), popup_qss)
        self.assertEqual(swatch._buttons[0]._theme["none_fill"], "rgba(18,30,42,220)")
        self.assertEqual(swatch._buttons[0].width(), 28)

        swatch.apply_dialog_theme(
            metrics={"button_height": 34, "field_padding_y": 4}, shape=shape, tokens=tokens
        )
        self.assertEqual(swatch._buttons[0].width(), 24)

    def test_color_swatch_bundle_merges_partial_dialog_defaults(self):
        baseline = _color_swatch_theme_bundle()
        partial = _color_swatch_theme_bundle(tokens={"accent": "#22c3ca"})

        self.assertEqual(partial["popup_bg"], baseline["popup_bg"])
        self.assertEqual(partial["none_fill"], baseline["none_fill"])
        self.assertEqual(partial["popup_border"], baseline["popup_border"])
        self.assertEqual(partial["none_ring"], "#22c3ca")
        self.assertEqual(partial["button_shell"], _color_swatch_button_shell_stylesheet())

    def test_checklist_subdialogs_use_editor_token_shell(self):
        parent = QWidget()
        parent._ui_tokens = {
            "accent": "#22c3ca",
            "surface_item": "rgba(12,24,36,220)",
            "surface_hover": "rgba(18,30,42,220)",
            "text_primary": "#eff4fa",
            "text_secondary": "#c3cfdd",
            "text_muted": "#93a1b4",
            "border": "rgba(255,255,255,0.16)",
            "border_soft": "rgba(255,255,255,0.10)",
        }
        item_dialog = ChecklistItemEditDialog(template_id=1, parent=parent)
        bulk_dialog = BulkOperationsDialog(template_id=1, parent=parent)
        self.addCleanup(_safe_close, item_dialog)
        self.addCleanup(_safe_close, bulk_dialog)
        self.addCleanup(_safe_close, parent)

        self.assertEqual(item_dialog.objectName(), "TaskEditorDialog")
        self.assertIn("QDialog#TaskEditorDialog", item_dialog.styleSheet())
        self.assertIsNotNone(item_dialog.findChild(QLineEdit, "TaskTitleEdit"))
        self.assertIsNotNone(item_dialog.findChild(QCheckBox, "TaskDialogOptionCheck"))
        item_save = item_dialog.findChild(QPushButton, "primary_btn")
        item_cancel = item_dialog.findChild(QPushButton, "ghost_btn")
        self.assertIsNotNone(item_save)
        self.assertIsNotNone(item_cancel)
        self.assertIn("color:", item_save.styleSheet())
        self.assertIn("color:", item_cancel.styleSheet())

        self.assertEqual(bulk_dialog.objectName(), "TaskEditorDialog")
        self.assertIn("QLabel#TaskDialogFieldLabel", bulk_dialog.styleSheet())
        bulk_apply = bulk_dialog.findChild(QPushButton, "primary_btn")
        bulk_cancel = bulk_dialog.findChild(QPushButton, "ghost_btn")
        self.assertIsNotNone(bulk_apply)
        self.assertIsNotNone(bulk_cancel)
        self.assertIn("color:", bulk_apply.styleSheet())
        self.assertIn("color:", bulk_cancel.styleSheet())

    def test_gcal_main_dialog_inputs_use_runtime_token_styles(self):
        class _DummyParent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalSettingsDialogInputStyles")

        parent = _DummyParent()
        dialog = GCalSettingsDialog(parent=parent)
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)

        self.assertIn("QLineEdit {", dialog.creds_path_edit.styleSheet())
        self.assertIn("QLineEdit {", dialog.cal_id_edit.styleSheet())
        self.assertIn("QComboBox {", dialog.calendar_choice_combo.styleSheet())
        self.assertIn(
            "QAbstractItemView, QListView", dialog.calendar_choice_combo.view().styleSheet()
        )
        self.assertIn("QSpinBox {", dialog.interval_spin.styleSheet())
        self.assertIn("QSpinBox {", dialog.quick_interval_spin.styleSheet())
        self.assertIn("QComboBox {", dialog.timezone_combo.styleSheet())
        self.assertIn("QLineEdit {", dialog.timezone_combo.lineEdit().styleSheet())
        self.assertIn("QAbstractItemView, QListView", dialog.timezone_combo.view().styleSheet())
        self.assertIn("QCheckBox {", dialog.enable_cb.styleSheet())
        self.assertIn("QFrame#statusBar", dialog.findChild(QFrame, "statusBar").styleSheet())
        self.assertIn("QFrame#sidebar", dialog.findChild(QFrame, "sidebar").styleSheet())
        self.assertIn("QWidget#contentArea", dialog.findChild(QWidget, "contentArea").styleSheet())
        first_scroll = dialog.findChild(QScrollArea)
        self.assertIsNotNone(first_scroll)
        self.assertIn("QScrollBar:vertical", first_scroll.styleSheet())

    def test_gcal_browse_creds_allows_sequential_changes_without_native_dialog(self):
        class _DummyParent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalSettingsDialogBrowseCreds")

        class _FakeFileDialog:
            class FileMode:
                ExistingFile = "existing"

            class AcceptMode:
                AcceptOpen = "open"

            class ViewMode:
                Detail = "detail"

            class Option:
                DontUseNativeDialog = "dont_use_native"

            instances = []
            next_files = [
                [r"C:\cred_a\credentials.json"],
                [r"D:\cred_b\credentials.json"],
            ]

            def __init__(self, parent, title, start_dir, name_filter):
                self.parent = parent
                self.title = title
                self.start_dir = start_dir
                self.name_filter = name_filter
                self.options = {}
                self.selected = _FakeFileDialog.next_files[len(_FakeFileDialog.instances)]
                _FakeFileDialog.instances.append(self)

            def setFileMode(self, mode):
                self.file_mode = mode

            def setAcceptMode(self, mode):
                self.accept_mode = mode

            def setViewMode(self, mode):
                self.view_mode = mode

            def setModal(self, modal):
                self.modal = modal

            def setWindowModality(self, modality):
                self.window_modality = modality

            def setOption(self, option, value=True):
                self.options[option] = value

            def exec(self):
                return QDialog.DialogCode.Accepted

            def selectedFiles(self):
                return list(self.selected)

        parent = _DummyParent()
        dialog = GCalSettingsDialog(parent=parent)
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)
        dialog.creds_path_edit.clear()

        with patch(
            "calendar_app.presentation.dialogs.gcal_settings_dialog.QFileDialog", _FakeFileDialog
        ):
            dialog.browse_creds()
            dialog.browse_creds()

        self.assertEqual(dialog.creds_path_edit.text(), r"D:\cred_b\credentials.json")
        self.assertFalse(dialog._browse_creds_open)
        self.assertEqual(len(_FakeFileDialog.instances), 2)
        self.assertEqual(_FakeFileDialog.instances[0].start_dir, "")
        self.assertEqual(_FakeFileDialog.instances[1].start_dir, r"C:\cred_a")
        self.assertTrue(
            _FakeFileDialog.instances[0].options[_FakeFileDialog.Option.DontUseNativeDialog]
        )
        self.assertEqual(
            _FakeFileDialog.instances[0].file_mode, _FakeFileDialog.FileMode.ExistingFile
        )

    def test_gcal_status_meta_shows_account_and_import_count(self):
        class _CalendarListApi:
            def get(self, calendarId):
                self.calendar_id = calendarId
                return self

            def execute(self):
                return {"id": "aplus.mylife@gmail.com"}

        class _SyncStub:
            def __init__(self):
                self.is_authenticated = True
                self.service = self

            def calendarList(self):
                return _CalendarListApi()

            def list_accessible_calendars(self):
                return [
                    {"id": "family@example.com", "summary": "가족", "primary": False},
                    {"id": "aplus.mylife@gmail.com", "summary": "이차진자님", "primary": True},
                ]

        class _DummyParent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalSettingsDialogMetaPrimary")
                self.gcal_sync = _SyncStub()

        parent = _DummyParent()
        dialog = GCalSettingsDialog(parent=parent)
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)

        dialog.cal_id_edit.setText("primary")
        dialog._calendar_choices = parent.gcal_sync.list_accessible_calendars()
        dialog._calendar_import_selection = {"gcal::family": True, "gcal::primary": True}
        dialog._refresh_meta()

        self.assertEqual(dialog.account_meta[1].text(), "aplus.mylife@gmail.com")
        self.assertEqual(dialog.calendar_meta[1].text(), "2개")
        self.assertIn("메인 캘린더", dialog.calendar_meta[1].toolTip())

    def test_gcal_status_meta_keeps_import_count_independent_of_primary_alias(self):
        class _CalendarListApi:
            def get(self, calendarId):
                raise RuntimeError("primary not available")

        class _SyncStub:
            def __init__(self):
                self.is_authenticated = True
                self.service = self

            def calendarList(self):
                return _CalendarListApi()

            def list_accessible_calendars(self):
                return [
                    {"id": "family@example.com", "summary": "가족", "primary": False},
                ]

        class _DummyParent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalSettingsDialogMetaUnresolved")
                self.gcal_sync = _SyncStub()

        parent = _DummyParent()
        dialog = GCalSettingsDialog(parent=parent)
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)

        dialog.cal_id_edit.setText("primary")
        dialog._calendar_choices = []
        dialog._calendar_import_selection = {}
        dialog._refresh_meta()

        self.assertEqual(dialog.calendar_meta[1].text(), "0개")
        self.assertIn("화면 표시 여부", dialog.calendar_meta[1].toolTip())

    def test_gcal_import_list_is_visible_and_routes_to_main_manager(self):
        class Parent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalCommonManagerRoute")

        parent = Parent()
        dialog = GCalSettingsDialog(parent=parent, initial_tab="calendar")
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)
        dialog.show()
        QApplication.processEvents()
        self.assertFalse(dialog.cal_id_edit.isVisible())
        self.assertFalse(dialog.calendar_choice_combo.isVisible())
        self.assertTrue(dialog.import_list.isVisible())
        self.assertTrue(dialog.load_calendars_btn.isVisible())
        self.assertEqual(len(dialog._nav_btns), 5)
        self.assertTrue(dialog.calendar_choice_combo.accessibleName())
        dialog.setProperty("syncHubChild", True)
        dialog._open_other_services()
        self.assertTrue(dialog.property("returnToCalendars"))

    def test_gcal_run_auth_auto_refreshes_google_calendar_list(self):
        class _SyncStub:
            def __init__(self):
                self.is_authenticated = False
                self.service = None
                self._pending_token_json = None

            def authenticate(self, **kwargs):
                self.is_authenticated = True
                self.service = object()
                return True

            def list_accessible_calendars(self, **kwargs):
                return [
                    {
                        "id": "aplus.mylife@gmail.com",
                        "summary": "내 캘린더",
                        "primary": True,
                        "accessRole": "owner",
                        "timeZone": "Asia/Seoul",
                    }
                ]

        class _DummyParent(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "GCalSettingsDialogRunAuthRefresh")
                self.gcal_sync = None

        parent = _DummyParent()
        dialog = GCalSettingsDialog(parent=parent)
        self.addCleanup(_safe_close, dialog)
        self.addCleanup(_safe_close, parent)

        sync_stub = _SyncStub()
        refresh_calls = []

        with (
            patch(
                "calendar_app.infrastructure.google_sync.service.prepare_calendar_sync_service",
                return_value=sync_stub,
            ),
            patch.object(dialog, "_copy_credentials_if_needed", return_value=True),
            patch.object(
                dialog,
                "_refresh_google_calendar_list",
                side_effect=lambda _=None, *, notify=True, show_empty_message=True, calendars=None: (
                    refresh_calls.append((notify, show_empty_message))
                ),
            ),
            patch("calendar_app.presentation.dialogs.gcal_settings_dialog.QMessageBox.information"),
        ):
            dialog.run_auth()
            for _ in range(200):
                QTest.qWait(10)
                if dialog._auth_worker is None:
                    break

        self.assertTrue(dialog.enable_cb.isChecked())
        self.assertIs(parent.gcal_sync, sync_stub)
        self.assertEqual(refresh_calls, [(False, False)])

    def test_command_palette_uses_shared_token_styles(self):
        class _PaletteHost(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "CommandPaletteStyles")
                self.settings.setValue("theme_color", "#22c3ca")
                self.settings.setValue("panel_base_color", "#101820")
                self.settings.setValue("text_theme", "dark")

        host = _PaletteHost()
        palette = CommandPalette(parent=host)
        self.addCleanup(_safe_close, palette)
        self.addCleanup(_safe_close, host)

        self.assertIn("#palette_container", palette.styleSheet())
        self.assertIn("#22c3ca", palette.styleSheet())
        self.assertEqual(palette.nlp_preview.objectName(), "palettePreview")
        self.assertEqual(palette.divider.objectName(), "paletteDivider")
        self.assertEqual(palette.hint_bar.objectName(), "paletteHintBar")
        self.assertEqual(palette.hint_label.objectName(), "paletteHintLabel")

    def test_overlay_manager_dialog_uses_runtime_style_bundle(self):
        class _WidgetStub:
            def __init__(self, enabled=True):
                self._enabled = enabled

            def is_enabled(self):
                return self._enabled

        class _ManagerStub:
            def __init__(self):
                self._listeners = []

            def add_listener(self, listener):
                self._listeners.append(listener)

            def remove_listener(self, listener):
                if listener in self._listeners:
                    self._listeners.remove(listener)

            def all_instances(self):
                return [("clock_0", "Desk Clock", "clock", _WidgetStub(True))]

        manager = _ManagerStub()
        dialog = OverlayManagerDialog(manager=manager)
        self.addCleanup(_safe_close, dialog)

        # Styles are applied via a single dialog-level stylesheet
        dlg_ss = dialog.styleSheet()
        self.assertIn("overlayManagerTitle", dlg_ss)
        self.assertIn("overlayManagerDesc", dlg_ss)
        self.assertIn("overlayManagerAddBar", dlg_ss)
        self.assertIn("overlayManagerHint", dlg_ss)
        self.assertIsNotNone(dialog.findChild(QLabel, "overlayManagerTitle"))
        self.assertIsNotNone(dialog.findChild(QLabel, "overlayManagerDesc"))
        self.assertIsNotNone(dialog.findChild(QFrame, "overlayManagerAddBar"))
        self.assertIsNotNone(dialog.findChild(QLabel, "overlayManagerHint"))

        # WidgetCard-based list (replaces old QTableWidget rows)
        cards = list(dialog._cards.values())
        self.assertEqual(len(cards), 1)
        card = cards[0]
        toggle = card.toggle
        name_edit = card.name_edit
        action_btn = card.findChild(QPushButton)
        self.assertIsNotNone(toggle)
        self.assertIsNotNone(name_edit)
        self.assertIsNotNone(action_btn)
        # toggle uses its own per-state stylesheet; name_edit uses dialog-level CSS
        self.assertIn("border-radius:", toggle.styleSheet())
        self.assertEqual(name_edit.objectName(), "cardNameEdit")

    def test_alarm_popup_uses_runtime_token_bundle(self):
        class _AlarmHost(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "AlarmPopupStyles")
                self.settings.setValue("theme_color", "#22c3ca")
                self.settings.setValue("panel_base_color", "#101820")
                self.settings.setValue("text_theme", "dark")
                self.settings.setValue("last_opacity", 20)

        host = _AlarmHost()
        popup = AlarmPopupWindow(
            {"id": 1, "name": "Review Notes", "type": "task", "location": "Desk"},
            datetime.now() + timedelta(minutes=20),
            parent=host,
        )
        self.addCleanup(_safe_close, popup)
        self.addCleanup(_safe_close, host)

        self.assertIn("QFrame#AlarmCard", popup.styleSheet())
        self.assertIn("#22c3ca", popup.styleSheet())
        self.assertIn("border-radius:", popup.styleSheet())
        self.assertIn("font-size:", popup._time_label.styleSheet())
        self.assertEqual(popup._style_bundle["card_bg"], "#101820")
        self.assertEqual(popup.windowOpacity(), 1.0)

    def test_template_color_aliases_resolve_in_preview_and_runtime(self):
        class _OverlayHost(QWidget):
            def __init__(self):
                super().__init__()
                self.settings = QSettings("CodexTests", "OverlayTemplateColorAliases")
                self.settings.setValue("theme_color", "#22c3ca")
                self.settings.setValue("panel_base_color", "#101820")
                self.settings.setValue("text_theme", "dark")

        host = _OverlayHost()
        widget = OverlayTextWidget(host)
        self.addCleanup(_safe_close, widget)
        self.addCleanup(_safe_close, host)

        alias_html = _apply_span("Alias", ["color=accent", "bold"])
        muted_html = _apply_span("Muted", ["color=muted"])
        hex_html = _apply_span("Hex", ["color=#ff00aa"])
        widget._set("label_text", "{time:%H:%M|color=accent}\\n{date:%Y.%m.%d|color=muted}")

        preview = widget._wrap_preview_html(alias_html + muted_html + hex_html)
        widget._apply_appearance()
        label_html = widget._text_label.text()

        self.assertIn("#22c3ca", preview)
        self.assertNotIn("color:accent", preview)
        self.assertNotIn("color:muted", preview)
        self.assertIn("#ff00aa", preview)
        self.assertIn("#22c3ca", label_html)
        self.assertNotIn("color:accent", label_html)
        self.assertNotIn("color:muted", label_html)
        self.assertIn('<span style="color:#22c3ca', label_html)

    def test_focus_log_dialog_uses_token_style_bundle(self):
        with patch(
            "calendar_app.presentation.dialogs.focus_history_panel.focus_usecases.get_focus_history_snapshot",
            return_value=focus_usecases.FocusHistorySnapshot(
                entries=(), stats=focus_usecases.FocusStatsSnapshot()
            ),
        ):
            dialog = FocusLogDialog()
        self.addCleanup(_safe_close, dialog)

        self.assertEqual("dialogSubtitle", dialog.layout().itemAt(0).widget().objectName())
        self.assertIn("QTableWidget {", dialog.table.styleSheet())
        button_row = dialog.layout().itemAt(2).layout()
        refresh_btn = button_row.itemAt(1).widget()
        close_btn = button_row.itemAt(2).widget()
        self.assertTrue(refresh_btn.property("dialogFooter"))
        self.assertTrue(close_btn.property("dialogFooter"))
        self.assertFalse(refresh_btn.styleSheet())
        self.assertFalse(close_btn.styleSheet())

    def test_focus_log_dialog_hides_internal_id_and_accepts_extended_rows(self):
        logs = [
            focus_usecases.FocusLogEntry(
                17, 4, "디자인 검토", 125, "2026-08-15 09:30:00", "schedule"
            ),
        ]
        with patch(
            "calendar_app.presentation.dialogs.focus_history_panel.focus_usecases.get_focus_history_snapshot",
            return_value=focus_usecases.FocusHistorySnapshot(
                entries=tuple(logs), stats=focus_usecases.FocusStatsSnapshot()
            ),
        ):
            dialog = FocusLogDialog()
        self.addCleanup(_safe_close, dialog)

        self.assertEqual(dialog.table.columnCount(), 3)
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).data(Qt.ItemDataRole.UserRole), 17)
        self.assertEqual(dialog.table.item(0, 1).text(), "디자인 검토")
        self.assertNotIn("ID", [dialog.table.horizontalHeaderItem(i).text() for i in range(3)])

    def test_focus_selector_loads_history_only_when_log_tab_is_first_opened(self):
        with (
            patch(
                "calendar_app.presentation.dialogs.focus_task_selector."
                "focus_usecases.get_filtered_focus_tasks",
                return_value=[],
            ),
            patch(
                "calendar_app.presentation.dialogs.focus_task_selector.FocusHistoryPanel.reload"
            ) as reload_history,
        ):
            dialog = FocusTaskSelectorDialog(QDate(2026, 8, 15))
            self.addCleanup(_safe_close, dialog)
            self.assertEqual(reload_history.call_count, 0)

            dialog.tabs.setCurrentWidget(dialog.log_tab)
            self._app.processEvents()
            self.assertEqual(reload_history.call_count, 1)

            dialog.tabs.setCurrentWidget(dialog.task_tab)
            dialog.tabs.setCurrentWidget(dialog.log_tab)
            self._app.processEvents()
            self.assertEqual(reload_history.call_count, 1)

    def test_label_settings_dialog_uses_token_style_bundle(self):
        dialog = LabelSettingsDialog()
        self.addCleanup(_safe_close, dialog)

        scroll = dialog.findChild(QScrollArea)
        self.assertIsNotNone(scroll)
        self.assertIn("QScrollArea", scroll.styleSheet())
        urgent_icon, urgent_color, urgent_text = dialog.prio_fields["urgent"]
        self.assertIn("QToolButton#glyphButton", urgent_icon.styleSheet())
        self.assertTrue(urgent_icon.accessibleName())
        self.assertIn("QToolButton#colorButton", urgent_color.styleSheet())
        self.assertTrue(urgent_color.accessibleName())
        self.assertIn("padding:", urgent_text.styleSheet())
        self.assertTrue(dialog.save_btn.property("dialogFooter"))
        self.assertFalse(dialog.save_btn.styleSheet())
        self.assertTrue(dialog.cancel_btn.property("dialogFooter"))
        self.assertFalse(dialog.cancel_btn.styleSheet())

    def test_label_settings_glyph_picker_sets_row_glyph_and_falls_back_from_emoji(self):
        from calendar_app.domain import task_constants
        from calendar_app.presentation.dialogs.label_settings_dialog import GlyphPickerPopup

        dialog = LabelSettingsDialog()
        self.addCleanup(_safe_close, dialog)
        dialog._load_current_values()
        urgent_btn, _urgent_color, _urgent_text = dialog.prio_fields["urgent"]

        popup = GlyphPickerPopup(urgent_btn.color, urgent_btn.glyph(), dialog)
        self.addCleanup(_safe_close, popup)
        self.assertEqual(list(popup.choice_buttons), list(task_constants.GLYPH_CHOICES))
        for button in popup.choice_buttons.values():
            self.assertTrue(button.accessibleName())
            self.assertEqual(button.toolTip(), button.accessibleName())
            self.assertFalse(button.text())
        self.assertTrue(popup.choice_buttons[urgent_btn.glyph()].isChecked())
        popup.choice_buttons["fa6s.bolt"].click()
        self.assertEqual(popup.selected_glyph, "fa6s.bolt")

        urgent_btn.set_glyph(popup.selected_glyph)
        priority_data, _status_data = dialog._collect_data()
        self.assertEqual(priority_data["urgent"]["icon"], "fa6s.bolt")

        # User presets saved before glyphs may still hold emoji icons.
        dialog._apply_preset_data(
            {
                "priority": {"urgent": {"icon": "\U0001f525", "text": "A"}},
                "status": {"completed": {"icon": "fa6s.check", "text": "B"}},
            }
        )
        priority_data, status_data = dialog._collect_data()
        self.assertEqual(
            priority_data["urgent"],
            {"icon": task_constants._DEFAULT_PRIORITY_ICON["urgent"], "text": "A", "color": ""},
        )
        self.assertEqual(status_data["completed"], {"icon": "fa6s.check", "text": "B", "color": ""})
        for name, preset in task_constants.get_builtin_presets().items():
            with self.subTest(preset=name):
                dialog._apply_preset_data(preset)
                priority_data, status_data = dialog._collect_data()
                self.assertTrue(
                    all(task_constants.is_glyph(v["icon"]) for v in priority_data.values())
                )
                self.assertTrue(
                    all(task_constants.is_glyph(v["icon"]) for v in status_data.values())
                )

        with (
            patch.object(task_constants, "save_custom_labels") as save_labels,
            patch(
                "calendar_app.presentation.dialogs.label_settings_dialog."
                "task_glyphs.clear_glyph_cache"
            ) as clear_cache,
        ):
            dialog._save()
        save_labels.assert_called_once()
        clear_cache.assert_called_once()

    def test_dialog_token_editor_uses_token_style_bundle(self):
        dialog = DialogTokenEditorDialog()
        self.addCleanup(_safe_close, dialog)

        preset_bars = [
            frame for frame in dialog.findChildren(QFrame) if frame.objectName() == "presetBar"
        ]
        self.assertGreaterEqual(len(preset_bars), 2)
        self.assertTrue(all("QFrame#presetBar" in frame.styleSheet() for frame in preset_bars))
        first_key = next(iter(dialog._color_edits))
        dialog._color_edits[first_key].setText("not-a-color")
        dialog._update_color_row(first_key)
        self.assertIn("border: 1px solid", dialog._color_edits[first_key].styleSheet())
        self.assertIn("background: transparent", dialog._color_swatches[first_key].styleSheet())

    def test_dialog_token_editor_recommends_controls_until_expert_mode(self):
        dialog = DialogTokenEditorDialog()
        self.addCleanup(_safe_close, dialog)

        self.assertFalse(dialog.color_token_area.isHidden())
        self.assertFalse(dialog._color_rows["surface_bg"].isHidden())
        self.assertTrue(dialog._color_rows["surface_hover"].isHidden())
        self.assertEqual(len(dialog.file_menu.actions()), 2)
        self.assertTrue(dialog.export_btn.isVisible())
        self.assertTrue(dialog.import_btn.isVisible())

        dialog.expert_mode_check.setChecked(True)

        self.assertFalse(dialog._color_rows["surface_hover"].isHidden())
        self.assertEqual(len(dialog._color_edits), len(dialog._color_rows))
        self.assertEqual(len(dialog._metric_spins), len(dialog._metric_rows))

    def test_dialog_token_editor_can_stage_changes_without_persisting(self):
        dialog = DialogTokenEditorDialog(
            initial_color_overrides={},
            initial_metric_overrides={},
            persist_on_apply=False,
        )
        self.addCleanup(_safe_close, dialog)

        dialog._color_edits["accent"].setText("#112233")
        dialog._metric_spins["button_height"].setValue(31)
        with (
            patch(
                "calendar_app.presentation.dialogs.dialog_token_editor_dialog.set_dialog_token_overrides"
            ) as token_mock,
            patch(
                "calendar_app.presentation.dialogs.dialog_token_editor_dialog.set_dialog_metric_overrides"
            ) as metric_mock,
            patch.object(dialog, "accept") as accept_mock,
        ):
            dialog._apply()

        token_mock.assert_not_called()
        metric_mock.assert_not_called()
        accept_mock.assert_called_once()
        self.assertEqual(dialog.selected_color_overrides()["accent"], "#112233")
        self.assertEqual(dialog.selected_metric_overrides()["button_height"], 31)

    def test_dialog_token_editor_button_metric_defaults_allow_small_values(self):
        dialog = DialogTokenEditorDialog()
        self.addCleanup(_safe_close, dialog)

        width_spin = dialog._metric_spins["button_min_width"]
        height_spin = dialog._metric_spins["button_height"]

        self.assertEqual(width_spin.value(), 45)
        from calendar_app.shared.theme_snapshot import get_dialog_metric_defaults

        self.assertEqual(height_spin.value(), get_dialog_metric_defaults()["button_height"])
        self.assertEqual(width_spin.minimum(), 15)
        self.assertEqual(height_spin.minimum(), 15)

        width_spin.setValue(15)
        height_spin.setValue(15)
        self.assertEqual(width_spin.value(), 15)
        self.assertEqual(height_spin.value(), 15)

        dialog._reset_metric_key("button_min_width")
        dialog._reset_metric_key("button_height")
        self.assertEqual(width_spin.value(), 45)
        self.assertEqual(height_spin.value(), get_dialog_metric_defaults()["button_height"])

    def test_dialog_token_editor_feedback_tracks_preview_and_apply(self):
        dialog = DialogTokenEditorDialog()
        self.addCleanup(_safe_close, dialog)

        dialog._apply_selected_color_preset()
        self.assertFalse(dialog.feedback_label.isHidden())
        self.assertEqual(dialog.feedback_label.styleSheet(), dialog._style_bundle["feedback_info"])

        first_key = next(iter(dialog._color_edits))
        dialog._color_edits[first_key].setText("not-a-color")
        dialog._refresh_preview(force=True)
        self.assertFalse(dialog.feedback_label.isHidden())
        self.assertEqual(dialog.feedback_label.text(), dialog._invalid_feedback_text())
        self.assertEqual(dialog.feedback_label.styleSheet(), dialog._style_bundle["feedback_error"])

        dialog._color_edits[first_key].setText(dialog._default_color(first_key))
        dialog._update_color_row(first_key)
        dialog._refresh_preview(force=True)
        self.assertFalse(dialog.feedback_label.isVisible())

        dialog._color_edits[first_key].setText("not-a-color")
        with (
            patch(
                "calendar_app.presentation.dialogs.dialog_token_editor_dialog.QMessageBox.warning"
            ) as warning_mock,
            patch.object(dialog, "accept") as accept_mock,
        ):
            dialog._apply()
        warning_mock.assert_called_once()
        accept_mock.assert_not_called()
        self.assertEqual(dialog.feedback_label.text(), dialog._invalid_feedback_text())
        self.assertEqual(dialog.feedback_label.styleSheet(), dialog._style_bundle["feedback_error"])

        dialog._color_edits[first_key].setText("#112233")
        dialog._update_color_row(first_key)
        with (
            patch(
                "calendar_app.presentation.dialogs.dialog_token_editor_dialog.set_dialog_token_overrides"
            ) as token_mock,
            patch(
                "calendar_app.presentation.dialogs.dialog_token_editor_dialog.set_dialog_metric_overrides"
            ) as metric_mock,
            patch.object(dialog, "accept") as accept_mock,
        ):
            dialog._apply()
        token_mock.assert_called_once()
        metric_mock.assert_called_once()
        accept_mock.assert_called_once()
        self.assertFalse(dialog.feedback_label.isHidden())
        self.assertEqual(
            dialog.feedback_label.styleSheet(), dialog._style_bundle["feedback_success"]
        )


if __name__ == "__main__":
    unittest.main()
