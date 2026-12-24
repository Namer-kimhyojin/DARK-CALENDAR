# -*- coding: utf-8 -*-
"""Verified daily snapshots of the personal database and restore after corruption.

Snapshots use SQLite's online backup API, which is consistent while the app writes
in WAL mode. A snapshot is kept only when the copy passes ``PRAGMA quick_check``, so
a damaged source never rotates good snapshots out. Restore never deletes data: the
damaged file and its WAL/SHM companions are renamed aside before a verified copy
takes their place.

The same copy and swap serve the user's own backup file. A restore chosen in the app
is only prepared while the database is in use and is applied at the next start.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
import logging
import os
from pathlib import Path
import re
import sqlite3

logger = logging.getLogger(__name__)

BACKUP_DIR_NAME = "backups"
KEEP_COUNT = 7
MIN_INTERVAL = timedelta(hours=20)
_STAMP_FORMAT = "%Y%m%d-%H%M%S"
# A stale WAL applied to a restored file would corrupt it again, so companions
# always move together with the damaged database.
_COMPANION_SUFFIXES = ("-wal", "-shm", "-journal")
_REQUIRED_TABLES = {"unified_task", "calendar"}


def backup_dir(db_path) -> Path:
    return Path(db_path).parent / BACKUP_DIR_NAME


def list_backups(db_path) -> list[tuple[datetime, Path]]:
    """Return snapshots newest first, ordered by the timestamp in their name."""
    pattern = re.compile(rf"^{re.escape(Path(db_path).stem)}-(\d{{8}}-\d{{6}})\.db$")
    try:
        entries = list(backup_dir(db_path).iterdir())
    except OSError:
        return []
    found = []
    for entry in entries:
        match = pattern.match(entry.name)
        if match is None:
            continue
        try:
            stamp = datetime.strptime(match.group(1), _STAMP_FORMAT)
        except ValueError:
            continue
        if entry.is_file():
            found.append((stamp, entry))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _passes_quick_check(path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        return conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _copy_verified(source: Path, target: Path) -> None:
    """Atomically write a self-contained copy of ``source`` that passed quick_check."""
    if not source.is_file():
        raise FileNotFoundError(2, "Database snapshot source is missing", str(source))
    partial = target.with_name(target.name + ".partial")
    with contextlib.suppress(FileNotFoundError):
        partial.unlink()
    try:
        src = sqlite3.connect(str(source), timeout=5)
        try:
            dst = sqlite3.connect(str(partial))
            try:
                src.backup(dst)
                # The copy carries the source's WAL flag; a standalone file must not
                # depend on companion files that are never copied with it.
                dst.execute("PRAGMA journal_mode = DELETE")
                verified = dst.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            finally:
                dst.close()
        finally:
            src.close()
        if not verified:
            raise sqlite3.DatabaseError("Database snapshot failed its integrity check")
        os.replace(partial, target)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise


def create_daily_backup(
    db_path, *, now: datetime | None = None, keep: int = KEEP_COUNT, min_interval=MIN_INTERVAL
) -> Path | None:
    """Save a verified snapshot unless a recent one exists; return its path."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return None
    now = now or datetime.now()
    existing = list_backups(db_path)
    if existing and timedelta(0) <= now - existing[0][0] < min_interval:
        return None
    directory = backup_dir(db_path)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{db_path.stem}-{now.strftime(_STAMP_FORMAT)}.db"
    _copy_verified(db_path, target)
    for _stamp, stale in list_backups(db_path)[max(1, keep) :]:
        with contextlib.suppress(OSError):
            stale.unlink()
    logger.info("Database snapshot saved: %s", target.name)
    return target


def find_restorable_backup(db_path) -> Path | None:
    """Return the newest snapshot that still passes quick_check."""
    for _stamp, candidate in list_backups(db_path):
        if _passes_quick_check(candidate):
            return candidate
    return None


def restore_latest_backup(db_path, *, now: datetime | None = None) -> Path | None:
    """Replace a damaged database with the newest verified snapshot.

    The damaged database and its companions are kept as ``<name>.corrupt-<stamp>``,
    with a numeric suffix if that archive name is already in use.
    Returns the snapshot used, or ``None`` when no usable snapshot exists. All
    database connections to ``db_path`` must be closed by the caller.
    """
    db_path = Path(db_path)
    candidate = find_restorable_backup(db_path)
    if candidate is None:
        return None
    staged = db_path.with_name(db_path.name + ".restoring")
    _copy_verified(candidate, staged)
    archive = _replace_database(db_path, staged, "corrupt", now)
    logger.warning(
        "Database restored from snapshot %s; damaged file kept as %s",
        candidate.name,
        archive.name,
    )
    return candidate


