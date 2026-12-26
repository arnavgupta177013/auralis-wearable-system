"""The queries of the session analytics and trends (``analytics/service.py``).

Every function works on the connection of one snapshot, so the numbers of one answer describe one committed state, and
none runs once per window, episode or bucket. No answer is stored. Revision 0005 gives them:

* ``window_hours``: the windows of each session by hour of receipt, counted by a trigger in the statement that stores a
  window and deleted with their session. A trend adds these up;
* ``ix_records_window_outcome``: the state, the smoothed alert, the receipt time and the sequence number of a window.
  Listing the positive windows and counting the cut ends of a trend read index entries, not the encrypted payloads;
* ``ix_records_withheld_reasons``: the reason bits of the withheld windows.

Windows named by their number are looked up in the index of the positions (session, type, number), which is older.

A conflicting re-delivery (``is_conflict``) is never counted: the first stored record of a window is the one the
coverage of its session counts (``persistence/store.py``).
"""

from __future__ import annotations

import json
from collections.abc import Generator, Iterable, Iterator, Sequence
from datetime import datetime
from itertools import islice
from typing import Any, Final, NamedTuple

from sqlalchemy import CTE, ColumnElement, Connection, Select, and_, func, literal_column, select

from ..analytics.rules import whole_hours
from ..domain.common import DataOrigin
from .schema import (
    KEPT,
    REASON_BITS_SQL,
    SMOOTHED_ALERT_SQL,
    devices,
    gaps,
    recording_sessions,
    records,
    window_hours,
)
from .store import iso

#: Sequence numbers looked up by one statement.
LOOKUP_BATCH: Final = 500
#: Rows of a long result held at a time.
FETCH_BATCH: Final = 1_000

# Written out, not bound: SQLite uses a partial index only when it can read the constant.
_IS_WINDOW: Final = records.c.record_type == literal_column("'inference'")
_COUNTS: Final = records.c.is_conflict == literal_column("0")
#: The same as ``_IS_WINDOW`` for a window named by its number. The sign hides the constant, so SQLite cannot use a
#: partial index: it would prefer ``ix_records_window_outcome``, which holds the number last, and read every window of
#: the session for each statement.
_IS_WINDOW_AT: Final = records.c.record_type == literal_column("+'inference'")
_SMOOTHED_ALERT: Final[ColumnElement[Any]] = literal_column(SMOOTHED_ALERT_SQL)


class BucketCounts(NamedTuple):
    valid: int
    withheld: int
    not_ready: int
    positive: int


