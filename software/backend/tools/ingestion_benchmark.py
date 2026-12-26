"""Ingestion benchmark of the gateway pipeline with synthetic wearables (no device, no radio).

    .venv\\Scripts\\python.exe tools\\ingestion_benchmark.py                         # both runs, JSON report
    .venv\\Scripts\\python.exe tools\\ingestion_benchmark.py --realtime-minutes 2    # shorter real-time run
    .venv\\Scripts\\python.exe tools\\ingestion_benchmark.py --out report.json       # also write the report

Path under test: synthetic notifications -> gateway worker (bounded queue) -> BLE decoder, reassembly and
DeviceLink admission -> mapping -> ingestion (bounded queue, batching, single writer thread) -> encrypted store
(SQLCipher, WAL, keys protected with Windows DPAPI under a benchmark-specific entropy, in a fresh temporary
directory) -> committed-record bus. Production defaults are used for ingestion (1024-envelope queue, batches of up
to 64 records, 250 ms flush interval) and the gateway (0.5 s tick, 256-notification queue).

Workload per device: 120 minutes of device operation as the as-built firmware produces it - one inference window
every 5 s (1440), DEVICE_STATUS every 10 s (720), COMM_DIAG every 30 s (240), a button event every 5 min (24) and
one SESSION_START: 2425 records. Four devices (the design limit) run concurrently.

Three runs, reported separately:

* **Accelerated.** Device time is advanced by the script, not by a clock: all 120 device-minutes per device are
  delivered as fast as backpressure allows (one minute of device time per device, then wait until the gateway
  queues are drained). "Acceleration" is device time divided by wall-clock time. It measures throughput and
  completeness, not real-time behaviour.
* **Real time.** Each device emits one window every 5 s of wall-clock time (staggered) for ``--realtime-minutes``;
  latency is measured per inference window from the moment its notification is delivered to the gateway until the
  committed record is published (after the transaction commits). The ingestion-side part of it (enqueue to commit)
  and the duration of each write are reported beside it; the difference is gateway processing (reassembly, decoding,
  admission, mapping).
* **Recovery.** At the same design load, every link is dropped while the devices keep producing (the firmware does
  not buffer: what is produced without a session is reported as missed in the next SESSION_START), then storage
  fails every write until the fault is cleared while the devices keep producing at one window per device per second.
  Reconnection time, loss accounting and the time to healthy storage are measured from outside the pipeline.

In every run the ingestion queue depth and each gateway notification queue depth are sampled every 50 ms (peak
occupancy), and the saturation and overflow counters are reported.

Acceptance criteria (fixed before the first run; the report states each with its observed value):

* A1 completeness: every device's records stored exactly as produced (counts per type), with no loss, no gap,
  no duplicate, no conflict and a clean integrity summary.
* A2 accelerated throughput: at least 10x real time for four devices.
* A3 bounded memory: peak working set at most 300 MB; growth between the first and last quarter of the
  accelerated run at most 25 MB.
* A4 real-time latency: notification-to-commit p95 at most 1.0 s and maximum at most 2.0 s.
* A5 real-time cost: average process CPU at most 10 % of one core.
* A6 queues: no ingestion-queue saturation and no gateway notification-queue overflow in the accelerated and the
  real-time runs.
* A7 link loss: every dropped link is streaming again within 5 s (reconnection policy: first retry after 1 s, plus
  or minus 10 % jitter); every window produced while disconnected is reported missed by its device and recorded as
  a device-reported gap, exactly; every window produced while connected is stored.
* A8 storage outage: every record received during the outage is either committed or counted as lost, and the lost
  count equals the records of the ``gateway_ingestion_loss`` gaps written after recovery; storage is healthy again
  at most 2 s after the next recovery attempt is due (recovery interval 5 s), i.e. within 7 s of the fault clearing.

Limitations: synthetic input on one machine; no radio, connection-interval, packet-loss or power behaviour is
modelled, and nothing here may be extrapolated to them. Disk and antivirus behaviour of the machine affect the
numbers. The real-time run is short compared with a day of use.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import json
import os
import platform
import random
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "tests"))  # the synthetic wearable is test support, not part of the package

from sqlalchemy.exc import OperationalError  # noqa: E402

from _synthetic import ScriptedTransport, SyntheticWearable  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.domain.common import DataOrigin  # noqa: E402
from auralis_backend.domain.records import InferenceWindowRecord  # noqa: E402
from auralis_backend.domain.sessions import ConnectionState  # noqa: E402
from auralis_backend.gateway.service import GatewayConfig, GatewayService  # noqa: E402
from auralis_backend.ingestion.service import IngestionConfig, IngestionService  # noqa: E402
from auralis_backend.persistence.engine import open_encrypted  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, StorageState, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402

EVIDENCE_LABEL = "SYNTHETIC workload over a simulated transport on one machine; not device, radio or power evidence"
SIM = frozenset({DataOrigin.SIMULATED})
DEVICES = 4
DEVICE_MINUTES = 120
STEP_S = 5
WINDOWS = DEVICE_MINUTES * 60 // STEP_S  # 1440
SAMPLE_INTERVAL_S = 0.05  # queue occupancy sampling (see Occupancy)
EXPECTED = {
    "session_start": 1,
    "inference": WINDOWS,
    "device_status": WINDOWS // 2,
    "comm_diag": WINDOWS // 6,
    "event": WINDOWS // 60,
}
CRITERIA = {
    "A2_min_acceleration": 10.0,
    "A3_max_peak_working_set_mb": 300.0,
    "A3_max_growth_mb": 25.0,
    "A4_max_p95_s": 1.0,
    "A4_max_s": 2.0,
    "A5_max_cpu_fraction": 0.10,
    "A7_max_reconnect_s": 5.0,
    "A8_max_recovery_margin_s": 2.0,
}


# ------------------------------------------------------------------------------------------------ machine
class _Pmc(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def memory_mb() -> tuple[float, float]:
    """(working set, peak working set) of this process in MB (Windows)."""
    pmc = _Pmc()
    pmc.cb = ctypes.sizeof(_Pmc)
    windll: Any = ctypes.WinDLL  # type: ignore[attr-defined,unused-ignore]
    k32, psapi = windll("kernel32"), windll("psapi")
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Pmc), ctypes.c_ulong]
    if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return float("nan"), float("nan")
    return pmc.WorkingSetSize / 2**20, pmc.PeakWorkingSetSize / 2**20


def machine(store: TelemetryStore) -> dict[str, Any]:
    key = store._key
    if key is None:
        raise RuntimeError("the store is not open")
    conn = open_encrypted(store.db_path, key, read_only=True)
    try:
        cipher = conn.execute("PRAGMA cipher_version").fetchone()[0]
        sqlite = conn.execute("SELECT sqlite_version()").fetchone()[0]
    finally:
        conn.close()
    return {
        "platform": platform.platform(),
        "processor": platform.processor(),
        "logical_cpus": os.cpu_count(),
        "python": sys.version.split()[0],
        "sqlite": sqlite,
        "sqlcipher": cipher,
    }


def percentile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    rank = max(0, min(len(sorted_values) - 1, int(q * len(sorted_values) + 0.999999) - 1))
    return sorted_values[rank]


async def until(pred: Callable[[], bool], timeout: float = 120.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise TimeoutError("condition not reached")
        await asyncio.sleep(0.005)


# ------------------------------------------------------------------------------------------------- runs
class Rig:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.t = ScriptedTransport()

    async def start(self) -> None:
        protector = DpapiProtector(entropy=b"auralis-backend/benchmark/v1")
        self.store = TelemetryStore(StorageConfig(self.root, min_free_bytes=256 * 2**20), protector)
        await asyncio.to_thread(self.store.open)
        self.store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
        self.ing = IngestionService(self.store, IngestionConfig())
        self.ing.start()
        # Seeded jitter.
        self.gw = GatewayService(self.t, self.store, self.ing, config=GatewayConfig(), rng=random.Random(1))  # noqa: S311  # nosec B311
        self.gw.start()
        self.peers = []
        for i in range(DEVICES):
            peer = f"bench-{i}"
            self.t.add(peer, SyntheticWearable(event_every=60, info=_info(i)))
            self.peers.append(peer)
            await self.gw.add_device(peer)
        await until(lambda: all(w.link.state is ConnectionState.STREAMING for w in self.gw.workers.values()))

    def drained(self) -> bool:
        return self.ing.idle and all(w.status()["pending_notifications"] == 0 for w in self.gw.workers.values())

    async def stop(self) -> None:
        await self.gw.stop(timeout_s=10)
        await self.ing.stop(timeout_s=30)
        await asyncio.to_thread(self.store.close)

    def completeness(self) -> dict[str, Any]:
        rd = self.store.reader()
        per_device = {
            w.slot: rd.record_counts(origins=SIM, device_id=w.ref.device_id) for w in self.gw.workers.values()
        }
        counters = self.ing.snapshot()["counters"]
        integrity = rd.integrity_summary()
        gaps = sum(len(rd.device_gaps(w.ref.device_id)) for w in self.gw.workers.values())
        exact = all(c == EXPECTED for c in per_device.values())
        clean = (
            counters["records_lost"] == 0
            and counters["records_duplicate"] == 0
            and counters["records_conflict"] == 0
            and gaps == 0
            and all(v == 0 for v in integrity.values())
        )
        return {
            "per_device": per_device,
            "expected_per_device": EXPECTED,
            "gaps": gaps,
            "integrity": integrity,
            "ingestion_counters": counters,
            "ok": exact and clean,
        }


class Occupancy:
    """Peak queue occupancy, sampled every 50 ms on the event loop (a peak shorter than that can be missed).

    Not shorter: on Windows the event loop treats a timer due within its clock resolution (15.6 ms) as ready, so a
    10 ms sampler next to the 5 ms drain poll kept the loop from ever blocking (13 000 samples/s, measured) and
    starved the pipeline under test."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.ingestion_peak = 0
        self.gateway_peak = 0
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        while True:
            self.sample()
            await asyncio.sleep(SAMPLE_INTERVAL_S)

    def sample(self) -> None:
        self.ingestion_peak = max(self.ingestion_peak, self.rig.ing.queue_depth)
        pending = [w.status()["pending_notifications"] for w in self.rig.gw.workers.values()]
        self.gateway_peak = max(self.gateway_peak, max(pending, default=0))

    async def stop(self) -> dict[str, Any]:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self.sample()
        return {
            "peak_ingestion_queue_depth": self.ingestion_peak,
            "ingestion_queue_capacity": self.rig.ing.config.queue_capacity,
            "ingestion_queue_saturation": self.rig.ing.counters.get("queue_saturation"),
            "peak_gateway_notification_queue_depth": self.gateway_peak,
            "gateway_notification_queue_capacity": self.rig.gw.config.notification_queue_capacity,
            "gateway_callback_overflows": self.rig.gw.counters.get("callback_overflows"),
        }


