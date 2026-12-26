"""The privacy summary describes one committed state: consents, retention and holdings are read in the same snapshot.
No consent is reported as given that the user is withdrawing or has withdrawn when the answer is made. The read is held
inside its snapshot or before it, and the changes happen there."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from _sessions import Recorder
from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, ResourceAccess
from auralis_backend.domain.application import ConsentPurpose, RetentionSettings
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.privacy import BYTES_PER_RECORD
from auralis_backend.privacy import service as privacy_module
from auralis_backend.sessions.service import HistoryUnavailableError
from test_annotation_replay import expire
from test_device_cancellation import principal
from test_privacy_service import ANALYTICS, EXPORT, STORAGE, Privacy
from test_session_reads import Gate, System, scenario, until


def ask(p: Privacy, access: ResourceAccess = LOCAL_OPERATOR_ACCESS) -> asyncio.Task[bytes]:
    return asyncio.create_task(p.svc.summary(replace(principal(), access=access)))


def consents(body: bytes) -> dict[str, str]:
    return {c["purpose"]: c["status"] for c in json.loads(body)["consents"]}


def hold(monkeypatch: Any, system: System, when: str = "inside") -> Gate:
    """Hold the first summary: ``inside`` its snapshot, after the holdings were counted, or ``before`` it begins."""
    gate = Gate()
    system.gates = [gate]  # type: ignore[attr-defined]
    if when == "inside":
        real = privacy_module.holdings

        def held(*args: Any) -> Any:
            found = real(*args)
            gate.hold()
            return found

        monkeypatch.setattr(privacy_module, "holdings", held)
        return gate
    snapshot = system.svc.repo.snapshot  # type: ignore[union-attr]

    def begun() -> Any:
        gate.hold()
        return snapshot()

    monkeypatch.setattr(system.svc.repo, "snapshot", begun)
    return gate


@pytest.mark.parametrize("when", ["inside", "before"])
@pytest.mark.parametrize("decisions", [("withdrawn",), ("withdrawn", "granted"), ("granted",)])
def test_a_decision_made_while_the_summary_is_read_is_in_the_answer(tmp_path, monkeypatch, when, decisions):
    async def body(system: System) -> None:
        p = Privacy(system)
        if decisions[0] == "withdrawn":
            await p.grant()
        gate = hold(monkeypatch, system, when)
        task = ask(p)
        await gate.entered()
        records = [await (p.grant() if d == "granted" else p.withdraw()) for d in decisions]
        gate.release.set()
        listed = {c["purpose"]: c for c in json.loads(await task)["consents"]}["analytics"]
        assert listed == json.loads(records[-1].model_dump_json())

    scenario(tmp_path, body)


def test_the_parts_of_the_answer_come_from_the_same_moment(tmp_path, monkeypatch):
    """Changes that were made one after the other are never seen in the wrong order: a summary that shows the later one
    shows the earlier one."""

    async def body(system: System) -> None:
        p = Privacy(system)
        gate = hold(monkeypatch, system, "before")
        task = ask(p)
        await gate.entered()
        await p.grant(EXPORT)
        await p.svc.replace_retention(principal(), RetentionSettings(records_days=30, logs_days=7))
        await system.ingestion.call_writer(lambda: Recorder(system.store, "other").boot().windows(2).disconnect())
        gate.release.set()
        answer = json.loads(await task)
        assert (answer["sessions"], answer["records"], answer["devices"]) == (2, 4 + 3, 2)
        assert answer["retention"] == {"records_days": 30, "logs_days": 7}
        assert consents(await ask(p))["export"] == "granted"
        assert {c["purpose"]: c["status"] for c in answer["consents"]}["export"] == "granted"

    scenario(tmp_path, body)


def test_what_changes_after_the_snapshot_is_not_mixed_into_it(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        gate = hold(monkeypatch, system)
        task = ask(p)
        await gate.entered()
        await p.svc.replace_retention(principal(), RetentionSettings(records_days=30, logs_days=7))
        await system.ingestion.call_writer(lambda: Recorder(system.store, "other").boot().windows(2).disconnect())
        gate.release.set()
        answer = json.loads(await task)
        assert (answer["sessions"], answer["records"], answer["devices"]) == (1, 4, 1)
        assert answer["retention"] == {"records_days": None, "logs_days": 14}

    scenario(tmp_path, body)


@pytest.mark.parametrize("when", ["inside", "before"])
def test_a_withdrawal_that_is_being_written_is_waited_for(tmp_path, monkeypatch, when):
    """The stored row still says "granted": that is not reported."""

    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        gate = hold(monkeypatch, system, when)
        task = ask(p)
        await gate.entered()
        go = p.hold_writer()
        withdrawal = p.withdraw()
        await until(lambda: p.store.consent.grant(ANALYTICS) is None)
        gate.release.set()
        done, _ = await asyncio.wait({task}, timeout=0.1)
        go.set()
        assert done == set()
        assert (await withdrawal).status == "withdrawn"
        assert consents(await task)["analytics"] == "withdrawn"

    scenario(tmp_path, body)


@pytest.mark.parametrize("when", ["inside", "before"])
def test_there_is_no_summary_while_a_withdrawal_is_not_stored(tmp_path, monkeypatch, when):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        with monkeypatch.context() as m:
            gate = hold(m, system, when)
            task = ask(p)
            await gate.entered()
            p.fail(m, 100)
            with pytest.raises(HistoryUnavailableError):
                await p.withdraw()
            gate.release.set()
            with pytest.raises(HistoryUnavailableError):
                await task
        assert p.svc.counters.get("privacy_summaries") == 0
        assert consents(await ask(p))["analytics"] == "withdrawn"  # written by the request that asks

    scenario(tmp_path, body)


def test_there_is_no_summary_while_a_consent_cannot_be_read(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()
        gate = hold(monkeypatch, system)
        task = ask(p)
        await gate.entered()
        left = p.fail(monkeypatch, 1, reads=True)
        with pytest.raises(HistoryUnavailableError):
            await p.grant(EXPORT)
        gate.release.set()
        with pytest.raises(HistoryUnavailableError):
            await task
        left["reads"] = 0
        assert consents(await ask(p)) == {"local_storage": "granted", "analytics": "granted", "export": "not_asked"}

    scenario(tmp_path, body)


def test_a_summary_that_is_overtaken_every_time_is_refused_and_not_guessed(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        reads = 0
        real = system.svc.read_snapshot

        async def overtaken(*args: Any) -> bytes:
            nonlocal reads
            answer = await real(*args)
            reads += 1
            await (p.grant() if reads % 2 else p.withdraw())
            return answer

        monkeypatch.setattr(system.svc, "read_snapshot", overtaken)
        with pytest.raises(HistoryUnavailableError) as e:
            await ask(p)
        assert e.value.reason == "consent_changing"
        assert reads == privacy_module.SUMMARY_ATTEMPTS

    scenario(tmp_path, body)


@pytest.mark.parametrize("when", ["inside", "before"])
def test_a_session_that_expires_meanwhile_is_counted_whole_or_not_at_all(tmp_path, monkeypatch, when):
    async def body(system: System) -> None:
        p = Privacy(system)
        gate = hold(monkeypatch, system, when)
        task = ask(p)
        await gate.entered()
        await expire(system)
        gate.release.set()
        answer = json.loads(await task)
        held = (answer["sessions"], answer["records"], answer["oldest_record_at"] is None, answer["retention"])
        kept, limited = {"records_days": None, "logs_days": 14}, {"records_days": 1, "logs_days": 14}
        assert held == ((1, 4, False, kept) if when == "inside" else (0, 0, True, limited))

    scenario(tmp_path, body)


@pytest.mark.parametrize("scope", ["other_device", "no_device", "no_origin"])
def test_a_restricted_client_gets_the_same_consents_and_an_estimate_of_its_own(tmp_path, monkeypatch, scope):
    async def body(system: System) -> None:
        p = Privacy(system)
        await p.grant()

        def record() -> str:
            other = Recorder(system.store, "other", start=datetime(2026, 12, 3, tzinfo=UTC))
            other.boot().windows(1).disconnect()
            return other.device_id

        other = await system.ingestion.call_writer(record)
        access, expected = {
            "other_device": (ResourceAccess(devices=frozenset({other})), (1, 1, 2)),
            "no_device": (ResourceAccess(devices=frozenset()), (0, 0, 0)),
            "no_origin": (ResourceAccess(origins=frozenset({DataOrigin.DEVICE_LIVE})), (2, 0, 0)),
        }[scope]
        gate = hold(monkeypatch, system)
        task = ask(p, access)
        await gate.entered()
        await p.withdraw()
        gate.release.set()
        answer = json.loads(await task)
        assert (answer["devices"], answer["sessions"], answer["records"]) == expected
        assert answer["storage_bytes"] == expected[2] * BYTES_PER_RECORD
        assert {c["purpose"]: c["status"] for c in answer["consents"]} == {
            STORAGE.value: "granted",
            ConsentPurpose.ANALYTICS.value: "withdrawn",
            EXPORT.value: "not_asked",
        }

    scenario(tmp_path, body)