class AnalyticsRepository:
    # ------------------------------------------------------------------------------------------ one session
    @staticmethod
    def positive_sequence(conn: Connection, session_pk: int) -> Generator[int, None, None]:
        """The sequence numbers of the valid windows whose smoothed alert was positive, ascending. They are fetched as
        they are used: close the generator to end the query early."""
        q = (
            select(records.c.device_seq)
            .where(
                records.c.recording_session_pk == session_pk,
                _IS_WINDOW,
                _COUNTS,
                records.c.inference_state == "valid",
                literal_column("1") == _SMOOTHED_ALERT,
            )
            # The sign keeps SQLite from choosing an index that yields this order but not the alert: it would open the
            # payload of every valid window to save sorting the few positive ones.
            .order_by(literal_column("+device_seq"))
        )
        with conn.execute(q, execution_options={"yield_per": FETCH_BATCH}) as rows:
            for seq in rows.scalars():
                yield int(seq)

    @staticmethod
    def window_ends(conn: Connection, session_pk: int, sequence: Iterable[int]) -> dict[int, str]:
        """When the stored windows among ``sequence`` ended, by sequence number: each a ``TimeEstimate`` as JSON."""
        return dict(_look_up(conn, session_pk, sequence, func.json_extract(records.c.payload_json, "$.window_end")))

    @staticmethod
    def window_states(conn: Connection, session_pk: int, sequence: Iterable[int]) -> dict[int, str]:
        """The inference state of the stored windows among ``sequence``, by sequence number."""
        return dict(_look_up(conn, session_pk, sequence, records.c.inference_state))

    @staticmethod
    def next_sequence(conn: Connection, session_pk: int) -> int:
        """The lowest sequence number after every window the session's own records show the device to have produced:
        those stored, those a session start counts and those a gap names. All three are immutable, so what they say
        about a finished session stays true whatever the device does later."""
        starts = func.json_extract(records.c.payload_json, "$.session_start.next_inference_seq")
        missing = func.json_extract(gaps.c.payload_json, "$.last_missing_seq")
        evidence = (
            select(func.max(records.c.device_seq) + 1).where(records.c.recording_session_pk == session_pk, _IS_WINDOW),
            select(func.max(starts)).where(
                records.c.recording_session_pk == session_pk, records.c.record_type == "session_start"
            ),
            select(func.max(missing) + 1).where(
                gaps.c.recording_session_pk == session_pk, gaps.c.record_type == "inference"
            ),
        )
        return max(conn.execute(q).scalar_one() or 0 for q in evidence)

    @staticmethod
    def withheld_reason_bits(conn: Connection, session_pk: int) -> dict[int, int]:
        """The number of withheld windows for each combination of reason bits."""
        bits: ColumnElement[Any] = literal_column(REASON_BITS_SQL)
        rows = conn.execute(
            select(bits, func.count())
            .where(
                records.c.recording_session_pk == session_pk,
                records.c.inference_state == literal_column("'withheld'"),
                _COUNTS,
            )
            .group_by(bits)
        )
        return {int(value): int(n) for value, n in rows}

    @staticmethod
    def calibration_outcomes(conn: Connection, session_pk: int) -> dict[str, int]:
        """The number of finished calibrations for each outcome the device reported."""
        kind = func.json_extract(records.c.payload_json, "$.event.payload.kind")
        outcome = func.json_extract(records.c.payload_json, "$.event.payload.outcome")
        rows = conn.execute(
            select(outcome, func.count())
            .where(
                records.c.recording_session_pk == session_pk,
                records.c.record_type == "event",
                _COUNTS,
                # Most events are of another kind: a search of the text is cheaper than reading it as JSON.
                func.instr(records.c.payload_json, "calibration") > 0,
                kind == "calibration",
            )
            .group_by(outcome)
            .order_by(outcome)
        )
        return {str(name): int(n) for name, n in rows}

    @staticmethod
    def gaps(conn: Connection, session_pk: int) -> int:
        q = select(func.count()).select_from(gaps).where(gaps.c.recording_session_pk == session_pk)
        return int(conn.execute(q).scalar_one())

    @staticmethod
    def conflicts(conn: Connection, session_pk: int) -> int:
        """Windows that were delivered again with other content (stored, not counted)."""
        q = select(func.count()).where(
            records.c.recording_session_pk == session_pk, _IS_WINDOW, records.c.is_conflict == literal_column("1")
        )
        return int(conn.execute(q).scalar_one())

    # ---------------------------------------------------------------------------------------------- trends
    @staticmethod
    def windows_in(
        conn: Connection, device_id: str, origin: DataOrigin, intervals: Sequence[tuple[datetime, datetime]]
    ) -> list[BucketCounts]:
        """The windows of one device and one origin received in each half-open interval, in the order given.

        Whole hours are added up from ``window_hours``, in one statement. What is left at the cut ends of the range (at
        most two parts, each inside one hour) is counted in the index of the records, in a second one, for the sessions
        that have a window in that hour. Both read the same snapshot."""
        totals = [BucketCounts(0, 0, 0, 0)] * len(intervals)
        hours: list[tuple[int, str, str]] = []
        ends: list[tuple[int, str, str]] = []
        for i, interval in enumerate(intervals):
            whole, rest = whole_hours(interval)
            if whole is not None:
                hours.append((i, _hour(whole[0]), _hour(whole[1])))
            ends += [(i, iso(start), iso(stop)) for start, stop in rest]
        if hours:
            for i, *counts in conn.execute(_in_hours(_parts(hours), device_id, origin)):
                totals[i] = BucketCounts(*counts)
        if ends:
            for i, negative, withheld, not_ready, positive in conn.execute(
                _in_records(_parts(ends), device_id, origin)
            ):
                t = totals[i]
                totals[i] = BucketCounts(
                    t.valid + negative + positive, t.withheld + withheld, t.not_ready + not_ready, t.positive + positive
                )
        return totals


