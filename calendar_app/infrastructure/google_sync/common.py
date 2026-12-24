# -*- coding: utf-8 -*-
"""Shared primitives for Google sync modules."""

from __future__ import annotations

import functools
import logging
import os
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


def _setting_value(settings, key, default=None):
    if settings is None:
        return default
    if hasattr(settings, "value"):
        try:
            return settings.value(key, default)
        except Exception:
            return default
    if isinstance(settings, dict):
        return settings.get(key, default)
    return getattr(settings, key, default)


def _coerce_bool_setting(value, default: bool = False) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off", ""}:
            return False
    return bool(value)


def infer_initial_gcal_enabled(settings=None) -> bool:
    """Infer a safe first-run Google sync default.

    Fresh installs should start local-only. Existing users that already have
    Google auth or a bound non-primary calendar should keep sync enabled.
    """
    explicit = _setting_value(settings, "gcal_enabled", None)
    if explicit is not None:
        return _coerce_bool_setting(explicit, default=False)

    try:
        from calendar_app.app_paths import TOKEN_PATH

        if os.path.exists(TOKEN_PATH):
            return True
    except Exception:
        pass

    for key in ("gcal_calendar_id", "gcal_bound_calendar_id"):
        raw = str(_setting_value(settings, key, "") or "").strip()
        if raw and raw != "primary":
            return True

    return False


def is_gcal_enabled(settings, default: bool | None = None) -> bool:
    explicit = _setting_value(settings, "gcal_enabled", None)
    if explicit is None:
        if default is None:
            default = infer_initial_gcal_enabled(settings)
        return bool(default)
    return _coerce_bool_setting(explicit, default=bool(default) if default is not None else False)


def _system_time_zone() -> str:
    from PyQt6.QtCore import QTimeZone

    zone = QTimeZone.systemTimeZoneId().data().decode("utf-8", errors="replace")
    try:
        ZoneInfo(zone)
    except (KeyError, ValueError):
        return "UTC"
    return zone


def sync_time_zone(settings) -> str:
    """The zone saved for calendar sync, else this PC's zone."""
    zone = str(_setting_value(settings, "gcal_timezone", "") or "").strip()
    return zone or _system_time_zone()


def is_gcal_import_selection_configured(settings) -> bool:
    """Distinguish an explicit import draft from old permission-based flags."""
    return _coerce_bool_setting(_setting_value(settings, "gcal_import_selection_configured", False))


def ensure_gcal_startup_defaults(settings, *, suppress_first_run_prompt: bool = True) -> bool:
    """Persist non-invasive defaults for startup UX.

    Returns the effective Google sync enabled state after normalization.
    """
    enabled = infer_initial_gcal_enabled(settings)

    if _setting_value(settings, "gcal_enabled", None) is None and hasattr(settings, "setValue"):
        settings.setValue("gcal_enabled", "true" if enabled else "false")

    if (
        suppress_first_run_prompt
        and _setting_value(settings, "gcal_setup_wizard_shown", None) is None
        and hasattr(settings, "setValue")
    ):
        settings.setValue("gcal_setup_wizard_shown", "true")

    return is_gcal_enabled(settings, default=enabled)


def reset_google_sync_tokens(settings) -> None:
    """Make the next sync read every Google event again instead of only the changes."""
    for key in settings.allKeys():
        if key.startswith(("gcal_sync_token::", "gcal_sync_token_fails::")):
            settings.remove(key)


def fetch_google_meeting_links_once(settings) -> None:
    """Events synced before 5.10 have no meeting link; one full read fills them in."""
    if str(settings.value("gcal_meeting_links_requested", "false")).lower() != "true":
        reset_google_sync_tokens(settings)
        settings.setValue("gcal_meeting_links_requested", "true")


def get_default_gcal_calendar_id(settings=None) -> str:
    """Resolve a Google service fallback, with the usable DB default taking priority.

    This does not assign calendar ownership to tasks or redefine Google's
    ``primary`` identity. A non-Google app default keeps its own save route.
    """
    try:
        from calendar_app.infrastructure.db.calendar_repo import (
            can_calendar_be_default,
            get_default_calendar,
            list_calendars,
        )

        default_cal = get_default_calendar()
        if (
            default_cal
            and default_cal.get("type") == "gcal"
            and _coerce_bool_setting(default_cal.get("is_default"))
            and can_calendar_be_default(default_cal)
        ):
            gcal_id = str(default_cal.get("gcal_calendar_id") or "").strip()
            if gcal_id:
                return gcal_id
        rows = list_calendars(include_inactive=True)
        legacy_id = str(_setting_value(settings, "gcal_calendar_id", "") or "").strip()
        if legacy_id:
            known = next(
                (
                    row
                    for row in rows
                    if row.get("type") == "gcal"
                    and str(row.get("gcal_calendar_id") or "").strip() == legacy_id
                ),
                None,
            )
            # A pre-migration actual ID remains compatible, while a known
            # unavailable or read-only calendar cannot become the fallback.
            if known is None or can_calendar_be_default(known):
                return legacy_id
        for cal in rows:
            if cal.get("type") == "gcal" and can_calendar_be_default(cal):
                gcal_id = str(cal.get("gcal_calendar_id") or "").strip()
                if gcal_id:
                    return gcal_id
    except Exception:
        logger.exception("Failed to resolve the default Google calendar")
        raw = str(_setting_value(settings, "gcal_calendar_id", "") or "").strip()
        if raw:
            return raw
    return "primary"


def normalize_calendar_id(calendar_id) -> str:
    value = str(calendar_id or "").strip()
    return value or "primary"


def untitled_event_name() -> str:
    """Task name stored for a Google event without a title, in the UI language."""
    from calendar_app.infrastructure.i18n import t

    return t("dialog.task.untitled", "제목 없음")


