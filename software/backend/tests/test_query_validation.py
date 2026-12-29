"""Query parameters of every served operation (api/security.py ``known_parameters``, ``verify_routes``).

An operation refuses a query parameter it does not declare and one given twice, with the validation error every other
invalid input gets, before anything happens. The matrix is ``_operations.QUERY``, written out as the contract
publishes it; every served operation is covered, so one that is added without an entry fails here.
"""

from __future__ import annotations

import ast
import json
import logging
import re
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

import pytest
from fastapi import APIRouter, Depends, FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel

from _auth import BASE_URL, BROWSER, FOREIGN_ORIGIN, Clocks, auth_client, auth_settings, bearer, enrol, make_service
from _devices import device_client
from _operations import BROWSER_OPERATIONS, PREFIX, QUERY, SERVED, Call, world
from auralis_backend.api import security as SEC
from auralis_backend.api.errors import install_exception_handlers
from auralis_backend.app import create_app
from auralis_backend.auth.policy import RateClass
from auralis_backend.auth.ratelimit import Limit, RateLimiter

CANARY = "canary7f3a"
ISSUES = {"unknown": "extra_forbidden", "repeated": "repeated_parameter"}
CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "openapi" / "implemented-v1.json"
#: Changes something when it succeeds; the others only read (and count that they did).
SUCCESS = {
    "request_enrolment_code": 202,
    "enrol_client": 201,
    "end_session": 204,
    "create_realtime_ticket": 201,
    "start_scan": 202,
    "register_device": 201,
    "request_connection": 202,
    "create_session_annotation": 201,
    "grant_consent": 201,
}


def invalid_queries(operation: str) -> list[tuple[str, set[str]]]:
    """(query, the issues it must be refused with)."""
    unknown, repeated = {ISSUES["unknown"]}, {ISSUES["repeated"]}
    out = [
        (f"{CANARY}=1", unknown),
        (f"{CANARY}=1&other=2", unknown),
        (f"{CANARY}=", unknown),
        (CANARY, unknown),
        ("=value", unknown),
        (f"%63{CANARY[1:]}=%00%ff", unknown),
        (f"{CANARY}=1&{CANARY}=1", unknown | repeated),
        # names of other inputs of the operations are not query parameters
        ("session_id=1&client_id=1&candidate_id=1&auralis_refresh=1&Idempotency-Key=1&access_token=1", unknown),
    ]
    declared = QUERY.get(operation, {})
    for name, value in declared.items():
        v = quote(value, safe="")
        out += [
            (f"{name}={v}&{name}={v}", repeated),  # identical values
            (f"{name}={v}&{name}=other", repeated),
            (f"{name}={v}&%{ord(name[0]):02x}{name[1:]}={v}", repeated),  # the same name, encoded
            (f"{name}={v}&{CANARY}=1", unknown),
            (f"{name}={v}&{name}={v}&{CANARY}=1", unknown | repeated),
            (f"{name.upper()}={v}", unknown),
            (f"{name}%20={v}", unknown),
        ]
    if "limit" not in declared:
        out += [("limit=5", unknown), ("cursor=" + "A" * 24, unknown)]
    if "device_id" not in declared:
        out.append(("device_id=" + "dev_" + "0" * 24, unknown))
    return out


def refused(r: Any, issues: set[str] | None = None) -> None:
    assert r.status_code == 422, f"not refused: {r.status_code}"
    body = r.json()
    assert body["error"]["code"] == "request_validation_failed"
    assert set(body) == {"error"}
    assert body["error"]["retryable"] is False
    if issues is not None:
        assert {d["issue"] for d in body["error"]["details"]} == issues
        assert all(d["location"] == ["query"] for d in body["error"]["details"])
    assert CANARY not in r.text


