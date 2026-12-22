"""Freshness of live values when time passes *before* the tracker observes a record (devices/live.py).

A value's age is measured from the instant the gateway received it, on the monotonic clock. Every delay between
receipt and observation - persistence, publication, a slow subscriber, an interrupted event loop - counts towards
that age, however long it is; a recent commit or observation never makes an old value current, and the wall clock
plays no part. Time is controlled: one shifted clock stands for every clock of the application (``Clock``), and the
shift is advanced at a chosen point of the pipeline (on the writer thread before a commit, or between capture and
observation); nothing sleeps.

Inference (limit 3 x step_s = 15 s) and device status (limit 2 x status_period_s = 20 s for the synthetic device)
are tested independently. Everything is synthetic: scripted wearables, an encrypted temporary store.
"""

from __future__ import annotations

import dataclasses
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from _devices import AdvertisingTransport, bearer, device_client, emit, enrol, on_loop, register, wait_for, wait_state
from auralis_backend.domain.sessions import ConnectionState
from auralis_backend.gateway.service import DeviceWorker


class Clock:
    """``real + shift`` for the monotonic clock and the wall clock alike (a host pause moves both)."""

    def __init__(self) -> None:
        self.shift = 0.0

    def mono(self) -> float:
        return time.monotonic() + self.shift

    def utc(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.shift)


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


def _streaming(c: Any, transport: AdvertisingTransport) -> tuple[dict[str, Any], str]:
    s = enrol(c)
    dev = register(c, s)["device_id"]
    wait_state(c, s, dev, "streaming")
    return s, dev


def _use(c: Any, monkeypatch: pytest.MonkeyPatch, clock: Clock, *, wall: bool = True) -> None:
    """Every clock the live path reads becomes ``clock``: the gateway's receipt stamp, the views' "now", and (for
    the reproduction against the earlier estimate) the tracker's own clocks if it has any."""
    devices = c.app.state.runtime.devices
    monkeypatch.setattr(devices.gateway, "monotonic", clock.mono)
    monkeypatch.setattr(devices, "_mono", clock.mono)
    monkeypatch.setattr(devices.tracker, "_mono", clock.mono, raising=False)
    if wall:
        monkeypatch.setattr(devices.tracker, "_utc", clock.utc, raising=False)
        monkeypatch.setattr(devices.gateway, "utc_now", clock.utc)


def _captured(c: Any, transport: AdvertisingTransport, windows: int) -> list[Any]:
    """The committed records of ``windows`` synthetic windows, as the bus delivered them."""
    sub = on_loop(c, c.app.state.runtime.telemetry.ingestion.bus.subscribe, 256)
    emit(c, transport, "syn-1", windows)
    items = []
    while sub.pending():
        items.append(on_loop(c, sub.get))
    on_loop(c, sub.unsubscribe)
    return items


def _kind(items: list[Any], name: str) -> Any:
    return [i for i in items if i.record.record == name][-1]


def _live(c: Any, s: dict[str, Any], dev: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s))
    assert r.status_code == 200
    return r.json()


