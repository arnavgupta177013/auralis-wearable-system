"""Crash injection with a real process: a writer process acknowledges batches as it commits them and is then
killed (``os._exit``: no close, no cleanup, no Python shutdown) at a chosen point of the next batch, or with
envelopes waiting in the ingestion queue. Every acknowledged batch must survive; the batch in flight must leave no
trace unless its commit completed; the store must detect the unclean stop, keep durable evidence of the
interruption without inventing a loss, and stay consistent through reconnection, reboot and re-delivery."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text

import _wire as W
from _store import SIM, SYN, FakeProtector, Session, batch, device
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.sessions import GapKind
from auralis_backend.persistence.batches import ConnectionEvent
from auralis_backend.persistence.schema import change_log, connections, gaps, ingest_batches
from auralis_backend.persistence.store import StorageConfig, TelemetryStore
from auralis_backend.sync.feed import ChangeFeedReader, FeedScope

TESTS = Path(__file__).resolve().parent

CHILD = textwrap.dedent(
    """
    import os, sys
    from auralis_ble import protocol as P
    import _wire as W
    from _store import Session, batch, device, make_store
    from auralis_backend.persistence import store as ST

    root, n, target, at, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5]
    s = make_store(__import__("pathlib").Path(root))
    sess = Session(device(s))
    out = s.write_batch(batch(sess.start(), batch_id="bat_ack_start"))
    print("ACK", out.batch_id, out.inserted, flush=True)
    for i in range(n):
        out = s.write_batch(batch(sess.windows(3), batch_id=f"bat_ack_{i:04d}"))
        print("ACK", out.batch_id, out.inserted, flush=True)

    owner_name, attr = target.split(".")
    owner = getattr(ST, owner_name)
    real = owner.__dict__[attr]
    is_static = isinstance(real, staticmethod)
    fn = real.__func__ if is_static else real
    calls = {"n": 0}

    def die_at_call(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == at and mode == "before":
            os._exit(17)  # no close, no rollback, no Python shutdown
        result = fn(*args, **kwargs)
        if calls["n"] == at:
            os._exit(17)  # after the call returned (write_batch: committed, neither acknowledged nor published)
        return result

    setattr(owner, attr, staticmethod(die_at_call) if is_static else die_at_call)
    # In flight: three windows (with sequence numbers) and a DEVICE_STATUS record (without one).
    s.write_batch(batch(sess.windows(3), sess.send(P.T_DEVICE_STATUS, W.status_body()), batch_id="bat_in_flight"))
    print("UNREACHABLE", flush=True)
    """
)

QUEUE_CHILD = textwrap.dedent(
    """
    import asyncio, os, sys, threading
    from _store import Session, device, make_store
    from auralis_backend.ingestion.service import IngestionConfig, IngestionService

    async def main():
        s = make_store(__import__("pathlib").Path(sys.argv[1]))
        ing = IngestionService(s, IngestionConfig(flush_interval_s=0.005, retry_backoff_s=0.001))
        ing.start()
        sess = Session(device(s))
        for env in (sess.start(), sess.windows(3)):
            await (await ing.submit(env))
        print("ACK", flush=True)
        blocked = threading.Event()
        real = s.write_batch

        def stuck(b):  # the writer takes the next batch and never finishes it
            blocked.set()
            threading.Event().wait()
            return real(b)

        s.write_batch = stuck
        await ing.submit(sess.windows(2))
        while not blocked.is_set():
            await asyncio.sleep(0.005)
        for _ in range(5):  # these wait in the ingestion queue
            await ing.submit(sess.windows(2))
        print("QUEUED", ing.snapshot()["queue_depth"], flush=True)
        os._exit(17)

    asyncio.run(main())
    """
)

# Kill points around and inside the in-flight batch transaction: before the transaction exists, before its first
# record, after its first record, in a later record's change-log write, before its last window, in the counter
# update (the last statement before the commit), and right after the commit returned but before the batch was
# acknowledged or published.
KILL_POINTS = [
    ("TelemetryStore._tx", 1, "before"),
    ("_EnvelopeWriter._record", 1, "before"),
    ("_EnvelopeWriter._record", 2, "before"),
    ("_EnvelopeWriter._change", 2, "before"),
    ("_EnvelopeWriter._record", 3, "before"),
    ("TelemetryStore._count", 1, "before"),
    ("TelemetryStore.write_batch", 1, "after"),
]
ACKNOWLEDGED = 1 + 6 * 3  # SESSION_START + six batches of three windows (sequence numbers 0..17)
IN_FLIGHT = 4  # three windows (18..20) and one DEVICE_STATUS


def _env() -> dict[str, str]:
    return dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")]))


def _run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603 - the test's own interpreter and script
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=120,
        env=_env(),
        check=False,
    )
    assert proc.returncode == 17, proc.stderr
    assert "UNREACHABLE" not in proc.stdout
    return proc


def _crash(root: Path, target: str, at: int, mode: str) -> list[list[str]]:
    proc = _run(CHILD, str(root), "6", target, str(at), mode)
    return [line.split() for line in proc.stdout.splitlines() if line.startswith("ACK")]


def _open(root: Path) -> TelemetryStore:
    store = TelemetryStore(StorageConfig(root), FakeProtector())
    store.open()
    store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's; repeated: no change
    return store


def _sessions(store: TelemetryStore) -> list[dict[str, Any]]:
    with store._tx() as conn:
        rows = conn.execute(
            text("SELECT session_id, state, termination_cause FROM recording_sessions ORDER BY id")
        ).all()
    return [dict(r._mapping) for r in rows]


def _interruptions(store: TelemetryStore) -> list[Any]:
    with store._tx() as conn:
        return list(conn.execute(select(gaps).where(gaps.c.kind == GapKind.GATEWAY_INTERRUPTED.value)).all())


@pytest.mark.parametrize(("target", "at", "mode"), KILL_POINTS)
def test_acknowledged_batches_survive_a_kill_and_the_interruption_is_evidenced(tmp_path, target, at, mode):
    root = tmp_path / "store"
    acks = _crash(root, target, at, mode)
    assert len(acks) == 7
    assert sum(int(a[2]) for a in acks) == ACKNOWLEDGED
    in_flight_committed = mode == "after"
    expected = ACKNOWLEDGED + (IN_FLIGHT if in_flight_committed else 0)

    store = TelemetryStore(StorageConfig(root), FakeProtector())
    report = store.open()
    try:
        assert report.unclean_shutdown
        assert report.connections_closed_at_recovery == 1
        rd = store.reader()
        assert sum(rd.record_counts(origins=SIM).values()) == expected
        with store._tx() as conn:
            committed = {r.batch_id for r in conn.execute(ingest_batches.select())}
            [closed] = conn.execute(connections.select()).all()
        assert ("bat_in_flight" in committed) is in_flight_committed
        assert committed - {"bat_in_flight"} == {a[1] for a in acks}
        assert closed.close_cause == "gateway_unclean_shutdown"
        assert rd.integrity_summary() == dict.fromkeys(rd.integrity_summary(), 0)
        assert rd.counters()["records_persisted"] == expected

        # Durable evidence of the interruption: one gap on the recording session, count unknown. Loss is possible,
        # not confirmed (when the commit completed, nothing was lost at all).
        [session] = _sessions(store)
        assert session["state"] == "idle"
        [gap] = rd.session_gaps(session["session_id"], origins=SIM)
        assert gap["kind"] == GapKind.GATEWAY_INTERRUPTED.value
        assert gap["records_missing"] is None
        assert gap["record_type"] is None
        payload = json.loads(gap["payload_json"])
        assert payload["connection_id"] == closed.connection_id
        assert payload["boot_id"] == "b0071d01"
        assert payload["interval"] is None
        assert payload["first_missing_seq"] is None
        assert "possible, not confirmed" in payload["detail"]
        assert rd.counters()["gaps_persisted"] == 1
        # ... and announced to synchronisation like every other gap.
        feed, scope = ChangeFeedReader(store), FeedScope(SIM)
        page = feed.read(feed.start(scope), scope, limit=500)
        gap_changes = [c for c in page.changes if c.kind == "gap"]
        assert [c.entity_ref for c in gap_changes] == [gap["gap_id"]]
        assert gap_changes[0].session_id == session["session_id"]
    finally:
        store.close()


@pytest.fixture(scope="module")
def crashed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A store whose writer was killed with three windows (18..20) and one DEVICE_STATUS in flight."""
    root = tmp_path_factory.mktemp("crashed") / "store"
    _crash(root, "_EnvelopeWriter._record", 2, "before")
    return root


def _copy(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def _reconnecting(store: TelemetryStore, **kw: Any) -> Session:
    """The device as the restarted gateway meets it: a new gateway process numbers its connections anew (the test
    harness counts from 1, as the crashed process did; production identifiers are random), so the counter starts
    past the crashed process's identifiers."""
    sess = Session(device(store), **kw)
    n = itertools.count(1001)
    sess.h.link._new_id = lambda prefix: f"{prefix}_{next(n):024x}"
    return sess


def test_reconnection_within_the_same_boot_measures_the_loss_exactly(crashed, tmp_path):
    store = _open(_copy(crashed, tmp_path / "store"))
    try:
        sess = _reconnecting(store)
        sess.seq = 21
        store.write_batch(batch(sess.start(first_session=False, session_id=2, next_inference_seq=21)))
        [session] = _sessions(store)  # the same boot continues the same recording session
        assert session["state"] == "active"
        found = store.reader().session_gaps(session["session_id"], origins=SIM)
        by_kind = {g["kind"]: g for g in found}
        assert set(by_kind) == {GapKind.GATEWAY_INTERRUPTED.value, GapKind.INFERENCE_SEQUENCE_GAP.value}
        assert by_kind[GapKind.GATEWAY_INTERRUPTED.value]["records_missing"] is None
        lost = by_kind[GapKind.INFERENCE_SEQUENCE_GAP.value]
        assert lost["records_missing"] == 3  # 18..20: sent, never reported missed, never committed
        assert lost["record_type"] == "inference"
        # The DEVICE_STATUS in flight carries no sequence number: no gap invents a count for it.
        assert all(g["record_type"] != "device_status" for g in found)
    finally:
        store.close()


def test_a_second_reconnection_after_the_crash_confirms_nothing_twice(crashed, tmp_path):
    """The interruption is possible-loss evidence (no count); the first reconnection confirms the actual loss
    (exact positions: the device reported nothing missed); a second one, with nothing stored in between, adds
    nothing."""
    store = _open(_copy(crashed, tmp_path / "store"))
    try:
        sess = _reconnecting(store)
        sess.seq = 21
        for n in (2, 3):
            store.write_batch(batch(sess.start(first_session=False, session_id=n, next_inference_seq=21)))
            store.write_batch(batch(sess.stop()))
        [session] = _sessions(store)
        found = store.reader().session_gaps(session["session_id"], origins=SIM)
        counted = sorted((g["kind"], g["records_missing"]) for g in found)
        assert counted == [(GapKind.GATEWAY_INTERRUPTED.value, None), (GapKind.INFERENCE_SEQUENCE_GAP.value, 3)]
        [lost] = [json.loads(g["payload_json"]) for g in found if g["records_missing"] is not None]
        assert (lost["first_missing_seq"], lost["last_missing_seq"]) == (18, 20)
    finally:
        store.close()


def test_redelivery_after_recovery_is_idempotent(crashed, tmp_path):
    store = _open(_copy(crashed, tmp_path / "store"))
    try:
        # The envelopes committed before the crash are delivered again (a retry whose acknowledgement was lost, under
        # a new batch identifier): the same connection and device content, replayed record for record. (A
        # SESSION_START's identity includes its connection, so only a replay of the same connection is a duplicate.)
        sess = Session(device(store))
        replay = [sess.start(), *(sess.windows(3) for _ in range(6))]
        before = store.reader().record_counts(origins=SIM)
        out = store.write_batch(batch(*replay, batch_id="bat_redelivered"))
        assert (out.inserted, out.duplicates, out.conflicts) == (0, ACKNOWLEDGED, 0)
        assert store.reader().record_counts(origins=SIM) == before
        # Different content under an identity already stored is preserved as a conflict, never dropped.
        out = store.write_batch(batch(sess.windows(1, start=0)))
        assert (out.inserted, out.duplicates, out.conflicts) == (1, 0, 1)
    finally:
        store.close()


def test_a_device_reboot_after_the_crash_keeps_the_interrupted_session_marked(crashed, tmp_path):
    store = _open(_copy(crashed, tmp_path / "store"))
    try:
        sess = _reconnecting(store, info=W.Info(boot_id=0xB0071D02))
        store.write_batch(batch(sess.start()))
        first, second = _sessions(store)
        assert first["state"] == "closed"
        assert second["state"] == "active"
        rd = store.reader()
        # The rebooted device cannot report what the old boot lost: the old session keeps the interruption
        # evidence with no invented count; the new session starts without gaps.
        old = rd.session_gaps(first["session_id"], origins=SIM)
        assert [(g["kind"], g["records_missing"]) for g in old] == [(GapKind.GATEWAY_INTERRUPTED.value, None)]
        assert rd.session_gaps(second["session_id"], origins=SIM) == []
    finally:
        store.close()


def test_an_interrupted_session_without_reconnection_never_looks_complete(crashed, tmp_path):
    root = _copy(crashed, tmp_path / "store")
    _open(root).close()
    store = _open(root)  # a second, clean restart neither adds nor removes evidence
    try:
        [session] = _sessions(store)
        assert session["state"] == "idle"
        found = store.reader().session_gaps(session["session_id"], origins=SIM)
        assert [g["kind"] for g in found] == [GapKind.GATEWAY_INTERRUPTED.value]
    finally:
        store.close()


def test_records_waiting_in_the_ingestion_queue_are_lost_but_the_interruption_is_evidenced(tmp_path):
    root = tmp_path / "store"
    proc = _run(QUEUE_CHILD, str(root))
    [queued] = [line for line in proc.stdout.splitlines() if line.startswith("QUEUED")]
    assert int(queued.split()[1]) == 5
    store = _open(root)
    try:
        rd = store.reader()
        assert sum(rd.record_counts(origins=SIM).values()) == 4  # SESSION_START and three windows: acknowledged
        [session] = _sessions(store)
        [gap] = rd.session_gaps(session["session_id"], origins=SIM)
        assert (gap["kind"], gap["records_missing"]) == (GapKind.GATEWAY_INTERRUPTED.value, None)
    finally:
        store.close()


def test_a_clean_restart_after_closed_connections_records_no_interruption(tmp_path):
    root = tmp_path / "store"
    store = _open(root)
    sess = Session(device(store))
    store.write_batch(batch(sess.start(), sess.windows(2)))
    store.write_batch(batch(sess.stop()))
    store.close()
    store = _open(root)
    try:
        assert _interruptions(store) == []
        assert "unclean_shutdown_detected" not in [e["kind"] for e in store.reader().storage_events()]
    finally:
        store.close()


def test_an_unclean_stop_without_open_connections_is_not_a_loss(tmp_path):
    root = tmp_path / "store"
    store = _open(root)
    sess = Session(device(store))
    store.write_batch(batch(sess.start(), sess.windows(2)))
    store.write_batch(batch(sess.stop()))
    store._dispose()  # the process ends after everything was committed, without a clean close
    assert store._lock is not None
    store._lock.release()
    store = _open(root)
    try:
        assert "unclean_shutdown_detected" in [e["kind"] for e in store.reader().storage_events()]
        assert _interruptions(store) == []  # an unclean stop alone is not a measurement loss
    finally:
        store.close()


def test_a_clean_close_that_left_a_connection_open_records_a_possible_loss(tmp_path):
    """A shutdown that could not commit a connection's end (the ingestion drain timed out before the closing
    envelope) is clean for the store, but that connection's tail is uncertain and is recorded as such."""
    root = tmp_path / "store"
    store = _open(root)
    sess = Session(device(store))
    store.write_batch(batch(sess.start(), sess.windows(2)))
    store.close()
    store = _open(root)
    try:
        [gap] = _interruptions(store)
        assert gap.records_missing is None
        assert "never committed" in json.loads(gap.payload_json)["detail"]
        with store._tx() as conn:
            assert conn.execute(select(connections.c.close_cause)).scalar_one() == "gateway_shutdown"
        assert "unclean_shutdown_detected" not in [e["kind"] for e in store.reader().storage_events()]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("transport", "assessed", "origin"),
    [
        (TransportKind.SIMULATED, True, "simulated"),
        (TransportKind.SIMULATED, False, "simulated"),
        (TransportKind.PHYSICAL_BLE, True, "device_synthetic"),  # assessed: the origin the assessment decided
        (TransportKind.PHYSICAL_BLE, False, "device_live"),  # never assessed: the transport's default origin
    ],
)
def test_a_connection_interrupted_before_its_session_started_keeps_its_own_origin(
    tmp_path, transport, assessed, origin
):
    """A connection that committed no record (stopped before SESSION_START) still gets its interruption gap, in the
    origin the gateway would have used for it, so origin-scoped consumers see it and no other scope does."""
    root = tmp_path / "store"
    store = _open(root)
    sess = Session(store.ensure_device(transport, "peer-before-session").ref)
    r = sess.h.connect()
    cid, now = sess.connection_id, sess.clock.now
    events = [ConnectionEvent("opened", cid, now)]
    if assessed:
        r.extend(sess.h.read_info(sess.info, flags=SYN))
        events.append(ConnectionEvent("assessed", cid, now, sess.h.link.compatibility))
    store.write_batch(batch(sess.envelope(r, *events)))
    store._dispose()  # killed before the device's SESSION_START arrived
    assert store._lock is not None
    store._lock.release()
    store = _open(root)
    try:
        [gap] = _interruptions(store)
        assert gap.recording_session_pk is None
        assert gap.records_missing is None
        with store._tx() as conn:
            assert conn.execute(select(change_log.c.origin).where(change_log.c.kind == "gap")).scalar_one() == origin
    finally:
        store.close()


@pytest.mark.skipif(sys.platform != "win32", reason="the soak uses the Windows DPAPI key protector")
def test_the_crash_injection_soak_finds_no_loss_in_a_short_run(tmp_path):
    """The acceptance soak (tools/crash_injection_soak.py: 10 000 batches, at least 200 kills) in miniature, so the
    tool keeps working: random kills of a real writer process, every acknowledged record present exactly once."""
    tools = str(TESTS.parent / "tools")
    sys.path.insert(0, tools)  # the writer processes import the tool by name: the path stays until they are done
    try:
        import crash_injection_soak as soak  # noqa: PLC0415 - a tool, not a package module

        report = soak.run(tmp_path / "store", batches=40, min_kills=4, seed=7)
    finally:
        sys.path.remove(tools)
    assert report["problems"] == []
    assert report["verdict"] == "PASS"
    assert report["kills"] >= 4
    assert report["stored"]["inference_rows"] == 40 * soak.PER_BATCH
