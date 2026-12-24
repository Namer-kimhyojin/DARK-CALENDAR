# -*- coding: utf-8 -*-
"""Provider-neutral metadata and durable deletion/conflict records."""

from contextlib import contextmanager
import hashlib
import json
import sqlite3
import threading

FIELDS = ("name", "deadline", "end_date", "all_day", "description", "location")
_SCHEMA_GUARD = threading.RLock()
# Capture the stable identity before the local row and its link are removed.
# sqlite_master keeps this text as written, so it doubles as the version check.
_CAPTURE_DELETE = (
    "CREATE TRIGGER calendar_sync_capture_delete BEFORE DELETE ON unified_task\n"
    "BEGIN\n"
    "    INSERT OR IGNORE INTO calendar_sync_pending_delete"
    "(calendar_id,transaction_id,baseline,created_at)\n"
    "    SELECT calendar_id,transaction_id,baseline,datetime('now') FROM calendar_sync_event\n"
    "    WHERE task_id=OLD.id AND event_id IS NULL AND remote_deleted=0;\n"
    "    INSERT OR IGNORE INTO calendar_sync_delete_queue"
    "(event_id,calendar_id,etag,remote_uid,recurrence_id)\n"
    "    SELECT event_id,calendar_id,etag,remote_uid,recurrence_id FROM calendar_sync_event\n"
    "    WHERE task_id=OLD.id AND event_id IS NOT NULL AND remote_deleted=0;\n"
    "    DELETE FROM calendar_sync_issue WHERE task_id=OLD.id;\n"
    "    DELETE FROM calendar_sync_event WHERE task_id=OLD.id;\n"
    "END"
)
# Why a queued remote deletion is not progressing (NULL: it runs on the next sync).
# Mirrors CalendarSyncEngine._selected/_writable; q=queue, s=link, v=calendar.
DELETE_QUEUE_REASON = (
    "CASE WHEN q.error IS NOT NULL THEN q.error "
    "WHEN COALESCE(v.is_active,0)!=1 THEN 'calendar_not_selected' "
    "WHEN s.can_edit!=1 OR COALESCE(v.access_role,'') NOT IN ('owner','writer') "
    "THEN 'calendar_read_only' END"
)


def fingerprint(task):
    values = {key: task.get(key) or (0 if key == "all_day" else "") for key in FIELDS}
    values["all_day"] = int(bool(values["all_day"]))
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, ensure_ascii=False).encode("utf-8", errors="strict")
    ).hexdigest()


def calendar_key(account, remote, provider="outlook"):
    digest = hashlib.sha256(f"{account}:{remote}".encode("utf-8", errors="strict")).hexdigest()[:24]
    return f"{provider}::{digest}"


def initialize(conn):
    with _SCHEMA_GUARD:
        _initialize(conn)


