# -*- coding: utf-8 -*-
import calendar
from datetime import date, datetime, time, timedelta
import re

_KR_MERIDIEM = "오전|오후|저녁|밤|아침|새벽"
_PM_MARKERS = {"오후", "저녁", "밤", "pm"}
_AM_MARKERS = {"오전", "아침", "새벽", "밤", "am"}

# After 시, a bare minute must end before the next word; "반" is half past.
_KR_MINUTE = r"(?:\s*(반)(?!\w)|\s*(\d+)(?:분(?!기)|(?!\w)))?"
_TIME_PATTERNS = (
    (
        "kr_meridiem",
        re.compile(rf"({_KR_MERIDIEM})\s*(\d+)(?::(?:\s*(\d+)분?)?|시(?!간){_KR_MINUTE})"),
    ),
    ("en_meridiem", re.compile(r"\b(\d+)(?::(\d+))?\s*(am|pm)\b", re.IGNORECASE)),
    # "3시간" is a duration, not 3 o'clock.
    ("kr_clock", re.compile(r"(?<!\d)(\d+)시(?!간)(?:\s*(반)(?!\w)|\s*(\d+)분)?")),
    ("clock", re.compile(r"\b(\d+):(\d{2})\b")),
)

# "오후 3시~5시", "3시부터 5시까지", "3-5pm". Only the end must look like a clock time.
_RANGE_SEPARATOR = r"\s*(?:~|〜|-|–|—|부터|에서|\bto\b)\s*"
_RANGE_TIME = (
    rf"(?:({_KR_MERIDIEM})\s*)?(\d{{1,2}})"
    r"(?::(\d{2})(?!\d)|시(?!간)(?:\s*(반)(?!\w)|\s*(\d{1,2})분)?)?\s*(am\b|pm\b)?"
)
_TIME_RANGE_PATTERN = re.compile(
    rf"(?<![\d:./-]){_RANGE_TIME}{_RANGE_SEPARATOR}{_RANGE_TIME}(?!\s*\d|[~:])(?:까지)?",
    re.IGNORECASE,
)

# Marks where a time was removed, so words that belong to it can be found.
_TIME_MARK = "\x00"
_KR_HOURS = r"(\d{1,2})\s*시간(?:\s*(반)(?!\w)|\s*(\d{1,2})분)?"
_DURATION_PATTERNS = (
    # "3시부터 2시간", "3시 1시간 반": directly after the start time.
    re.compile(rf"{_TIME_MARK}\s*(?:부터\s*)?{_KR_HOURS}(?:\s*(?:동안|짜리))?(?!\w)"),
    re.compile(rf"{_TIME_MARK}\s*부터\s*()()(\d{{1,3}})\s*분(?:\s*(?:동안|간))?(?!\w)"),
    re.compile(rf"(?<!\w){_KR_HOURS}\s*동안(?!\w)"),
    re.compile(r"(?<!\w)()()(\d{1,3})\s*분\s*(?:동안|간)(?!\w)"),
    re.compile(
        r"\bfor\s+(\d{1,2})()\s*(?:hours?|hrs?|h)\b(?:\s*(\d{1,2})\s*m(?:in(?:ute)?s?)?\b)?", re.I
    ),
    re.compile(r"\bfor\s+()()(\d{1,3})\s*(?:minutes?|mins?|m)\b", re.I),
)


def _clock_minutes(marker, hour, minute):
    """Minutes since midnight, or None unless the whole expression is a valid time."""
    minute = minute or "0"
    # Length checks also bound integer conversion for exceptionally long input.
    if len(hour) > 2 or len(minute) > 2:
        return None
    h, m = int(hour), int(minute)
    if not 0 <= m < 60 or not (1 <= h <= 12 if marker else 0 <= h < 24):
        return None
    if marker in _PM_MARKERS and h < 12:
        h += 12
    elif marker in _AM_MARKERS and h == 12:
        h = 0
    return h * 60 + m


