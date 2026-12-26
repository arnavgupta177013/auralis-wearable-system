"""Loopback demonstration of the device management and live telemetry API, without a wearable.

    .venv\\Scripts\\python.exe tools\\device_api_demo.py            # run, print the JSON report
    .venv\\Scripts\\python.exe tools\\device_api_demo.py --keep     # keep the encrypted demo store

The application is the real one: ``create_app`` with the default settings (development profile, production rate
limits, authentication with a console enrolment code, the encrypted store with keys protected by Windows DPAPI under
a demo-specific entropy, in a fresh temporary directory outside the repository). Uvicorn serves it on 127.0.0.1 at a
free port with the configuration ``serve`` uses, and an HTTP client drives it over the loopback socket. The one
substitution is the BLE transport, injected through ``create_app`` (dependency injection; no setting, route or flag
selects it): the test suite's scripted synthetic wearables (``tests/_synthetic.py``, ``tests/_devices.py``), golden
protocol vectors with the SYNTHETIC flag over a SIMULATED transport. No physical adapter, serial port or participant
data is touched; nothing here is evidence about radio behaviour, power, hardware timing or physiology.

The demonstration reads the enrolment code from the gateway console, as the operator does. It follows one workflow:
health and readiness, enrolment, feature availability, discovery, registration (with an idempotent replay), listing
with a cursor, detail, rename, connection requests, capabilities, compatibility, health, the live snapshot (current,
stale after a lost link, the loss recorded as a gap, current again after reconnection), refusals, revocation with an
idempotent replay and the operations it refuses afterwards, a restart on the same encrypted store (registrations,
revocation and the client persist), logout and a clean shutdown. Every check is listed with its observed value;
the log of both runs is searched for every credential, code and idempotency key the run used. Exit status 0 when
every check holds, 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import re
import shutil
import socket
import sys
import tempfile
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "tests"))  # the synthetic wearables are test support, not part of the package

import httpx2 as httpx  # noqa: E402
import uvicorn  # noqa: E402

from _devices import AdvertisingTransport  # noqa: E402
from auralis_backend.__main__ import MAX_HEADER_BYTES  # noqa: E402
from auralis_backend.api.auth import REFRESH_COOKIE  # noqa: E402
from auralis_backend.app import create_app  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.domain.notices import current_version  # noqa: E402
from auralis_backend.gateway import service as gateway_service  # noqa: E402
from auralis_backend.gateway.transport import DiscoveredPeer  # noqa: E402
from auralis_backend.observability import configure_logging  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from auralis_backend.settings import Settings  # noqa: E402

EVIDENCE_LABEL = (
    "SYNTHETIC: scripted synthetic wearables over a simulated transport, served on the loopback interface; not "
    "device data, not a measurement of radio, power, hardware or physiological behaviour"
)
ENTROPY = b"auralis-backend/device-api-demo/v1"
ORIGIN = "http://127.0.0.1:5173"
BROWSER = {"Origin": ORIGIN, "X-Auralis-Request": "1"}
CODE_LINE = re.compile(r"^  code        : (\S+)\r?$", re.MULTILINE)
API = "/api/v1"
WRITE_SPACING_S = 0.6  # the default write limit refills 2 per second: the demonstration stays below it
POLL_S = 0.1  # the default read limit is 20 per second


@dataclass
class Step:
    name: str
    what: str
    checks: list[dict[str, Any]] = field(default_factory=list)

    def check(self, label: str, observed: Any, ok: bool) -> None:
        self.checks.append({"check": label, "observed": observed, "ok": bool(ok)})

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c["ok"] for c in self.checks)


class Console:
    """The gateway console: the operator reads the enrolment code here."""

    def __init__(self) -> None:
        self.text = ""

    def __call__(self, message: str) -> None:
        self.text += message

    def last_code(self) -> str:
        found = CODE_LINE.findall(self.text)
        if not found:
            raise RuntimeError("no enrolment code on the console")
        return str(found[-1])


class Secrets:
    """Every credential, code and idempotency key the run used, to search the logs for afterwards."""

    def __init__(self) -> None:
        self.values: set[str] = set()

    def add(self, *values: str | None) -> None:
        self.values.update(v for v in values if v)


def free_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


@contextlib.asynccontextmanager
async def served(
    store: Path, transport: AdvertisingTransport, console: Console, log: io.StringIO
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    """The application on a loopback socket with the configuration ``serve`` uses; yields a client and the app."""
    settings = Settings(
        storage_enabled=True, storage_dir=store, cors_allowed_origins=(ORIGIN,), log_format="json", log_level="DEBUG"
    )
    app = create_app(
        settings,
        key_protector=DpapiProtector(entropy=ENTROPY),
        enrolment_console=console,
        transport=transport,
        dedicated_process=True,  # as serve
    )
    configure_logging(settings.log_level, settings.log_format, stream=log)  # the backend's handler and redaction
    config = uvicorn.Config(
        app,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
        http="h11",
        h11_max_incomplete_event_size=MAX_HEADER_BYTES,
        timeout_graceful_shutdown=int(settings.shutdown_timeout_s),
    )
    server = uvicorn.Server(config)
    sock = free_socket()
    port = sock.getsockname()[1]
    task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
                raise RuntimeError("the server did not start")
            await asyncio.sleep(0.02)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            yield client, app
    finally:
        server.should_exit = True
        await task
        sock.close()


async def until(pred: Callable[[], Any], timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        result = pred()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return
        if loop.time() > end:
            raise TimeoutError("condition not reached")
        await asyncio.sleep(POLL_S)


def code_of(r: httpx.Response) -> str | None:
    with contextlib.suppress(ValueError, KeyError, TypeError):
        return str(r.json()["error"]["code"])
    return None


class Driver:
    """HTTP calls of one client, paced under the default rate limits."""

    def __init__(self, client: httpx.AsyncClient, secrets: Secrets) -> None:
        self.c = client
        self.secrets = secrets
        self.access = ""

    @property
    def bearer(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"}

    async def get(self, path: str, **kw: Any) -> httpx.Response:
        await asyncio.sleep(POLL_S)
        return await self.c.get(API + path, headers=self.bearer, **kw)

    async def write(self, method: str, path: str, *, key: str | None = None, **kw: Any) -> httpx.Response:
        await asyncio.sleep(WRITE_SPACING_S)
        headers = dict(self.bearer)
        if key is not None:
            headers["Idempotency-Key"] = key
            self.secrets.add(key)
        return await self.c.request(method, API + path, headers=headers, **kw)

    async def enrol(self, console: Console, label: str, scopes: list[str]) -> httpx.Response:
        r = await self.c.post(f"{API}/auth/enrolment-codes", json={"label": label, "scopes": scopes}, headers=BROWSER)
        if r.status_code != 202:
            return r
        code = console.last_code()
        r = await self.c.post(f"{API}/auth/enrolment", json={"code": code}, headers=BROWSER)
        if r.status_code == 201:
            self.access = r.json()["access_token"]
            self.secrets.add(code, self.access, r.cookies.get(REFRESH_COOKIE))
        return r

    async def decide(self, purpose: str, *, withdraw: bool = False) -> httpx.Response:
        """What the synthetic user decides, through the application like any user's decision."""
        if withdraw:
            return await self.write("POST", f"/consents/{purpose}/withdrawal")
        body = {"purpose": purpose, "policy_version": current_version(ConsentPurpose(purpose))}
        return await self.write("POST", "/consents", json=body)


