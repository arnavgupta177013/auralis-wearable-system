"""Ownership of the interpreter's garbage collector state.

A full collection of CPython's cyclic collector stops every thread while it visits each tracked object. Most of them
are modules, models and routes that live as long as the server, so a request could wait for the length of a visit to
all of them. ``gc.freeze`` moves what exists to the collector's permanent generation, which is not visited.

That generation belongs to the whole interpreter: it cannot be frozen or released for one application only. It is
therefore used only where the process is dedicated to the server (``serve``; ``create_app(dedicated_process=True)``),
and only by one ``StartupObjects`` at a time. A claim changes nothing and reports why when

* another application of this process holds the generation,
* somebody has frozen objects already (they could not be told apart when they are released), or
* automatic collection is switched off (no full collection interrupts a request, and none is forced on the caller).

A holder releases only what it froze. Whether automatic collection is on and its thresholds are never changed.

Limits. The objects in the permanent generation include everything that existed at the claim, also what the
application did not create; a cycle among them that is dropped later is freed only after the release. CPython reports
the number of frozen objects, not their owner: that somebody else froze more while an application held the generation
is seen by a higher number at the release (nothing is then released), but not if as many frozen objects were freed
meanwhile. Code in a dedicated process must not freeze or unfreeze by itself.
"""

from __future__ import annotations

import gc
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from enum import StrEnum
from types import TracebackType
from typing import Final, Self

from fastapi import FastAPI

from .observability import OperationalEvent, get_logger, log_event

_log = get_logger(__name__)

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]

#: Held by the one ``StartupObjects`` of this interpreter that may freeze and release.
_HOLDER: Final = threading.Lock()


class Claim(StrEnum):
    """What became of a claim."""

    PERMANENT = "permanent"
    REFUSED_HELD = "refused_held_by_another_application"
    REFUSED_FROZEN = "refused_already_frozen"
    REFUSED_DISABLED = "refused_collection_disabled"


class StartupObjects:
    """The right to keep what exists at the ``claim`` from the collector until the ``with`` block ends."""

    def __init__(self) -> None:
        self._holding = False
        self._frozen = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.release()

    def claim(self) -> Claim:
        if not _HOLDER.acquire(blocking=False):
            return Claim.REFUSED_HELD
        self._holding = True
        if not gc.isenabled():
            self.release()
            return Claim.REFUSED_DISABLED
        if gc.get_freeze_count():
            self.release()
            return Claim.REFUSED_FROZEN
        gc.collect()  # what is garbage already must not become permanent
        gc.freeze()
        self._frozen = gc.get_freeze_count()
        return Claim.PERMANENT

    def release(self) -> None:
        """Give the frozen objects back to the collector. Without a successful claim this does nothing."""
        if not self._holding:
            return
        frozen, self._frozen, self._holding = self._frozen, 0, False
        try:
            if frozen and gc.get_freeze_count() > frozen:  # theirs cannot be told from ours
                log_event(
                    _log,
                    OperationalEvent.COLLECTOR_RELEASE_WITHHELD,
                    logging.WARNING,
                    reason="frozen_by_another_caller",
                )
            elif frozen:
                gc.unfreeze()
        finally:
            _HOLDER.release()


def startup_objects_permanent(lifespan: Lifespan) -> Lifespan:
    """``lifespan`` of an application whose process is dedicated to it. What exists once it has started is kept from
    the collector until it has stopped, whichever way it stops. A start that fails claims nothing."""

    @asynccontextmanager
    async def wrapped(app: FastAPI) -> AsyncIterator[None]:
        with StartupObjects() as startup:
            async with lifespan(app):
                claim = startup.claim()
                level = logging.INFO if claim is Claim.PERMANENT else logging.WARNING
                log_event(_log, OperationalEvent.COLLECTOR_STARTUP_OBJECTS, level, outcome=claim.value)
                yield

    return wrapped