def _extract_time_range(title):
    """Return (title, start, end) in minutes; an end past midnight exceeds 1440."""
    for match in _TIME_RANGE_PATTERN.finditer(title):
        groups = match.groups()
        (kr1, h1, colon1, half1, min1, en1), (kr2, h2, colon2, half2, min2, en2) = (
            groups[:6],
            groups[6:],
        )
        end_text = match.group(0)[match.start(8) - match.start() :]
        if not (colon2 or en2 or end_text[len(h2) :].lstrip().startswith("시")):
            continue
        marker1 = kr1 or (en1 and en1.lower())
        marker2 = kr2 or (en2 and en2.lower())
        minute1 = "30" if half1 else colon1 or min1
        minute2 = "30" if half2 else colon2 or min2
        if marker1 is None and en2 and int(h1) <= 12:
            # "3-5pm" is afternoon at both ends, "10-2pm" starts in the morning.
            end = _clock_minutes(marker2, h2, minute2)
            start = _clock_minutes("pm", h1, minute1)
            if start is not None and end is not None and start >= end:
                start = _clock_minutes("am", h1, minute1)
        else:
            start = _clock_minutes(marker1, h1, minute1)
            end = _clock_minutes(marker2, h2, minute2)
        if start is None or end is None:
            continue
        if marker2 is None and end <= start and int(h2) <= 12:
            # "오후 3시~5시", "오전 11시~1시": the next time the clock shows it.
            end = end % 720 + (720 if end % 720 + 720 > start else 1440)
        elif end <= start:
            end += 1440
        return title[: match.start()] + _TIME_MARK + title[match.end() :], start, end
    return title, None, None


def _extract_time(title):
    """Replace the first clock time with a mark and return it in minutes."""
    candidates = [
        (match.start(), priority, kind, match)
        for priority, (kind, pattern) in enumerate(_TIME_PATTERNS)
        if (match := pattern.search(title)) is not None
    ]
    if not candidates:
        return title, None
    _, _, kind, match = min(candidates, key=lambda item: item[:2])
    marker = half = None
    if kind == "kr_meridiem":
        marker, hour, colon_minute, half, hour_marker_minute = match.groups()
        minute = colon_minute or hour_marker_minute
    elif kind == "en_meridiem":
        hour, minute, marker = match.groups()
        marker = marker.lower()
    elif kind == "kr_clock":
        hour, half, minute = match.groups()
    else:
        hour, minute = match.groups()
    # Validate the entire token before removing it, including malformed clocks.
    start = _clock_minutes(marker, hour, "30" if half else minute)
    if start is None:
        return title, None
    return title[: match.start()] + _TIME_MARK + title[match.end() :], start


def _extract_duration(title):
    """How long the event lasts, for text whose start time is already marked."""
    for pattern in _DURATION_PATTERNS:
        match = pattern.search(title)
        if match is None:
            continue
        hours, half, minutes = match.groups()
        total = int(hours or 0) * 60 + (30 if half else int(minutes or 0))
        if total:
            return title[: match.start()] + _TIME_MARK + title[match.end() :], total
    return title, None


def _clock_text(minutes):
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}"


# Korean words take particles ("내일은", "내일까지"), so \b never sees their end.
_KR_PARTICLE = r"(?:에는|에도|까지|부터|은|는|에|엔|도|의)?"
_MONTH_DAY_PATTERNS = (
    re.compile(r"(?<![\d/.])(\d{1,2})월\s*(\d{1,2})일?(?!\d)" + _KR_PARTICLE + r"(?!\w)"),
    # Numeric dates must end the token: "3.5km" is a distance, not March 5.
    re.compile(
        r"(?<![\d/.])(\d{1,2})[/.](\d{1,2})일?(?![/.]?\d)" + _KR_PARTICLE + r"(?=$|[\s,.)\]!?])"
    ),
)


