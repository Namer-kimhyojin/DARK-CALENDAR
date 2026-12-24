# -*- coding: utf-8 -*-
"""The user's saved default alarms for new schedules ("알람 기본값 저장")."""

from calendar_app.domain.alarm_policy import ALARM_OFFSETS, format_alarm_offsets

_FACTORY_DEFAULT = "10,60"


def read_default_alarms() -> set[int]:
    from PyQt6.QtCore import QSettings

    saved = QSettings("DarkCalendar", "TaskDialog").value("default_alarms", _FACTORY_DEFAULT)
    if not isinstance(saved, str):
        return set()
    result = set()
    for value in saved.split(","):
        try:
            minutes = int(value.strip())
        except ValueError:
            continue
        if minutes in ALARM_OFFSETS:
            result.add(minutes)
    return result


def default_alarm_time() -> str | None:
    """The defaults as an ``alarm_time`` value for schedules created without the editor."""
    return format_alarm_offsets(read_default_alarms())