@functools.lru_cache(maxsize=1)
def _bundled_untitled_names() -> frozenset[str]:
    # "Untitled" is what older versions stored for an empty Google title.
    names = {"Untitled"}
    try:
        from calendar_app.infrastructure import i18n

        for code in i18n.list_available_locale_codes():
            path = i18n.resolve_locale_file_path(code, prefer_user=False)
            node = i18n._read_locale_dict(path, code) if path else {}
            for part in ("dialog", "task", "untitled"):
                node = node.get(part) if isinstance(node, dict) else None
            if isinstance(node, str) and node.strip():
                names.add(node.strip())
    except Exception:
        logger.exception("Failed to read the untitled event names")
    return frozenset(names)


def google_summary_for_task_name(name, remote_summary=None) -> str:
    """Title to write to Google: an untitled placeholder in any language stays empty.

    On an update, a Google event whose real title is that very word keeps it.
    """
    text = str(name or "")
    stripped = text.strip()
    if not stripped:
        return ""
    if stripped in _bundled_untitled_names() or stripped == untitled_event_name():
        return text if str(remote_summary or "").strip() == stripped else ""
    return text


def google_create_idempotency_key(task) -> str | None:
    """Keep one create identity across edits and sync-error timestamp updates."""
    task_id = task.get("id")
    if not task_id:
        return None
    created = (
        str(task.get("created_at") or "")
        .replace("-", "")
        .replace(":", "")
        .replace(" ", "")
        .replace("T", "")[:14]
    )
    return f"task{task_id}{created}" if created else f"task{task_id}"


def _default_primary_summary() -> str:
    try:
        from calendar_app.infrastructure.db.calendar_repo import get_default_calendar

        default_cal = get_default_calendar()
        gcal_id = str((default_cal or {}).get("gcal_calendar_id") or "").strip().lower()
        if (
            default_cal
            and default_cal.get("type") == "gcal"
            and gcal_id == "primary"
            and default_cal.get("name")
        ):
            return default_cal["name"]
    except Exception:
        pass
    return "Primary"


def build_calendar_source_summary_map(include_inactive: bool = True) -> dict[str, str]:
    """Build source calendar id -> display summary map from local DB sources."""
    summary_map: dict[str, str] = {}

    # Legacy subscription table.
    try:
        from calendar_app.infrastructure.db import task_repo as _task_repo

        for row in _task_repo.list_gcal_subscriptions(include_inactive=include_inactive):
            cid = normalize_calendar_id(row.get("calendar_id"))
            summary = str(row.get("summary") or cid).strip() or cid
            summary_map[cid] = summary
    except Exception:
        logger.exception("Failed to load Google subscription summary map")

    # New calendar table (preferred).
    try:
        from calendar_app.infrastructure.db.calendar_repo import list_calendars

        for cal in list_calendars(include_inactive=include_inactive):
            if cal.get("type") != "gcal":
                continue
            gcal_id = normalize_calendar_id(cal.get("gcal_calendar_id"))
            if gcal_id and cal.get("name"):
                summary_map[gcal_id] = cal["name"]
    except Exception:
        logger.exception("Failed to load calendar table summary map")

    # "primary" 키가 아직 없으면 DB의 기본 gcal 캘린더 이름으로 채운다.
    if "primary" not in summary_map:
        summary_map["primary"] = _default_primary_summary()
    return summary_map


def resolve_calendar_source_summary(
    source_calendar_id, summary_map: dict[str, str] | None = None
) -> str | None:
    """Resolve display summary for source calendar id."""
    raw = str(source_calendar_id or "").strip()
    if raw.startswith("gcal::"):
        raw = raw[len("gcal::") :]
    if not raw:
        return None

    source_calendar_id = normalize_calendar_id(raw)
    if summary_map is None:
        summary_map = build_calendar_source_summary_map(include_inactive=True)
    if source_calendar_id in summary_map:
        return summary_map[source_calendar_id]
    if source_calendar_id == "primary":
        return _default_primary_summary()
    return source_calendar_id


def resolve_task_target_calendar_id(task, default_calendar_id: str | None = None) -> str | None:
    """
    Resolve target Google calendar id from a task-like dict.
    Returns None for explicit non-gcal namespaces (local::/ics::/etc).

    default_calendar_id 가 None 이면 DB 기본 gcal 캘린더를 자동으로 사용한다.
    """
    task = task or {}
    cal_id = str(task.get("calendar_id") or "").strip()
    # A task explicitly owned by another remote provider must never be routed to
    # Google through stale fields left by a prior calendar move.
    namespace = cal_id.split("::", 1)[0].strip().lower()
    if namespace in {"outlook", "caldav"}:
        return None
    if "::" in cal_id and namespace != "gcal" and not str(task.get("gcal_event_id") or "").strip():
        # Source/target metadata can survive a calendar move. Without a linked
        # Google event, explicit local ownership must never create a new remote
        # event merely because that metadata remains in the row.
        return None
    raw = task.get("gcal_target_calendar_id") or task.get("gcal_source_calendar_id")
    if raw:
        return normalize_calendar_id(raw)

    cal_id = str(task.get("calendar_id") or "").strip()
    if cal_id.startswith("gcal::"):
        return normalize_calendar_id(cal_id[len("gcal::") :])

    if "::" in cal_id:
        namespace = cal_id.split("::", 1)[0].strip().lower()
        if namespace and namespace != "gcal":
            return None

    if default_calendar_id is False:
        return None

    # default_calendar_id 가 명시되지 않으면 DB 기본 gcal 캘린더 사용
    if default_calendar_id is None:
        return get_default_gcal_calendar_id()
    if default_calendar_id == "primary":
        return "primary"
    return normalize_calendar_id(default_calendar_id)
