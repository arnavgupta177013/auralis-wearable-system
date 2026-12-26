"""A repeated note is answered from one snapshot in which the session still exists. Retention deletes a session in two
steps (``persistence/retention.py``): after the first one its rows are still there, but no read may return them. The
repeat is held between its access check, the lookup of its key and the read of the note; the session expires there."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from _sessions import NOTE, Recorder
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.contracts.session_models import AnnotationCreate
from auralis_backend.sessions.service import AnnotationKeyReusedError, SessionNotFoundError
from test_consent_admission import KEY, hold, write
from test_device_cancellation import principal
from test_session_reads import System, scenario

IN_2027 = datetime(2027, 6, 1, tzinfo=UTC)
#: What the repeat has done when the session expires.
STAGES = ("find", "idempotency")


async def expire(system: System) -> None:
    """The first step of the retention: the session is deleted, its rows are still to be erased."""
    writer = system.ingestion.call_writer
    await writer(system.store.replace_retention, 1, 14)
    step = await writer(lambda: system.store.retention_step(IN_2027, limit=1))
    assert step.expired == system.sid


def rows(system: System) -> int:
    with system.store.reader().snapshot() as conn:
        return int(conn.exec_driver_sql("SELECT count(*) FROM user_annotations").scalar_one())


@pytest.mark.parametrize("stage", STAGES)
def test_a_repeat_does_not_return_the_note_of_a_session_that_expired_meanwhile(tmp_path, monkeypatch, stage):
    async def body(system: System) -> None:
        await write(system)
        gate = hold(monkeypatch, system.svc.repo, stage)
        system.gates = [gate]  # type: ignore[attr-defined]
        again = write(system)
        await gate.entered()
        await expire(system)
        gate.release.set()
        with pytest.raises(SessionNotFoundError):
            await again
        assert rows(system) == 1  # erased later: it must not be readable meanwhile
        assert system.svc.counters.get("idempotency_replays") == 0
        with pytest.raises(SessionNotFoundError):  # like every request that comes later
            await write(system)

    scenario(tmp_path, body)


@pytest.mark.parametrize("stage", STAGES)
def test_a_repeat_after_the_rows_are_erased_is_answered_alike(tmp_path, monkeypatch, stage):
    async def body(system: System) -> None:
        await write(system)
        gate = hold(monkeypatch, system.svc.repo, stage)
        system.gates = [gate]  # type: ignore[attr-defined]
        again = write(system)
        await gate.entered()
        await expire(system)
        while (await system.ingestion.call_writer(lambda: system.store.retention_step(IN_2027, limit=500))).worked:
            pass
        assert rows(system) == 0
        gate.release.set()
        with pytest.raises(SessionNotFoundError):
            await again

    scenario(tmp_path, body)


def test_a_repeat_that_read_the_note_before_the_session_expired_is_answered(tmp_path, monkeypatch):
    """Its snapshot is older than the deletion: the answer was true when it was read."""

    async def body(system: System) -> None:
        first = await write(system)
        gate = hold(monkeypatch, system.svc.repo, "annotation")
        system.gates = [gate]  # type: ignore[attr-defined]
        again = write(system)
        await gate.entered()
        await expire(system)
        gate.release.set()
        assert await again == first
        assert system.svc.counters.get("idempotency_replays") == 1

    scenario(tmp_path, body)


def test_the_expiry_of_another_session_does_not_disturb_a_repeat(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        def record() -> str:
            other = Recorder(system.store, "other", start=datetime(2027, 5, 31, 12, 0, tzinfo=UTC))
            other.boot().windows(1).disconnect()
            return other.session_id

        kept = await system.ingestion.call_writer(record)
        first = await write(system, kept)
        gate = hold(monkeypatch, system.svc.repo, "idempotency")
        system.gates = [gate]  # type: ignore[attr-defined]
        again = write(system, kept)
        await gate.entered()
        await expire(system)
        gate.release.set()
        assert await again == first

    scenario(tmp_path, body)


def test_a_repeat_whose_note_is_gone_is_answered_like_one_whose_session_is(tmp_path, monkeypatch):
    """No operation deletes a note without its session. If one is missing, the repeat neither fails nor returns it."""

    async def body(system: System) -> None:
        await write(system)
        monkeypatch.setattr(system.svc.repo, "annotation", lambda *_a: None)
        with pytest.raises(SessionNotFoundError):
            await write(system)
        assert system.svc.counters.get("idempotency_replays") == 0

    scenario(tmp_path, body)


def test_a_key_used_for_other_content_is_refused_before_the_session_is_read_again(tmp_path, monkeypatch):
    """The refusal says nothing about the session or the note, and the client had access when it was admitted."""

    async def body(system: System) -> None:
        await write(system)
        gate = hold(monkeypatch, system.svc.repo, "idempotency")
        system.gates = [gate]  # type: ignore[attr-defined]
        other = write(system, text="another text")
        await gate.entered()
        await expire(system)
        gate.release.set()
        with pytest.raises(AnnotationKeyReusedError):
            await other

    scenario(tmp_path, body)


def test_a_client_without_access_to_the_device_gets_no_repeat(tmp_path):
    async def body(system: System) -> None:
        await write(system)
        from dataclasses import replace  # noqa: PLC0415

        limited: Any = replace(principal(), access=ResourceAccess(devices=frozenset()))
        request = system.svc.create_annotation(limited, system.sid, AnnotationCreate(**NOTE), KEY)
        with pytest.raises(SessionNotFoundError):
            await asyncio.ensure_future(request)

    scenario(tmp_path, body)