async def scan(d: Driver) -> list[dict[str, Any]]:
    r = await d.write("POST", "/discovery/scans", json={"duration_s": 1})
    if r.status_code != 202:
        raise RuntimeError(f"scan refused: {r.status_code}")

    async def finished() -> bool:
        return not (await d.get("/discovery")).json()["scanning"]

    await until(finished)
    candidates: list[dict[str, Any]] = (await d.get("/discovery")).json()["candidates"]
    return candidates


async def wait_state(d: Driver, device_id: str, *states: str, timeout: float = 10.0) -> str:
    seen = [""]

    async def reached() -> bool:
        seen[0] = (await d.get(f"/devices/{device_id}")).json()["connection_state"]
        return seen[0] in states

    await until(reached, timeout)
    return seen[0]


async def wait_seq(d: Driver, device_id: str, seq: int) -> dict[str, Any]:
    live: dict[str, Any] = {}

    async def reached() -> bool:
        live.update((await d.get(f"/devices/{device_id}/live")).json())
        inference = live.get("inference")
        return inference is not None and inference["device_seq"] >= seq

    await until(reached)
    return live


# ---------------------------------------------------------------------------------------------- first run
async def first_run(  # noqa: PLR0915 - one workflow, in the order a frontend follows it
    store: Path, transport: AdvertisingTransport, secrets: Secrets, log: io.StringIO, steps: list[Step]
) -> dict[str, Any]:
    console = Console()
    kept: dict[str, Any] = {}
    async with served(store, transport, console, log) as (client, app):
        s = Step("health", "liveness and readiness of the served application")
        liveness = await client.get("/health/live")
        ready = (await client.get("/health/ready")).json()
        components = {c["name"]: c for c in ready["components"]}
        dm = components.get("device_management", {})
        s.check("liveness", liveness.status_code, liveness.status_code == 200)
        s.check("readiness", ready["status"], ready["status"] == "ready")
        s.check("application_api", ready["application_api"], ready["application_api"] == "partial")
        s.check("device_management", [dm.get("status"), dm.get("state")], dm.get("status") == "ready")
        transport_component = components.get("ble_transport", {})
        s.check(
            "transport is an injected simulation",
            transport_component.get("detail"),
            "no physical BLE" in str(transport_component.get("detail")),
        )
        s.check(
            "physical collection authorised in code",
            gateway_service.PHYSICAL_COLLECTION_AUTHORISED,
            gateway_service.PHYSICAL_COLLECTION_AUTHORISED is False,
        )
        steps.append(s)

        s = Step("enrolment", "two clients enrol with console codes: an administrator and a read-only viewer")
        admin = Driver(client, secrets)
        r = await admin.enrol(console, "Demo administrator", ["read", "write", "admin"])
        s.check("administrator enrolled", r.status_code, r.status_code == 201)
        kept["refresh_cookie"] = r.cookies.get(REFRESH_COOKIE)
        client.cookies.clear()  # the viewer is another browser
        viewer = Driver(client, secrets)
        r = await viewer.enrol(console, "Demo viewer", ["read"])
        s.check("viewer enrolled", r.status_code, r.status_code == 201)
        client.cookies.clear()
        anonymous = await client.get(f"{API}/devices")
        s.check("anonymous request", [anonymous.status_code, code_of(anonymous)], anonymous.status_code == 401)
        steps.append(s)

        s = Step("consent", "nothing is recorded, and so no device connected, before the synthetic user consents")
        refused = await viewer.decide("local_storage")
        s.check("viewer may not consent", [refused.status_code, code_of(refused)], refused.status_code == 403)
        granted = await admin.decide("local_storage")
        s.check("consent to local storage", granted.status_code, granted.status_code == 201)
        steps.append(s)

        s = Step("features", "feature availability for this deployment")
        features = {f["feature"]: f["status"] for f in (await admin.get("/features")).json()}
        s.check(
            "registration available",
            features.get("devices.registration"),
            features.get("devices.registration") == "available",
        )
        s.check("live snapshot available", features.get("live.snapshot"), features.get("live.snapshot") == "available")
        s.check(
            "battery voltage not available on the as-built board",
            features.get("device.battery_voltage"),
            features.get("device.battery_voltage") not in (None, "available"),
        )
        steps.append(s)

        s = Step("discovery", "a scan lists only AURALIS advertisers; a foreign advertiser is counted, never listed")
        transport.others = [DiscoveredPeer("foreign-1", "Some headset", -60)]
        candidates = await scan(admin)
        s.check("advertisers in range", len(transport.wearables) + len(transport.others), True)
        s.check("candidates listed", len(candidates), len(candidates) == 2)
        names = sorted({c["advertised_name"] for c in candidates})
        s.check("advertised names", names, names == ["Auralis"])
        steps.append(s)

        s = Step("registration", "registration with an Idempotency-Key, an identical replay and a reused key")
        body = {"candidate_id": candidates[0]["candidate_id"], "display_name": "Left wrist"}
        first = await admin.write("POST", "/devices", key="demo-registration-0001", json=body)
        replay = await admin.write("POST", "/devices", key="demo-registration-0001", json=body)
        other = await admin.write(
            "POST", "/devices", key="demo-registration-0001", json={"candidate_id": candidates[1]["candidate_id"]}
        )
        dev = first.json().get("device_id", "")
        s.check("created", first.status_code, first.status_code == 201)
        s.check("Location", first.headers.get("location"), first.headers.get("location") == f"{API}/devices/{dev}")
        s.check(
            "replay returns the same device",
            [replay.status_code, replay.json().get("device_id") == dev],
            replay.status_code == 201 and replay.json().get("device_id") == dev,
        )
        s.check(
            "same key, other body",
            [other.status_code, code_of(other)],
            (other.status_code, code_of(other)) == (422, "idempotency_key_reused"),
        )
        forbidden = await viewer.write("POST", "/devices", json={"candidate_id": candidates[1]["candidate_id"]})
        s.check("viewer may not register", [forbidden.status_code, code_of(forbidden)], forbidden.status_code == 403)
        second = await admin.write(
            "POST", "/devices", key="demo-registration-0002", json={"candidate_id": candidates[1]["candidate_id"]}
        )
        dev2 = second.json().get("device_id", "")
        s.check("second device", second.status_code, second.status_code == 201)
        s.check("streaming", await wait_state(admin, dev, "streaming"), True)
        steps.append(s)

        s = Step("listing and detail", "two pages of one device each, then the detail and a rename")
        page1 = (await admin.get("/devices", params={"limit": 1})).json()
        cursor = page1["page"]["next_cursor"]
        secrets.add(cursor)
        page2 = (await admin.get("/devices", params={"limit": 1, "cursor": cursor})).json()
        ids = [x["device_id"] for x in page1["items"] + page2["items"]]
        s.check(
            "pages",
            [len(page1["items"]), page1["page"]["has_more"], len(page2["items"]), page2["page"]["has_more"]],
            (len(page1["items"]), page1["page"]["has_more"], len(page2["items"]), page2["page"]["has_more"])
            == (1, True, 1, False),
        )
        s.check("both devices, once each", sorted(ids) == sorted([dev, dev2]), sorted(ids) == sorted([dev, dev2]))
        detail = (await admin.get(f"/devices/{dev}")).json()
        s.check(
            "detail",
            [detail["display_name"], detail["revoked"]],
            (detail["display_name"], detail["revoked"]) == ("Left wrist", False),
        )
        renamed = await admin.write("PATCH", f"/devices/{dev}", json={"display_name": "Cafe\u0301 wrist"})
        s.check(
            "rename normalised",
            renamed.json().get("display_name"),
            renamed.json().get("display_name") == "Caf\u00e9 wrist",
        )
        steps.append(s)

        s = Step("views", "capabilities, compatibility and health of the as-built P4 board")
        transport.emit("syn-1", 2)  # two windows: one status record
        live = await wait_seq(admin, dev, 1)
        cap = (await admin.get(f"/devices/{dev}/capabilities")).json()
        comp = (await admin.get(f"/devices/{dev}/compatibility")).json()
        health = (await admin.get(f"/devices/{dev}/status")).json()
        s.check(
            "capabilities",
            [cap["negotiated"], "battery_voltage" in cap["supported_by_gateway"]],
            cap["negotiated"] is False and "battery_voltage" not in cap["supported_by_gateway"],
        )
        s.check(
            "compatibility",
            [comp["verdict"], comp["data_origin"]],
            (comp["verdict"], comp["data_origin"]) == ("compatible", "simulated"),
        )
        s.check("battery value", health["battery_mv_uncalibrated"], health["battery_mv_uncalibrated"] is None)
        s.check("health freshness", health["freshness"], health["freshness"] == "current")
        steps.append(s)

        s = Step("live", "current values; stale after the link is lost; the loss recorded; current again")
        s.check(
            "current",
            [live["inference_freshness"], live["status_freshness"]],
            (live["inference_freshness"], live["status_freshness"]) == ("current", "current"),
        )
        busy = (await admin.write("POST", f"/devices/{dev}/connection-attempts")).json()
        s.check(
            "connection request while streaming",
            [busy["accepted"], busy["reason"]],
            (busy["accepted"], busy["reason"]) == (False, "busy"),
        )
        transport.faults["syn-1"].connect_failures = 1  # the first reconnection attempt fails, the next succeeds
        transport.active["syn-1"].drop_link()
        transport.emit("syn-1", 3)  # produced while disconnected: lost (the device does not buffer)
        stale = (await admin.get(f"/devices/{dev}/live")).json()
        s.check(
            "stale after the link is lost",
            [stale["connection_state"], stale["inference_freshness"], stale["inference"]["device_seq"]],
            stale["inference_freshness"] == "stale" and stale["inference"]["device_seq"] == 1,
        )
        attempt = (await admin.write("POST", f"/devices/{dev}/connection-attempts")).json()
        s.check(
            "a manual request does not bypass the reconnect policy",
            [attempt["accepted"], attempt["reason"]],
            attempt["accepted"] is False and attempt["reason"] in ("reconnect_scheduled", "busy"),
        )
        s.check("reconnected by the gateway's policy", await wait_state(admin, dev, "streaming", timeout=30), True)
        transport.emit("syn-1", 1)
        after = await wait_seq(admin, dev, 5)
        s.check(
            "current again, sequence continues after the loss",
            [after["inference_freshness"], after["inference"]["device_seq"]],
            after["inference_freshness"] == "current",
        )
        reader = app.state.runtime.telemetry.store.reader()
        gaps = reader.device_gaps(dev)
        s.check(
            "the loss is recorded as a gap",
            [{k: g.get(k) for k in ("kind", "missing_count", "count") if k in g} for g in gaps],
            len(gaps) >= 1,
        )
        steps.append(s)

        s = Step("revocation", "revocation with an idempotent replay, then the operations it refuses")
        refused = await viewer.write("POST", f"/devices/{dev2}/revocation", key="demo-revocation-0001")
        s.check("viewer may not revoke", refused.status_code, refused.status_code == 403)
        r1 = await admin.write("POST", f"/devices/{dev2}/revocation", key="demo-revocation-0002")
        r2 = await admin.write("POST", f"/devices/{dev2}/revocation", key="demo-revocation-0002")
        s.check(
            "revoked and disconnected",
            [r1.status_code, r1.json().get("revoked"), r1.json().get("connection_state")],
            (r1.status_code, r1.json().get("revoked"), r1.json().get("connection_state"))
            == (200, True, "disconnected"),
        )
        s.check("replay", [r2.status_code, r2.json() == r1.json()], r2.status_code == 200 and r2.json() == r1.json())
        s.check("no connection left", "syn-2" in transport.active, "syn-2" not in transport.active)
        conn = await admin.write("POST", f"/devices/{dev2}/connection-attempts")
        s.check(
            "connection request refused",
            [conn.status_code, code_of(conn)],
            (conn.status_code, code_of(conn)) == (409, "device_revoked"),
        )
        candidates = await scan(admin)
        again = [c for c in candidates if c["already_registered_device_id"] == dev2]
        reg = await admin.write("POST", "/devices", json={"candidate_id": again[0]["candidate_id"]}) if again else None
        s.check(
            "registration again refused",
            None if reg is None else [reg.status_code, code_of(reg)],
            reg is not None and (reg.status_code, code_of(reg)) == (409, "device_revoked"),
        )
        kept |= {"dev": dev, "dev2": dev2, "connects": transport.connects}
        steps.append(s)
    s = Step("shutdown (first run)", "the server stops with open connections and nothing unfinished")
    unfinished = app.state.runtime.unfinished_at_shutdown
    s.check("unfinished at shutdown", unfinished, unfinished == [])
    s.check("connections closed", sorted(transport.active), transport.active == {})
    steps.append(s)
    return kept


