"""Consent and access of the analytics operations: without the recorded consent of the user both answer 403
``consent_required``, whatever is stored. The operations that record it are tested in test_privacy_api.py."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import event

from _analytics import ANALYTICS, TRENDS, analytics_client, play, summary, trends
from _auth import Clocks, Console, auth_client, auth_settings, bearer, make_service
from _devices import PROTECTOR, decide, device_client, enrol, headers, restrict
from _sessions import Recorder, get, history_client, recording, refusal
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.common import DataOrigin

CONSENT = (403, "consent_required")
NOT_FOUND = (404, "session_not_found")
UNKNOWN_SESSION, UNKNOWN_DEVICE = "ses_" + "0" * 24, "dev_" + "0" * 24
SPAN = ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")


@pytest.fixture
def one(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin="device_live").boot(), "NPPN")
        d.disconnect()
        return tmp_path, d.session_id, d.device_id


def both(c: Any, s: Any, sid: str, dev: str) -> list[Any]:
    return [summary(c, s, sid), trends(c, s, dev, *SPAN)]


def without_correlation(r: Any) -> Any:
    body = r.json()
    body["error"].pop("correlation_id")
    return r.status_code, body, sorted(set(r.headers) - {"x-request-id"})


# ------------------------------------------------------------------------------------------ without consent
def test_an_application_as_it_is_served_refuses_analytics_and_nothing_else(one):
    tmp_path, sid, dev = one
    with history_client(tmp_path) as c:  # the user has not been asked
        s = enrol(c)
        for r in both(c, s, sid, dev):
            assert refusal(r) == CONSENT
            assert r.json()["error"]["retryable"] is False
            assert "retry-after" not in r.headers
        assert get(c, s, f"/{sid}").status_code == 200
        features = {f["feature"]: f for f in c.get("/api/v1/features", headers=headers(s)).json()}
        for name in ("analytics.session_summary", "analytics.trends"):
            assert features[name]["status"] == "requires_backend"
            assert "consent" in features[name]["detail"]
        part = {x["name"]: x for x in c.get("/health/ready").json()["components"]}["session_analytics"]
        assert (part["status"], part["required"], part["state"]) == ("not_ready", False, "consent_required")
        assert c.get("/health/ready").status_code == 200


@pytest.mark.parametrize("asked", [False, True])
def test_neither_silence_nor_a_withdrawal_is_consent(one, asked):
    tmp_path, sid, dev = one
    with history_client(tmp_path, consents=("local_storage", "export")) as c:
        s = enrol(c)
        if asked:
            decide(c, "analytics", "withdrawn")
        assert [refusal(r) for r in both(c, s, sid, dev)] == [CONSENT] * 2
        assert c.app.state.runtime.analytics.counters.get("consent_refusals") == 2


@pytest.mark.parametrize("origin", ["device_live", "device_synthetic", "simulated"])
def test_records_that_are_not_live_need_consent_too(one, monkeypatch, origin):
    tmp_path, _sid, dev = one
    with history_client(tmp_path) as c:
        s, read = enrol(c), []
        service = c.app.state.runtime.sessions
        real = service.read_snapshot
        monkeypatch.setattr(service, "read_snapshot", lambda *a, **k: read.append(1) or real(*a, **k))
        assert refusal(trends(c, s, dev, *SPAN, origin=origin)) == CONSENT
        assert read == []  # and nothing is read to find that out


def test_a_consent_that_cannot_be_established_refuses_without_detail(one):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        c.app.state.runtime.telemetry.store.consent.unsettle(ConsentPurpose.ANALYTICS)
        for r in both(c, s, sid, dev):
            assert refusal(r) == (503, "service_unavailable")
            assert "consent" not in r.text
        assert c.app.state.runtime.analytics.counters.get("consent_failures") == 2
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=headers(s)).json()}
        assert features["analytics.trends"] == "requires_backend"
        part = {x["name"]: x for x in c.get("/health/ready").json()["components"]}["session_analytics"]
        assert (part["status"], part["state"]) == ("not_ready", "consent_unavailable")


def test_a_refusal_for_consent_says_nothing_about_what_is_stored(one, monkeypatch):
    tmp_path, sid, dev = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        store = c.app.state.runtime.telemetry.store

        def never(*a: Any, **k: Any) -> Any:
            raise AssertionError("the store was read without consent")

        monkeypatch.setattr(store, "reader", never)
        known, unknown = both(c, s, sid, dev), both(c, s, UNKNOWN_SESSION, UNKNOWN_DEVICE)
        assert [without_correlation(r) for r in known] == [without_correlation(r) for r in unknown]
        assert {refusal(r) for r in known} == {CONSENT}


def test_a_withdrawal_takes_effect_at_the_next_request_and_a_grant_restores_access(one):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]
        decide(c, "analytics", "withdrawn")
        assert [refusal(r) for r in both(c, s, sid, dev)] == [CONSENT] * 2
        decide(c, "analytics", "granted")
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]


@pytest.mark.parametrize("operation", [0, 1])
def test_a_withdrawal_while_the_summary_is_computed_withholds_it(one, monkeypatch, operation):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        repo, store = c.app.state.runtime.analytics.repo, c.app.state.runtime.telemetry.store
        for name in ("gaps", "windows_in"):
            real = getattr(repo, name)

            def withdraw(*a: Any, _real: Any = real, **k: Any) -> Any:
                store.consent.withdrawing(ConsentPurpose.ANALYTICS)  # what a withdrawal does first, on the loop
                return _real(*a, **k)

            monkeypatch.setattr(repo, name, withdraw)
        r = summary(c, s, sid) if operation == 0 else trends(c, s, dev, *SPAN)
        assert refusal(r) == CONSENT
        assert set(r.json()) == {"error"}


# --------------------------------------------------------------------------------------- order of the refusals
def test_credential_scope_query_and_consent_are_decided_in_this_order(one):
    tmp_path, sid, dev = one
    with history_client(tmp_path) as c:
        writer = headers(enrol(c, scopes=["write", "export"]))
        reader = headers(enrol(c, scopes=["read"]))
        for path in (ANALYTICS.format(sid), TRENDS):
            good = {"device_id": dev, "from": SPAN[0], "to": SPAN[1]} if path == TRENDS else {}
            assert refusal(c.get(path, params={"x": 1})) == (401, "unauthenticated")
            assert refusal(c.get(path, params={"x": 1}, headers=writer)) == (403, "forbidden")
            assert refusal(c.get(path, params=good | {"x": 1}, headers=reader)) == (422, "request_validation_failed")
            assert refusal(c.get(path, params=good, headers=reader)) == CONSENT
        assert refusal(c.get(ANALYTICS.format("ses_x"), headers=reader)) == (422, "request_validation_failed")


def test_consent_does_not_widen_what_a_principal_may_see(one, monkeypatch):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        unknown = summary(c, s, UNKNOWN_SESSION)
        assert refusal(unknown) == NOT_FOUND
        for access in (
            ResourceAccess(devices=frozenset({UNKNOWN_DEVICE})),
            ResourceAccess(origins=frozenset({DataOrigin.SIMULATED})),
        ):
            with monkeypatch.context() as m:
                restrict(c, m, access)
                assert without_correlation(summary(c, s, sid)) == without_correlation(unknown)
        with monkeypatch.context() as m:
            restrict(c, m, ResourceAccess(frozenset({dev}), frozenset({DataOrigin.DEVICE_LIVE})))
            assert summary(c, s, sid).status_code == 200


def test_a_revoked_credential_ends_access(one):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        admin = enrol(c, scopes=["read", "write", "admin"])
        s = enrol(c)
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]
        r = c.post(f"/api/v1/auth/clients/{s['client_id']}/revocation", headers=bearer(admin))
        assert r.status_code == 200
        assert [refusal(r) for r in both(c, s, sid, dev)] == [(401, "unauthenticated")] * 2


@contextmanager
def clocked_client(tmp_path: Any, clocks: Clocks) -> Iterator[Any]:
    """An application with the limits and lifetimes of the release, on a clock that moves only when told to."""
    console = Console()
    with auth_client(
        auth_settings(tmp_path),
        console=console,
        service=make_service(clocks, console),
        key_protector=PROTECTOR,
    ) as c:
        decide(c, "analytics", "granted")
        yield c


def test_an_expired_credential_ends_access(one):
    tmp_path, sid, dev = one
    clocks = Clocks()
    with clocked_client(tmp_path, clocks) as c:
        s = enrol(c)
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]
        clocks.advance(24 * 3600)
        assert [refusal(r) for r in both(c, s, sid, dev)] == [(401, "unauthenticated")] * 2


def test_values_of_a_request_reach_the_database_as_parameters_only(one):
    """The route accepts no such identifier. Whatever reaches the queries is still a value, never a statement."""
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        svc, store = c.app.state.runtime.analytics, c.app.state.runtime.telemetry.store
        seen: list[str] = []

        def note(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
            seen.append(statement)

        engine = store._require_reader()
        event.listen(engine, "before_cursor_execute", note)
        try:
            assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]
            hostile = "' OR 1=1; DROP TABLE records; --"
            start, end = (datetime.fromisoformat(t) for t in SPAN)
            with store.reader().snapshot() as conn:
                (counts,) = svc.repo.windows_in(conn, hostile, DataOrigin.DEVICE_LIVE, [(start, end)])
        finally:
            event.remove(engine, "before_cursor_execute", note)
        assert sum(counts) == 0
        assert not [q for q in seen for value in (sid, dev, hostile, "2026-12-0") if value in q]
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]


def test_the_read_rate_limit_applies(one):
    tmp_path, sid, dev = one
    with clocked_client(tmp_path, Clocks()) as c:  # nothing is refilled, however slowly the requests run
        s = enrol(c)
        answers = [r for _ in range(30) for r in both(c, s, sid, dev)]
        limited = [r for r in answers if r.status_code == 429]
        assert {r.status_code for r in answers} == {200, 429}
        assert all(refusal(r)[1] == "rate_limited" and int(r.headers["retry-after"]) > 0 for r in limited)


# --------------------------------------------------------------------------------------------- availability
def test_without_the_store_analytics_are_unavailable_and_say_so():
    with device_client(None) as c:
        s = enrol(c)
        for r in both(c, s, UNKNOWN_SESSION, UNKNOWN_DEVICE):
            assert refusal(r) == (503, "service_unavailable")
            assert "retry-after" not in r.headers
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=headers(s)).json()}
        assert features["analytics.trends"] == "requires_backend"
        part = {x["name"]: x for x in c.get("/health/ready").json()["components"]}["session_analytics"]
        assert part["status"] == "disabled"


def test_with_consent_and_an_open_store_analytics_are_reported_available(one):
    tmp_path, _, _ = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=headers(s)).json()}
        assert features["analytics.session_summary"] == features["analytics.trends"] == "available"
        part = {x["name"]: x for x in c.get("/health/ready").json()["components"]}["session_analytics"]
        assert (part["status"], part["state"]) == ("ready", "ready")


def test_nothing_of_the_summary_is_logged_or_stored(one, capfd):
    tmp_path, sid, dev = one
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        store = c.app.state.runtime.telemetry.store

        def rows() -> Any:
            with store.reader().snapshot() as conn:
                tables = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'table'").scalars().all()
                return {t: conn.exec_driver_sql(f'SELECT count(*) FROM "{t}"').scalar() for t in tables}  # noqa: S608

        before = rows()
        assert [r.status_code for r in both(c, s, sid, dev)] == [200, 200]
        assert rows() == before
        assert c.app.state.runtime.analytics.counters.snapshot() == {
            "session_summaries": 1,
            "trend_queries": 1,
            "consent_refusals": 0,
            "consent_failures": 0,
            "episode_limit_refusals": 0,
            "summaries_refused_busy": 0,
        }
    out, err = capfd.readouterr()
    for secret in (sid, dev, "smoothed", "positive", s["access_token"]):
        assert secret not in out + err
