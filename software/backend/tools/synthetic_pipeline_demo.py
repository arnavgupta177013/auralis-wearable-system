"""Synthetic end-to-end demonstration of the operational pipeline, without a wearable.

    .venv\\Scripts\\python.exe tools\\synthetic_pipeline_demo.py            # run, print the JSON report
    .venv\\Scripts\\python.exe tools\\synthetic_pipeline_demo.py --keep     # keep the encrypted demo store

Everything below the transport is the real code: the BLE protocol decoder and reassembly, DeviceLink admission and
compatibility policy, mapping, the gateway workers, ingestion, and the encrypted store (SQLCipher, keys protected
with Windows DPAPI under a demo-specific entropy, in a fresh temporary directory outside the repository). The
transport is the test suite's scripted synthetic wearable (``tests/_synthetic.py``): golden protocol vectors with
patched sequence numbers and device times, every message carrying the SYNTHETIC flag over a SIMULATED transport, so
everything stored has origin ``simulated``. Nothing here is device data, and nothing here is evidence about radio
behaviour, power, timing on hardware, or physiology.

Each scenario states what it checks; the report lists every check with its observed value. Exit status 0 when every
check holds, 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "tests"))  # the synthetic wearable is test support, not part of the package

from sqlalchemy.exc import OperationalError  # noqa: E402

from _synthetic import ScriptedTransport, SyntheticWearable  # noqa: E402
from _wire import Info  # noqa: E402
from auralis_backend.ble.reconnect import ReconnectPolicy  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.domain.common import DataOrigin  # noqa: E402
from auralis_backend.domain.sessions import ConnectionState, GapKind  # noqa: E402
from auralis_backend.gateway.service import GatewayConfig, GatewayService  # noqa: E402
from auralis_backend.ingestion.service import IngestionConfig, IngestionService  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector, KeyProtector  # noqa: E402
from auralis_backend.sync.feed import ChangeFeedReader, FeedScope  # noqa: E402

EVIDENCE_LABEL = (
    "SYNTHETIC: produced by a scripted synthetic wearable over a simulated transport; not device data, not a "
    "measurement of radio, power or physiological behaviour"
)
SIM = frozenset({DataOrigin.SIMULATED})
SCOPE = FeedScope(SIM)
FAST_RECONNECT = ReconnectPolicy(base_delay_s=0.05, max_delay_s=0.2, max_attempts=4, jitter_fraction=0.0)


@dataclass
class Scenario:
    name: str
    what: str
    checks: list[dict[str, Any]] = field(default_factory=list)

    def check(self, label: str, observed: Any, ok: bool) -> None:
        self.checks.append({"check": label, "observed": observed, "ok": bool(ok)})

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c["ok"] for c in self.checks)


async def until(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise TimeoutError("condition not reached")
        await asyncio.sleep(0.02)


class Pipeline:
    def __init__(self, root: Path, protector: KeyProtector) -> None:
        self.root = root
        self.protector = protector
        self.transport = ScriptedTransport()

    async def start(self, **gateway: Any) -> None:
        self.store = TelemetryStore(StorageConfig(self.root, min_free_bytes=64 * 1024 * 1024), self.protector)
        self.report = await asyncio.to_thread(self.store.open)
        self.store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
        self.ing = IngestionService(self.store, IngestionConfig(flush_interval_s=0.02, recovery_interval_s=0.2))
        self.ing.start()
        cfg: dict[str, Any] = {"tick_interval_s": 0.05, "reconnect": FAST_RECONNECT, "connect_timeout_s": 1.0}
        cfg.update(gateway)
        self.gw = GatewayService(
            self.transport,
            self.store,
            self.ing,
            config=GatewayConfig(**cfg),
            # Reconnect jitter, seeded for reproducibility.
            rng=random.Random(7),  # noqa: S311  # nosec B311
        )
        self.gw.start()

    async def stop(self) -> None:
        await self.gw.stop(timeout_s=5)
        await self.ing.stop(timeout_s=5)
        await asyncio.to_thread(self.store.close)

    def idle(self) -> bool:
        workers = self.gw.workers.values()
        return self.ing.idle and all(w.status()["pending_notifications"] == 0 for w in workers)

    async def settle(self) -> None:
        """Wait until the gateway has fed everything through the gate and ingestion has committed it."""
        for _ in range(3):
            await until(self.idle)
            await asyncio.sleep(0.1)

    async def streaming(self, peer: str) -> Any:
        w = self.gw.workers[peer]
        await until(lambda: peer in self.transport.active and w.link.state is ConnectionState.STREAMING)
        return w

    def gaps(self, device_id: str, kind: GapKind) -> list[dict[str, Any]]:
        return [g for g in self.store.reader().device_gaps(device_id) if g["kind"] == kind.value]


async def run(root: Path, protector: KeyProtector) -> list[Scenario]:  # noqa: PLR0915 - one linear story
    out: list[Scenario] = []
    p = Pipeline(root, protector)
    await p.start()
    rd = p.store.reader

    # 1 ------------------------------------------------------------------------------------------------
    s = Scenario("compatible_device_streams", "DEVICE_INFO -> compatibility -> SESSION_START -> windows stored")
    wear = p.transport.add("syn-a", SyntheticWearable(event_every=6))
    w = await p.gw.add_device("syn-a")
    await p.streaming("syn-a")
    p.transport.emit("syn-a", 24)  # two minutes of device time
    await p.settle()
    counts = rd().record_counts(origins=SIM)
    s.check("records by type", counts, counts.get("inference") == 24 and counts.get("session_start") == 1)
    s.check("no other origin stored", rd().record_counts(origins=frozenset(DataOrigin) - SIM), True)
    [conn] = rd().connections(w.ref.device_id)
    s.check("connection verdict", conn["verdict"], conn["verdict"] == "compatible")
    out.append(s)

    # 2 ------------------------------------------------------------------------------------------------
    s = Scenario("link_loss_and_reconnect", "a lost link reconnects; windows produced meanwhile are reported missed")
    p.transport.active["syn-a"].drop_link()
    p.transport.emit("syn-a", 3)  # produced without a session: the firmware does not buffer
    await p.streaming("syn-a")
    p.transport.emit("syn-a", 2)
    await p.settle()
    missed = p.gaps(w.ref.device_id, GapKind.DEVICE_REPORTED_MISSED)
    s.check(
        "device-reported missed windows",
        [g["records_missing"] for g in missed],
        [g["records_missing"] for g in missed] == [3],
    )
    causes = [c["close_cause"] for c in rd().connections(w.ref.device_id)]
    s.check("first connection close cause", causes[0], causes[0] == "link_lost")
    out.append(s)

    # 3 ------------------------------------------------------------------------------------------------
    s = Scenario("malformed_and_duplicated_input", "a corrupted frame is rejected; duplicated fragments add nothing")
    before = rd().record_counts(origins=SIM).get("inference", 0)
    p.transport.send("syn-a", wear.malformed())
    p.transport.faults["syn-a"].duplicate_fragments = True
    p.transport.emit("syn-a", 2)
    p.transport.faults["syn-a"].duplicate_fragments = False
    p.transport.emit("syn-a", 1)
    await p.settle()
    rejected = p.gw.counters.get("rejected_protocol_error")
    s.check("protocol rejections counted", rejected, rejected >= 1)
    integrity = rd().integrity_summary()
    s.check("duplicate identity rows", integrity["duplicate_identity_rows"], integrity["duplicate_identity_rows"] == 0)
    after = rd().record_counts(origins=SIM).get("inference", 0)
    s.check("windows stored after the malformed frame", after - before, 1 <= after - before <= 3)
    out.append(s)

    # 4 ------------------------------------------------------------------------------------------------
    s = Scenario("incompatible_device_refused", "the retired as-designed P4 identity is decoded, never admitted")
    p.transport.add("syn-retired", SyntheticWearable(info=Info(board=4, hw_revision=4)))
    wr = await p.gw.add_device("syn-retired")
    await until(lambda: wr.finished_reason is not None)
    await p.settle()
    [rconn] = rd().connections(wr.ref.device_id)
    codes = [f["code"] for f in json.loads(rconn["compatibility_json"])["findings"] if f["severity"] == "rejection"]
    s.check("verdict", rconn["verdict"], rconn["verdict"] == "incompatible")
    s.check("rejection findings", codes, "retired_hardware_profile" in codes)
    s.check("not reconnected", p.transport.connects, wr.finished_reason == "incompatible")
    s.check("records stored for it", rd().sessions(device_id=wr.ref.device_id, origins=SIM), True)
    out.append(s)

    # 5 ------------------------------------------------------------------------------------------------
    s = Scenario("storage_outage", "an injected storage failure is accounted as loss and recorded once storage is back")
    real_write = p.store.write_batch
    failures = {"left": 50}

    def failing(batch: Any) -> Any:
        if failures["left"] > 0:
            failures["left"] -= 1
            raise OperationalError("INSERT", {}, Exception("injected: disk unavailable"))
        return real_write(batch)

    p.store.write_batch = failing  # type: ignore[method-assign]
    p.transport.emit("syn-a", 4)
    await until(lambda: p.ing.counters.get("records_lost") >= 4)
    state_during = p.store.state.value
    failures["left"] = 0
    await asyncio.sleep(0.3)  # the recovery interval
    p.transport.emit("syn-a", 1)
    await until(lambda: p.ing.counters.get("recoveries") >= 1)
    await p.settle()
    p.store.write_batch = real_write  # type: ignore[method-assign]
    loss = p.gaps(w.ref.device_id, GapKind.GATEWAY_INGESTION_LOSS)
    s.check("storage state during the outage", state_during, state_during == "degraded")
    s.check("records accounted as lost", p.ing.counters.get("records_lost"), p.ing.counters.get("records_lost") >= 4)
    s.check(
        "loss gaps recorded after recovery",
        sum(g["records_missing"] or 0 for g in loss),
        sum(g["records_missing"] or 0 for g in loss) >= 4,
    )
    s.check("storage state after recovery", p.store.state.value, p.store.state.value == "healthy")
    out.append(s)

    # 6 ------------------------------------------------------------------------------------------------
    s = Scenario("reboot_starts_a_new_session", "a device reset (new boot_id) closes the earlier recording session")
    p.transport.active["syn-a"].drop_link()
    wear.reboot(0xB0071D02)
    await p.streaming("syn-a")
    p.transport.emit("syn-a", 2)
    await p.settle()
    sessions = rd().sessions(device_id=w.ref.device_id, origins=SIM)
    s.check(
        "sessions (boot, state)",
        [(x["boot_id"], x["state"]) for x in sessions],
        [x["boot_id"] for x in sessions] == ["b0071d01", "b0071d02"],
    )
    s.check(
        "termination cause of the first",
        sessions[0]["termination_cause"],
        sessions[0]["termination_cause"] == "device_rebooted",
    )
    out.append(s)

    # 7 ------------------------------------------------------------------------------------------------
    s = Scenario("change_feed", "an internal consumer reads every change once, in commit order, with a signed cursor")
    feed = ChangeFeedReader(p.store)
    cursor, seen = feed.start(SCOPE), []
    while True:
        page = feed.read(cursor, SCOPE, limit=25)
        seen += [c.change_seq for c in page.changes]
        cursor = page.next_cursor
        if not page.has_more:
            break
    s.check("changes read", len(seen), len(seen) > 0 and seen == sorted(set(seen)))
    s.check("all changes of the scope", seen[-1] if seen else None, bool(seen) and seen[-1] == rd().max_change_seq())
    out.append(s)

    await p.stop()

    # 8 ------------------------------------------------------------------------------------------------
    s = Scenario("gateway_restart", "after a restart the device's boot history is restored from the encrypted store")
    wear.reboot(0xB0071D02)  # the same boot_id again, counters restarted: a reused boot identifier
    await p.start()
    w2 = await p.gw.add_device("syn-a")
    s.check("boot history restored", len(w2.link.boots), len(w2.link.boots) >= 2)
    s.check("clean shutdown recorded", p.report.unclean_shutdown, p.report.unclean_shutdown is False)
    interrupted = [
        g
        for x in p.store.reader().sessions(device_id=w2.ref.device_id, origins=SIM)
        for g in p.store.reader().session_gaps(x["session_id"], origins=SIM)
        if g["kind"] == "gateway_interrupted"
    ]
    s.check("interruption gaps after a clean stop", len(interrupted), interrupted == [])
    await p.streaming("syn-a")
    p.transport.emit("syn-a", 1)
    await p.settle()
    gens = [
        (x["boot_id"], x["boot_generation"]) for x in p.store.reader().sessions(device_id=w2.ref.device_id, origins=SIM)
    ]
    s.check("reused boot_id kept apart", gens, gens[-1] == ("b0071d02", 1))
    await p.stop()
    out.append(s)

    # 9 ------------------------------------------------------------------------------------------------
    s = Scenario("encrypted_at_rest", "no file of the store holds a plaintext marker of the stored identity")
    marker = Info().pin_profile.encode()
    files = [f for f in root.rglob("*") if f.is_file()]
    leaked = [f.name for f in files if marker in f.read_bytes()]
    s.check("files searched", len(files), len(files) >= 3)
    s.check("files holding the marker", leaked, leaked == [])
    out.append(s)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true", help="keep the encrypted demo store and print its location")
    a = ap.parse_args(argv)
    if sys.platform != "win32":
        print("the demonstration protects its keys with Windows DPAPI; it runs on Windows only", file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="auralis-synthetic-demo-")) / "store"
    started = datetime.now(UTC)
    try:
        scenarios = asyncio.run(run(root, DpapiProtector(entropy=b"auralis-backend/synthetic-demo/v1")))
    finally:
        if not a.keep:
            shutil.rmtree(root.parent, ignore_errors=True)
    report = {
        "evidence": EVIDENCE_LABEL,
        "started_at": started.isoformat(),
        "store": str(root) if a.keep else "deleted after the run",
        "scenarios": [{"name": x.name, "what": x.what, "passed": x.passed, "checks": x.checks} for x in scenarios],
        "passed": all(x.passed for x in scenarios),
    }
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
