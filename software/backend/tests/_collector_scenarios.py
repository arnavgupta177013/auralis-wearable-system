"""The application and the collector state of its interpreter, one scenario per process (the argument).

The state belongs to the whole interpreter, so nothing here may run inside the test process. A scenario that does not
hold ends with a traceback and status 1. Whether an object is in the permanent generation is asked of the object itself:
``gc.get_objects()`` lists every tracked object except those.
"""

from __future__ import annotations

import asyncio
import gc
import http.client
import logging
import signal
import socket
import sys
import threading
import weakref
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from typing import Any

import auralis_backend.__main__ as cli
from auralis_backend import app as app_module
from auralis_backend.collector import Claim, StartupObjects
from auralis_backend.settings import Settings

THRESHOLDS = (500, 7, 9)  # not the defaults
SCENARIOS: dict[str, Callable[[], Any]] = {}


def scenario(f: Callable[[], Any]) -> Callable[[], Any]:
    SCENARIOS[f.__name__] = f
    return f


class Cycle:
    """An object that only the collector can free."""

    def __init__(self) -> None:
        self.itself = self


def dropped_cycle() -> weakref.ref[Cycle]:
    return weakref.ref(Cycle())


def permanent(o: object) -> bool:
    assert gc.is_tracked(o)
    return not any(x is o for x in gc.get_objects())


def make(*, dedicated: bool, log_level: Any = "ERROR") -> Any:
    settings = Settings(environment="test", log_level=log_level, log_format="json")
    app = app_module.create_app(settings, dedicated_process=dedicated)
    app.state.startup_object = Cycle()  # lives as long as the application
    return app


def running(app: Any) -> AbstractAsyncContextManager[None]:
    context: AbstractAsyncContextManager[None] = app.router.lifespan_context(app)
    return context


def held_permanently(app: Any) -> bool:
    return permanent(app.state.startup_object)


async def nothing_is_left_behind() -> None:
    """No object is frozen, and the next dedicated application can use the collector again."""
    assert gc.get_freeze_count() == 0
    app = make(dedicated=True)
    async with running(app):
        assert held_permanently(app)
    assert gc.get_freeze_count() == 0


def collections() -> int:
    return sum(s["collections"] for s in gc.get_stats())


# ------------------------------------------------------------------------------------------- the caller's state
async def _frozen_before(*, dedicated: bool) -> None:
    theirs = Cycle()
    gc.collect()
    gc.freeze()
    before = gc.get_freeze_count()
    app = make(dedicated=dedicated)
    async with running(app):
        assert permanent(theirs)
        assert not held_permanently(app)  # their generation was not extended
        assert gc.get_freeze_count() <= before
    assert permanent(theirs)  # nor released
    gc.unfreeze()
    await nothing_is_left_behind()


@scenario
async def objects_frozen_before_an_ordinary_application() -> None:
    await _frozen_before(dedicated=False)


@scenario
async def objects_frozen_before_a_dedicated_application() -> None:
    await _frozen_before(dedicated=True)


async def _collection_disabled(*, dedicated: bool) -> None:
    gc.disable()
    theirs = dropped_cycle()
    before = collections()
    app = make(dedicated=dedicated)
    async with running(app):
        assert not gc.isenabled()
        assert not held_permanently(app)
    assert not gc.isenabled()
    assert collections() == before  # none was forced on a caller that had switched them off
    assert theirs() is not None
    gc.enable()
    await nothing_is_left_behind()


@scenario
async def collection_disabled_before_an_ordinary_application() -> None:
    await _collection_disabled(dedicated=False)


@scenario
async def collection_disabled_before_a_dedicated_application() -> None:
    await _collection_disabled(dedicated=True)


@scenario
async def thresholds_and_automatic_collection_are_kept() -> None:
    gc.set_threshold(*THRESHOLDS)
    for dedicated in (False, True):
        async with running(make(dedicated=dedicated)):
            assert (gc.isenabled(), gc.get_threshold()) == (True, THRESHOLDS)
        assert (gc.isenabled(), gc.get_threshold()) == (True, THRESHOLDS)


@scenario
async def an_ordinary_application_uses_the_collector_like_any_code() -> None:
    app = make(dedicated=False)
    theirs = Cycle()
    async with running(app):
        assert gc.get_freeze_count() == 0
        assert not held_permanently(app)
        ref = weakref.ref(theirs)
        del theirs
        gc.collect()
        assert ref() is None  # an unrelated object is not kept alive by the running application
    assert gc.get_freeze_count() == 0


