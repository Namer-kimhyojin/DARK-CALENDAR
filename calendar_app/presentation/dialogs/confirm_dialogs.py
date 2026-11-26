# -*- coding: utf-8 -*-
"""Confirmation for actions that cannot be undone."""

from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox

from calendar_app.infrastructure.i18n import t


def question_destructive(
    parent,
    title: str,
    text: str,
    _buttons=None,
    _default=None,
    *,
    action_label: str | None = None,
) -> QMessageBox.StandardButton:
    """Drop-in for ``QMessageBox.question`` on delete-style confirmations.

    ``QMessageBox.question`` offered a generic 예/아니요 pair and painted 예 in
    the accent color. Here the confirming button names the action (삭제 by
    default) and takes the danger style through its DestructiveRole, and 취소
    is the default and Escape button. The return value keeps the old contract:
    ``Yes`` when the action was confirmed, otherwise ``No``. The unused
    positional arguments mirror ``QMessageBox.question`` so call sites only
    change the function name.
    """
    box = QMessageBox(
        QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.NoButton, parent
    )
    confirm = box.addButton(
        action_label or t("common.delete", "삭제"), QMessageBox.ButtonRole.DestructiveRole
    )
    cancel = box.addButton(t("common.cancel", "취소"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    confirmed = box.clickedButton() is confirm
    box.deleteLater()
    return QMessageBox.StandardButton.Yes if confirmed else QMessageBox.StandardButton.No
