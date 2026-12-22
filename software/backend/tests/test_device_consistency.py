"""Live snapshot and device health describe one observation point (devices/service.py ``_observe``).

A live view reads the store (awaits) and the gateway and tracker (synchronous). Each test stops the view inside a
chosen store read (a barrier: ``_read`` runs an action once, on the event loop, after the named repository call) and
changes the device meanwhile: disconnects it, revokes it, reboots it, reconnects it, commits new telemetry, makes
the tracker forget, stops the service or fails the store. The response must still describe one instant: a state
that does not admit never comes with a ``current`` value, a value of another boot is never current, the
compatibility report belongs to the connection shown, and nothing is mixed across sessions.

Every wait is bounded; everything is synthetic (scripted wearables, an encrypted temporary store).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from _devices import AdvertisingTransport, device_client, emit, enrol, on_loop, register, wait_for, wait_state
from auralis_backend.auth.credentials import Scope
from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, Principal
from auralis_backend.devices.service import RegistryUnavailableError

ADMITTING = {"compatible", "streaming"}
PRINCIPAL = Principal(
    "cli_" + "b" * 24,
    frozenset({Scope.READ, Scope.WRITE, Scope.ADMIN}),
    "http://127.0.0.1:5173",
    LOCAL_OPERATOR_ACCESS,
    datetime.now(UTC) + timedelta(hours=1),
)


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


async def until(predicate: Callable[[], bool], timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


def barrier(c: Any, monkeypatch: pytest.MonkeyPatch, call: str, action: Callable[[], Awaitable[None]]) -> list[int]:
    """Run ``action`` once, after the repository call named ``call`` returns, before the view continues."""
    devices = c.app.state.runtime.devices
    read = devices._read
    fired: list[int] = []

    async def gated(fn: Callable[..., Any], *args: Any) -> Any:
        result = await read(fn, *args)
        if getattr(fn, "__name__", "") == call and not fired:
            fired.append(1)
            await action()
        return result

    monkeypatch.setattr(devices, "_read", gated)
    return fired


def _streaming_with_values(c: Any, transport: AdvertisingTransport) -> str:
    s = enrol(c)
    dev = register(c, s)["device_id"]
    wait_state(c, s, dev, "streaming")
    emit(c, transport, "syn-1", 2)
    return dev


def _state(c: Any, dev: str) -> str:
    devices = c.app.state.runtime.devices
    row = on_loop(c, devices.repo.get, dev)
    return devices.connection_state(row).value


def _boot(c: Any) -> str | None:
    w = c.app.state.runtime.devices.gateway.workers.get("syn-1")
    identity = w.link.assessed_identity() if w is not None and w.finished_reason is None else None
    return identity.boot_id if identity is not None else None


def _live(c: Any, dev: str) -> Any:
    return on_loop(c, c.app.state.runtime.devices.live, PRINCIPAL, dev)


def _health(c: Any, dev: str) -> Any:
    return on_loop(c, c.app.state.runtime.devices.health, PRINCIPAL, dev)


def _coherent(snapshot: Any) -> None:
    """A state that does not admit never comes with a current value."""
    if snapshot.connection_state.value not in ADMITTING:
        assert snapshot.inference_freshness.value != "current"
        assert snapshot.status_freshness.value != "current"


# ------------------------------------------------------------------------------------------- disconnection
def test_a_disconnect_during_the_snapshot_never_shows_a_current_value_of_a_lost_link(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        assert _live(c, dev).inference_freshness.value == "current"
        devices = c.app.state.runtime.devices
        row = on_loop(c, devices.repo.get, dev)
        transport.faults["syn-1"].connect_failures = 100  # no reconnection while the view is built

        async def drop() -> None:
            transport.active["syn-1"].drop_link()
            await until(lambda: devices.connection_state(row).value not in ADMITTING)

        fired = barrier(c, monkeypatch, "open_gap", drop)
        snap = _live(c, dev)
        assert fired
        assert snap.connection_state.value not in ADMITTING
        assert (snap.inference_freshness.value, snap.status_freshness.value) == ("stale", "stale")


def test_a_disconnect_during_the_health_read_never_shows_a_current_status(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices
        row = on_loop(c, devices.repo.get, dev)
        transport.faults["syn-1"].connect_failures = 100

        async def drop() -> None:
            transport.active["syn-1"].drop_link()
            await until(lambda: devices.connection_state(row).value not in ADMITTING)

        fired = barrier(c, monkeypatch, "open_session", drop)
        h = _health(c, dev)
        assert fired
        assert h.connection_state.value not in ADMITTING
        assert h.freshness.value == "stale"


def test_a_revocation_during_the_snapshot_shows_the_withdrawn_link(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices

        async def revoke() -> None:
            await devices.revoke(PRINCIPAL, dev, None)

        fired = barrier(c, monkeypatch, "open_gap", revoke)
        snap = _live(c, dev)
        assert fired
        assert snap.connection_state.value == "disconnected"
        assert (snap.inference_freshness.value, snap.status_freshness.value) == ("stale", "stale")


# --------------------------------------------------------------------------------------- boots, reconnection
def test_a_reboot_during_the_snapshot_never_presents_the_old_boot_as_current(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        old = _boot(c)
        devices = c.app.state.runtime.devices
        row = on_loop(c, devices.repo.get, dev)

        async def reboot() -> None:
            transport.wearables["syn-1"].reboot(7)
            transport.active["syn-1"].drop_link()
            await until(lambda: _boot(c) not in (None, old) and devices.connection_state(row).value in ADMITTING)

        fired = barrier(c, monkeypatch, "open_gap", reboot)
        snap = _live(c, dev)
        assert fired
        assert snap.connection_state.value in ADMITTING  # the new connection admits ...
        assert snap.inference_freshness.value != "current"  # ... but the values shown are of the earlier boot
        assert snap.status_freshness.value != "current"


def test_a_reconnection_during_the_health_read_shows_the_report_of_the_connection_shown(
    tmp_path, transport, monkeypatch
):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices
        row = on_loop(c, devices.repo.get, dev)
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_for(lambda: devices.gateway.workers.get("syn-1") is None or _state(c, dev) not in ADMITTING)
        wait_for(lambda: devices._live_report(row) is None)  # no live report: health reads the stored one

        async def reconnect() -> None:
            transport.faults["syn-1"].connect_failures = 0
            transport.wearables["syn-1"].reboot(9)  # the next connection is assessed afresh
            await devices.request_connection(PRINCIPAL, dev)
            await until(lambda: devices.connection_state(row).value in ADMITTING)

        fired = barrier(c, monkeypatch, "latest_report", reconnect)
        h = _health(c, dev)
        assert fired
        assert h.connection_state.value in ADMITTING
        live_report = devices._live_report(row)
        assert live_report is not None
        assert h.compatibility == live_report  # not the stored report of the earlier connection
        assert h.freshness.value != "current"  # the status shown is of the earlier boot


# ---------------------------------------------------------------------------------------- data during reads
def test_telemetry_committed_during_the_snapshot_is_shown_whole_or_not_at_all(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        before = _live(c, dev).inference.device_seq
        devices = c.app.state.runtime.devices

        async def commit() -> None:
            seen = devices.tracker.observed
            transport.emit("syn-1", 2)
            await until(lambda: devices.tracker.observed > seen)

        fired = barrier(c, monkeypatch, "open_gap", commit)
        snap = _live(c, dev)
        assert fired
        assert snap.inference.device_seq >= before
        assert snap.inference_freshness.value == "current"
        assert snap.connection_state.value == "streaming"


def test_a_tracker_that_forgets_during_the_snapshot_falls_back_to_stored_values_once(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices

        async def forget() -> None:
            devices.tracker.forget_all()  # an overflow between the reads and the observation point

        repeated = devices.counters.snapshot().get("live_reads_repeated", 0)
        fired = barrier(c, monkeypatch, "open_gap", forget)
        snap = _live(c, dev)
        assert fired
        assert snap.inference is not None  # the stored value, never "unavailable" while one exists
        assert snap.status is not None
        assert (snap.inference_freshness.value, snap.status_freshness.value) == ("stale", "stale")
        assert devices.counters.snapshot()["live_reads_repeated"] == repeated + 1


def test_a_new_session_during_the_snapshot_never_mixes_sessions(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        first = _live(c, dev)
        old = _boot(c)
        devices = c.app.state.runtime.devices
        row = on_loop(c, devices.repo.get, dev)

        async def new_session() -> None:  # a reboot opens a new recording session with its own values
            transport.wearables["syn-1"].reboot(11)
            transport.active["syn-1"].drop_link()
            await until(lambda: _boot(c) not in (None, old) and devices.connection_state(row).value == "streaming")
            seen = devices.tracker.observed
            transport.emit("syn-1", 2)
            await until(lambda: devices.tracker.observed > seen)

        fired = barrier(c, monkeypatch, "open_session", new_session)
        snap = _live(c, dev)
        assert fired
        tracked = devices.tracker.inference[dev]
        if snap.session_id == first.session_id:  # the session open when the reads began ...
            assert snap.inference.device_seq == first.inference.device_seq  # ... with its own values only
            assert snap.inference_freshness.value != "current"
        else:
            assert snap.session_id == tracked.session_id
        _coherent(snap)


# ------------------------------------------------------------------------------------- failure and shutdown
def test_a_store_failure_during_the_snapshot_is_reported_not_half_answered(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices
        repo = devices.repo

        def broken(*args: Any) -> Any:
            raise OSError("synthetic read failure")

        broken.__name__ = "open_gap"
        monkeypatch.setattr(repo, "open_gap", broken)
        with pytest.raises(RegistryUnavailableError):
            _live(c, dev)


def test_a_shutdown_during_the_snapshot_shows_no_current_value_of_the_stopped_gateway(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        dev = _streaming_with_values(c, transport)
        devices = c.app.state.runtime.devices

        async def stop() -> None:
            await devices.stop(2.0)

        fired = barrier(c, monkeypatch, "open_gap", stop)
        snap = _live(c, dev)
        assert fired
        assert snap.connection_state.value not in ADMITTING
        _coherent(snap)