# ------------------------------------------------------------------------------------- a dedicated application
@scenario
async def a_dedicated_application_holds_and_releases_its_startup_objects() -> None:
    app = make(dedicated=True)
    gc.set_threshold(1_000_000)  # only the collections that are asked for
    garbage: list[weakref.ref[Cycle]] = []
    app.state.runtime.refresh_components = lambda: garbage.append(dropped_cycle())  # the end of the start
    async with running(app):
        assert garbage[0]() is None  # freed, not made permanent
        assert held_permanently(app)
        during = dropped_cycle()
        gc.collect()
        assert during() is None
    assert not held_permanently(app)
    ref = weakref.ref(app.state.startup_object)
    del app
    gc.collect()
    assert ref() is None


@scenario
async def garbage_of_a_running_application_is_collected_automatically() -> None:
    app = make(dedicated=True)
    async with running(app):
        refs = [dropped_cycle() for _ in range(300_000)]  # no collection is asked for
        alive = sum(r() is not None for r in refs)
        assert alive < 150_000, alive
        assert held_permanently(app)


# ------------------------------------------------------------------------------------------ several applications
@scenario
async def a_dedicated_application_inside_another() -> None:
    outer = make(dedicated=True)
    async with running(outer):
        inner = make(dedicated=True)
        async with running(inner):
            assert held_permanently(outer)
            assert not held_permanently(inner)
        assert held_permanently(outer)
    await nothing_is_left_behind()


@scenario
async def an_ordinary_application_inside_a_dedicated_one() -> None:
    outer, inner = make(dedicated=True), make(dedicated=False)
    async with running(outer):
        async with running(inner):
            assert held_permanently(outer)
        assert held_permanently(outer)
    await nothing_is_left_behind()


@scenario
async def the_first_of_two_applications_stops_first() -> None:
    first, second = make(dedicated=True), make(dedicated=True)
    a, b = running(first), running(second)
    await a.__aenter__()
    await b.__aenter__()
    assert held_permanently(first)
    await a.__aexit__(None, None, None)
    assert gc.get_freeze_count() == 0  # the second never held anything
    third = make(dedicated=True)
    async with running(third):
        assert held_permanently(third)
        await b.__aexit__(None, None, None)  # stops while the third holds the generation
        assert held_permanently(third)
    await nothing_is_left_behind()


@scenario
async def a_refused_application_does_not_block_the_next() -> None:
    gc.freeze()
    refused = make(dedicated=True)
    async with running(refused):
        assert not held_permanently(refused)
        gc.unfreeze()
        await nothing_is_left_behind()  # another application can claim while the refused one still runs