def _initialize(conn):
    # Older ledgers keyed deletions by remote ID alone. IDs can overlap across
    # providers and accounts; migrate only our metadata, preserving pending work.
    columns = list(conn.execute("PRAGMA table_info(calendar_sync_delete_queue)"))
    if columns and sum(bool(row[5]) for row in columns) == 1:
        with conn:
            conn.execute("DROP TRIGGER IF EXISTS calendar_sync_capture_delete")
            conn.execute(
                "ALTER TABLE calendar_sync_delete_queue RENAME TO calendar_sync_delete_queue_legacy"
            )
            conn.execute(
                "CREATE TABLE calendar_sync_delete_queue (event_id TEXT NOT NULL, calendar_id TEXT NOT NULL, etag TEXT, attempts INTEGER NOT NULL DEFAULT 0, error TEXT, PRIMARY KEY(calendar_id,event_id))"
            )
            conn.execute(
                "INSERT INTO calendar_sync_delete_queue(event_id,calendar_id,etag,attempts,error) SELECT event_id,calendar_id,etag,attempts,error FROM calendar_sync_delete_queue_legacy"
            )
            conn.execute("DROP TABLE calendar_sync_delete_queue_legacy")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS calendar_sync_calendar (
            local_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, remote_id TEXT NOT NULL,
            can_edit INTEGER NOT NULL DEFAULT 0, remote_name TEXT
        );
        CREATE TABLE IF NOT EXISTS calendar_sync_event (
            task_id INTEGER PRIMARY KEY, calendar_id TEXT NOT NULL, event_id TEXT,
            etag TEXT, baseline TEXT NOT NULL, transaction_id TEXT NOT NULL,
            remote_deleted INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS calendar_sync_delete_queue (
            event_id TEXT NOT NULL, calendar_id TEXT NOT NULL, etag TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
            PRIMARY KEY(calendar_id,event_id)
        );
        CREATE TABLE IF NOT EXISTS calendar_sync_issue (
            task_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, local_json TEXT,
            remote_json TEXT, created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS calendar_sync_pending_delete (
            calendar_id TEXT NOT NULL, transaction_id TEXT NOT NULL,
            baseline TEXT NOT NULL, PRIMARY KEY(calendar_id,transaction_id)
        );
        CREATE TRIGGER IF NOT EXISTS calendar_sync_capture_move AFTER UPDATE OF calendar_id ON unified_task
        WHEN COALESCE(OLD.calendar_id,'') != COALESCE(NEW.calendar_id,'')
        BEGIN
            INSERT OR REPLACE INTO calendar_sync_issue(task_id,kind)
            SELECT task_id,'calendar_move_not_supported' FROM calendar_sync_event WHERE task_id=NEW.id;
        END;
    """)
    if "remote_name" not in {
        r[1] for r in conn.execute("PRAGMA table_info(calendar_sync_calendar)")
    }:
        with conn:
            conn.execute("ALTER TABLE calendar_sync_calendar ADD COLUMN remote_name TEXT")
    for table in ("calendar_sync_event", "calendar_sync_delete_queue"):
        columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for column in ("remote_uid", "recurrence_id"):
            if column not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    if "created_at" not in {
        row[1] for row in conn.execute("PRAGMA table_info(calendar_sync_pending_delete)")
    }:
        conn.execute("ALTER TABLE calendar_sync_pending_delete ADD COLUMN created_at TEXT")
    # The remote revision a delete conflicted with, shown before "delete anyway".
    if "remote_json" not in {
        row[1] for row in conn.execute("PRAGMA table_info(calendar_sync_delete_queue)")
    }:
        conn.execute("ALTER TABLE calendar_sync_delete_queue ADD COLUMN remote_json TEXT")
    current = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='calendar_sync_capture_delete'"
    ).fetchone()
    if current is None or current[0] != _CAPTURE_DELETE:
        # Replace in one transaction: a task deleted on another connection must
        # never fall between DROP and CREATE and skip its remote deletion.
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TRIGGER IF EXISTS calendar_sync_capture_delete")
            conn.execute(_CAPTURE_DELETE)


class CalendarSyncRepository:
    def __init__(self, conn, provider="outlook"):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.provider = provider
        initialize(conn)

    @contextmanager
    def atomic(self):
        """Lock before the local snapshot read, not only before its eventual UPDATE."""
        with self.conn:
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN IMMEDIATE")
            yield

    def calendars(self, account):
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT o.*,c.is_active,c.name AS display_name FROM calendar_sync_calendar o JOIN calendar c ON c.id=o.local_id WHERE account_id=?",
                (account,),
            )
        ]

    def refresh_calendar_metadata(self, account, calendars):
        """Apply a complete discovery result without losing the user's selection."""
        available = {calendar["id"]: calendar for calendar in calendars}
        errors = {}
        with self.atomic():
            for saved in self.calendars(account):
                fresh = available.get(saved["remote_id"])
                if fresh is not None:
                    self._register(account, fresh)
                elif saved["is_active"]:
                    key = saved["local_id"]
                    self.conn.execute("UPDATE calendar SET access_role='reader' WHERE id=?", (key,))
                    self.conn.execute(
                        "UPDATE calendar_sync_calendar SET can_edit=0 WHERE local_id=?", (key,)
                    )
                    errors[key] = "calendar_access_lost"
        return errors

    def register(self, account, remote):
        with self.conn:
            return self._register(account, remote)

    def _register(self, account, remote):
        key = calendar_key(account, remote["id"], self.provider)
        editable = int(bool(remote.get("can_edit", remote.get("canEdit", False))))
        previous = self.conn.execute(
            "SELECT c.name,o.remote_name FROM calendar c JOIN calendar_sync_calendar o ON o.local_id=c.id WHERE c.id=?",
            (key,),
        ).fetchone()
        display_name = remote["name"]
        if previous and previous["name"] != previous["remote_name"]:
            display_name = previous["name"]
        self.conn.execute(
            "INSERT INTO calendar(id,type,name,color,is_active,access_role) VALUES (?,?,?,'#3478C5',1,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,access_role=excluded.access_role",
            (key, self.provider, display_name, "writer" if editable else "reader"),
        )
        self.conn.execute(
            "INSERT INTO calendar_sync_calendar(local_id,account_id,remote_id,can_edit,remote_name) VALUES (?,?,?,?,?) ON CONFLICT(local_id) DO UPDATE SET can_edit=excluded.can_edit,remote_name=excluded.remote_name",
            (key, account, remote["id"], editable, remote["name"]),
        )
        return key

    def save_selection(self, account, calendars):
        """Apply a complete user selection atomically, without touching other accounts."""
        with self.conn:
            self.conn.execute(
                "UPDATE calendar SET is_active=0 WHERE id IN (SELECT local_id FROM calendar_sync_calendar WHERE account_id=?)",
                (account,),
            )
            for remote in calendars:
                key = self._register(account, remote)
                self.conn.execute("UPDATE calendar SET is_active=1 WHERE id=?", (key,))

    def deactivate(self, account):
        # Disconnect workers also remove credentials under their writer lock.
        # Do not commit their outer transaction before that removal succeeds.
        self.conn.execute("SAVEPOINT calendar_deactivate")
        try:
            self.conn.execute(
                "UPDATE calendar SET is_active=0,access_role='reader' WHERE id IN (SELECT local_id FROM calendar_sync_calendar WHERE account_id=?)",
                (account,),
            )
            self.conn.execute(
                "UPDATE calendar_sync_calendar SET can_edit=0 WHERE account_id=?", (account,)
            )
            self.conn.execute("RELEASE SAVEPOINT calendar_deactivate")
        except Exception:
            self.conn.execute("ROLLBACK TO SAVEPOINT calendar_deactivate")
            self.conn.execute("RELEASE SAVEPOINT calendar_deactivate")
            raise

    def tasks(self, key):
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM unified_task WHERE calendar_id=? AND type='schedule'", (key,)
            )
        ]

    def task(self, task_id):
        row = self.conn.execute("SELECT * FROM unified_task WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def links(self, key):
        return {
            r["task_id"]: dict(r)
            for r in self.conn.execute(
                "SELECT * FROM calendar_sync_event WHERE calendar_id=?", (key,)
            )
        }

    def task_link(self, task_id):
        row = self.conn.execute(
            "SELECT * FROM calendar_sync_event WHERE task_id=?", (task_id,)
        ).fetchone()
        return dict(row) if row else None

    def link(self, task_id, key, event_id, etag, baseline, transaction_id, remote=None):
        remote = remote or {}
        self.conn.execute(
            "INSERT INTO calendar_sync_event(task_id,calendar_id,event_id,etag,baseline,transaction_id,remote_uid,recurrence_id) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET event_id=excluded.event_id,etag=excluded.etag,baseline=excluded.baseline,remote_uid=COALESCE(excluded.remote_uid,calendar_sync_event.remote_uid),recurrence_id=COALESCE(excluded.recurrence_id,calendar_sync_event.recurrence_id)",
            (
                task_id,
                key,
                event_id,
                etag,
                baseline,
                transaction_id,
                remote.get("uid"),
                remote.get("recurrence_id"),
            ),
        )

    def import_task(self, key, task):
        columns = [*FIELDS, "calendar_id", "type", "gcal_dirty", "gcal_sync_mode"]
        values = [task[k] for k in FIELDS] + [key, "schedule", 0, "unknown"]
        cursor = self.conn.execute(
            f"INSERT INTO unified_task({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            values,
        )
        return cursor.lastrowid

    def apply_remote(self, task_id, task):
        self.conn.execute(
            f"UPDATE unified_task SET {','.join(k + '=?' for k in FIELDS)}, updated_at=datetime('now','localtime') WHERE id=?",
            [task[k] for k in FIELDS] + [task_id],
        )

    def save_meeting_links(self, key, links):
        """Store the meeting link of each remote event where it differs."""
        for row in self.conn.execute(
            "SELECT t.id,t.meeting_url,e.event_id FROM unified_task t "
            "JOIN calendar_sync_event e ON e.task_id=t.id WHERE e.calendar_id=?",
            (key,),
        ).fetchall():
            if row["event_id"] in links and links[row["event_id"]] != row["meeting_url"]:
                self.conn.execute(
                    "UPDATE unified_task SET meeting_url=? WHERE id=?",
                    (links[row["event_id"]], row["id"]),
                )

    def issue(self, task_id, kind, local=None, remote=None):
        self.conn.execute(
            "INSERT INTO calendar_sync_issue(task_id,kind,local_json,remote_json) VALUES(?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET kind=excluded.kind,local_json=excluded.local_json,remote_json=excluded.remote_json,created_at=datetime('now')",
            (
                task_id,
                kind,
                json.dumps(local, ensure_ascii=False),
                json.dumps(remote, ensure_ascii=False),
            ),
        )

    def clear_issue(self, task_id):
        self.conn.execute("DELETE FROM calendar_sync_issue WHERE task_id=?", (task_id,))

    def issues(self, account):
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT i.* FROM calendar_sync_issue i JOIN calendar_sync_event e ON e.task_id=i.task_id JOIN calendar_sync_calendar c ON c.local_id=e.calendar_id WHERE c.account_id=?",
                (account,),
            )
        ]

    def delete_queue(self, account):
        """Queued remote deletions of this account, each with its blocking reason."""
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT q.*,v.name AS calendar_name," + DELETE_QUEUE_REASON + " AS reason "
                "FROM calendar_sync_delete_queue q "
                "JOIN calendar_sync_calendar s ON s.local_id=q.calendar_id "
                "JOIN calendar v ON v.id=q.calendar_id WHERE s.account_id=? "
                "ORDER BY q.calendar_id,q.event_id",
                (account,),
            )
        ]

    def confirm_delete(self, account, calendar_id, event_id, remote_json):
        """Delete the remote revision the user reviewed; a newer one conflicts again."""
        try:
            etag = json.loads(remote_json).get("etag")
        except (AttributeError, TypeError, ValueError):
            return False
        if not isinstance(etag, str) or not etag:
            return False
        with self.atomic():
            return (
                self.conn.execute(
                    "UPDATE calendar_sync_delete_queue SET etag=?,error=NULL,attempts=0,"
                    "remote_json=NULL WHERE calendar_id=? AND event_id=? "
                    "AND error='delete_conflict' AND remote_json=? AND calendar_id IN "
                    "(SELECT local_id FROM calendar_sync_calendar WHERE account_id=?)",
                    (etag, calendar_id, event_id, remote_json, account),
                ).rowcount
                == 1
            )

    def pending_deletes(self, account):
        """Unconfirmed creates deleted locally, retained until identity is proven."""
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT p.*,c.account_id,v.name AS calendar_name "
                "FROM calendar_sync_pending_delete p "
                "JOIN calendar_sync_calendar c ON c.local_id=p.calendar_id "
                "JOIN calendar v ON v.id=p.calendar_id WHERE c.account_id=? "
                "ORDER BY p.created_at,p.calendar_id,p.transaction_id",
                (account,),
            )
        ]

    def pending_delete_count(self, account):
        return self.conn.execute(
            "SELECT COUNT(*) FROM calendar_sync_pending_delete p "
            "JOIN calendar_sync_calendar c ON c.local_id=p.calendar_id WHERE c.account_id=?",
            (account,),
        ).fetchone()[0]

    def resolve(self, task_id, choice, local_zone, provider):
        with self.atomic():
            row = self.conn.execute(
                "SELECT * FROM calendar_sync_issue WHERE task_id=? AND kind='conflict'", (task_id,)
            ).fetchone()
            if not row:
                return False
            try:
                remote = json.loads(row["remote_json"])
                snapshot = json.loads(row["local_json"])
            except (ValueError, TypeError):
                return False
            local = self.task(task_id)
            link = self.task_link(task_id)
            if (
                not local
                or not link
                or not isinstance(snapshot, dict)
                or not isinstance(remote, dict)
                or local["calendar_id"] != link["calendar_id"]
                or snapshot.get("calendar_id") != link["calendar_id"]
                or remote.get("id") != link["event_id"]
                or fingerprint(local) != fingerprint(snapshot)
            ):
                return False
            try:
                task = provider.to_task(remote, local_zone)
            except (KeyError, ValueError, TypeError, OverflowError):
                # Unreadable stored revision: the next sync records a fresh one.
                return False
            if choice == "remote":
                self.apply_remote(task_id, task)
            elif choice != "local":
                return False
            self.conn.execute(
                "UPDATE calendar_sync_event SET etag=?,baseline=? WHERE task_id=?",
                (remote.get("etag"), fingerprint(task), task_id),
            )
            self.clear_issue(task_id)
        return True
