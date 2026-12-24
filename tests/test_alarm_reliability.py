# -*- coding: utf-8 -*-
"""Alarms follow a moved event, survive a restart, and use calendar defaults."""

from datetime import datetime, timedelta
import sqlite3
from unittest.mock import patch

from calendar_app.application import task_usecases
from calendar_app.domain.alarm_policy import NO_ALARM, alarm_anchor, effective_alarm
from calendar_app.infrastructure.db import calendar_repo, database_unified
from calendar_app.infrastructure.db import db_repository_unified as repo
from calendar_app.presentation.widgets import alarm_checker
from tests.support import TemporaryDatabaseTestCase

NOW = datetime(2026, 12, 24, 14, 0)


class Checker(alarm_checker.TaskAlarmChecker):
    """Records what would be shown instead of opening a popup."""

    def _show_popup(self, task, deadline_dt, key):
        self.shown.append(key)


class AlarmReliabilityTests(TemporaryDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.now = NOW
        conn = database_unified.db_manager.get_connection()
        conn.execute(
            "INSERT OR IGNORE INTO calendar (id, type, name, color, is_default, is_active, "
            "is_visible) VALUES ('local::기본', 'local', '기본', '#3478C5', 1, 1, 1)"
        )
        conn.commit()
        test = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return test.now

        clock = patch.object(alarm_checker, "datetime", Clock)
        clock.start()
        self.addCleanup(clock.stop)

    def checker(self):
        """A new checker, as after an app start."""
        checker = Checker(None)
        checker.stop()
        checker.shown = []
        return checker

    def add(self, start, alarm="10", **extra):
        return repo.create_unified_task(
            {
                "name": "회의",
                "type": "schedule",
                "deadline": start.strftime("%Y-%m-%d %H:%M:%S"),
                "end_date": (start + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
                "alarm_time": alarm,
                **extra,
            }
        )

    def ring(self, checker, at):
        self.now = at
        checker.shown = []
        checker._do_poll()
        return checker.shown

    def test_moved_event_rings_again_at_the_new_time(self):
        start = NOW + timedelta(minutes=5)
        task_id = self.add(start)
        checker = self.checker()
        self.assertEqual(1, len(self.ring(checker, NOW)))
        self.assertEqual([], self.ring(checker, NOW + timedelta(minutes=1)))

        moved = start + timedelta(days=1)
        repo.update_unified_task(task_id, {"deadline": moved.strftime("%Y-%m-%d %H:%M:%S")})
        expected = [(task_id, 10, moved.strftime("%Y-%m-%d %H:%M"))]
        # Both while the app keeps running and after a restart.
        restarted = self.checker()
        self.assertEqual([], self.ring(checker, NOW + timedelta(minutes=2)))
        self.assertEqual(expected, self.ring(checker, NOW + timedelta(days=1)))
        self.assertEqual(expected, self.ring(restarted, NOW + timedelta(days=1)))
        self.assertEqual([], self.ring(self.checker(), NOW + timedelta(days=1)))

    def test_snooze_survives_a_restart(self):
        self.add(NOW + timedelta(minutes=5))
        checker = self.checker()
        [key] = self.ring(checker, NOW)
        checker._on_snoozed(key[0], key, 10)
        restarted = self.checker()
        self.assertEqual([], self.ring(restarted, NOW + timedelta(minutes=9)))
        self.assertEqual([key], self.ring(restarted, NOW + timedelta(minutes=10)))
        # Ringing ends the snooze for good.
        self.assertEqual([], self.ring(self.checker(), NOW + timedelta(minutes=11)))

    def test_snooze_long_missed_after_the_event_is_dropped(self):
        self.add(NOW + timedelta(minutes=5))
        checker = self.checker()
        [key] = self.ring(checker, NOW)
        checker._on_snoozed(key[0], key, 10)
        self.assertEqual([], self.ring(self.checker(), NOW + timedelta(days=3)))

    def test_all_day_alarms_count_back_from_nine_in_the_morning(self):
        day = datetime(2026, 12, 26)
        self.add(day, "10,60,1440", all_day=1)
        checker = self.checker()
        rang = []
        at = datetime(2026, 12, 25, 0, 0)
        while at < datetime(2026, 12, 26, 12, 0):
            rang += [(at.strftime("%d %H:%M"), key[1]) for key in self.ring(checker, at)]
            at += timedelta(minutes=1)
        self.assertEqual([("25 08:59", 1440), ("26 07:59", 60), ("26 08:49", 10)], rang)

    def test_alarm_recorded_by_an_older_version_does_not_ring_twice(self):
        start = NOW + timedelta(minutes=5)
        task_id = self.add(start)
        conn = database_unified.db_manager.get_connection()
        conn.execute(
            "INSERT INTO fired_alarms (task_id, offset_mins, fired_at) VALUES (?, 10, ?)",
            (task_id, (NOW - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        self.assertEqual([], self.ring(self.checker(), NOW))
        moved = (start + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        repo.update_unified_task(task_id, {"deadline": moved})
        self.assertEqual(1, len(self.ring(self.checker(), NOW + timedelta(days=1))))

    def test_calendar_default_applies_only_without_an_own_choice(self):
        calendar_repo.set_calendar_default_alarms("local::기본", "10")
        start = NOW + timedelta(minutes=5)
        inherits = self.add(start, None, calendar_id="local::기본")
        self.add(start, "1440", calendar_id="local::기본")
        silenced = self.add(start, "10", calendar_id="local::기본")
        task_usecases.clear_task_alarm(repo, silenced)
        self.assertEqual([inherits], [key[0] for key in self.ring(self.checker(), NOW)])

    def test_hidden_calendar_default_stays_silent(self):
        calendar_repo.set_calendar_default_alarms("local::기본", "10")
        calendar_repo.set_calendar_visible("local::기본", False)
        self.add(NOW + timedelta(minutes=5), None, calendar_id="local::기본")
        self.assertEqual([], self.ring(self.checker(), NOW))

    def test_without_a_calendar_default_nothing_new_rings(self):
        self.add(NOW + timedelta(minutes=5), None, calendar_id="local::기본")
        self.assertEqual([], self.ring(self.checker(), NOW))

    def test_older_database_gains_the_columns_and_keeps_its_rows(self):
        database_unified.db_manager.close_all_connections()
        conn = sqlite3.connect(database_unified.DB_PATH)
        conn.execute("DROP TABLE fired_alarms")
        conn.execute(
            "CREATE TABLE fired_alarms (task_id INTEGER NOT NULL, offset_mins INTEGER NOT NULL, "
            "fired_at TEXT DEFAULT (datetime('now', 'localtime')), "
            "PRIMARY KEY (task_id, offset_mins))"
        )
        conn.execute("INSERT INTO fired_alarms (task_id, offset_mins) VALUES (7, 10)")
        conn.execute("ALTER TABLE calendar DROP COLUMN default_alarms")
        conn.commit()
        conn.close()
        database_unified.initialize_unified_database(raise_on_error=True)
        [row] = repo.get_fired_alarms()
        self.assertEqual((7, 10, None), (row["task_id"], row["offset_mins"], row["event_time"]))
        self.assertTrue(calendar_repo.set_calendar_default_alarms("local::기본", "60"))
        self.assertEqual("60", calendar_repo.get_calendar("local::기본")["default_alarms"])


def test_policy_keeps_own_choice_apart_from_the_default():
    assert effective_alarm(None, "10") == "10"
    assert effective_alarm("", "10") == "10"
    assert effective_alarm("60", "10") == "60"
    assert effective_alarm(NO_ALARM, "10") == NO_ALARM
    assert alarm_anchor({"deadline": "2026-12-26"}) == datetime(2026, 12, 26, 9, 0)
    assert alarm_anchor({"deadline": "2026-12-26 00:00:00"}) == datetime(2026, 12, 26)
    assert alarm_anchor({"deadline": "없음"}) is None


class AlarmEditorTests(TemporaryDatabaseTestCase):
    """The schedule editor keeps "follow the calendar" and "no alarm" apart."""

    def setUp(self):
        super().setUp()
        conn = database_unified.db_manager.get_connection()
        conn.execute(
            "INSERT OR IGNORE INTO calendar (id, type, name, color, is_default, is_active, "
            "is_visible, default_alarms) VALUES ('local::기본', 'local', '기본', '#3478C5', 1, 1, 1, "
            "'60,10')"
        )
        conn.commit()

    def edit(self, alarm):
        from calendar_app.presentation.dialogs.modify_task_dialog_unified import (
            UnifiedModifyTaskDialog,
        )

        task_id = repo.create_unified_task(
            {
                "name": "회의",
                "type": "schedule",
                "deadline": "2026-12-24 14:00:00",
                "end_date": "2026-12-24 15:00:00",
                "alarm_time": alarm,
                "calendar_id": "local::기본",
            }
        )
        dialog = UnifiedModifyTaskDialog(task_id)
        self.addCleanup(dialog.close)
        return dialog

    def checked(self, dialog):
        return {mins for mins, check in dialog.alarm_checks.items() if check.isChecked()}

    def test_inherited_alarms_are_shown_and_stay_inherited(self):
        dialog = self.edit(None)
        self.assertEqual({60, 10}, self.checked(dialog))
        self.assertIsNone(dialog._build_task_payload()["alarm_time"])

    def test_clearing_inherited_alarms_turns_them_off_for_the_item(self):
        dialog = self.edit(None)
        for check in dialog.alarm_checks.values():
            check.setChecked(False)
        self.assertEqual(NO_ALARM, dialog._build_task_payload()["alarm_time"])
        self.assertEqual(set(), self.checked(self.edit(NO_ALARM)))

    def test_changing_inherited_alarms_stores_an_own_choice(self):
        dialog = self.edit(None)
        dialog.alarm_checks[60].setChecked(False)
        self.assertEqual("10", dialog._build_task_payload()["alarm_time"])


def test_calendar_manager_saves_the_default_alarms(monkeypatch):
    from types import SimpleNamespace

    from calendar_app.presentation.dialogs import calendar_manager_page as page_module

    saved = []
    monkeypatch.setattr(
        page_module.calendar_repo,
        "set_calendar_default_alarms",
        lambda *args: saved.append(args) or True,
    )
    checks = {
        mins: SimpleNamespace(isChecked=lambda m=mins: m in {10, 1440}) for mins in (1440, 60, 10)
    }
    page = SimpleNamespace(
        current=lambda: {"id": "gcal::a"}, alarm_checks=checks, _changed=saved.append
    )
    page_module.CalendarManagerPage._default_alarms.__wrapped__(page, True)
    assert saved == [("gcal::a", "1440,10"), True]