# --------------------------------------------------------------------------------------------- second run
async def second_run(
    store: Path,
    transport: AdvertisingTransport,
    secrets: Secrets,
    log: io.StringIO,
    steps: list[Step],
    *,
    kept: dict[str, Any],
) -> None:
    console = Console()
    async with served(store, transport, console, log) as (client, app):
        s = Step("restart", "the same encrypted store: client, registrations and revocation persist")
        client.cookies.set(REFRESH_COOKIE, kept["refresh_cookie"], domain="127.0.0.1", path="/api/v1/auth/session")
        r = await client.post(f"{API}/auth/session/refresh", headers=BROWSER)
        s.check("refresh after the restart", r.status_code, r.status_code == 200)
        admin = Driver(client, secrets)
        admin.access = r.json().get("access_token", "")
        secrets.add(admin.access, r.cookies.get(REFRESH_COOKIE))
        listed = {x["device_id"]: x for x in (await admin.get("/devices")).json()["items"]}
        s.check(
            "both registrations kept",
            sorted(listed) == sorted([kept["dev"], kept["dev2"]]),
            sorted(listed) == sorted([kept["dev"], kept["dev2"]]),
        )
        s.check(
            "rename kept",
            listed.get(kept["dev"], {}).get("display_name"),
            listed.get(kept["dev"], {}).get("display_name") == "Caf\u00e9 wrist",
        )
        s.check(
            "revocation kept",
            listed.get(kept["dev2"], {}).get("revoked"),
            listed.get(kept["dev2"], {}).get("revoked") is True,
        )
        live = (await admin.get(f"/devices/{kept['dev']}/live")).json()
        s.check(
            "nothing reconnects automatically", live["connection_state"], live["connection_state"] == "disconnected"
        )
        s.check(
            "a value from the previous run is never current",
            live["inference_freshness"],
            live["inference_freshness"] != "current",
        )
        attempt = (await admin.write("POST", f"/devices/{kept['dev']}/connection-attempts")).json()
        s.check("connection requested", [attempt["accepted"], attempt["reason"]], attempt["accepted"] is True)
        await wait_state(admin, kept["dev"], "streaming")
        transport.emit("syn-1", 1)
        current = await wait_seq(admin, kept["dev"], 6)
        s.check(
            "current again in the new run", current["inference_freshness"], current["inference_freshness"] == "current"
        )
        await asyncio.sleep(0.5)
        s.check("the revoked device was not reconnected", "syn-2" in transport.active, "syn-2" not in transport.active)
        steps.append(s)

        s = Step("logout", "logout ends the client; its credential is refused afterwards")
        out = await client.post(f"{API}/auth/session/logout", headers=BROWSER)
        s.check("logout", out.status_code, out.status_code == 204)
        after = await admin.get("/devices")
        s.check("access refused after logout", after.status_code, after.status_code == 401)
        steps.append(s)
    s = Step("shutdown (second run)", "clean shutdown")
    s.check(
        "unfinished at shutdown",
        app.state.runtime.unfinished_at_shutdown,
        app.state.runtime.unfinished_at_shutdown == [],
    )
    steps.append(s)


