"""Performance and telemetry-interference benchmark of the session history and annotation API.

    .venv\\Scripts\\python.exe tools\\session_api_benchmark.py --out report.json      # every section, two passes
    .venv\\Scripts\\python.exe tools\\session_api_benchmark.py --sections small --runs 1 --out report.json

The data sets are written first. Each section then runs in a fresh Python process, one after the other, on the real
application (``create_app``: middleware, authentication, authorisation, the session service, ingestion and the
encrypted store) with its own copy in a temporary directory outside the repository. The history is synthetic: golden
protocol vectors with patched sequence numbers and device times, taken through the session gate and committed by the
store's own writer (``tests/_sessions.Recorder``). No adapter, serial port, recording or physiological data is
involved, and no figure here describes a radio, a device or a production deployment.

* ``small``, ``medium``, ``large``: every operation, one request at a time, on three data sets (``DATASETS``). The
  large one has a session of 17,280 windows: 24 hours at one window per 5 s. Then 1, 4 and 16 concurrent readers.
* ``contention``: four synthetic devices stream in real time (one window per 5 s each, as in the ingestion benchmark)
  through the gateway and the shared writer while four clients read the 24-hour session and add annotations. The
  same stretch without API load precedes it, in the same process and store.
* ``storage``: the size of stored annotations and idempotency records.

Requests go through the whole application in process (ASGI); the time of a request includes everything but the socket.
The thresholds were fixed before the first run. Those marked *approved* are the acceptance criteria of
backend-verification-strategy.md; those marked *proposed* are engineering values of this benchmark and need a decision
before they are treated as requirements.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import json
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "tests"))  # the synthetic recordings are test support, not part of the package

import httpx2 as httpx  # noqa: E402

from _devices import AdvertisingTransport  # noqa: E402
from _sessions import T0, Recorder  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.domain.records import InferenceWindowRecord  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from device_api_benchmark import (  # noqa: E402
    API,
    ENTROPY,
    Bench,
    LoopProbe,
    Resources,
    WriterProbe,
    application,
    environment,
    need,
    register_all,
    stats,
    streaming,
    time_series,
    wait_for,
    wearables,
)
from ingestion_benchmark import DEVICES, STEP_S  # noqa: E402

EVIDENCE_LABEL = "SYNTHETIC load on one machine; not device, radio, network, hardware, clinical or production evidence"
#: devices, sessions per device, windows per session, windows of one additional session
DATASETS: dict[str, tuple[int, int, int, int]] = {
    "small": (1, 3, 120, 0),
    "medium": (4, 25, 120, 1_440),
    "large": (4, 100, 60, 17_280),
}
SECTIONS = ("small", "medium", "large", "contention", "storage")
REQUESTS = 200
CONCURRENCY = (1, 4, 16)
ANNOTATIONS = 2_000
BATCH = 60
THRESHOLDS: dict[str, Any] = {
    "fixed_at": "2026-12-23T15:56:08Z",
    "S1_route_p95_ms": {"max": 100.0, "status": "approved", "what": "p95 of every REST operation, default page"},
    "S2_any_series_p95_ms": {"max": 150.0, "status": "approved", "what": "p95 of every sequential series, any page"},
    "S3_no_errors": {"max": 0, "status": "approved", "what": "requests answered with another status than expected"},
    "S4_telemetry_complete": {
        "status": "approved",
        "what": "every emitted window stored once: none lost, repeated or in conflict (ingestion criterion A1)",
    },
    "S5_commit_p95_s": {"max": 1.0, "status": "approved", "what": "notification to commit under load, p95"},
    "S6_commit_max_s": {"max": 2.0, "status": "approved", "what": "notification to commit under load, maximum"},
    "S7_p95_increase_s": {"max": 0.05, "status": "proposed", "what": "increase of that p95 over the unloaded stretch"},
    "S8_peak_working_set_mb": {"max": 300.0, "status": "approved", "what": "peak working set of a section"},
    "S9_annotation_p95_ms": {"max": 100.0, "status": "approved", "what": "p95 of an annotation during ingestion"},
    "S10_concurrent_p95_ms_at_4": {"max": 150.0, "status": "proposed", "what": "p95 with 4 concurrent readers"},
    "S12_cpu_without_api_load": {"max": 0.10, "status": "approved", "what": "process CPU while only ingesting (A5)"},
    "S13_no_saturation": {"max": 0, "status": "approved", "what": "ingestion queue saturations and overflows (A6)"},
    "S11_large_to_small": {"max": 3.0, "status": "proposed", "what": "p95 of a full window page, large over medium"},
}


# ------------------------------------------------------------------------------------------------ data sets
def populate(root: Path, name: str) -> dict[str, Any]:
    """Write the data set offline; returns its description and the longest session."""
    devices, sessions, windows, long = DATASETS[name]
    store = TelemetryStore(StorageConfig(root), DpapiProtector(entropy=ENTROPY))
    store.open()
    store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
    t0 = time.perf_counter()
    longest = ""
    try:
        for d in range(devices):
            rec = Recorder(store, f"bench-{d}", start=T0 + timedelta(minutes=d))
            for i in range(sessions):
                rec.later(hours=2).boot()
                fill(rec, windows)
                longest = longest or rec.session_id
                if i % 4 == 3:
                    rec.disconnect().connect(disconnected_ms=0)
                rec.disconnect()
            if d == 0 and long:
                rec.later(hours=2).boot()
                fill(rec, long)
                longest = rec.session_id
                rec.disconnect()
        with store.reader().snapshot() as conn:
            tables = ("recording_sessions", "records", "gaps", "connections")
            rows = {t: conn.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar_one() for t in tables}  # noqa: S608  # nosec B608
        return {
            "session": longest,
            "device": rec.device_id,
            "rows": rows,
            "database_bytes": store.database_bytes(),
            "written_in_s": round(time.perf_counter() - t0, 1),
        }
    finally:
        store.close()


def prepare(names: set[str], where: Path) -> None:
    """Write the needed data sets at the same time, before anything is measured, each in a process of its own (its
    memory is not the backend's). A section then works on a copy."""
    writers = [
        subprocess.Popen(  # nosec B603
            [sys.executable, str(Path(__file__).resolve()), "--populate", name, "--datasets", str(where)],
            stdout=subprocess.DEVNULL,
        )
        for name in sorted(names)
    ]
    codes = [w.wait() for w in writers]
    if any(codes):
        raise RuntimeError("a data set could not be written")


def populated(root: Path, name: str, where: Path) -> dict[str, Any]:
    shutil.copytree(where / name / "store", root)
    data: dict[str, Any] = json.loads((where / name / "dataset.json").read_text(encoding="utf-8"))
    return data


def fill(rec: Recorder, windows: int) -> None:
    """One window per step in committed batches; every batch has a status record, an event and the loss of one
    window, and one window in ten is withheld."""
    left = windows
    while left > 0:
        n = min(BATCH, left)
        rec.windows(n // 2).lose(1).windows(n - n // 2 - n // 10).windows(n // 10, "withheld").status().event()
        left -= n


def bench_get(b: Bench, path: str, i: int = 0, **params: Any) -> Callable[[], Awaitable[httpx.Response]]:
    return lambda: b.client.get(API + path, headers=b.h(i), params=params)


def annotator(b: Bench, sid: str, i: int = 0) -> Callable[[], Awaitable[httpx.Response]]:
    n = itertools.count()
    prefix = f"bench-{time.monotonic_ns()}-{i}"

    def call() -> Awaitable[httpx.Response]:
        body = {"occurred_at": None, "category": "note", "text": "Synthetic benchmark note " + "x" * 55}
        key = f"{prefix}-{next(n):08d}"
        return b.client.post(f"{API}/sessions/{sid}/annotations", json=body, headers=b.h(i, key))

    return call


async def deep_cursor(b: Bench, path: str, limit: int, **params: Any) -> tuple[str | None, int]:
    """A cursor near the end of a list, and the number of its items."""
    cursor: str | None = None
    previous: str | None = None
    items = 0
    while True:
        if cursor:
            params["cursor"] = cursor
        r = need(await bench_get(b, path, limit=limit, **params)(), 200)
        page = r.json()
        items += len(page["items"])
        previous, cursor = cursor, page["page"]["next_cursor"]
        if cursor is None:
            return previous, items


# ------------------------------------------------------------------------------------------------- sections
async def operations(root: Path, name: str, where: Path) -> dict[str, Any]:
    data = populated(root, name, where)
    sid = data["session"]
    base = f"/sessions/{sid}"
    async with application(root, AdvertisingTransport()) as b:
        await b.enrol(["read", "write"])
        res = Resources()
        for _ in range(250):
            need(await annotator(b, sid)(), 201)
        sim: dict[str, Any] = {"origin": "simulated"}
        default: dict[str, Any] = {
            "list_sessions": bench_get(b, "/sessions", **sim),
            "get_session": bench_get(b, base),
            "list_session_inferences": bench_get(b, f"{base}/inferences"),
            "list_session_status": bench_get(b, f"{base}/device-status"),
            "list_session_events": bench_get(b, f"{base}/events"),
            "list_session_gaps": bench_get(b, f"{base}/gaps"),
            "list_session_annotations": bench_get(b, f"{base}/annotations"),
        }
        series = {op: await time_series(REQUESTS, call, 200) for op, call in default.items()}
        series["create_session_annotation"] = await time_series(REQUESTS, annotator(b, sid), 201)
        others: dict[str, Any] = {
            "list_sessions, 500": bench_get(b, "/sessions", limit=500, **sim),
            "list_sessions, one device": bench_get(b, "/sessions", device_id=data["device"], **sim),
            "list_sessions, empty (live)": bench_get(b, "/sessions"),
            "inferences, 500": bench_get(b, f"{base}/inferences", limit=500),
            "inferences, withheld": bench_get(b, f"{base}/inferences", state="withheld"),
            "inferences, not_ready (none)": bench_get(b, f"{base}/inferences", state="not_ready"),
            "events, kind without a match": bench_get(b, f"{base}/events", kind="fault"),
            "unknown session": bench_get(b, "/sessions/ses_" + "0" * 24),
        }
        wanted = dict.fromkeys(others, 200) | {"unknown session": 404}
        cursor, listed = await deep_cursor(b, f"{base}/inferences", 200)
        if cursor:
            others["inferences, last page"] = bench_get(b, f"{base}/inferences", cursor=cursor)
            wanted["inferences, last page"] = 200
        cursor, sessions = await deep_cursor(b, "/sessions", 50, **sim)
        if cursor:
            others["list_sessions, last page"] = bench_get(b, "/sessions", cursor=cursor, **sim)
            wanted["list_sessions, last page"] = 200
        variants = {op: await time_series(REQUESTS, call, wanted[op]) for op, call in others.items()}
        key = {**b.h(0, "bench-replay-00000001")}
        body = {"occurred_at": None, "category": "note", "text": "replayed"}
        variants["create_session_annotation, replay"] = await time_series(
            REQUESTS, lambda: b.client.post(f"{API}{base}/annotations", json=body, headers=key), 201
        )
        concurrent = {str(n): await readers(b, base, n) for n in CONCURRENCY}
        resources = res.done()
    return {
        "dataset": data | {"windows_of_the_session": DATASETS[name][3] or DATASETS[name][2]},
        "traversed": {"inferences": listed, "sessions": sessions},
        "operations": series,
        "variants": variants,
        "concurrent_mixed_reads": concurrent,
        "resources": resources,
        "unfinished_at_shutdown": b.runtime.unfinished_at_shutdown,
    }


async def readers(b: Bench, base: str, n: int) -> dict[str, Any]:
    """``n`` readers without pauses over a mix of the reads a history view makes."""
    mix = [f"{base}/inferences", base, f"{base}/device-status", f"{base}/events", f"{base}/gaps"]
    samples: list[int] = []
    unexpected = 0

    async def one(k: int) -> None:
        nonlocal unexpected
        for j in range(400 // n):
            t0 = time.perf_counter_ns()
            r = await bench_get(b, mix[(j + k) % len(mix)])()
            samples.append(time.perf_counter_ns() - t0)
            unexpected += r.status_code != 200

    t0 = time.perf_counter()
    await asyncio.gather(*(one(k) for k in range(n)))
    wall = time.perf_counter() - t0
    return stats(samples) | {"unexpected": unexpected, "requests_per_s": round(len(samples) / wall, 1)}


class Stream:
    """The real-time ingestion phase: synthetic wearables emit on schedule; each window is timed to its commit."""

    def __init__(self, b: Bench) -> None:
        self.b = b
        self.ing = b.runtime.telemetry.ingestion
        self.peers = {w.ref.device_id: ref for ref, w in b.runtime.devices.gateway.workers.items()}
        self.sub = self.ing.bus.subscribe(capacity=65_536)

    async def stretch(self, seconds: float) -> dict[str, Any]:
        emitted: dict[tuple[str, int], int] = {}
        commit: list[int] = []

        async def consume() -> None:
            while True:
                c = await self.sub.get()
                if isinstance(c.record, InferenceWindowRecord):
                    at = emitted.pop((self.peers.get(c.device_id, ""), c.record.window.device_seq), None)
                    if at is not None:
                        commit.append(time.perf_counter_ns() - at)

        before = self.counts()
        consumer = asyncio.get_running_loop().create_task(consume())
        lag = LoopProbe()
        lag.start()
        order = sorted(self.peers.values())
        begin, cpu = time.perf_counter(), time.process_time()
        devices = len(order)
        total = int(seconds * devices / STEP_S)
        for tick in range(total):
            await asyncio.sleep(max(0.0, begin + tick * STEP_S / devices - time.perf_counter()))
            peer = order[tick % len(order)]
            emitted[(peer, self.b.transport.wearables[peer].next_inference_seq)] = time.perf_counter_ns()
            self.b.transport.emit(peer, 1)
        with contextlib.suppress(TimeoutError):
            await wait_for(lambda: not emitted, timeout=30)
        consumer.cancel()
        after = self.counts()
        wall, used = time.perf_counter() - begin, time.process_time() - cpu
        gateway = self.b.runtime.devices.gateway
        return {
            "seconds": round(wall, 1),
            "process_cpu_fraction": round(used / wall, 4),
            "queue_saturation": self.ing.counters.get("queue_saturation"),
            "callback_overflows": gateway.counters.get("callback_overflows"),
            "windows_emitted": total,
            "windows_not_committed": len(emitted),
            "stored": {k: after[k] - before[k] for k in after},
            "notification_to_commit": stats(commit),
            "event_loop_lag": await lag.stop(),
        }

    def counts(self) -> dict[str, int]:
        ids = tuple(self.peers)
        marks = ",".join("?" * len(ids))
        with self.b.runtime.telemetry.store.reader().snapshot() as conn:
            windows, conflicts, distinct = conn.exec_driver_sql(
                "SELECT count(*), coalesce(sum(is_conflict), 0), count(DISTINCT record_key || device_pk) FROM records "  # noqa: S608  # nosec B608
                "WHERE record_type = 'inference' AND device_pk IN "
                f"(SELECT id FROM devices WHERE device_id IN ({marks}))",
                ids,
            ).one()
        lost = self.ing.counters.get("records_lost")
        return {"windows": windows, "conflicts": conflicts, "distinct_windows": distinct, "records_lost": lost}


async def contention(root: Path, seconds: float, where: Path) -> dict[str, Any]:
    data = populated(root, "large", where)
    sid = data["session"]
    base = f"/sessions/{sid}"
    transport = AdvertisingTransport()
    wearables(transport, DEVICES)
    async with application(root, transport) as b:
        for _ in range(4):
            await b.enrol(["read", "write", "admin"])
        await register_all(b, DEVICES)
        await wait_for(lambda: len(streaming(b)) >= DEVICES, timeout=60)
        stream = Stream(b)
        res = Resources()
        quiet = await stream.stretch(seconds)
        probe = WriterProbe(stream.ing)
        samples: dict[str, list[int]] = {}
        unexpected = 0
        stopped = asyncio.Event()

        async def client(i: int) -> None:
            """Reads a history view about four times a second and adds an annotation every second."""
            nonlocal unexpected
            calls = {
                "list_sessions": (bench_get(b, "/sessions", i, origin="simulated"), 200),
                "list_session_inferences": (bench_get(b, f"{base}/inferences", i), 200),
                "list_session_gaps": (bench_get(b, f"{base}/gaps", i), 200),
                "create_session_annotation": (annotator(b, sid, i), 201),
            }
            await asyncio.sleep(0.06 * i)
            while not stopped.is_set():
                for op, (call, status) in calls.items():
                    t0 = time.perf_counter_ns()
                    r = await call()
                    samples.setdefault(op, []).append(time.perf_counter_ns() - t0)
                    unexpected += r.status_code != status
                    await asyncio.sleep(0.25)

        clients = [asyncio.create_task(client(i)) for i in range(4)]
        t0 = time.perf_counter()
        loaded = await stream.stretch(seconds)
        wall = time.perf_counter() - t0
        stopped.set()
        await asyncio.gather(*clients)
        size = b.runtime.telemetry.store.database_bytes()
        result = {
            "dataset": data,
            "without_api_load": quiet,
            "with_api_load": loaded,
            "api": {op: stats(v) for op, v in samples.items()} | {"unexpected": unexpected},
            "writer": probe.summary(wall),
            "resources": res.done(),
            "database_bytes_after": size,
        }
    return result | {"unfinished_at_shutdown": b.runtime.unfinished_at_shutdown}


async def storage(root: Path, where: Path) -> dict[str, Any]:
    """Bytes per annotation, with its indexes and page overhead, from the growth of the pages in use; the difference
    between the series with and without a key is an idempotency record."""
    populated(root, "medium", where)
    out: dict[str, Any] = {"annotations_per_step": ANNOTATIONS}
    async with application(root, AdvertisingTransport()) as b:
        await b.enrol(["read", "write"])
        store = b.runtime.telemetry.store
        listed = need(await bench_get(b, "/sessions", origin="simulated", limit=100)(), 200).json()["items"]
        free = iter([s["session_id"] for s in listed])  # a session holds a limited number of annotations

        def pages() -> int:
            with store.reader().snapshot() as conn:
                count, free, size = (
                    int(conn.exec_driver_sql(f"PRAGMA {name}").scalar_one())
                    for name in ("page_count", "freelist_count", "page_size")
                )
                return (count - free) * size

        for label, text, keyed in (
            ("80 characters, no key", "x" * 80, False),
            ("80 characters, with key", "x" * 80, True),
            ("500 characters, no key", "x" * 500, False),
            ("500 four-byte characters, no key", "\U0001f642" * 500, False),
        ):
            before = pages()
            t0 = time.perf_counter()
            for i in range(ANNOTATIONS):
                if i % store.config.max_annotations_per_session == 0:
                    sid = next(free)
                body = {"occurred_at": "2026-12-01T09:12:00Z", "category": "activity", "text": text}
                key = f"storage-{i:012d}" if keyed else None
                need(await b.client.post(f"{API}/sessions/{sid}/annotations", json=body, headers=b.h(0, key)), 201)
            grown = pages() - before
            out[label] = {
                "bytes_per_annotation": round(grown / ANNOTATIONS, 1),
                "per_second": round(ANNOTATIONS / (time.perf_counter() - t0), 1),
            }
        out["max_database_bytes"] = store.config.max_database_bytes
    return out


# ------------------------------------------------------------------------------------------------- verdicts
def verdicts(run: dict[str, Any]) -> dict[str, Any]:
    v: dict[str, Any] = {}

    def rule(name: str, observed: Any, met: bool) -> None:
        v[name] = {"observed": observed, "met": bool(met), "status": THRESHOLDS[name]["status"]}

    sets = {n: run[n] for n in DATASETS if n in run}
    failed = [n for n, s in run.items() if isinstance(s, dict) and s.get("failed")]
    if failed:
        return {"sections_completed": {"observed": failed, "met": False, "status": "approved"}}

    def worst(kinds: tuple[str, ...]) -> tuple[float, str]:
        return max((s["p95_ms"], f"{n}: {op}") for n, d in sets.items() for k in kinds for op, s in d[k].items())

    if sets:
        p95, where = worst(("operations",))
        rule("S1_route_p95_ms", [p95, where], p95 <= THRESHOLDS["S1_route_p95_ms"]["max"])
        p95, where = worst(("operations", "variants"))
        rule("S2_any_series_p95_ms", [p95, where], p95 <= THRESHOLDS["S2_any_series_p95_ms"]["max"])
        four = max(d["concurrent_mixed_reads"]["4"]["p95_ms"] for d in sets.values())
        rule("S10_concurrent_p95_ms_at_4", four, four <= THRESHOLDS["S10_concurrent_p95_ms_at_4"]["max"])
    kinds = ("operations", "variants", "concurrent_mixed_reads")
    errors = sum(s["unexpected"] for d in sets.values() for k in kinds for s in d[k].values())
    if "contention" in run:
        c = run["contention"]
        errors += c["api"]["unexpected"]
        loaded, quiet = c["with_api_load"], c["without_api_load"]
        complete = all(
            s["windows_not_committed"] == 0
            and s["stored"] == {"windows": n, "conflicts": 0, "distinct_windows": n, "records_lost": 0}
            for s in (loaded, quiet)
            for n in (s["windows_emitted"],)
        )
        rule("S4_telemetry_complete", [quiet["stored"], loaded["stored"]], complete)
        n2c = loaded["notification_to_commit"]
        rule("S5_commit_p95_s", n2c["p95_ms"] / 1e3, n2c["p95_ms"] / 1e3 <= THRESHOLDS["S5_commit_p95_s"]["max"])
        rule("S6_commit_max_s", n2c["max_ms"] / 1e3, n2c["max_ms"] / 1e3 <= THRESHOLDS["S6_commit_max_s"]["max"])
        rise = (n2c["p95_ms"] - quiet["notification_to_commit"]["p95_ms"]) / 1e3
        rule("S7_p95_increase_s", round(rise, 4), rise <= THRESHOLDS["S7_p95_increase_s"]["max"])
        rule("S12_cpu_without_api_load", quiet["process_cpu_fraction"], quiet["process_cpu_fraction"] <= 0.10)
        overflow = loaded["queue_saturation"] + loaded["callback_overflows"]
        rule("S13_no_saturation", overflow, overflow == 0)
        write = c["api"]["create_session_annotation"]["p95_ms"]
        rule("S9_annotation_p95_ms", write, write <= THRESHOLDS["S9_annotation_p95_ms"]["max"])
    rule("S3_no_errors", errors, errors == 0)
    peaks = [s["resources"]["peak_working_set_mb"] for s in run.values() if isinstance(s, dict) and "resources" in s]
    if peaks:
        rule("S8_peak_working_set_mb", max(peaks), max(peaks) <= THRESHOLDS["S8_peak_working_set_mb"]["max"])
    if {"small", "large"} <= sets.keys():
        # the pages of 200 are full only in the larger sets, so the comparison uses lists full in both
        op = "list_session_inferences"
        small = sets["medium" if "medium" in sets else "small"]["operations"][op]["p95_ms"]
        ratio = round(sets["large"]["operations"][op]["p95_ms"] / small, 2)
        rule("S11_large_to_small", ratio, ratio <= THRESHOLDS["S11_large_to_small"]["max"])
    return v


# ---------------------------------------------------------------------------------------------------- driver
def child(name: str, out: Path, seconds: float, where: Path) -> int:
    base = Path(tempfile.mkdtemp(prefix="auralis-session-benchmark-"))
    try:
        if name in DATASETS:
            result = asyncio.run(operations(base / "store", name, where))
        elif name == "contention":
            result = asyncio.run(contention(base / "store", seconds, where))
        else:
            result = asyncio.run(storage(base / "store", where))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return 0


def spawn(name: str, seconds: float, scratch: Path, where: Path) -> dict[str, Any]:
    target, err = scratch / f"{name}-{time.monotonic_ns()}.json", scratch / f"{name}.stderr"
    args = [sys.executable, str(Path(__file__).resolve()), "--child", name, "--child-out", str(target)]
    args += ["--stream-seconds", str(seconds), "--datasets", str(where)]
    t0 = time.perf_counter()
    with err.open("wb") as e:
        rc = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=e, check=False).returncode  # nosec B603
    if rc != 0 or not target.exists():
        tail = err.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        return {"failed": True, "exit_code": rc, "stderr_tail": tail}
    result: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    return result | {"section_wall_s": round(time.perf_counter() - t0, 1)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sections", nargs="*", default=list(SECTIONS), choices=SECTIONS)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--stream-seconds", type=float, default=120.0, help="length of each real-time stretch")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--child", choices=SECTIONS, help=argparse.SUPPRESS)
    parser.add_argument("--child-out", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--populate", choices=tuple(DATASETS), help=argparse.SUPPRESS)
    parser.add_argument("--datasets", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.populate:
        target = args.datasets / args.populate
        description = populate(target / "store", args.populate)
        (target / "dataset.json").write_text(json.dumps(description), encoding="utf-8")
        return 0
    if args.child:
        return child(args.child, args.child_out, args.stream_seconds, args.datasets)
    scratch = Path(tempfile.mkdtemp(prefix="auralis-session-benchmark-runs-"))
    runs: list[dict[str, Any]] = []
    needs = {"contention": "large", "storage": "medium"}
    try:
        print("writing the data sets", file=sys.stderr, flush=True)
        prepare({needs.get(name, name) for name in args.sections}, scratch / "datasets")
        for i in range(args.runs):
            run: dict[str, Any] = {}
            started = datetime.now(UTC).isoformat(timespec="seconds")
            for name in args.sections:
                print(f"pass {i + 1}: {name}", file=sys.stderr, flush=True)
                run[name] = spawn(name, args.stream_seconds, scratch, scratch / "datasets")
            runs.append({"started_at": started, "verdicts": verdicts(run)} | run)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    report = {
        "evidence": EVIDENCE_LABEL,
        "environment": environment(),
        "thresholds": THRESHOLDS,
        "requests_per_series": REQUESTS,
        "warm_up_requests_per_series": 50,
        "runs": runs,
        "all_met": all(x["met"] for r in runs for x in r["verdicts"].values()),
    }
    text = json.dumps(report, indent=1, default=str)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0 if report["all_met"] else 1


if __name__ == "__main__":
    sys.exit(main())
