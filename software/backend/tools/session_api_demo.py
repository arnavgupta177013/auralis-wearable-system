"""Loopback demonstration of the session history and annotation API, without a wearable.

    .venv\\Scripts\\python.exe tools\\session_api_demo.py            # run, print the JSON report
    .venv\\Scripts\\python.exe tools\\session_api_demo.py --keep     # keep the encrypted demo store

The application is the real one, served by Uvicorn on 127.0.0.1 with the configuration, rate limits, console enrolment
and encrypted store that ``serve`` uses (see ``device_api_demo.py``, whose driver this tool shares). Two substitutions
are made in code; no setting, route or flag selects either: the BLE transport is the test suite's scripted synthetic
wearables (SIMULATED origin), and one step narrows what the authenticated client may access, because the local
identity of this release has access to every device. Nothing here is evidence about radio, power, hardware or
physiology.

It follows one workflow: enrol, register two synthetic wearables, record a history with a lost link, list sessions,
read one, its inference windows, status records, events and gaps, add an annotation, repeat the request, count the
stored annotations, restart on the same store, read the same history and annotation again, and lose access: by scope,
by restriction, by revoking the device and by logging out. Each check is listed with its observed value; the exit
status is 0 only if all pass. Credentials, codes, cursors, keys and annotation text are never printed; the logs of
both runs are searched for them.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

import httpx2 as httpx

from _devices import AdvertisingTransport
from _synthetic import SyntheticWearable
from auralis_backend.api.auth import REFRESH_COOKIE
from auralis_backend.auth.policy import ResourceAccess
from device_api_demo import (
    API,
    BROWSER,
    EVIDENCE_LABEL,
    Console,
    Driver,
    Secrets,
    Step,
    code_of,
    scan,
    served,
    wait_seq,
    wait_state,
)

NOTE = {"occurred_at": None, "category": "activity", "text": "Demonstration note: walked upstairs \u2013 \u6b69\u304f"}
KEY = "demo-annotation-0001"
SIM = {"origin": "simulated"}


async def walk(d: Driver, path: str, limit: int, **params: Any) -> tuple[list[dict[str, Any]], int]:
    """Every item of a list and the number of pages."""
    items: list[dict[str, Any]] = []
    pages = 0
    cursor = None
    while True:
        r = await d.get(path, params={"limit": limit, **params, **({"cursor": cursor} if cursor else {})})
        if r.status_code != 200:
            raise RuntimeError(f"{path}: {r.status_code}")
        items += r.json()["items"]
        pages += 1
        cursor = r.json()["page"]["next_cursor"]
        d.secrets.add(cursor)
        if cursor is None:
            return items, pages


async def history(d: Driver, sid: str) -> dict[str, Any]:
    """Everything the API serves for one session."""
    out: dict[str, Any] = {"session": (await d.get(f"/sessions/{sid}")).json()}
    for child in ("inferences", "device-status", "events", "gaps", "annotations"):
        out[child] = (await walk(d, f"/sessions/{sid}/{child}", 200))[0]
    return out


def stored(app: Any, table: str) -> int:
    with app.state.runtime.sessions.repo.snapshot() as conn:
        return int(conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one())  # noqa: S608  # nosec B608


def answer(r: httpx.Response) -> list[Any]:
    return [r.status_code, code_of(r)]


async def record(d: Driver, transport: AdvertisingTransport) -> list[str]:
    """Register both wearables and let them produce a history; the link of the first is lost for three windows."""
    ids = []
    for i, candidate in enumerate(await scan(d)):
        r = await d.write("POST", "/devices", key=f"demo-registration-{i:04d}", json=candidate_body(candidate))
        ids.append(str(r.json()["device_id"]))
        await wait_state(d, ids[-1], "streaming")
    transport.emit("syn-1", 12)
    await wait_seq(d, ids[0], 11)
    transport.active["syn-1"].drop_link()
    transport.emit("syn-1", 3)  # produced without a link: the device counts them and does not buffer
    await wait_state(d, ids[0], "streaming")
    transport.emit("syn-1", 4)
    await wait_seq(d, ids[0], 18)
    transport.emit("syn-2", 5)
    await wait_seq(d, ids[1], 4)
    return ids


def candidate_body(candidate: dict[str, Any]) -> dict[str, Any]:
    return {"candidate_id": candidate["candidate_id"], "display_name": "Synthetic wearable"}


async def first_run(  # noqa: PLR0915 - one workflow, in the order a frontend follows it
    store: Path, transport: AdvertisingTransport, secrets: Secrets, log: io.StringIO, steps: list[Step]
) -> dict[str, Any]:
    console = Console()
    async with served(store, transport, console, log) as (client, app):
        s = Step("1 start", "the served application on a temporary encrypted store")
        ready = {c["name"]: c for c in (await client.get("/health/ready")).json()["components"]}
        s.check("session_history", ready["session_history"]["status"], ready["session_history"]["status"] == "ready")
        steps.append(s)

        s = Step("2 credentials", "an administrator and a viewer who may only read")
        admin, viewer = Driver(client, secrets), Driver(client, secrets)
        r = await admin.enrol(console, "Demo administrator", ["read", "write", "admin"])
        cookie = r.cookies.get(REFRESH_COOKIE)
        client.cookies.clear()
        v = await viewer.enrol(console, "Demo viewer", ["read"])
        client.cookies.clear()
        s.check("enrolled", [r.status_code, v.status_code], (r.status_code, v.status_code) == (201, 201))
        consent = await admin.decide("local_storage")
        s.check("consent to local storage", consent.status_code, consent.status_code == 201)
        anonymous = await client.get(f"{API}/sessions")
        s.check("anonymous request", answer(anonymous), anonymous.status_code == 401)
        steps.append(s)

        s = Step("3 history", "two synthetic wearables stream; the first loses its link for three windows")
        devices = await record(admin, transport)
        s.check("devices", len(devices), len(devices) == 2)
        steps.append(s)

        s = Step("4 list", "sessions, one per page; simulated ones only when asked for")
        live = (await admin.get("/sessions")).json()["items"]
        s.check("default list (device_live)", len(live), live == [])
        sessions, pages = await walk(admin, "/sessions", 1, **SIM)
        s.check("sessions, pages", [len(sessions), pages], (len(sessions), pages) == (2, 2))
        (mine,) = [x for x in sessions if x["device_id"] == devices[0]]
        (other,) = [x for x in sessions if x["device_id"] == devices[1]]
        steps.append(s)

        sid = mine["session_id"]
        s = Step("5 detail", "one session across the reconnection, with its coverage")
        detail = (await admin.get(f"/sessions/{sid}")).json()
        c = detail["coverage"]
        s.check(
            "connections, open", [detail["connections"], detail["open"]], detail["connections"] == 2 and detail["open"]
        )
        observed = [c["windows"]["observed"], c["missing_windows_reported"], c["expected_windows"]]
        s.check("observed, reported missing, expected", observed, observed == [16, 3, 19])
        steps.append(s)

        s = Step("6 inferences", "windows in device order, in pages of 5")
        windows, pages = await walk(admin, f"/sessions/{sid}/inferences", 5)
        seqs = [w["window"]["device_seq"] for w in windows]
        s.check("sequence numbers, pages", [seqs, pages], (seqs, pages) == ([*range(12), *range(15, 19)], 4))
        none, _ = await walk(admin, f"/sessions/{sid}/inferences", 200, state="withheld")
        s.check("withheld windows", len(none), none == [])
        steps.append(s)

        s = Step("7 status", "status records in device time order")
        records, _ = await walk(admin, f"/sessions/{sid}/device-status", 200)
        built = [x["provenance"]["device_built_ms"] for x in records]
        s.check("records, ordered", [len(built), built == sorted(built)], len(built) > 0 and built == sorted(built))
        steps.append(s)

        s = Step("8 events", "device events, filtered by kind")
        events, _ = await walk(admin, f"/sessions/{sid}/events", 200)
        buttons, _ = await walk(admin, f"/sessions/{sid}/events", 200, kind="button")
        s.check("events, button events", [len(events), len(buttons)], len(events) > 0 and buttons == events)
        steps.append(s)

        s = Step("9 gaps", "the loss as the device reported it; nothing is filled in")
        gaps, _ = await walk(admin, f"/sessions/{sid}/gaps", 200)
        missed = [
            [g["records_missing"], g["first_missing_seq"]]
            for g in gaps
            if g["kind"] == "device_reported_missed" and g["record_type"] == "inference"
        ]
        s.check("missed windows, position", missed, missed == [[3, None]])
        s.check("kinds", sorted({g["kind"] for g in gaps}), "disconnected_interval" in {g["kind"] for g in gaps})
        steps.append(s)

        path = f"/sessions/{sid}/annotations"
        secrets.add(NOTE["text"])
        s = Step("10 annotate", "an annotation with an idempotency key; the viewer may not add one")
        first = await admin.write("POST", path, key=KEY, json=NOTE)
        s.check("created", first.status_code, first.status_code == 201)
        s.check("text kept as sent", first.json()["text"] == NOTE["text"], first.json()["text"] == NOTE["text"])
        refused = await viewer.write("POST", path, json=NOTE)
        s.check("viewer", answer(refused), refused.status_code == 403)
        steps.append(s)

        s = Step("11 replay", "the same request again, and the key with other content")
        again = await admin.write("POST", path, key=KEY, json=NOTE)
        same = again.json() == first.json()
        s.check("replay: status, same annotation", [again.status_code, same], again.status_code == 201 and same)
        reused = await admin.write("POST", path, key=KEY, json=NOTE | {"category": "note"})
        s.check("other content", answer(reused), answer(reused) == [422, "idempotency_key_reused"])
        steps.append(s)

        s = Step("12 one annotation", "exactly one is stored")
        listed, _ = await walk(admin, path, 200)
        rows = stored(app, "user_annotations")
        s.check("listed, stored", [len(listed), rows], (len(listed), rows) == (1, 1))
        steps.append(s)
        kept = {
            "cookie": cookie,
            "sid": sid,
            "other": other["session_id"],
            "devices": devices,
            "history": await history(admin, sid),
            "annotation": first.json(),
        }
    s = Step("13 stop", "clean shutdown before the restart")
    unfinished = app.state.runtime.unfinished_at_shutdown
    s.check("unfinished", unfinished, unfinished == [])
    steps.append(s)
    return kept


async def second_run(
    store: Path,
    transport: AdvertisingTransport,
    secrets: Secrets,
    log: io.StringIO,
    steps: list[Step],
    *,
    kept: dict[str, Any],
) -> None:
    async with served(store, transport, Console(), log) as (client, app):
        s = Step("14 after the restart", "the same client reads the same history and annotation")
        client.cookies.set(REFRESH_COOKIE, kept["cookie"], domain="127.0.0.1", path="/api/v1/auth/session")
        r = await client.post(f"{API}/auth/session/refresh", headers=BROWSER)
        admin = Driver(client, secrets)
        admin.access = r.json().get("access_token", "")
        secrets.add(admin.access, r.cookies.get(REFRESH_COOKIE))
        sid, other = kept["sid"], kept["other"]
        now = await history(admin, sid)
        s.check(
            "identical lists",
            {k: len(v) for k, v in now.items() if isinstance(v, list)},
            all(now[k] == kept["history"][k] for k in now),
        )
        again = await admin.write("POST", f"/sessions/{sid}/annotations", key=KEY, json=NOTE)
        same = again.json() == kept["annotation"]
        s.check("the retry still replays", [again.status_code, same], again.status_code == 201 and same)
        steps.append(s)

        s = Step("15 restricted client", "a client that may access only the second device (substituted access)")
        auth = app.state.runtime.auth
        original = auth.authenticate
        access = ResourceAccess(devices=frozenset({kept["devices"][1]}))
        auth.authenticate = lambda token: replace(original(token), access=access)
        try:
            visible = [x["session_id"] for x in (await walk(admin, "/sessions", 50, **SIM))[0]]
            hidden = await admin.get(f"/sessions/{sid}")
            unknown = await admin.get("/sessions/ses_" + "0" * 24)
            retry = await admin.write("POST", f"/sessions/{sid}/annotations", key=KEY, json=NOTE)
        finally:
            auth.authenticate = original
        s.check("only its session is listed", len(visible), visible == [other])
        s.check("another session", answer(hidden), answer(hidden) == answer(unknown) == [404, "session_not_found"])
        s.check("a replay of an earlier request", answer(retry), answer(retry) == [404, "session_not_found"])
        steps.append(s)

        s = Step("16 access changes", "the device is revoked, then the client logs out")
        r = await admin.write("POST", f"/devices/{kept['devices'][0]}/revocation")
        detail = await admin.get(f"/sessions/{sid}")
        s.check(
            "revoked device: history readable, session not open",
            [r.status_code, detail.status_code, detail.json().get("open")],
            (r.status_code, detail.status_code, detail.json().get("open")) == (200, 200, False),
        )
        out = await client.post(f"{API}/auth/session/logout", headers=BROWSER)
        after = await admin.get(f"/sessions/{sid}")
        s.check("after logout", [out.status_code, *answer(after)], after.status_code == 401)
        rows = stored(app, "user_annotations")
        s.check("annotations stored", rows, rows == 1)
        steps.append(s)


async def demo(root: Path) -> dict[str, Any]:
    transport = AdvertisingTransport()
    transport.add("syn-1", SyntheticWearable(event_every=4))
    transport.add("syn-2")
    secrets, log = Secrets(), io.StringIO()
    steps: list[Step] = []
    kept = await first_run(root / "store", transport, secrets, log, steps)
    await second_run(root / "store", transport, secrets, log, steps, kept=kept)
    text = log.getvalue()
    s = Step("logs", "no credential, code, cursor, key or annotation text in the logs of either run")
    found = '"annotation.created"' in text and "session.access_denied" in text
    s.check("positive control: the operations are logged", len(text.splitlines()), found)
    s.check("values searched", len(secrets.values), len(secrets.values) >= 10)
    leaked = sum(v in text for v in secrets.values)
    s.check("values found", leaked, leaked == 0)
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
    root = Path(tempfile.mkdtemp(prefix="auralis-session-demo-"))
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
