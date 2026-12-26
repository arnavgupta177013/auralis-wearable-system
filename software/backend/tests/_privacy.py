"""Helpers for the consent, privacy and retention tests: an application in which the synthetic user has not decided
anything, and short-hands for the five operations. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from _devices import headers
from _sessions import history_client
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.notices import current_version

PRIVACY, RETENTION, CONSENTS = "/api/v1/privacy", "/api/v1/privacy/retention", "/api/v1/consents"
REQUIRED = (403, "consent_required")
UNAVAILABLE = (503, "service_unavailable")
INVALID = (422, "request_validation_failed")
FORBIDDEN = (403, "forbidden")


@contextmanager
def privacy_client(tmp_path: Path | None, transport: Any = None, **kw: Any) -> Iterator[TestClient]:
    """Nobody has consented to anything, as after an installation."""
    with history_client(tmp_path, transport, **{"consents": (), **kw}) as c:
        yield c


def service(c: TestClient) -> Any:
    return c.app.state.runtime.privacy  # type: ignore[attr-defined]


def store_of(c: TestClient) -> Any:
    return c.app.state.runtime.telemetry.store  # type: ignore[attr-defined]


def grant(c: TestClient, s: dict[str, Any], purpose: str, version: str | None = None) -> Any:
    body = {"purpose": purpose, "policy_version": version or current_version(ConsentPurpose(purpose))}
    return c.post(CONSENTS, json=body, headers=headers(s))


def withdraw(c: TestClient, s: dict[str, Any], purpose: str) -> Any:
    return c.post(f"{CONSENTS}/{purpose}/withdrawal", headers=headers(s))


def consents(c: TestClient, s: dict[str, Any]) -> dict[str, dict[str, Any]]:
    r = c.get(CONSENTS, headers=headers(s))
    assert r.status_code == 200, r.text
    return {x["purpose"]: x for x in r.json()}


def statuses(c: TestClient, s: dict[str, Any]) -> dict[str, str]:
    return {p: x["status"] for p, x in consents(c, s).items()}


def summary(c: TestClient, s: dict[str, Any]) -> dict[str, Any]:
    r = c.get(PRIVACY, headers=headers(s))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def set_retention(c: TestClient, s: dict[str, Any], records_days: Any = None, logs_days: Any = 14) -> Any:
    return c.put(RETENTION, json={"records_days": records_days, "logs_days": logs_days}, headers=headers(s))
