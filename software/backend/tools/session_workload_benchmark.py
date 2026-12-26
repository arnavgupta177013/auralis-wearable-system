"""Representative workload: 30 days of synthetic history, continuous ingestion and a paced mix of requests.

    .venv\\Scripts\\python.exe tools\\session_workload_benchmark.py --populate --data DIR     # about an hour, once
    .venv\\Scripts\\python.exe tools\\session_workload_benchmark.py --data DIR --out report.json   # about 40 minutes

This is the workload of the REST criterion in backend-verification-strategy.md: one streaming device, five requests per
second, 60 % live snapshots, 20 % window pages of 200, 10 % analytics of a 24-hour session, 10 % other operations.
Analytics answer only with consent: a synthetic user gives it through the application before the first request, and the
records of the history are written under that user's consent to local storage.

``--populate`` writes the history through the session gate and the store's own writer, one record at a time as
ingestion does: one device, one boot per day (``--one-boot``: one for the whole time), one window per 5 s for 24 hours a
day, a lost window, a status record and an event every 5 minutes, a reconnection every 6 hours. One window in ten is
withheld, for one of several reasons; positive windows come in runs, about one in twenty. The records carry the origin
``device_live``, because trends count no other; it is a label of the simulated link. The measured run works on a copy.

The run is the real application, served by uvicorn on a loopback socket to clients in the same process, with the
production rate limits: synthetic devices (``--devices``) stream in real time, one window per 5 s each, through the
gateway and the shared writer. After a stretch without requests (the telemetry baseline) and a warm-up of one minute,
requests start at a fixed rate whatever the answers take (open loop), spread over four clients, which renew their
credentials as a browser does. The latency of a request is measured twice: around the application (server side) and by
the client from the moment it is sent; the delay of the sender itself is reported apart.

Everything is synthetic; no figure here describes a radio, a device or a production deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import json
import random
import shutil
import socket
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "tests"))  # the synthetic recordings are test support, not part of the package

import httpx2 as httpx  # noqa: E402
import uvicorn  # noqa: E402
from sqlalchemy import event as sa_event  # noqa: E402

from _analytics import calibration, play  # noqa: E402
from _devices import AdvertisingTransport  # noqa: E402
from _sessions import T0, Recorder  # noqa: E402
from auralis_backend.__main__ import MAX_HEADER_BYTES  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from device_api_benchmark import (  # noqa: E402
    API,
    BROWSER,
    DEVICE_LIMITS,
    ENTROPY,
    Bench,
    Resources,
    WriterProbe,
    application,
    environment,
    need,
    register_all,
    stats,
    streaming,
    wait_for,
    wearables,
)
from ingestion_benchmark import STEP_S, memory_mb  # noqa: E402
from session_api_benchmark import EVIDENCE_LABEL, Stream, readers  # noqa: E402

DAYS = 30
STEPS_PER_BATCH = 60  # five minutes
BATCHES_PER_DAY = 288
BATCHES_PER_CONNECTION = 72
PAGES_PER_WALK = 16
POSITIVE_RUN_SHARE = 0.2  # of the five-minute stretches
MEMORY_MINUTES = 5
CLIENTS = 4
RENEW_AFTER_S = 600.0
#: Requests of every hundred.
MIX: dict[str, int] = {
    "get_device_live": 60,
    "list_session_inferences": 20,
    "get_session_analytics": 10,
    "get_trends": 2,
    "get_session": 1,
    "list_sessions": 1,
    "list_session_status": 1,
    "list_session_events": 1,
    "list_session_gaps": 1,
    "list_session_annotations": 1,
    "create_session_annotation": 1,
    "list_devices": 1,
}
THRESHOLDS: dict[str, Any] = {
    "fixed_at": "2026-12-24T13:09:13Z",
    "W0_overall_p95_ms": {"max": 100.0, "status": "approved", "what": "p95 of all requests, server side"},
    "W1_route_p95_ms": {"max": 150.0, "status": "approved", "what": "p95 of every operation, server side"},
    "W1c_client_p95_ms": {"max": 100.0, "status": "approved", "what": "p95 of all requests, as the client sees it"},
    "W10_analytics_meaningful": {"max": 0, "status": "approved", "what": "analytics answers without valid windows"},
    "W2_no_errors": {"max": 0, "status": "approved", "what": "answers with another status than expected"},
    "W3_achieved_rate": {"min": 0.99, "status": "proposed", "what": "completed requests per second, of the target"},
    "W4_telemetry_complete": {"status": "approved", "what": "every emitted window stored once"},
    "W5_commit_p95_s": {"max": 1.0, "status": "approved", "what": "notification to commit during the requests, p95"},
    "W6_commit_max_s": {"max": 2.0, "status": "approved", "what": "notification to commit, maximum"},
    "W7_p95_increase_s": {"max": 0.05, "status": "proposed", "what": "increase of that p95 over the baseline"},
    "W8_peak_working_set_mb": {"max": 300.0, "status": "approved", "what": "peak working set"},
    "W11_memory_growth": {
        "max": 0.10,
        "status": "proposed",
        "what": "working set of the last five minutes over that of the first five after the warm-up",
    },
    "W9_concurrent_p95_ms_at_4": {"max": 150.0, "status": "proposed", "what": "p95 with 4 concurrent readers"},
}


# ------------------------------------------------------------------------------------------------- history
def five_minutes(rnd: random.Random) -> str:
    """Sixty device windows as a pattern of ``_analytics.play``: one lost, six withheld, now and then a positive run."""
    letters = ["N"] * (STEPS_PER_BATCH - 6) + [rnd.choice("Ww")] * 6
    if rnd.random() < POSITIVE_RUN_SHARE:
        start, length = rnd.randrange(STEPS_PER_BATCH - 6), rnd.randint(6, 24)
        letters[start : start + length] = ["P"] * len(letters[start : start + length])
    letters[27] = "x"
    return "".join(letters)


def populate(data: Path, days: int, *, one_boot: bool) -> None:
    store = TelemetryStore(StorageConfig(data / "store"), DpapiProtector(entropy=ENTROPY))
    store.open()
    store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
    began = time.perf_counter()
    sessions = []
    try:
        rnd = random.Random(20261224)  # noqa: S311  # nosec B311 - reproducible history
        midnight = (T0 - timedelta(days=9)).replace(hour=0, minute=0, second=0, microsecond=0)
        rec = Recorder(store, "history-1", origin="device_live", start=midnight)
        for day in range(days):
            rec.clock.now = midnight + timedelta(days=day)
            if day == 0 or not one_boot:
                rec.boot()
                calibration(play(rec, "RRRR"), "accepted")
                sessions.append(rec.session_id)
            for i in range(BATCHES_PER_DAY):
                rec.clock.now = midnight + timedelta(days=day, minutes=5 * i)
                play(rec, five_minutes(rnd), step_s=STEP_S).status().event()
                if (i + 1) % BATCHES_PER_CONNECTION == 0:
                    rec.disconnect().connect(disconnected_ms=0)
            calibration(rec, "rejected")
            if not one_boot:
                rec.disconnect()
            print(f"day {day + 1}/{days}  {time.perf_counter() - began:6.0f} s", flush=True)
        tables = ("devices", "recording_sessions", "records", "gaps", "connections", "change_log")
        with store.reader().snapshot() as conn:
            rows = {t: conn.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar_one() for t in tables}  # noqa: S608  # nosec B608
            kinds = conn.exec_driver_sql("SELECT record_type, count(*) FROM records GROUP BY 1").all()
        description = {
            "days": days,
            "sessions": sessions,
            "device": rec.device_id,
            "origin": "device_live (a label of the simulated link; nothing here came from a device)",
            "first_day": f"{midnight:%Y-%m-%d}",
            "hours_per_session": 24 * days if one_boot else 24,
            "window_cadence_s": 5,
            "rows": rows,
            "records_by_type": dict(tuple(k) for k in kinds),
        }
    finally:
        store.close()
    description |= {"database_bytes": store.database_bytes(), "written_in_s": round(time.perf_counter() - began)}
    (data / "dataset.json").write_text(json.dumps(description, indent=1), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ requests
class Client:
    """One enrolled browser client; renews its access credential before it expires."""

    def __init__(self, b: Bench) -> None:
        self.b = b
        self.renewals = 0
        self._renew_at = 0.0
        self._lock = asyncio.Lock()

    async def enrol(self) -> None:
        body = {"label": "Workload", "scopes": ["read", "write", "admin"]}
        need(await self.b.client.post(f"{API}/auth/enrolment-codes", json=body, headers=BROWSER), 202)
        code = {"code": self.b.console.code()}
        self._accept(need(await self.b.client.post(f"{API}/auth/enrolment", json=code, headers=BROWSER), 201))

    def _accept(self, r: httpx.Response) -> None:
        self.access, self.cookie = r.json()["access_token"], r.cookies["auralis_refresh"]
        self.b.client.cookies.clear()
        self._renew_at = time.monotonic() + RENEW_AFTER_S

    async def headers(self) -> dict[str, str]:
        async with self._lock:
            if time.monotonic() > self._renew_at:
                h = BROWSER | {"Cookie": f"auralis_refresh={self.cookie}"}
                self._accept(need(await self.b.client.post(f"{API}/auth/session/refresh", headers=h), 200))
                self.renewals += 1
        return {"Authorization": f"Bearer {self.access}"}


#: How far into an hour the cut ranges of the trends begin and end.
CUT_S = 2_000


class Requests:
    """The requests of the mix. Windows are read as a client pages through a session: 200 at a time, following the
    cursor, sixteen pages from the start of a session chosen at random, then another session."""

    def __init__(self, b: Bench, dataset: dict[str, Any], devices: list[str]) -> None:
        self.b, self.sessions, self.devices = b, dataset["sessions"], devices
        self.history = dataset["device"]
        self.first_day = datetime.fromisoformat(dataset["first_day"])
        self.without_windows = 0  # analytics answers that say nothing
        self.rnd = random.Random(20261224)  # noqa: S311  # nosec B311 - reproducible load
        self.keys = itertools.count()
        self.prefix = f"workload-{time.monotonic_ns()}"
        self.walks: dict[int, tuple[str, str | None, int]] = {}

    async def send(self, op: str, i: int, client: Client) -> tuple[int, bool, str]:
        """Returns the latency (without the renewal of a credential), whether the status was the expected one, and the
        identifier the server gave the request."""
        h = await client.headers()
        call, expected = self._call(op, i, h)
        t0 = time.perf_counter_ns()
        r = await call()
        elapsed = time.perf_counter_ns() - t0
        if op == "list_session_inferences" and r.status_code == expected:
            sid, _, page = self.walks[i % CLIENTS]
            following = r.json()["page"]["next_cursor"]
            self.walks[i % CLIENTS] = (
                (sid, following, page + 1) if following and page < PAGES_PER_WALK else ("", None, 0)
            )
        if op in ("get_session_analytics", "get_trends") and r.status_code == expected:
            self.without_windows += not self._meaningful(r.json())
        return elapsed, r.status_code == expected, r.headers["x-request-id"]

    @staticmethod
    def _meaningful(body: Any) -> bool:
        if isinstance(body, list):
            return sum(b["windows"]["valid"] for b in body) > 0 and any(b["positive_fraction_of_valid"] for b in body)
        return bool(body["coverage"]["windows"]["valid"] and body["alert_episodes"] and body["withheld_reasons"])

    def _call(self, op: str, i: int, h: dict[str, str]) -> tuple[Callable[[], Awaitable[httpx.Response]], int]:
        session = self.rnd.choice(self.sessions)
        below = f"/sessions/{session}"
        params: dict[str, Any] = {}
        if op == "create_session_annotation":
            body = {"occurred_at": None, "category": "note", "text": "Synthetic workload note " + "x" * 56}
            keyed = h | {"Idempotency-Key": f"{self.prefix}-{next(self.keys):08d}"}
            return lambda: self.b.client.post(f"{API}{below}/annotations", json=body, headers=keyed), 201
        if op == "list_session_inferences":
            sid, cursor, page = self.walks.get(i % CLIENTS, ("", None, 0))
            self.walks[i % CLIENTS] = (sid or session, cursor, page)
            below, params = f"/sessions/{sid or session}", {"limit": 200} | ({"cursor": cursor} if cursor else {})
        path = {
            "get_device_live": f"/devices/{self.devices[i % len(self.devices)]}/live",
            "list_session_inferences": f"{below}/inferences",
            "get_session_analytics": f"{below}/analytics",
            "get_trends": "/analytics/trends",
            "get_session": below,
            "list_sessions": "/sessions",
            "list_session_status": f"{below}/device-status",
            "list_session_events": f"{below}/events",
            "list_session_gaps": f"{below}/gaps",
            "list_session_annotations": f"{below}/annotations",
            "list_devices": "/devices",
        }[op]
        if op == "get_trends":
            params = self.trend(*self.rnd.choice((("hour", 7), ("day", 30))), self.rnd.choice((0, CUT_S)))
        return lambda: self.b.client.get(API + path, headers=h, params=params), 200

    def trend(self, bucket: str, days: int, cut_s: int = 0) -> dict[str, str]:
        """A range of whole hours, or one that begins and ends ``cut_s`` inside an hour, as "until now" does."""
        start = self.first_day + timedelta(seconds=cut_s)
        end = start + timedelta(days=days, hours=-1 if cut_s else 0)
        span = {"from": f"{start:%Y-%m-%dT%H:%M:%SZ}", "to": f"{end:%Y-%m-%dT%H:%M:%SZ}"}
        return {"device_id": self.history, "bucket": bucket} | span

    def schedule(self, n: int) -> list[str]:
        """The operations of ``n`` requests: exact shares in every hundred, in random order."""
        out: list[str] = []
        while len(out) < n:
            block = [op for op, share in MIX.items() for _ in range(share)]
            self.rnd.shuffle(block)
            out += block
        return out[:n]


class ServerSide:
    """Around the application: the time from the receipt of a request to the end of its answer, by request."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.elapsed: dict[str, int] = {}
        self.server: Any = None
        self.renew: Callable[[], Awaitable[None]]

    @property
    def connections(self) -> int:
        """How many connections the server holds open."""
        return len(self.server.server_state.connections)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        t0, name = time.perf_counter_ns(), ""

        async def noting(message: Any) -> None:
            nonlocal name
            if message["type"] == "http.response.start":
                name = dict(message["headers"])[b"x-request-id"].decode()
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                self.elapsed[name] = time.perf_counter_ns() - t0

        await self.app(scope, receive, noting)


