"""WebSocket admission with single-use tickets and subscription authorisation (auth/websocket.py; ADR-B11 conditions 12,
13; realtime-event-contract.md). The real-time stream is not served by this release: a test-only route at the
real-time path uses the admission exactly as the stream will."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from fastapi import WebSocket
from fastapi.responses import Response
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from _auth import FOREIGN_ORIGIN, ORIGIN, OTHER_ORIGIN, Clocks, Console, auth_client, bearer, enrol, make_service
from auralis_backend.auth import websocket as W
from auralis_backend.auth.credentials import Scope
from auralis_backend.auth.policy import AuthorizationRefusedError, Principal, ResourceAccess
from auralis_backend.domain.common import DataOrigin


@contextmanager
def ws_client() -> Iterator[TestClient]:
    with auth_client() as c:

        async def realtime(websocket: WebSocket) -> None:
            service = websocket.app.state.runtime.auth
            admission = W.admit(service, websocket.headers.get("origin"), websocket.query_params.get("ticket"))
            if not admission.admitted:
                await websocket.send_denial_response(Response(status_code=admission.http_status))
                return
            await websocket.accept()
            assert admission.principal is not None
            await websocket.send_json({"client_id": admission.principal.client_id})
            await websocket.close(1000)

        c.app.add_api_websocket_route("/api/v1/ws", realtime)
        yield c


def ticket(c: TestClient, session: dict) -> str:
    r = c.post("/api/v1/realtime/tickets", headers=bearer(session))
    assert r.status_code == 201
    value: str = r.json()["ticket"]
    return value


def connect(c: TestClient, ticket_value: str | None, origin: str | None = ORIGIN):
    url = "/api/v1/ws" if ticket_value is None else f"/api/v1/ws?ticket={ticket_value}"
    headers = {} if origin is None else {"Origin": origin}
    return c.websocket_connect(url, headers=headers)


def denied(c: TestClient, ticket_value: str | None, origin: str | None = ORIGIN) -> int:
    with pytest.raises(WebSocketDenialResponse) as e, connect(c, ticket_value, origin):
        pass
    return e.value.status_code


def test_a_ticket_opens_one_socket_once():
    with ws_client() as c:
        s = enrol(c)
        t = ticket(c, s)
        with connect(c, t) as ws:
            assert ws.receive_json() == {"client_id": s["client_id"]}
        assert denied(c, t) == 401  # already used


def test_upgrades_without_a_valid_ticket_are_refused_before_the_socket_opens():
    with ws_client() as c:
        s = enrol(c)
        assert denied(c, None) == 401
        assert denied(c, "aur_wt_" + "A" * 43) == 401
        assert denied(c, "garbage") == 401
        assert denied(c, s["access_token"]) == 401  # the bearer credential is never accepted in the URL


def test_the_origin_is_checked_and_the_ticket_is_spent_by_a_refused_attempt():
    with ws_client() as c:
        s = enrol(c)
        t = ticket(c, s)
        assert denied(c, t, FOREIGN_ORIGIN) == 403
        assert denied(c, t) == 401  # spent
        t = ticket(c, s)
        assert denied(c, t, None) == 403
        t = ticket(c, s)
        assert denied(c, t, OTHER_ORIGIN) == 403  # allowed origin, but not the one the ticket is bound to
        assert denied(c, t) == 401


def test_a_revoked_client_cannot_use_its_tickets():
    with ws_client() as c:
        s = enrol(c)
        t = ticket(c, s)
        assert (
            c.post("/api/v1/auth/session/logout", headers={"Origin": ORIGIN, "X-Auralis-Request": "1"}).status_code
            == 204
        )
        assert denied(c, t) == 401


def test_admission_answers_unavailable_when_authentication_is_down():
    service = make_service()
    admission = W.admit(service, ORIGIN, "aur_wt_" + "A" * 43)
    assert (admission.http_status, admission.close_code) == (503, W.CLOSE_TRY_AGAIN)
    assert not admission.admitted


def test_a_ticket_without_read_is_refused():

    async def main() -> None:
        console = Console()
        service = make_service(console=console)
        await service.start_volatile()
        service.request_enrolment_code("Browser", frozenset({Scope.WRITE}), ORIGIN)
        issued = await service.enrol(console.last_code(), ORIGIN)
        t = service.issue_ticket(service.authenticate(issued.access_token))
        admission = W.admit(service, ORIGIN, t.ticket)
        assert (admission.http_status, admission.close_code, admission.reason) == (403, 4003, "insufficient_scope")

    asyncio.run(main())


def test_concurrent_upgrades_with_one_ticket_admit_exactly_one():

    async def main() -> None:
        console = Console()
        service = make_service(console=console)
        await service.start_volatile()
        service.request_enrolment_code("Browser", None, ORIGIN)
        issued = await service.enrol(console.last_code(), ORIGIN)
        principal = service.authenticate(issued.access_token)
        for _ in range(20):
            t = service.issue_ticket(principal)
            results: list[W.Admission] = []
            barrier = threading.Barrier(8)

            def attempt(value: str, barrier: threading.Barrier, results: list[W.Admission]) -> None:
                barrier.wait()
                results.append(W.admit(service, ORIGIN, value))

            threads = [threading.Thread(target=attempt, args=(t.ticket, barrier, results)) for _ in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            assert sum(r.admitted for r in results) == 1
            assert {r.http_status for r in results if not r.admitted} == {401}

    asyncio.run(main())


# ---------------------------------------------------------------------------------- after admission
def principal(*scopes: Scope, access: ResourceAccess | None = None) -> Principal:
    return Principal(
        "cli_" + "a" * 24, frozenset(scopes or {Scope.READ}), ORIGIN, access or ResourceAccess(), datetime.now(UTC)
    )


def test_connections_per_identity_are_bounded():
    reg = W.ConnectionRegistry(per_identity=2)
    p = principal()
    reg.register(p, 1)
    reg.register(p, 2)
    with pytest.raises(W.ConnectionLimitReachedError):
        reg.register(p, 3)
    reg.release(p, 1)
    reg.register(p, 3)
    assert reg.count(p.client_id) == 2
    reg.release(p, 2)
    reg.release(p, 3)
    reg.release(p, 99)
    assert reg.count(p.client_id) == 0
    assert W.ConnectionRegistry().per_identity == 4


def test_subscriptions_need_read_and_access_to_every_device():
    service = make_service()
    narrow = ResourceAccess(devices=frozenset({"dev_one"}), origins=frozenset({DataOrigin.SIMULATED}))
    auth = W.SubscriptionAuthorizer(service, principal(access=narrow))
    auth.subscribe(["live", "events"], ["dev_one"])
    for topics, devices, reason in (
        (["live"], ["dev_one", "dev_two"], "device_not_accessible"),
        (["telemetry_raw"], ["dev_one"], "unknown_topic"),
        ([], ["dev_one"], "subscription_invalid"),
        (["live"], [], "subscription_invalid"),
        (["live"], [f"dev_{i}" for i in range(9)], "subscription_invalid"),
    ):
        with pytest.raises(AuthorizationRefusedError, match=reason):
            auth.subscribe(topics, devices)
    assert auth.topics == {"live", "events"}  # a refused subscription changes nothing
    writer = W.SubscriptionAuthorizer(service, principal(Scope.WRITE))
    with pytest.raises(AuthorizationRefusedError, match="insufficient_scope"):
        writer.subscribe(["live"], ["dev_one"])


def test_each_message_is_checked_against_the_topic_device_and_origin():
    service = make_service()
    narrow = ResourceAccess(origins=frozenset({DataOrigin.SIMULATED, DataOrigin.DEVICE_SYNTHETIC}))
    auth = W.SubscriptionAuthorizer(service, principal(access=narrow))
    assert auth.may_send("heartbeat")  # connection-level messages carry no device data
    assert not auth.may_send("inference_window", "dev_one", DataOrigin.SIMULATED)  # not subscribed yet
    auth.subscribe(["live", "connection"], ["dev_one"])
    assert auth.may_send("inference_window", "dev_one", DataOrigin.SIMULATED)
    assert auth.may_send("snapshot", "dev_one", DataOrigin.DEVICE_SYNTHETIC)
    assert not auth.may_send("inference_window", "dev_one", DataOrigin.DEVICE_LIVE)  # origin not accessible
    assert not auth.may_send("inference_window", "dev_two", DataOrigin.SIMULATED)  # device not subscribed
    assert not auth.may_send("inference_window", None, DataOrigin.SIMULATED)
    assert not auth.may_send("inference_window", "dev_one", None)
    assert auth.may_send("connection_state_changed", "dev_one")  # no origin guard on the connection topic
    assert not auth.may_send("data_gap", "dev_one", DataOrigin.SIMULATED)  # topic not subscribed


def test_a_revoked_client_is_noticed_on_an_open_connection():

    async def main() -> None:
        console, clocks = Console(), Clocks()
        service = make_service(clocks, console)
        await service.start_volatile()
        service.request_enrolment_code("Browser", None, ORIGIN)
        issued = await service.enrol(console.last_code(), ORIGIN)
        t = service.issue_ticket(service.authenticate(issued.access_token))
        admission = W.admit(service, ORIGIN, t.ticket)
        assert admission.principal is not None
        auth = W.SubscriptionAuthorizer(service, admission.principal)
        assert auth.still_authorized()
        await service.end_session(issued.refresh_token, ORIGIN)
        assert not auth.still_authorized()

    asyncio.run(main())


def test_an_upgrade_from_a_foreign_origin_without_a_ticket_is_forbidden():
    with ws_client() as c:
        assert denied(c, None, FOREIGN_ORIGIN) == 403


def test_a_refused_admission_is_logged_without_the_ticket(caplog):
    with ws_client() as c:
        s = enrol(c)
        t = ticket(c, s)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="auralis_backend"):
            assert denied(c, t, FOREIGN_ORIGIN) == 403
        [record] = [r for r in caplog.records if r.getMessage() == "auth.ticket_refused"]
        assert record.fields == {"reason": "origin_not_allowed", "status": 403}  # type: ignore[attr-defined]
        assert t not in caplog.text
