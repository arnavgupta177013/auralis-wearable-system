"""What a summary may cost: how many episodes a recording can have, the limit of one answer, the turns of the summaries,
and what is left of a summary nobody waits for (analytics/service.py, analytics/rules.py, services/reads.py).

Real encrypted temporary stores with synthetic records; every interleaving is held with events.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any

import pytest

from _analytics import Consent, analytics_client, play, summary
from _devices import enrol
from _sessions import Recorder, get, recording, refusal
from auralis_backend.analytics import rules
from auralis_backend.analytics import service as analytics_module
from auralis_backend.analytics.rules import MAX_EPISODES, TooManyEpisodesError, positive_runs
from auralis_backend.analytics.service import MAX_SUMMARIES, MAX_WAITING, ConsentRequiredError
from auralis_backend.domain.application import SessionAnalytics
from auralis_backend.sessions.service import HistoryUnavailableError
from test_analytics_lifecycle import Analytics, hold
from test_session_reads import TIMEOUT, UNFINISHED, Gate, System, cancelled, scenario, until

LIMIT = (409, "analytics_episode_limit_reached")


# ---------------------------------------------------------------------------------------- how many there can be
@pytest.mark.parametrize("n", [1, 2, 3, 10])
def test_isolated_positive_windows_are_as_many_episodes_as_windows(tmp_path, n):
    """Neither half the windows nor half and one: ``n`` stored windows, all positive, none beside another."""
    with recording(tmp_path) as store:
        sid = play(Recorder(store).boot(), "Px" * n).session_id
    with analytics_client(tmp_path) as c:
        body = summary(c, enrol(c), sid).json()
    assert body["coverage"]["windows"]["observed"] == n
    assert len(body["alert_episodes"]) == body["positive_smoothed_windows"] == n
    assert [e["first_device_seq"] for e in body["alert_episodes"]] == list(range(0, 2 * n, 2))


def test_episodes_are_bounded_by_the_positive_windows_and_the_places_between_the_others():
    """Every history of up to eight produced windows: positive, stored otherwise, or missing."""
    for length in range(9):
        for letters in itertools.product("P.x", repeat=length):
            positive = [i for i, x in enumerate(letters) if x == "P"]
            other = length - len(positive)
            episodes = len(positive_runs(positive, MAX_EPISODES))
            assert episodes <= min(len(positive), other + 1) <= (length + 1) // 2


def test_the_frozen_smoother_starts_at_most_one_episode_in_three_delivered_windows():
    """4 of 5; a window that is not valid enters as 0 and is never positive. All decisions of twelve windows."""
    most = 0
    for decisions in itertools.product((0, 1), repeat=12):
        history, positive = [0] * 5, []
        for i, d in enumerate(decisions):
            history = [*history[1:], d]
            if sum(history) >= 4:
                positive.append(i)
        most = max(most, len(positive_runs(positive, MAX_EPISODES)))
        assert len(positive_runs(positive, MAX_EPISODES)) <= 12 // 3
    assert most == 3


# ----------------------------------------------------------------------------------------------- the limit
def test_a_day_of_windows_never_reaches_the_limit():
    assert 24 * 3600 // 5 < MAX_EPISODES == 20_000


def test_the_run_finder_stops_reading_at_the_first_run_too_many():
    read = []

    def isolated() -> Any:
        for seq in itertools.count(0, 2):  # it never ends
            read.append(seq)
            yield seq

    with pytest.raises(TooManyEpisodesError):
        positive_runs(isolated(), 5)
    assert len(read) == 6
    assert len(positive_runs(range(0, 10, 2), 5)) == 5
    assert [r.windows for r in positive_runs(range(100), 1)] == [100]


def test_a_summary_with_more_episodes_than_the_limit_is_refused_whole_and_one_at_the_limit_is_complete(
    tmp_path, monkeypatch
):
    with recording(tmp_path) as store:
        d = Recorder(store)
        at = play(d.boot(), "PNPNPN").session_id
        over = play(d.boot(), "PNPWPRPx").session_id
        d.disconnect()
    monkeypatch.setattr(analytics_module, "MAX_EPISODES", 3)
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        repo = c.app.state.runtime.analytics.repo
        looked: list[int] = []
        real = repo.window_ends
        monkeypatch.setattr(repo, "window_ends", lambda *a: looked.append(1) or real(*a))
        r = summary(c, s, over)
        assert refusal(r) == LIMIT
        assert set(r.json()) == {"error"}  # nothing of the summary, not even its counts
        assert r.json()["error"]["retryable"] is False
        assert "retry-after" not in r.headers
        assert looked == []  # refused before the ends of the episodes were read
        body = summary(c, s, at).json()
        assert len(body["alert_episodes"]) == 3
        assert body["positive_smoothed_windows"] == 3
        # what the refusal points to instead: the coverage and the windows themselves
        assert get(c, s, f"/{over}").json()["coverage"]["windows"]["valid"] == 5
        assert get(c, s, f"/{over}/inferences").status_code == 200
        assert c.app.state.runtime.analytics.counters.get("episode_limit_refusals") == 1
        assert c.app.state.runtime.sessions.counters.get("persistence_failures") == 0


# ------------------------------------------------------------------------------------------------- turns
def test_summaries_leave_connections_and_workers_to_the_other_operations(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a = Analytics(system)
        engine = system.store._require_reader()
        assert engine.pool.size() > MAX_SUMMARIES  # type: ignore[attr-defined]
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        tasks = [a.ask("summary") for _ in range(MAX_SUMMARIES + 4)]
        await gate.entered()
        await until(lambda: system.svc.in_flight == MAX_SUMMARIES)
        for _ in range(20):
            await asyncio.sleep(0)
        assert system.svc.in_flight == MAX_SUMMARIES
        assert engine.pool.checkedout() == MAX_SUMMARIES  # type: ignore[attr-defined]
        assert len(await a.ask("trend")) > 0  # everything else goes on
        gate.release.set()
        answers = await asyncio.gather(*tasks)
        assert len(set(answers)) == 1
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_cancelled_summary_keeps_its_turn_until_its_worker_has_ended(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        held = [a.ask("summary") for _ in range(MAX_SUMMARIES)]
        await until(lambda: gate.waiting == MAX_SUMMARIES)
        for t in held:
            await cancelled(t)
        following = a.ask("summary")
        for _ in range(20):
            await asyncio.sleep(0)
        assert gate.waiting == MAX_SUMMARIES  # no other worker was started
        assert system.svc.in_flight == 0
        gate.release.set()
        assert len(await following) > 0
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_waiting_summary_can_be_cancelled_and_the_queue_is_bounded(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        held = [a.ask("summary") for _ in range(MAX_SUMMARIES)]
        await until(lambda: gate.waiting == MAX_SUMMARIES)
        queued = [a.ask("summary") for _ in range(MAX_WAITING)]
        await asyncio.sleep(0)
        for _ in range(2):
            with pytest.raises(HistoryUnavailableError) as e:
                await asyncio.wait_for(a.ask("summary"), TIMEOUT)
            assert e.value.reason == "summaries_busy"
        await cancelled(queued.pop())
        late = a.ask("summary")  # the place of the cancelled one
        await asyncio.sleep(0)
        gate.release.set()
        assert all(await asyncio.gather(*held, *queued, late))
        assert a.svc.counters.get("session_summaries") == MAX_SUMMARIES + MAX_WAITING
        assert a.svc.counters.get("summaries_refused_busy") == 2
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_turn_is_given_back_whatever_ends_a_summary(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        consent = Consent()
        a = Analytics(system, consent)
        failures = [OSError("disk"), TooManyEpisodesError(), None, None]
        real = a.svc.repo.positive_sequence

        def sequence(*args: Any) -> Any:
            if (e := failures.pop()) is not None:
                raise e
            return real(*args)

        monkeypatch.setattr(a.svc.repo, "positive_sequence", sequence)
        ended: list[str] = []
        for _ in range(4):
            try:
                await asyncio.wait_for(a.ask("summary"), TIMEOUT)
                ended.append("answered")
            except Exception as e:  # noqa: BLE001 - which one is what is recorded
                ended.append(type(e).__name__)
        assert ended == ["answered", "answered", "EpisodeLimitError", "HistoryUnavailableError"]
        monkeypatch.setattr(a.svc.repo, "positive_sequence", real)
        with monkeypatch.context() as m:
            m.setattr(system.svc, "_closed", True)
            for _ in range(MAX_SUMMARIES + 1):
                with pytest.raises(HistoryUnavailableError):
                    await a.ask("summary")
        async with asyncio.timeout(TIMEOUT):
            assert all(await asyncio.gather(*(a.ask("summary") for _ in range(MAX_SUMMARIES + 1))))

    scenario(tmp_path, body)


def test_the_end_of_a_read_is_told_exactly_once_and_also_if_the_read_was_refused(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        told: list[str] = []

        def fails(_: Any) -> bytes:
            raise OSError("disk")

        for closed, render, fine in (
            (False, lambda _: b"x", True),
            (False, fails, False),
            (True, lambda _: b"x", False),
        ):
            told.clear()
            with monkeypatch.context() as m:
                m.setattr(system.svc, "_closed", closed)
                read = system.svc.read_snapshot(lambda _: None, render, ended=lambda: told.append("ended"))
                if fine:
                    assert await read == b"x"
                else:
                    with pytest.raises(HistoryUnavailableError):
                        await read
            await until(lambda: len(told) > 0)
            await asyncio.sleep(0)
            assert told == ["ended"]

    scenario(tmp_path, body)


def test_a_consent_withdrawn_while_a_summary_waits_for_its_turn_withholds_it_unread(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        consent = Consent()
        a = Analytics(system, consent)
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        held = [a.ask("summary") for _ in range(MAX_SUMMARIES)]
        await until(lambda: gate.waiting == MAX_SUMMARIES)
        waiting = a.ask("summary")
        await asyncio.sleep(0)
        consent.value = "withdrawn"
        gate.release.set()
        for t in (*held, waiting):
            with pytest.raises(ConsentRequiredError):
                await t
        assert gate.completed == MAX_SUMMARIES  # the waiting one read nothing

    scenario(tmp_path, body)


def test_a_shutdown_refuses_the_waiting_summaries_and_waits_for_the_running_ones(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        held = [a.ask("summary") for _ in range(MAX_SUMMARIES)]
        await until(lambda: gate.waiting == MAX_SUMMARIES)
        waiting = [a.ask("summary") for _ in range(3)]
        await asyncio.sleep(0)
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: a.svc.readiness()[2] == "stopping")
        gate.release.set()
        assert await stopping == []
        assert all(await asyncio.gather(*held))
        for t in waiting:
            with pytest.raises(HistoryUnavailableError):
                await asyncio.wait_for(t, TIMEOUT)
        assert gate.completed == MAX_SUMMARIES

    scenario(tmp_path, body)


def test_a_summary_asked_for_during_a_shutdown_is_refused_and_does_not_wait(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, "summary", "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        held = [a.ask("summary") for _ in range(MAX_SUMMARIES)]
        await until(lambda: gate.waiting == MAX_SUMMARIES)
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: a.svc.readiness()[2] == "stopping")
        late = a.ask("summary")
        await asyncio.sleep(0)
        assert late.done()  # though every turn is taken
        with pytest.raises(HistoryUnavailableError):
            await late
        gate.release.set()
        assert await stopping == []
        await asyncio.gather(*held)

    scenario(tmp_path, body)


@pytest.mark.parametrize("pattern", ["", "NN", "P", "PNPWPxPRP", "PN" * 10])
def test_a_summary_is_written_a_few_episodes_at_a_time_and_reads_as_if_it_were_not(tmp_path, monkeypatch, pattern):
    """One call that writes 20,000 episodes would keep every other thread waiting until it has finished, and without a
    pause each of them would wait again whenever it needs the interpreter."""
    with recording(tmp_path) as store:
        sid = play(Recorder(store).boot(), pattern).session_id
    monkeypatch.setattr(analytics_module, "RENDER_BATCH", 3)
    sizes: list[int] = []
    real = analytics_module._EPISODES

    class Noted:
        @staticmethod
        def dump_json(episodes: list[Any]) -> bytes:
            sizes.append(len(episodes))
            return real.dump_json(episodes)

    monkeypatch.setattr(analytics_module, "_EPISODES", Noted)
    pauses: list[float] = []
    monkeypatch.setattr(analytics_module, "sleep", pauses.append)
    with analytics_client(tmp_path) as c:
        r = summary(c, enrol(c), sid)
    whole = SessionAnalytics.model_validate_json(r.content)
    assert r.content == whole.model_dump_json().encode()
    assert len(whole.alert_episodes) == sum(sizes) == pattern.count("P")
    assert max(sizes, default=0) <= 3
    assert len(pauses) == len(sizes)
    assert all(p > 0 for p in pauses)  # a pause of nothing hands the interpreter over only sometimes


# --------------------------------------------------------------------------------- a summary nobody waits for
@pytest.mark.parametrize(
    ("stage", "pattern"), [("positive_sequence", "PNPN"), ("window_ends", "PNPN"), ("positive_sequence", "NNWN")]
)
def test_an_abandoned_summary_stops_at_its_next_step(tmp_path, monkeypatch, stage, pattern):
    """Cancelled while it lists the positive windows, also if there are none, or looks up the ends of the episodes: it
    reads nothing more."""
    with recording(tmp_path) as store:
        sid = play(Recorder(store).boot(), pattern).session_id

    async def body(system: System) -> None:
        a, gate, after = Analytics(system), Gate(), []
        a.sid = sid
        system.gates = [gate]  # type: ignore[attr-defined]
        real = getattr(a.svc.repo, stage)

        def held(*args: Any) -> Any:
            value = real(*args)
            gate.hold()
            return value

        monkeypatch.setattr(a.svc.repo, stage, held)
        monkeypatch.setattr(a.svc.repo, "calibration_outcomes", lambda *_: after.append(1) or {})
        task = a.ask("summary")
        await gate.entered()
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert after == []
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1
        assert system.svc.counters.get("persistence_failures") == 0

    scenario(tmp_path, body)


def test_simultaneous_summaries_of_a_fragmented_session_are_whole_and_alike(tmp_path):
    pattern = "PNPWPxPR" * 40
    with recording(tmp_path) as store:
        sid = play(Recorder(store).boot(), pattern).session_id

    async def body(system: System) -> None:
        a = Analytics(system)
        a.sid = sid
        answers = await asyncio.gather(*(a.ask("summary") for _ in range(12)))
        assert len(set(answers)) == 1
        got = json.loads(answers[0])
        assert len(got["alert_episodes"]) == got["positive_smoothed_windows"] == 160
        ends = [e["interrupted_by"] for e in got["alert_episodes"]]
        assert ends == ["none", "withheld_window", "data_gap", "not_ready"] * 40

    scenario(tmp_path, body)


def test_rules_and_service_share_one_limit():
    assert analytics_module.MAX_EPISODES is rules.MAX_EPISODES