@contextlib.asynccontextmanager
async def loopback(b: Bench) -> AsyncIterator[ServerSide]:
    """Uvicorn as ``serve`` configures it, on a loopback socket; the client of ``b`` then uses that socket.

    ``renew`` closes the connections of the client and gives ``b`` a new one: call it before a stretch without requests.
    The server ends an idle connection after five seconds, but the client keeps its half of it until its next request.
    After some minutes Windows has reset such a connection, and closing it then raises ``ConnectionResetError`` in the
    event loop of the client."""
    timed, inside = ServerSide(b.app), b.client
    config = uvicorn.Config(
        timed,
        lifespan="off",  # the application is running already
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
        http="h11",
        h11_max_incomplete_event_size=MAX_HEADER_BYTES,
    )
    timed.server = server = uvicorn.Server(config)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await wait_for(lambda: server.started)
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"

            async def renew() -> None:
                if b.client is not inside:
                    await b.client.aclose()
                b.client = httpx.AsyncClient(base_url=url, timeout=30)

            timed.renew = renew
            await renew()
            yield timed
        finally:
            if b.client is not inside:
                await b.client.aclose()
            b.client = inside
            server.should_exit = True
            await serving


async def plans(b: Bench, requests: Requests, client: Client) -> dict[str, list[dict[str, Any]]]:
    """The statements each operation runs on the reader connections, with their query plans on this data."""
    engine = b.runtime.telemetry.store._require_reader()
    out: dict[str, list[dict[str, Any]]] = {}
    seen: list[tuple[str, Any]] = []

    def note(_c: Any, _cur: Any, statement: str, params: Any, *_: Any) -> None:
        seen.append((statement, params))

    for op in MIX:
        seen.clear()
        sa_event.listen(engine, "before_cursor_execute", note)
        try:
            await requests.send(op, 0, client)
        finally:
            sa_event.remove(engine, "before_cursor_execute", note)
        with b.runtime.telemetry.store.reader().snapshot() as conn:
            out[op] = [
                {
                    "statement": " ".join(s.split())[:160],
                    "plan": [r[3] for r in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + s, p).all()],
                }
                for s, p in list(seen)
                if s.lstrip().upper().startswith(("SELECT", "WITH"))
            ]
    requests.walks.clear()
    return out