_KR_COUNT_WORDS = {
    "하루": 1,
    "이틀": 2,
    "사흘": 3,
    "나흘": 4,
    "일주일": 7,
    "열흘": 10,
    "보름": 15,
}
# "3일 뒤", "2주 후", "한 달 뒤", "in 3 days", "2 weeks later"
_KR_AFTER_PATTERN = re.compile(
    rf"(?<!\w)(?:(\d{{1,3}})\s*(일|주일|주|개월|달)|({'|'.join(_KR_COUNT_WORDS)})|(한\s*달))"
    rf"\s*(?:뒤|후){_KR_PARTICLE}(?!\w)"
)
_EN_AFTER_PATTERN = re.compile(
    r"\bin\s+(\d{1,3})\s+(day|week|month)s?\b|\b(\d{1,3})\s+(day|week|month)s?\s+later\b",
    re.IGNORECASE,
)
# "30분 뒤", "2시간 후", "in 30 minutes"
_KR_SOON_PATTERN = re.compile(
    rf"(?<!\w)(?:{_KR_HOURS}|()()(\d{{1,3}})\s*분)\s*(?:뒤|후){_KR_PARTICLE}(?!\w)"
)
_EN_SOON_PATTERN = re.compile(
    r"\bin\s+(?:(\d{1,2})\s*(?:hours?|hrs?)|(\d{1,3})\s*(?:minutes?|mins?))\b", re.IGNORECASE
)

_RANGE_DAY = r"(?:(\d{1,2})월\s*(\d{1,2})일?|(\d{1,2})[/.](\d{1,2}))"
_DAY_RANGE_PATTERN = re.compile(
    rf"(?<![\d/.]){_RANGE_DAY}\s*(?:~|〜|-|–|—|부터)\s*(?:{_RANGE_DAY}|(\d{{1,2}})일)"
    r"(?![/.:]?\d|간)(?:까지)?(?!\w)"
)
_WEEKDAY_RANGE_PATTERN = re.compile(
    r"(?:(이번\s*주|다음\s*주)\s*)?(?<![가-힣])([월화수목금토일])(?:요일)?"
    r"\s*(?:~|〜|-|–|—|부터)\s*([월화수목금토일])요일(?:까지)?(?!\w)"
)
_DAY_COUNT_PATTERN = re.compile(r"(?<!\w)(\d{1,2})\s*일\s*(?:간|동안)(?!\w)")

_KR_WEEKDAYS = "월화수목금토일"
_EN_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKLY_PATTERNS = (
    # The routine rule holds one weekday, so "매주 월, 수요일" is left as typed.
    re.compile(r"(?<!\w)매주\s*(?:([월화수목금토일])요일)(?:마다)?(?:에)?(?!\w)"),
    re.compile(r"(?<!\w)([월화수목금토일])요일마다(?!\w)"),
    re.compile(
        r"\bevery\s+(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b",
        re.IGNORECASE,
    ),
)
_EVERY_WEEK_PATTERN = re.compile(
    r"(?<!\w)매주(?!\s*[월화수목금토일]\s*[,/·])(?!\w)|\bevery\s+week\b", re.IGNORECASE
)
_MONTHLY_PATTERN = re.compile(
    r"(?<!\w)매(?:월|달)\s*(?:(\d{1,2})일|(말일|마지막\s*날))(?:마다|에)?(?!\w)"
)
_YEARLY_PATTERN = re.compile(r"(?<!\w)매년\s*(\d{1,2})월\s*(\d{1,2})일(?:마다|에)?(?!\w)")


def _remove(title, match):
    return title[: match.start()] + title[match.end() :]


