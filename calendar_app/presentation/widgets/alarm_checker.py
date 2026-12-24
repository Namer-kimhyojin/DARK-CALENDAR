# -*- coding: utf-8 -*-
"""Alarm checker: polls DB for due task alarms and shows popups.

Architecture
------------
- ``TaskAlarmChecker`` is instantiated once by ``initialize_overlay_app``.
- A QTimer fires every 60 s (configurable).  On each tick it queries
  ``unified_task`` for rows whose ``alarm_time`` is non-null, whose
  ``deadline`` is in the future (or near-past), and whose computed alarm
  trigger time has just passed.
- Already-fired alarms are tracked in a ``set`` (``_fired``) keyed by
  ``(task_id, offset_mins, event_time)``. The event time is part of the key, so an
  event moved to another time rings again at the new time.
- Snoozed alarms are re-queued via a ``dict`` (``_snoozed``) mapping that key to
  the local time to ring again. Fired and snoozed state survive a restart in the
  ``fired_alarms`` table.
- When confirmed the entry is added to ``_confirmed`` and never fires again.
- An item without its own ``alarm_time`` uses its calendar's default alarms.

``alarm_time`` DB format: comma-separated integer minutes-before-deadline,
  e.g. ``"10,60,1440"`` means fire 10 min, 1 h, and 1 day before deadline.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import weakref

from PyQt6.QtCore import QObject, QTimer, pyqtSlot

from calendar_app.domain.alarm_policy import alarm_anchor, effective_alarm, parse_alarm_offsets
from calendar_app.infrastructure.i18n import t
from calendar_app.shared.qt_lifetime import call_when_destroyed

logger = logging.getLogger(__name__)

_AlarmKey = tuple[int, int, str]  # (task_id, offset_mins, event_time)

_TIME_FORMAT = "%Y-%m-%d %H:%M"
_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

# How often to poll (ms).  1 minute is accurate enough for minute-granular alarms.
_POLL_INTERVAL_MS = 60_000

# Grace window: an alarm is considered "due" if its trigger time is within
# the past _GRACE_PAST_SECS seconds (handles startup / missed alarms).
_GRACE_PAST_SECS = 7200

# How far into the future to consider: only the next poll interval.
# Keeps alarms from firing early; grace window covers missed/past alarms.
_LOOK_AHEAD_SECS = _POLL_INTERVAL_MS // 1000  # 60 s


def _parse_stamp(value: object) -> datetime | None:
    try:
        return datetime.strptime(str(value or "")[:19], _STAMP_FORMAT)
    except ValueError:
        return None


def _forget_popup(popups: list, ref) -> None:
    popup = ref()
    if popup in popups:
        popups.remove(popup)


class TaskAlarmChecker(QObject):
    """Periodic alarm checker attached to the main app object.

    Parameters
    ----------
    app:
        The ``OverlayApp`` main window instance.  Must have a ``show_toast``
        method and optionally an ``open_task_dialog`` / ``edit_task`` method.
    """

    def __init__(self, app, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app
        self._fired: set[_AlarmKey] = set()
        self._confirmed: set[_AlarmKey] = set()
        # snoozed: key → local time to ring again
        self._snoozed: dict[_AlarmKey, datetime] = {}
        # Rows from versions that did not store the event time: (task_id, offset) → fired at
        self._legacy_fired: dict[tuple[int, int], datetime] = {}
        # Active popup windows (kept alive while visible)
        self._active_popups: list = []

        self._load_fired_alarms()

        self._timer = QTimer(self)
        self._timer.setInterval(_POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

        # First check after a short delay (app may still be loading)
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._poll)
        self._startup_timer.start(3_000)

    def _load_fired_alarms(self) -> None:
        """Load previously fired alarms from database to prevent duplicates on restart."""
        try:
            from calendar_app.infrastructure.db import db_repository_unified as repo

            # Prune stale entries (older than 90 days) before loading
            repo.cleanup_fired_alarms(days=90)
            fired = repo.get_fired_alarms()
            for row in fired:
                tid = row.get("task_id")
                offs = row.get("offset_mins")
                if tid is None or offs is None:
                    continue
                event_time = row.get("event_time")
                if not event_time:
                    self._legacy_fired[(tid, offs)] = (
                        _parse_stamp(row.get("fired_at")) or datetime.now()
                    )
                    continue
                key = (tid, offs, event_time)
                self._fired.add(key)
                snooze_until = _parse_stamp(row.get("snooze_until"))
                if snooze_until is not None:
                    self._snoozed[key] = snooze_until
        except Exception:
            logger.exception("TaskAlarmChecker._load_fired_alarms failed")

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def stop(self) -> None:
        self._timer.stop()
        self._startup_timer.stop()

    # ------------------------------------------------------------------
    # Core poll
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _poll(self) -> None:
        try:
            self._do_poll()
        except Exception:
            logger.exception("TaskAlarmChecker._poll error")

    def _do_poll(self) -> None:
        from calendar_app.infrastructure.db import db_repository_unified as repo

        now = datetime.now()

        # Fetch tasks with alarm_time set and a future (or near-past) deadline
        tasks = self._fetch_alarm_tasks(repo, now)

        for task in tasks:
            task_id = task.get("id")
            if task_id is None:
                continue
            deadline_dt = alarm_anchor(task)
            if deadline_dt is None:
                continue

            alarm_raw = effective_alarm(task.get("alarm_time"), task.get("calendar_default_alarms"))
            offsets = self._parse_offsets(alarm_raw)
            if not offsets:
                continue

            status = str(task.get("status") or "").lower()
            if status in ("done", "completed", "cancelled", "canceled", "archived"):
                continue

            # Collect all due offsets for this task, then show only the one
            # whose trigger time is closest to now (most recent past or nearest
            # future).  This prevents multiple simultaneous popups for the same
            # task when several offsets fall inside the grace window at once
            # (e.g. app was restarted after missing both a 60-min and 10-min alarm).
            due_this_task: list[tuple[float, _AlarmKey]] = []  # (abs_delta, key)

            event_time = deadline_dt.strftime(_TIME_FORMAT)
            for offset_mins in offsets:
                key: _AlarmKey = (task_id, offset_mins, event_time)
                if key in self._confirmed:
                    continue
                if key in self._snoozed:
                    snooze_until = self._snoozed[key]
                    if now < snooze_until:
                        continue  # still snoozing
                    late_secs = (now - snooze_until).total_seconds()
                    if late_secs > _GRACE_PAST_SECS and deadline_dt < now:
                        # The app was closed long past the snooze and the event is over.
                        del self._snoozed[key]
                        continue
                    due_this_task.append((late_secs, key))
                    continue
                if key in self._fired:
                    continue

                try:
                    trigger_dt = deadline_dt - timedelta(minutes=offset_mins)
                except OverflowError:
                    logger.warning("Ignoring overflowing alarm offset for task %s", task_id)
                    continue
                if self._fired_by_older_version(key, trigger_dt):
                    continue
                delta_secs = (now - trigger_dt).total_seconds()

                if -_LOOK_AHEAD_SECS <= delta_secs <= _GRACE_PAST_SECS:
                    due_this_task.append((abs(delta_secs), key))

            if not due_this_task:
                continue

            # Mark ALL due offsets as fired (so they don't re-trigger next poll)
            # but only show a popup for the one closest to now.
            due_this_task.sort(key=lambda x: x[0])
            best_key = due_this_task[0][1]
            # Write to DB first so a crash between here and in-memory update
            # doesn't leave fired alarms unrecorded across restarts.
            for _, key in due_this_task:
                repo.record_fired_alarm(*key)
                self._fired.add(key)
                self._snoozed.pop(key, None)
            self._show_popup(task, deadline_dt, best_key)

    # ------------------------------------------------------------------
    # DB query
    # ------------------------------------------------------------------

    def _fetch_alarm_tasks(self, repo, now: datetime) -> list:
        """Return items with alarms, including those that inherit a calendar default."""
        try:
            from calendar_app.infrastructure.db.common_repo import get_connection

            conn = get_connection()
            if not conn:
                return []
            cur = conn.cursor()
            # Look at tasks whose deadline is within the next 8 days
            # (furthest alarm is 1 week = 7 days before deadline).
            look_ahead = (now + timedelta(days=8)).strftime("%Y-%m-%d %H:%M")
            # A whole day back: an all-day event is stored at 00:00 but rings by day.
            look_back = (now - timedelta(seconds=_GRACE_PAST_SECS)).strftime("%Y-%m-%d")
            # A repeatedly snoozed alarm outlives the look-back window.
            snoozed_ids = sorted({key[0] for key in self._snoozed})
            marks = ",".join("?" for _ in snoozed_ids)
            cur.execute(
                f"""
                SELECT u.*, c.default_alarms AS calendar_default_alarms
                FROM unified_task u
                LEFT JOIN calendar c
                  ON c.id = COALESCE(u.calendar_id, 'gcal::' || u.gcal_source_calendar_id)
                 AND c.is_visible = 1 AND c.is_active = 1 AND u.type = 'schedule'
                WHERE (trim(COALESCE(u.alarm_time, '')) != ''
                       OR trim(COALESCE(c.default_alarms, '')) != '')
                  AND ((u.deadline >= ? AND u.deadline <= ?) OR u.id IN ({marks}))
                  AND (u.status IS NULL
                       OR u.status NOT IN ('done','completed','cancelled','canceled'))
                ORDER BY u.deadline ASC
                """,
                (look_back, look_ahead, *snoozed_ids),
            )
            return [dict(row) for row in cur.fetchall()]
        except Exception:
            logger.exception("_fetch_alarm_tasks failed")
            return []

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    _parse_offsets = staticmethod(parse_alarm_offsets)

    def _fired_by_older_version(self, key: _AlarmKey, trigger_dt: datetime) -> bool:
        """Rows without an event time count only for the time they actually rang at."""
        fired_at = self._legacy_fired.get(key[:2])
        if fired_at is None:
            return False
        return trigger_dt <= fired_at + timedelta(seconds=2 * _LOOK_AHEAD_SECS)

    # ------------------------------------------------------------------
    # Popup display
    # ------------------------------------------------------------------

    def _show_popup(self, task: dict, deadline_dt: datetime, key: _AlarmKey) -> None:
        from calendar_app.presentation.widgets.alarm_popup import AlarmPopupWindow

        # Guard: do not open a second popup for the same alarm key
        for existing in list(self._active_popups):
            if getattr(existing, "_alarm_key", None) == key and existing.isVisible():
                return

        popup = AlarmPopupWindow(
            task=task,
            deadline_dt=deadline_dt,
            on_open_task=self._open_task,
            parent=None,
        )
        popup.confirmed.connect(lambda tid: self._on_confirmed(tid, key))
        popup.snoozed.connect(lambda tid, mins: self._on_snoozed(tid, key, mins))
        popup.completed.connect(self._on_completed)
        # Offset stacked popups upward
        popup._alarm_key = key  # used by dedup guard above
        # Append before stacking so _stack_popup sees the full list height
        self._active_popups.append(popup)
        call_when_destroyed(popup, _forget_popup, self._active_popups, weakref.ref(popup))
        self._stack_popup(popup)
        popup.show()

    def _stack_popup(self, popup) -> None:
        """Offset new popup above existing ones so they don't overlap."""
        from PyQt6.QtWidgets import QApplication

        screen = QApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        popup.adjustSize()
        margin = 16
        x = geo.right() - popup.width() - margin
        # Stack upward: each open popup takes space
        visible = [p for p in self._active_popups if p.isVisible()]
        offset = sum(p.height() + 8 for p in visible)
        y = geo.bottom() - popup.height() - margin - offset
        popup.move(x, max(geo.top() + margin, y))

    def _on_confirmed(self, task_id: int, key: _AlarmKey) -> None:
        self._confirmed.add(key)
        self._snoozed.pop(key, None)

    def _on_snoozed(self, task_id: int, key: _AlarmKey, minutes: int) -> None:
        from calendar_app.infrastructure.db import db_repository_unified as repo

        until = datetime.now() + timedelta(minutes=minutes)
        self._snoozed[key] = until
        repo.snooze_fired_alarm(*key, until.strftime(_STAMP_FORMAT))

    def _on_completed(self, task_id: int) -> None:
        """Mark task as completed and clear fired history."""
        from calendar_app.application import task_usecases
        from calendar_app.infrastructure.db import db_repository_unified as repo

        if task_usecases.update_task_status(repo, task_id, "completed"):
            repo.delete_fired_alarms_for_task(task_id)
            # Remove from in-memory fired set so it doesn't stay there forever
            to_remove = [k for k in self._fired if k[0] == task_id]
            for k in to_remove:
                self._fired.discard(k)
                self._snoozed.pop(k, None)
            self._app.show_toast(
                t("common.notification", "알림"),
                t("alarm_popup.status_updated", "작업이 완료되었습니다."),
            )

    def _open_task(self, task_id: int) -> None:
        app = self._app
        if hasattr(app, "open_task_dialog"):
            app.open_task_dialog(task_id)
        elif hasattr(app, "edit_task"):
            app.edit_task(task_id)
