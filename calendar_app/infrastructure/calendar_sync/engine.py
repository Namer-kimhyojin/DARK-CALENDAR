# -*- coding: utf-8 -*-
"""Pull before push; preserve conflicting local changes and remote deletions."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
import json
import threading
import uuid

from calendar_app.application.calendar_sync_contract import (
    CalendarProvider,
    CalendarSyncError,
    RemoteCalendarError,
)
from calendar_app.infrastructure.google_sync.common import sync_time_zone

from .repository import fingerprint

_LEASE_GUARD = threading.Lock()
_LEASES = {}


def _now():
    return datetime.now(UTC)


class CalendarSyncEngine:
    def __init__(
        self,
        client: CalendarProvider,
        repository,
        account,
        local_zone=None,
        cancelled=lambda: False,
        calendar_errors=None,
    ):
        self.client, self.repo, self.account = client, repository, account
        self.zone, self.cancelled = local_zone or sync_time_zone(None), cancelled
        self.calendar_errors = dict(calendar_errors or {})

    def _check(self):
        if self.cancelled():
            raise CalendarSyncError("cancelled")

    def run(self):
        database = self.repo.conn.execute("PRAGMA database_list").fetchone()[2]
        key = (database or id(self.repo.conn), self.account)
        with _LEASE_GUARD:
            lease = _LEASES.setdefault(key, threading.Lock())
        if not lease.acquire(blocking=False):
            raise CalendarSyncError("sync_already_running")
        try:
            return self._run()
        finally:
            lease.release()

    @staticmethod
    def _service_failure(error):
        """Account/transport failures stop the round; one calendar's data does not."""
        return str(error) in {"cancelled", "network_unavailable"} or (
            isinstance(error, RemoteCalendarError)
            and (error.status in {401, 408, 429} or error.status >= 500)
        )

    def _run(self):
        counts = {"imported": 0, "updated": 0, "created": 0, "deleted": 0, "issues": 0}
        errors = dict(self.calendar_errors)
        now = _now()
        start, end = [(now + timedelta(days=n)).isoformat() for n in (-120, 400)]
        for calendar in self.repo.calendars(self.account):
            self._check()
            key = calendar["local_id"]
            if not calendar["is_active"] or key in errors:
                continue
            try:
                self._sync_calendar(calendar, start, end, counts)
            except CalendarSyncError as exc:
                if self._service_failure(exc):
                    raise
                errors[key] = str(exc)
        counts["calendar_errors"] = errors
        counts["issues"] = (
            len(self.repo.issues(self.account))
            + len(errors)
            + self.repo.pending_delete_count(self.account)
            # Failed deletes and deletes waiting on a deselected/read-only calendar.
            + sum(bool(row["reason"]) for row in self.repo.delete_queue(self.account))
        )
        return counts

    def _sync_calendar(self, calendar, start, end, counts):
        key = calendar["local_id"]
        # Fetch every page before applying any changes for this calendar.
        events = self.client.events(calendar["remote_id"], start, end)
        if any(
            not isinstance(e, dict) or not isinstance(e.get("id"), str) or not e["id"]
            for e in events
        ):
            raise CalendarSyncError("invalid_remote_event")
        remote = {e["id"]: e for e in events}
        if len(remote) != len(events):
            raise CalendarSyncError("duplicate_remote_event")
        identities = [(e["uid"], e.get("recurrence_id", "")) for e in events if e.get("uid")]
        if len(set(identities)) != len(identities):
            raise CalendarSyncError("duplicate_remote_event")
        # A valid first page/event must not be committed before a later
        # malformed time or payload makes the calendar snapshot unusable.
        converted = {}
        for event in events:
            self._check()
            if not event.get("cancelled"):
                converted[event["id"]] = self.client.to_task(event, self.zone)
        pending_deletes = {
            row[0]
            for row in self.repo.conn.execute(
                "SELECT transaction_id FROM calendar_sync_pending_delete WHERE calendar_id=?",
                (key,),
            )
        }
        transactions = Counter(
            e["transaction_id"]
            for e in events
            if isinstance(e.get("transaction_id"), str) and e["transaction_id"]
        )
        if any(transactions[transaction] > 1 for transaction in pending_deletes):
            raise CalendarSyncError("duplicate_remote_event")
        links = self.repo.links(key)
        event_links = {v["event_id"]: v for v in links.values() if v["event_id"]}
        pending_creates = {v["transaction_id"]: v for v in links.values() if not v["event_id"]}
        queued = {
            r[0]
            for r in self.repo.conn.execute(
                "SELECT event_id FROM calendar_sync_delete_queue WHERE calendar_id=?", (key,)
            )
        }
        for event in events:
            self._check()
            if event["id"] in queued or event.get("cancelled"):
                continue
            link = event_links.get(event["id"])
            if link:
                continue
            pending = pending_creates.get(event.get("transaction_id"))
            if pending and self.repo.task(pending["task_id"]):
                with self.repo.atomic():
                    self._check()
                    current = self.repo.task(pending["task_id"])
                    if not current or current["calendar_id"] != key or not self._selected(key):
                        continue
                    self.repo.link(
                        pending["task_id"],
                        key,
                        event["id"],
                        event.get("etag"),
                        fingerprint(converted[event["id"]]),
                        pending["transaction_id"],
                        remote=event,
                    )
                continue
            if self._recover_resource_identity(key, event, remote):
                continue
            task = converted[event["id"]]
            with self.repo.atomic():
                self._check()
                if self._recover_pending_delete(key, event, task, transactions):
                    continue
                if not self._selected(key):
                    continue
                if self.repo.conn.execute(
                    "SELECT 1 FROM calendar_sync_delete_queue WHERE event_id=? AND calendar_id=?",
                    (event["id"], key),
                ).fetchone():
                    continue
                tid = self.repo.import_task(key, task)
                self.repo.link(
                    tid,
                    key,
                    event["id"],
                    event.get("etag"),
                    fingerprint(task),
                    str(uuid.uuid4()),
                    remote=event,
                )
            counts["imported"] += 1
        # Re-read local rows after network I/O; never overwrite a concurrent edit.
        for task in self.repo.tasks(key):
            self._check()
            tid = task["id"]
            link = self.repo.task_link(tid)
            if link and link["calendar_id"] != key:
                with self.repo.atomic():
                    self.repo.issue(tid, "calendar_move_not_supported", task)
                continue
            if not link:
                transaction = str(uuid.uuid4())
                with self.repo.atomic():
                    current = self.repo.task(tid)
                    if (
                        not current
                        or current["calendar_id"] != key
                        or not self._selected(key)
                        or fingerprint(current) != fingerprint(task)
                    ):
                        continue
                    self.repo.link(tid, key, None, None, fingerprint(task), transaction)
                link = self.repo.links(key)[tid]
            if link["remote_deleted"]:
                continue
            try:
                if not link["event_id"]:
                    if not self._writable(key):
                        raise CalendarSyncError("calendar_read_only")
                    payload = self.client.from_task(task, self.zone)
                    with self.repo.atomic():
                        if not self._current_snapshot(tid, key, task, link):
                            continue
                        if not self._writable(key):
                            raise CalendarSyncError("calendar_read_only")
                    event = self.client.create(
                        calendar["remote_id"], payload, link["transaction_id"]
                    )
                    self._save_write(tid, key, event, task, link)
                    counts["created"] += 1
                    continue
                event = remote.get(link["event_id"])
                if event is None:
                    if fingerprint(task) == link["baseline"] and self._ended_before(task, start):
                        # Unchanged history outside the fetched window: re-reading
                        # it would cost one request per old event on every sync.
                        continue
                    event = self.client.event(link["event_id"])
                if not self._same_identity(link, event):
                    raise CalendarSyncError("remote_identity_changed")
                if event.get("cancelled"):
                    raise RemoteCalendarError(404)
                local_changed = fingerprint(task) != link["baseline"]
                fresh = converted.get(event["id"])
                if fresh is None:
                    fresh = self.client.to_task(event, self.zone)
                remote_changed = fingerprint(fresh) != link["baseline"]
                if local_changed and remote_changed:
                    with self.repo.atomic():
                        if not self._current_snapshot(tid, key, task, link):
                            continue
                        self.repo.issue(tid, "conflict", task, event)
                    continue
                if remote_changed:
                    with self.repo.atomic():
                        if not self._current_snapshot(tid, key, task, link):
                            continue
                        self.repo.apply_remote(tid, fresh)
                        self.repo.link(
                            tid,
                            key,
                            event["id"],
                            event.get("etag"),
                            fingerprint(fresh),
                            link["transaction_id"],
                            remote=event,
                        )
                        self.repo.clear_issue(tid)
                    counts["updated"] += 1
                elif local_changed:
                    if not self._writable(key):
                        raise CalendarSyncError("calendar_read_only")
                    payload = self.client.edit_payload(task, event, self.zone)
                    with self.repo.atomic():
                        if not self._current_snapshot(tid, key, task, link):
                            continue
                        if not self._writable(key):
                            raise CalendarSyncError("calendar_read_only")
                    event = self.client.update(
                        event["id"],
                        payload,
                        event.get("etag"),
                    )
                    self._save_write(tid, key, event, task, link)
                    counts["updated"] += 1
                else:
                    # Reminder/metadata changes are not a content conflict and
                    # should not be reported as a visible task modification.
                    with self.repo.atomic():
                        if not self._current_snapshot(tid, key, task, link):
                            continue
                        self.repo.link(
                            tid,
                            key,
                            event["id"],
                            event.get("etag"),
                            fingerprint(fresh),
                            link["transaction_id"],
                            remote=event,
                        )
                        self.repo.clear_issue(tid)
            except CalendarSyncError as exc:
                if self._service_failure(exc) or (
                    isinstance(exc, RemoteCalendarError) and exc.status == 403
                ):
                    raise
                with self.repo.atomic():
                    # A failed remote request can race with a local edit,
                    # move, deletion or cancellation just like a successful
                    # response. Do not invalidate a newer link/snapshot.
                    if not self._current_snapshot(tid, key, task, link):
                        continue
                    if isinstance(exc, RemoteCalendarError) and exc.status == 404:
                        if not link["event_id"]:
                            raise CalendarSyncError("calendar_access_lost") from exc
                        self.repo.conn.execute(
                            "UPDATE calendar_sync_event SET remote_deleted=1 WHERE task_id=?",
                            (tid,),
                        )
                        self.repo.issue(tid, "remote_deleted", task)
                    else:
                        self.repo.issue(tid, str(exc), task)
        self._save_meeting_links(key, events)
        if calendar["can_edit"]:
            counts["deleted"] += self._deletions(key)

    def _save_meeting_links(self, key, events):
        """Kept apart from the synced fields: a join link is never written back."""
        find = getattr(self.client, "meeting_url", None)
        if find is None:
            return
        links = {event["id"]: find(event) for event in events if not event.get("cancelled")}
        with self.repo.atomic():
            self._check()
            self.repo.save_meeting_links(key, links)

    def _recover_pending_delete(self, key, event, task, transactions):
        """Reconnect a deleted create; caller holds the writer lock before import."""
        transaction = event.get("transaction_id")
        if not transaction:
            return False
        self._check()
        pending = self.repo.conn.execute(
            "SELECT baseline FROM calendar_sync_pending_delete WHERE calendar_id=? AND transaction_id=?",
            (key, transaction),
        ).fetchone()
        if not pending:
            return False
        # Recurring CalDAV occurrences can legitimately share a transaction.
        # They are ambiguous only when reconnecting this pending deletion.
        if transactions[transaction] != 1:
            raise CalendarSyncError("duplicate_remote_event")
        if not self._selected(key):
            return True
        # The original response/revision was never received. A changed
        # payload needs explicit review before any remote deletion.
        error = "delete_conflict" if fingerprint(task) != pending["baseline"] else None
        self.repo.conn.execute(
            "INSERT OR IGNORE INTO calendar_sync_delete_queue(event_id,calendar_id,etag,remote_uid,recurrence_id,error,remote_json) VALUES(?,?,?,?,?,?,?)",
            (
                event["id"],
                key,
                event.get("etag"),
                event.get("uid"),
                event.get("recurrence_id"),
                error,
                json.dumps(event, ensure_ascii=False) if error else None,
            ),
        )
        self.repo.conn.execute(
            "DELETE FROM calendar_sync_pending_delete WHERE calendar_id=? AND transaction_id=?",
            (key, transaction),
        )
        return True

    def _recover_resource_identity(self, key, event, remote):
        """CalDAV URLs can change; require stable UID/recurrence and confirmed old 404."""
        if self.repo.provider != "caldav" or not event.get("uid"):
            return False
        params = (key, event["uid"], event.get("recurrence_id", ""))
        links = list(
            self.repo.conn.execute(
                "SELECT * FROM calendar_sync_event WHERE calendar_id=? AND remote_uid=? AND COALESCE(recurrence_id,'')=?",
                params,
            )
        )
        queue = list(
            self.repo.conn.execute(
                "SELECT * FROM calendar_sync_delete_queue WHERE calendar_id=? AND remote_uid=? AND COALESCE(recurrence_id,'')=?",
                params,
            )
        )
        candidates = links + queue
        if not candidates:
            return False
        if len(candidates) != 1:
            raise CalendarSyncError("duplicate_remote_event")
        previous = dict(candidates[0])
        old = previous["event_id"]
        if not old or old in remote:
            raise CalendarSyncError("duplicate_remote_event")
        try:
            self.client.event(old)
        except RemoteCalendarError as exc:
            if exc.status != 404:
                raise
        else:
            raise CalendarSyncError("duplicate_remote_event")
        with self.repo.atomic():
            self._check()
            if not self._selected(key):
                return True
            if links:
                current = self.repo.task(previous["task_id"])
                if not current:
                    # Deletion can race with the old URL's 404 verification.
                    self.repo.conn.execute(
                        "UPDATE calendar_sync_delete_queue SET event_id=? WHERE calendar_id=? AND event_id=? AND remote_uid=? AND COALESCE(recurrence_id,'')=?",
                        (
                            event["id"],
                            key,
                            old,
                            previous["remote_uid"],
                            previous["recurrence_id"] or "",
                        ),
                    )
                    return True
                if self.repo.task_link(previous["task_id"]) != previous:
                    return True
                if current["calendar_id"] != key:
                    self.repo.issue(previous["task_id"], "calendar_move_not_supported", current)
                    return True
                self.repo.conn.execute(
                    "UPDATE calendar_sync_event SET event_id=?,etag=?,remote_deleted=0 WHERE task_id=?",
                    (event["id"], event.get("etag"), previous["task_id"]),
                )
                self.repo.conn.execute(
                    "DELETE FROM calendar_sync_issue WHERE task_id=? AND kind='remote_deleted'",
                    (previous["task_id"],),
                )
            else:
                current = self.repo.conn.execute(
                    "SELECT * FROM calendar_sync_delete_queue WHERE calendar_id=? AND event_id=?",
                    (key, old),
                ).fetchone()
                if current and dict(current) == previous:
                    # Preserve the old ETag: relocation must never bypass deletion conflicts.
                    self.repo.conn.execute(
                        "UPDATE calendar_sync_delete_queue SET event_id=? WHERE calendar_id=? AND event_id=?",
                        (event["id"], key, old),
                    )
        return True

    @staticmethod
    def _ended_before(task, start):
        """Stored times are local wall clock; a day of margin covers any zone."""
        try:
            ended = date.fromisoformat(str(task.get("end_date") or task.get("deadline") or "")[:10])
        except ValueError:
            return False
        return ended < datetime.fromisoformat(start).date() - timedelta(days=1)

    def _selected(self, key):
        return (
            self.repo.conn.execute(
                "SELECT 1 FROM calendar c JOIN calendar_sync_calendar s ON s.local_id=c.id WHERE c.id=? AND c.is_active=1 AND s.account_id=?",
                (key, self.account),
            ).fetchone()
            is not None
        )

    def _current_snapshot(self, tid, key, task, link):
        """Read under the writer lock; content alone cannot detect a calendar move."""
        self._check()
        current, current_link = self.repo.task(tid), self.repo.task_link(tid)
        return (
            current
            and current["calendar_id"] == key
            and current_link == link
            and self._selected(key)
            and fingerprint(current) == fingerprint(task)
        )

    def _writable(self, key):
        # Selection and metadata can change while conversion/network reads run.
        # Both permission stores must still authorize this account's write.
        return (
            self.repo.conn.execute(
                "SELECT 1 FROM calendar c JOIN calendar_sync_calendar s ON s.local_id=c.id "
                "WHERE c.id=? AND c.is_active=1 AND s.account_id=? AND s.can_edit=1 "
                "AND c.access_role IN ('owner','writer')",
                (key, self.account),
            ).fetchone()
            is not None
        )

    def _save_write(self, tid, key, event, task, link):
        with self.repo.atomic():
            current = self.repo.task(tid)
            if not current:
                # A user deleted this row while the HTTP write was in flight.
                self.repo.conn.execute(
                    "INSERT INTO calendar_sync_delete_queue(event_id,calendar_id,etag,remote_uid,recurrence_id) VALUES(?,?,?,?,?) ON CONFLICT(calendar_id,event_id) DO UPDATE SET etag=excluded.etag,remote_uid=COALESCE(excluded.remote_uid,remote_uid),recurrence_id=COALESCE(excluded.recurrence_id,recurrence_id)",
                    (
                        event["id"],
                        key,
                        event.get("etag"),
                        event.get("uid"),
                        event.get("recurrence_id"),
                    ),
                )
                self.repo.conn.execute("DELETE FROM calendar_sync_event WHERE task_id=?", (tid,))
                self.repo.conn.execute(
                    "DELETE FROM calendar_sync_pending_delete WHERE calendar_id=? AND transaction_id=?",
                    (key, link["transaction_id"]),
                )
                return
            canonical = self.client.to_task(event, self.zone)
            if current["calendar_id"] == key and fingerprint(current) == fingerprint(task):
                # Store server defaults (for example a missing end time) only if
                # the user has not edited again while the HTTP request was running.
                self.repo.apply_remote(tid, canonical)
            self.repo.link(
                tid,
                key,
                event["id"],
                event.get("etag"),
                fingerprint(canonical),
                link["transaction_id"],
                remote=event,
            )
            if current["calendar_id"] != key:
                self.repo.issue(tid, "calendar_move_not_supported", current)
            else:
                self.repo.clear_issue(tid)

    def _same_identity(self, link, event):
        if self.repo.provider != "caldav" or not link["remote_uid"]:
            return True
        return (link["remote_uid"], link["recurrence_id"] or "") == (
            event.get("uid"),
            event.get("recurrence_id", ""),
        )

    def _deletions(self, key):
        count = 0
        # A conflict recorded before its remote revision was kept is re-read
        # once for review; it is never deleted without the user's confirmation.
        queue = list(
            self.repo.conn.execute(
                "SELECT * FROM calendar_sync_delete_queue WHERE calendar_id=? AND attempts<5 AND (COALESCE(error,'') NOT IN ('event_read_only','delete_conflict') OR (error='delete_conflict' AND remote_json IS NULL))",
                (key,),
            )
        )
        for row in queue:
            self._check()
            event = None
            try:
                event = self.client.event(row["event_id"])
                with self.repo.atomic():
                    self._check()
                    current = self.repo.conn.execute(
                        "SELECT * FROM calendar_sync_delete_queue WHERE calendar_id=? AND event_id=?",
                        (key, row["event_id"]),
                    ).fetchone()
                    if not current or dict(current) != dict(row):
                        # The user may have kept the remote event or changed
                        # the retry decision while its revision was fetched.
                        continue
                    if not self._selected(key):
                        break
                    if not self._writable(key):
                        raise CalendarSyncError("calendar_read_only")
                    if (
                        row["error"] == "delete_conflict"
                        or not self._same_identity(row, event)
                        or event.get("etag") != row["etag"]
                    ):
                        raise CalendarSyncError("delete_conflict")
                self.client.delete(row["event_id"], row["etag"])
            except RemoteCalendarError as exc:
                if exc.status != 404:
                    if self._service_failure(exc):
                        raise
                    self._delete_failure(row, str(exc))
                    if exc.status == 403:
                        raise
                    continue
            except CalendarSyncError as exc:
                if self._service_failure(exc):
                    raise
                self._delete_failure(
                    row, str(exc), event if str(exc) == "delete_conflict" else None
                )
                continue
            with self.repo.atomic():
                self.repo.conn.execute(
                    "DELETE FROM calendar_sync_delete_queue WHERE event_id=? AND calendar_id=?",
                    (row["event_id"], key),
                )
            count += 1
        return count

    def _delete_failure(self, row, code, remote=None):
        # A conflict keeps the remote revision so the user can review it.
        with self.repo.atomic():
            self.repo.conn.execute(
                "UPDATE calendar_sync_delete_queue SET attempts=attempts+1,error=?,remote_json=? WHERE event_id=? AND calendar_id=?",
                (
                    code,
                    json.dumps(remote, ensure_ascii=False) if remote is not None else None,
                    row["event_id"],
                    row["calendar_id"],
                ),
            )
