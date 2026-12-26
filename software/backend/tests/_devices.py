"""Helpers for the device management and live telemetry tests: an application with an encrypted temporary store
and a scripted (simulated) transport, and short-hands for scanning, registering and waiting.

Everything is synthetic: the wearables come from ``_synthetic`` (golden protocol vectors, SYNTHETIC flag, simulated
transport); no physical adapter, serial port or participant data is involved.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from auralis_ble import protocol as P
from fastapi.testclient import TestClient

from _auth import ORIGIN, OTHER_ORIGIN, Console, auth_client, auth_settings, bearer, enrol
from _store import FakeProtector
from _synthetic import ScriptedTransport
from auralis_backend.auth.policy import RateClass, ResourceAccess
from auralis_backend.auth.ratelimit import DEFAULT_LIMITS, Limit
from auralis_backend.auth.service import AuthService
from auralis_backend.ble.reconnect import ReconnectPolicy
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.gateway.service import GatewayConfig
from auralis_backend.gateway.transport import DiscoveredPeer, TransportError

PROTECTOR = FakeProtector()
FAST = ReconnectPolicy(base_delay_s=0.05, max_delay_s=0.1, max_attempts=3, jitter_fraction=0.0)
GATEWAY = GatewayConfig(tick_interval_s=0.05, connect_timeout_s=0.5, reconnect=FAST)
KEY = "key-0123456789abcdef"
OTHER_KEY = "key-fedcba9876543210"
#: Tests that poll or write in quick succession relax the read and write limits (20/s and 2/s); the limits are
#: tested with the defaults (``strict_limits=True``).
RELAXED_LIMITS = {**DEFAULT_LIMITS, RateClass.WRITE: Limit(1000.0, 1000), RateClass.READ: Limit(1000.0, 1000)}


class AdvertisingTransport(ScriptedTransport):
    """Scripted transport whose wearables advertise the AURALIS name; ``others`` are foreign advertisers, and a
    scan can be held open (``scan_delay_s``) or fail (``scan_error``)."""

    def __init__(self) -> None:
        super().__init__()
        self.others: list[DiscoveredPeer] = []
        self.scan_delay_s = 0.0
        self.scan_error: TransportError | None = None
        self.scans = 0

    async def discover(self, timeout_s: float) -> list[DiscoveredPeer]:
        import asyncio  # noqa: PLC0415 - local to keep the helper's import surface small

        self.scans += 1
        if self.scan_delay_s:
            await asyncio.sleep(self.scan_delay_s)
        if self.scan_error is not None:
            raise self.scan_error
        return [DiscoveredPeer(ref, P.DEVICE_NAME, -50 - i) for i, ref in enumerate(self.wearables)] + self.others


def wait_for(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "condition not reached"
        time.sleep(0.02)


@contextmanager
def device_client(
    tmp_path: Path | None,
    transport: ScriptedTransport | None = None,
    *,
    protector: FakeProtector = PROTECTOR,
    gateway_config: GatewayConfig = GATEWAY,
    strict_limits: bool = False,
    consents: tuple[str, ...] = ("local_storage",),
    **settings: Any,
) -> Iterator[TestClient]:
    console = Console()
    service = AuthService(
        allowed_origins=(ORIGIN, OTHER_ORIGIN),
        console=console,
        limits=DEFAULT_LIMITS if strict_limits else RELAXED_LIMITS,
    )
    with auth_client(
        auth_settings(tmp_path, **settings),
        console=console,
        service=service,
        key_protector=protector,
        transport=transport,
        gateway_config=gateway_config,
    ) as c:
        store = c.app.state.runtime.telemetry.store  # type: ignore[attr-defined]
        if store is not None and store.is_open:
            for purpose in consents:
                decide(c, purpose, "granted")
        yield c


def decide(c: TestClient, purpose: str, decision: str) -> Any:
    """The synthetic user's decision, written by the application's own writer. Every helper that records needs it: there
    is no way around the consent, for simulated records either."""
    telemetry = c.app.state.runtime.telemetry  # type: ignore[attr-defined]
    change = telemetry.store.change_consent
    return on_loop(c, telemetry.ingestion.call_writer, change, ConsentPurpose(purpose), decision)


def headers(session: dict[str, Any], key: str | None = None) -> dict[str, str]:
    h = bearer(session)
    if key is not None:
        h["Idempotency-Key"] = key
    return h


def scan(c: TestClient, session: dict[str, Any]) -> list[dict[str, Any]]:
    r = c.post("/api/v1/discovery/scans", json={"duration_s": 1}, headers=bearer(session))
    assert r.status_code == 202, r.text
    wait_for(lambda: not c.get("/api/v1/discovery", headers=bearer(session)).json()["scanning"])
    candidates: list[dict[str, Any]] = c.get("/api/v1/discovery", headers=bearer(session)).json()["candidates"]
    return candidates


def register(
    c: TestClient, session: dict[str, Any], *, name: str | None = None, key: str | None = None, index: int = 0
) -> dict[str, Any]:
    candidates = [x for x in scan(c, session) if x["already_registered_device_id"] is None]
    body: dict[str, Any] = {"candidate_id": candidates[index]["candidate_id"]}
    if name is not None:
        body["display_name"] = name
    r = c.post("/api/v1/devices", json=body, headers=headers(session, key))
    assert r.status_code == 201, r.text
    device: dict[str, Any] = r.json()
    return device


def state(c: TestClient, session: dict[str, Any], device_id: str) -> str:
    value: str = c.get(f"/api/v1/devices/{device_id}", headers=bearer(session)).json()["connection_state"]
    return value


def wait_state(c: TestClient, session: dict[str, Any], device_id: str, *states: str, timeout: float = 5.0) -> None:
    wait_for(lambda: state(c, session, device_id) in states, timeout)


def on_loop(c: TestClient, fn: Callable[..., Any], *args: Any) -> Any:
    """Run ``fn(*args)`` on the application's event loop (the gateway's callbacks run there); a coroutine function
    is awaited."""
    portal = c.portal
    assert portal is not None
    return portal.call(fn, *args)


def committed(c: TestClient) -> int:
    ingestion = c.app.state.runtime.telemetry.ingestion  # type: ignore[attr-defined]
    value: int = ingestion.counters.get("records_committed")
    return value


def emit(c: TestClient, transport: ScriptedTransport, peer: str, windows: int = 1) -> None:
    """Advance a wearable and wait until every window and status it produced is committed. They are recognised on the
    committed-record bus: a mere rise of the commit counter could be the start of the session, still being written."""
    wearable = transport.wearables[peer]
    first = wearable.next_inference_seq
    every = wearable.status_every
    missing = windows + (sum((first + i) % every == every - 1 for i in range(windows)) if every else 0)
    sub = on_loop(c, c.app.state.runtime.telemetry.ingestion.bus.subscribe, 256)  # type: ignore[attr-defined]
    assert on_loop(c, lambda: transport.emit(peer, windows))

    def arrived() -> bool:
        nonlocal missing
        while sub.pending():
            missing -= on_loop(c, sub.get).record.record in ("inference_window", "device_status")
        return missing <= 0

    wait_for(arrived, timeout=10)
    on_loop(c, sub.unsubscribe)


def restrict(c: TestClient, monkeypatch: Any, access: ResourceAccess) -> None:
    """Make every authenticated principal of this application carry ``access`` (the local identity has full
    access; restricted principals are the ADR-B11 extension point the device operations must honour)."""
    service = c.app.state.runtime.auth  # type: ignore[attr-defined]
    original = service.authenticate
    monkeypatch.setattr(service, "authenticate", lambda token: replace(original(token), access=access))


__all__ = [
    "GATEWAY",
    "KEY",
    "OTHER_KEY",
    "PROTECTOR",
    "AdvertisingTransport",
    "bearer",
    "committed",
    "decide",
    "device_client",
    "emit",
    "enrol",
    "headers",
    "on_loop",
    "register",
    "restrict",
    "scan",
    "state",
    "wait_for",
    "wait_state",
]
