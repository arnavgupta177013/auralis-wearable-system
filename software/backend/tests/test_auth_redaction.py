"""No credential reaches a log, an error, a health response or a URL (ADR-B11 condition 14). Canary tests drive every
credential-bearing operation with logging at DEBUG and look for each credential the run produced in everything the
gateway wrote."""

from __future__ import annotations

import io
import logging

from _auth import BROWSER, auth_client, auth_settings, bearer, enrol, refresh, refresh_cookie
from auralis_backend.auth.credentials import CredentialKind, generate
from auralis_backend.observability import (
    REDACTED,
    OperationalEvent,
    configure_logging,
    get_logger,
    log_event,
    redact_fields,
)


def test_credentials_are_redacted_whatever_the_field_name():
    secret = generate(CredentialKind.REFRESH)
    out = redact_fields(
        {
            "detail": f"value {secret} leaked",
            "nested": {"why": secret},
            "items": [secret, "harmless"],
            "ticket": "anything",
            "enrolment_code": "anything",
            "bearer": "anything",
            "label": "Alice's laptop",
            "client": "cli_" + "0" * 24,
            "reason": "unknown",
        }
    )
    assert out["detail"] == f"value {REDACTED} leaked"
    assert out["nested"] == {"why": REDACTED}
    assert out["items"] == [REDACTED, "harmless"]
    assert out["ticket"] == out["enrolment_code"] == out["bearer"] == out["label"] == REDACTED
    assert out["client"] == "cli_" + "0" * 24
    assert out["reason"] == "unknown"


def test_a_credential_logged_by_mistake_is_never_written():
    stream = io.StringIO()
    configure_logging("DEBUG", "json", stream)
    secret = generate(CredentialKind.ACCESS)
    log_event(get_logger("auralis_backend.test"), OperationalEvent.AUTH_DENIED, reason=secret, path=f"/x?t={secret}")
    assert secret not in stream.getvalue()
    assert REDACTED in stream.getvalue()


def test_no_credential_appears_in_logs_errors_or_health_during_a_full_session(capfd):
    with auth_client(auth_settings(log_level="DEBUG", log_format="json")) as c:
        responses = []
        session = enrol(c, scopes=["read", "admin"])
        code = c.app.state.console.last_code()
        cookies = [refresh_cookie(c)]
        r = refresh(c)
        responses.append(r)
        cookies.append(refresh_cookie(c))
        tickets = [c.post("/api/v1/realtime/tickets", headers=bearer(r.json())).json()["ticket"]]
        responses.append(c.get("/api/v1/identity", headers=bearer(r.json())))
        responses.append(c.get("/api/v1/auth/clients", headers=bearer(r.json())))
        responses.append(c.get("/api/v1/identity", params={"ticket": tickets[0], "token": session["access_token"]}))
        responses.append(c.get("/health/ready"))
        responses.append(c.get("/health/live"))
        c.cookies.clear()
        stale = c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Cookie": f"auralis_refresh={cookies[0]}"})
        responses.append(stale)  # reuse: revokes, logged as a warning
        responses.append(c.post("/api/v1/auth/enrolment", json={"code": code}, headers=BROWSER))  # spent code
    captured = capfd.readouterr()
    written = captured.out + captured.err
    secrets = [code, session["access_token"], r.json()["access_token"], *tickets, *[x for x in cookies if x]]
    assert len(secrets) == 6
    for secret in secrets:
        assert secret not in written, "a credential reached the log"
    for resp in responses:
        body = resp.text
        for secret in secrets:
            if resp is responses[0] and secret == r.json()["access_token"]:
                continue  # the refresh response hands out the new access credential: its purpose
            assert secret not in body
    assert '"event": "auth.refresh_reuse_detected"' in written
    assert '"event": "auth.client_enrolled"' in written
    assert "aur_rt_" not in written
    assert "aur_ec_" not in written
    assert "aur_wt_" not in written


def test_the_enrolment_code_goes_to_the_console_and_never_to_the_log(capfd):
    with auth_client(auth_settings(log_level="DEBUG", log_format="json")) as c:
        enrol(c, label="Private Label Name")
        code = c.app.state.console.last_code()
    written = "".join(capfd.readouterr())
    assert code not in written
    assert "Private Label Name" not in written  # labels are user text: not logged


def test_exception_traces_never_carry_credential_values(capfd, monkeypatch):
    with auth_client(auth_settings(log_format="json")) as c:
        session = enrol(c)
        service = c.app.state.runtime.auth

        def explode(token):
            raise RuntimeError(f"boom with {token}")

        monkeypatch.setattr(service, "authenticate", explode)
        r = c.get("/api/v1/identity", headers=bearer(session))
        assert r.status_code == 500
        assert session["access_token"] not in r.text
    written = "".join(capfd.readouterr())
    assert session["access_token"] not in written
    assert '"exception_type": "RuntimeError"' in written


def test_logging_levels_do_not_change_what_is_redacted():
    for level in (logging.DEBUG, logging.INFO):
        stream = io.StringIO()
        configure_logging(logging.getLevelName(level), "text", stream)
        secret = generate(CredentialKind.TICKET)
        log_event(get_logger("auralis_backend.test"), OperationalEvent.AUTH_TICKET_ISSUED, level, value=secret)
        assert secret not in stream.getvalue()