def _add_months(day, months):
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def _extract_repeat(title, today):
    """Return (title, first date, repeat rule) for "매주 월요일" and similar text."""
    for pattern in _WEEKLY_PATTERNS:
        match = pattern.search(title)
        if match:
            word = match.group(1).lower()
            weekday = _KR_WEEKDAYS.find(word) if word in _KR_WEEKDAYS else _EN_WEEKDAYS.index(word)
            first = today + timedelta(days=(weekday - today.weekday()) % 7)
            return _remove(title, match), first, _weekly(weekday)
    match = _EVERY_WEEK_PATTERN.search(title)
    if match:
        return _remove(title, match), today, _weekly(today.weekday())
    match = _MONTHLY_PATTERN.search(title)
    if match and (match.group(2) or 1 <= int(match.group(1)) <= 31):
        day = "last" if match.group(2) else int(match.group(1))
        first = _month_day(today, day)
        if first < today:
            first = _month_day(_add_months(today.replace(day=1), 1), day)
        rule = {"cycle_type": "monthly", "recurrence": f"mode=day_of_month;slot=1;day={day}"}
        return _remove(title, match), first, rule
    match = _YEARLY_PATTERN.search(title)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        # 2028 is a leap year, so February 29 counts as a real day.
        if 1 <= month <= 12 and 1 <= day <= calendar.monthrange(2028, month)[1]:
            first = _month_day(today.replace(month=month, day=1), day)
            if first < today:
                first = _month_day(date(today.year + 1, month, 1), day)
            rule = f"mode=day_of_month;slot={month};day={day}"
            return _remove(title, match), first, {"cycle_type": "yearly", "recurrence": rule}
    return title, None, None


def _weekly(weekday):
    return {"cycle_type": "weekly", "recurrence": f"mode=weekly;weekday={weekday}"}


def _month_day(day, wanted):
    last = calendar.monthrange(day.year, day.month)[1]
    return day.replace(day=last if wanted == "last" else min(wanted, last))


def _extract_soon(title, now):
    """ "30분 뒤": a moment counted from now, to the minute."""
    match = _KR_SOON_PATTERN.search(title)
    if match:
        hours, half, minutes, _, _, only_minutes = match.groups()
        total = int(hours or 0) * 60 + (30 if half else int(minutes or only_minutes or 0))
    else:
        match = _EN_SOON_PATTERN.search(title)
        if not match:
            return title, None
        total = int(match.group(1) or 0) * 60 + int(match.group(2) or 0)
    moment = datetime.combine(now.date(), time(now.hour, now.minute)) + timedelta(minutes=total)
    return title[: match.start()] + _TIME_MARK + title[match.end() :], moment


def _extract_days_after(title, today):
    match = _KR_AFTER_PATTERN.search(title)
    if match:
        count, unit, word, month = match.groups()
        if month:
            count, unit = 1, "달"
        elif word:
            count, unit = _KR_COUNT_WORDS[word], "일"
    else:
        match = _EN_AFTER_PATTERN.search(title)
        if not match:
            return title, None
        count = match.group(1) or match.group(3)
        unit = (match.group(2) or match.group(4)).lower()
    count = int(count)
    if unit in {"개월", "달", "month"}:
        target = _add_months(today, count)
    else:
        target = today + timedelta(days=count * (7 if unit in {"주", "주일", "week"} else 1))
    return _remove(title, match), target


def _extract_day_range(title, today):
    """Return (title, first day, last day) for "12월 30일~1월 2일" or "월~수요일"."""
    match = _DAY_RANGE_PATTERN.search(title)
    if match:
        numbers = [int(value) if value else None for value in match.groups()]
        month1, day1 = numbers[0] or numbers[2], numbers[1] or numbers[3]
        month2, day2 = numbers[4] or numbers[6], numbers[5] or numbers[7]
        if numbers[8]:
            month2, day2 = month1, numbers[8]
        try:
            first = date(today.year, month1, day1)
            last = date(today.year + ((month2, day2) < (month1, day1)), month2, day2)
            if numbers[8] and last.year != first.year:
                return title, None, None  # "30일~2일" within one month
            if last < today:
                first, last = first.replace(year=first.year + 1), last.replace(year=last.year + 1)
        except (TypeError, ValueError):
            return title, None, None
        return _remove(title, match), first, last
    match = _WEEKDAY_RANGE_PATTERN.search(title)
    if match:
        prefix, start_word, end_word = match.groups()
        weekday = _KR_WEEKDAYS.index(start_word)
        ahead = weekday - today.weekday()
        if prefix and prefix.replace(" ", "") == "다음주" or not prefix and ahead <= 0:
            ahead += 7
        first = today + timedelta(days=ahead)
        last = first + timedelta(days=(_KR_WEEKDAYS.index(end_word) - weekday) % 7)
        return _remove(title, match), first, last
    return title, None, None


