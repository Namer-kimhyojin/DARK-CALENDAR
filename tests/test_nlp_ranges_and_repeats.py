# -*- coding: utf-8 -*-
"""Quick add: time ranges, durations, relative dates, day ranges and repeats."""

from datetime import datetime

import pytest

from calendar_app.infrastructure.nlp import nlp_engine


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 24, 10, 20, 30)  # Thursday

    monkeypatch.setattr(nlp_engine, "datetime", Clock)


def parse(text):
    return nlp_engine.parse_nlp_task(text)


@pytest.mark.parametrize(
    "text,start,end",
    [
        ("내일 오후 3시~5시 회의", "15:00", "17:00"),
        ("내일 오후 3시 ~ 오후 5시 회의", "15:00", "17:00"),
        ("내일 오후 3~5시 회의", "15:00", "17:00"),
        ("내일 오후 3시부터 5시까지 회의", "15:00", "17:00"),
        ("내일 오후 3시 30분~5시 반 회의", "15:30", "17:30"),
        ("내일 오전 11시~1시 회의", "11:00", "13:00"),
        ("내일 10시~2시 회의", "10:00", "14:00"),
        ("내일 14시-16시 회의", "14:00", "16:00"),
        ("내일 14:00-16:30 회의", "14:00", "16:30"),
        ("tomorrow 회의 3pm-5pm", "15:00", "17:00"),
        ("tomorrow 회의 3-5pm", "15:00", "17:00"),
        ("tomorrow 회의 10-2pm", "10:00", "14:00"),
        ("tomorrow 회의 3pm to 5pm", "15:00", "17:00"),
        ("내일 오후 3시부터 2시간 회의", "15:00", "17:00"),
        ("내일 오후 3시 1시간 반 회의", "15:00", "16:30"),
        ("내일 오후 3시 회의 2시간 동안", "15:00", "17:00"),
        ("내일 오후 3시부터 30분 회의", "15:00", "15:30"),
        ("내일 오후 3시 회의 90분간", "15:00", "16:30"),
        ("tomorrow 회의 at 3pm for 2 hours", "15:00", "17:00"),
        ("tomorrow 회의 at 3pm for 45 minutes", "15:00", "15:45"),
    ],
)
def test_an_end_time_is_read_and_leaves_the_title(text, start, end):
    assert parse(text) == {
        "title": "회의",
        "date": "2026-12-25",
        "time": start,
        "end_date": "2026-12-25",
        "end_time": end,
    }


def test_an_end_after_midnight_is_the_next_day():
    result = parse("내일 밤 11시~새벽 1시 배포")
    assert (result["time"], result["end_date"], result["end_time"]) == (
        "23:00",
        "2026-12-26",
        "01:00",
    )


@pytest.mark.parametrize(
    "text,title,date",
    [
        ("3일 뒤 병원", "병원", "2026-12-27"),
        ("3일후 병원", "병원", "2026-12-27"),
        ("이틀 뒤에 병원", "병원", "2026-12-26"),
        ("일주일 뒤 병원", "병원", "2026-12-31"),
        ("2주 뒤 병원", "병원", "2027-01-07"),
        ("한 달 뒤 병원", "병원", "2027-01-24"),
        ("2개월 뒤 병원", "병원", "2027-02-24"),
        ("checkup in 3 days", "checkup", "2026-12-27"),
        ("checkup 2 weeks later", "checkup", "2027-01-07"),
        ("3일 뒤 12/25 결산 확인", "12/25 결산 확인", "2026-12-27"),
    ],
)
def test_relative_dates(text, title, date):
    assert parse(text) == {"title": title, "date": date, "time": None}


