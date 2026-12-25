"""Gateway withdrawal and shutdown (gateway/service.py ``add_device``, ``remove_device``, ``stop``; devices/service.py
``revoke`` and ``stop``): a withdrawal that has not finished stays visible, no worker escapes tracking, none starts
once shutdown has begun, and a timeout or a cancellation is never reported as a clean end.

Synthetic transports only; a connection whose disconnect is slow or ignores cancellation stands in for a transport
that does not return in time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import replace
from typing import Any

import pytest

from _devices import AdvertisingTransport, bearer, device_client, enrol, on_loop, register, scan, wait_for, wait_state
from auralis_backend.domain.sessions import ConnectionState
from auralis_backend.gateway.service import GatewayRefusedError
from test_gateway import Rig, run, until

ALL = ["read", "write", "admin"]


def slow_disconnect(
    conn: Any, seconds: float, *, ignore_cancel: bool = False, release: asyncio.Event | None = None
) -> asyncio.Event:
    """Make ``conn.disconnect`` take ``seconds``; with ``ignore_cancel`` the first cancellation is swallowed (a
    transport call that does not return when asked). With ``release`` it lasts until that event is set, however slow the
    computer is. Returns an event set when the disconnect has finished."""
    done = asyncio.Event()
    original = conn.disconnect

    async def disconnect() -> None:
        async def last() -> None:
            await (asyncio.sleep(seconds) if release is None else release.wait())

        try:
            await last()
        except asyncio.CancelledError:
            if not ignore_cancel:
                raise
            await last()
        await original()
        done.set()

    conn.disconnect = disconnect
    return done


@contextlib.contextmanager
def captured(caplog: pytest.LogCaptureFixture, level: int) -> Any:
    """Capture the backend's records (its logger tree does not propagate to the root logger)."""
    backend = logging.getLogger("auralis_backend")
    backend.addHandler(caplog.handler)
    try:
        with caplog.at_level(level, logger="auralis_backend"):
            yield
    finally:
        backend.removeHandler(caplog.handler)


async def streaming(r: Rig, peer: str = "syn-1") -> Any:
    r.t.add(peer)
    w = await r.gw.add_device(peer)
    await until(lambda: w.link.state is ConnectionState.STREAMING)
    return w