# -------------------------------------------------------------------------------------------- every operation
@pytest.mark.parametrize("operation", SERVED)
def test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds(tmp_path, caplog, capfd, operation):
    """The same request, with nothing but its query changed: refused, and everything stored, held in memory, counted or
    sent to the device is as before; afterwards the request itself (its one-time code, refresh credential,
    candidate, idempotency key) is still good."""
    with world(tmp_path) as w:
        call = w.call(operation)
        before = w.state()
        with caplog.at_level(logging.DEBUG):
            for query, issues in invalid_queries(operation):
                r = w.send(call, query)
                refused(r, issues)
                assert "set-cookie" not in r.headers
        assert w.state() == before
        r = w.send(call)
        assert r.status_code == SUCCESS.get(operation, 200), r.text
        captured = capfd.readouterr()
        # Everything the application logged, wherever it went; the test client logs its own requests.
        records = [r.getMessage() + repr(vars(r)) for r in caplog.records if r.name.startswith("auralis_backend")]
        logged = "".join(records) + captured.out + captured.err
        assert "http.request" in logged
        assert CANARY not in logged  # neither names nor values


@pytest.mark.parametrize("operation", SERVED)
def test_a_valid_query_is_served(tmp_path, operation):
    with world(tmp_path) as w:
        call = w.call(operation)
        expected = SUCCESS.get(operation, 200)
        if call.method == "GET":
            for query in ("", "&", "&&"):  # no parameter at all
                assert w.send(call, query).status_code == expected
            for name, value in QUERY.get(operation, {}).items():
                if name == "cursor":
                    continue
                encoded = quote(value, safe="")
                for query in (f"{name}={encoded}", f"%{ord(name[0]):02x}{name[1:]}={encoded}", f"&{name}={encoded}&"):
                    assert w.send(call, query).status_code == expected, query
        else:
            assert w.send(call, "").status_code == expected


@pytest.mark.parametrize("operation", [o for o in QUERY if "cursor" in QUERY[o]])
def test_cursors_and_limits_combine_as_published(tmp_path, operation):
    """The default page size, a cursor with and without its limit, and the errors of values that are declared but
    not valid: they name the parameter, as before."""
    with world(tmp_path) as w:
        call = w.call(operation)
        body = w.send(call).json()
        assert body["page"]["limit"] == (50 if operation in ("list_devices", "list_sessions") else 200)
        assert w.send(call, "limit=1").json()["page"]["limit"] == 1
        r = w.send(call, f"cursor={'A' * 24}&limit=5")  # well-formed, but not one of ours
        assert (r.status_code, r.json()["error"]["code"]) == (400, "cursor_invalid")
        for query in ("limit=0", "limit=501", "limit=", "limit=abc", "limit"):
            r = w.send(call, query)
            refused(r)
            assert r.json()["error"]["details"][0]["location"] == ["query", "limit"]
        for query in ("cursor=", "cursor=short", "cursor=" + "A" * 129, "cursor=not%20valid%20not%20valid"):
            r = w.send(call, query)
            refused(r)
            assert r.json()["error"]["details"][0]["location"] == ["query", "cursor"]


def test_device_pages_follow_their_cursor(tmp_path):
    with world(tmp_path) as w:
        assert w.send(w.call("register_device")).status_code == 201
        call = w.call("list_devices")
        first = w.send(call, "limit=1").json()
        cursor = first["page"]["next_cursor"]
        second = w.send(call, f"limit=1&cursor={cursor}").json()
        assert len({d["device_id"] for d in first["items"] + second["items"]}) == 2
        assert second["page"]["has_more"] is False
        refused(w.send(call, f"limit=1&cursor={cursor}&cursor={cursor}"), {"repeated_parameter"})


@pytest.mark.parametrize(
    ("query", "parameter"),
    [
        ("origin=SIMULATED", "origin"),
        ("origin=", "origin"),
        ("started_after=yesterday", "started_after"),
        ("started_after=2026-12-01T00:00:00", "started_after"),  # no offset
        ("started_after=2026-12-02T00:00:00Z&started_before=2026-12-01T00:00:00Z", "started_before"),
        ("device_id=other", "device_id"),
    ],
)
def test_invalid_session_filters_are_reported_as_before(tmp_path, query, parameter):
    with world(tmp_path) as w:
        r = w.send(w.call("list_sessions"), query)
        refused(r)
        assert r.json()["error"]["details"][0]["location"] == ["query", parameter]


