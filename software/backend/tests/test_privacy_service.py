"""Consent changes under concurrency, cancellation, failure and shutdown (privacy/service.py), and what they do to the
analytics that are being computed. The order of events is forced with gates on the writer or reader threads."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from typing import Any

import pytest

from auralis_backend.analytics.consent import StoredConsent
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.devices.service import DeviceService
from auralis_backend.domain.application import ConsentPurpose, RetentionSettings
from auralis_backend.persistence.store import StorageError
from auralis_backend.privacy import service as privacy_module
from auralis_backend.privacy.service import PolicyVersionError, PrivacyForbiddenError, PrivacyService
from auralis_backend.sessions.service import ConsentRequiredError, HistoryUnavailableError
from test_analytics_lifecycle import Analytics, hold
from test_device_cancellation import principal
from test_session_reads import TIMEOUT, System, cancelled, scenario, until

STORAGE, ANALYTICS, EXPORT = ConsentPurpose.LOCAL_STORAGE, ConsentPurpose.ANALYTICS, ConsentPurpose.EXPORT
VERSION = {STORAGE: "local-storage-1", ANALYTICS: "analytics-1", EXPORT: "export-1"}
REPEATS = 15


class Privacy:
    def __init__(self, system: System) -> None:
        self.system, self.store = system, system.store
        self.devices = DeviceService(storage_enabled=True)
        self.devices.start(system.store, system.ingestion, None)
        self.svc = PrivacyService(system.svc, self.devices)
        self.svc.start(system.store, system.ingestion)

    def grant(self, purpose: ConsentPurpose = ANALYTICS) -> asyncio.Task[Any]:
        return asyncio.create_task(self.svc.grant(principal(), purpose, VERSION[purpose]))

    def withdraw(self, purpose: ConsentPurpose = ANALYTICS) -> asyncio.Task[Any]:
        return asyncio.create_task(self.svc.withdraw(principal(), purpose))

    async def statuses(self) -> list[str]:
        return [r.status for r in await self.svc.consents()]

    def audit(self) -> list[str]:
        with self.store.reader().snapshot() as conn:
            q = "SELECT change FROM privacy_events WHERE topic = 'analytics' ORDER BY id"
            return list(conn.exec_driver_sql(q).scalars())

    def hold_writer(self) -> threading.Event:
        """Occupies the writer thread until the event is set."""
        go, held = threading.Event(), threading.Event()

        def wait() -> None:
            held.set()
            assert go.wait(TIMEOUT)

        self.system.ingestion._writer.submit(wait).add_done_callback(lambda f: f.exception())
        assert held.wait(TIMEOUT)
        return go

    def fail(self, monkeypatch: Any, times: int = 1, *, reads: bool = False) -> dict[str, int]:
        """The next ``times`` changes fail before their commit; with ``reads`` the state cannot be read back either."""
        left = {"n": times}
        real, stored = self.store._tx, self.store.stored_consent

        def tx() -> Any:
            if left["n"]:
                left["n"] -= 1
                raise StorageError("disk_io", "disk full")
            return real()

        def read(purpose: ConsentPurpose) -> Any:
            if left.get("reads"):
                raise StorageError("disk_io", "unreadable")
            return stored(purpose)

        left["reads"] = int(reads)
        monkeypatch.setattr(self.store, "_tx", tx)
        monkeypatch.setattr(self.store, "stored_consent", read)
        return left


def consistent(p: Privacy) -> None:
    for purpose in ConsentPurpose:
        assert p.store.consent.state(purpose) == p.store.stored_consent(purpose)


# ---------------------------------------------------------------------------------------------- concurrency
def test_two_clients_that_grant_at_the_same_time_make_one_change(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        first, second = await asyncio.gather(p.grant(), p.grant())
        assert first == second
        assert p.audit() == ["granted"]

    scenario(tmp_path, body)


def test_concurrent_decisions_take_effect_one_after_the_other(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        for i in range(REPEATS):
            order = (p.grant, p.withdraw) if i % 2 else (p.withdraw, p.grant)
            go = p.hold_writer()
            tasks = [f() for f in order]
            await asyncio.sleep(0)
            go.set()
            results = await asyncio.gather(*tasks)
            assert [r.status for r in results] == (["granted", "withdrawn"] if i % 2 else ["withdrawn", "granted"])
            assert (await p.statuses())[1] == results[-1].status
            consistent(p)

    scenario(tmp_path, body)


def test_repeated_withdrawals_make_one_change(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        records = await asyncio.gather(*(p.withdraw() for _ in range(5)))
        assert len({r.changed_at for r in records}) == 1
        assert p.audit() == ["granted", "withdrawn"]

    scenario(tmp_path, body)


# --------------------------------------------------------------------------------------------- cancellation
@pytest.mark.parametrize("waiting_for", ["writer", "turn"])
def test_a_decision_whose_request_is_cancelled_is_still_carried_out(tmp_path, waiting_for):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        go = p.hold_writer()
        first = [p.grant(EXPORT)] if waiting_for == "turn" else []
        await asyncio.sleep(0)
        task = p.withdraw()
        await asyncio.sleep(0.01)
        await cancelled(task)
        assert not p.store.consent.permits(ANALYTICS, 1) or waiting_for == "turn"
        go.set()
        await asyncio.gather(*first)
        assert await p.svc.stop(TIMEOUT) == []
        assert p.store.consent.state(ANALYTICS).status == "withdrawn"
        consistent(p)

    scenario(tmp_path, body)


def test_a_cancelled_change_that_fails_is_counted_and_leaves_no_unread_error(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        p.fail(monkeypatch)
        go = p.hold_writer()
        task = p.grant()
        await asyncio.sleep(0.01)
        await cancelled(task)
        go.set()
        assert await p.svc.stop(TIMEOUT) == []
        assert p.svc.counters.get("persistence_failures") == 1

    scenario(tmp_path, body)


# ------------------------------------------------------------------------------------------------- failures
def test_a_withdrawal_refuses_before_it_is_written(tmp_path):
    """The writer may be busy for a while: nothing is permitted meanwhile, and nothing is reported as decided."""

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        go = p.hold_writer()
        try:
            task = p.withdraw()
            await asyncio.wait({task}, timeout=0.05)
            assert not task.done()
            assert p.store.stored_consent(ANALYTICS).status == "granted"
            assert p.store.consent.grant(ANALYTICS) is None
        finally:
            go.set()
        assert (await task).status == "withdrawn"
        consistent(p)

    scenario(tmp_path, body)


def test_a_withdrawal_that_cannot_be_stored_stays_in_effect_and_is_repeated(tmp_path, monkeypatch):
    """The user has withdrawn: whatever the database still says, nothing is processed, and nothing is reported either
    until both agree."""

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        analytics = Analytics(system, StoredConsent(system.svc))
        assert await analytics.ask("trends")
        left = p.fail(monkeypatch, 3)
        with pytest.raises(HistoryUnavailableError) as e:
            await p.withdraw()
        assert e.value.reason == "persistence_failed"
        with pytest.raises(HistoryUnavailableError):  # not "granted", not "withdrawn"
            await p.svc.consents()
        with pytest.raises(HistoryUnavailableError):
            await analytics.ask("trends")
        with pytest.raises(HistoryUnavailableError):  # a grant does not overtake it
            await p.grant()
        assert left["n"] == 0
        await p.svc.settle()  # what the maintenance does
        assert await p.statuses() == ["granted", "withdrawn", "not_asked"]
        consistent(p)
        assert p.audit() == ["granted", "withdrawn"]
        with pytest.raises(ConsentRequiredError):
            await analytics.ask("trends")

    scenario(tmp_path, body)


def test_a_grant_that_cannot_be_stored_permits_nothing(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        p.fail(monkeypatch)
        with pytest.raises(HistoryUnavailableError):
            await p.grant()
        assert await p.statuses() == ["granted", "not_asked", "not_asked"]
        assert (await p.grant()).status == "granted"

    scenario(tmp_path, body)


def test_a_grant_whose_outcome_is_unknown_is_established_by_the_next_operation(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        left = p.fail(monkeypatch, reads=True)
        with pytest.raises(HistoryUnavailableError):
            await p.grant()
        with pytest.raises(HistoryUnavailableError):
            await p.svc.consents()
        assert not p.store.consent.permits(ANALYTICS, 1)
        left["reads"] = 0
        assert await p.statuses() == ["granted", "not_asked", "not_asked"]

    scenario(tmp_path, body)


def test_a_withdrawal_left_over_is_stored_by_the_shutdown(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        assert await p.svc.stop(TIMEOUT) == []
        assert p.store.stored_consent(ANALYTICS).status == "withdrawn"

    scenario(tmp_path, body)


def test_a_withdrawal_that_the_shutdown_cannot_store_is_named(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch, 5)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        assert await p.svc.stop(TIMEOUT) == ["privacy_withdrawal_pending"]  # kept beside the database

    scenario(tmp_path, body)


# ------------------------------------------------------------------------------------------------- analytics
@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize("stage", ["read", "render"])
@pytest.mark.parametrize("operation", ["summary", "trends"])
def test_analytics_begun_under_a_withdrawn_consent_are_never_returned(tmp_path, monkeypatch, operation, stage, again):
    """Also when the user has consented again before they were ready."""

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        a = Analytics(system, StoredConsent(system.svc))
        gate = hold(monkeypatch, a, operation, stage)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = a.ask(operation)
        await gate.entered()
        await p.withdraw()
        if again:
            await p.grant()
        gate.release.set()
        with pytest.raises(ConsentRequiredError):
            await task
        if again:
            assert await a.ask(operation)

    scenario(tmp_path, body)


def test_a_queued_summary_does_not_use_a_later_grant(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        a = Analytics(system, StoredConsent(system.svc))
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        running = a.ask("summary")
        await gate.entered()
        queued = a.ask("summary")
        await until(lambda: a.svc._waiting == 1)
        await p.withdraw()
        await p.grant()
        gate.release.set()
        for task in (running, queued):
            with pytest.raises(ConsentRequiredError):
                await task
        assert gate.completed == 1  # the queued one read nothing

    scenario(tmp_path, body)


# ----------------------------------------------------------------------------------------------- shutdown
def test_a_stop_waits_for_the_running_change_and_refuses_new_ones(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        go = p.hold_writer()
        task = p.grant()
        await asyncio.sleep(0.01)
        stopping = asyncio.create_task(p.svc.stop(TIMEOUT))
        await asyncio.sleep(0.01)
        for refused in (p.svc.consents(), p.withdraw(), p.svc.summary(principal())):
            with pytest.raises(HistoryUnavailableError) as e:
                await refused
            assert e.value.reason == "stopping"
        assert not stopping.done()
        go.set()
        assert await stopping == []
        assert (await task).status == "granted"

    scenario(tmp_path, body)


def test_a_change_that_does_not_finish_is_named_by_the_shutdown(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        go = p.hold_writer()
        task = p.grant()
        await asyncio.sleep(0.01)
        assert await p.svc.stop(0.05) == ["privacy_operations"]
        go.set()
        await task

    scenario(tmp_path, body)


def test_the_answer_to_a_withdrawal_does_not_wait_for_a_device_that_hangs(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_module, "RECORDING_END_S", 0.05)

    async def body(system: System) -> None:
        p = Privacy(system)
        hanging = asyncio.Event()

        class Gateway:
            def __init__(self) -> None:
                self.stopped: list[str] = []

            def request_stop_all(self, cause: str) -> None:
                self.stopped.append(cause)

            async def withdraw_all(self, cause: str, *, timeout_s: float) -> list[str]:
                await hanging.wait()
                return ["peer"]

        gateway = Gateway()
        p.devices.gateway = gateway  # type: ignore[assignment]
        record = await asyncio.wait_for(p.withdraw(STORAGE), TIMEOUT)
        assert record.status == "withdrawn"
        assert gateway.stopped == ["storage_consent_withdrawn"]
        stopping = asyncio.create_task(p.svc.stop(TIMEOUT))
        await asyncio.sleep(0.01)
        assert not stopping.done()  # the connection is still owned
        hanging.set()
        assert await stopping == []
        assert p.svc.counters.get("recordings_ended_late") == 1
        p.devices.gateway = None

    scenario(tmp_path, body)


# ------------------------------------------------------------------------------- what stores data beside recording
@pytest.mark.parametrize("again", [False, True])
def test_a_note_that_waited_during_a_withdrawal_is_not_stored(tmp_path, again):
    """It was admitted under a consent that has ended when its transaction runs, also if there is a new one."""

    async def body(system: System) -> None:
        p = Privacy(system)
        async with system.svc._annotation_turn:
            note = system.write()
            await until(lambda: bool(system.svc._annotation_turn._waiters))  # type: ignore[attr-defined]
            await p.withdraw(STORAGE)
            if again:
                await p.grant(STORAGE)
        with pytest.raises(ConsentRequiredError):
            await note
        assert system.svc.counters.get("annotations_refused_consent") == 1
        if again:
            assert await system.write()

    scenario(tmp_path, body)


def test_a_note_without_consent_is_refused_at_once_and_a_later_consent_does_not_admit_it(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.withdraw(STORAGE)
        go = p.hold_writer()
        try:
            note, later = system.write(), p.grant(STORAGE)
            done, _ = await asyncio.wait({note}, timeout=1.0)
            assert done == {note}
        finally:
            go.set()
        with pytest.raises(ConsentRequiredError):
            await note
        await later

    scenario(tmp_path, body)


def test_a_note_is_unavailable_while_the_consent_is_not_established(tmp_path):
    async def body(system: System) -> None:
        system.store.consent.unsettle(STORAGE)
        with pytest.raises(HistoryUnavailableError) as e:
            await system.write()
        assert e.value.reason == "consent_unavailable"

    scenario(tmp_path, body)


def test_the_maintenance_establishes_what_a_failure_left_open(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_module, "MAINTENANCE_INTERVAL_S", 0.0)

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch, 3)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        assert p.svc.readiness()[::2] == ("not_ready", "withdrawal_pending")
        task = asyncio.create_task(p.svc.run_maintenance())
        await until(lambda: p.svc.readiness()[0] == "ready")
        await cancelled(task)
        assert p.store.stored_consent(ANALYTICS).status == "withdrawn"

    scenario(tmp_path, body)


def test_a_withdrawal_that_is_missing_does_not_stand_in_the_way_of_another_purpose(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant(EXPORT)
        left = p.fail(monkeypatch, 1, reads=True)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw(EXPORT)
        assert (await p.grant(ANALYTICS)).status == "granted"  # neither waits for the other nor settles it
        assert p.store.consent.unsettled() == [EXPORT]
        left["reads"] = 0
        assert await p.svc.settle()
        assert p.store.stored_consent(EXPORT).status == "withdrawn"
        consistent(p)

    scenario(tmp_path, body)


def test_the_user_can_repeat_a_withdrawal_that_was_not_stored(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        assert (await p.withdraw()).status == "withdrawn"
        assert p.audit() == ["granted", "withdrawn"]
        assert p.svc.counters.get("consents_withdrawn") == 1
        consistent(p)

    scenario(tmp_path, body)


@pytest.mark.parametrize("by", ["list", "maintenance"])
def test_a_missing_withdrawal_whose_repetition_is_cancelled_is_not_repeated_again(tmp_path, monkeypatch, by):
    """Whoever set it off has gone, the write goes on: it must be known to be done, or it would be written again later,
    in the place of what the user has decided since, and the shutdown would report it as lost."""
    monkeypatch.setattr(privacy_module, "MAINTENANCE_INTERVAL_S", 0.0)

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        go = p.hold_writer()
        task = asyncio.create_task(p.svc.run_maintenance() if by == "maintenance" else p.svc.consents())
        await until(p.svc._turn.locked)
        await asyncio.sleep(0.01)
        task.cancel()
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await until(lambda: p.store.consent.unsettled() == [])
        assert await p.svc.stop(TIMEOUT) == []
        assert not p.svc._withdrawals
        assert p.store.stored_consent(ANALYTICS).status == "withdrawn"
        assert p.audit() == ["granted", "withdrawn"]

    scenario(tmp_path, body)


def test_while_a_state_is_not_established_there_is_no_list_and_no_summary(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        p.fail(monkeypatch, 100, reads=True)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw()
        for ask in (p.svc.consents, lambda: p.svc.summary(principal())):
            with pytest.raises(HistoryUnavailableError):
                await ask()
        assert not await p.svc.settle()
        system.store.consent.withdrawing(EXPORT)  # held by a change that is not one of this service
        monkeypatch.undo()
        with pytest.raises(HistoryUnavailableError) as e:
            await p.svc.consents()
        assert e.value.reason == "consent_unavailable"

    scenario(tmp_path, body)


def test_without_an_open_store_nothing_is_decided_and_nothing_is_claimed(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        assert p.svc.readiness()[0] == "ready"
        p.svc.store = None
        assert p.svc.readiness()[::2] == ("not_ready", "storage_unavailable")
        assert not await p.svc.settle()
        with pytest.raises(HistoryUnavailableError):
            await p.svc._decide(principal(), ANALYTICS, "granted")
        assert await p.svc.stop(TIMEOUT) == []
        assert p.svc.readiness()[::2] == ("not_ready", "stopping")

    scenario(tmp_path, body)


def test_a_defect_in_a_change_is_counted_and_raised(tmp_path, monkeypatch):
    """Not a failure of the storage: the audit of the change itself is broken."""

    async def body(system: System) -> None:
        p = Privacy(system)

        def broken(*_a: Any, **_k: Any) -> None:
            raise KeyError("purpose")

        monkeypatch.setattr(privacy_module, "_revision", broken)
        with pytest.raises(KeyError):
            await p.grant()
        assert p.svc.counters.get("persistence_failures") == 1
        assert p.store.consent.grant(ANALYTICS) is None
        monkeypatch.undo()
        assert (await p.grant()).status == "granted"  # the turn was given back

    scenario(tmp_path, body)


def test_a_retention_setting_that_cannot_be_stored_is_not_reported_as_set(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        p.fail(monkeypatch)
        settings = RetentionSettings(records_days=30, logs_days=7)
        with pytest.raises(HistoryUnavailableError):
            await p.svc.replace_retention(principal(), settings)
        assert b'"records_days":null' in await p.svc.summary(principal())
        assert await p.svc.replace_retention(principal(), settings) == settings

    scenario(tmp_path, body)


# --------------------------------------------------------------------------------------------------- refusals
def test_what_is_refused_is_refused_before_anything_is_changed(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        some = replace(principal(), access=ResourceAccess(devices=frozenset()))
        for version in ("", "analytics-0", "export-1"):
            with pytest.raises(PolicyVersionError):
                await p.svc.grant(principal(), ANALYTICS, version)
        with pytest.raises(PrivacyForbiddenError):
            await p.svc.grant(some, ANALYTICS, VERSION[ANALYTICS])
        with pytest.raises(PrivacyForbiddenError):
            await p.svc.replace_retention(some, RetentionSettings(records_days=1, logs_days=1))
        assert p.audit() == []

    scenario(tmp_path, body)
