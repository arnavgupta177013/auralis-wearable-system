"""Performance of consent, the privacy summary and retention, and what they do to everything else.

    .venv\\Scripts\\python.exe tools\\privacy_api_benchmark.py --daily DIR --out report.json

``DIR`` holds the 30 daily sessions of ``session_workload_benchmark.py --populate`` (about 527,000 records). Each
section runs in a fresh process, one after the other, on a copy of it. The application is the real one in one process,
without rate limits; the time of a request includes everything but the socket. The user, the wearables and the history
are synthetic, and every decision is made through the operations.

* ``operations``: each of the five alone, by one client; a thousand changes of a consent, and what they leave in the
  store; the renewal of a credential alone and between changes of consent.
* ``authority``: what the enforcement adds: the question asked before and after each analytics answer (in memory), and
  the one asked in the transaction of each ingestion batch and annotation (one small read).
* ``withdrawal``: consent to storage is withdrawn again and again while four synthetic devices, as many as the gateway
  manages, stream without pauses; what was stored when the answer came is compared with what is stored later.
* ``retention``: the scheduled job deletes five of the daily sessions while a synthetic device streams in real time and
  a client reads, against the same without the job.
* ``stop``: the application is stopped while the job deletes; the next start goes on and finishes.

Thresholds were fixed before the first run. *Approved* ones are limits of the verification strategy for the same
quantity; those marked *proposed* are values of this benchmark, not requirements. No figure here describes a radio, a
device or a production deployment.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "tests"))  # the synthetic recordings are test support, not part of the package

from _devices import AdvertisingTransport  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.domain.notices import current_version  # noqa: E402
from auralis_backend.persistence.consent import AUDIT_LIMIT  # noqa: E402
from auralis_backend.persistence.store import storage_grant  # noqa: E402
from auralis_backend.privacy import retention as retention_module  # noqa: E402
from device_api_benchmark import (  # noqa: E402
    API,
    BROWSER,
    Bench,
    Resources,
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
from session_api_benchmark import EVIDENCE_LABEL, Stream, bench_get  # noqa: E402

SECTIONS = ("operations", "authority", "withdrawal", "retention", "stop")
REQUESTS = 200
DEVICES = 4
EXPIRED_SESSIONS = 5
THRESHOLDS: dict[str, Any] = {
    "fixed_at": "2026-12-25T15:45:00Z",
    "V1_read_p95_ms": {"max": 150.0, "status": "approved", "what": "list_consents and get_privacy_summary (a route)"},
    "V2_change_p95_ms": {"max": 150.0, "status": "approved", "what": "grant, withdrawal, retention (a route)"},
    "V3_ask_memory_p95_ms": {"max": 0.1, "status": "proposed", "what": "the consent asked in memory"},
    "V4_ask_transaction_p95_ms": {"max": 2.0, "status": "proposed", "what": "the consent asked in a transaction"},
    "V5_renewal_p95_ms": {"max": 150.0, "status": "approved", "what": "credential renewal between changes of consent"},
    "V6_audit_rows": {"max": AUDIT_LIMIT, "status": "proposed", "what": "audit rows of a purpose after 1,000 changes"},
    "V6_growth_bytes": {"max": 1_000_000, "status": "proposed", "what": "database growth by those changes"},
    "V7_withdrawal_max_ms": {"max": 2_500.0, "status": "proposed", "what": "withdrawal while four devices stream"},
    "V7_stored_after_the_answer": {"max": 0, "status": "proposed", "what": "rows added after the answers"},
    "V8_commit_p95_s": {"max": 1.0, "status": "approved", "what": "notification to commit, p95, beside the job"},
    "V8_commit_max_s": {"max": 2.0, "status": "approved", "what": "the same, maximum"},
    "V8_read_p95_ms": {"max": 150.0, "status": "approved", "what": "requests beside the job (a route)"},
    "V8_telemetry_lost": {"max": 0, "status": "approved", "what": "windows lost, repeated or not committed"},
    "V9_session_day_s": {"max": 600.0, "status": "proposed", "what": "time the job takes for a session of 24 hours"},
    "V10_stop_s": {"max": 10.0, "status": "approved", "what": "stop during the job (the shutdown limit)"},
    "V10_left_after_restart": {"max": 0, "status": "proposed", "what": "rows of expired sessions after the next run"},
    "V11_unexpected_answers": {"max": 0, "status": "approved", "what": "answers with another status than expected"},
}


async def decide(b: Bench, purpose: str, granted: bool) -> Any:
    if not granted:
        return await b.client.post(f"{API}/consents/{purpose}/withdrawal", headers=b.h())
    body = {"purpose": purpose, "policy_version": current_version(ConsentPurpose(purpose))}
    return await b.client.post(f"{API}/consents", json=body, headers=b.h())


async def limit(b: Bench, days: int | None) -> Any:
    return await b.client.put(f"{API}/privacy/retention", json={"records_days": days, "logs_days": 14}, headers=b.h())


def rows(b: Bench, sql: str) -> int:
    with b.runtime.telemetry.store.reader().snapshot() as conn:
        return int(conn.exec_driver_sql(sql).scalar_one())


# ------------------------------------------------------------------------------------------------- sections
async def operations(root: Path) -> dict[str, Any]:
    async with application(root, AdvertisingTransport(), consents=("local_storage", "analytics")) as b:
        await b.enrol(["read", "write", "admin"])
        res, turn = Resources(), [0]

        def alternate(purpose: str) -> Any:
            turn[0] += 1
            return decide(b, purpose, granted=turn[0] % 2 == 0)

        def days() -> Any:
            turn[0] += 1
            return limit(b, 3650 - turn[0] % 2)

        out = {
            "list_consents": await time_series(REQUESTS, bench_get(b, "/consents"), 200),
            "get_privacy_summary": await time_series(REQUESTS, bench_get(b, "/privacy"), 200),
            "grant and withdraw analytics": await time_series(REQUESTS, lambda: alternate("analytics"), (200, 201)),
            "grant and withdraw local_storage": await time_series(
                REQUESTS, lambda: alternate("local_storage"), (200, 201)
            ),
            "grant repeated": await time_series(REQUESTS, lambda: decide(b, "analytics", granted=True), 201),
            "replace_retention": await time_series(REQUESTS, days, 200),
        }
        r = await b.client.post(f"{API}/auth/enrolment-codes", json={"label": "Renewal"}, headers=BROWSER)
        need(r, 202)
        r = await b.client.post(f"{API}/auth/enrolment", json={"code": b.console.code()}, headers=BROWSER)
        need(r, 201)  # the client keeps the refresh cookie, as a browser does

        def renew() -> Any:
            return b.client.post(f"{API}/auth/session/refresh", headers=BROWSER)

        out["credential renewal alone"] = await time_series(REQUESTS, renew, 200)
        running = asyncio.create_task(changes(b, 5_000))
        out["credential renewal between changes"] = await time_series(REQUESTS, renew, 200)
        running.cancel()
        await asyncio.wait({running})

        store = b.runtime.telemetry.store
        size = store.database_bytes()
        t0 = time.perf_counter()
        await changes(b, 1_000)
        growth = {
            "changes": 1_000,
            "seconds": round(time.perf_counter() - t0, 2),
            "bytes": store.database_bytes() - size,
            "audit_rows": rows(b, "SELECT max(n) FROM (SELECT count(*) n FROM privacy_events GROUP BY topic)"),
            "consent_rows": rows(b, "SELECT count(*) FROM consent_records"),
        }
        return {"series": out, "growth": growth, "resources": res.done()}


async def changes(b: Bench, n: int) -> None:
    for i in range(n):
        need(await decide(b, "export", granted=i % 2 == 0), 201 if i % 2 == 0 else 200)


async def authority(root: Path) -> dict[str, Any]:
    async with application(root, AdvertisingTransport(), consents=("local_storage", "analytics")) as b:
        store = b.runtime.telemetry.store
        memory, transaction = [], []
        for _ in range(20_000):
            t0 = time.perf_counter_ns()
            store.consent.grant(ConsentPurpose.ANALYTICS)
            memory.append(time.perf_counter_ns() - t0)
        with store.reader().snapshot() as conn:
            for _ in range(2_000):
                t0 = time.perf_counter_ns()
                storage_grant(conn)
                transaction.append(time.perf_counter_ns() - t0)
        return {"series": {"in memory": stats(memory), "in a transaction": stats(transaction)}}


async def connect(b: Bench, device: str) -> None:
    """Repeated while the pause between two connection requests of a device lasts."""
    while not need(await b.client.post(f"{API}/devices/{device}/connection-attempts", headers=b.h()), 202).json()[
        "accepted"
    ]:
        await asyncio.sleep(0.25)


async def withdrawal(root: Path, times: int) -> dict[str, Any]:
    transport = AdvertisingTransport()
    refs = wearables(transport, DEVICES)
    async with application(root, transport) as b:
        await b.enrol(["read", "write", "admin"])
        ids = await register_all(b, DEVICES)
        samples: list[int] = []
        later = unexpected = 0
        stored = [rows(b, "SELECT count(*) FROM records")]
        for i in range(times):
            if i:
                unexpected += (await decide(b, "local_storage", granted=True)).status_code != 201
                await asyncio.gather(*(connect(b, device) for device in ids))
            await wait_for(lambda: len(streaming(b)) == DEVICES, timeout=60)
            ended = asyncio.Event()

            async def emit(ended: asyncio.Event = ended) -> None:
                while not ended.is_set():
                    for ref in refs:
                        transport.emit(ref, 1)
                    await asyncio.sleep(0.005)

            emitting = asyncio.create_task(emit())
            await asyncio.sleep(0.5)
            t0 = time.perf_counter_ns()
            r = await decide(b, "local_storage", granted=False)
            samples.append(time.perf_counter_ns() - t0)
            unexpected += r.status_code != 200
            at_answer = rows(b, "SELECT count(*) FROM records")
            await asyncio.sleep(0.3)  # the devices go on sending
            ended.set()
            await emitting
            later += rows(b, "SELECT count(*) FROM records") - at_answer
            stored.append(at_answer)
        recorded = [y - x for x, y in itertools.pairwise(stored)]
        series = {"withdrawal, four devices streaming": stats(samples) | {"unexpected": unexpected}}
        return {"series": series, "records_before_each_answer": recorded, "stored_after_the_answers": later}


def days_for(b: Bench, sessions: int) -> int:
    """The limit under which exactly ``sessions`` of the daily sessions have expired."""
    with b.runtime.telemetry.store.reader().snapshot() as conn:
        found = conn.exec_driver_sql(
            "SELECT last_received_at FROM recording_sessions WHERE state != 'active' ORDER BY last_received_at LIMIT ?",
            (sessions + 1,),
        ).all()
    last, kept = (datetime.fromisoformat(r[0]) for r in found[-2:])
    now = datetime.now(UTC)
    for days in range(1, 3651):
        if (now - last).total_seconds() / 86_400 > days >= (now - kept).total_seconds() / 86_400:
            return days
    raise RuntimeError("no whole number of days separates the sessions")


async def reading(b: Bench, ended: asyncio.Event) -> dict[str, Any]:
    """A client that reads the changed parts and others, five requests per second."""
    calls = [
        bench_get(b, path) for path in ("/sessions?origin=device_live&limit=50", "/privacy", "/devices", "/consents")
    ]
    samples: list[int] = []
    unexpected = i = 0
    while not ended.is_set():
        t0 = time.perf_counter_ns()
        r = await calls[i % len(calls)]()
        samples.append(time.perf_counter_ns() - t0)
        unexpected += r.status_code != 200
        i += 1
        await asyncio.sleep(0.2)
    return stats(samples) | {"unexpected": unexpected}


async def retention(root: Path, seconds: float) -> dict[str, Any]:
    transport = AdvertisingTransport()
    wearables(transport, 1)
    async with application(root, transport) as b:
        await b.enrol(["read", "write", "admin"])
        await register_all(b, 1)
        await wait_for(lambda: len(streaming(b)) >= 1, timeout=60)
        stream, job, res = Stream(b), b.runtime.retention, Resources()
        out: dict[str, Any] = {"series": {}}
        ended = asyncio.Event()
        reader = asyncio.create_task(reading(b, ended))
        out["alone"] = await stream.stretch(seconds)
        ended.set()
        out["series"]["reads alone"] = await reader

        need(await limit(b, days_for(b, EXPIRED_SESSIONS)), 200)
        before = {t: rows(b, f"SELECT count(*) FROM {t}") for t in ("recording_sessions", "records")}  # noqa: S608  # nosec B608
        size = b.runtime.telemetry.store.database_bytes()
        ended = asyncio.Event()
        reader = asyncio.create_task(reading(b, ended))
        t0 = time.perf_counter()
        run = asyncio.create_task(job.apply())
        parts = []
        while not run.done():
            parts.append(await stream.stretch(seconds))
        result = await run
        took = time.perf_counter() - t0
        ended.set()
        out["series"]["reads beside the job"] = await reader
        out["beside"] = parts
        after = {t: rows(b, f"SELECT count(*) FROM {t}") for t in ("recording_sessions", "records")}  # noqa: S608  # nosec B608
        out["job"] = {
            "outcome": result.outcome,
            "sessions": result.erased,
            "rows": result.rows,
            "transactions": result.steps,
            "seconds_at_most": round(took, 1),
            "sessions_before_after": [before["recording_sessions"], after["recording_sessions"]],
            "database_bytes_before_after": [size, b.runtime.telemetry.store.database_bytes()],
        }
        return out | {"resources": res.done()}


async def stop(root: Path) -> dict[str, Any]:
    async with application(root, AdvertisingTransport()) as b:
        await b.enrol(["read", "write", "admin"])
        need(await limit(b, days_for(b, 2)), 200)
    with patch.object(retention_module, "FIRST_RUN_S", 0.5):  # instead of a minute
        async with application(root, AdvertisingTransport()) as b:
            job = b.runtime.retention
            before = rows(b, "SELECT count(*) FROM records")
            await asyncio.sleep(4.0)  # the application's own task deletes meanwhile
            erased = before - rows(b, "SELECT count(*) FROM records")
            ended = job.counters.get("runs") > 0
            runtime, t0 = b.runtime, time.perf_counter()
        took = time.perf_counter() - t0
    async with application(root, AdvertisingTransport()) as b:
        marked = rows(b, "SELECT count(*) FROM recording_sessions WHERE expiring_at IS NOT NULL")
        second = await b.runtime.retention.apply()
        left = rows(b, "SELECT count(*) FROM recording_sessions WHERE expiring_at IS NOT NULL") + rows(
            b, "SELECT count(*) FROM records WHERE recording_session_pk NOT IN (SELECT id FROM recording_sessions)"
        )
        return {
            "job_had_ended_before_the_stop": ended,
            "records_erased_before_the_stop": erased,
            "stop_seconds": round(took, 3),
            "unfinished": runtime.unfinished_at_shutdown,
            "failures": job.counters.get("failures"),
            "sessions_marked_at_the_next_start": marked,
            "next_run": [second.outcome, second.erased, second.rows],
            "left": left,
        }


# ------------------------------------------------------------------------------------------------- verdicts
def verdicts(run: dict[str, Any]) -> dict[str, Any]:
    ops, ask, beside = run["operations"], run["authority"]["series"], run["retention"]["beside"]
    p95 = {name: s["p95_ms"] for name, s in ops["series"].items()}
    changes_ = [v for k, v in p95.items() if k.startswith(("grant", "replace"))]
    commit = [t["notification_to_commit"] for t in beside]
    lost = sum(
        t["windows_not_committed"]
        + t["stored"]["records_lost"]
        + t["stored"]["conflicts"]
        + abs(t["windows_emitted"] - t["stored"]["distinct_windows"])
        for t in [*beside, run["retention"]["alone"]]
    )
    job, halt = run["retention"]["job"], run["stop"]
    halted = halt["unfinished"] == [] and halt["records_erased_before_the_stop"] > 0 and not halt["failures"]
    halted = halted and not halt["job_had_ended_before_the_stop"]
    observed = {
        "V1_read_p95_ms": max(p95["list_consents"], p95["get_privacy_summary"]),
        "V2_change_p95_ms": max(changes_),
        "V3_ask_memory_p95_ms": ask["in memory"]["p95_ms"],
        "V4_ask_transaction_p95_ms": ask["in a transaction"]["p95_ms"],
        "V5_renewal_p95_ms": p95["credential renewal between changes"],
        "V6_audit_rows": ops["growth"]["audit_rows"],
        "V6_growth_bytes": ops["growth"]["bytes"],
        "V7_withdrawal_max_ms": run["withdrawal"]["series"]["withdrawal, four devices streaming"]["max_ms"],
        "V7_stored_after_the_answer": run["withdrawal"]["stored_after_the_answers"],
        "V8_commit_p95_s": max(c["p95_ms"] for c in commit) / 1e3,
        "V8_commit_max_s": max(c["max_ms"] for c in commit) / 1e3,
        "V8_read_p95_ms": run["retention"]["series"]["reads beside the job"]["p95_ms"],
        "V8_telemetry_lost": lost,
        "V9_session_day_s": job["seconds_at_most"] / max(1, job["sessions"]),
        "V10_stop_s": halt["stop_seconds"] if halted else float("inf"),
        "V10_left_after_restart": halt["left"],
        "V11_unexpected_answers": sum(
            s.get("unexpected", 0) for section in run.values() for s in section.get("series", {}).values()
        ),
    }
    out = {
        k: {"observed": v, "met": v <= THRESHOLDS[k]["max"], "status": THRESHOLDS[k]["status"]}
        for k, v in observed.items()
    }
    complete = job["outcome"] == "completed" and job["sessions"] == EXPIRED_SESSIONS
    out["the_job_did_its_work"] = {"observed": [job["outcome"], job["sessions"]], "met": complete, "status": "validity"}
    recorded = run["withdrawal"]["records_before_each_answer"]
    out["the_devices_did_stream"] = {"observed": min(recorded), "met": min(recorded) > 0, "status": "validity"}
    return out


# ---------------------------------------------------------------------------------------------------- driver
def child(name: str, a: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="auralis-privacy-benchmark-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "store"
        shutil.copytree(a.daily / "store", root)
        if name == "retention":
            return asyncio.run(retention(root, a.stream_seconds))
        if name == "withdrawal":
            return asyncio.run(withdrawal(root, a.withdrawals))
        return asyncio.run({"operations": operations, "authority": authority, "stop": stop}[name](root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--stream-seconds", type=float, default=60.0)
    parser.add_argument("--withdrawals", type=int, default=20)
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
        "consent": "of a synthetic user, given and withdrawn through the operations",
        "environment": environment(),
        "thresholds": THRESHOLDS,
        "runs": runs,
        "all_met": met,
    }
    a.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps([r["verdicts"] for r in runs], indent=1))
    return 0 if met else 1


if __name__ == "__main__":
    sys.exit(main())