async def paced(
    b: Bench, server: ServerSide, requests: Requests, clients: list[Client], *, rate: float, warm_up: int, count: int
) -> dict[str, Any]:
    """``warm_up`` discarded and ``count`` measured requests, sent on a fixed schedule."""
    operations = requests.schedule(warm_up + count)
    latency: dict[str, list[int]] = {op: [] for op in MIX}
    names: dict[str, list[str]] = {op: [] for op in MIX}
    unexpected: Counter[str] = Counter()
    lag: list[int] = []
    memory: list[float] = []
    wal: list[int] = []
    running: set[asyncio.Task[None]] = set()
    most = 0
    path = b.runtime.telemetry.store.db_path
    finished = 0.0

    async def one(i: int, op: str) -> None:
        nonlocal finished
        elapsed, good, name = await requests.send(op, i, clients[i % len(clients)])
        if i >= warm_up:
            latency[op].append(elapsed)
            names[op].append(name)
            unexpected[op] += not good
            finished = time.perf_counter()

    begin = time.perf_counter()
    for i, op in enumerate(operations):
        due = begin + i / rate
        await asyncio.sleep(max(0.0, due - time.perf_counter()))
        if i >= warm_up:
            lag.append(max(0, int((time.perf_counter() - due) * 1e9)))
        if i % int(60 * rate) == 0:
            memory.append(round(memory_mb()[0], 1))
            side = path.with_name(path.name + "-wal")
            wal.append(side.stat().st_size if side.exists() else 0)
        task = asyncio.create_task(one(i, op))
        running.add(task)
        task.add_done_callback(running.discard)
        most = max(most, len(running))
    await asyncio.gather(*running)
    span = finished - (begin + warm_up / rate)
    inside = {op: [server.elapsed[name] for name in v] for op, v in names.items()}
    return {
        "target_per_s": rate,
        "measured_requests": sum(map(len, latency.values())),
        "seconds": round(span, 1),
        "achieved_per_s": round(count / span, 3),
        "operations": {op: stats(v) | {"unexpected": unexpected[op]} for op, v in latency.items()},
        "aggregate": stats([x for v in latency.values() for x in v]) | {"unexpected": unexpected.total()},
        "server_side": {op: stats(v) for op, v in inside.items()},
        "server_side_aggregate": stats([x for v in inside.values() for x in v]),
        "analytics_answers_without_windows": requests.without_windows,
        "sender_delay": stats(lag),
        "most_requests_in_flight": most,
        "credential_renewals": sum(c.renewals for c in clients),
        "working_set_mb_each_minute": memory,
        "wal_bytes_each_minute": wal,
    }