def _relative_date_pattern(keyword: str) -> str:
    if keyword.isascii():
        return rf"\b{keyword}\b"
    return rf"(?<!\w){keyword}{_KR_PARTICLE}(?!\w)"


def _extract_single_date(title, now):
    """Return (title, date, found) for one plain date such as "내일" or "12/25"."""
    target_date = now.date()
    date_found = False

    # Relative dates (KR/EN)
    rel_dates = {
        "그저께": -2,
        "어제": -1,
        "오늘": 0,
        "내일": 1,
        "모레": 2,
        "글피": 3,
        "yesterday": -1,
        "today": 0,
        "tomorrow": 1,
        "day after tomorrow": 2,
    }
    for kw, offset in sorted(rel_dates.items(), key=lambda item: len(item[0]), reverse=True):
        pattern = _relative_date_pattern(kw)
        if re.search(pattern, title.lower()):
            target_date = (now + timedelta(days=offset)).date()
            # Case-insensitive replacement
            title = re.sub(pattern, "", title, flags=re.IGNORECASE).strip()
            date_found = True
            break

    # Weekdays (KR)
    kr_weekdays = ["월", "화", "수", "목", "금", "토", "일"]
    kr_weekday_map = {w: i for i, w in enumerate(kr_weekdays)}

    # Require the full "요일": "수요조사" is not Wednesday.
    weekday_match = re.search(
        r"(?:(이번\s*주|다음\s*주)\s*)?(?:(?<!\w)|(?<=주))([월화수목금토일])요일"
        + _KR_PARTICLE
        + r"(?!\w)",
        title,
    )
    if weekday_match:
        prefix = weekday_match.group(1)
        wd_str = weekday_match.group(2)
        target_wd = kr_weekday_map[wd_str]
        current_wd = now.weekday()

        days_ahead = target_wd - current_wd
        if prefix and prefix.replace(" ", "") == "다음주" or not prefix and days_ahead <= 0:
            days_ahead += 7
        target_date = (now + timedelta(days=days_ahead)).date()
        title = title.replace(weekday_match.group(0), "").strip()
        date_found = True

    # Weekdays (EN)
    en_weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    en_weekday_short = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    en_weekday_map = {w: i for i, w in enumerate(en_weekdays)}
    en_weekday_map.update({w: i for i, w in enumerate(en_weekday_short)})

    wd_en_regex = r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b"
    wd_en_match = re.search(wd_en_regex, title.lower())
    if wd_en_match:
        prefix = wd_en_match.group(1)
        wd_str = wd_en_match.group(2)
        target_wd = en_weekday_map[wd_str]
        current_wd = now.weekday()
        days_ahead = target_wd - current_wd
        if prefix and "next" in prefix or days_ahead <= 0:
            days_ahead += 7
        target_date = (now + timedelta(days=days_ahead)).date()
        title = re.sub(wd_en_regex, "", title, flags=re.IGNORECASE).strip()
        date_found = True

    # Month/Day (MM/DD or MM월 DD일 or Month DD)
    # Preserve malformed or longer numeric dates instead of consuming a fragment.
    md_match = next(
        (match for pattern in _MONTH_DAY_PATTERNS if (match := pattern.search(title))), None
    )
    if md_match:
        m = int(md_match.group(1))
        d = int(md_match.group(2))
        try:
            candidate_date = datetime(now.year, m, d).date()
            if (
                candidate_date < now.date() and not date_found
            ):  # If date is passed, assume next year
                candidate_date = datetime(now.year + 1, m, d).date()
            target_date = candidate_date
            title = title.replace(md_match.group(0), "").strip()
            date_found = True
        except ValueError:
            pass

    return title, target_date, date_found


