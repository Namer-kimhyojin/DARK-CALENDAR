# -*- coding: utf-8 -*-
"""Online meetings: finding the join link, storing it, and opening it."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from PyQt6.QtWidgets import QLabel, QToolButton
import pytest

from calendar_app.domain.meeting_links import meeting_url_for, safe_meeting_url
from calendar_app.infrastructure.db import database_unified
from calendar_app.infrastructure.db import db_repository_unified as repo
from calendar_app.infrastructure.google_sync import common, engine, service
from calendar_app.infrastructure.outlook_sync import conversion
from calendar_app.presentation.widgets import alarm_popup, web_links
from calendar_app.presentation.widgets.ui_components import DraggableTaskButton
from tests.support import TemporaryDatabaseTestCase

MEET = "https://meet.google.com/abc-defg-hij"


@pytest.mark.parametrize(
    "text,url",
    [
        (f"참여: {MEET}", MEET),
        (f"{MEET}에서 만나요", MEET),
        (f"({MEET}).", MEET),
        (f'<a href="{MEET}?hs=1&amp;x=2">참여</a>', f"{MEET}?hs=1&x=2"),
        ("https://us02web.zoom.us/j/123?pwd=a.b", "https://us02web.zoom.us/j/123?pwd=a.b"),
        (
            "https://teams.microsoft.com/l/meetup-join/19%3ameeting/0?context=%7b%7d",
            "https://teams.microsoft.com/l/meetup-join/19%3ameeting/0?context=%7b%7d",
        ),
        ("https://acme.webex.com/meet/kim", "https://acme.webex.com/meet/kim"),
        ("https://support.zoom.us/hc/ko", None),
        ("https://zoom.us/download", None),
        ("http://meet.google.com/abc-defg-hij", None),
        ("https://meet.google.com.evil.example/abc-defg-hij", None),
        ("https://meet.google.com@evil.example/abc-defg-hij", None),
        ("https://notzoom.us/j/1", None),
        ("https://example.com/report", None),
        ("회의실 3", None),
        (None, None),
    ],
)
def test_only_real_meeting_links_in_text_are_used(text, url):
    assert meeting_url_for({"description": text}) == url
    assert meeting_url_for({"location": text}) == url


def test_the_link_reported_by_the_service_goes_first():
    own = "https://video.company.example/room/7"
    assert meeting_url_for({"meeting_url": own, "description": MEET}) == own
    for bad in ("javascript:alert(1)", "file:///c:/a.exe", "http://a.example", "https://", "x"):
        assert safe_meeting_url(bad) is None
        assert meeting_url_for({"meeting_url": bad, "description": MEET}) == MEET


def test_google_event_link():
    zoom = "https://us02web.zoom.us/j/1"
    entries = [
        {"entryPointType": "phone", "uri": "tel:+82"},
        {"entryPointType": "video", "uri": zoom},
    ]
    assert service._event_meeting_url({"hangoutLink": MEET}) == MEET
    assert service._event_meeting_url({"conferenceData": {"entryPoints": entries}}) == zoom
    assert service._event_meeting_url({}) is None
    assert service._event_meeting_url({"conferenceData": "x", "hangoutLink": 3}) is None


def test_outlook_event_link():
    teams = "https://teams.microsoft.com/l/meetup-join/1"
    assert conversion.meeting_url({"onlineMeeting": {"joinUrl": teams}}) == teams
    assert conversion.meeting_url({"onlineMeeting": None, "onlineMeetingUrl": teams}) == teams
    assert conversion.meeting_url({}) is None


def test_existing_google_events_are_read_in_full_only_once():
    data = {"gcal_sync_token::a": "t", "gcal_sync_token_fails::a": 1, "theme": "dark"}
    settings = SimpleNamespace(
        allKeys=lambda: list(data),
        remove=data.pop,
        value=data.get,
        setValue=data.__setitem__,
    )
    common.fetch_google_meeting_links_once(settings)
    assert data == {"theme": "dark", "gcal_meeting_links_requested": "true"}
    data["gcal_sync_token::a"] = "new"
    common.fetch_google_meeting_links_once(settings)
    assert data["gcal_sync_token::a"] == "new"


def test_links_in_text_become_clickable_and_everything_else_is_escaped():
    html = web_links.linkify("<b>A&B</b>\nhttps://a.example/x?y=1&z=2 끝", "#123456")
    assert "&lt;b&gt;A&amp;B&lt;/b&gt;<br>" in html
    assert 'href="https://a.example/x?y=1&amp;z=2"' in html
    assert html.endswith("</a> 끝")
    assert web_links.linkify("링크 없음 <b>", "#123456") is None


def test_only_web_links_are_opened():
    with patch.object(web_links.QDesktopServices, "openUrl", return_value=True) as opened:
        assert web_links.open_web_link(MEET)
        for bad in ("file:///c:/windows/a.exe", "ms-settings:x", "javascript:1", ""):
            assert not web_links.open_web_link(bad)
    assert opened.call_count == 1


class MeetingSurfaceTests(TemporaryDatabaseTestCase):
    def add(self, **extra):
        return repo.create_unified_task(
            {
                "name": "회의",
                "type": "schedule",
                "deadline": "2026-12-24 14:00:00",
                "end_date": "2026-12-24 15:00:00",
                **extra,
            }
        )

    def test_google_pull_stores_and_clears_the_link(self):
        task_id = self.add()
        conn = database_unified.db_manager.get_connection()
        engine._save_event_extra_fields(
            conn, task_id, SimpleNamespace(meeting_url=MEET), None, None
        )
        self.assertEqual(MEET, repo.get_unified_task(task_id)["meeting_url"])
        engine._save_event_extra_fields(
            conn, task_id, SimpleNamespace(meeting_url=None), None, None
        )
        self.assertIsNone(repo.get_unified_task(task_id)["meeting_url"])

    def test_detail_card_has_a_join_button_and_clickable_links(self):
        task_id = self.add(description=f"자료 https://a.example/doc\n{MEET}")
        card = DraggableTaskButton(task_id, "회의")
        self.addCleanup(card.deleteLater)
        card._render_info_items()
        labels = [
            w
            for w in card.detail_container.findChildren(QLabel)
            if "https://a.example/" in w.text()
        ]
        buttons = card.detail_container.findChildren(QToolButton, "detailJoinMeeting")
        with patch.object(web_links.QDesktopServices, "openUrl", return_value=True) as opened:
            [button] = buttons
            button.click()
            [label] = labels
            label.linkActivated.emit("https://a.example/doc")
        urls = [call.args[0].toString() for call in opened.call_args_list]
        self.assertEqual([MEET, "https://a.example/doc"], urls)

    def test_detail_card_without_a_meeting_has_no_button(self):
        card = DraggableTaskButton(self.add(description="회의실 3"), "회의")
        self.addCleanup(card.deleteLater)
        card._render_info_items()
        self.assertEqual([], card.detail_container.findChildren(QToolButton, "detailJoinMeeting"))

    def popup(self, **task):
        popup = alarm_popup.AlarmPopupWindow(
            task={"id": 1, "name": "회의", **task},
            deadline_dt=datetime.now() + timedelta(minutes=10),
        )
        self.addCleanup(popup.deleteLater)
        return popup

    def test_alarm_popup_joins_and_confirms(self):
        popup = self.popup(meeting_url=MEET)
        confirmed = []
        popup.confirmed.connect(confirmed.append)
        with patch.object(web_links.QDesktopServices, "openUrl", return_value=False):
            popup._join_btn.click()
        self.assertEqual([], confirmed)
        with patch.object(web_links.QDesktopServices, "openUrl", return_value=True):
            popup._join_btn.click()
        self.assertEqual([1], confirmed)

    def test_all_day_alarm_popup_has_no_countdown(self):
        self.assertEqual("종일", self.popup(all_day=1)._time_label.text())

    def test_alarm_popup_without_a_meeting_has_no_button(self):
        self.assertIsNone(self.popup()._join_btn)
