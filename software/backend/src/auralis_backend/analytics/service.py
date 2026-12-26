"""Session analytics and historical trends: the domain behind ``api/analytics.py``.

Both operations summarise stored windows. No answer is stored or cached and nothing is classified again (``rules.py``):
an answer is always that of the committed records it was asked about. Trends add up the windows of each hour, which the
store counts in the statement that stores a window and deletes with its session (``persistence/analytics.py``).

Order of the decisions. The credential, its scope, the rate limit and the query were decided by the route. Here comes
consent (``consent.py``), before anything is read, so a refusal for consent is the same whatever is stored; then the
session's device and origin, as for every operation on a session. Consent is asked again when the result is ready: it
must still be the grant the work began under, so a withdrawal while it was computed withholds it, even if the user has
consented again since.

Reads belong to ``SessionService``: one function on a worker thread in one snapshot, owned until its worker has finished
even if the request is cancelled, refused while the application stops and waited for by its shutdown.

What a summary may cost. Its time and memory follow the number of its episodes, and a session can have as many as it
has positive windows. A summary with more than ``rules.MAX_EPISODES`` is refused as a whole; no answer is ever
shortened. At most ``MAX_SUMMARIES`` are computed at a time, so the reader connections are never all taken by them, and
the others wait their turn holding neither a thread nor a connection. A turn ends with its worker, not with its
request. A worker whose request was cancelled stops at its next batch. The episodes are built and written a few at a
time, after the snapshot has ended: a single call for 20,000 of them would hold the interpreter, and so everybody else,
for as long as it takes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from threading import Event
from time import sleep
from typing import Final, Literal, TypeVar

from pydantic import TypeAdapter
from sqlalchemy import Connection

from ..auth.policy import Principal
from ..domain.application import AlertEpisode, SessionAnalytics, TrendBucket, WindowCounts
from ..domain.common import DataOrigin, TimeEstimate
from ..ingestion.metrics import Counters
from ..observability import OperationalEvent, log_event
from ..persistence.analytics import AnalyticsRepository, BucketCounts
from ..sessions.service import (
    ConsentRequiredError,
    HistoryUnavailableError,
    SessionHistoryError,
    SessionService,
    session_view,
)
from . import rules
from .consent import AnalyticsConsent, StoredConsent
from .rules import MAX_EPISODES, Run, TooManyEpisodesError

_log = logging.getLogger("auralis_backend.analytics")
_TREND: Final = TypeAdapter(list[TrendBucket])
_EPISODES: Final = TypeAdapter(list[AlertEpisode])
#: How ``SessionAnalytics`` without episodes writes them. A string value cannot contain it: its quotes are escaped.
_NO_EPISODES: Final = b'"alert_episodes":[]'
T = TypeVar("T")

#: Summaries computed at a time. Reads of the encrypted store do not run in parallel: two at once finish no more of them
#: than one after the other, but keep twice the connections and memory and delay everybody else more.
MAX_SUMMARIES: Final = 1
#: Summaries that may wait for their turn; one more is refused and can be repeated later.
MAX_WAITING: Final = 32
#: Episodes built and written at a time.
RENDER_BATCH: Final = 100
#: How long a worker rests after each of these batches. While it computes without a break, every other thread waits up
#: to 5 ms each time it needs the interpreter, and an ordinary request or a commit needs it dozens of times. A pause of
#: zero length does not hand it over reliably.
RENDER_PAUSE_S: Final = 0.0005

ANALYTICS_COUNTERS: Final = (
    "session_summaries",
    "trend_queries",
    "consent_refusals",
    "consent_failures",
    "episode_limit_refusals",
    "summaries_refused_busy",
)


class EpisodeLimitError(SessionHistoryError):
    """The session has more alert episodes than one summary may hold. Nothing of it was answered."""


class SummaryAbandonedError(SessionHistoryError):
    """The request of a summary was cancelled, and its worker has stopped before the end. Nobody receives this."""


@dataclass(frozen=True)
class TrendQuery:
    """``[start, end)`` in buckets of an hour or a day, of the records of one origin; validated by the route (order,
    number of buckets)."""

    device_id: str
    start: datetime
    end: datetime
    bucket: rules.Bucket
    origin: DataOrigin = DataOrigin.DEVICE_LIVE


@dataclass(frozen=True)
class Summary:
    """What one snapshot says about a session: everything but the episodes, and these, built when they are taken. They
    do not need the snapshot any more."""

    head: SessionAnalytics
    episodes: Iterator[AlertEpisode]


class AnalyticsService:
    def __init__(self, sessions: SessionService, consent: AnalyticsConsent | None = None) -> None:
        self.sessions = sessions
        self.consent: AnalyticsConsent = StoredConsent(sessions) if consent is None else consent
        self.repo = AnalyticsRepository()
        self.counters = Counters(ANALYTICS_COUNTERS)
        self._turns = asyncio.Semaphore(MAX_SUMMARIES)
        self._waiting = 0

    # -------------------------------------------------------------------------------------------- consent
    def consent_state(self) -> Literal["granted", "consent_required", "consent_unavailable"]:
        """Whether analytics are permitted now. An authority that fails permits nothing."""
        try:
            return "granted" if self.consent.grant() is not None else "consent_required"
        except Exception:  # noqa: BLE001 - whatever it is, it is not consent
            return "consent_unavailable"

    def _require_consent(self, principal: Principal, operation_id: str, begun: int | None = None) -> int:
        """The grant in force; refused without one, or when it is not the one the work has ``begun`` under."""
        try:
            grant = self.consent.grant()
        except Exception:  # noqa: BLE001 - whatever it is, it is not consent
            self.sessions.require_available()  # the usual cause: there is no open store to ask
            self.counters.add("consent_failures")
            log_event(_log, OperationalEvent.ANALYTICS_CONSENT_FAILED, logging.ERROR, operation=operation_id)
            raise HistoryUnavailableError("consent_unavailable") from None
        if grant is None or (begun is not None and grant != begun):
            self.counters.add("consent_refusals")
            log_event(
                _log,
                OperationalEvent.ANALYTICS_CONSENT_REQUIRED,
                operation=operation_id,
                client=principal.client_id,
                status=403,
            )
            raise ConsentRequiredError("analytics_consent_required")
        return grant

    def readiness(self) -> tuple[str, str, str]:
        """(component status, detail, state) for ``/health/ready``. Never required."""
        status, detail, state = self.sessions.readiness()
        if status != "ready":
            return status, detail, state
        consent = self.consent_state()
        if consent == "consent_unavailable":
            return "not_ready", "the consent to analytics cannot be established", consent
        if consent == "consent_required":
            return "not_ready", "served, but refused: the user has not consented to analytics", consent
        return "ready", "session analytics and trends available", "ready"

    # ------------------------------------------------------------------------------------------- summaries
    async def session_summary(self, principal: Principal, session_id: str) -> bytes:
        """The analytics of one session, as JSON."""
        op = "get_session_analytics"
        begun = self._require_consent(principal, op)
        gone = Event()

        def query(conn: Connection) -> Summary:
            session = self.sessions.visible_session(conn, principal, session_id, op)
            return self._summarise(conn, session.pk, gone)

        await self._take_turn(principal, op, begun)
        try:
            body = await self.sessions.read_snapshot(query, _write, ended=self._turns.release)
        except asyncio.CancelledError:
            gone.set()
            raise
        except EpisodeLimitError:
            self.counters.add("episode_limit_refusals")
            raise
        self._require_consent(principal, op, begun)
        self.counters.add("session_summaries")
        return body

    async def _take_turn(self, principal: Principal, op: str, begun: int) -> None:
        """Wait, in order of arrival, until this summary may be computed. Whoever returns from here has a turn, which
        ``read_snapshot`` gives back when the worker has ended."""
        self.sessions.require_available()
        if not self._turns.locked():
            await self._turns.acquire()  # at once
            return
        if self._waiting >= MAX_WAITING:
            self.counters.add("summaries_refused_busy")
            raise HistoryUnavailableError("summaries_busy")
        self._waiting += 1
        try:
            await self._turns.acquire()
        finally:
            self._waiting -= 1
        try:
            self._require_consent(principal, op, begun)  # it may have been withdrawn meanwhile
        except SessionHistoryError:
            self._turns.release()
            raise

    def _summarise(self, conn: Connection, pk: int, gone: Event | None = None) -> Summary:
        view = session_view(self.sessions.stored_session(conn, pk))
        windows = view.coverage.windows
        runs, episodes = self._episodes(conn, pk, view.session_id, gone or Event())
        positive = sum(run.windows for run in runs)
        head = SessionAnalytics(
            session_id=view.session_id,
            coverage=view.coverage,
            positive_smoothed_windows=positive,
            positive_fraction_of_valid=rules.fraction(positive, windows.valid),
            alert_episodes=[],
            withheld_reasons=rules.withheld_reasons(self.repo.withheld_reason_bits(conn, pk)),
            calibration_outcomes=self.repo.calibration_outcomes(conn, pk),
            gaps=self.repo.gaps(conn, pk),
            limitations=rules.limitations(
                origin=view.origin,
                observed=windows.observed,
                valid=windows.valid,
                missing=view.coverage.missing_windows_reported,
                unobserved_ms=view.coverage.unobserved_ms,
                conflicts=self.repo.conflicts(conn, pk),
                open_=view.open,
            ),
        )
        return Summary(head, episodes)

    def _episodes(
        self, conn: Connection, pk: int, session_id: str, gone: Event
    ) -> tuple[list[Run], Iterator[AlertEpisode]]:
        try:
            with closing(self.repo.positive_sequence(conn, pk)) as positive:
                runs = rules.positive_runs(_while_wanted(positive, gone), MAX_EPISODES)
        except TooManyEpisodesError:
            raise EpisodeLimitError("analytics_episode_limit_reached") from None
        if not runs:
            return [], iter(())
        ends = self.repo.window_ends(conn, pk, _while_wanted(_ends_of(runs), gone))
        states = self.repo.window_states(conn, pk, _while_wanted((r.last + 1 for r in runs), gone))
        # Every run but the last is followed by a window that is stored: the next run. Only the last can need more.
        last = runs[-1]
        more = last.last + 1 not in states and self.repo.next_sequence(conn, pk) > last.last + 1
        return runs, (
            AlertEpisode(
                session_id=session_id,
                first_device_seq=run.first,
                last_device_seq=run.last,
                windows=run.windows,
                interval=_interval(ends, run),
                interrupted_by=rules.interrupted_by(
                    rules.Follower(states.get(run.last + 1), later_window=run is not last or more)
                ),
            )
            for run in _while_wanted(runs, gone)
        )

    # ---------------------------------------------------------------------------------------------- trends
    async def trends(self, principal: Principal, query: TrendQuery) -> bytes:
        """The buckets of a range, as JSON, of the records of one origin; origins are never added up. A device or an
        origin the principal may not see yields what an unknown device yields: empty buckets."""
        op = "get_trends"
        begun = self._require_consent(principal, op)
        intervals = rules.trend_buckets(query.start, query.end, query.bucket)

        def count(conn: Connection) -> list[BucketCounts]:
            if not (principal.access.allows_device(query.device_id) and principal.access.allows_origin(query.origin)):
                return [BucketCounts(0, 0, 0, 0)] * len(intervals)
            return self.repo.windows_in(conn, query.device_id, query.origin, intervals)

        def render(counts: list[BucketCounts]) -> bytes:
            return _TREND.dump_json([_bucket(i, n) for i, n in zip(intervals, counts, strict=True)])

        body = await self.sessions.read_snapshot(count, render)
        self._require_consent(principal, op, begun)
        self.counters.add("trend_queries")
        return body


def _while_wanted(values: Iterable[T], gone: Event) -> Iterator[T]:
    """``values``, until nobody waits for the summary any more. That is asked once more after the last of them, so a
    session without positive windows is not summarised to its end either."""
    for value in values:
        if gone.is_set():
            raise SummaryAbandonedError("abandoned")
        yield value
    if gone.is_set():
        raise SummaryAbandonedError("abandoned")


def _interval(ends: dict[int, str], run: Run) -> TimeEstimate:
    first = TimeEstimate.model_validate_json(ends[run.first])
    return rules.episode_interval(
        first, first if run.last == run.first else TimeEstimate.model_validate_json(ends[run.last])
    )


def _write(summary: Summary) -> bytes:
    """The summary as JSON, the same bytes as if the model with all its episodes had been written at once."""
    before, after = summary.head.model_dump_json().encode("utf-8").split(_NO_EPISODES)
    parts = []
    while batch := list(islice(summary.episodes, RENDER_BATCH)):
        parts.append(_EPISODES.dump_json(batch)[1:-1])
        sleep(RENDER_PAUSE_S)
    return b"".join((before, _NO_EPISODES[:-1], b",".join(parts), b"]", after))


def _ends_of(runs: list[Run]) -> Iterator[int]:
    """The first and the last window of each run, each once."""
    for run in runs:
        yield run.first
        if run.last != run.first:
            yield run.last


def _bucket(interval: rules.Interval, n: BucketCounts) -> TrendBucket:
    return TrendBucket(
        start=interval[0],
        end=interval[1],
        windows=WindowCounts(
            observed=n.valid + n.withheld + n.not_ready, valid=n.valid, withheld=n.withheld, not_ready=n.not_ready
        ),
        positive_smoothed_windows=n.positive,
        positive_fraction_of_valid=rules.fraction(n.positive, n.valid),
    )
