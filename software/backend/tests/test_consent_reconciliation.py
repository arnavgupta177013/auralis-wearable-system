"""What a client may conclude after a decision that was not confirmed, over HTTP. The rule is read from the table of the
frontend guide, so what is tested is what is published. Two things are asked of it in every case: the screen shows what
``list_consents`` says, and nothing that the user did not decide just now changes a consent."""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

import _wire
from _devices import enrol, headers, wait_for
from _privacy import CONSENTS, UNAVAILABLE, consents, grant, privacy_client, service, statuses, store_of, withdraw
from _sessions import refusal
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence import withdrawals as W
from auralis_backend.persistence.store import StorageError
from auralis_backend.privacy import service as privacy_module
from test_session_reads import TIMEOUT, Gate
from test_withdrawal_failures import BrokenDatabase, processed, security

ANALYTICS = ConsentPurpose.ANALYTICS
DOCUMENTS = _wire.REPO / "documentation" / "system-architecture"
GUIDE = (DOCUMENTS / "frontend-privacy-consent-integration.md").read_text("utf-8")
CONTRACT = (DOCUMENTS / "application-api-contract.md").read_text("utf-8")
SERVED = json.loads((_wire.REPO / "software/backend/contracts/openapi/implemented-v1.json").read_text("utf-8"))["paths"]
STATES = ("granted", "withdrawn", "not_asked")
#: (what was sent, what ``list_consents`` says) -> (what is shown, what follows)
RULE = {
    (sent, said): (shown, then)
    for sent, said, shown, then in re.findall(
        r"^\| (withdrawal|grant) \| `?([\w ]+?)`? \| `?(\w+)`?[^|]*\| \*\*([\w ]+)\*\*[^|]*\|$", GUIDE, re.MULTILINE
    )
}


def after(sent: str, listed: Any) -> tuple[str, str]:
    """The published rule for the answer ``listed`` of ``list_consents``."""
    if listed.status_code != 200:
        return RULE[sent, "no answer"]
    return RULE[sent, {x["purpose"]: x["status"] for x in listed.json()}["analytics"]]


def reading(c: Any, s: Any) -> Any:
    return c.get(CONSENTS, headers=headers(s))


@contextmanager
def refused_at_the_door(c: Any, monkeypatch: Any) -> Any:
    with monkeypatch.context() as m:
        m.setattr(security(c), "in_flight", security(c).max_in_flight)
        yield


@contextmanager
def commit_with_lost_result(c: Any, monkeypatch: Any, *, readable: bool = False) -> Any:
    """Transactions commit and report a failure; without ``readable`` the row cannot be read back either."""
    store = store_of(c)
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
        if not readable:
            m.setattr(store, "stored_consent", unreadable)
        yield


# ----------------------------------------------------------------------------------------------------- the rule
def test_the_rule_covers_every_answer_and_sends_nothing_by_itself():
    assert set(RULE) == {(sent, said) for sent in ("withdrawal", "grant") for said in (*STATES, "no answer")}
    for (sent, said), (shown, then) in RULE.items():
        assert shown == ("unknown" if said == "no answer" else said)  # what is stored, never what was wished
        assert then in {"finished", "the user decides", "read again"}
        assert (then == "read again") == (said == "no answer")
        assert (then == "finished") == (said != "no answer" and (said == "granted") == (sent == "grant"))


def test_the_guide_does_not_identify_a_decision_by_its_time():
    procedure = GUIDE[GUIDE.index("## 7. Errors") : GUIDE.index("## 8. ")]
    client = GUIDE[GUIDE.index("## 10. Example client") : GUIDE.index("## 11. ")]
    assert "does not identify a decision" in " ".join(procedure.split())
    assert "same `changed_at`" not in procedure
    assert ".changed_at" not in client
    assert "send_again" not in client
    assert "Send it again" not in procedure


