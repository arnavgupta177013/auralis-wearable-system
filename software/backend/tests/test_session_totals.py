"""The coverage totals of a session, reconciled with what is stored.

``persistence/store.py`` maintains the totals incrementally and revision 0004 derives them for existing sessions.
``reference`` is a third calculation, for these tests only: it reads every committed record and gap back and computes
the totals from their payloads. It calls neither of the two and does not use the columns they rely on (``is_conflict``,
``device_time_unwrapped_ms``, ``inference_state``, the gap's ``recording_session_pk``); it derives those as well.

Seeded sequences of device and gateway behaviour are compared after every step. Everything is synthetic.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import textwrap
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from auralis_ble import protocol as P

import _wire as W
from _devices import enrol
from _sessions import T0, Recorder, get, history_client, recording, store_dir
from _store import batch, make_store, undo_session_history
from auralis_backend.domain.sessions import DataGap
from auralis_backend.persistence.batches import IngestEnvelope
from auralis_backend.persistence.store import TelemetryStore, _EnvelopeWriter, new_id
from test_device_restore import backup, restore

TESTS = Path(__file__).resolve().parent
LAP = 2**32
STEP = 5000
COLUMNS = (
    "windows_valid",
    "windows_withheld",
    "windows_not_ready",
    "windows_missing",
    "unobserved_ms",
    "first_window_ms",
    "last_window_ms",
)
STATES = ("valid", "withheld", "not_ready")


def fetch(store: TelemetryStore, sql: str) -> list[Any]:
    with store.reader().snapshot() as conn:
        return list(conn.exec_driver_sql(sql).all())


def reference(store: TelemetryStore) -> dict[str, dict[str, int | None]]:
    """session_id -> the totals, computed from the payloads of the committed records and gaps."""
    sessions = {
        (r.device_pk, r.boot_id, r.boot_generation): r.session_id
        for r in fetch(store, "SELECT device_pk, boot_id, boot_generation, session_id FROM recording_sessions")
    }
    out: dict[str, dict[str, int | None]] = {
        sid: dict.fromkeys(COLUMNS[:4], 0) | dict.fromkeys(COLUMNS[4:]) for sid in sessions.values()
    }
    seen: set[tuple[int, str]] = set()
    newest: dict[str, int] = {}  # the latest device time of each session, on an unbounded clock
    ends: dict[str, list[int]] = defaultdict(list)
    for device_pk, payload in fetch(store, "SELECT device_pk, payload_json FROM records ORDER BY id"):
        doc = json.loads(payload)
        p = doc["provenance"]
        sid = sessions[device_pk, p["boot_id"], p["boot_generation"]]
        # the lap that brings the u32 time closest to the latest one (a device clock starts in its first lap)
        built, latest = p["device_built_ms"], newest.get(sid)
        if latest is not None:
            laps = (latest // LAP - 1, latest // LAP, latest // LAP + 1)
            built = min((built + n * LAP for n in laps if n >= 0), key=lambda t: abs(t - latest))
        newest[sid] = built if latest is None else max(latest, built)
        first_of_its_key = (device_pk, p["record_key"]) not in seen
        seen.add((device_pk, p["record_key"]))
        if p["record_type"] != "inference" or not first_of_its_key:
            continue
        window = doc["window"]
        name = "windows_" + window["inference"]["state"]
        out[sid][name] = (out[sid][name] or 0) + 1
        age = (p["device_built_ms"] - window["window_end_device_ms"]) % LAP
        if age < LAP // 2:  # otherwise it claims to end after its message was built
            ends[sid].append(built - age)
    for sid, placed in ends.items():
        out[sid]["first_window_ms"], out[sid]["last_window_ms"] = min(placed), max(placed)
    for device_pk, payload in fetch(store, "SELECT device_pk, payload_json FROM gaps"):
        gap = json.loads(payload)
        sid = sessions.get((device_pk, gap["boot_id"], gap["boot_generation"]), "")
        if not sid:
            continue
        lost_windows = gap["kind"] in ("device_reported_missed", "inference_sequence_gap")
        if lost_windows and gap["record_type"] == "inference" and gap["records_missing"] is not None:
            out[sid]["windows_missing"] = (out[sid]["windows_missing"] or 0) + gap["records_missing"]
        if gap["kind"] == "disconnected_interval" and gap["device_duration_ms"] is not None:
            out[sid]["unobserved_ms"] = (out[sid]["unobserved_ms"] or 0) + gap["device_duration_ms"]
    return out


def maintained(store: TelemetryStore) -> dict[str, dict[str, int | None]]:
    rows = fetch(store, f"SELECT session_id, {', '.join(COLUMNS)} FROM recording_sessions")  # noqa: S608
    return {r.session_id: {c: getattr(r, c) for c in COLUMNS} for r in rows}


def coverage_of(t: dict[str, int | None]) -> dict[str, Any]:
    """What the API must answer for these totals."""
    observed = sum(t["windows_" + s] or 0 for s in STATES)
    first, last = t["first_window_ms"], t["last_window_ms"]
    return {
        "windows": {"observed": observed, **{s: t["windows_" + s] for s in STATES}},
        "expected_windows": None if first is None or last is None else round((last - first) / STEP) + 1,
        "missing_windows_reported": t["windows_missing"],
        "unobserved_ms": t["unobserved_ms"],
        "valid_fraction_of_observed": None if observed == 0 else (t["windows_valid"] or 0) / observed,
    }


def reconcile(store: TelemetryStore) -> dict[str, dict[str, int | None]]:
    expected = reference(store)
    assert maintained(store) == expected
    return expected


# ---------------------------------------------------------------------------------------- device behaviour
def window(d: Recorder, seq: int, state: str = "valid", *, end: int | None = None, t: int | None = None) -> None:
    """Send one window, wherever its sequence number and end lie, and commit what the gate makes of it."""
    end = (d.h.now_ms if end is None else end) % LAP
    if state == "valid":
        body = W.inference_body(seq=seq, window_end_ms=end)
    else:
        body = W.withheld_body(seq=seq, window_end_ms=end, not_ready=state == "not_ready")
    d.commit(d.send(P.T_INFERENCE, body, t_ms=t))


def add_gap(d: Recorder, **gap: Any) -> None:
    """A gap of the current boot that no message produces directly (an unknown count or duration)."""
    boot = d.h.link.boot_snapshot()
    assert boot is not None
    g = DataGap(
        **{
            "boot_id": boot.boot_id,
            "boot_generation": boot.generation,
            "connection_id": None,
            "records_missing": None,
            "record_type": None,
            "first_missing_seq": None,
            "last_missing_seq": None,
            "device_duration_ms": None,
            "detected_at": d.clock.now,
            "detail": "synthetic",
            **gap,
        }
    )
    env = IngestEnvelope(d.ref, d.origin, (), ((new_id("gap"), g),), (), boot, None, 60)
    d.store.write_batch(batch(env))


class Sequence:
    """A seeded sequence of everything that touches the totals, on several devices and origins."""

    def __init__(self, store: TelemetryStore, seed: int) -> None:
        self.rnd = random.Random(seed)
        self.devices = [
            Recorder(store, "peer-a"),
            Recorder(store, "peer-b"),
            Recorder(store, "peer-c", origin="device_synthetic"),
            Recorder(store, "peer-d", origin="device_live"),
        ]
        self.sent: list[Any] = []
        for d in self.devices:
            d._write = self._remember
        self.use(store)
        for d in self.devices:
            d.boot()

    def use(self, store: TelemetryStore) -> None:
        self.store = store
        for d in self.devices:
            d.store = store

    def _remember(self, b: Any) -> Any:
        self.sent.append(b)
        return self.store.write_batch(b)

    def step(self) -> str:
        d = self.rnd.choice(self.devices)
        actions = [
            self.windows, self.windows, self.lose, self.duplicate, self.conflict, self.late, self.unplaceable,
            self.other_records, self.reconnect, self.reconnect, self.boot, self.wrap, self.gaps, self.old_session,
        ]  # fmt: skip
        action = self.rnd.choice(actions)
        action(d)
        return action.__name__

    def windows(self, d: Recorder) -> None:
        for _ in range(self.rnd.randint(1, 3)):
            d.windows(self.rnd.randint(1, 4), self.rnd.choice(STATES))

    def lose(self, d: Recorder) -> None:
        d.lose(self.rnd.randint(1, 9)).windows(1)

    def duplicate(self, _: Recorder) -> None:
        """The same envelopes again, under a new batch identifier (a resend) or the same (a lost acknowledgement)."""
        b = self.rnd.choice(self.sent)
        self.store.write_batch(b if self.rnd.random() < 0.3 else batch(*b.envelopes))

    def conflict(self, d: Recorder) -> None:
        d.windows(1)
        d.h.now_ms += 10
        window(d, d.seq - 1, self.rnd.choice(STATES), end=d.h.now_ms - self.rnd.choice((0, 10, 60_000)))

    def late(self, d: Recorder) -> None:
        """A window lost in transit is delivered after later ones."""
        end = d.h.now_ms + STEP
        d.lose(3).windows(1)
        window(d, d.seq - self.rnd.randint(2, 4), self.rnd.choice(STATES), end=end)

    def unplaceable(self, d: Recorder) -> None:
        window(d, d.seq, end=d.h.now_ms + self.rnd.choice((1, 60_000, 2**31 - 1)))
        d.seq += 1

    def other_records(self, d: Recorder) -> None:
        d.status().event()

    def reconnect(self, d: Recorder) -> None:
        d.disconnect().later(seconds=30)
        missed, away = self.rnd.choice(((0, 0), (0, 7_000), (6, 30_000), (0, None), (3, None)))
        d.seq += missed + self.rnd.choice((0, 0, 2))
        d.h.now_ms += away or 1
        d.connect(disconnected_ms=away, inference_missed=missed)

    def boot(self, d: Recorder) -> None:
        d.boot()

    def wrap(self, d: Recorder) -> None:
        d.boot()
        d.h.now_ms = LAP - self.rnd.randint(1, 3) * STEP - 1
        d.windows(5)
        window(d, d.seq + 1, t=LAP - 400, end=LAP - 500)  # built before the wrap, delivered after it
        d.windows(1)

    def gaps(self, d: Recorder) -> None:
        kind, more = self.rnd.choice(
            (
                ("inference_sequence_gap", {"record_type": "inference"}),
                ("inference_sequence_gap", {"record_type": "inference", "records_missing": 4}),
                ("device_reported_missed", {"record_type": "event", "records_missing": 5}),
                ("event_sequence_gap", {"record_type": "event", "records_missing": 2}),
                ("gateway_ingestion_loss", {"record_type": "inference", "records_missing": 7}),
                ("gateway_interrupted", {}),
                ("disconnected_interval", {}),
                ("disconnected_interval", {"device_duration_ms": 0}),
                ("disconnected_interval", {"device_duration_ms": 1234}),
            )
        )
        add_gap(d, kind=kind, **more)

    def old_session(self, d: Recorder) -> None:
        """Records of an earlier boot reach the store after the next boot has begun."""
        d.windows(1)
        real, held = d._write, []
        d._write = held.append
        d.windows(2, self.rnd.choice(STATES))
        d._write = real
        d.boot().windows(1)
        for b in held:
            d._write(b)


# ------------------------------------------------------------------------------------------------- tests
def test_the_reference_agrees_with_totals_counted_by_hand(tmp_path):
    """Before the reference judges anything: its own results on a recording worked out on paper."""
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        empty = d.session_id
        d.boot().status().event()
        status_only = d.session_id
        d.boot().windows(3).windows(1, "withheld").windows(1, "not_ready").lose(2).windows(1)
        window(d, d.seq - 1, "withheld")  # a conflicting version of the last window: not a further window
        d.disconnect()
        d.connect(disconnected_ms=9_000)
        mixed = d.session_id
        expected = reference(store)
        nothing = dict.fromkeys(COLUMNS[:4], 0) | dict.fromkeys(COLUMNS[4:])
        assert expected[empty] == nothing
        assert expected[status_only] == nothing
        assert tuple(expected[mixed].values()) == (4, 1, 1, 2, 9_000, 6_000, 6_000 + 7 * STEP)
        assert coverage_of(expected[mixed]) == {
            "windows": {"observed": 6, "valid": 4, "withheld": 1, "not_ready": 1},
            "expected_windows": 8,
            "missing_windows_reported": 2,
            "unobserved_ms": 9_000,
            "valid_fraction_of_observed": 4 / 6,
        }
        reconcile(store)


@pytest.mark.parametrize("seed", range(12))
def test_the_totals_equal_the_stored_records_after_every_step(tmp_path, seed, monkeypatch):
    """Seeded sequences with failed transactions, restarts, retention, an upgrade and a restore between them."""
    root = store_dir(tmp_path)
    store = make_store(root)
    seq = Sequence(store, seed)
    try:
        for i in range(45):
            name = seq.step()
            assert maintained(store) == reference(store), f"step {i}: {name}"
            if i % 15 == 7:  # a transaction that fails at its very end changes nothing
                before = maintained(store)
                with monkeypatch.context() as m:
                    m.setattr(_EnvelopeWriter, "_boot", lambda *_: 1 / 0)
                    d = seq.devices[0]
                    with pytest.raises(ZeroDivisionError):
                        d.windows(2)
                assert maintained(store) == before
                seq.store.write_batch(seq.sent[-1])  # delivered again, it is stored once
                d.seq += 2
                reconcile(store)
            if i % 15 == 11:
                store.close()
                store = make_store(root)
                seq.use(store)
                reconcile(store)
        final = reconcile(store)
        assert len(final) > 6
        with store.transaction() as conn:  # the same rows without the totals: the upgrade derives them again
            undo_session_history(conn)
        store.close()
        store = make_store(root)
        assert reconcile(store) == final
        victims = seq.rnd.sample(sorted(final), 3)
        store.delete_sessions(victims, reason="retention")
        assert reconcile(store) == {k: v for k, v in final.items() if k not in victims}
    finally:
        store.close()


def test_the_sequences_reach_every_kind_of_total(tmp_path):
    """The seeds above exercise what they claim to: nothing is reconciled only in its trivial form."""
    store = make_store(store_dir(tmp_path))
    try:
        seq = Sequence(store, 3)
        used = {seq.step() for _ in range(60)}
        rows = list(reconcile(store).values())
        assert len(used) == 12
        assert all(any(r[c] for r in rows) for c in COLUMNS)
        assert any(r["last_window_ms"] is not None and r["last_window_ms"] > LAP for r in rows)
        [facts] = fetch(
            store,
            "SELECT (SELECT count(*) FROM records WHERE is_conflict = 1) AS conflicts,"
            " (SELECT sum(late_records) FROM recording_sessions) AS late,"
            " (SELECT count(DISTINCT origin) FROM recording_sessions) AS origins,"
            " (SELECT count(*) FROM gaps WHERE records_missing IS NULL) AS unknown",
        )
        assert min(facts.conflicts, facts.late, facts.unknown) > 0
        assert facts.origins == 3
    finally:
        store.close()


def test_the_api_answers_the_coverage_of_the_stored_records(tmp_path, capsys):
    with recording(tmp_path) as store:
        seq = Sequence(store, 5)
        for _ in range(40):
            seq.step()
        expected = {sid: coverage_of(t) for sid, t in reconcile(store).items()}
    name = backup(tmp_path, capsys)

    def answered() -> dict[str, Any]:
        with history_client(tmp_path) as c:
            s = enrol(c)
            return {sid: get(c, s, f"/{sid}").json()["coverage"] for sid in expected}

    assert answered() == expected
    with recording(tmp_path) as store:  # recorded after the backup: gone after the restore
        d = Recorder(store, "peer-a")
        d.boot().windows(3)
        assert len(reconcile(store)) == len(expected) + 1
    restore(tmp_path, capsys, name)
    with recording(tmp_path) as store:
        assert {sid: coverage_of(t) for sid, t in reconcile(store).items()} == expected
    assert answered() == expected


CHILD = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from _store import make_store
    from auralis_backend.persistence.store import _EnvelopeWriter
    from test_session_totals import Sequence

    store = make_store(Path(sys.argv[1]))
    seq = Sequence(store, 9)
    for _ in range(25):
        seq.step()
    _EnvelopeWriter._boot = lambda *a: os._exit(17)  # records and totals are written, the commit is not
    seq.devices[0].windows(3)
    """
)


def test_a_process_killed_inside_a_transaction_leaves_matching_totals(tmp_path):
    root = store_dir(tmp_path)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(TESTS), str(TESTS.parent / "src")))}
    done = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
        [sys.executable, "-c", CHILD, str(root)], env=env, cwd=TESTS, timeout=60, capture_output=True, check=False
    )
    assert done.returncode == 17, done.stderr.decode()
    store = make_store(root)
    try:
        before = reconcile(store)
        assert sum(t["windows_valid"] or 0 for t in before.values()) > 0
        d = Recorder(store, "peer-a", start=T0 + timedelta(days=1))
        d.boot().windows(2)
        after = reconcile(store)
        assert {k: after[k] for k in before} == before
    finally:
        store.close()