def parse_nlp_task(text: str):
    """
    Parses natural language text into task components.
    Supported (KR/EN):
    - "내일 3시 회의", "Tomorrow meeting at 3pm"
    - "오후 4:30 운동", "4:30 PM working out"
    - "목요일 점심 약속", "Lunch on Thursday"
    - "오후 3시~5시 회의", "3시부터 2시간 회의", "3-5pm review"
    - "3일 뒤 병원", "30분 뒤 전화", "in 2 weeks"
    - "12월 30일~1월 2일 휴가", "내일부터 3일간 출장"
    - "매주 월요일 회의", "매월 25일 정산", "every Monday"

    ``title``, ``date`` and ``time`` are always present. ``end_date`` and ``end_time``
    are added when the text gives an end, ``all_day`` for a range of whole days, and
    ``repeat`` (``cycle_type``, ``recurrence``) when it repeats.

    The title is empty when only a date or time was given; callers show their
    translated "Untitled" text instead of a language-specific default from here.
    """
    now = datetime.now()
    target_date = now.date()
    start = end = end_date = None
    title = re.sub(r"\s+", " ", text.replace(_TIME_MARK, "").strip())

    # 1. Date Extraction. Longer expressions go first so that no part of them is
    # taken for a single date or time.
    title, first, repeat = _extract_repeat(title, target_date)
    if repeat is None:
        title, moment = _extract_soon(title, now)
        if moment is not None:
            first, start = moment.date(), moment.hour * 60 + moment.minute
        else:
            title, first, end_date = _extract_day_range(title, target_date)
        if first is None:
            title, first = _extract_days_after(title, target_date)
    date_found = first is not None
    target_date = first or target_date

    # Once an expression above set the date, any other date is part of the title.
    if first is None:
        title, target_date, date_found = _extract_single_date(title, now)

    # 2. Time extraction preserves invalid input for the user to correct.
    if start is None:
        title, start, end = _extract_time_range(title)
    if start is None:
        title, start = _extract_time(title)
    if start is not None and end is None:
        title, duration = _extract_duration(title)
        end = start + duration if duration else None
    title = re.sub(rf"{_TIME_MARK}\s*(?:까지|부터|에는|에|쯤|경)(?!\w)", "", title)
    title = title.replace(_TIME_MARK, "")

    day_count = _DAY_COUNT_PATTERN.search(title) if date_found and start is None else None
    if day_count and end_date is None and repeat is None and int(day_count.group(1)):
        end_date = target_date + timedelta(days=int(day_count.group(1)) - 1)
        title = _remove(title, day_count)

    title = re.sub(r"\s+", " ", title).strip()
    # Only remove temporal connectors at the edges, never words inside a title.
    if date_found or start is not None:
        title = re.sub(
            r"^(?:at|on|in|to)\b|\b(?:at|on|in|to)$", "", title, flags=re.IGNORECASE
        ).strip()

    result = {
        "title": title,
        "date": target_date.isoformat(),
        "time": None if start is None else _clock_text(start),
    }
    if repeat is not None:
        result["repeat"] = repeat
    if end is not None:
        end_date = (end_date or target_date) + timedelta(days=end // 1440)
        result["end_time"] = _clock_text(end)
    if end_date is not None:
        result["end_date"] = end_date.isoformat()
        if start is None:
            result["all_day"] = True
    return result
