# -*- coding: utf-8 -*-
"""Find the join link of an online meeting in a schedule."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from html import unescape
import re
from typing import Any
from urllib.parse import urlsplit

# ASCII only: a Korean particle may follow the link without a space.
_URL_PATTERN = re.compile(r"https?://[!#$%&()*+,\-./0-9:;=?@A-Z\[\]_a-z~]+", re.IGNORECASE)
_TRAILING = ".,;:!?*"
_BRACKETS = {")": "(", "]": "["}

# Services whose links are recognized in free text, with the paths that join a meeting.
# Other pages of the same service (help, downloads) must not become a join button.
_SERVICES = (
    ("meet.google.com", re.compile(r"/(?:[a-z]{3}-[a-z]{4}-[a-z]{3}|lookup/)", re.IGNORECASE)),
    ("zoom.us", re.compile(r"/(?:j|my|s|w|wc|meeting)/", re.IGNORECASE)),
    ("zoomgov.com", re.compile(r"/(?:j|my|s|w|wc|meeting)/", re.IGNORECASE)),
    ("teams.microsoft.com", re.compile(r"/(?:l/meetup-join/|meet/)", re.IGNORECASE)),
    ("teams.live.com", re.compile(r"/(?:l/meetup-join/|meet/)", re.IGNORECASE)),
    ("webex.com", re.compile(r"/(?:.*/)?(?:meet/|join/|j\.php)", re.IGNORECASE)),
    ("whereby.com", re.compile(r"/[^/]")),
    ("meet.jit.si", re.compile(r"/[^/]")),
    ("meet.goto.com", re.compile(r"/\d")),
)


def iter_links(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield (start, end, url) for each web link in plain text."""
    for match in _URL_PATTERN.finditer(text):
        url = match.group(0)
        while url and (
            url[-1] in _TRAILING
            or (url[-1] in _BRACKETS and url.count(url[-1]) > url.count(_BRACKETS[url[-1]]))
        ):
            url = url[:-1]
        if link_host(url):
            yield match.start(), match.start() + len(url), url


def link_host(url: object) -> str:
    """The host of a well-formed web link, else an empty string."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    # "https://zoom.us@other.example" must not look like Zoom.
    if parts.scheme.lower() not in {"http", "https"} or parts.username is not None:
        return ""
    return host


def safe_meeting_url(value: object) -> str | None:
    """A link the calendar service itself reported as the meeting; https only."""
    url = str(value or "").strip()
    if not url.lower().startswith("https://") or not link_host(url) or len(url) > 2048:
        return None
    return url if _URL_PATTERN.fullmatch(url) else None


def _find_known_meeting(text: object) -> str | None:
    for _start, _end, url in iter_links(unescape(str(text or ""))):
        host = link_host(url)
        if safe_meeting_url(url) and any(
            (host == service or host.endswith(f".{service}")) and path.match(urlsplit(url).path)
            for service, path in _SERVICES
        ):
            return url
    return None


def meeting_url_for(task: Mapping[str, Any]) -> str | None:
    """The service's own meeting link, else a known one in the location or description."""
    return (
        safe_meeting_url(task.get("meeting_url"))
        or _find_known_meeting(task.get("location"))
        or _find_known_meeting(task.get("description"))
        or _find_known_meeting(task.get("memo"))
    )
