"""What the gateway holds about the local user (``get_privacy_summary``), counted in one snapshot.

* **devices**: registrations, also revoked ones and those a restore brought back (their record is still held);
* **sessions**: recording sessions of every origin. A session that retention has deleted does not count, although some
  of its rows may still be waiting to be erased;
* **records**: device records in those sessions, conflicting re-deliveries included (they are stored too). Gaps, notes
  and hourly counts are not records, nor are credentials, consents and the audit;
* **oldest record**: when the first record of the oldest of those sessions was received.

A client that may see only some devices or origins gets the numbers of those alone. The size of the database would tell
it how much there is of the others, and every change of it that something was recorded; it gets an estimate from its own
records instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, func, select

from ..domain.common import DataOrigin
from .schema import KEPT, devices, recording_sessions

#: What a record takes in the database, with its indexes, feed entry and share of the pages: 30 days of a synthetic
#: device, 527,000 records in 1.3 GB (consent-privacy-retention-test-record.md).
BYTES_PER_RECORD: Final = 2_500


@dataclass(frozen=True)
class Holdings:
    devices: int
    sessions: int
    records: int
    oldest_record_at: str | None


def holdings(conn: Connection, device_ids: frozenset[str] | None, origins: Iterable[DataOrigin]) -> Holdings:
    """``device_ids`` None: every device. Reads one row for each session, never the records."""
    s, d = recording_sessions.c, devices.c
    registered = select(func.count()).select_from(devices)
    held = (
        select(func.count(), func.coalesce(func.sum(s.stored_records), 0), func.min(s.first_received_at))
        .select_from(recording_sessions)
        .where(KEPT, s.origin.in_([o.value for o in origins]))
    )
    if device_ids is not None:
        named = d.device_id.in_(sorted(device_ids))
        registered = registered.where(named)
        held = held.where(s.device_pk.in_(select(d.id).where(named)))
    sessions, records, oldest = conn.execute(held).one()
    return Holdings(conn.execute(registered).scalar_one(), sessions, records, oldest)
