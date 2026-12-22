"""Cancellation and in-flight ownership of device operations (devices/service.py ``_owned``, ``_write``, ``stop``).

A store write, once submitted to the writer thread, is owned to its end: a cancelled caller still waits for it (it
may commit), and only then is the cancellation propagated. The caller's device lock, idempotency lock and in-flight
count therefore cover the whole write: a concurrent request never acts on state a committed write is about to
change, and a shutdown never reports a write still in flight as finished. Synthetic transport, encrypted temporary
store; writes are held on the writer thread with an event so every interleaving is deterministic.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from _auth import BROWSER
from _devices import KEY, AdvertisingTransport, bearer, device_client, enrol, on_loop, register, scan, wait_for
from auralis_backend.auth.credentials import Scope
from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, Principal

ALL = ["read", "write", "admin"]


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


def principal(client_id: str = "cli_" + "c" * 24) -> Principal:
    return Principal(
        client_id,
        frozenset({Scope.READ, Scope.WRITE, Scope.ADMIN}),
        "http://127.0.0.1:5173",
        LOCAL_OPERATOR_ACCESS,
        datetime.now(UTC) + timedelta(minutes=15),
    )


class Held:
    """Hold one repository write on the writer thread until released."""

    def __init__(self, monkeypatch: Any, repo: Any, name: str) -> None:
        self.started, self.release = threading.Event(), threading.Event()
        real = getattr(repo, name)

        def held(*a: Any, **k: Any) -> Any:
            self.started.set()
            assert self.release.wait(10.0)
            return real(*a, **k)

        monkeypatch.setattr(repo, name, held)


def start(c, coro_fn, *args) -> Any:
    """Start ``coro_fn(*args)`` as a task on the application's loop; returns the task."""

    async def spawn() -> Any:
        return asyncio.get_running_loop().create_task(coro_fn(*args))

    return on_loop(c, spawn)


def cancel(c, task) -> None:
    on_loop(c, task.cancel)


def outcome(c, task) -> Any:
    async def result() -> Any:
        try:
            return await task
        except BaseException as e:  # noqa: BLE001 - the outcome under test, cancellation included
            return e

    return on_loop(c, result)