async def demo(root: Path) -> dict[str, Any]:
    transport = AdvertisingTransport()
    transport.add("syn-1")
    transport.add("syn-2")
    secrets = Secrets()
    log = io.StringIO()
    steps: list[Step] = []
    kept = await first_run(root / "store", transport, secrets, log, steps)
    await second_run(root / "store", transport, secrets, log, steps, kept=kept)
    text = log.getvalue()
    s = Step("logs", "no credential, enrolment code, cursor or idempotency key in the logs of either run")
    s.check(
        "log lines (positive control: the device events are logged)",
        len(text.splitlines()),
        '"device.registered"' in text and '"device.revoked"' in text,
    )
    s.check("search positive control: the registered device id is found", kept["dev"] in text, kept["dev"] in text)
    leaked = sorted(v[:6] + "..." for v in secrets.values if v in text)
    s.check("secret values searched", len(secrets.values), len(secrets.values) >= 10)
    s.check("secret values found in the logs", leaked, leaked == [])
    s.check("physical BLE library imported", "bleak" in sys.modules, "bleak" not in sys.modules)
    steps.append(s)
    return {
        "evidence": EVIDENCE_LABEL,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "steps": [{"step": x.name, "what": x.what, "passed": x.passed, "checks": x.checks} for x in steps],
        "passed": all(x.passed for x in steps),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="keep the encrypted demo store and print its location")
    args = parser.parse_args(argv)
    root = Path(tempfile.mkdtemp(prefix="auralis-device-demo-"))
    try:
        report = asyncio.run(demo(root))
    finally:
        if args.keep:
            print(f"demo store kept in {root}", file=sys.stderr)
        else:
            shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(report, indent=1))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