@scenario
def only_one_of_many_simultaneous_claims_succeeds() -> None:
    for _ in range(20):
        start, done, claims = threading.Barrier(8), threading.Barrier(8), []

        def claim(start: threading.Barrier = start, done: threading.Barrier = done, out: list[Claim] = claims) -> None:
            with StartupObjects() as objects:
                start.wait(10)
                out.append(objects.claim())
                done.wait(10)

        threads = [threading.Thread(target=claim) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert sorted(claims) == sorted([Claim.PERMANENT] + 7 * [Claim.REFUSED_HELD])
        assert gc.get_freeze_count() == 0


@scenario
def a_holder_cannot_claim_twice() -> None:
    late = Cycle()
    with StartupObjects() as objects:
        assert objects.claim() is Claim.PERMANENT
        later = Cycle()
        assert objects.claim() is Claim.REFUSED_HELD
        assert permanent(late)
        assert not permanent(later)
    assert gc.get_freeze_count() == 0


@scenario
async def what_another_caller_froze_meanwhile_is_not_released() -> None:
    app = make(dedicated=True, log_level="WARNING")
    async with running(app):
        theirs = [Cycle() for _ in range(50_000)]  # more than the application frees until it has stopped
        gc.freeze()
    assert all(map(permanent, (theirs[0], theirs[-1])))
    following = make(dedicated=True)
    async with running(following):
        assert not held_permanently(following)
    assert permanent(theirs[0])


@scenario
async def repeated_applications_do_not_accumulate() -> None:
    refs: list[weakref.ref[Cycle]] = []
    tracked: list[int] = []
    for _ in range(12):
        app = make(dedicated=True)
        refs.append(weakref.ref(app.state.startup_object))
        async with running(app):
            assert held_permanently(app)
        assert gc.get_freeze_count() == 0
        del app
        gc.collect()
        assert refs[-1]() is None  # each is freed once it has stopped
        tracked.append(len(gc.get_objects()))
    # Objects, not memory: the allocator may keep freed memory. The first rounds fill caches of the libraries.
    assert tracked[-1] - tracked[3] < 8 * 100, tracked


# ------------------------------------------------------------------------------------------- every way of ending
@scenario
async def a_start_that_fails() -> None:
    app = make(dedicated=True)

    async def fails() -> None:
        raise RuntimeError("start")

    app.state.runtime.start_auth = fails
    try:
        async with running(app):
            raise AssertionError("started")
    except RuntimeError as e:
        assert str(e) == "start"  # noqa: PT017 - no pytest in this process
    await nothing_is_left_behind()


@scenario
async def an_exception_in_the_running_application() -> None:
    app = make(dedicated=True)
    try:
        async with running(app):
            assert held_permanently(app)
            raise RuntimeError("running")  # noqa: TRY301
    except RuntimeError as e:
        assert str(e) == "running"  # noqa: PT017
    assert app.state.runtime.shutdown_completed
    await nothing_is_left_behind()


@scenario
async def a_shutdown_that_fails() -> None:
    app = make(dedicated=True)

    async def fails(_timeout: float) -> list[str]:
        assert held_permanently(app)  # until it has stopped
        raise RuntimeError("stop")

    try:
        async with running(app):
            app.state.runtime.auth.stop = fails
    except RuntimeError as e:
        assert str(e) == "stop"  # noqa: PT017
    else:
        raise AssertionError("the shutdown did not fail")
    await nothing_is_left_behind()


async def _cancelled(run: Coroutine[Any, Any, None], reached: asyncio.Event) -> None:
    task = asyncio.create_task(run)
    await asyncio.wait_for(reached.wait(), 20)
    assert gc.get_freeze_count()
    task.cancel()
    await asyncio.wait({task}, timeout=20)
    assert task.cancelled()
    await nothing_is_left_behind()


@scenario
async def cancelled_while_running() -> None:
    reached = asyncio.Event()

    async def run() -> None:
        async with running(make(dedicated=True)):
            reached.set()
            await asyncio.Event().wait()

    await _cancelled(run(), reached)


@scenario
async def cancelled_while_stopping() -> None:
    reached = asyncio.Event()

    async def blocks(_timeout: float) -> list[str]:
        reached.set()
        await asyncio.Event().wait()
        return []

    async def run() -> None:
        app = make(dedicated=True)
        async with running(app):
            app.state.runtime.auth.stop = blocks

    await _cancelled(run(), reached)


# --------------------------------------------------------------------------------------------------------- serve
@scenario
def serve_uses_a_dedicated_process() -> None:
    """The real command with the real server: asked over HTTP while it runs, then stopped by its signal."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    create_app, apps, seen = app_module.create_app, [], []

    def recorded(*a: Any, **kw: Any) -> Any:
        apps.append(create_app(*a, **kw))
        apps[-1].state.startup_object = Cycle()
        return apps[-1]

    app_module.create_app = recorded

    def client() -> None:
        try:
            for _ in range(200):
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    c.request("GET", "/health/live")
                    seen.append(c.getresponse().status)
                    c.close()
                    break
                except OSError:
                    threading.Event().wait(0.1)
            seen.append(held_permanently(apps[0]))
            seen.append((gc.isenabled(), gc.get_threshold()))
        finally:
            signal.raise_signal(signal.SIGINT)

    before = (gc.isenabled(), gc.get_threshold())
    thread = threading.Thread(target=client)
    thread.start()
    status = cli.serve(Settings(environment="test", port=port, log_format="json"))
    thread.join(30)
    assert (status, seen) == (cli.EXIT_OK, [200, True, before])
    assert gc.get_freeze_count() == 0


def main(name: str) -> None:
    logging.captureWarnings(capture=False)
    f = SCENARIOS[name]
    if asyncio.iscoroutinefunction(f):
        asyncio.run(f())
    else:
        f()


if __name__ == "__main__":
    main(sys.argv[1])