def test_a_registration_cancelled_during_its_write_still_owns_the_lock_and_a_retry_replays(
    tmp_path, transport, monkeypatch
):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        candidate = scan(c, s)[0]["candidate_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        who = principal()
        held = Held(monkeypatch, devices.repo, "register")
        first = start(c, devices.register, who, candidate, None, KEY)
        assert held.started.wait(5.0)
        cancel(c, first)
        retry = start(c, devices.register, who, candidate, None, KEY)  # the client retries at once
        wait_for(lambda: devices.in_flight == 2)
        assert not first.done()  # still waiting for its write, holding the idempotency lock
        held.release.set()
        assert isinstance(outcome(c, first), asyncio.CancelledError)
        replayed = outcome(c, retry)
        assert not isinstance(replayed, BaseException), replayed
        assert replayed.status_code == 201
        # one registration committed: answered only through the replay (the cancelled request has no answer)
        assert devices.counters.get("registrations") == 0
        assert devices.counters.get("idempotency_replays") == 1
        assert devices.counters.get("writes_completed_after_cancellation") == 1
        items = c.get("/api/v1/devices", headers=bearer(s)).json()["items"]
        assert [d["device_id"] for d in items] == [replayed.device.device_id]
        assert devices.in_flight == 0


def test_a_shutdown_never_reports_a_write_in_flight_as_finished(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        held = Held(monkeypatch, devices.repo, "rename")
        renaming = start(c, devices.update, principal(), dev, "Left wrist")
        assert held.started.wait(5.0)
        cancel(c, renaming)  # a shutdown cancels request tasks
        assert "device_operations" in on_loop(c, devices.stop, 0.2)
        held.release.set()
        assert isinstance(outcome(c, renaming), asyncio.CancelledError)
        assert devices.repo.get(dev).display_name == "Left wrist"  # the write committed: the effect stands
        assert devices.in_flight == 0


def test_a_write_submitted_behind_another_runs_even_if_its_caller_is_cancelled(tmp_path, transport, monkeypatch):
    """The outcome of a cancelled write does not depend on whether the writer had started it."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        blocker_started, blocker_release = threading.Event(), threading.Event()

        def blocker() -> None:
            blocker_started.set()
            assert blocker_release.wait(10.0)

        busy = start(c, devices.ingestion.call_writer, blocker)
        assert blocker_started.wait(5.0)
        renaming = start(c, devices.update, principal(), dev, "Queued")
        wait_for(lambda: devices.ingestion._writer._jobs.qsize() == 1)  # submitted, waiting behind the blocker
        cancel(c, renaming)
        blocker_release.set()
        assert outcome(c, busy) is None
        assert isinstance(outcome(c, renaming), asyncio.CancelledError)
        assert devices.repo.get(dev).display_name == "Queued"


def test_a_request_cancelled_while_waiting_for_the_idempotency_lock_has_no_effect(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        held = Held(monkeypatch, devices.repo, "revoke")
        who = principal()
        first = start(c, devices.revoke, who, dev, KEY)
        assert held.started.wait(5.0)
        waiting = start(c, devices.revoke, who, dev, KEY)
        wait_for(lambda: devices.in_flight == 2)
        cancel(c, waiting)
        assert isinstance(outcome(c, waiting), asyncio.CancelledError)
        assert devices.in_flight == 1
        held.release.set()
        done = outcome(c, first)
        assert done.device.revoked is True
        assert (devices.counters.get("revocations"), devices.counters.get("idempotency_replays")) == (1, 0)
        assert len(devices._idem_locks) == 0  # no lock left behind
        assert len(devices._device_locks) == 0


def test_a_revocation_cancelled_during_its_withdrawal_is_not_recorded_and_can_be_repeated(tmp_path, transport):
    """Cancelled before its write was submitted: the device is disconnected (the withdrawal continues, tracked by the
    gateway) but not revoked, and the state says so; a repeated request revokes it."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_for(lambda: "syn-1" in transport.active)
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        conn = transport.active["syn-1"]
        original = conn.disconnect

        async def slow() -> None:
            await asyncio.sleep(0.3)
            await original()

        conn.disconnect = slow
        revoking = start(c, devices.revoke, principal(), dev, None)
        wait_for(devices.gateway.workers["syn-1"].stop_event.is_set)
        cancel(c, revoking)
        assert isinstance(outcome(c, revoking), asyncio.CancelledError)
        got = c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()
        assert got["revoked"] is False
        wait_for(lambda: "syn-1" not in devices.gateway.workers)
        assert c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()["connection_state"] == "disconnected"
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s))
        assert (r.status_code, r.json()["revoked"]) == (200, True)


def test_a_registration_cancelled_after_its_commit_leaves_the_device_registered_and_disconnected(
    tmp_path, transport, monkeypatch
):
    """The commit stands; the first connection was never requested. A replay answers 201 with the current state and
    a connection request connects it."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        candidate = scan(c, s)[0]["candidate_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        held = Held(monkeypatch, devices.repo, "register")
        who = principal()
        first = start(c, devices.register, who, candidate, None, KEY)
        assert held.started.wait(5.0)
        cancel(c, first)
        held.release.set()
        assert isinstance(outcome(c, first), asyncio.CancelledError)
        assert transport.connects == 0
        replayed = outcome(c, start(c, devices.register, who, candidate, None, KEY))
        assert (replayed.status_code, replayed.device.connection_state) == (201, "disconnected")
        attempt = outcome(c, start(c, devices.request_connection, who, replayed.device.device_id))
        assert attempt.accepted is True


def test_a_request_authorised_before_its_credential_is_revoked_completes(tmp_path, transport, monkeypatch):
    """Authorisation is decided at admission: a request already admitted completes when its client is revoked while
    it waits; every later request of that client is refused."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        held = Held(monkeypatch, devices.repo, "rename")
        renaming = start(c, devices.update, principal(), dev, "Admitted")
        assert held.started.wait(5.0)
        answers: list[Any] = []
        logout = threading.Thread(target=lambda: answers.append(c.post("/api/v1/auth/session/logout", headers=BROWSER)))
        logout.start()  # its write queues behind the admitted rename on the single writer thread
        held.release.set()
        logout.join(10.0)
        assert answers[0].status_code < 300
        assert outcome(c, renaming).display_name == "Admitted"
        assert c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).status_code == 401
