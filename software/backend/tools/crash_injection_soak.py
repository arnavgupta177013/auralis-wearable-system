"""Crash-injection soak of the encrypted store: the zero-loss target of the verification strategy (section 2:
"kill the process at random points during 10 000 batches", at least 200 kills; every acknowledged record present,
every unacknowledged record present once or absent).

A writer process opens the store (SQLCipher, WAL, keys protected with Windows DPAPI under a soak-specific entropy,
in a fresh temporary directory), reconnects a synthetic wearable and writes batches of three inference windows. It
appends each batch's index to an acknowledgement log, flushed to disk, only after ``write_batch`` returned. The
parent kills it (``TerminateProcess``: no cleanup of any kind) after a random number of acknowledgements plus a
random delay of up to 20 ms, so kills land anywhere in the write path: between batches, inside a transaction, in the
commit, or between the commit and the acknowledgement. A new writer then resumes at the first unacknowledged batch
and re-sends it under its original id, as the gateway retries a batch whose result it never saw.

Checked at every writer start (that is, after every kill) and at the end:

* every acknowledged batch's records are present, each exactly once;
* the only records beyond them are those of at most one committed but unacknowledged batch;
* no conflict rows, no record without its change-log row and none the other way (``integrity_summary``);
* change sequence numbers run 1..N without a hole (rolled-back transactions leave none);
* every kill that interrupted an open connection left a ``gateway_interrupted`` gap, and no gap claims a count.

Synthetic data over a simulated link on one machine; not device, radio or power-loss evidence (a killed process
leaves its data in the operating system's cache: a power cut is not simulated).

    .venv\\Scripts\\python.exe tools\\crash_injection_soak.py --batches 10000 --min-kills 200 --out soak.json
"""

from __future__ import annotations

import argparse
import itertools
import json
import multiprocessing as mp
import os
import random
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "tests"))  # the synthetic session is test support, not part of the package

from sqlalchemy import text  # noqa: E402

from _harness import Clock  # noqa: E402
from _store import SIM, Session, batch  # noqa: E402
from auralis_backend.ble.compatibility import TransportKind  # noqa: E402
from auralis_backend.domain.application import ConsentPurpose  # noqa: E402
from auralis_backend.persistence.store import StorageConfig, TelemetryStore  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402

EVIDENCE_LABEL = "SYNTHETIC records over a simulated link on one machine; process kills, not power loss"
PER_BATCH = 3
PEER = "soak-wearable"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MAX_KILL_DELAY_S = 0.02


def open_store(root: Path) -> TelemetryStore:
    store = TelemetryStore(
        StorageConfig(root, min_free_bytes=256 * 2**20), DpapiProtector(entropy=b"auralis-backend/crash-soak/v1")
    )
    store.open()
    store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
    return store


def acknowledged(path: Path) -> int:
    """The last acknowledged batch index (-1: none). A line torn by a kill has no newline: not acknowledged."""
    if not path.exists():
        return -1
    lines = path.read_bytes().split(b"\n")[:-1]
    return int(lines[-1]) if lines else -1


def stored(store: TelemetryStore) -> dict[str, Any]:
    with store.reader().snapshot() as conn:
        rows, distinct, low, high = conn.execute(
            text(
                "SELECT count(*), count(DISTINCT device_seq), min(device_seq), max(device_seq) FROM records "
                "WHERE record_type = 'inference'"
            )
        ).one()
        changes, top = conn.execute(text("SELECT count(*), coalesce(max(change_seq), 0) FROM change_log")).one()
        interrupted, counted = conn.execute(
            text("SELECT count(*), count(records_missing) FROM gaps WHERE kind = 'gateway_interrupted'")
        ).one()
    return {
        "inference_rows": rows,
        "distinct_sequences": distinct,
        "min_sequence": low,
        "max_sequence": high,
        "change_rows": changes,
        "max_change_seq": top,
        "interrupted_gaps": interrupted,
        "interrupted_gaps_with_a_count": counted,
        "integrity": store.reader().integrity_summary(),
    }


def violations(state: dict[str, Any], acked: int, *, final: bool) -> list[str]:
    """What the stored state must satisfy given the last acknowledged batch index."""
    out = []
    expected = (acked + 1) * PER_BATCH
    allowed = {expected} if final else {expected, expected + PER_BATCH}  # at most one committed, unacknowledged
    if state["inference_rows"] not in allowed:
        out.append(f"{state['inference_rows']} inference rows for {acked + 1} acknowledged batches")
    if state["distinct_sequences"] != state["inference_rows"]:
        out.append("a sequence number is stored more than once")
    if state["inference_rows"] and (state["min_sequence"], state["max_sequence"]) != (0, state["inference_rows"] - 1):
        out.append("stored sequence numbers are not contiguous from 0")
    if state["max_change_seq"] != state["change_rows"]:
        out.append("the change sequence has a hole or a repeat")
    if state["interrupted_gaps_with_a_count"]:
        out.append("a gateway_interrupted gap claims a count")
    out += [f"integrity: {k}={v}" for k, v in state["integrity"].items() if v]
    return out