async def workload(root: Path, dataset: dict[str, Any], a: argparse.Namespace) -> dict[str, Any]:
    transport = AdvertisingTransport()
    wearables(transport, a.devices)
    opened = time.perf_counter()
    async with (
        application(root, transport, limits=DEVICE_LIMITS, consents=("local_storage", "analytics")) as b,
        loopback(b) as server,
    ):
        opened = time.perf_counter() - opened
        await b.enrol(["read", "write", "admin"])
        devices = await register_all(b, a.devices, spacing_s=0.6)
        await wait_for(lambda: len(streaming(b)) >= a.devices, timeout=60)
        clients = [Client(b) for _ in range(CLIENTS)]
        for c in clients:
            await c.enrol()
        requests = Requests(b, dataset, devices)
        store = b.runtime.telemetry.store
        query_plans = await plans(b, requests, clients[0])
        stream = Stream(b)
        size = store.database_bytes()
        res = Resources()
        await server.renew()  # no connection waits out the stretch without requests
        baseline = await stream.stretch(a.baseline_seconds)
        probe = WriterProbe(stream.ing)
        warm_up = int(a.warm_up_seconds * a.rate)
        began = time.perf_counter()
        load = asyncio.create_task(paced(b, server, requests, clients, rate=a.rate, warm_up=warm_up, count=a.requests))
        telemetry = await stream.stretch(a.warm_up_seconds + a.requests / a.rate)
        result = {
            "open_and_verify_s": round(opened, 1),
            "requests": await load,
            "telemetry_baseline": baseline,
            "telemetry_during_requests": telemetry,
            "writer": probe.summary(time.perf_counter() - began),
            "resources": res.done(),
            "database_bytes_before": size,
            "database_bytes_after": store.database_bytes(),
            "query_plans": query_plans,
        }
        await asyncio.sleep(2 * STEP_S)
    async with application(root, AdvertisingTransport()) as b:  # no pacing: the limits would be what is measured
        await b.enrol(["read"])
        base = f"/sessions/{dataset['sessions'][-1]}"
        result["concurrent_mixed_reads"] = {str(n): await readers(b, base, n) for n in (1, 4, 16)}
    return result | {"unfinished_at_shutdown": b.runtime.unfinished_at_shutdown}