# ------------------------------------------------------------------------------------------- withdrawal
def test_a_withdrawal_that_ends_in_time_is_reported_as_finished(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            w = await streaming(r)
            slow_disconnect(r.t.active["syn-1"], 0.1)
            assert await r.gw.remove_device("syn-1", timeout_s=2.0) is True
            assert "syn-1" not in r.gw.workers
            assert w.finished_reason == "device_removed"
            assert (r.c("workers_cancelled"), r.c("withdrawals_unfinished")) == (0, 0)

    run(go())


def test_a_withdrawal_that_times_out_is_cancelled_and_never_reported_as_finished(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", transport_op_timeout_s=30.0) as r:
            w = await streaming(r)
            slow_disconnect(r.t.active["syn-1"], 10.0)
            assert await r.gw.remove_device("syn-1", timeout_s=0.1) is False
            assert w._task is not None
            assert w._task.cancelled()
            assert "syn-1" not in r.gw.workers  # ended (by cancellation): nothing left to track
            assert (r.c("workers_cancelled"), r.c("withdrawals_unfinished")) == (1, 1)

    run(go())


def test_a_worker_still_running_after_its_cancellation_stays_tracked_until_it_ends(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", transport_op_timeout_s=30.0) as r:
            w = await streaming(r)
            done = slow_disconnect(r.t.active["syn-1"], 0.4, ignore_cancel=True)
            assert await r.gw.remove_device("syn-1", timeout_s=0.1) is False
            assert w._task is not None
            assert not w._task.done()
            assert r.gw.workers.get("syn-1") is w  # visible: its state and the shutdown accounting see it
            assert [d["finished"] for d in r.gw.status()["devices"]] == [None]
            with pytest.raises(GatewayRefusedError) as e:  # never a second worker for the same peer meanwhile
                await r.gw.add_device("syn-1")
            assert e.value.code == "device_already_added"
            await asyncio.wait_for(done.wait(), 5.0)
            await until(lambda: "syn-1" not in r.gw.workers)  # forgotten once it has ended
            again = await r.gw.add_device("syn-1")
            await until(lambda: again.link.state is ConnectionState.STREAMING)

    run(go())


def test_adding_a_device_while_its_withdrawal_runs_is_refused(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            await streaming(r)
            slow_disconnect(r.t.active["syn-1"], 0.3)
            removal = asyncio.create_task(r.gw.remove_device("syn-1", timeout_s=2.0))
            await asyncio.sleep(0.05)
            with pytest.raises(GatewayRefusedError) as e:
                await r.gw.add_device("syn-1")
            assert e.value.code == "device_already_added"
            assert await removal is True
            assert len(r.t.active) == 0  # at no point two connections for one peer

    run(go())


def test_a_cancelled_caller_never_leaves_the_worker_untracked(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            w = await streaming(r)
            done = slow_disconnect(r.t.active["syn-1"], 0.3)
            removal = asyncio.create_task(r.gw.remove_device("syn-1", timeout_s=2.0))
            await asyncio.sleep(0.05)
            removal.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await removal
            assert r.gw.workers.get("syn-1") is w  # the stop was requested; the worker is still closing
            await asyncio.wait_for(done.wait(), 5.0)
            await until(lambda: "syn-1" not in r.gw.workers)
            assert w.finished_reason == "device_removed"

    run(go())


def test_repeated_withdrawal_is_harmless(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            await streaming(r)
            first, second = await asyncio.gather(
                r.gw.remove_device("syn-1", timeout_s=2.0), r.gw.remove_device("syn-1", timeout_s=2.0)
            )
            assert (first, second) == (True, True)
            assert await r.gw.remove_device("syn-1") is True
            assert r.gw.workers == {}

    run(go())


# --------------------------------------------------------------------------------------------- shutdown
def test_a_device_whose_registration_is_read_while_the_gateway_stops_is_never_started(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            entered, release = asyncio.Event(), asyncio.Event()
            call_writer = r.ing.call_writer

            async def held(fn: Any, *args: Any) -> Any:
                result = await call_writer(fn, *args)
                entered.set()
                await release.wait()
                return result

            r.ing.call_writer = held  # type: ignore[method-assign]
            adding = asyncio.create_task(r.gw.add_device("syn-1"))
            await asyncio.wait_for(entered.wait(), 5.0)
            assert await r.gw.stop(timeout_s=1.0) == []
            release.set()
            with pytest.raises(GatewayRefusedError) as e:
                await adding
            assert e.value.code == "gateway_not_running"
            assert (r.gw.workers, r.t.connects, r.c("devices_refused_stopping")) == ({}, 0, 1)

    run(go())


def test_a_clean_stop_reports_nothing_unfinished_and_repeating_it_is_harmless(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            w = await streaming(r)
            assert await r.gw.stop(timeout_s=2.0) == []
            assert w.finished_reason == "gateway_shutdown"
            assert await r.gw.stop(timeout_s=2.0) == []

    run(go())


def test_a_stop_that_has_to_cancel_a_worker_is_not_reported_clean(tmp_path, caplog):
    async def go():
        async with Rig(tmp_path / "s", transport_op_timeout_s=30.0) as r:
            w = await streaming(r)
            slow_disconnect(r.t.active["syn-1"], 10.0)
            with captured(caplog, logging.WARNING):
                assert await r.gw.stop(timeout_s=0.1) == [w.slot]
            assert w._task is not None
            assert w._task.cancelled()
            assert any("gateway.stopped" in m.getMessage() for m in caplog.records if m.levelno == logging.WARNING)

    run(go())


def test_a_worker_that_outlives_the_stop_is_reported_until_it_ends(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", transport_op_timeout_s=30.0) as r:
            w = await streaming(r)
            done = slow_disconnect(r.t.active["syn-1"], 0.4, ignore_cancel=True)
            assert await r.gw.stop(timeout_s=0.1) == [w.slot]
            assert await r.gw.stop(timeout_s=0.1) == [w.slot]  # repeated: still running, still reported
            await asyncio.wait_for(done.wait(), 5.0)
            await until(lambda: w._task is not None and w._task.done())
            assert await r.gw.stop(timeout_s=0.1) == []

    run(go())


# ---------------------------------------------------------------------------------- device operations
@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


def test_a_revocation_whose_withdrawal_does_not_finish_is_recorded_and_reported(
    tmp_path, transport, monkeypatch, caplog
):
    """The revocation is written (the gateway re-reads it before any connection) and the unfinished withdrawal is
    counted and logged; the worker's real state stays visible until it ends."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        monkeypatch.setattr(devices.gateway, "config", replace(devices.gateway.config, transport_op_timeout_s=30.0))
        release = asyncio.Event()
        done = on_loop(c, lambda: slow_disconnect(transport.active["syn-1"], 0, ignore_cancel=True, release=release))
        with captured(caplog, logging.INFO):
            r = c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s))
        assert r.status_code == 200
        assert r.json()["revoked"] is True
        assert devices.counters.get("withdrawals_unfinished") == 1
        revoked = [m for m in caplog.records if m.getMessage() == "device.revoked"]
        assert revoked[-1].levelno == logging.WARNING
        assert devices.gateway.workers.get("syn-1") is not None  # still closing, still tracked
        on_loop(c, release.set)
        wait_for(done.is_set, 10.0)
        wait_for(lambda: "syn-1" not in devices.gateway.workers)
        connects = transport.connects
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert r.status_code == 409
        assert transport.connects == connects


def test_revoking_a_device_while_it_connects_ends_the_attempt(tmp_path, transport):
    transport.faults["syn-1"].connect_hang = True
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_for(lambda: transport.connects == 1)
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s))
        assert (r.status_code, r.json()["revoked"], r.json()["connection_state"]) == (200, True, "disconnected")
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        assert "syn-1" not in devices.gateway.workers
        assert transport.connects == 1


def test_registration_and_connection_requests_during_shutdown_are_refused(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        candidate = scan(c, s)[0]["candidate_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        assert on_loop(c, devices.stop, 2.0) == []
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert r.status_code == 503
        r = c.post("/api/v1/devices", json={"candidate_id": candidate}, headers=bearer(s))
        assert r.status_code == 503
        assert devices.counters.get("operations_refused_stopping") == 2
        assert devices.gateway.workers == {} or all(w._task.done() for w in devices.gateway.workers.values())


def test_a_shutdown_whose_gateway_had_to_cancel_a_worker_reports_it(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        monkeypatch.setattr(devices.gateway, "config", replace(devices.gateway.config, transport_op_timeout_s=30.0))
        on_loop(c, lambda: slow_disconnect(transport.active["syn-1"], 10.0))
        assert on_loop(c, devices.stop, 0.2) == ["gateway"]