# -------------------------------------------------------------------------------- a decision of another client
@pytest.mark.parametrize("clock", ["stands still", "goes on", "was set back"])
def test_the_time_of_a_grant_says_nothing_about_which_grant_it_is(tmp_path, monkeypatch, clock):
    """The withdrawal never began; meanwhile the user withdrew and agreed again in another window."""
    with privacy_client(tmp_path) as c:
        s, other = enrol(c), enrol(c)
        hour = iter({"stands still": (9, 9, 9), "goes on": (9, 10, 11), "was set back": (9, 8, 7)}[clock])
        store = store_of(c)
        monkeypatch.setattr(store, "_clock", lambda: datetime(2026, 12, 26, next(hour), tzinfo=UTC))
        before = grant(c, s, "analytics").json()
        with refused_at_the_door(c, monkeypatch):
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
        withdraw(c, other, "analytics")
        newer = grant(c, other, "analytics").json()
        assert (newer == before) is (clock == "stands still")  # two decisions, one record
        assert store.consent.grant(ANALYTICS) == 3
        assert after("withdrawal", reading(c, s)) == ("granted", "the user decides")
        assert consents(c, s)["analytics"] == newer


def test_another_client_decides_between_the_reading_and_the_next_decision(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s, other = enrol(c), enrol(c)
        grant(c, s, "analytics")
        with refused_at_the_door(c, monkeypatch):
            withdraw(c, s, "analytics")
        assert after("withdrawal", reading(c, s)) == ("granted", "the user decides")
        withdraw(c, other, "analytics")
        assert grant(c, other, "analytics").status_code == 201
        assert statuses(c, s)["analytics"] == "granted"  # nobody pressed anything: the newer decision stands
        assert withdraw(c, s, "analytics").json()["status"] == "withdrawn"  # and now the user did
        assert after("withdrawal", reading(c, s)) == ("withdrawn", "finished")


def test_the_gateway_does_not_put_an_old_withdrawal_after_a_newer_grant(tmp_path, monkeypatch):
    """The backend repeats a withdrawal that failed. It is stored before the next grant, and never after it."""
    monkeypatch.setattr(privacy_module, "MAINTENANCE_INTERVAL_S", 0.05)
    with privacy_client(tmp_path) as c:
        s, other = enrol(c), enrol(c)
        grant(c, s, "analytics")
        with BrokenDatabase(c, monkeypatch):
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
            assert after("withdrawal", reading(c, s)) == ("unknown", "read again")
        assert grant(c, other, "analytics").status_code == 201
        revision = store_of(c).consent.grant(ANALYTICS)
        runs = threading.Event()
        real = service(c)._settle

        async def settled(*args: Any) -> None:
            await real(*args)
            runs.set()

        monkeypatch.setattr(service(c), "_settle", settled)
        assert runs.wait(TIMEOUT)  # the maintenance came by
        assert after("withdrawal", reading(c, s)) == ("granted", "the user decides")
        assert store_of(c).consent.grant(ANALYTICS) == revision


def test_the_list_waits_for_a_decision_that_is_being_carried_out(tmp_path):
    """So a decision that reached its turn is never missing from a list that was asked for afterwards."""
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        grant(c, s, "analytics")
        runtime, gate, answers = c.app.state.runtime, Gate(), []
        try:
            runtime.telemetry.ingestion._writer.submit(gate.hold)
            assert gate.started.wait(TIMEOUT)
            sending = threading.Thread(target=lambda: withdraw(c, s, "analytics"))
            sending.start()
            wait_for(lambda: not store_of(c).consent.permits(ANALYTICS, 1))
            asking = threading.Thread(target=lambda: answers.append(reading(c, s)))
            asking.start()
            asking.join(0.2)
            assert answers == []
        finally:
            gate.release.set()
        asking.join(TIMEOUT)
        sending.join(TIMEOUT)
        assert after("withdrawal", answers[0]) == ("withdrawn", "finished")


# ------------------------------------------------------------------------------------------------- no answer
@pytest.mark.parametrize("arrived", [True, False])
@pytest.mark.parametrize(("sent", "done"), [("withdrawal", "withdrawn"), ("grant", "granted")])
def test_after_a_missing_answer_the_list_says_what_is_stored(tmp_path, sent, done, arrived):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        if sent == "withdrawal":
            grant(c, s, "analytics")
        earlier = statuses(c, s)["analytics"]
        if arrived:  # and the answer got lost
            (withdraw if sent == "withdrawal" else grant)(c, s, "analytics")
        assert after(sent, reading(c, s)) == ((done, "finished") if arrived else (earlier, "the user decides"))


# ------------------------------------------------------------------------------- a grant answered with a 503
def test_a_grant_whose_outcome_is_unknown_may_be_in_force(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        with commit_with_lost_result(c, monkeypatch):
            r = grant(c, s, "analytics")
            assert refusal(r) == UNAVAILABLE
            assert "not known whether" in r.json()["error"]["message"]
            assert not processed(c, s)  # not while it is not known
            assert after("grant", reading(c, s)) == ("unknown", "read again")
        assert after("grant", reading(c, s)) == ("granted", "finished")
        assert processed(c, s)


def test_a_grant_that_was_committed_and_can_be_read_back_is_confirmed(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        with commit_with_lost_result(c, monkeypatch, readable=True):
            assert grant(c, s, "analytics").status_code == 201
        assert after("grant", reading(c, s)) == ("granted", "finished")


@pytest.mark.parametrize("earlier", ["not_asked", "withdrawn"])
def test_a_grant_that_is_known_to_have_failed_changed_nothing_and_says_so(tmp_path, monkeypatch, earlier):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        if earlier == "withdrawn":
            withdraw(c, s, "analytics")
        with BrokenDatabase(c, monkeypatch):
            r = grant(c, s, "analytics")
            assert refusal(r) == UNAVAILABLE
            assert "was not stored" in r.json()["error"]["message"]
            assert after("grant", reading(c, s)) == (earlier, "the user decides")
        assert after("grant", reading(c, s)) == (earlier, "the user decides")
        assert not processed(c, s)


def test_a_grant_refused_at_the_door_changed_nothing(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        with refused_at_the_door(c, monkeypatch):
            assert refusal(grant(c, s, "analytics")) == UNAVAILABLE
            assert after("grant", reading(c, s)) == ("unknown", "read again")
        assert after("grant", reading(c, s)) == ("not_asked", "the user decides")


# ------------------------------------------------------------------------------------------------- a restart
@pytest.mark.parametrize(
    ("ended", "expected"),
    [
        ("protected", ("withdrawn", "finished")),
        ("unprotected", ("granted", "the user decides")),
        ("not begun", ("granted", "the user decides")),
        ("file damaged", ("not_asked", "finished")),
    ],
)
def test_after_a_restart(tmp_path, monkeypatch, ended, expected):
    broken = None
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        grant(c, s, "analytics")
        if ended == "not begun":
            with refused_at_the_door(c, monkeypatch):
                withdraw(c, s, "analytics")
        else:
            broken = BrokenDatabase(c, monkeypatch, file=ended == "unprotected")
            broken.__enter__()  # until the process has ended
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
    if broken is not None:
        broken.__exit__(None, None, None)
    if ended == "file damaged":
        (file,) = tmp_path.rglob(W.FILE_NAME)
        file.write_bytes(file.read_bytes()[:-5])
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert after("withdrawal", reading(c, s)) == expected
        assert processed(c, s) is (expected[0] == "granted")


def test_a_grant_whose_outcome_was_unknown_is_found_after_a_restart(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        with commit_with_lost_result(c, monkeypatch):
            assert refusal(grant(c, s, "analytics")) == UNAVAILABLE
    with privacy_client(tmp_path) as c:
        assert after("grant", reading(c, enrol(c))) == ("granted", "finished")


# -------------------------------------------------------------------------------------- nothing can be read
def test_while_the_consents_cannot_be_read_nothing_is_concluded(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        grant(c, s, "analytics")
        with BrokenDatabase(c, monkeypatch):
            withdraw(c, s, "analytics")
            for _ in range(3):
                r = reading(c, s)
                assert refusal(r) == UNAVAILABLE
                assert int(r.headers["retry-after"]) > 0
                assert after("withdrawal", r) == ("unknown", "read again")
        assert after("withdrawal", reading(c, s)) == ("withdrawn", "finished")


# ----------------------------------------------------------------------------------------- what is published
def text(path: str) -> str:
    operation = SERVED[path]["post"]
    return " ".join((operation["description"] + " " + operation["responses"]["503"]["description"]).split())


def test_the_descriptions_leave_the_next_decision_to_the_user():
    withdrawal = text("/api/v1/consents/{purpose}/withdrawal")
    assert "repeat it if the same grant" not in withdrawal
    assert "ask the user before sending another one" in withdrawal
    given = text("/api/v1/consents")
    assert "Only 201 says that the consent is stored" in given
    assert "may be in force" in given
    assert "list_consents" in given


@pytest.mark.parametrize("document", [GUIDE, CONTRACT], ids=["guide", "contract"])
def test_the_documents_do_not_say_that_a_failed_grant_permits_nothing(document):
    words = " ".join(document.split())
    assert "nothing is permitted that was not before" not in words
    assert "A `503` or a missing answer to a grant does not say whether the consent is in force" in words