def _look_up(
    conn: Connection, session_pk: int, sequence: Iterable[int], what: ColumnElement[Any]
) -> Iterator[tuple[int, Any]]:
    """``what`` of each stored window whose number is in ``sequence``, which is taken a batch at a time."""
    wanted = iter(sequence)
    while batch := list(islice(wanted, LOOKUP_BATCH)):
        q = select(records.c.device_seq, what).where(
            records.c.recording_session_pk == session_pk, _IS_WINDOW_AT, _COUNTS, records.c.device_seq.in_(batch)
        )
        for seq, value in conn.execute(q).all():  # at once: row by row takes a quarter longer
            yield int(seq), value


def _hour(at: datetime) -> str:
    """The hour of a receipt time as ``window_hours`` names it."""
    return iso(at)[:13]


def _parts(parts: list[tuple[int, str, str]]) -> CTE:
    """(position, start, stop) as rows of the statement: one parameter whatever their number."""
    value = func.json_each(json.dumps(parts)).table_valued("value").c.value
    columns = [func.json_extract(value, f"$[{i}]").label(n) for i, n in enumerate(("position", "start", "stop"))]
    return select(*columns).cte("part").prefix_with("MATERIALIZED")


def _in_hours(part: CTE, device_id: str, origin: DataOrigin) -> Select[Any]:
    """The sums of the hours in each part. Each session is met only by the parts between its first and last hour."""
    s, h = recording_sessions, window_hours

    def edge(which: Any) -> ColumnElement[Any]:
        found: ColumnElement[Any] = (
            select(which(h.c.hour)).where(h.c.recording_session_pk == s.c.id).correlate(s).scalar_subquery()
        )
        return found

    session = (
        select(s.c.id.label("pk"), edge(func.min).label("first"), edge(func.max).label("last"))
        .join(devices, devices.c.id == s.c.device_pk)
        .where(devices.c.device_id == device_id, s.c.origin == origin.value, KEPT)
        .cte("session")
        .prefix_with("MATERIALIZED")
    )
    met = and_(session.c.last >= part.c.start, session.c.first < part.c.stop)
    inside = and_(h.c.recording_session_pk == session.c.pk, h.c.hour >= part.c.start, h.c.hour < part.c.stop)
    counts = (h.c.windows_valid, h.c.windows_withheld, h.c.windows_not_ready, h.c.windows_positive)
    return (
        select(part.c.position, *(func.sum(c) for c in counts))
        .select_from(part.join(session, met).join(h, inside))
        .group_by(part.c.position)
    )


def _in_records(part: CTE, device_id: str, origin: DataOrigin) -> Select[Any]:
    """The negative, withheld, not ready and positive windows received in each part of an hour: four range counts in the
    index for each session."""
    s, h = recording_sessions, window_hours

    def count(state: str, alert: ColumnElement[bool]) -> ColumnElement[int]:
        found: ColumnElement[int] = (
            select(func.count())
            .select_from(records)
            .where(
                records.c.recording_session_pk == h.c.recording_session_pk,
                _IS_WINDOW,
                _COUNTS,
                records.c.inference_state == state,
                alert,
                records.c.received_at >= part.c.start,
                records.c.received_at < part.c.stop,
            )
            .correlate(h, part)
            .scalar_subquery()
        )
        return found

    positive, negative = literal_column("1") == _SMOOTHED_ALERT, literal_column("0") == _SMOOTHED_ALERT
    undecided = _SMOOTHED_ALERT.is_(None)
    counts = (
        count("valid", negative),
        count("withheld", undecided),
        count("not_ready", undecided),
        count("valid", positive),
    )
    return (
        select(part.c.position, *(func.sum(c) for c in counts))
        .select_from(
            part.join(s, and_(s.c.origin == origin.value, KEPT))
            .join(devices, and_(devices.c.id == s.c.device_pk, devices.c.device_id == device_id))
            .join(h, and_(h.c.recording_session_pk == s.c.id, h.c.hour == func.substr(part.c.start, 1, 13)))
        )
        .group_by(part.c.position)
    )
