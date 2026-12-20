"""Test support for authentication: controllable clocks, a console that captures enrolment codes, and helpers that
drive the enrolment flow over HTTP. Every credential used by the tests is generated at run time by the service under
test; none is written in a test file."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from auralis_backend.app import create_app
from auralis_backend.auth.credentials import AuthPolicy
from auralis_backend.auth.service import AuthService
from auralis_backend.settings import Settings

ORIGIN = "http://127.0.0.1:5173"
OTHER_ORIGIN = "http://localhost:5173"
FOREIGN_ORIGIN = "http://evil.example"
BASE_URL = "http://127.0.0.1:8765"
BROWSER = {"Origin": ORIGIN, "X-Auralis-Request": "1"}
CODE_LINE = re.compile(r"^  code        : (\S+)$", re.MULTILINE)
REF_LINE = re.compile(r"^  reference   : ([0-9a-f]{8}) ", re.MULTILINE)


class Clocks:
    """A UTC clock and a monotonic clock that tests advance together (or apart, to model a wall-clock change)."""

    def __init__(self, start: datetime | None = None) -> None:
        self.utc = start or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        self.mono = 1000.0

    def now(self) -> datetime:
        return self.utc

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.utc += timedelta(seconds=seconds)
        self.mono += seconds


class Console:
    """Captures what the service writes to the gateway console."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, message: str) -> None:
        self.messages.append(message)

    def last_code(self) -> str:
        m = CODE_LINE.search(self.messages[-1])
        assert m is not None
        return m.group(1)

    def last_ref(self) -> str:
        m = REF_LINE.search(self.messages[-1])
        assert m is not None
        return m.group(1)


def make_service(
    clocks: Clocks | None = None,
    console: Console | None = None,
    *,
    origins: tuple[str, ...] = (ORIGIN, OTHER_ORIGIN),
    **policy: Any,
) -> AuthService:
    clocks = clocks or Clocks()
    return AuthService(
        allowed_origins=origins,
        policy=AuthPolicy(**policy),
        console=console if console is not None else Console(),
        utc_now=clocks.now,
        monotonic=clocks.monotonic,
    )


def auth_settings(tmp_path: Path | None = None, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": "test",
        "log_format": "text",
        "cors_allowed_origins": (ORIGIN, OTHER_ORIGIN),
    }
    if tmp_path is not None:
        base |= {"storage_enabled": True, "storage_dir": tmp_path / "store"}
    return Settings(**(base | kw))


@contextmanager
def auth_client(
    settings: Settings | None = None,
    *,
    console: Console | None = None,
    service: AuthService | None = None,
    **app_kw: Any,
) -> Iterator[TestClient]:
    console = console if console is not None else Console()
    app = create_app(settings or auth_settings(), enrolment_console=console, auth=service, **app_kw)
    app.state.console = console
    with TestClient(app, base_url=BASE_URL) as c:
        yield c


def request_code(
    c: TestClient, label: str = "Test browser", scopes: list[str] | None = None, origin: str = ORIGIN
) -> Any:
    body: dict[str, Any] = {"label": label}
    if scopes is not None:
        body["scopes"] = scopes
    return c.post("/api/v1/auth/enrolment-codes", json=body, headers={**BROWSER, "Origin": origin})


def enrol(
    c: TestClient, label: str = "Test browser", scopes: list[str] | None = None, origin: str = ORIGIN
) -> dict[str, Any]:
    """Enrol a client from ``origin``; the refresh cookie stays in the client's cookie jar. Returns the session."""
    r = request_code(c, label, scopes, origin)
    assert r.status_code == 202, r.text
    code = c.app.state.console.last_code()  # type: ignore[attr-defined]
    r = c.post("/api/v1/auth/enrolment", json={"code": code}, headers={**BROWSER, "Origin": origin})
    assert r.status_code == 201, r.text
    session: dict[str, Any] = r.json()
    return session


def bearer(session: dict[str, Any] | str) -> dict[str, str]:
    token = session if isinstance(session, str) else session["access_token"]
    return {"Authorization": f"Bearer {token}"}


def refresh(c: TestClient, origin: str = ORIGIN) -> Any:
    return c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Origin": origin})


def refresh_cookie(c: TestClient) -> str | None:
    value = c.cookies.get("auralis_refresh", path="/api/v1/auth/session")
    return value if value else None