# ------------------------------------------------------------------------------------------------ verdicts
def verdicts(run: dict[str, Any]) -> dict[str, Any]:
    requests, base, loaded = run["requests"], run["telemetry_baseline"], run["telemetry_during_requests"]
    commit = loaded["notification_to_commit"]
    p95, where = max((s["p95_ms"], op) for op, s in requests["server_side"].items() if s["n"])
    overall, client = requests["server_side_aggregate"]["p95_ms"], requests["aggregate"]["p95_ms"]
    silent = requests["analytics_answers_without_windows"]
    memory = requests["working_set_mb_each_minute"][1:]
    first, last = memory[:MEMORY_MINUTES], memory[-MEMORY_MINUTES:]
    growth = sum(last) / sum(first) - 1 if first else 0.0
    share = requests["achieved_per_s"] / requests["target_per_s"]
    stored = [
        s["windows_not_committed"] == 0
        and s["stored"] == {"windows": n, "conflicts": 0, "distinct_windows": n, "records_lost": 0}
        for s in (base, loaded)
        for n in (s["windows_emitted"],)
    ]
    rise = (commit["p95_ms"] - base["notification_to_commit"]["p95_ms"]) / 1e3
    four = run["concurrent_mixed_reads"]["4"]
    observed: dict[str, tuple[Any, float]] = {
        "W0_overall_p95_ms": (overall, overall),
        "W1_route_p95_ms": ([p95, where], p95),
        "W1c_client_p95_ms": (client, client),
        "W10_analytics_meaningful": (silent, silent),
        "W11_memory_growth": (round(growth, 4), growth),
        "W2_no_errors": (requests["aggregate"]["unexpected"], requests["aggregate"]["unexpected"]),
        "W5_commit_p95_s": (commit["p95_ms"] / 1e3, commit["p95_ms"] / 1e3),
        "W6_commit_max_s": (commit["max_ms"] / 1e3, commit["max_ms"] / 1e3),
        "W7_p95_increase_s": (round(rise, 4), rise),
        "W8_peak_working_set_mb": (run["resources"]["peak_working_set_mb"], run["resources"]["peak_working_set_mb"]),
        "W9_concurrent_p95_ms_at_4": (four["p95_ms"], four["p95_ms"]),
    }
    out = {k: {"observed": v, "met": x <= THRESHOLDS[k]["max"]} for k, (v, x) in observed.items()}
    out["W3_achieved_rate"] = {"observed": round(share, 4), "met": share >= THRESHOLDS["W3_achieved_rate"]["min"]}
    out["W4_telemetry_complete"] = {"observed": [base["stored"], loaded["stored"]], "met": all(stored)}
    return {k: out[k] | {"status": THRESHOLDS[k]["status"]} for k in sorted(out)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, required=True, help="directory of the history (outside the repository)")
    parser.add_argument("--populate", action="store_true", help="write the history and end")
    parser.add_argument("--days", type=int, default=DAYS)
    parser.add_argument("--one-boot", action="store_true", help="with --populate: one session for the whole time")
    parser.add_argument("--devices", type=int, default=1, help="synthetic devices that stream during the run")
    parser.add_argument("--requests", type=int, default=10_000)
    parser.add_argument("--rate", type=float, default=5.0)
    parser.add_argument("--warm-up-seconds", type=float, default=60.0)
    parser.add_argument("--baseline-seconds", type=float, default=300.0)
    parser.add_argument("--out", type=Path)
    a = parser.parse_args(argv)
    if a.populate:
        a.data.mkdir(parents=True)
        populate(a.data, a.days, one_boot=a.one_boot)
        return 0
    dataset = json.loads((a.data / "dataset.json").read_text(encoding="utf-8"))
    started = datetime.now(UTC).isoformat(timespec="seconds")
    with tempfile.TemporaryDirectory(prefix="auralis-session-workload-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "store"
        shutil.copytree(a.data / "store", root)
        run = asyncio.run(workload(root, dataset, a))
    if a.out:  # kept whatever happens to the verdicts
        a.out.write_text(json.dumps(run, indent=1, default=str), encoding="utf-8")
    judged = verdicts(run)
    report = {
        "evidence": EVIDENCE_LABEL,
        "scope": "REST workload of backend-verification-strategy.md with analytics; in one process",
        "consent": "of a synthetic user, given through the application",
        "started_at": started,
        "environment": environment(),
        "thresholds": THRESHOLDS,
        "mix_percent": MIX,
        "dataset": dataset,
        "verdicts": judged,
        "all_met": all(v["met"] for v in judged.values()),
        **run,
    }
    text = json.dumps(report, indent=1, default=str)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0 if report["all_met"] else 1


if __name__ == "__main__":
    sys.exit(main())
