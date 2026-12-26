"""A withdrawal the database has not taken is kept beside it (``consent-withdrawals.json``), so that no start makes the
older grant effective again. Real processes are killed at each step of a withdrawal, and the encrypted store they leave
is opened again. Three outcomes are told apart: stored, protected until it is stored, and protected by nothing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import textwrap
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from _harness import Clock
from _store import FakeProtector, Session, batch, device, make_store, undo_consent_privacy
from auralis_backend.domain import notices
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence import withdrawals as W
from auralis_backend.persistence.consent import decide
from auralis_backend.persistence.store import (
    StorageConfig,
    StorageConsentError,
    StorageError,
    TelemetryStore,
    restore_backup,
)
from auralis_backend.persistence.withdrawals import OutstandingWithdrawals
from test_consent_persistence import T0, audit
from test_gateway_lifecycle import captured
from test_persistence_crash import _env
from test_privacy_service import Privacy
from test_session_reads import System, scenario, until
from test_withdrawal_boundary import Unwritable

STORAGE, ANALYTICS, EXPORT = ConsentPurpose.LOCAL_STORAGE, ConsentPurpose.ANALYTICS, ConsentPurpose.EXPORT
KILLED = 17


def reopened(root: Path, *, at: datetime = T0) -> TelemetryStore:
    store = TelemetryStore(StorageConfig(root), FakeProtector(), clock=Clock(at))
    store.open()
    return store


def kept_beside(root: Path) -> Any:
    path = root / W.FILE_NAME
    return json.loads(path.read_text("utf-8"))["withdrawals"] if path.exists() else None


def status(store: TelemetryStore, purpose: ConsentPurpose = ANALYTICS) -> str:
    state = store.consent.state(purpose)
    assert state == store.stored_consent(purpose)
    return state.status


def withdraw_unstored(store: TelemetryStore, purpose: ConsentPurpose = ANALYTICS) -> None:
    store.consent.withdrawing(purpose)
    with Unwritable(store), pytest.raises(StorageError):
        store.change_consent(purpose, "withdrawn")
    assert store.stored_consent(purpose).in_force


def abandon(store: TelemetryStore) -> None:
    """End the process of this store without a close: nothing is written any more."""
    store._dispose()
    assert store._lock is not None
    store._lock.release()
    store._lock = None


def unwritable_file(monkeypatch: Any) -> None:
    def full(*_: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(W, "atomic_write_bytes", full)


# ------------------------------------------------------------------------------------- processes that are killed
CHILD = textwrap.dedent(
    """
    import importlib, os, pathlib, sys
    from _store import Session, batch, device, make_store
    from auralis_backend.domain.application import ConsentPurpose
    from auralis_backend.persistence.store import StorageError

    root, purpose, module, attribute, mode = sys.argv[1:6]
    purpose = ConsentPurpose(purpose)
    s = make_store(pathlib.Path(root))
    s.change_consent(ConsentPurpose.ANALYTICS, "granted")
    sess = Session(device(s))
    s.write_batch(batch(sess.start(), sess.windows(3)))
    owner = importlib.import_module(module)
    *path, name = attribute.split(".")
    for part in path:
        owner = getattr(owner, part)
    real = getattr(owner, name)

    def die(*args, **kw):
        if mode == "before":
            os._exit(17)
        if mode == "after":
            real(*args, **kw)
            os._exit(17)
        raise StorageError("disk_io", "disk full")

    setattr(owner, name, die)
    s.consent.withdrawing(purpose)
    try:
        s.change_consent(purpose, "withdrawn")
    except StorageError:
        os._exit(17)  # the withdrawal failed, and the process ends before anything is repeated
    print("UNREACHABLE", flush=True)
    """
)
STORE, FILE = "auralis_backend.persistence.store", "auralis_backend.persistence.withdrawals"


def run_child(script: str, *args: str) -> None:
    proc = subprocess.run(  # noqa: S603 - the test's own interpreter and script
        [sys.executable, "-c", script, *args], capture_output=True, text=True, timeout=120, env=_env(), check=False
    )
    assert proc.returncode == KILLED, proc.stderr
    assert "UNREACHABLE" not in proc.stdout


#: Where the process ends, and whether the withdrawal had been made durable by then. Nothing was answered in any case.
KILL_POINTS = [
    (FILE, "OutstandingWithdrawals.add", "before", False),
    (FILE, "atomic_write_bytes", "before", False),
    (FILE, "atomic_write_bytes", "after", True),
    (STORE, "TelemetryStore._tx", "before", True),
    (STORE, "TelemetryStore._tx", "fail", True),
    (STORE, "decide", "before", True),
    (STORE, "decide", "after", True),  # inside the transaction, which is rolled back
    (FILE, "OutstandingWithdrawals.settle", "before", True),  # committed; the file still names it
    (STORE, "TelemetryStore.change_consent", "after", True),
]


@pytest.mark.parametrize(("module", "attribute", "mode", "durable"), KILL_POINTS)
@pytest.mark.parametrize("purpose", [STORAGE, ANALYTICS])
def test_a_withdrawal_that_was_made_durable_survives_the_end_of_the_process(  # noqa: PLR0917
    tmp_path, purpose, module, attribute, mode, durable
):
    root = tmp_path / "store"
    run_child(CHILD, str(root), purpose.value, module, attribute, mode)
    store = reopened(root)
    other = ANALYTICS if purpose is STORAGE else STORAGE
    assert status(store, purpose) == ("withdrawn" if durable else "granted")
    assert status(store, other) == "granted"
    assert audit(store, purpose.value) == [(purpose.value, x) for x in ("granted", "withdrawn")[: 1 + durable]]
    assert kept_beside(root) is None
    (connection,) = store.reader().connections(device(store).device_id)
    ended = durable and purpose is STORAGE
    assert connection["close_cause"] == ("storage_consent_withdrawn" if ended else "gateway_unclean_shutdown")
    assert len(store.reader().device_gaps(device(store).device_id)) == (0 if ended else 1)
    if ended:
        with pytest.raises(StorageConsentError):
            store.write_batch(batch(Session(device(store, "other")).start(), batch_id="bat_" + "f" * 24))
    before = store.stored_consent(purpose)
    store.close()
    store = reopened(root, at=T0 + timedelta(days=1))  # and it is applied once
    assert store.consent.state(purpose) == before
    store.close()


REOPENING_CHILD = textwrap.dedent(
    """
    import os, pathlib, sys
    from _store import FakeProtector
    from auralis_backend.persistence import store as ST, withdrawals as W

    root, attribute = sys.argv[1:3]
    owner = W.OutstandingWithdrawals if attribute == "settle_all" else ST

    def die(*args, **kw):
        os._exit(17)

    setattr(owner, attribute, die)
    ST.TelemetryStore(ST.StorageConfig(pathlib.Path(root)), FakeProtector()).open()
    print("UNREACHABLE", flush=True)
    """
)


@pytest.mark.parametrize("at", ["settle_all", "end_grants"])  # after the commit of the start; inside its transaction
def test_a_start_that_is_killed_while_it_applies_the_withdrawal_leaves_it_to_the_next(tmp_path, at):
    root = tmp_path / "store"
    run_child(CHILD, str(root), ANALYTICS.value, STORE, "TelemetryStore._tx", "fail")
    run_child(REOPENING_CHILD, str(root), at)
    assert list(kept_beside(root)) == ["analytics"]
    store = reopened(root)
    assert status(store) == "withdrawn"
    assert [change for _, change in audit(store, "analytics")] == ["granted", "withdrawn"]
    assert kept_beside(root) is None
    store.close()


def test_a_kill_while_the_file_is_replaced_leaves_the_withdrawal_to_the_next_start(tmp_path):
    root = tmp_path / "store"
    run_child(CHILD, str(root), ANALYTICS.value, "auralis_backend.security.paths", "os.replace", "before")
    assert kept_beside(root) is None
    store = reopened(root)
    assert status(store) == "withdrawn"  # nobody had been told, but it had begun, and the disk says so
    store.close()


# -------------------------------------------------------------------------------------------- the three outcomes
def test_a_withdrawal_that_is_stored_needs_no_protection(tmp_path):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    state = store.change_consent(ANALYTICS, "withdrawn")
    assert (state.status, state.revision) == ("withdrawn", 2)
    assert store.withdrawals.outstanding() == {}
    assert kept_beside(tmp_path) is None
    store.close()


def test_a_withdrawal_the_database_does_not_take_is_protected_until_it_is(tmp_path):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    assert store.withdrawals.protected(ANALYTICS)
    assert list(kept_beside(tmp_path)) == ["analytics"]
    copy = tmp_path.parent / f"{tmp_path.name}-copy"
    shutil.copytree(tmp_path, copy, ignore=shutil.ignore_patterns("gateway.lock"))
    other = reopened(copy)
    assert status(other) == "withdrawn"
    other.close()
    assert store.change_consent(ANALYTICS, "withdrawn").status == "withdrawn"
    assert not store.withdrawals.protected(ANALYTICS)
    assert kept_beside(tmp_path) is None
    store.close()


def test_when_the_file_cannot_be_written_either_nothing_is_promised(tmp_path, monkeypatch, caplog):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    with monkeypatch.context() as m:
        unwritable_file(m)
        with captured(caplog, logging.WARNING):
            withdraw_unstored(store)
        assert store.withdrawals.outstanding() == {ANALYTICS: 2}
        assert not store.withdrawals.protected(ANALYTICS)
        assert not store.consent.permits(ANALYTICS, 1)  # in force for as long as this process runs
    assert {r.getMessage() for r in caplog.records} == {"privacy.withdrawal_unprotected"}
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "granted"
    store.close()


def test_the_protection_is_tried_again_with_the_change(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    with monkeypatch.context() as m:
        unwritable_file(m)
        withdraw_unstored(store)
    withdraw_unstored(store)  # the database still fails, the file does not
    assert store.withdrawals.protected(ANALYTICS)
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


def test_the_database_alone_is_enough(tmp_path, monkeypatch):
    unwritable_file(monkeypatch)
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    assert store.change_consent(ANALYTICS, "withdrawn").status == "withdrawn"
    assert store.withdrawals.outstanding() == {}
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


# ------------------------------------------------------------------------------------------- several withdrawals
def test_several_withdrawals_wait_side_by_side(tmp_path):
    store = make_store(tmp_path)
    for purpose in (ANALYTICS, EXPORT):
        store.change_consent(purpose, "granted")
    for purpose in ConsentPurpose:
        withdraw_unstored(store, purpose)
    assert set(kept_beside(tmp_path)) == {p.value for p in ConsentPurpose}
    store.change_consent(ANALYTICS, "withdrawn")
    assert set(kept_beside(tmp_path)) == {"local_storage", "export"}
    abandon(store)
    store = reopened(tmp_path)
    assert {status(store, p) for p in ConsentPurpose} == {"withdrawn"}
    assert kept_beside(tmp_path) is None
    store.close()


def test_an_unrelated_decision_leaves_a_withdrawal_protected(tmp_path):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    store.change_consent(EXPORT, "granted")
    store.replace_retention(30, 14)
    assert list(kept_beside(tmp_path)) == ["analytics"]
    abandon(store)
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "granted", "granted")
    store.close()


def test_an_entry_that_could_not_be_removed_does_not_end_a_later_consent(tmp_path, monkeypatch):
    """The withdrawal is stored and the user agrees again: the older note beside the database has no effect."""
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)

    def denied(*_: Any, **__: Any) -> None:
        raise PermissionError(13, "in use")

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", denied)
        store.change_consent(ANALYTICS, "withdrawn")
        granted = store.change_consent(ANALYTICS, "granted")
    assert list(kept_beside(tmp_path)) == ["analytics"]
    assert store.withdrawals.outstanding() == {}
    abandon(store)
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS) == granted
    assert kept_beside(tmp_path) is None
    store.close()


def test_a_later_consent_outranks_an_old_entry_also_in_a_database_that_counts_from_the_start(tmp_path, monkeypatch):
    """A restored database counts its revisions from where the backup was made."""
    store = make_store(tmp_path)
    name = store.backup().name
    for decision in ("granted", "withdrawn", "granted", "withdrawn", "granted"):
        store.change_consent(ANALYTICS, decision)
    withdraw_unstored(store)
    abandon(store)
    restore_backup(StorageConfig(tmp_path), FakeProtector(), name)

    def denied(*_: Any, **__: Any) -> None:
        raise PermissionError(13, "in use")

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", denied)
        store = reopened(tmp_path)
        assert status(store) == "withdrawn"
        granted = store.change_consent(ANALYTICS, "granted")
        abandon(store)
    assert list(kept_beside(tmp_path)) == ["analytics"]
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS) == granted
    store.close()


def test_a_consent_whose_commit_was_not_acknowledged_is_covered_by_the_withdrawal_that_follows(tmp_path):
    """The user agrees and withdraws. The database took the first and nobody learned of it; it did not take the
    second. The protection covers the consent that nobody knows of."""
    store = make_store(tmp_path)
    with store._tx() as conn:  # committed, and never published
        decide(conn, ANALYTICS, "granted", "2026-12-01T12:00:00.000000Z")
    store.consent.unsettle(ANALYTICS)
    store.consent.withdrawing(ANALYTICS)
    with Unwritable(store), pytest.raises(StorageError):
        store.change_consent(ANALYTICS, "withdrawn")
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


def test_a_withdrawal_whose_commit_cannot_be_established_is_stored_once(tmp_path, monkeypatch):
    """The transaction commits, its result is lost, and the row cannot be read back."""
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    real = store._tx

    @contextmanager
    def lost() -> Any:
        with real() as conn:
            yield conn
        raise StorageError("disk_io", "the result of the commit is not known")

    def unreadable(_: ConsentPurpose) -> Any:
        raise StorageError("disk_io", "unreadable")

    with monkeypatch.context() as m:
        m.setattr(store, "_tx", lost)
        m.setattr(store, "stored_consent", unreadable)
        with pytest.raises(StorageError):
            store.change_consent(ANALYTICS, "withdrawn")
    assert store.withdrawals.protected(ANALYTICS)
    assert not store.consent.permits(ANALYTICS, 1)
    abandon(store)
    store = reopened(tmp_path, at=T0 + timedelta(days=1))
    assert status(store) == "withdrawn"
    assert [change for _, change in audit(store, "analytics")] == ["granted", "withdrawn"]
    assert kept_beside(tmp_path) is None
    store.close()


def test_a_note_that_comes_after_the_withdrawal_was_stored_is_not_written(tmp_path):
    """The protection is written on another thread than the change, and may be the later one."""
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    store.consent.withdrawing(ANALYTICS)
    store.change_consent(ANALYTICS, "withdrawn")
    assert store.protect_withdrawal(ANALYTICS) is False
    assert store.withdrawals.outstanding() == {}
    assert kept_beside(tmp_path) is None
    store.close()


def test_whether_a_withdrawal_is_protected_is_told_while_the_disk_does_not_answer(tmp_path, monkeypatch):
    """The event loop asks for the readiness: it must not wait for the thread that writes the file."""
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    store.consent.withdrawing(ANALYTICS)
    writing, resume, real = threading.Event(), threading.Event(), W.atomic_write_bytes

    def slow(*args: Any) -> None:
        writing.set()
        assert resume.wait(10)
        real(*args)

    monkeypatch.setattr(W, "atomic_write_bytes", slow)
    answers: list[Any] = []
    protecting = threading.Thread(target=lambda: answers.append(store.protect_withdrawal(ANALYTICS)))
    asking = threading.Thread(target=lambda: answers.append(store.withdrawals.protected(ANALYTICS)))
    protecting.start()
    assert writing.wait(10)
    asking.start()
    asking.join(5)
    told = list(answers)
    resume.set()
    protecting.join(10)
    asking.join(10)
    assert told == [False]
    assert answers == [False, True]
    store.close()


# ------------------------------------------------------------------------- the order in the service
def test_a_withdrawal_is_protected_while_the_writer_is_busy(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        go = p.hold_writer()
        withdrawal = p.withdraw()
        await until(lambda: p.store.withdrawals.protected(ANALYTICS))
        assert kept_beside(p.store.config.directory) == {"analytics": 2}
        assert not withdrawal.done()
        go.set()
        assert (await withdrawal).status == "withdrawn"
        assert kept_beside(p.store.config.directory) is None

    scenario(tmp_path, body)


def test_the_protection_ends_within_the_turn_of_its_withdrawal(tmp_path, monkeypatch):
    """On its own thread it may be the slower one. If it came after the turn, it could meet a later decision."""

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        resume, real, writer = threading.Event(), p.store.protect_withdrawal, system.ingestion._writer._thread

        def slow(purpose: ConsentPurpose) -> bool:
            if threading.current_thread() is not writer:
                assert resume.wait(10)
            return real(purpose)

        monkeypatch.setattr(p.store, "protect_withdrawal", slow)
        withdrawal, granted = p.withdraw(), p.grant()
        await until(lambda: p.store.consent.last_revision(ANALYTICS) == 2)
        done, _ = await asyncio.wait({withdrawal, granted}, timeout=0.1)
        resume.set()
        assert done == set()
        assert ((await withdrawal).status, (await granted).status) == ("withdrawn", "granted")
        assert p.store.withdrawals.outstanding() == {}

    scenario(tmp_path, body)


def test_a_withdrawal_that_the_writer_still_has_at_the_shutdown_is_named(tmp_path):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        go = p.hold_writer()
        withdrawal = p.withdraw()
        await until(lambda: p.store.withdrawals.protected(ANALYTICS))
        unfinished = await p.svc.stop(0.05)
        go.set()
        assert unfinished == ["privacy_operations", "privacy_withdrawal_pending"]
        assert (await withdrawal).status == "withdrawn"

    scenario(tmp_path, body)


# ------------------------------------------------------------------------------ restore, migration, keys, notices
def test_a_withdrawal_outlives_the_restore_of_a_backup_that_was_made_while_it_was_missing(tmp_path):
    store = make_store(tmp_path)
    for purpose in (ANALYTICS, EXPORT):
        store.change_consent(purpose, "granted")
    withdraw_unstored(store)
    name = store.backup().name
    abandon(store)
    assert restore_backup(StorageConfig(tmp_path), FakeProtector(), name)["consents_to_renew"] == 3
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "not_asked", "not_asked")
    store.close()


def test_a_withdrawal_is_applied_after_the_database_was_migrated(tmp_path):
    store = make_store(tmp_path)
    withdraw_unstored(store, STORAGE)
    with store._tx() as conn:
        undo_consent_privacy(conn)
    abandon(store)
    store = reopened(tmp_path)
    assert status(store, STORAGE) == "withdrawn"
    assert kept_beside(tmp_path) is None
    store.close()


def test_a_withdrawal_is_applied_after_an_interrupted_and_before_a_new_key_rotation(tmp_path):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    store._require_ring().begin_rotation("database")
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    withdraw_unstored(store, STORAGE)
    store.rotate_database_key()
    assert not store.consent.permits(STORAGE, 1)
    store.close()
    store = reopened(tmp_path)
    assert status(store, STORAGE) == "withdrawn"
    store.close()


def test_a_new_notice_does_not_turn_a_withdrawal_into_a_question(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    abandon(store)
    monkeypatch.setitem(notices.NOTICES, ANALYTICS, notices.Notice(ANALYTICS, "analytics-2", "another text"))
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


# ---------------------------------------------------------------------------------------- a file that is no good
@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\x00" * 64,
        b"[]",
        b'{"format": "auralis-consent-withdrawals", "version": 1}',
        b'{"format": "another", "version": 1, "withdrawals": {}}',
        b'{"format": "auralis-consent-withdrawals", "version": 2, "withdrawals": {}}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": []}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": {"research": 1}}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": {"analytics": "1"}}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": {"analytics": true}}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": {"analytics": 0}}',
        b'{"format": "auralis-consent-withdrawals", "version": 1, "withdrawals": {}, "more": 1}',
        b" " * (W.MAX_BYTES + 1),
    ],
)
def test_a_file_that_does_not_say_what_was_withdrawn_ends_every_consent(tmp_path, content):
    """Something was withdrawn, and it cannot be told what."""
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    store.change_consent(EXPORT, "withdrawn")
    store.close()
    (tmp_path / W.FILE_NAME).write_bytes(content)
    store = reopened(tmp_path)
    assert (status(store), status(store, STORAGE), status(store, EXPORT)) == ("not_asked", "not_asked", "withdrawn")
    assert not (tmp_path / W.FILE_NAME).exists()
    assert "withdrawals_unreadable" in {e["kind"] for e in store.reader().storage_events()}
    granted = store.change_consent(ANALYTICS, "granted")
    store.close()
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS) == granted
    store.close()


def test_a_file_that_cannot_be_read_keeps_the_store_closed(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    abandon(store)

    def denied(*_: Any) -> bytes:
        raise PermissionError(13, "in use")

    with monkeypatch.context() as m:
        m.setattr(OutstandingWithdrawals, "_read", denied)
        with pytest.raises(StorageError) as e:
            reopened(tmp_path)
        assert e.value.code == "withdrawals_unavailable"
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


def test_a_directory_in_the_place_of_the_file_keeps_the_store_closed(tmp_path):
    make_store(tmp_path).close()
    (tmp_path / W.FILE_NAME).mkdir()
    with pytest.raises(StorageError) as e:
        reopened(tmp_path)
    assert e.value.code == "storage_file_not_regular"


def test_a_file_can_end_a_consent_and_never_give_one(tmp_path):
    store = make_store(tmp_path, consent=False)
    store.change_consent(EXPORT, "withdrawn")
    store.close()
    (tmp_path / W.FILE_NAME).write_bytes(W._encode(dict.fromkeys(ConsentPurpose, 7)))
    store = reopened(tmp_path)
    assert {status(store, p) for p in ConsentPurpose} == {"withdrawn"}
    assert store.stored_consent(EXPORT).revision == 1  # it was withdrawn already: nothing changes
    store.close()


def test_the_file_names_purposes_and_numbers_only(tmp_path):
    store = make_store(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    doc = json.loads((tmp_path / W.FILE_NAME).read_text("utf-8"))
    assert len(doc.pop("sha256")) == 64
    assert doc == {"format": "auralis-consent-withdrawals", "version": 2, "withdrawals": {"analytics": 2}}
    assert os.listdir(tmp_path).count(W.FILE_NAME) == 1
    store.close()