@pytest.mark.parametrize(
    "text,title,date,time",
    [
        ("30분 뒤 전화", "전화", "2026-12-24", "10:50"),
        ("2시간 뒤 전화", "전화", "2026-12-24", "12:20"),
        ("call in 30 minutes", "call", "2026-12-24", "10:50"),
        ("20시간 뒤 전화", "전화", "2026-12-25", "06:20"),
        ("3일 뒤 오후 2시 병원", "병원", "2026-12-27", "14:00"),
        ("내일 오후 3시 반 회의", "회의", "2026-12-25", "15:30"),
        ("내일 오후 3시에 회의", "회의", "2026-12-25", "15:00"),
        ("내일 오후 3시까지 제출", "제출", "2026-12-25", "15:00"),
    ],
)
def test_relative_times_and_particles(text, title, date, time):
    assert parse(text) == {"title": title, "date": date, "time": time}


@pytest.mark.parametrize(
    "text,first,last",
    [
        ("12월 30일~1월 2일 휴가", "2026-12-30", "2027-01-02"),
        ("12월 30일부터 1월 2일까지 휴가", "2026-12-30", "2027-01-02"),
        ("12월 28일~30일 휴가", "2026-12-28", "2026-12-30"),
        ("12/30~1/2 휴가", "2026-12-30", "2027-01-02"),
        ("12/20~12/26 휴가", "2026-12-20", "2026-12-26"),  # Under way
        ("1/5~1/7 휴가", "2027-01-05", "2027-01-07"),
        ("월~수요일 휴가", "2026-12-28", "2026-12-30"),
        ("다음주 월요일부터 수요일까지 휴가", "2026-12-28", "2026-12-30"),
        ("내일부터 3일간 휴가", "2026-12-25", "2026-12-27"),
    ],
)
def test_day_ranges_are_all_day(text, first, last):
    assert parse(text) == {
        "title": "휴가",
        "date": first,
        "time": None,
        "end_date": last,
        "all_day": True,
    }


@pytest.mark.parametrize(
    "text,title,first,cycle,rule",
    [
        ("매주 월요일 회의", "회의", "2026-12-28", "weekly", "mode=weekly;weekday=0"),
        ("매주 목요일 회의", "회의", "2026-12-24", "weekly", "mode=weekly;weekday=3"),
        ("월요일마다 회의", "회의", "2026-12-28", "weekly", "mode=weekly;weekday=0"),
        ("매주 회의", "회의", "2026-12-24", "weekly", "mode=weekly;weekday=3"),
        ("every Monday review", "review", "2026-12-28", "weekly", "mode=weekly;weekday=0"),
        ("review every wednesday", "review", "2026-12-30", "weekly", "mode=weekly;weekday=2"),
        ("매월 25일 정산", "정산", "2026-12-25", "monthly", "mode=day_of_month;slot=1;day=25"),
        ("매월 5일 정산", "정산", "2027-01-05", "monthly", "mode=day_of_month;slot=1;day=5"),
        ("매달 말일 정산", "정산", "2026-12-31", "monthly", "mode=day_of_month;slot=1;day=last"),
        ("매년 3월 1일 점검", "점검", "2027-03-01", "yearly", "mode=day_of_month;slot=3;day=1"),
    ],
)
def test_repeats(text, title, first, cycle, rule):
    assert parse(text) == {
        "title": title,
        "date": first,
        "time": None,
        "repeat": {"cycle_type": cycle, "recurrence": rule},
    }


@pytest.mark.parametrize(
    "text",
    [
        "3~5명 인터뷰",
        "2-3안 비교",
        "3시간 집중 작업",
        "30분 산책",
        "3일간 워크숍",
        "매일경제 구독 해지",
        "후기 3일 후기",
        "99월 99일~1월 2일 자료",
        "A안~B안 비교",
    ],
)
def test_ordinary_wording_is_left_alone(text):
    assert parse(text) == {"title": text, "date": "2026-12-24", "time": None}


def test_several_weekdays_are_not_reduced_to_one_repeat():
    assert "repeat" not in parse("매주 월, 수요일 운동")


def test_an_invalid_end_stays_visible():
    result = parse("내일 오후 3시~25시 회의")
    assert "end_time" not in result
    assert "25시" in result["title"]
