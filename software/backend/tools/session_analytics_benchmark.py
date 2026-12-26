"""Performance of the session analytics and trends, one operation at a time, and what their storage costs.

    .venv\\Scripts\\python.exe tools\\session_analytics_benchmark.py --daily DIR --one-boot DIR --out report.json

The histories are those of ``session_workload_benchmark.py --populate``: ``DIR`` of 30 daily sessions and, written with
``--one-boot``, one session of 30 days (518,400 windows). Each section runs in a fresh process, one after the other, on
a copy of its history. The application is the real one in one process, with the consent of a synthetic user and without
rate limits; the time of a request includes everything but the socket.

* ``operations``: each operation alone, by one reader. *First* is the first request for a session after the application
  started (nothing of it is in the page cache of the database); the others are repeated requests. The working set
  before and after a thousand summaries shows whether the memory grows.
* ``concurrent``: 1, 4 and 16 readers without pauses over a mix of the operations.
* ``ingestion``: the same mix by one paced reader while a synthetic device streams in real time.
* ``one_boot``: the longest session.
* ``indexes``: two copies of the daily history, one without what revision 0005 added: the counts by hour with their
  trigger, and two indexes. The same windows are committed to both in turn, one per batch, as ingestion does.

Thresholds were fixed before the first run. Those marked *proposed* are values of this benchmark, not requirements.
Everything is synthetic; no figure here describes a radio, a device or a production deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "tests"))  # the synthetic recordings are test support, not part of the package

from _analytics import play  # noqa: E402
from _devices import AdvertisingTransport  # noqa: E402
from _sessions import Recorder  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from device_api_benchmark import (  # noqa: E402
    ENTROPY,
    Bench,
    Resources,
    application,
    environment,
    register_all,
    stats,
    streaming,
    time_series,
    wait_for,
    wearables,
)
from ingestion_benchmark import memory_mb  # noqa: E402
from session_api_benchmark import EVIDENCE_LABEL, Stream, bench_get  # noqa: E402

Call = Callable[[], Awaitable[Any]]
SECTIONS = ("operations", "concurrent", "ingestion", "one_boot", "indexes")
CONCURRENCY = (1, 4, 16)
REQUESTS = 200
UNKNOWN_DEVICE = "dev_" + "0" * 24
THRESHOLDS: dict[str, Any] = {
    "fixed_at": "2026-12-24T13:09:13Z",
    "P1_session_24h_p95_ms": {"max": 100.0, "status": "proposed", "what": "summary of a 24-hour session"},
    "P2_session_30d_p95_ms": {"max": 1000.0, "status": "proposed", "what": "summary of a 30-day session"},
    "P3_trend_p95_ms": {"max": 150.0, "status": "proposed", "what": "7 days by the hour, 30 days by the day"},
    "P4_widest_trend_p95_ms": {"max": 200.0, "status": "proposed", "what": "366 hours, 366 days"},
    "P5_empty_p95_ms": {"max": 25.0, "status": "proposed", "what": "ranges and devices without records"},
    "P6_unexpected_answers": {"max": 0, "status": "proposed", "what": "failed requests, in every section"},
    "P7_memory_growth": {"max": 0.10, "status": "proposed", "what": "working set after 1,000 summaries"},
    "P8_commit_p95_ratio": {"max": 1.10, "status": "proposed", "what": "commit p95 with revision 0005 over without"},
    "P8_store_growth": {
        "max": 0.05,
        "status": "proposed",
        "what": "size of what revision 0005 added over that of the store",
    },
    "telemetry_complete": {"status": "approved", "what": "every window emitted during the reads stored once"},
}


class History:
    """The requests a history allows."""

    def __init__(self, b: Bench, dataset: dict[str, Any]) -> None:
        self.b, self.sessions, self.device = b, dataset["sessions"], dataset["device"]
        self.first_day = datetime.fromisoformat(dataset["first_day"]).replace(tzinfo=UTC)

    def summary(self, i: int = 0) -> Call:
        return bench_get(self.b, f"/sessions/{self.sessions[i % len(self.sessions)]}/analytics")

    def trend(
        self, bucket: str, count: int, *, offset_days: int = 0, device: str | None = None, cut: bool = False
    ) -> Call:
        """``count`` buckets. ``cut``: the range begins and ends inside an hour, as one that ends now does."""
        start = self.first_day + timedelta(days=offset_days)
        end = start + (timedelta(hours=count) if bucket == "hour" else timedelta(days=count))
        if cut:
            start, end = start + timedelta(minutes=33), end - timedelta(minutes=27)
        span: dict[str, Any] = {"from": f"{start:%Y-%m-%dT%H:%M:%SZ}", "to": f"{end:%Y-%m-%dT%H:%M:%SZ}"}
        return bench_get(self.b, "/analytics/trends", device_id=device or self.device, bucket=bucket, **span)

    def mix(self) -> list[Call]:
        return [self.summary(3), self.trend("hour", 168), self.summary(17), self.trend("day", 30, cut=True)]


async def first_requests(calls: list[Call]) -> dict[str, Any]:
    samples, unexpected = [], 0
    for call in calls:
        t0 = time.perf_counter_ns()
        r = await call()
        samples.append(time.perf_counter_ns() - t0)
        unexpected += r.status_code != 200
    return stats(samples) | {"unexpected": unexpected}


async def operations(root: Path, dataset: dict[str, Any]) -> dict[str, Any]:
    async with application(root, AdvertisingTransport(), consents=("local_storage", "analytics")) as b:
        await b.enrol(["read"])
        h, res = History(b, dataset), Resources()
        out: dict[str, Any] = {
            "session 24 h, first": await first_requests([h.summary(i) for i in range(len(h.sessions))])
        }
        series = {
            "session 24 h": h.summary(3),
            "trend 7 days hourly": h.trend("hour", 168),
            "trend 30 days daily": h.trend("day", 30),
            "trend 7 days hourly, cut ends": h.trend("hour", 168, cut=True),
            "trend 30 days daily, cut ends": h.trend("day", 30, cut=True),
            "trend 366 hours": h.trend("hour", 366),
            "trend 366 hours, cut ends": h.trend("hour", 366, cut=True),
            "trend 366 days": h.trend("day", 366),
            "trend one hour (sparse)": h.trend("hour", 1),
            "trend without records": h.trend("day", 30, offset_days=400),
            "trend of an unknown device": h.trend("day", 30, device=UNKNOWN_DEVICE),
        }
        for name, call in series.items():
            out[name] = await time_series(REQUESTS, call, 200, warmup=20)
            out[name]["answer_bytes"] = len((await call()).content)
        start = memory_mb()[0]
        many = await first_requests([h.summary(i) for i in range(1_000)])
        memory = {"start_mb": round(start, 1), "end_mb": round(memory_mb()[0], 1), "growth": memory_mb()[0] / start - 1}
        return {"series": out | {"a thousand summaries": many}, "memory": memory, "resources": res.done()}


async def readers(h: History, n: int) -> dict[str, Any]:
    mix, samples = h.mix(), []
    unexpected = 0

    async def one(k: int) -> None:
        nonlocal unexpected
        for j in range(400 // n):
            t0 = time.perf_counter_ns()
            r = await mix[(j + k) % len(mix)]()
            samples.append(time.perf_counter_ns() - t0)
            unexpected += r.status_code != 200

    t0 = time.perf_counter()
    await asyncio.gather(*(one(k) for k in range(n)))
    rate = len(samples) / (time.perf_counter() - t0)
    return stats(samples) | {"unexpected": unexpected, "requests_per_s": round(rate, 1)}


async def concurrent(root: Path, dataset: dict[str, Any]) -> dict[str, Any]:
    async with application(root, AdvertisingTransport(), consents=("local_storage", "analytics")) as b:
        await b.enrol(["read"])
        h, res = History(b, dataset), Resources()
        await readers(h, 1)  # warm-up
        return {"series": {str(n): await readers(h, n) for n in CONCURRENCY}, "resources": res.done()}


async def ingestion(root: Path, dataset: dict[str, Any], seconds: float) -> dict[str, Any]:
    transport = AdvertisingTransport()
    wearables(transport, 1)
    async with application(root, transport, consents=("local_storage", "analytics")) as b:
        await b.enrol(["read", "write", "admin"])
        await register_all(b, 1)
        await wait_for(lambda: len(streaming(b)) >= 1, timeout=60)
        h, stream = History(b, dataset), Stream(b)
        samples: list[int] = []
        unexpected, stopped = 0, asyncio.Event()

        async def reader() -> None:
            nonlocal unexpected
            for call in itertools.cycle(h.mix()):
                if stopped.is_set():
                    return
                t0 = time.perf_counter_ns()
                r = await call()
                samples.append(time.perf_counter_ns() - t0)
                unexpected += r.status_code != 200
                await asyncio.sleep(0.2)

        task = asyncio.create_task(reader())
        telemetry = await stream.stretch(seconds)
        stopped.set()
        await task
        return {"series": {"during ingestion": stats(samples) | {"unexpected": unexpected}}, "telemetry": telemetry}


async def one_boot(root: Path, dataset: dict[str, Any]) -> dict[str, Any]:
    async with application(root, AdvertisingTransport(), consents=("local_storage", "analytics")) as b:
        await b.enrol(["read"])
        h, res = History(b, dataset), Resources()
        out = {"session 30 days, first": await first_requests([h.summary()])}
        out["session 30 days"] = await time_series(30, h.summary(), 200, warmup=2)
        out["trend 30 days daily"] = await time_series(100, h.trend("day", 30), 200, warmup=5)
        body = (await h.summary()()).json()
        shape = {"windows": body["coverage"]["windows"], "episodes": len(body["alert_episodes"])}
        return {"series": out, "summary": shape, "resources": res.done()}


def indexes(root: Path, commits: int) -> dict[str, Any]:
    """``root`` holds two copies of the same history, ``with`` and ``without``."""
    added = (
        "TRIGGER tr_records_window_hours",
        "TABLE window_hours",
        "INDEX ix_records_window_outcome",
        "INDEX ix_records_withheld_reasons",
    )
    stores = {k: TelemetryStore(StorageConfig(root / k), DpapiProtector(entropy=ENTROPY)) for k in ("with", "without")}
    samples: dict[str, list[int]] = {k: [] for k in stores}
    warm_up = commits // 10
    try:
        recorders = {}
        for k, store in stores.items():
            store.open()
            store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
            if k == "without":
                with store._require_writer().begin() as conn:
                    for what in added:
                        conn.exec_driver_sql(f"DROP {what}")
                    free, pages = (
                        conn.exec_driver_sql(f"PRAGMA {p}").scalar_one() for p in ("freelist_count", "page_count")
                    )

            def timed(b: Any, store: TelemetryStore = store, out: list[int] = samples[k]) -> Any:
                # The history holds the batch identifiers a new process gives out: it would take this for a repetition.
                b = replace(b, batch_id=f"overhead-{len(out)}-{uuid.uuid4().hex}")
                t0 = time.perf_counter_ns()
                result = store.write_batch(b)
                out.append(time.perf_counter_ns() - t0)
                if result.already_committed or result.inserted != sum(len(e.records) for e in b.envelopes):
                    raise RuntimeError("a timed batch was not stored")
                return result

            recorders[k] = Recorder(store, "overhead-1", origin="device_live", write=timed).boot()
            samples[k].clear()
        for i in range(warm_up + commits):
            for k in ("with", "without") if i % 2 else ("without", "with"):
                play(recorders[k], "NNPNW"[i % 5])
    finally:
        for store in stores.values():
            store.close()
    measured = {k: stats(v[warm_up:]) for k, v in samples.items()}
    return {
        "commit": measured,
        "p95_ratio": measured["with"]["p95_ms"] / measured["without"]["p95_ms"],
        "p50_ratio": measured["with"]["p50_ms"] / measured["without"]["p50_ms"],
        "index_pages": free,
        "store_pages": pages,
        "store_growth": free / (pages - free),
    }


# ------------------------------------------------------------------------------------------------- verdicts
def verdicts(run: dict[str, Any]) -> dict[str, Any]:
    ops, long, index = run["operations"], run["one_boot"], run["indexes"]
    p95 = {name: s["p95_ms"] for name, s in ops["series"].items()}
    failed = sum(s["unexpected"] for section in run.values() for s in section.get("series", {}).values())
    observed = {
        "P1_session_24h_p95_ms": max(p95["session 24 h"], p95["a thousand summaries"]),
        "P2_session_30d_p95_ms": long["series"]["session 30 days"]["p95_ms"],
        "P3_trend_p95_ms": max(v for k, v in p95.items() if k.startswith(("trend 7 days", "trend 30 days"))),
        "P4_widest_trend_p95_ms": max(v for k, v in p95.items() if k.startswith("trend 366")),
        "P5_empty_p95_ms": max(p95["trend without records"], p95["trend of an unknown device"]),
        "P6_unexpected_answers": failed,
        "P7_memory_growth": round(ops["memory"]["growth"], 4),
        "P8_commit_p95_ratio": round(index["p95_ratio"], 4),
        "P8_store_growth": round(index["store_growth"], 4),
    }
    out = {k: {"observed": v, "met": v <= THRESHOLDS[k]["max"]} for k, v in observed.items()}
    t = run["ingestion"]["telemetry"]
    whole = {
        "windows": t["windows_emitted"],
        "conflicts": 0,
        "distinct_windows": t["windows_emitted"],
        "records_lost": 0,
    }
    out["telemetry_complete"] = {"observed": t["stored"], "met": t["stored"] == whole}
    return {k: v | {"status": THRESHOLDS[k]["status"]} for k, v in out.items()}


# ---------------------------------------------------------------------------------------------------- driver
def child(name: str, a: argparse.Namespace) -> dict[str, Any]:
    source: Path = a.one_boot if name == "one_boot" else a.daily
    dataset = json.loads((source / "dataset.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="auralis-analytics-benchmark-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        if name == "indexes":
            for k in ("with", "without"):
                shutil.copytree(source / "store", root / k)
            return indexes(root, a.commits)
        shutil.copytree(source / "store", root / "store")
        if name == "ingestion":
            return asyncio.run(ingestion(root / "store", dataset, a.stream_seconds))
        section = {"operations": operations, "concurrent": concurrent, "one_boot": one_boot}[name]
        return asyncio.run(section(root / "store", dataset))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--one-boot", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--stream-seconds", type=float, default=60.0)
    parser.add_argument("--commits", type=int, default=1_000)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--child", choices=SECTIONS, help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    if a.child:
        a.out.write_text(json.dumps(child(a.child, a), indent=1), encoding="utf-8")
        return 0
    runs = []
    for i in range(a.runs):
        run: dict[str, Any] = {}
        started = datetime.now(UTC).isoformat(timespec="seconds")
        for name in SECTIONS:
            print(f"pass {i + 1}: {name}", file=sys.stderr, flush=True)
            part = a.out.with_name(f"{a.out.stem}-{i + 1}-{name}.json")
            args = [sys.executable, str(Path(__file__).resolve()), *(argv or sys.argv[1:]), "--child", name]
            subprocess.run([*args, "--out", str(part)], check=True)  # nosec B603
            run[name] = json.loads(part.read_text(encoding="utf-8"))
        runs.append({"started_at": started, "verdicts": verdicts(run)} | run)
    met = all(v["met"] for r in runs for v in r["verdicts"].values())
    report = {
        "evidence": EVIDENCE_LABEL,
        "consent": "of a synthetic user, given through the application",
        "environment": environment(),
        "thresholds": THRESHOLDS,
        "runs": runs,
        "all_met": met,
    }
    a.out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return 0 if met else 1


if __name__ == "__main__":
    sys.exit(main())
