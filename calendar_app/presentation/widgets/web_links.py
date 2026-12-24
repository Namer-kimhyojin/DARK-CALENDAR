# -*- coding: utf-8 -*-
"""Show and open the web links of a schedule."""

from html import escape
import logging

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices

from calendar_app.domain.meeting_links import iter_links, link_host

logger = logging.getLogger(__name__)

_ZERO_WIDTH_SPACE = "\u200b"


def open_web_link(url: str) -> bool:
    """Open an http(s) link in the default browser; anything else is refused."""
    if not link_host(url):
        return False
    opened = QDesktopServices.openUrl(QUrl(url))
    if not opened:
        logger.warning("The default browser did not open a schedule link")
    return opened


def linkify(text: str, color: str) -> str | None:
    """Rich text with clickable links, or None when the text has no link."""
    parts = []
    position = 0
    for start, end, url in iter_links(text):
        # A long link needs places where it may wrap inside a narrow card.
        shown = (
            escape(url)
            .replace("/", f"/{_ZERO_WIDTH_SPACE}")
            .replace("&amp;", f"&amp;{_ZERO_WIDTH_SPACE}")
        )
        parts.append(_plain(text[position:start]))
        parts.append(f'<a href="{escape(url)}" style="color:{color}">{shown}</a>')
        position = end
    if not parts:
        return None
    return "".join(parts) + _plain(text[position:])


def _plain(text: str) -> str:
    return escape(text).replace("\n", "<br>")
