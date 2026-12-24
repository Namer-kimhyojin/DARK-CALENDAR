# -*- coding: utf-8 -*-
"""Save all schedule data to one file and bring it back, on this PC or another one."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import sqlite3

from PyQt6.QtCore import QDateTime, QLocale, QStandardPaths, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from calendar_app.infrastructure.db import database_unified, db_backup
from calendar_app.infrastructure.i18n import t
from calendar_app.presentation.dialogs.confirm_dialogs import question_destructive
from calendar_app.presentation.dialogs.dialog_emoji import apply_dialog_title
from calendar_app.presentation.dialogs.dialog_styles import (
    apply_common_dialog_style,
    get_dialog_metric_tokens,
    get_dialog_theme_tokens,
)

logger = logging.getLogger(__name__)


class BackupDialog(QDialog):
    """``app`` is the main window; it restarts the app once a restore is prepared."""

    def __init__(self, app=None):
        super().__init__(app)
        self._app = app
        self.setObjectName("BackupDialog")
        colors = get_dialog_theme_tokens()
        metrics = get_dialog_metric_tokens(apply_overrides=True)
        apply_common_dialog_style(
            self,
            minimum_width=440,
            size=(500, 460),
            extra_stylesheet=f"""
                QDialog#BackupDialog QLabel#BackupHeading {{
                    color: {colors["text_primary"]};
                    font-size: {int(metrics.get("base_font_pt", 14)) + 2}px;
                    font-weight: 700;
                }}
                QDialog#BackupDialog QLabel#BackupHint {{
                    color: {colors["text_secondary"]};
                }}
            """,
        )
        apply_dialog_title(self, t("backup.title", "백업 및 복원"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        layout.addWidget(self._label(t("backup.save_heading", "백업"), "BackupHeading"))
        layout.addWidget(
            self._label(
                t(
                    "backup.save_hint",
                    "일정, 업무, 지시사항, 체크리스트를 파일 하나로 저장합니다. 새 PC에서는 이 "
                    "파일로 복원하세요. 화면 설정, 위젯(위젯에 적은 글 포함), 계정 로그인은 포함되지 "
                    "않습니다.",
                ),
                "BackupHint",
            )
        )
        self.save_btn = QPushButton(t("backup.save", "백업 파일 저장..."))
        self.save_btn.setObjectName("primary_btn")
        self.save_btn.clicked.connect(self._save)
        layout.addLayout(self._row(self.save_btn))
        layout.addWidget(
            self._label(
                t(
                    "backup.privacy",
                    "파일에는 일정 내용과 구독 주소가 그대로 들어 있으니 안전한 곳에 보관하세요.",
                ),
                "BackupHint",
            )
        )

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)

        layout.addWidget(self._label(t("backup.restore_heading", "복원"), "BackupHeading"))
        layout.addWidget(
            self._label(
                t(
                    "backup.restore_hint",
                    "현재 데이터를 백업 내용으로 바꾸고 앱을 다시 시작합니다. 바꾸기 전 데이터는 "
                    "데이터 폴더에 따로 남습니다.",
                ),
                "BackupHint",
            )
        )
        self.restore_file_btn = QPushButton(t("backup.restore_file", "백업 파일에서 복원..."))
        self.restore_file_btn.setObjectName("ghost_btn")
        self.restore_file_btn.clicked.connect(self._restore_from_file)
        layout.addLayout(self._row(self.restore_file_btn))

        self.snapshots = QComboBox()
        self.snapshots.setAccessibleName(t("backup.automatic", "자동 백업"))
        for stamp, path in db_backup.list_backups(database_unified.DB_PATH):
            self.snapshots.addItem(self._when(stamp), str(path))
        self.restore_snapshot_btn = QPushButton(t("backup.restore_automatic", "이 시점으로 복원"))
        self.restore_snapshot_btn.setObjectName("ghost_btn")
        self.restore_snapshot_btn.clicked.connect(self._restore_from_snapshot)
        if self.snapshots.count():
            layout.addWidget(self._label(t("backup.automatic", "자동 백업"), "BackupHint"))
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(self.snapshots, 1)
            row.addWidget(self.restore_snapshot_btn)
            layout.addLayout(row)

        self.status = self._label("", "BackupHint")
        self.status.setAccessibleName(t("backup.title", "백업 및 복원"))
        layout.addWidget(self.status)
        layout.addStretch(1)

        close_btn = QPushButton(t("common.close", "닫기"))
        close_btn.setObjectName("ghost_btn")
        close_btn.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

    @staticmethod
    def _label(text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _row(button: QPushButton) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(button)
        row.addStretch(1)
        return row

    @staticmethod
    def _when(stamp: datetime) -> str:
        return QLocale().toString(QDateTime(stamp), QLocale.FormatType.ShortFormat)

    @staticmethod
    def _file_filter() -> str:
        return f"{t('backup.file_type', 'Air Calendar 백업')} (*.db)"

    def _save(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        name = f"AirCalendar-backup-{datetime.now():%Y%m%d}.db"
        target, _filter = QFileDialog.getSaveFileName(
            self,
            t("backup.save", "백업 파일 저장..."),
            str(Path(folder) / name),
            self._file_filter(),
        )
        if not target:
            return
        if not target.lower().endswith(".db"):
            target += ".db"
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            db_backup.export_backup(database_unified.DB_PATH, target)
        except (sqlite3.Error, OSError, ValueError):
            logger.exception("Saving a backup file failed")
            saved = False
        else:
            saved = True
        finally:
            QApplication.restoreOverrideCursor()
        self.status.setText(
            t("backup.saved", "백업을 저장했습니다: {name}", name=Path(target).name)
            if saved
            else t(
                "backup.save_failed",
                "백업을 저장하지 못했습니다. 저장 위치와 남은 공간을 확인하세요.",
            )
        )

    def _restore_from_file(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        source, _filter = QFileDialog.getOpenFileName(
            self, t("backup.restore_file", "백업 파일에서 복원..."), folder, self._file_filter()
        )
        if source:
            self._restore(source, Path(source).name)

    def _restore_from_snapshot(self) -> None:
        source = self.snapshots.currentData()
        if source:
            self._restore(source, self.snapshots.currentText())

    def _restore(self, source: str, label: str) -> None:
        confirmed = question_destructive(
            self,
            t("backup.restore_heading", "복원"),
            t(
                "backup.confirm",
                "'{name}' 백업으로 복원할까요?\n백업 이후에 바꾼 내용은 앱에서 사라지고, 앱이 "
                "다시 시작됩니다.",
                name=label,
            ),
            action_label=t("backup.confirm_action", "복원하고 다시 시작"),
        )
        if confirmed != QMessageBox.StandardButton.Yes:
            return
        db_path = database_unified.DB_PATH
        try:
            db_backup.stage_restore(db_path, source)
        except ValueError:
            self.status.setText(
                t("backup.invalid", "Air Calendar 백업 파일이 아니거나 손상된 파일입니다.")
            )
            return
        except (sqlite3.Error, OSError):
            logger.exception("Preparing a restore failed")
            self.status.setText(
                t("backup.restore_failed", "복원하지 못했습니다. 기존 데이터를 그대로 사용합니다.")
            )
            return
        if not self._app.restart_application():
            # Without this, edits made from here on would vanish at the next start.
            db_backup.discard_pending_restore(db_path)
            self.status.setText(
                t("backup.restore_failed", "복원하지 못했습니다. 기존 데이터를 그대로 사용합니다.")
            )
