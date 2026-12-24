# -*- coding: utf-8 -*-
"""When a schedule alarm rings, independent of the database and the UI.

``alarm_time`` on a task has three meanings:

- ``None`` / blank: nothing chosen for this item, so its calendar's default applies.
- ``"none"`` (:data:`NO_ALARM`): the user turned alarms off for this item.
- ``"10,60"``: minutes before the event.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

NO_ALARM = "none"

# The offsets the UI offers, longest first.
ALARM_OFFSETS = (10080, 1440, 60, 10)

# An all-day event has no start time; its alarms count back from this hour.
ALL_DAY_ANCHOR_HOUR = 9


def parse_alarm_offsets(raw: object) -> list[int]:
    result = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            try:
                result.append(int(part))
            except ValueError:
                # isdigit() also accepts superscript digits; Python's
                # integer parser additionally rejects excessively long input.
                continue
    return result


def format_alarm_offsets(offsets: Iterable[int]) -> str | None:
    """Store offsets longest first; None when nothing is selected."""
    return ",".join(str(value) for value in sorted(set(offsets), reverse=True)) or None


def effective_alarm(task_alarm: object, calendar_default: object) -> str:
    """The alarm that applies to an item: its own choice, else its calendar's default."""
    own = str(task_alarm or "").strip()
    return own or str(calendar_default or "").strip()


def alarm_anchor(task: Mapping[str, Any]) -> datetime | None:
    """The moment alarms count back from: the start, or 09:00 for an all-day event."""
    text = str(task.get("deadline") or task.get("end_date") or "").strip()
    if not text:
        return None
    all_day = str(task.get("all_day") or "0").strip().lower() in {"1", "true"}
    if not all_day:
        try:
            return datetime.strptime(text[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            pass  # Date only: treat it like an all-day event.
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(hour=ALL_DAY_ANCHOR_HOUR)
    except ValueError:
        return None