def _replace_database(db_path: Path, staged: Path, label: str, now: datetime | None) -> Path:
    """Put ``staged`` in place of the closed database and return where the old one went.

    The old database and its companions are kept as ``<name>.<label>-<stamp>``; any
    failure moves them back.
    """
    stamp = (now or datetime.now()).strftime(_STAMP_FORMAT)
    archive_base = db_path.with_name(f"{db_path.name}.{label}-{stamp}")
    archive = archive_base
    suffixes = (*_COMPANION_SUFFIXES, "")
    moved: list[tuple[Path, Path]] = []
    try:
        sequence = 1
        while any(Path(f"{archive}{suffix}").exists() for suffix in suffixes):
            archive = archive_base.with_name(f"{archive_base.name}-{sequence}")
            sequence += 1
        # Keep the old companions away from the new database.
        for suffix in suffixes:
            current = Path(f"{db_path}{suffix}")
            if current.exists():
                archived = Path(f"{archive}{suffix}")
                os.replace(current, archived)
                moved.append((current, archived))
        os.replace(staged, db_path)
    except BaseException:
        for current, archived in reversed(moved):
            try:
                if current.exists():
                    logger.error("Restore rollback kept %s because %s exists", archived, current)
                else:
                    os.replace(archived, current)
            except OSError:
                logger.exception("Restore rollback could not return %s to %s", archived, current)
        with contextlib.suppress(OSError):
            staged.unlink()
        raise
    return archive


def _is_app_database(path: Path) -> bool:
    """Whether a file is a healthy database of this app, without changing it."""
    if not _passes_quick_check(path):
        return False
    try:
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        return names >= _REQUIRED_TABLES
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def export_backup(db_path, target) -> Path:
    """Save the whole database as one verified file the user chose."""
    db_path, target = Path(db_path), Path(target)
    if _same_file(db_path, target):
        raise ValueError("A backup cannot replace the database in use")
    _copy_verified(db_path, target)
    return target


def pending_restore_path(db_path) -> Path:
    return Path(f"{db_path}.restore-pending")


def stage_restore(db_path, source) -> None:
    """Prepare ``source`` to replace the database at the next start.

    Raises ``ValueError`` when the file is not a healthy database of this app.
    """
    db_path, source = Path(db_path), Path(source)
    if _same_file(db_path, source) or not _is_app_database(source):
        raise ValueError("Not a usable backup file")
    pending = pending_restore_path(db_path)
    _copy_verified(source, pending)
    try:
        _settle_google_changes(pending)
    except BaseException:
        discard_pending_restore(db_path)
        raise


def discard_pending_restore(db_path) -> None:
    with contextlib.suppress(FileNotFoundError):
        pending_restore_path(db_path).unlink()


def apply_pending_restore(db_path, *, now: datetime | None = None) -> bool:
    """Swap in a prepared restore before the database is opened.

    The replaced database is kept as ``<name>.before-restore-<stamp>``.
    """
    db_path = Path(db_path)
    pending = pending_restore_path(db_path)
    if not pending.is_file():
        return False
    if not _is_app_database(pending):
        logger.error("Prepared restore file is damaged; keeping the current database")
        discard_pending_restore(db_path)
        return False
    archive = _replace_database(db_path, pending, "before-restore", now)
    logger.info("Database restored from a backup file; previous file kept as %s", archive.name)
    return True


def _same_file(first: Path, second: Path) -> bool:
    try:
        return first.samefile(second)
    except OSError:
        return os.path.normcase(first.absolute()) == os.path.normcase(second.absolute())


def _settle_google_changes(path: Path) -> None:
    """An old copy must not send its old edits and deletions to Google again.

    The next sync reads Google in full and brings linked events up to date. Items
    that never reached Google stay queued so that they are not lost.
    """
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute(
                "UPDATE unified_task SET gcal_dirty=0 "
                "WHERE gcal_event_id IS NOT NULL AND trim(gcal_event_id) != ''"
            )
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gcal_delete_queue'"
            ).fetchone():
                conn.execute("DELETE FROM gcal_delete_queue")
    finally:
        conn.close()
