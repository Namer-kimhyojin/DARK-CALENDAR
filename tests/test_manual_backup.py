# -*- coding: utf-8 -*-
"""A backup file the user saved comes back complete, here or on another PC."""

from datetime import datetime
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt6.QtWidgets import QMessageBox, QWidget

from calendar_app import bootstrap
from calendar_app.infrastructure.db import database_unified, db_backup
from calendar_app.infrastructure.db import db_repository_unified as repo
from calendar_app.presentation.dialogs import backup_dialog
from tests.support import TemporaryDatabaseTestCase

NOW = datetime(2026, 12, 24, 14, 0)


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - QSettings API
        self[key] = value

    def remove(self, key):
        self.pop(key, None)

    def allKeys(self):  # noqa: N802 - QSettings API
        return list(self)


class ManualBackupTests(TemporaryDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.db = Path(database_unified.DB_PATH)
        self.file = self.db.with_name("내 백업.db")

    def add(self, name, **extra):
        return repo.create_unified_task(
            {"name": name, "type": "schedule", "deadline": "2026-12-24 14:00:00", **extra}
        )

    def names(self):
        conn = sqlite3.connect(self.db)
        try:
            return {row[0] for row in conn.execute("SELECT name FROM unified_task")}
        finally:
            conn.close()

    def restart(self):
        """What the next start does before it opens the database."""
        database_unified.db_manager.close_all_connections()
        settings = Settings({"gcal_sync_token::a": "t", "theme": "dark"})
        applied = bootstrap._apply_prepared_restore(self.db, settings)
        database_unified.initialize_unified_database(raise_on_error=True)
        return applied, settings

    def test_round_trip_keeps_the_replaced_data_aside(self):
        self.add("백업 전 일정")
        db_backup.export_backup(self.db, self.file)
        self.add("백업 후 일정")
        db_backup.stage_restore(self.db, self.file)
        self.assertEqual({"백업 전 일정", "백업 후 일정"}, self.names())

        applied, settings = self.restart()
        self.assertTrue(applied)
        self.assertEqual({"백업 전 일정"}, self.names())
        self.assertEqual({"theme": "dark", bootstrap.RESTORE_RESULT_KEY: "restored"}, settings)
        [kept] = [
            p
            for p in self.db.parent.glob("*.before-restore-*")
            if p.suffix != ".db-wal" and not p.name.endswith(("-wal", "-shm"))
        ]
        conn = sqlite3.connect(kept)
        self.assertEqual(2, conn.execute("SELECT COUNT(*) FROM unified_task").fetchone()[0])
        conn.close()
        self.assertFalse(db_backup.pending_restore_path(self.db).exists())
        self.assertFalse(self.restart()[0])

    def test_old_google_edits_are_not_sent_again(self):
        self.add("연동 일정", gcal_event_id="e1", gcal_dirty=1)
        self.add("아직 올리지 않은 일정")
        conn = database_unified.db_manager.get_connection()
        conn.execute("INSERT INTO gcal_delete_queue (gcal_event_id) VALUES ('gone')")
        conn.commit()
        db_backup.export_backup(self.db, self.file)
        db_backup.stage_restore(self.db, self.file)
        self.restart()
        conn = database_unified.db_manager.get_connection()
        dirty = dict(conn.execute("SELECT name, gcal_dirty FROM unified_task").fetchall())
        self.assertEqual({"연동 일정": 0, "아직 올리지 않은 일정": 1}, dirty)
        self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM gcal_delete_queue").fetchone()[0])

    def test_other_and_damaged_files_are_refused(self):
        text = self.db.with_name("text.db")
        text.write_text("not a database", encoding="utf-8", errors="strict")
        other = self.db.with_name("other.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE notes (id INTEGER)")
        conn.commit()
        conn.close()
        for bad in (text, other, self.db, self.db.with_name("missing.db")):
            with self.assertRaises(ValueError):
                db_backup.stage_restore(self.db, bad)
        self.assertFalse(db_backup.pending_restore_path(self.db).exists())
        with self.assertRaises(ValueError):
            db_backup.export_backup(self.db, self.db)

    def test_a_failed_swap_keeps_the_current_data(self):
        db_backup.export_backup(self.db, self.file)
        self.add("현재 일정")
        db_backup.stage_restore(self.db, self.file)
        with patch.object(db_backup, "_replace_database", side_effect=PermissionError("in use")):
            applied, settings = self.restart()
        self.assertFalse(applied)
        self.assertEqual({"현재 일정"}, self.names())
        self.assertEqual("failed", settings[bootstrap.RESTORE_RESULT_KEY])
        self.assertIn("gcal_sync_token::a", settings)
        self.assertFalse(db_backup.pending_restore_path(self.db).exists())

    def test_result_is_shown_once(self):
        settings = Settings({bootstrap.RESTORE_RESULT_KEY: "restored"})
        window = SimpleNamespace(show_toast=Mock())
        bootstrap._show_restore_result(window, settings)
        bootstrap._show_restore_result(window, settings)
        window.show_toast.assert_called_once()

    def dialog(self, restarted=True):
        app = QWidget()
        app.restart_application = Mock(return_value=restarted)
        dialog = backup_dialog.BackupDialog(app)
        self.addCleanup(app.deleteLater)
        return dialog, app

    def test_dialog_saves_and_restores(self):
        self.add("일정")
        dialog, app = self.dialog()
        target = str(self.file)[: -len(".db")]
        with patch.object(backup_dialog.QFileDialog, "getSaveFileName", return_value=(target, "")):
            dialog.save_btn.click()
        self.assertTrue(self.file.is_file())
        self.assertIn(self.file.name, dialog.status.text())

        with (
            patch.object(
                backup_dialog.QFileDialog, "getOpenFileName", return_value=(str(self.file), "")
            ),
            patch.object(backup_dialog, "question_destructive") as ask,
        ):
            ask.return_value = QMessageBox.StandardButton.No
            dialog.restore_file_btn.click()
            self.assertFalse(db_backup.pending_restore_path(self.db).exists())
            app.restart_application.assert_not_called()
            ask.return_value = QMessageBox.StandardButton.Yes
            dialog.restore_file_btn.click()
        app.restart_application.assert_called_once()
        self.assertTrue(db_backup.pending_restore_path(self.db).exists())

    def test_dialog_drops_the_restore_when_the_app_cannot_restart(self):
        db_backup.create_daily_backup(self.db, now=NOW)
        dialog, _app = self.dialog(restarted=False)
        self.assertEqual(1, dialog.snapshots.count())
        with patch.object(
            backup_dialog, "question_destructive", return_value=QMessageBox.StandardButton.Yes
        ):
            dialog.restore_snapshot_btn.click()
        self.assertFalse(db_backup.pending_restore_path(self.db).exists())
        self.assertTrue(dialog.status.text())
