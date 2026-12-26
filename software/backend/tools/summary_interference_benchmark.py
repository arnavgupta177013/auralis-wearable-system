"""What session summaries that take long do to everything else the application does at the same time.

    .venv\\Scripts\\python.exe tools\\summary_interference_benchmark.py --prepare --one-boot DIR --data DIR2
    .venv\\Scripts\\python.exe tools\\summary_interference_benchmark.py --data DIR2 --out report.json

``--prepare`` copies the 30-day session of ``session_workload_benchmark.py --populate --one-boot`` and adds, through the
session gate and the store's writer, a session of a day and two fragmented ones: 20,000 single positive windows, none
beside another, which is the most a summary may hold, and 20,001.

The run is the real application, served by uvicorn on a loopback socket with the production rate limits and the
consent of a synthetic user. Four synthetic devices, as many as the gateway manages, stream in real time. Ordinary
requests (live values, device health, history, identity, credential renewal, trends) arrive at ten per second whatever
the answers take. The scenarios follow each other in one process, a minute each, and differ only in the summaries asked
for beside them:

* ``normal`` and ``normal again``: none;
* ``one``: the 30-day session, once every ten seconds;
* ``repeated``: the same by one reader without pauses;
* ``concurrent``: the same by eight readers without pauses;
* ``cancelled``: the same, started twice a second and cancelled 150 ms later, as the server cancels a request;
* ``fragmented``: the two fragmented sessions by two readers without pauses.

Then the application is stopped while four summaries of the 30-day session run, in a process stage of its own.

A cancellation here is that of the request's task. A client that only closes its connection does not cause one: the
request runs to its end. The thresholds were fixed before the first run. Those marked *approved* are the limits of the
workload benchmark, applied here to a load they were not approved for; the others are values of this benchmark.
Everything is synthetic; no figure here describes a radio, a device or a production deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import itertools
import json
import random
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "tests"))  # the synthetic recordings are test support, not part of the package

from _analytics import play  # noqa: E402
from _devices import AdvertisingTransport  # noqa: E402
from _sessions import Recorder  # noqa: E402
from auralis_backend.analytics import service as analytics_module  # noqa: E402
from auralis_backend.auth.credentials import Scope  # noqa: E402
from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, Principal  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore, new_id  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from device_api_benchmark import (  # noqa: E402
    API,
    BROWSER,
    DEVICE_LIMITS,
    ENTROPY,
    Bench,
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
from session_api_benchmark import EVIDENCE_LABEL, Stream  # noqa: E402
from session_workload_benchmark import Client, ServerSide, five_minutes, loopback  # noqa: E402

LIMIT = 20_000
FRAGMENTED = ("at the limit", "over the limit")
DEVICES = 4  # as many as the gateway manages
RATE = 10.0
CLIENTS = 4
RUNNING_AT_STOP = 4
#: The server ends a connection that was idle for five seconds. A client that keeps it as long may send a request on it
#: at that very moment, and the request fails unseen by the application. This client gives it up well before.
CONNECTIONS = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2.0)
#: Ordinary requests of every hundred. A credential is renewed every five seconds besides.
MIX = {
    "get_live_snapshot": 35,
    "get_device_health": 20,
    "list_session_inferences": 15,
    "get_local_identity": 10,
    "get_trends": 10,
    "get_session": 5,
    "list_sessions": 5,
}
RENEWAL = "refresh_session"
SCENARIOS = ("normal", "one", "repeated", "concurrent", "cancelled", "fragmented", "normal again")
THRESHOLDS: dict[str, Any] = {
    "fixed_at": "2026-12-24T22:21:00Z",
    "I1_overall_p95_ms": {"max": 100.0, "status": "approved", "what": "p95 of the ordinary requests, server side"},
    "I2_route_p95_ms": {"max": 150.0, "status": "approved", "what": "p95 of every ordinary operation, server side"},
    "I3_ordinary_max_ms": {"max": 1000.0, "status": "proposed", "what": "slowest ordinary request, server side"},
    "I4_commit_p95_s": {"max": 1.0, "status": "approved", "what": "notification to commit, p95"},
    "I5_commit_max_s": {"max": 2.0, "status": "approved", "what": "notification to commit, maximum"},
    "I6_commit_increase_s": {"max": 0.05, "status": "proposed", "what": "increase of that p95 over ``normal``"},
    "I7_telemetry_complete": {"max": 0, "status": "approved", "what": "windows lost, repeated or not committed"},
    "I8_unexpected_answers": {"max": 0, "status": "approved", "what": "answers with another status than expected"},
    "I9_loop_late_p99_ms": {"max": 50.0, "status": "proposed", "what": "how late the event loop wakes up, p99"},
    "I10_working_set_mb": {"max": 300.0, "status": "approved", "what": "peak working set"},
    "I11_free_readers": {"min": 1, "status": "proposed", "what": "reader connections never taken by summaries"},
    "I12_at_limit_ms": {
        "max": 3000.0,
        "status": "proposed",
        "what": "summary of 20,000 episodes in ``fragmented``, p95",
    },
    "I13_left_over": {"max": 0, "status": "proposed", "what": "reads or connections still held after a scenario"},
    "I14_stop_s": {"max": 10.0, "status": "approved", "what": "stop while four summaries run"},
    "I15_stop_clean": {"max": 0, "status": "approved", "what": "what the stop left unfinished, or windows it lost"},
}


def principal() -> Principal:
    """Who asks for the summaries that are cancelled: they are asked for in the process, not over the socket."""
    until = datetime.now(UTC) + timedelta(hours=1)
    return Principal("cli_" + "0" * 24, frozenset({Scope.READ}), "http://127.0.0.1", LOCAL_OPERATOR_ACCESS, until)


# ---------------------------------------------------------------------------------------------------- data
def prepare(one_boot: Path, data: Path) -> None:
    description = json.loads((one_boot / "dataset.json").read_text(encoding="utf-8"))
    shutil.copytree(one_boot / "store", data / "store")
    store = TelemetryStore(StorageConfig(data / "store"), DpapiProtector(entropy=ENTROPY))
    store.open()
    store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's

    def write(batch: Any) -> Any:
        """The recordings number their batches from one in every process, and the month already has those numbers."""
        outcome = store.write_batch(dataclasses.replace(batch, batch_id=new_id("bat")))
        if outcome.already_committed:
            raise RuntimeError("a batch of the synthetic history was not stored")
        return outcome

    try:
        began = datetime.fromisoformat(description["first_day"]).replace(tzinfo=UTC)
        rnd = random.Random(20261225)  # noqa: S311  # nosec B311 - reproducible history
        day = Recorder(store, "history-day", origin="device_live", start=began, write=write).boot()
        for i in range(288):
            day.clock.now = began + timedelta(minutes=5 * i)
            play(day, five_minutes(rnd), step_s=STEP_S)
        sessions = {"month": description["sessions"][0], "day": day.session_id}
        day.disconnect()
        for name, windows in zip(FRAGMENTED, (LIMIT, LIMIT + 1), strict=True):
            rec = Recorder(store, "history-fragmented", origin="device_live", start=began, write=write).boot()
            for done in range(0, windows, 500):
                play(rec, "Px" * min(500, windows - done))
            sessions[name] = rec.session_id
            rec.disconnect()
        out = {"sessions": sessions, "device": day.device_id, "first_day": description["first_day"]}
    finally:
        store.close()
    (data / "dataset.json").write_text(json.dumps(out | {"database_bytes": store.database_bytes()}, indent=1))


# ------------------------------------------------------------------------------------------------ requests
class Ordinary:
    """The ordinary requests, on a fixed schedule."""

    def __init__(self, b: Bench, server: ServerSide, data: dict[str, Any], devices: list[str], c: list[Client]) -> None:
        self.b, self.server, self.data, self.devices, self.clients = b, server, data, devices, c
        self.stream = Stream(b)
        self.rnd = random.Random(20261225)  # noqa: S311  # nosec B311 - reproducible load
        start = datetime.fromisoformat(data["first_day"])
        self.span = {"device_id": data["device"], "from": f"{start:%Y-%m-%d}T00:00:00Z"}
        self.span |= {"to": f"{start + timedelta(days=1):%Y-%m-%d}T00:00:00Z", "bucket": "hour"}

    def path(self, op: str, i: int) -> tuple[str, dict[str, Any]]:
        device, day = self.devices[i % len(self.devices)], self.data["sessions"]["day"]
        return {
            "get_live_snapshot": (f"/devices/{device}/live", {}),
            "get_device_health": (f"/devices/{device}/status", {}),
            "list_session_inferences": (f"/sessions/{day}/inferences", {"limit": 200}),
            "get_local_identity": ("/identity", {}),
            "get_trends": ("/analytics/trends", self.span),
            "get_session": (f"/sessions/{day}", {}),
            "list_sessions": ("/sessions", {}),
        }[op]

    async def send(self, op: str, i: int) -> tuple[int, bool]:
        client = self.clients[i % len(self.clients)]
        if op == RENEWAL:
            async with client._lock:
                h = BROWSER | {"Cookie": f"auralis_refresh={client.cookie}"}
                r = await self.b.client.post(f"{API}/auth/session/refresh", headers=h)
                client._accept(need(r, 200))
        else:
            path, params = self.path(op, i)
            r = await self.b.client.get(API + path, params=params, headers=await client.headers())
        return self.server.elapsed[r.headers["x-request-id"]], r.status_code == 200

    async def run(self, seconds: float) -> dict[str, Any]:
        n = int(seconds * RATE)
        operations = [op for op, share in MIX.items() for _ in range(max(1, round(share * n / 100)))]
        self.rnd.shuffle(operations)
        latency: dict[str, list[int]] = {op: [] for op in (*MIX, RENEWAL)}
        unexpected: Counter[str] = Counter()

        async def one(op: str, i: int) -> None:
            elapsed, good = await self.send(op, i)
            latency[op].append(elapsed)
            unexpected[op] += not good

        begin, tasks = time.perf_counter(), []
        for i, op in enumerate(operations):
            await asyncio.sleep(max(0.0, begin + i / RATE - time.perf_counter()))
            tasks.append(asyncio.create_task(one(op, i)))
            if i % int(5 * RATE) == 0:
                tasks.append(asyncio.create_task(one(RENEWAL, i // int(5 * RATE))))
        await asyncio.gather(*tasks)
        return {
            "operations": {op: stats(v) | {"unexpected": unexpected[op]} for op, v in latency.items()},
            "all": stats([x for v in latency.values() for x in v]) | {"unexpected": unexpected.total()},
        }


class Watch:
    """What the summaries hold: how many are computed at once, their snapshots, connections, reads, and memory."""

    def __init__(self, b: Bench) -> None:
        self.b, self.sessions, self.analytics = b, b.runtime.sessions, b.runtime.analytics
        self.pool = b.runtime.telemetry.store._require_reader().pool
        self.queue = b.runtime.telemetry.ingestion
        self.writer = WriterProbe(self.queue)
        self._lock, self._now = threading.Lock(), 0
        self.at_once = 0
        self.reset()
        real = self.analytics._summarise

        def counted(*args: Any, **kw: Any) -> Any:
            with self._lock:
                self._now += 1
                self.at_once = max(self.at_once, self._now)
            t0 = time.perf_counter_ns()
            try:
                return real(*args, **kw)
            finally:
                self.held.append(time.perf_counter_ns() - t0)
                with self._lock:
                    self._now -= 1

        self.analytics._summarise = counted

    def reset(self) -> None:
        self.at_once = self.connections = self.reads = self.waiting = self.queued = 0
        self.memory = 0.0
        self.held: list[int] = []

    async def sample(self) -> None:
        while True:
            self.connections = max(self.connections, self.pool.checkedout())
            self.reads = max(self.reads, len(self.sessions._reads))
            self.waiting = max(self.waiting, getattr(self.analytics, "_waiting", 0))
            self.queued = max(self.queued, self.queue.queue_depth)
            self.memory = max(self.memory, memory_mb()[0])
            await asyncio.sleep(0.02)

    def summary(self) -> dict[str, Any]:
        return {
            "summaries_computed_at_once": self.at_once,
            "summaries_waiting": self.waiting,
            "snapshot_of_a_summary": stats(self.held),
            "reader_connections_in_use": self.connections,
            "reader_connections": self.pool.size(),
            "reads_held": self.reads,
            "ingestion_queue": self.queued,
            "peak_working_set_mb": round(self.memory, 1),
        }


class Summaries:
    """The summaries of a scenario, until they are told to stop."""

    def __init__(self, b: Bench, data: dict[str, Any], clients: list[Client]) -> None:
        self.b, self.sids, self.clients = b, data["sessions"], clients
        self.stopped = asyncio.Event()
        self.latency: dict[str, list[int]] = {}
        self.status: Counter[str] = Counter()

    async def ask(self, name: str, i: int = 0) -> None:
        h = await self.clients[i % len(self.clients)].headers()
        t0 = time.perf_counter_ns()
        r = await self.b.client.get(f"{API}/sessions/{self.sids[name]}/analytics", headers=h)
        self.latency.setdefault(name, []).append(time.perf_counter_ns() - t0)
        self.status[f"{name}: {r.status_code}"] += 1

    async def pause(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stopped.wait(), seconds)

    async def reader(self, names: Iterator[str], i: int = 0, every_s: float = 0.0) -> None:
        for name in names:
            if self.stopped.is_set():
                return
            t0 = time.perf_counter()
            await self.ask(name, i)
            await self.pause(every_s - (time.perf_counter() - t0)) if every_s else None

    async def cancelling(self) -> None:
        while not self.stopped.is_set():
            task = asyncio.create_task(self.b.runtime.analytics.session_summary(principal(), self.sids["month"]))
            await asyncio.sleep(0.15)
            self.status["cancelled" if task.cancel() else "finished before"] += 1
            await asyncio.gather(task, return_exceptions=True)
            await self.pause(0.35)

    def tasks(self, scenario: str) -> list[Awaitable[None]]:
        started: dict[str, Callable[[], list[Awaitable[None]]]] = {
            "one": lambda: [self.reader(itertools.repeat("month"), every_s=10.0)],
            "repeated": lambda: [self.reader(itertools.repeat("month"))],
            "concurrent": lambda: [self.reader(itertools.repeat("month"), i) for i in range(8)],
            "cancelled": lambda: [self.cancelling()],
            "fragmented": lambda: [self.reader(itertools.cycle(FRAGMENTED), k) for k in range(2)],
        }
        return started.get(scenario, list)()


async def scenario(name: str, seconds: float, o: Ordinary, watch: Watch, s: Summaries) -> dict[str, Any]:
    before = {kind: len(v) for kind, v in watch.writer.jobs.items()}
    watch.reset()
    sampler = asyncio.create_task(watch.sample())
    load = [asyncio.ensure_future(t) for t in s.tasks(name)]
    ordinary = asyncio.create_task(o.run(seconds))
    telemetry = await o.stream.stretch(seconds)
    answers = await ordinary
    s.stopped.set()
    t0 = time.perf_counter()
    await asyncio.gather(*load)
    with contextlib.suppress(TimeoutError):
        await wait_for(lambda: len(watch.sessions._reads) == 0 and watch.pool.checkedout() == 0, timeout=20)
    ended = time.perf_counter() - t0
    sampler.cancel()
    jobs = {kind: v[before[kind] :] for kind, v in watch.writer.jobs.items()}
    return {
        "ordinary": answers,
        "telemetry": telemetry,
        "writer_wait": {kind: stats([w for w, _ in v]) for kind, v in jobs.items()},
        "summaries": {n: stats(v) for n, v in s.latency.items()},
        "summary_answers": dict(s.status),
        "last_summary_ended_after_s": round(ended, 3),
        "held": watch.summary(),
        "left_over": len(watch.sessions._reads) + watch.pool.checkedout(),
    }


async def measured(root: Path, data: dict[str, Any], seconds: float) -> dict[str, Any]:
    transport = AdvertisingTransport()
    wearables(transport, DEVICES)
    async with (
        application(root, transport, limits=DEVICE_LIMITS, consents=("local_storage", "analytics")) as b,
        loopback(b) as server,
    ):
        url = b.client.base_url
        await b.client.aclose()
        b.client = httpx.AsyncClient(base_url=url, timeout=30, limits=CONNECTIONS)
        await b.enrol(["read", "write", "admin"])
        devices = await register_all(b, DEVICES, spacing_s=0.6)
        await wait_for(lambda: len(streaming(b)) >= DEVICES, timeout=60)
        clients = [Client(b) for _ in range(2 * CLIENTS)]
        for c in clients:
            await c.enrol()
        ordinary, asking = clients[:CLIENTS], clients[CLIENTS:]
        watch = Watch(b)
        o = Ordinary(b, server, data, devices, ordinary)
        await o.run(5)  # warm-up
        out = {}
        for name in SCENARIOS:
            print(f"  {name}", file=sys.stderr, flush=True)
            out[name] = await scenario(name, seconds, o, watch, Summaries(b, data, asking))
        await asyncio.sleep(2 * STEP_S)
    return out | {"unfinished_at_shutdown": b.runtime.unfinished_at_shutdown}


async def stop_while_running(root: Path, data: dict[str, Any]) -> dict[str, Any]:
    transport = AdvertisingTransport()
    wearables(transport, DEVICES, start=DEVICES)
    async with application(root, transport, consents=("local_storage", "analytics")) as b:
        await b.enrol(["read", "write", "admin"])
        await register_all(b, DEVICES, key_prefix="stop-registration")
        await wait_for(lambda: len(streaming(b)) >= DEVICES, timeout=60)
        stream = Stream(b)
        before = stream.counts()
        for peer in stream.peers.values():
            transport.emit(peer, 3)
        analytics = b.runtime.analytics
        tasks = [
            asyncio.create_task(analytics.session_summary(principal(), data["sessions"]["month"]))
            for _ in range(RUNNING_AT_STOP)
        ]
        await asyncio.sleep(0.1)
        t0 = time.perf_counter()
    stopped = time.perf_counter() - t0
    ended = await asyncio.gather(*tasks, return_exceptions=True)
    peers = tuple(stream.peers)
    store = TelemetryStore(StorageConfig(root), DpapiProtector(entropy=ENTROPY))
    store.open()
    try:
        marks = ",".join("?" * len(peers))
        with store.reader().snapshot() as conn:
            after = conn.exec_driver_sql(
                "SELECT count(*) FROM records WHERE record_type = 'inference' AND device_pk IN "  # noqa: S608  # nosec B608
                f"(SELECT id FROM devices WHERE device_id IN ({marks}))",
                peers,
            ).scalar_one()
    finally:
        store.close()
    return {
        "stop_s": round(stopped, 3),
        "unfinished": b.runtime.unfinished_at_shutdown,
        "summaries": dict(Counter("answered" if isinstance(x, bytes) else type(x).__name__ for x in ended)),
        "windows_sent_just_before": 3 * len(peers),
        "windows_missing": before["windows"] + 3 * len(peers) - after,
    }


# ------------------------------------------------------------------------------------------------ verdicts
def verdicts(run: dict[str, Any]) -> dict[str, Any]:
    each = {n: run["scenarios"][n] for n in SCENARIOS}
    normal = each["normal"]["telemetry"]["notification_to_commit"]["p95_ms"]

    def worst(value: Callable[[dict[str, Any]], float]) -> list[Any]:
        return max([value(s), n] for n, s in each.items())

    def incomplete(s: dict[str, Any]) -> float:
        t = s["telemetry"]
        n = t["windows_emitted"]
        whole = {"windows": n, "conflicts": 0, "distinct_windows": n, "records_lost": 0}
        return float(t["windows_not_committed"] + (t["stored"] != whole))

    routes = [[v["p95_ms"], op, n] for n, s in each.items() for op, v in s["ordinary"]["operations"].items() if v["n"]]
    wrong = {
        n: s["ordinary"]["all"]["unexpected"] + sum(k for a, k in s["summary_answers"].items() if a not in EXPECTED)
        for n, s in each.items()
    }
    stop = run["stop"]
    observed: dict[str, Any] = {
        "I1_overall_p95_ms": worst(lambda s: s["ordinary"]["all"]["p95_ms"]),
        "I2_route_p95_ms": max(routes),
        "I3_ordinary_max_ms": worst(lambda s: s["ordinary"]["all"]["max_ms"]),
        "I4_commit_p95_s": worst(lambda s: s["telemetry"]["notification_to_commit"]["p95_ms"] / 1e3),
        "I5_commit_max_s": worst(lambda s: s["telemetry"]["notification_to_commit"]["max_ms"] / 1e3),
        "I6_commit_increase_s": worst(lambda s: (s["telemetry"]["notification_to_commit"]["p95_ms"] - normal) / 1e3),
        "I7_telemetry_complete": worst(incomplete),
        "I8_unexpected_answers": [sum(wrong.values()), wrong],
        "I9_loop_late_p99_ms": worst(lambda s: s["telemetry"]["event_loop_lag"]["p99_ms"]),
        "I10_working_set_mb": worst(lambda s: s["held"]["peak_working_set_mb"]),
        "I12_at_limit_ms": [each["fragmented"]["summaries"].get("at the limit", {}).get("p95_ms", 1e9)],
        "I13_left_over": worst(lambda s: s["left_over"]),
        "I14_stop_s": [stop["stop_s"]],
        "I15_stop_clean": [len(stop["unfinished"]) + stop["windows_missing"]],
    }
    out = {k: {"observed": v, "met": v[0] <= THRESHOLDS[k]["max"]} for k, v in observed.items()}
    free = min(s["held"]["reader_connections"] - s["held"]["summaries_computed_at_once"] for s in each.values())
    out["I11_free_readers"] = {"observed": [free], "met": free >= THRESHOLDS["I11_free_readers"]["min"]}
    return {k: out[k] | {"status": THRESHOLDS[k]["status"]} for k in THRESHOLDS if k in out}


EXPECTED = {"month: 200", "at the limit: 200", "over the limit: 409", "cancelled"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true", help="write the data and end")
    parser.add_argument("--one-boot", type=Path, help="with --prepare: the 30-day session")
    parser.add_argument("--seconds", type=float, default=60.0, help="of each scenario")
    parser.add_argument("--summaries", type=int, help="compute this many at once instead (to choose the value)")
    parser.add_argument("--out", type=Path)
    a = parser.parse_args(argv)
    if a.prepare:
        prepare(a.one_boot, a.data)
        return 0
    if a.summaries:
        analytics_module.MAX_SUMMARIES = a.summaries  # type: ignore[misc]
    data = json.loads((a.data / "dataset.json").read_text(encoding="utf-8"))
    started = datetime.now(UTC).isoformat(timespec="seconds")
    with tempfile.TemporaryDirectory(prefix="auralis-interference-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "store"
        shutil.copytree(a.data / "store", root)
        run: dict[str, Any] = {"scenarios": asyncio.run(measured(root, data, a.seconds))}
        run["stop"] = asyncio.run(stop_while_running(root, data))
    if a.out:  # kept whatever happens to the verdicts
        a.out.write_text(json.dumps(run, indent=1, default=str), encoding="utf-8")
    judged = verdicts(run)
    report = {
        "evidence": EVIDENCE_LABEL,
        "consent": "of a synthetic user, given through the application",
        "started_at": started,
        "summaries_at_once": getattr(analytics_module, "MAX_SUMMARIES", "not limited"),
        "environment": environment(),
        "thresholds": THRESHOLDS,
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