def _info(i: int) -> Any:
    from _wire import Info  # noqa: PLC0415 - test support, imported after the path is set

    return Info(boot_id=0xB0071D01 + i)


async def accelerated(root: Path) -> dict[str, Any]:
    rig = Rig(root)
    await rig.start()
    occ = Occupancy(rig)
    occ.start()
    samples: list[tuple[float, float]] = []
    cpu0, wall0 = time.process_time(), time.perf_counter()
    per_chunk = 60 // STEP_S  # one minute of device time per device per round
    for minute in range(DEVICE_MINUTES):
        for peer in rig.peers:
            rig.t.emit(peer, per_chunk)
        await until(rig.drained)
        samples.append((time.perf_counter() - wall0, memory_mb()[0]))
        del minute
    await until(rig.drained)
    await asyncio.sleep(0.5)  # the last flush interval
    await until(rig.drained)
    wall = time.perf_counter() - wall0
    cpu = time.process_time() - cpu0
    complete = rig.completeness()
    snap = rig.ing.snapshot()
    db_bytes = rig.store.database_bytes()
    _, peak = memory_mb()
    quarter = max(1, len(samples) // 4)
    first = sum(m for _, m in samples[:quarter]) / quarter
    last = sum(m for _, m in samples[-quarter:]) / quarter
    m = machine(rig.store)
    occupancy = await occ.stop()
    await rig.stop()
    device_seconds = DEVICES * DEVICE_MINUTES * 60
    records = sum(sum(c.values()) for c in complete["per_device"].values())
    return {
        "machine": m,
        "devices": DEVICES,
        "device_minutes_per_device": DEVICE_MINUTES,
        "records_stored": records,
        "wall_clock_s": round(wall, 3),
        "process_cpu_s": round(cpu, 3),
        "acceleration_vs_real_time": round(device_seconds / wall, 1),
        "records_per_wall_s": round(records / wall, 1),
        "commit_latency": snap["commit_latency"],
        "write_duration": snap["write_duration"],
        "batches_committed": snap["counters"]["batches_committed"],
        "database_bytes": db_bytes,
        "database_bytes_per_device_hour": round(db_bytes / (DEVICES * DEVICE_MINUTES / 60)),
        "working_set_mb_first_quarter": round(first, 1),
        "working_set_mb_last_quarter": round(last, 1),
        "peak_working_set_mb": round(peak, 1),
        "queues": occupancy,
        "completeness": complete,
    }


async def realtime(root: Path, minutes: float) -> dict[str, Any]:
    rig = Rig(root)
    await rig.start()
    sub = rig.ing.bus.subscribe(capacity=65_536)
    emitted: dict[tuple[str, int], float] = {}
    latencies: list[float] = []
    by_device = {w.ref.device_id: w.peer_ref for w in rig.gw.workers.values()}

    async def consume() -> None:
        while True:
            c = await sub.get()
            rec = c.record
            if isinstance(rec, InferenceWindowRecord):
                key = (by_device[c.device_id], rec.window.device_seq)
                if key in emitted:
                    latencies.append(time.perf_counter() - emitted.pop(key))

    consumer = asyncio.get_running_loop().create_task(consume())
    occ = Occupancy(rig)
    occ.start()
    cpu0, wall0 = time.process_time(), time.perf_counter()
    mem0 = memory_mb()[0]
    end = wall0 + minutes * 60
    stagger = STEP_S / DEVICES
    tick = 0
    while time.perf_counter() < end:
        peer = rig.peers[tick % DEVICES]
        seq = rig.t.wearables[peer].next_inference_seq
        emitted[(peer, seq)] = time.perf_counter()
        rig.t.emit(peer, 1)
        tick += 1
        await asyncio.sleep(max(0.0, wall0 + tick * stagger - time.perf_counter()))
    await until(lambda: not emitted, timeout=30)
    wall = time.perf_counter() - wall0
    cpu = time.process_time() - cpu0
    consumer.cancel()
    mem1, peak = memory_mb()
    complete_windows = rig.store.reader().record_counts(origins=SIM).get("inference", 0)
    occupancy = await occ.stop()
    snap = rig.ing.snapshot()
    await rig.stop()
    lat = sorted(latencies)
    return {
        "wall_clock_s": round(wall, 1),
        "windows_emitted": tick,
        "windows_stored": complete_windows,
        "latency_samples": len(lat),
        "notification_to_commit_s": {
            "p50": percentile(lat, 0.50),
            "p95": percentile(lat, 0.95),
            "p99": percentile(lat, 0.99),
            "max": lat[-1] if lat else None,
        },
        "enqueue_to_commit_ms": snap["commit_latency"],
        "write_duration_ms": snap["write_duration"],
        "queues": occupancy,
        "process_cpu_fraction_of_one_core": round(cpu / wall, 4),
        "working_set_mb_start": round(mem0, 1),
        "working_set_mb_end": round(mem1, 1),
        "peak_working_set_mb": round(peak, 1),
    }


LINK_LOSS_WINDOWS = 12  # one minute of device time produced per device while its link is down
GIVE_UP_S = 60.0  # a reconnection or recovery not seen by then is reported as not happening (the verdict fails)


async def recovery(root: Path) -> dict[str, Any]:
    rig = Rig(root)
    await rig.start()
    occ = Occupancy(rig)
    occ.start()
    workers = list(rig.gw.workers.values())
    rd = rig.store.reader()
    for peer in rig.peers:
        rig.t.emit(peer, LINK_LOSS_WINDOWS)
    await until(rig.drained)

    # Link loss: every link drops at once; the devices keep producing without a session.
    before = {w.slot: None if w.link.conn is None else w.link.conn.connection_id for w in workers}
    t0 = time.perf_counter()
    for peer in rig.peers:
        rig.t.active[peer].drop_link()
    for peer in rig.peers:
        rig.t.emit(peer, LINK_LOSS_WINDOWS)  # no session: the device counts these as missed
    reconnect_s: dict[str, float] = {}
    while len(reconnect_s) < len(workers) and time.perf_counter() - t0 < GIVE_UP_S:
        for w in workers:
            conn = w.link.conn
            if (
                w.slot not in reconnect_s
                and conn is not None
                and conn.connection_id != before[w.slot]
                and w.link.state is ConnectionState.STREAMING
            ):
                reconnect_s[w.slot] = round(time.perf_counter() - t0, 3)
        await asyncio.sleep(0.005)
    for peer in rig.peers:
        rig.t.emit(peer, LINK_LOSS_WINDOWS)
    await until(rig.drained)
    await asyncio.sleep(0.5)
    await until(rig.drained)
    reported = {
        w.slot: sum(
            g["records_missing"] or 0
            for g in rd.device_gaps(w.ref.device_id)
            if g["kind"] == "device_reported_missed" and g["record_type"] == "inference"
        )
        for w in workers
    }
    stored = {w.slot: rd.record_counts(origins=SIM, device_id=w.ref.device_id).get("inference", 0) for w in workers}

    # Storage outage: every write fails until the fault is cleared; the devices keep producing.
    ctr = rig.ing.counters
    received0, committed0, lost0 = ctr.get("records_received"), ctr.get("records_committed"), ctr.get("records_lost")
    real_write = rig.store.write_batch

    def failing(batch: Any) -> Any:
        raise OperationalError("COMMIT", {}, OSError("simulated disk I/O error"))

    rig.store.write_batch = failing  # type: ignore[method-assign]
    for peer in rig.peers:
        rig.t.emit(peer, LINK_LOSS_WINDOWS)
    await until(lambda: rig.store.state is StorageState.DEGRADED)
    await until(rig.drained)
    rig.store.write_batch = real_write  # type: ignore[method-assign]
    cleared = time.perf_counter()
    while rig.store.state is not StorageState.HEALTHY and time.perf_counter() - cleared < GIVE_UP_S:
        for peer in rig.peers:
            rig.t.emit(peer, 1)
        await asyncio.sleep(1.0)
    recovered_s = time.perf_counter() - cleared
    await until(rig.drained)
    await asyncio.sleep(0.5)
    await until(rig.drained)
    loss_gap_records = sum(
        g["records_missing"] or 0
        for w in workers
        for g in rd.device_gaps(w.ref.device_id)
        if g["kind"] == "gateway_ingestion_loss"
    )
    integrity = rd.integrity_summary()
    occupancy = await occ.stop()
    await rig.stop()
    return {
        "devices": DEVICES,
        "link_loss": {
            "reconnect_s": reconnect_s,
            "reconnect_max_s": max(reconnect_s.values()) if len(reconnect_s) == len(workers) else None,
            "windows_produced_while_disconnected_per_device": LINK_LOSS_WINDOWS,
            "device_reported_missed_inference": reported,
            "inference_stored": stored,
            "inference_expected_stored": 2 * LINK_LOSS_WINDOWS,
        },
        "storage_outage": {
            "records_received": ctr.get("records_received") - received0,
            "records_committed": ctr.get("records_committed") - committed0,
            "records_lost": ctr.get("records_lost") - lost0,
            "loss_gap_records": loss_gap_records,
            "recovery_interval_s": rig.ing.config.recovery_interval_s,
            "healthy_after_fault_cleared_s": round(recovered_s, 2),
        },
        "integrity": integrity,
        "queues": occupancy,
    }


def verdicts(acc: dict[str, Any], rt: dict[str, Any] | None, rec: dict[str, Any] | None = None) -> dict[str, Any]:
    c = CRITERIA
    growth = acc["working_set_mb_last_quarter"] - acc["working_set_mb_first_quarter"]
    out: dict[str, Any] = {
        "A1_completeness": {"observed": acc["completeness"]["ok"], "ok": acc["completeness"]["ok"]},
        "A2_acceleration": {
            "observed": acc["acceleration_vs_real_time"],
            "ok": acc["acceleration_vs_real_time"] >= c["A2_min_acceleration"],
        },
        "A3_memory": {
            "observed": {"peak_mb": acc["peak_working_set_mb"], "growth_mb": round(growth, 1)},
            "ok": acc["peak_working_set_mb"] <= c["A3_max_peak_working_set_mb"] and growth <= c["A3_max_growth_mb"],
        },
    }
    queue_runs = [acc["queues"]] + ([rt["queues"]] if rt is not None else [])
    out["A6_queues"] = {
        "observed": [
            {
                k: q[k]
                for k in (
                    "peak_ingestion_queue_depth",
                    "ingestion_queue_saturation",
                    "peak_gateway_notification_queue_depth",
                    "gateway_callback_overflows",
                )
            }
            for q in queue_runs
        ],
        "ok": all(q["ingestion_queue_saturation"] == 0 and q["gateway_callback_overflows"] == 0 for q in queue_runs),
    }
    if rec is not None:
        ll, so = rec["link_loss"], rec["storage_outage"]
        out["A7_link_loss"] = {
            "observed": {"reconnect_max_s": ll["reconnect_max_s"], "missed": ll["device_reported_missed_inference"]},
            "ok": ll["reconnect_max_s"] is not None
            and ll["reconnect_max_s"] <= c["A7_max_reconnect_s"]
            and all(
                v == ll["windows_produced_while_disconnected_per_device"]
                for v in ll["device_reported_missed_inference"].values()
            )
            and all(v == ll["inference_expected_stored"] for v in ll["inference_stored"].values())
            and all(v == 0 for v in rec["integrity"].values()),
        }
        out["A8_storage_outage"] = {
            "observed": so,
            "ok": so["records_lost"] > 0
            and so["records_received"] == so["records_committed"] + so["records_lost"]
            and so["loss_gap_records"] == so["records_lost"]
            and so["healthy_after_fault_cleared_s"] <= so["recovery_interval_s"] + c["A8_max_recovery_margin_s"],
        }
    if rt is not None:
        lat = rt["notification_to_commit_s"]
        out["A4_realtime_latency"] = {
            "observed": lat,
            "ok": lat["p95"] is not None and lat["p95"] <= c["A4_max_p95_s"] and lat["max"] <= c["A4_max_s"],
        }
        out["A5_realtime_cpu"] = {
            "observed": rt["process_cpu_fraction_of_one_core"],
            "ok": rt["process_cpu_fraction_of_one_core"] <= c["A5_max_cpu_fraction"],
        }
        out["A1_realtime_completeness"] = {
            "observed": {"emitted": rt["windows_emitted"], "stored": rt["windows_stored"]},
            "ok": rt["windows_emitted"] == rt["windows_stored"],
        }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--realtime-minutes", type=float, default=5.0, help="length of the real-time run (0: skip)")
    ap.add_argument("--out", type=Path, help="also write the JSON report here")
    a = ap.parse_args(argv)
    if sys.platform != "win32":
        print("the benchmark protects its keys with Windows DPAPI; it runs on Windows only", file=sys.stderr)
        return 2
    base = Path(tempfile.mkdtemp(prefix="auralis-benchmark-"))
    started = datetime.now(UTC)
    try:
        acc = asyncio.run(accelerated(base / "accelerated"))
        rt = asyncio.run(realtime(base / "realtime", a.realtime_minutes)) if a.realtime_minutes > 0 else None
        rec = asyncio.run(recovery(base / "recovery"))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    verdicts_doc = verdicts(acc, rt, rec)
    report: dict[str, Any] = {
        "evidence": EVIDENCE_LABEL,
        "started_at": started.isoformat(),
        "criteria": CRITERIA,
        "accelerated": acc,
        "realtime": rt,
        "recovery": rec,
        "verdicts": verdicts_doc,
    }
    passed = all(v["ok"] for v in verdicts_doc.values())
    report["passed"] = passed
    text = json.dumps(report, indent=2, default=str)
    print(text)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
