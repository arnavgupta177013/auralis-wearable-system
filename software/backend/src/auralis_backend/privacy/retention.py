"""The scheduled retention job: it applies the limit the user has set for recordings.

It runs a minute after the start and then every hour, as one supervised task, and only this way: no operation
starts it, and neither a full disk nor a full database does. A run is a series of small transactions
(``persistence/retention.py``) on the store's writer thread, with a rest after each that is longer than the step took,
so that records which arrive meanwhile are written in between. The limit is read again in every step: one
that was removed or extended is respected at once, a new or shorter one from the next step or run.

Clock. Age is the difference between the UTC clock of this computer and the receipt times it gave the records. A clock
that was set forward would make recordings look old, and deleting cannot be undone. The job therefore compares the
clock with the monotonic one, before every step: when they have moved apart by more than ``CLOCK_TOLERANCE_S`` since
the last look, the run ends, and the next one, an hour later, starts from the clock as it is then. A clock that was
already wrong at the start of the application cannot be recognised.

A run that is interrupted, by a stop, a failure or a crash, is continued by the next one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionService
from ..observability import OperationalEvent, log_event
from ..persistence.retention import RetentionStep
from ..persistence.store import TelemetryStore
from ..services.idempotency import owned_write

_log = logging.getLogger("auralis_backend.privacy")

FIRST_RUN_S: Final = 60.0
INTERVAL_S: Final = 3600.0
#: Rows erased by one transaction.
STEP_ROWS: Final = 250
#: The rest after a step: at least this long, and this many times as long as the step took.
PAUSE_S: Final = 0.05
REST: Final = 2.0
CLOCK_TOLERANCE_S: Final = 300.0

RETENTION_COUNTERS: Final = ("runs", "sessions_expired", "rows_erased", "failures", "clock_changes")

Outcome = Literal["completed", "clock_changed", "failed", "unavailable", "running"]


@dataclass
class RetentionRun:
    outcome: Outcome
    #: Sessions deleted for every reader in this run.
    expired: int = 0
    #: Sessions whose last row was erased in this run (they may have expired in an earlier one).
    erased: int = 0
    rows: int = 0
    steps: int = 0


class RetentionJob:
    def __init__(
        self,
        *,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._utc, self._mono = utc_now, monotonic
        self.counters = Counters(RETENTION_COUNTERS)
        self.store: TelemetryStore | None = None
        self.ingestion: IngestionService | None = None
        self._busy = False
        self._wall_at, self._mono_at = utc_now(), monotonic()

    def start(self, store: TelemetryStore | None, ingestion: IngestionService | None) -> None:
        self.store, self.ingestion = store, ingestion
        self._wall_at, self._mono_at = self._utc(), self._mono()

    async def run(self) -> None:
        """The supervised task. Cancelling it ends it after the step that is being written."""
        await asyncio.sleep(FIRST_RUN_S)
        while True:
            await self.apply()
            await asyncio.sleep(INTERVAL_S)

    async def apply(self) -> RetentionRun:
        """One run. Never two at a time."""
        store, ingestion = self.store, self.ingestion
        if self._busy:
            return RetentionRun("running")
        if store is None or ingestion is None or not store.is_open:
            return RetentionRun("unavailable")
        self._busy = True
        run = RetentionRun("completed")
        try:
            await self._steps(store, ingestion, run)
        except Exception as e:  # noqa: BLE001 - whatever it is, the next run goes on
            run.outcome = "failed"
            self.counters.add("failures")
            log_event(_log, OperationalEvent.RETENTION_FAILED, logging.ERROR, exception_type=type(e).__name__)
        finally:
            self._busy = False
            self.counters.add("runs")
            self.counters.add("sessions_expired", run.expired)
            self.counters.add("rows_erased", run.rows)
        if run.expired or run.erased:
            log_event(_log, OperationalEvent.RETENTION_APPLIED, sessions=run.expired, erased=run.erased, rows=run.rows)
        return run

    async def _steps(self, store: TelemetryStore, ingestion: IngestionService, run: RetentionRun) -> None:
        now = self._utc()
        while True:
            if self._clock_changed():
                run.outcome = "clock_changed"
                self.counters.add("clock_changes")
                log_event(_log, OperationalEvent.RETENTION_SKIPPED, logging.WARNING, reason="clock_changed")
                return
            began = time.perf_counter()
            step = await owned_write(ingestion, _nobody_waits, _step, store, now)
            if not step.worked:
                return
            run.steps += 1
            run.expired += step.expired is not None
            run.erased += step.erased is not None
            run.rows += step.rows
            await asyncio.sleep(max(PAUSE_S, REST * (time.perf_counter() - began)))

    def _clock_changed(self) -> bool:
        """Whether the clock has moved by itself since the last look, which is this one from now on."""
        wall, mono = self._utc(), self._mono()
        drift = (wall - self._wall_at).total_seconds() - (mono - self._mono_at)
        self._wall_at, self._mono_at = wall, mono
        return abs(drift) > CLOCK_TOLERANCE_S


def _step(store: TelemetryStore, now: datetime) -> RetentionStep:
    return store.retention_step(now, limit=STEP_ROWS)


def _nobody_waits(_: BaseException | None) -> None:
    """The step was written to its end after the task had been cancelled; the next run goes on from there."""