# -------------------------------------------------------------------------------------------- the contract
def test_the_matrix_is_the_published_contract():
    """40 operations (36 before the four of the USB bench link), each with exactly the declared names, and 422
    among its documented answers."""
    published: dict[str, dict[str, Any]] = {
        op["operationId"]: op | {"at": (method.upper(), path)}
        for path, methods in json.loads(CONTRACT.read_text(encoding="utf-8"))["paths"].items()
        for method, op in methods.items()
        if path.startswith("/api/")
    }
    assert len(published) == 40
    assert set(published) == set(SERVED)
    assert set(QUERY) <= set(SERVED)
    for name, op in published.items():
        assert op["at"] == (SERVED[name].method, PREFIX + SERVED[name].path)
        assert {p["name"] for p in op.get("parameters", ()) if p["in"] == "query"} == set(QUERY.get(name, {})), name
        assert "request_validation_failed" in op["responses"]["422"]["description"], name


# ------------------------------------------------------------------------- what is decided before the query
BAD = f"{CANARY}=1&{CANARY}=2"
BEARER_OPERATIONS = [o for o in SERVED if o not in BROWSER_OPERATIONS]


def code(r: Any) -> tuple[int, str]:
    return r.status_code, r.json()["error"]["code"]


def test_authentication_scope_and_rate_limit_are_decided_before_the_query(tmp_path):
    with world(tmp_path) as w:
        reader = enrol(w.c, "Reader", ["read"])
        ended = enrol(w.c, "Ended")
        assert w.c.post(f"{PREFIX}/auth/session/logout", headers=BROWSER).status_code == 204
        calls = {o: w.call(o) for o in BEARER_OPERATIONS}
        before = w.state()
        for operation, call in calls.items():
            for headers in ({}, bearer("A" * 43), bearer(ended)):  # missing, unknown, revoked
                r = w.c.request(call.method, f"{call.path}?{BAD}", headers=headers, json=call.json)
                assert code(r) == (401, "unauthenticated"), operation
            if SERVED[operation].scope.value != "read":
                r = w.c.request(call.method, f"{call.path}?{BAD}", headers=bearer(reader), json=call.json)
                assert code(r) == (403, "forbidden"), operation
        # one token: spent by the first invalid query (as by any other admitted request), so the second is limited
        auth = w.runtime.auth
        for operation, call in calls.items():
            auth.limiter = RateLimiter(auth._mono, dict.fromkeys(RateClass, Limit(1e-6, 1)))
            refused(w.send(call, BAD))
            r = w.send(call, BAD)
            assert code(r) == (429, "rate_limited"), operation
            assert int(r.headers["retry-after"]) > 0
        assert w.state() == before


def test_an_expired_credential_is_refused_before_the_query():
    clocks = Clocks()
    with auth_client(service=make_service(clocks), console=None) as c:
        service = c.app.state.runtime.auth
        service._console = c.app.state.console
        s = enrol(c)
        assert c.get(f"{PREFIX}/identity?{BAD}", headers=bearer(s)).status_code == 422
        clocks.advance(3600)
        assert code(c.get(f"{PREFIX}/identity?{BAD}", headers=bearer(s))) == (401, "unauthenticated")


