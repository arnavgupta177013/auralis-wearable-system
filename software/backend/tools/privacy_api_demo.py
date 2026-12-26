"""Loopback demonstration of consent, the privacy summary and retention, without a wearable.

    .venv\\Scripts\\python.exe tools\\privacy_api_demo.py            # run, print the JSON report

The application is the real one, served by Uvicorn on 127.0.0.1 with the configuration, rate limits, console enrolment
and encrypted store that ``serve`` uses (see ``device_api_demo.py``, whose driver this tool shares). Every decision is
made through the authenticated operations, as an application would send it for its user; the user, the wearables and
the recordings are synthetic. The store is a new one in a temporary directory, and nothing else is deleted.

The application runs five times on that store: a new installation up to the retention setting; the withdrawals; a
restart and a new consent; the expiry of old recordings; and a backup that was made while everything was granted,
restored with the operator's command.

Two things are done outside the interface, and named where they happen. Old recordings are written to the store while
the gateway is stopped, under the consent then in force, because nothing can be recorded in the past through it. And the
hourly retention job is run by hand instead of waiting for it.

Each check is listed with its observed value; the exit status is 0 only if all pass. Credentials are never printed, and
the logs are searched for them.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from _analytics import guide_history
from _devices import AdvertisingTransport
from auralis_backend import cli_storage
from auralis_backend.api.auth import REFRESH_COOKIE
from auralis_backend.persistence.store import StorageConfig, TelemetryStore
from auralis_backend.security.keys import DpapiProtector
from auralis_backend.settings import Settings
from device_api_demo import (
    API,
    BROWSER,
    ENTROPY,
    EVIDENCE_LABEL,
    Console,
    Driver,
    Secrets,
    Step,
    scan,
    served,
    wait_seq,
    wait_state,
)
from session_api_demo import answer, candidate_body, stored

REQUIRED = [403, "consent_required"]
HELD = ("records", "gaps", "recording_sessions", "user_annotations")


@dataclass
class Demo:
    store: Path
    transport: AdvertisingTransport = field(default_factory=AdvertisingTransport)
    secrets: Secrets = field(default_factory=Secrets)
    log: io.StringIO = field(default_factory=io.StringIO)
    steps: list[Step] = field(default_factory=list)
    unfinished: list[list[str]] = field(default_factory=list)
    cookie: str | None = None

    def step(self, name: str, what: str) -> Step:
        self.steps.append(s := Step(name, what))
        return s

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[tuple[Driver, Any, Any]]:
        """One run of the application, and its administrator: enrolled once, afterwards with a renewed credential."""
        console = Console()
        async with served(self.store, self.transport, console, self.log) as (client, app):
            d = Driver(client, self.secrets)
            if self.cookie is not None:
                client.cookies.set(REFRESH_COOKIE, self.cookie, domain="127.0.0.1", path="/api/v1/auth/session")
                r = await client.post(f"{API}/auth/session/refresh", headers=BROWSER)
                d.access = r.json()["access_token"]
                self.secrets.add(d.access)
            else:
                r = await d.enrol(console, "Demo administrator", ["read", "write", "admin"])
            self.cookie = r.cookies.get(REFRESH_COOKIE)
            self.secrets.add(self.cookie)
            client.cookies.clear()
            yield d, app, console
        self.unfinished.append(app.state.runtime.unfinished_at_shutdown)

    def operator(self, command: str, **args: Any) -> dict[str, Any]:
        """A storage command, as an operator gives it while the gateway is stopped."""
        settings = Settings(storage_enabled=True, storage_dir=self.store)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_storage.run_storage_command(
                command, settings, argparse.Namespace(**args), protector=DpapiProtector(entropy=ENTROPY)
            )
        if code != 0:
            raise RuntimeError(f"{command}: exit {code}")
        result: dict[str, Any] = json.loads(out.getvalue())
        return result


async def states(d: Driver) -> dict[str, str]:
    return {c["purpose"]: c["status"] for c in (await d.get("/consents")).json()}


async def trend(d: Driver, device: str, **params: str) -> Any:
    now = datetime.now(UTC)
    span = {
        "from": f"{now - timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}",
        "to": f"{now + timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}",
    }
    return await d.get("/analytics/trends", params={"device_id": device, **span, **params})


def observed(r: Any) -> int:
    return sum(b["windows"]["observed"] for b in r.json())


async def installation(  # noqa: PLR0915 - one workflow, in the order a frontend follows it
    demo: Demo, ids: dict[str, str]
) -> None:
    async with demo.running() as (d, app, console):
        s = demo.step("1 initial state", "a new installation: nobody was asked, nothing is held")
        listed = (await d.get("/consents")).json()
        got = [[c["purpose"], c["status"], c["changed_at"]] for c in listed]
        s.check("consents", got, got == [[p, "not_asked", None] for p in ("local_storage", "analytics", "export")])
        empty = (await d.get("/privacy")).json()
        counts = [empty[k] for k in ("devices", "sessions", "records", "oldest_record_at")]
        s.check("devices, sessions, records, oldest", counts, counts == [0, 0, 0, None])
        s.check("retention", empty["retention"], empty["retention"] == {"records_days": None, "logs_days": 14})
        candidate = (await scan(d))[0]
        device = (await d.write("POST", "/devices", json=candidate_body(candidate))).json()["device_id"]
        r = await d.write("POST", f"/devices/{device}/connection-attempts")
        s.check("a registered device is not connected", answer(r), answer(r) == REQUIRED)
        s.check("connections made", demo.transport.connects, demo.transport.connects == 0)

        s = demo.step("2 analytics without consent", "refused before the store is asked")
        r = await trend(d, device)
        s.check("get_trends", answer(r), answer(r) == REQUIRED)
        r = await d.get("/sessions/ses_" + "0" * 24 + "/analytics")
        s.check("get_session_analytics", answer(r), answer(r) == REQUIRED)

        s = demo.step("3 consent to local storage", "for the notice in force only")
        wrong = await d.write("POST", "/consents", json={"purpose": "local_storage", "policy_version": "anything"})
        s.check("another version", answer(wrong), answer(wrong) == [422, "request_validation_failed"])
        r = await d.decide("local_storage")
        s.check("grant", [r.status_code, r.json()["status"]], [r.status_code, r.json()["status"]] == [201, "granted"])
        now = await states(d)
        s.check("one purpose only", now, list(now.values()) == ["granted", "not_asked", "not_asked"])
        r = await trend(d, device)
        s.check("analytics stay refused", answer(r), answer(r) == REQUIRED)

        s = demo.step("4 consent to analytics", "repeating it changes nothing")
        first, again = await d.decide("analytics"), await d.decide("analytics")
        s.check("grant", first.status_code, first.status_code == 201)
        s.check("repeated: the same record", again.json() == first.json(), again.json() == first.json())

        s = demo.step("5 recording", "the synthetic wearable is connected and its windows are stored")
        r = await d.write("POST", f"/devices/{device}/connection-attempts")
        s.check("connection request", r.json()["accepted"], r.json()["accepted"] is True)
        await wait_state(d, device, "streaming")
        demo.transport.emit("syn-1", 12)
        await wait_seq(d, device, 11)
        items = (await d.get("/sessions", params={"device_id": device, "origin": "simulated"})).json()["items"]
        session = items[0]["session_id"]
        windows = (await d.get(f"/sessions/{session}/inferences")).json()["items"]
        s.check("windows in the history", len(windows), len(windows) == 12)
        note = {"occurred_at": None, "category": "note", "text": "Walked to the station"}
        r = await d.write("POST", f"/sessions/{session}/annotations", json=note)
        s.check("annotation", r.status_code, r.status_code == 201)

        s = demo.step("6 session analytics", "computed from what was stored")
        r = await d.get(f"/sessions/{session}/analytics")
        s.check("windows observed", r.json()["coverage"]["windows"], r.json()["coverage"]["windows"]["observed"] == 12)

        s = demo.step("7 trends of one origin", "simulated records appear only when they are named")
        unnamed, named = await trend(d, device), await trend(d, device, origin="simulated")
        s.check("device_live, the default", observed(unnamed), observed(unnamed) == 0)
        s.check("origin=simulated", observed(named), observed(named) == 12)

        s = demo.step("8 privacy summary", "compared with the rows of the store")
        held = (await d.get("/privacy")).json()
        counts = [held[k] for k in ("devices", "sessions", "records")]
        rows = [stored(app, t) for t in ("devices", "recording_sessions", "records")]
        s.check("devices, sessions, records", [counts, rows], counts == rows and counts[2] >= 12)
        s.check("encryption", held["encryption_at_rest"], held["encryption_at_rest"] == "application_encrypted")
        s.check(
            "consents", [c["status"] for c in held["consents"]], held["consents"] == (await d.get("/consents")).json()
        )

        s = demo.step("9 retention", "stored; nothing is deleted by it")
        viewer = Driver(d.c, demo.secrets)
        await viewer.enrol(console, "Demo viewer", ["read"])
        d.c.cookies.clear()
        r = await viewer.write("PUT", "/privacy/retention", json={"records_days": 1, "logs_days": 14})
        s.check("viewer", answer(r), answer(r) == [403, "forbidden"])
        r = await d.write("PUT", "/privacy/retention", json={"records_days": 0, "logs_days": 14})
        s.check("zero days", answer(r), answer(r) == [422, "request_validation_failed"])
        r = await d.write("PUT", "/privacy/retention", json={"records_days": 3650, "logs_days": 30})
        s.check("3650 days", r.json(), r.json() == {"records_days": 3650, "logs_days": 30})
        s.check("records", stored(app, "records"), stored(app, "records") == rows[2])
        ids |= {"device": device, "session": session}


async def withdrawals(demo: Demo, ids: dict[str, str]) -> None:
    device, session = ids["device"], ids["session"]
    async with demo.running() as (d, app, _):
        s = demo.step("10 withdrawal of analytics", "after a restart and a renewed credential, which change no consent")
        now = await states(d)
        s.check("before", now, list(now.values()) == ["granted", "granted", "not_asked"])
        r = await d.get(f"/sessions/{session}/analytics")
        s.check("analytics as served", r.status_code, r.status_code == 200)
        r = await d.decide("analytics", withdraw=True)
        got = [r.status_code, r.json()["status"]]
        s.check("withdrawal", got, got == [200, "withdrawn"])

        s = demo.step("11 analytics after it", "refused; the history stays readable")
        for name, r in (("summary", await d.get(f"/sessions/{session}/analytics")), ("trends", await trend(d, device))):
            s.check(name, answer(r), answer(r) == REQUIRED)
        r = await d.get(f"/sessions/{session}")
        s.check("get_session", r.status_code, r.status_code == 200)

        s = demo.step("12 withdrawal of local storage", "while a wearable is streaming")
        await d.write("POST", f"/devices/{device}/connection-attempts")
        await wait_state(d, device, "streaming")
        demo.transport.emit("syn-1", 3)
        await wait_seq(d, device, 14)
        r = await d.decide("local_storage", withdraw=True)
        got = [r.status_code, r.json()["status"]]
        s.check("withdrawal", got, got == [200, "withdrawn"])
        s.check("open connections", sorted(demo.transport.active), demo.transport.active == {})
        before = {t: stored(app, t) for t in HELD}
        s.check("stored data stay", before, before["records"] >= 15)

        s = demo.step("13 recording after it", "refused, and nothing more is stored")
        r = await d.write("POST", f"/devices/{device}/connection-attempts")
        s.check("connection", answer(r), answer(r) == REQUIRED)
        note = {"occurred_at": None, "category": "note", "text": "Not to be stored"}
        r = await d.write("POST", f"/sessions/{session}/annotations", json=note)
        s.check("annotation", answer(r), answer(r) == REQUIRED)
        demo.transport.emit("syn-1", 3)
        await asyncio.sleep(1.0)
        after = {t: stored(app, t) for t in HELD}
        s.check("rows", after, after == before)
        ids["rows"] = json.dumps(after)


async def restart(demo: Demo, ids: dict[str, str]) -> None:
    device = ids["device"]
    async with demo.running() as (d, app, _):
        s = demo.step("14 restart", "the third run on the same store")
        ready = {c["name"]: c for c in (await d.c.get("/health/ready")).json()["components"]}["privacy_management"]
        s.check("readiness", [ready["status"], ready["state"]], ready["state"] == "ready")

        s = demo.step("15 durable state", "decisions, settings and data as they were")
        now = await states(d)
        s.check("consents", now, list(now.values()) == ["withdrawn", "withdrawn", "not_asked"])
        kept = (await d.get("/privacy")).json()["retention"]
        s.check("retention", kept, kept == {"records_days": 3650, "logs_days": 30})
        rows = {t: stored(app, t) for t in HELD}
        s.check("rows", rows, rows == json.loads(ids["rows"]))
        r = await d.write("POST", f"/devices/{device}/connection-attempts")
        s.check("still no recording", answer(r), answer(r) == REQUIRED)

        s = demo.step("16 consent again", "both purposes; recording resumes when it is asked for")
        for purpose in ("local_storage", "analytics"):
            r = await d.decide(purpose)
            s.check(purpose, [r.status_code, r.json()["status"]], r.status_code == 201)
        s.check("nothing connects by itself", sorted(demo.transport.active), demo.transport.active == {})
        await d.write("POST", f"/devices/{device}/connection-attempts")
        await wait_state(d, device, "streaming")
        before = stored(app, "records")
        demo.transport.emit("syn-1", 2)
        await wait_seq(d, device, 19)
        s.check("recorded again", [before, stored(app, "records")], stored(app, "records") > before)
        r = await trend(d, device, origin="simulated")
        s.check("trends again", observed(r), r.status_code == 200 and observed(r) == 17)


def write_old_history(demo: Demo) -> dict[str, str]:
    """Recordings of 1 to 4 December 2026, under the consent in force."""
    store = TelemetryStore(StorageConfig(demo.store), DpapiProtector(entropy=ENTROPY))
    store.open()
    try:
        old: dict[str, str] = guide_history(store)
        return old
    finally:
        store.close()


async def expiry(demo: Demo, ids: dict[str, str]) -> None:
    old = write_old_history(demo)
    age = (datetime.now(UTC) - datetime(2026, 12, 4, 8, 0, tzinfo=UTC)).days
    async with demo.running() as (d, app, _):
        s = demo.step("17 expiry", "old synthetic recordings pass the limit; the job is run by hand, not by the hour")
        before = (await d.get("/privacy")).json()
        run = await app.state.runtime.retention.apply()
        s.check(
            "under the limit of 3650 days", [run.outcome, run.expired], (run.outcome, run.expired) == ("completed", 0)
        )
        await d.write("PUT", "/privacy/retention", json={"records_days": age - 1, "logs_days": 30})
        run = await app.state.runtime.retention.apply()
        s.check(f"under {age - 1} days", [run.outcome, run.expired, run.erased], (run.expired, run.erased) == (4, 4))
        r = await d.get(f"/sessions/{old['session']}")
        s.check("an old session", answer(r), answer(r) == [404, "session_not_found"])
        r = await d.get(f"/sessions/{ids['session']}")
        s.check("the recent one", r.status_code, r.status_code == 200)
        after = (await d.get("/privacy")).json()
        counts = [[x["sessions"], x["records"]] for x in (before, after)]
        s.check("sessions and records, before and after", counts, counts[0][0] - counts[1][0] == 4)
        s.check("the summary agrees with the store", stored(app, "records"), stored(app, "records") == after["records"])
        orphans = stored(app, "window_hours WHERE recording_session_pk NOT IN (SELECT id FROM recording_sessions)")
        s.check("hourly counts without a session", orphans, orphans == 0)
        await d.decide("analytics", withdraw=True)


async def restored(demo: Demo, ids: dict[str, str], backup: str) -> None:
    result = demo.operator("storage-restore", backup=backup)
    demo.cookie = None  # a restore ends every client
    async with demo.running() as (d, _, _console):
        s = demo.step("18 restore", "a backup made while storage and analytics were granted")
        s.check(
            "the command says what to renew", result.get("consents_to_renew"), bool(result.get("consents_to_renew"))
        )
        now = await states(d)
        s.check("no grant came back", now, list(now.values()) == ["not_asked"] * 3)
        r = await d.get(f"/sessions/{ids['session']}/analytics")
        s.check("analytics", answer(r), answer(r) == REQUIRED)
        body = (await d.get("/privacy")).json()
        s.check("recordings of the backup", body["records"], body["records"] >= 12)
        s.check("retention limit", body["retention"], body["retention"]["records_days"] is None)
        connects = demo.transport.connects
        await asyncio.sleep(0.5)
        s.check("connections made", demo.transport.connects - connects, demo.transport.connects == connects)


async def run(root: Path) -> dict[str, Any]:
    demo = Demo(root / "store")
    ids: dict[str, str] = {}
    demo.transport.add("syn-1")
    await installation(demo, ids)
    backup = demo.operator("storage-backup")["backup"]
    await withdrawals(demo, ids)
    await restart(demo, ids)
    await expiry(demo, ids)
    await restored(demo, ids, backup)
    text = demo.log.getvalue()
    s = demo.step("logs and shutdown", "no credential, notice or note in the logs; five clean stops")
    s.check("positive control: decisions are logged", True, "privacy.consent_changed" in text)
    leaked = sum(v in text for v in demo.secrets.values)
    s.check(
        "credentials searched, found", [len(demo.secrets.values), leaked], len(demo.secrets.values) > 5 and not leaked
    )
    s.check("the text of a note", "Walked" in text, "Walked" not in text and "Not to be stored" not in text)
    s.check("unfinished", demo.unfinished, demo.unfinished == [[]] * 5)
    s.check("physical BLE library imported", "bleak" in sys.modules, "bleak" not in sys.modules)
    return {
        "evidence": EVIDENCE_LABEL,
        "consent": "of a synthetic user, given and withdrawn through the authenticated operations",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "steps": [{"step": x.name, "what": x.what, "passed": x.passed, "checks": x.checks} for x in demo.steps],
        "passed": all(x.passed for x in demo.steps),
    }


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    root = Path(tempfile.mkdtemp(prefix="auralis-privacy-demo-"))
    try:
        report = asyncio.run(run(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
