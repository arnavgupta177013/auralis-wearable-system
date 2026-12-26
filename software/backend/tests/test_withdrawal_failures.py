"""What a client knows after a withdrawal that was not answered with 200, over HTTP. A 503 may come from before the
operation began (too many requests, no authentication, no store): then nothing has changed and the gateway goes on
processing. Or from after it began: then the gateway refuses what the purpose covers, and says in ``/health/ready``
whether a restart would keep that. The answers are alike for a program, so what is in force is read, never inferred."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from _analytics import trends
from _devices import enrol, headers, restrict, wait_for
from _privacy import CONSENTS, UNAVAILABLE, consents, grant, privacy_client, store_of, withdraw
from _sessions import refusal
from auralis_backend.api.security import ApiSecurityMiddleware
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.auth.service import AuthUnavailableError
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence import withdrawals as W
from auralis_backend.persistence.store import StorageError, StorageState
from test_device_cancellation import cancel, principal, start
from test_session_reads import TIMEOUT, Gate

ANALYTICS = ConsentPurpose.ANALYTICS
DEVICE = "dev_" + "0" * 24
SPAN = ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def processed(c: Any, s: Any) -> bool:
    """Whether the gateway computes analytics now."""
    r = trends(c, s, DEVICE, *SPAN)
    assert r.status_code in (200, 403, 503), r.text
    return bool(r.status_code == 200)


def readiness(c: Any) -> dict[str, Any]:
    parts = {x["name"]: x for x in c.get("/health/ready").json()["components"]}
    part: dict[str, Any] = parts["privacy_management"]
    return part


def security(c: Any) -> ApiSecurityMiddleware:
    layer = c.app.middleware_stack
    while not isinstance(layer, ApiSecurityMiddleware):
        layer = layer.app
    return layer


class BrokenDatabase:
    """Every transaction fails before its commit, and with ``file`` the file beside the database too."""

    def __init__(self, c: Any, monkeypatch: Any, *, file: bool = False) -> None:
        self.store, self.monkeypatch, self.file = store_of(c), monkeypatch, file

    def __enter__(self) -> None:
        def fail(*_: Any) -> Any:
            raise StorageError("disk_io", "disk full")

        def full(*_: Any) -> None:
            raise OSError(28, "No space left on device")

        self.context = self.monkeypatch.context()
        m = self.context.__enter__()
        m.setattr(self.store, "_tx", fail)
        if self.file:
            m.setattr(W, "atomic_write_bytes", full)

    def __exit__(self, *failure: Any) -> None:
        self.context.__exit__(*failure)


# ------------------------------------------------------------------------ refused before the withdrawal began
@pytest.mark.parametrize("refused_by", ["overload", "authentication", "storage"])
def test_a_503_from_before_the_operation_changes_nothing(tmp_path, monkeypatch, refused_by):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        given = grant(c, s, "analytics").json()
        with monkeypatch.context() as m:
            if refused_by == "overload":
                m.setattr(security(c), "in_flight", security(c).max_in_flight)
            elif refused_by == "authentication":

                def unavailable(_: Any) -> Any:
                    raise AuthUnavailableError("storage_unavailable")

                m.setattr(c.app.state.runtime.auth, "authenticate", unavailable)
            else:
                m.setattr(store_of(c), "state", StorageState.UNAVAILABLE)
            r = withdraw(c, s, "analytics")
            assert refusal(r) == UNAVAILABLE
            assert int(r.headers["retry-after"]) > 0
            assert store_of(c).consent.permits(ANALYTICS, 1)
        assert consents(c, s)["analytics"] == given
        assert processed(c, s)  # the user pressed "withdraw", and the gateway goes on
        assert readiness(c)["state"] == "ready"


# --------------------------------------------------------------------------------- failed after it had begun
@pytest.mark.parametrize("protected", [True, False])
def test_a_withdrawal_that_could_not_be_stored_is_in_force_and_says_what_a_restart_does(
    tmp_path, monkeypatch, protected
):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert grant(c, s, "analytics").status_code == 201
        with BrokenDatabase(c, monkeypatch, file=not protected):
            r = withdraw(c, s, "analytics")
            assert refusal(r) == UNAVAILABLE
            error = r.json()["error"]
            assert (error["retryable"], r.headers["retry-after"]) == (True, "5")
            assert ("restart" in error["message"]) is True
            assert ("would undo" in error["message"]) is not protected
            assert not processed(c, s)
            assert refusal(c.get(CONSENTS, headers=headers(s))) == UNAVAILABLE  # neither granted nor withdrawn
            part = readiness(c)
            assert part["status"] == "not_ready"
            assert part["state"] == ("withdrawal_pending" if protected else "withdrawal_unprotected")
            assert ("would undo" in part["detail"]) is not protected
        assert consents(c, s)["analytics"]["status"] == "withdrawn"  # stored by the request that asks
        assert readiness(c)["state"] == "ready"


def test_a_client_with_limited_access_is_told_the_same(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert grant(c, s, "analytics").status_code == 201
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset()))
        with BrokenDatabase(c, monkeypatch):
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
        assert withdraw(c, s, "analytics").json()["status"] == "withdrawn"


# ---------------------------------------------------------------------------------------- no answer at all
def test_a_withdrawal_whose_answer_was_lost_is_found_in_the_list_and_can_be_repeated(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert grant(c, s, "analytics").status_code == 201
        withdraw(c, s, "analytics")  # the answer never arrives
        now = consents(c, s)["analytics"]
        assert now["status"] == "withdrawn"
        assert withdraw(c, s, "analytics").json() == now


def test_a_withdrawal_whose_client_is_gone_is_carried_out(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert grant(c, s, "analytics").status_code == 201
        runtime = c.app.state.runtime
        gate = Gate()
        try:
            runtime.telemetry.ingestion._writer.submit(gate.hold)
            assert gate.started.wait(TIMEOUT)
            request = start(c, runtime.privacy.withdraw, principal(), ANALYTICS)
            permits = runtime.telemetry.store.consent.permits
            wait_for(lambda: not permits(ANALYTICS, 1))
            cancel(c, request)
        finally:
            gate.release.set()
        assert consents(c, s)["analytics"]["status"] == "withdrawn"


# ------------------------------------------- what is in force then (the rule for clients: test_consent_reconciliation)
def test_after_a_failed_withdrawal_a_newer_decision_is_not_overwritten_without_asking(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        s, other = enrol(c), enrol(c)
        assert grant(c, s, "analytics").status_code == 201
        with BrokenDatabase(c, monkeypatch):
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
        newer = grant(c, other, "analytics")  # decided in another window, after the withdrawal
        assert newer.status_code == 201
        assert consents(c, s)["analytics"] == newer.json()


@pytest.mark.parametrize("outcome", ["protected", "unprotected", "not_begun"])
def test_the_rule_after_a_restart(tmp_path, monkeypatch, outcome):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        before = grant(c, s, "analytics").json()
        if outcome == "not_begun":
            with monkeypatch.context() as m:
                m.setattr(security(c), "in_flight", security(c).max_in_flight)
                assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
        else:
            broken = BrokenDatabase(c, monkeypatch, file=outcome == "unprotected")
            broken.__enter__()
            assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
    if outcome != "not_begun":  # the database failed until the end of the process
        expected = {"protected": "privacy_withdrawal_pending", "unprotected": "privacy_withdrawal"}[outcome]
        assert expected in c.app.state.runtime.unfinished_at_shutdown
        monkeypatch.undo()
    with privacy_client(tmp_path) as c:
        now = consents(c, enrol(c))["analytics"]
        assert (now["status"] == "withdrawn") if outcome == "protected" else (now == before)


# ------------------------------------------------------------------------------------------ what is published
def test_the_interface_does_not_promise_that_a_503_stopped_anything():
    document = json.loads((CONTRACTS / "openapi" / "implemented-v1.json").read_text("utf-8"))
    operation = document["paths"]["/api/v1/consents/{purpose}/withdrawal"]["post"]
    text = " ".join(operation["description"].split())
    assert "After 503 nothing is processed" not in text
    assert "Only 200 says that the withdrawal is stored" in text
    assert "list_consents" in text
    assert "may not have begun" in " ".join(operation["responses"]["503"]["description"].split())


@pytest.mark.parametrize("name", ["frontend-privacy-consent-integration.md", "application-api-contract.md"])
def test_the_documents_do_not_promise_it_either(name):
    root = Path(__file__).resolve().parents[3] / "documentation" / "system-architecture"
    text = " ".join((root / name).read_text("utf-8").split())
    assert "After a failed withdrawal the gateway already refuses everything" not in text
    assert "A `503` or a missing answer does not say whether the withdrawal began" in text