def writer(root: str, ack_path: str, life: int, total: int, conn: Connection) -> None:
    """One writer process: check, reconnect, then write batches until killed or done."""
    ack = Path(ack_path)
    acked = acknowledged(ack)
    store = open_store(Path(root))
    conn.send(("check", acked, violations(stored(store), acked, final=False)))
    ref = store.ensure_device(TransportKind.SIMULATED, PEER).ref
    sess = Session(ref, clock=Clock(T0 + timedelta(hours=life)))
    ids = itertools.count(1)
    sess.h.link._new_id = lambda prefix: f"{prefix}_{life:012x}{next(ids):012x}"  # unique across processes
    nxt = acked + 1
    sess.h.now_ms = (nxt * PER_BATCH + 1000 * life) * 5000  # device time never goes back across writers
    sess.seq = nxt * PER_BATCH
    start = sess.start(first_session=life == 0, session_id=life + 1, next_inference_seq=sess.seq)
    store.write_batch(batch(start, batch_id=f"bat_soak_start_{life:018d}"))  # batch ids are unique, as in production
    conn.send(("started",))
    with ack.open("ab") as log:
        for i in range(nxt, total):
            sess.seq = i * PER_BATCH
            store.write_batch(batch(sess.windows(PER_BATCH), batch_id=f"bat_soak_{i:024d}"))
            log.write(b"%d\n" % i)
            log.flush()
            os.fsync(log.fileno())
            conn.send(("ack", i))
    store.write_batch(batch(sess.stop("link_lost"), batch_id="bat_soak_stop"))
    store.close()
    conn.send(("done",))


def one_writer(
    ctx: Any, rng: random.Random, root: Path, ack: Path, *, life: int, batches: int, mean: int
) -> dict[str, Any]:
    """Start a writer and kill it after a random number of acknowledgements (unless it finishes first)."""
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=writer, args=(str(root), str(ack), life, batches, child))
    proc.start()
    child.close()
    kill_after = rng.randint(1, 2 * mean - 1) if mean > 1 else 1
    out: dict[str, Any] = {"started": False, "done": False, "killed": False, "problems": []}
    seen = 0
    while not out["killed"]:
        # Poll: a writer that dies before taking over its end of the pipe (Windows spawn) never closes it.
        if not parent.poll(1.0):
            if proc.is_alive():
                continue
            if not parent.poll():
                break
        try:
            msg = parent.recv()
        except EOFError:
            break
        if msg[0] == "check":
            out["problems"] += [f"writer {life + 1} start (acknowledged {msg[1]}): {p}" for p in msg[2]]
        elif msg[0] == "started":
            out["started"] = True
        elif msg[0] == "done":
            out["done"] = True
        elif msg[0] == "ack":
            seen += 1
            if seen >= kill_after and msg[1] < batches - 1:
                time.sleep(rng.uniform(0, MAX_KILL_DELAY_S))
                proc.kill()
                out["killed"] = True
    proc.join(60)
    parent.close()
    if not out["killed"] and not out["done"]:
        out["problems"].append(f"writer {life + 1} ended without finishing (exit {proc.exitcode})")
    return out


def final_check(root: Path, ack: Path, batches: int, kills: int, started_and_killed: int) -> dict[str, Any]:
    store = open_store(root)
    try:
        acked = acknowledged(ack)
        state = stored(store)
        problems = violations(state, acked, final=True)
        if acked != batches - 1:
            problems.append(f"only {acked + 1} of {batches} batches acknowledged")
        with store.reader().snapshot() as conn:
            markers = conn.execute(
                text("SELECT count(*) FROM ingest_batches WHERE batch_id GLOB 'bat_soak_[0-9]*'")
            ).scalar_one()
        if markers != batches:
            problems.append(f"{markers} batch markers for {batches} batches")
        if not started_and_killed <= state["interrupted_gaps"] <= kills:
            problems.append(f"{state['interrupted_gaps']} interruption gaps for {kills} kills")
        return {
            "acked": acked,
            "state": state,
            "problems": problems,
            "counts": store.reader().record_counts(origins=SIM),
        }
    finally:
        store.close()


def run(root: Path, *, batches: int, min_kills: int, seed: int) -> dict[str, Any]:
    ctx = mp.get_context("spawn")
    # Seeded kill schedule (reproducible), not a security use.
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    ack = root.parent / "acknowledged.log"
    mean = max(1, batches // max(1, round(min_kills * 1.25)))  # acknowledgements per writer, on average
    kills = lives = started_and_killed = 0
    problems: list[str] = []
    began = time.perf_counter()
    while True:
        out = one_writer(ctx, rng, root, ack, life=lives, batches=batches, mean=mean)
        lives += 1
        problems += out["problems"]
        kills += out["killed"]
        started_and_killed += out["killed"] and out["started"]
        if not out["killed"]:
            break
    elapsed = time.perf_counter() - began
    final = final_check(root, ack, batches, kills, started_and_killed)
    problems += final["problems"]
    acked, state, counts = final["acked"], final["state"], final["counts"]
    criteria = {
        "batches_acknowledged": acked + 1 == batches,
        "kills_at_least": kills >= min_kills,
        "no_violation": not problems,
    }
    return {
        "evidence": EVIDENCE_LABEL,
        "batches": batches,
        "records_per_batch": PER_BATCH,
        "kills": kills,
        "writers": lives,
        "seed": seed,
        "elapsed_s": round(elapsed, 1),
        "stored": state,
        "record_counts": counts,
        "problems": problems,
        "criteria": criteria,
        "verdict": "PASS" if all(criteria.values()) else "FAIL",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batches", type=int, default=10_000)
    ap.add_argument("--min-kills", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="auralis-soak-"))
    try:
        report = run(tmp / "store", batches=args.batches, min_kills=args.min_kills, seed=args.seed)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    text_out = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text_out + "\n", encoding="utf-8")
    print(text_out)
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
