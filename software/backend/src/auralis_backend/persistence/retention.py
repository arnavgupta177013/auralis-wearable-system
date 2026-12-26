"""How long recordings are kept: the stored setting, and the expiry of whole sessions in bounded steps.

A session expires as a whole, once its last record is older than the limit and no connection records into it. Deleting
the records of a long session takes seconds, and the store has one writer, so it is not done in one transaction:

1. the session is **marked** (``recording_sessions.expiring_at``). The same transaction appends its tombstone, raises
   the feed floor and writes the deletion audit. From this commit on no read returns the session or anything of it, and
   the user sees it as deleted. The limit is read in this very transaction, so a limit that was removed or extended a
   moment ago is respected;
2. its rows are **erased**, a bounded number in each transaction, and the marked row last.

An erasure that was interrupted (a stop, a crash, a full disk) goes on at the next step, whatever the setting is by
then: the session is gone for every reader since step 1. A marked session no longer holds its place as the session of
its boot: should the device continue that boot, a new session begins.

Nothing here frees space for its own sake, and nothing runs unless the user has set a limit. The pages of erased rows
are overwritten in the database (``secure_delete``) and used again; the file does not shrink. Backups keep what they
hold until they are replaced.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import Connection, delete, func, insert, select, update

from .consent import RETENTION_TOPIC, audit
from .schema import (
    change_log,
    deletion_audit,
    gaps,
    recording_sessions,
    records,
    retention_settings,
    storage_metadata,
    user_annotations,
)

#: The operational log setting until the user chooses one (backend-architecture.md section 5.1).
DEFAULT_LOGS_DAYS: Final = 14
#: ``recording_sessions.termination_cause`` of a marked session (never returned: no read returns the session).
EXPIRED: Final = "retention_expired"


@dataclass(frozen=True)
class StoredRetention:
    #: None: recordings are kept.
    records_days: int | None
    logs_days: int
    #: None: never set.
    changed_at: str | None


@dataclass(frozen=True)
class RetentionStep:
    """What one transaction did."""

    #: The session marked in this step.
    expired: str | None = None
    #: Records, gaps and annotations erased in this step.
    rows: int = 0
    #: The session whose last row went in this step.
    erased: str | None = None

    @property
    def worked(self) -> bool:
        return self.expired is not None or self.rows > 0 or self.erased is not None


def read_settings(conn: Connection) -> StoredRetention:
    r = conn.execute(select(retention_settings)).one()
    return StoredRetention(r.records_days, r.logs_days, r.changed_at)


def replace_settings(conn: Connection, records_days: int | None, logs_days: int, now: str) -> StoredRetention:
    before = read_settings(conn)
    if (before.records_days, before.logs_days) == (records_days, logs_days):
        return before
    return _store(conn, StoredRetention(records_days, logs_days, now), "replaced")


def clear_limit(conn: Connection, now: str) -> None:
    """After a restore: the limit of an old copy would delete recordings under a decision that may have been revised
    since. Deleting cannot be undone, keeping can: recordings are kept until the user sets a limit again."""
    before = read_settings(conn)
    if before.records_days is not None:
        _store(conn, StoredRetention(None, before.logs_days, now), "cleared_by_restore")


def _store(conn: Connection, s: StoredRetention, change: str) -> StoredRetention:
    values = {"records_days": s.records_days, "logs_days": s.logs_days, "changed_at": s.changed_at}
    conn.execute(update(retention_settings).values(**values))
    days = "none" if s.records_days is None else s.records_days
    audit(conn, str(s.changed_at), RETENTION_TOPIC, change, f"records_days={days} logs_days={s.logs_days}")
    return s


# --------------------------------------------------------------------------------------------------- expiry
def step(conn: Connection, cutoff: Callable[[int], str], stamp: str, limit: int) -> RetentionStep:
    """One bounded transaction: erase up to ``limit`` rows of a marked session, or mark the next one that expired.
    ``cutoff``: the instant before which a last record is older than so many days, as stored (UTC)."""
    if (erased := erase_marked(conn, limit)).worked:
        return erased
    days = read_settings(conn).records_days
    if days is None:
        return RetentionStep()
    return _mark_next(conn, cutoff(days), stamp)


def erase_marked(conn: Connection, limit: int) -> RetentionStep:
    s = recording_sessions.c
    marked = conn.execute(select(s.id, s.session_id).where(s.expiring_at.is_not(None)).order_by(s.id)).first()
    return RetentionStep() if marked is None else _erase(conn, marked, limit)


def _mark_next(conn: Connection, cutoff: str, stamp: str) -> RetentionStep:
    s = recording_sessions.c
    due = conn.execute(
        select(s.id, s.session_id, s.device_pk, s.origin, s.stored_records)
        .where(s.state != "active", s.expiring_at.is_(None), s.last_received_at < cutoff)
        .order_by(s.last_received_at, s.id)
        .limit(1)
    ).one_or_none()
    if due is None:
        return RetentionStep()
    gone_gaps, gone_notes = (
        conn.execute(select(func.count()).select_from(t).where(t.c.recording_session_pk == due.id)).scalar_one()
        for t in (gaps, user_annotations)
    )
    conn.execute(
        update(recording_sessions)
        .where(s.id == due.id)
        # the negative generation frees (device, boot, generation) for a session that continues this boot
        .values(expiring_at=stamp, state="closed", termination_cause=EXPIRED, boot_generation=-due.id)
    )
    leave_feed(conn, due, stamp)
    conn.execute(
        insert(deletion_audit).values(
            at=stamp,
            reason="retention",
            sessions_deleted=1,
            records_deleted=due.stored_records,
            gaps_deleted=gone_gaps,
            annotations_deleted=gone_notes,
        )
    )
    return RetentionStep(expired=due.session_id)


def leave_feed(conn: Connection, session: Any, stamp: str) -> None:
    """Announce that ``session`` is deleted: raise the feed floor above its last change, so a cursor from before then
    expires, and append its tombstone."""
    c, m = change_log.c, storage_metadata.c
    last = conn.execute(select(func.max(c.change_seq)).where(c.session_id == session.session_id)).scalar_one()
    if last is not None:
        floor = conn.execute(select(m.value).where(m.name == "feed_floor")).scalar_one()
        conn.execute(update(storage_metadata).where(m.name == "feed_floor").values(value=str(max(int(floor), last))))
    conn.execute(
        insert(change_log).values(
            device_pk=session.device_pk,
            origin=session.origin,
            kind="tombstone",
            entity_ref=session.session_id,
            session_id=None,
            committed_at=stamp,
        )
    )


def _erase(conn: Connection, marked: Any, limit: int) -> RetentionStep:
    """The newest changes of the session with what they announce (a conflicting record before the one it refers to),
    then its annotations, then the session with its hours."""
    c = change_log.c
    changes = conn.execute(
        select(c.change_seq, c.kind, c.entity_ref)
        .where(c.session_id == marked.session_id)
        .order_by(c.change_seq.desc())
        .limit(limit)
    ).all()
    if changes:
        gone = conn.execute(
            delete(records).where(records.c.id.in_([int(x.entity_ref) for x in changes if x.kind == "record"]))
        ).rowcount
        gone += conn.execute(
            delete(gaps).where(gaps.c.gap_id.in_([x.entity_ref for x in changes if x.kind == "gap"]))
        ).rowcount
        conn.execute(delete(change_log).where(c.change_seq.in_([x.change_seq for x in changes])))
        return RetentionStep(rows=max(gone, 1))  # a step that only removed announcements worked too
    a = user_annotations.c
    notes = select(a.id).where(a.recording_session_pk == marked.id).order_by(a.id).limit(limit)
    if gone := conn.execute(delete(user_annotations).where(a.id.in_(notes))).rowcount:
        return RetentionStep(rows=gone)
    conn.execute(delete(recording_sessions).where(recording_sessions.c.id == marked.id))
    return RetentionStep(erased=marked.session_id)
