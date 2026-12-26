"""An operation works under the consent that is in force when it is admitted, and under no other: a consent the user
gives while the operation is waiting does not authorise it, whether there was none before or an earlier one was
withdrawn meanwhile. What the operation waits for is held with gates, so every order is forced."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from _devices import AdvertisingTransport, bearer, decide, device_client, enrol, register, state, wait_for
from _sessions import NOTE
from auralis_backend.contracts.session_models import AnnotationCreate
from auralis_backend.devices.service import DeviceNotFoundError, DeviceRevokedError, StorageConsentRequiredError
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.gateway.service import GatewayRefusedError
from auralis_backend.sessions.service import (
    AnnotationKeyReusedError,
    ConsentRequiredError,
    HistoryUnavailableError,
    SessionNotFoundError,
)
from test_device_cancellation import outcome, principal, start
from test_gateway import Rig, run
from test_session_reads import TIMEOUT, Gate, System, scenario, until

STORAGE = ConsentPurpose.LOCAL_STORAGE
#: What the user decided before the operation was admitted, and what while it waited.
HISTORIES = {
    "granted_later": (("withdrawn",), ("granted",)),
    "withdrawn": ((), ("withdrawn",)),
    "granted_again": ((), ("withdrawn", "granted")),
    "never_granted": (("withdrawn",), ()),
}
histories = pytest.mark.parametrize("history", HISTORIES)
KEY = "k" * 32


def hold(monkeypatch: Any, owner: Any, name: str) -> Gate:
    """Hold every call of ``owner.name`` after it has done its work."""
    gate, real = Gate(), getattr(owner, name)

    def held(*args: Any, **kw: Any) -> Any:
        value = real(*args, **kw)
        gate.hold()
        gate.completed += 1
        return value

    monkeypatch.setattr(owner, name, held)
    return gate


# ---------------------------------------------------------------------------------------------- annotations
def write(system: System, session_id: str | None = None, key: str | None = KEY, **body: Any) -> asyncio.Task[Any]:
    note = AnnotationCreate(**{**NOTE, **body})
    return asyncio.create_task(system.svc.create_annotation(principal(), session_id or system.sid, note, key))


async def decided(system: System, *decisions: str) -> None:
    for decision in decisions:
        await system.ingestion.call_writer(system.store.change_consent, STORAGE, decision)


def notes(system: System) -> int:
    with system.store.reader().snapshot() as conn:
        return int(conn.exec_driver_sql("SELECT count(*) FROM user_annotations").scalar_one())


@histories
@pytest.mark.parametrize("waiting_for", ["find", "idempotency"])
def test_a_note_is_stored_only_under_the_consent_it_was_admitted_under(tmp_path, monkeypatch, waiting_for, history):
    before, meanwhile = HISTORIES[history]

    async def body(system: System) -> None:
        await decided(system, *before)
        gate = hold(monkeypatch, system.svc.repo, waiting_for)
        system.gates = [gate]  # type: ignore[attr-defined]
        note = write(system)
        await gate.entered()
        await decided(system, *meanwhile)
        gate.release.set()
        with pytest.raises(ConsentRequiredError):
            await note
        assert notes(system) == 0
        assert system.svc.counters.get("annotations_refused_consent") == 1
        if history.startswith("granted"):  # what is asked from now on is authorised, also with the key that was refused
            assert (await write(system)).status_code == 201

    scenario(tmp_path, body)


@histories
def test_a_note_that_waits_for_the_writer_is_stored_only_under_its_own_consent(tmp_path, history):
    before, meanwhile = HISTORIES[history]

    async def body(system: System) -> None:
        await decided(system, *before)
        gate = Gate()
        system.gates = [gate]  # type: ignore[attr-defined]
        blocker = system.ingestion._writer.submit(gate.hold)
        await gate.entered()
        changes = [system.ingestion._writer.submit(system.store.change_consent, STORAGE, d) for d in meanwhile]
        note = write(system, key=None)
        if history in ("withdrawn", "granted_again"):
            await until(lambda: system.ingestion._writer._jobs.qsize() == len(changes) + 1)
        gate.release.set()
        for job in (blocker, *changes):
            await asyncio.wrap_future(job)
        with pytest.raises(ConsentRequiredError):
            await note
        assert notes(system) == 0

    scenario(tmp_path, body)


def test_a_consent_that_was_unknown_at_the_admission_does_not_admit_later(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        system.store.consent.unsettle(STORAGE)
        gate = hold(monkeypatch, system.svc.repo, "find")
        system.gates = [gate]  # type: ignore[attr-defined]
        note = write(system)
        await gate.entered()
        await system.ingestion.call_writer(system.store.refresh_consent)
        gate.release.set()
        with pytest.raises(HistoryUnavailableError) as e:
            await note
        assert e.value.reason == "consent_unavailable"
        assert notes(system) == 0

    scenario(tmp_path, body)


@pytest.mark.parametrize("waiting_for", ["find", "idempotency", "annotation"])
@pytest.mark.parametrize("history", ["withdrawn", "granted_again"])
def test_a_note_that_was_stored_is_answered_again_whatever_the_consent_is_now(
    tmp_path, monkeypatch, waiting_for, history
):
    """A repeat stores nothing: it is answered with what the first request stored, like every other read."""

    async def body(system: System) -> None:
        first = await write(system)
        gate = hold(monkeypatch, system.svc.repo, waiting_for)
        system.gates = [gate]  # type: ignore[attr-defined]
        again = write(system)
        await gate.entered()
        await decided(system, *HISTORIES[history][1])
        gate.release.set()
        assert await again == first
        assert notes(system) == 1

    scenario(tmp_path, body)


def test_what_may_not_be_seen_and_a_reused_key_are_answered_before_the_consent(tmp_path):
    """The refusal for consent says that the session exists: only who may see it learns that."""

    async def body(system: System) -> None:
        await write(system)
        await decided(system, "withdrawn")
        with pytest.raises(SessionNotFoundError):
            await write(system, "ses_" + "0" * 24)
        with pytest.raises(AnnotationKeyReusedError):
            await write(system, text="another text")
        system.store.consent.unsettle(STORAGE)
        with pytest.raises(SessionNotFoundError):
            await write(system, "ses_" + "0" * 24)
        with pytest.raises(AnnotationKeyReusedError):
            await write(system, text="another text")

    scenario(tmp_path, body)


# ---------------------------------------------------------------------------------------------- connections
@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


def runtime(c: Any) -> Any:
    return c.app.state.runtime


@histories
def test_a_connection_that_waits_for_the_device_is_made_only_under_its_own_consent(
    tmp_path, transport, monkeypatch, history
):
    before, meanwhile = HISTORIES[history]
    with device_client(tmp_path, transport, consents=()) as c:
        device = register(c, enrol(c))
        assert transport.connects == 0
        for decision in ("granted", *before):
            decide(c, "local_storage", decision)
        service = runtime(c).devices
        with monkeypatch.context() as m:
            gate = hold(m, service.repo, "get")
            try:
                request = start(c, service.request_connection, principal(), device["device_id"])
                assert gate.started.wait(TIMEOUT)
                for decision in meanwhile:
                    decide(c, "local_storage", decision)
            finally:
                gate.release.set()
            assert isinstance(outcome(c, request), StorageConsentRequiredError)
        assert transport.connects == 0
        assert service.counters.get("connection_requests_refused") == 1


@pytest.mark.parametrize("history", ["withdrawn", "granted_again"])
def test_a_connection_that_waits_for_the_registration_is_made_only_under_its_own_consent(tmp_path, transport, history):
    """The registration is read by the writer, behind the changes that are already queued there."""
    with device_client(tmp_path, transport, consents=()) as c:
        device = register(c, enrol(c))
        decide(c, "local_storage", "granted")
        service, ingestion, store = runtime(c).devices, runtime(c).telemetry.ingestion, runtime(c).telemetry.store
        gate = Gate()
        try:
            ingestion._writer.submit(gate.hold)
            assert gate.started.wait(TIMEOUT)
            changes = [ingestion._writer.submit(store.change_consent, STORAGE, d) for d in HISTORIES[history][1]]
            request = start(c, service.request_connection, principal(), device["device_id"])
            wait_for(lambda: ingestion._writer._jobs.qsize() == len(changes) + 1)
        finally:
            gate.release.set()
        assert isinstance(outcome(c, request), StorageConsentRequiredError)
        assert transport.connects == 0


@pytest.mark.parametrize("history", ["granted_later", "granted_again"])
def test_the_first_connection_of_a_registration_is_made_only_under_its_own_consent(tmp_path, transport, history):
    """The registration itself needs no consent and stands; the device stays disconnected."""
    before, meanwhile = HISTORIES[history]
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        for decision in before:
            decide(c, "local_storage", decision)
        ingestion, store, repo = runtime(c).telemetry.ingestion, runtime(c).telemetry.store, runtime(c).devices.repo
        real = repo.register

        def registered(*args: Any) -> Any:
            row = real(*args)
            for decision in meanwhile:  # on the writer thread, right after the registration
                store.change_consent(STORAGE, decision)
            return row

        repo.register = registered
        device = register(c, s)
        assert ingestion.running
        assert state(c, s, device["device_id"]) == "disconnected"
        assert transport.connects == 0


def test_a_device_added_directly_is_connected_only_under_the_consent_of_that_moment(tmp_path):
    """The writer is held until the device was asked for: the changes are queued, and not yet in force."""

    async def go() -> None:
        async with Rig(tmp_path) as r:
            r.t.add("syn-1")
            gate = Gate()
            r.ing._writer.submit(gate.hold)
            await gate.entered()
            changes = [r.ing._writer.submit(r.store.change_consent, STORAGE, d) for d in ("withdrawn", "granted")]
            adding = asyncio.create_task(r.gw.add_device("syn-1"))
            await until(lambda: r.ing._writer._jobs.qsize() == 3)
            gate.release.set()
            with pytest.raises(GatewayRefusedError) as e:
                await adding
            for job in changes:
                await asyncio.wrap_future(job)
            assert e.value.code == "storage_consent_required"
            assert (r.gw.workers, r.t.connects) == ({}, 0)
            assert await r.gw.add_device("syn-1")  # asked for under the consent in force

    run(go())


def test_a_revoked_device_is_refused_for_that_reason_whatever_the_consent_is(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=["read", "write", "admin"])
        device = register(c, s)
        assert c.post(f"/api/v1/devices/{device['device_id']}/revocation", headers=bearer(s)).status_code == 200
        decide(c, "local_storage", "withdrawn")
        service = runtime(c).devices
        for device_id, refused in ((device["device_id"], DeviceRevokedError), ("dev_" + "0" * 24, DeviceNotFoundError)):
            assert isinstance(outcome(c, start(c, service.request_connection, principal(), device_id)), refused)


# ------------------------------------------------------------------------------------ attempts that already run
@pytest.mark.parametrize("again", [False, True])
def test_a_worker_that_waits_for_its_turn_to_connect_does_not_after_a_withdrawal(tmp_path, again):
    async def go() -> None:
        async with Rig(tmp_path, max_pending_connects=1, connect_timeout_s=5.0) as r:
            r.t.add("syn-1", connect_hang=True)
            r.t.add("syn-2")
            first = await r.gw.add_device("syn-1")
            await until(lambda: r.t.connects == 1)
            second = await r.gw.add_device("syn-2")
            await until(lambda: second.attempt == 0 and r.c("connect_attempts") == 2)
            r.store.consent.withdrawing(STORAGE)
            r.gw.request_stop_all("storage_consent_withdrawn")
            await r.ing.call_writer(r.store.change_consent, STORAGE, "withdrawn")
            if again:
                await r.ing.call_writer(r.store.change_consent, STORAGE, "granted")
            first._task.cancel()  # type: ignore[union-attr]  # the attempt that holds the only place ends
            await until(second._task.done)  # type: ignore[union-attr]
            assert r.t.connects == 1
            assert second.finished_reason == "storage_consent_withdrawn"

    run(go())


@pytest.mark.parametrize("again", [False, True])
def test_a_connection_that_opens_after_a_withdrawal_is_closed_unread(tmp_path, monkeypatch, again):
    """Nothing is asked of the device, not even who it is."""

    async def go() -> None:
        async with Rig(tmp_path, connect_timeout_s=5.0) as r:
            r.t.add("syn-1")
            opening, opened = asyncio.Event(), asyncio.Event()
            real = r.t.connect
            asked: list[str] = []

            async def connect(*args: Any, **kw: Any) -> Any:
                conn = await real(*args, **kw)
                for name in ("gatt_profile", "read_info", "start_notifications"):
                    monkeypatch.setattr(conn, name, recorded(name, getattr(conn, name)))
                opening.set()
                await opened.wait()
                return conn

            def recorded(name: str, fn: Any) -> Any:
                def call(*args: Any) -> Any:
                    asked.append(name)
                    return fn(*args)

                return call

            monkeypatch.setattr(r.t, "connect", connect)
            worker = await r.gw.add_device("syn-1")
            await opening.wait()
            r.store.consent.withdrawing(STORAGE)
            r.gw.request_stop_all("storage_consent_withdrawn")
            await r.ing.call_writer(r.store.change_consent, STORAGE, "withdrawn")
            if again:
                await r.ing.call_writer(r.store.change_consent, STORAGE, "granted")
            opened.set()
            await until(worker._task.done)  # type: ignore[union-attr]
            assert asked == []
            assert not r.t.connections[0].connected
            assert worker.finished_reason == "storage_consent_withdrawn"

    run(go())


def test_a_worker_between_two_attempts_does_not_come_back_with_a_new_consent(tmp_path):
    async def go() -> None:
        async with Rig(tmp_path) as r:
            r.t.add("syn-1", connect_failures=2)
            worker = await r.gw.add_device("syn-1")
            await until(lambda: r.c("reconnects_scheduled") >= 1)
            r.store.consent.withdrawing(STORAGE)
            r.gw.request_stop_all("storage_consent_withdrawn")
            connects = r.t.connects
            await r.ing.call_writer(r.store.change_consent, STORAGE, "withdrawn")
            await r.ing.call_writer(r.store.change_consent, STORAGE, "granted")
            await until(worker._task.done)  # type: ignore[union-attr]
            assert r.t.connects == connects
            assert worker.finished_reason == "storage_consent_withdrawn"

    run(go())