@pytest.mark.parametrize("operation", BROWSER_OPERATIONS)
def test_the_browser_protections_are_decided_before_the_query(tmp_path, operation):
    with world(tmp_path) as w:
        call = w.call(operation)
        before = w.state()

        def send(change: dict[str, str | None], **kw: Any) -> Any:
            headers = {k: v for k, v in (call.headers | change).items() if v is not None}
            return w.c.request(call.method, f"{call.path}?{BAD}", headers=headers, **({"json": call.json} | kw))

        for change in (
            {"Origin": None},
            {"Origin": "null"},
            {"Origin": FOREIGN_ORIGIN},
            {"X-Auralis-Request": None},
            {"X-Auralis-Request": "0"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            assert code(send(change)) == (403, "forbidden"), change
        if call.json is not None:
            r = send({"Content-Type": "text/plain"}, json=None, content=json.dumps(call.json))
            assert code(r) == (415, "unsupported_media_type")
        assert w.state() == before


@pytest.mark.parametrize("operation", BROWSER_OPERATIONS)
def test_an_invalid_query_of_a_bootstrap_operation_is_refused_like_an_invalid_body(tmp_path, operation):
    """These four are limited in their handler, which a request that is not valid never reaches: neither an invalid
    body nor an invalid query spends the shared allowance, and an exhausted allowance is reported only to a
    request that could have been served."""
    with world(tmp_path) as w:
        call = w.call(operation)
        auth = w.runtime.auth
        auth.limiter = RateLimiter(auth._mono, dict.fromkeys(RateClass, Limit(1e-6, 1)))
        for _ in range(3):
            refused(w.send(call, BAD))
            if call.json is not None:
                refused(w.c.request(call.method, call.path, headers=call.headers, json={"unexpected": 1}))
        assert w.send(call).status_code == SUCCESS.get(operation, 200)  # the one token was still there
        assert code(w.send(w.call(operation) if operation != "enrol_client" else call)) == (429, "rate_limited")
        refused(w.send(call, BAD))


def test_the_query_is_decided_before_the_path_and_the_fields_of_the_body(tmp_path):
    """All three are validation errors (422); the query is reported first. A body that is not JSON at all is refused
    while the request is read, before any dependency."""
    with world(tmp_path) as w:
        headers = bearer(w.session)
        for method, path in (
            ("GET", "/devices/x"),
            ("GET", "/devices/x/live"),
            ("POST", "/auth/clients/x/revocation"),
            ("GET", "/sessions/x/events"),
        ):
            r = w.c.request(method, f"{PREFIX}{path}?{BAD}", headers=headers)
            refused(r, set(ISSUES.values()))
            assert w.c.request(method, PREFIX + path, headers=headers).json()["error"]["details"][0]["location"][0] == (
                "path"
            )
        for operation in ("start_scan", "register_device", "update_device", "create_session_annotation"):
            call = w.call(operation)
            wrong = Call(call.method, call.path, call.headers, {"unexpected": 1})
            refused(w.send(wrong, BAD), set(ISSUES.values()))
            r = w.c.request(
                call.method,
                f"{call.path}?{BAD}",
                headers=call.headers | {"Content-Type": "application/json"},
                content="{",
            )
            refused(r)
            assert r.json()["error"]["details"][0]["issue"] == "json_invalid"


def test_a_body_that_is_not_json_is_refused_before_the_scope_and_the_origin(tmp_path):
    """The order of the framework, recorded in the contract (section 2.2): the body is parsed while the request is read.
    A body of another media type is not parsed: a bearer operation reports it as an invalid body, after the query."""
    with world(tmp_path) as w:
        reader = bearer(enrol(w.c, "Reader", ["read"]))
        as_json = {"Content-Type": "application/json"}
        before = w.state()
        scans, codes = f"{PREFIX}/discovery/scans", f"{PREFIX}/auth/enrolment-codes"
        for url, headers in ((scans, reader), (codes, BROWSER | {"Origin": FOREIGN_ORIGIN})):
            r = w.c.post(f"{url}?{BAD}", headers=headers | as_json, content="{")
            refused(r)
            assert r.json()["error"]["details"][0]["issue"] == "json_invalid"
            assert code(w.c.post(f"{url}?{BAD}", headers=headers | as_json, content="{}")) == (403, "forbidden")
        assert code(w.c.post(f"{scans}?{BAD}", content="{", headers=as_json)) == (401, "unauthenticated")
        text = bearer(w.session) | {"Content-Type": "text/plain"}
        refused(w.c.post(f"{scans}?{BAD}", headers=text, content='{"duration_s": 1}'), set(ISSUES.values()))
        r = w.c.post(scans, headers=text, content='{"duration_s": 1}')
        refused(r)
        assert r.json()["error"]["details"][0]["location"][0] == "body"
        assert w.state() == before


def test_the_health_endpoints_and_unknown_paths_are_as_they_were(tmp_path):
    with device_client(tmp_path) as c:
        s = enrol(c)
        assert c.get("/health/live?probe=1&probe=2").status_code == 200
        assert c.get("/health/ready?probe=1").status_code == 200
        assert code(c.get(f"{PREFIX}/nothing?{BAD}", headers=bearer(s))) == (404, "not_found")
        assert code(c.delete(f"{PREFIX}/devices?{BAD}", headers=bearer(s))) == (405, "method_not_allowed")
        assert c.get(f"{PREFIX}/identity#fragment", headers=bearer(s)).status_code == 200


# ------------------------------------------------------------------------------- routes that are added later
class Filters(BaseModel):
    limit: int = 5


def test_every_served_route_checks_its_query():
    app = create_app(auth_settings(), enrolment_console=print)
    SEC.verify_routes(app)


def _app(router: APIRouter) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    return app


def test_a_route_without_the_check_or_with_it_too_early_stops_the_start():
    path, name, guard = f"{PREFIX}/identity", "get_local_identity", Depends(SEC.authorized("get_local_identity"))
    without, early, right = APIRouter(), APIRouter(), APIRouter()

    @without.get(path, operation_id=name, dependencies=[guard])
    @early.get(path, operation_id=name, dependencies=[Depends(SEC.known_parameters), guard])
    @right.get(path, operation_id=name, dependencies=[guard, Depends(SEC.known_parameters)])
    async def identity() -> dict[str, str]:
        return {}

    for router in (without, early):
        with pytest.raises(SEC.RouteSecurityError, match="does not check its query parameters last"):
            SEC.verify_routes(_app(router))
    SEC.verify_routes(_app(right))


def test_a_public_route_without_the_check_stops_the_start():
    r = APIRouter()

    @r.post(f"{PREFIX}/auth/enrolment", operation_id="enrol_client")
    async def enrolment() -> dict[str, str]:
        return {}

    with pytest.raises(SEC.RouteSecurityError, match="enrol_client does not check its query parameters last"):
        SEC.verify_routes(_app(r))


def test_parameters_the_check_would_not_see_stop_the_start():
    """Declared in a dependency or as a model, they would be refused as unknown although they are published."""

    def shared(limit: int = 5) -> int:
        return limit

    def nested(limit: Annotated[int, Depends(shared)]) -> int:
        return limit

    known = Depends(SEC.known_parameters)
    guard = Depends(SEC.authorized("get_local_identity"))
    for dependencies in ([guard, Depends(shared), known], [guard, Depends(nested), known]):
        r = APIRouter()

        @r.get(f"{PREFIX}/identity", operation_id="get_local_identity", dependencies=dependencies)
        async def identity() -> dict[str, str]:
            return {}

        with pytest.raises(SEC.RouteSecurityError, match="outside its handler"):
            SEC.verify_routes(_app(r))

    async def with_model(filters: Annotated[Filters, Query()]) -> dict[str, str]:
        return {}

    async def with_optional_model(filters: Annotated[Filters | None, Query()] = None) -> dict[str, str]:
        return {}

    for handler in (with_model, with_optional_model):
        r = APIRouter()
        r.get(f"{PREFIX}/identity", operation_id="get_local_identity", dependencies=[guard, known])(handler)
        with pytest.raises(SEC.RouteSecurityError, match="outside its handler"):
            SEC.verify_routes(_app(r))


def test_aliases_and_declared_lists_are_honoured():
    """No served operation has either today; one that declares them is validated by what it publishes."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    install_exception_handlers(app)

    @app.get("/x", dependencies=[Depends(SEC.known_parameters)])
    async def x(
        page_size: Annotated[int, Query(alias="page-size")] = 1,
        kind: Annotated[list[str] | None, Query()] = None,
        state: Annotated[list[Literal["a", "b"]], Query(alias="state[]")] = [],  # noqa: B006 - never changed
    ) -> list[Any]:
        return [page_size, kind, state]

    with TestClient(app, base_url=BASE_URL) as c:
        assert c.get("/x").json() == [1, None, []]
        assert c.get("/x?page-size=2&kind=a&kind=a&kind=b&state[]=a&state%5B%5D=b").json() == [
            2,
            ["a", "a", "b"],
            ["a", "b"],
        ]
        refused(c.get("/x?page_size=2"), {"extra_forbidden"})  # the name in the code is not the published one
        refused(c.get("/x?page-size=2&page-size=2&kind=a&kind=b"), {"repeated_parameter"})
        refused(c.get("/x?state=a"), {"extra_forbidden"})


def test_no_module_keeps_a_list_of_query_parameters_of_its_own():
    """The declared names come from the route. The routers contain the check only as the shared dependency."""
    package = Path(SEC.__file__).parent
    for name in ("auth.py", "devices.py", "sessions.py", "analytics.py"):
        text = (package / name).read_text(encoding="utf-8")
        assert "query_params" not in text, name
        handlers = [n for n in ast.parse(text).body if isinstance(n, ast.AsyncFunctionDef)]
        assert len(re.findall(r"\b_known: KnownParameters\b", text)) == len(handlers), name