def _health(c: Any, s: dict[str, Any], dev: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/devices/{dev}/status", headers=bearer(s))
    assert r.status_code == 200
    return r.json()


# ------------------------------------------------------------------- delay between receipt and observation
@pytest.mark.parametrize(
    ("delay_s", "expected"),
    [
        (0.0, "current"),  # immediate
        (1.0, "current"),  # ordinary persistence delay
        (12.0, "current"),  # delayed, below the 15 s limit
        (20.0, "stale"),  # delayed beyond the limit: the earlier estimate called this 5 s old
        (120.0, "stale"),
    ],
)
def test_an_inference_value_observed_late_is_as_old_as_its_receipt(tmp_path, transport, monkeypatch, delay_s, expected):
    clock = Clock()
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        _use(c, monkeypatch, clock)
        window = _kind(_captured(c, transport, 1), "inference_window")
        tracker = c.app.state.runtime.devices.tracker
        on_loop(c, tracker.forget_all)
        clock.shift += delay_s  # publication, a slow subscriber or a stalled loop: observed only now
        on_loop(c, tracker.observe, window)
        assert _live(c, s, dev)["inference_freshness"] == expected


@pytest.mark.parametrize(("delay_s", "expected"), [(0.0, "current"), (15.0, "current"), (25.0, "stale")])
def test_a_status_value_observed_late_is_as_old_as_its_receipt(tmp_path, transport, monkeypatch, delay_s, expected):
    clock = Clock()
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        _use(c, monkeypatch, clock)
        status = _kind(_captured(c, transport, 2), "device_status")
        tracker = c.app.state.runtime.devices.tracker
        on_loop(c, tracker.forget_all)
        clock.shift += delay_s
        on_loop(c, tracker.observe, status)
        assert _live(c, s, dev)["status_freshness"] == expected
        assert _health(c, s, dev)["freshness"] == expected


@pytest.mark.parametrize(
    ("kind", "windows", "field", "delay_s", "expected"),
    [
        ("inference_window", 1, "inference_freshness", 10.0, "current"),
        ("inference_window", 1, "inference_freshness", 15.5, "stale"),
        ("device_status", 2, "status_freshness", 17.0, "current"),  # 17 s: past the inference limit, not this one
        ("device_status", 2, "status_freshness", 25.0, "stale"),
    ],
)
def test_a_slow_commit_counts_towards_the_age_of_each_stream_independently(  # noqa: PLR0917
    tmp_path, transport, monkeypatch, kind, windows, field, delay_s, expected
):
    """The writer takes ``delay_s`` (on the controlled clock) before committing the batch holding the record: the
    value is that old when it first becomes visible, inference against 15 s and status against 20 s."""
    clock = Clock()
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        _use(c, monkeypatch, clock)
        store = c.app.state.runtime.telemetry.ingestion.store
        write = store.write_batch
        delayed: list[Any] = []

        def slow_write(batch: Any) -> Any:  # the writer thread: the time passes before this commit
            held = [r for e in batch.envelopes for r in e.records if r.record == kind]
            if not delayed and held:
                delayed.append(held[-1])
                clock.shift += delay_s
            return write(batch)

        monkeypatch.setattr(store, "write_batch", slow_write)
        emit(c, transport, "syn-1", windows)
        tracker = c.app.state.runtime.devices.tracker
        table = tracker.inference if kind == "inference_window" else tracker.status
        wait_for(lambda: bool(delayed) and dev in table and table[dev].record == delayed[0])  # committed and seen
        monkeypatch.setattr(store, "write_batch", write)
        assert _live(c, s, dev)[field] == expected


# ------------------------------------------------------------------------------------------ the wall clock
@pytest.mark.parametrize("step_s", [-3600.0, 3600.0])
def test_a_wall_clock_step_neither_ages_nor_rejuvenates_a_value(tmp_path, transport, monkeypatch, step_s):
    clock = Clock()
    wall = Clock()
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        _use(c, monkeypatch, clock)
        monkeypatch.setattr(c.app.state.runtime.devices.tracker, "_utc", wall.utc, raising=False)
        window = _kind(_captured(c, transport, 1), "inference_window")
        tracker = c.app.state.runtime.devices.tracker
        on_loop(c, tracker.forget_all)
        wall.shift = step_s  # only the wall clock moves: the value is as young as before
        on_loop(c, tracker.observe, window)
        assert _live(c, s, dev)["inference_freshness"] == "current"
        on_loop(c, tracker.forget_all)
        clock.shift += 20.0  # 20 s pass on the monotonic clock while the wall clock was set back an hour
        wall.shift = step_s - 3600.0
        on_loop(c, tracker.observe, window)
        assert _live(c, s, dev)["inference_freshness"] == "stale"


def test_a_value_without_a_trustworthy_receipt_instant_is_never_current(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        items = _captured(c, transport, 2)
        tracker = c.app.state.runtime.devices.tracker
        on_loop(c, tracker.forget_all)
        for name in ("inference_window", "device_status"):
            on_loop(c, tracker.observe, dataclasses.replace(_kind(items, name), received_mono=None))
        live = _live(c, s, dev)
        assert live["inference"] is not None
        assert live["status"] is not None
        assert (live["inference_freshness"], live["status_freshness"]) == ("stale", "stale")


def test_the_receipt_instant_is_taken_when_the_transport_delivers_not_when_the_worker_gets_to_it(
    tmp_path, transport, monkeypatch
):
    """A notification that waits in the gateway's own queue ages while it waits."""
    clock = Clock()
    with device_client(tmp_path, transport) as c:
        s, dev = _streaming(c, transport)
        _use(c, monkeypatch, clock)
        worker = c.app.state.runtime.devices.gateway.workers[next(iter(c.app.state.runtime.devices.gateway.workers))]
        feed = worker._feed

        async def late_feed(data: bytes, arrived: float) -> None:
            clock.shift += 30.0  # the worker reaches the queued notification only 30 s after it arrived
            await feed(data, arrived)

        monkeypatch.setattr(worker, "_feed", late_feed)
        items = _captured(c, transport, 1)
        window = _kind(items, "inference_window")
        assert window.received_mono is not None
        assert clock.mono() - window.received_mono >= 30.0
        assert _live(c, s, dev)["inference_freshness"] == "stale"


def test_records_the_gate_held_keep_the_arrival_of_the_first_input_fed_while_holding():
    """Before an assessment the gate holds decoded records and releases them with later input: their receipt
    instant is the first arrival fed while holding, never the later one; once admitting, each input has its own."""
    w = DeviceWorker.__new__(DeviceWorker)
    w._held_since = None
    w.link = SimpleNamespace(state=ConnectionState.COMPATIBILITY_CHECKING)
    assert w._receipt(100.0) == 100.0
    w._gate_input_done()  # still checking: the gate may hold what it has
    assert w._receipt(130.0) == 100.0  # whatever this step releases was received no later than 100.0
    w.link.state = ConnectionState.COMPATIBLE
    w._gate_input_done()
    assert w._receipt(140.0) == 140.0
    w.link.state = ConnectionState.STREAMING
    assert w._receipt(150.0) == 150.0
