"""Property tests of the persistence and synchronisation invariants: device-time unwrapping, idempotent and
order-independent replay, complete and non-overlapping change-feed traversal, and latency percentiles."""

from __future__ import annotations

import itertools
import math
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from auralis_ble import protocol as P
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text

import _wire as W
from _store import SIM, SYN, Session, batch, device, make_store
from auralis_backend.domain.common import DataOrigin
from auralis_backend.ingestion.metrics import LatencyWindow
from auralis_backend.persistence.batches import IngestEnvelope, WriteBatch
from auralis_backend.persistence.store import U32, TelemetryStore, _EnvelopeWriter
from auralis_backend.sync.feed import ChangeFeedReader, FeedScope

# Each example opens a fresh encrypted store (about 0.2 s), so these run 40 examples, not the default 100; the
# example-based tests and the mutation check cover the same rules from other directions.
SLOW = settings(max_examples=40, deadline=None)


# ------------------------------------------------------------------------------------- device time unwrapping
@st.composite
def device_times(draw: st.DrawFn) -> tuple[list[int], list[int]]:
    """True (unbounded) device times in arrival order: increasing by less than 2**30 per step, with occasional
    adjacent reordering in transit (never of the first record, which fixes the lap)."""
    start = draw(st.integers(0, U32 - 1))
    steps = draw(st.lists(st.integers(0, 2**30), min_size=1, max_size=60))
    true = [start]
    for s in steps:
        true.append(true[-1] + s)
    order = list(range(len(true)))
    swaps = draw(st.lists(st.integers(1, len(true) - 2), max_size=10)) if len(true) > 2 else []
    for i in swaps:
        order[i], order[i + 1] = order[i + 1], order[i]
    return [true[i] for i in order], true


@given(device_times())
def test_unwrapping_recovers_true_device_time_across_wraparounds(times):
    arrived, _ = times
    row = SimpleNamespace(device_ms_wraps=0, last_device_ms=None)
    for truth in arrived:
        unwrapped, wraps, last = _EnvelopeWriter._unwrap(row, truth % U32)  # type: ignore[arg-type]
        assert unwrapped == truth
        row = SimpleNamespace(device_ms_wraps=wraps, last_device_ms=last)


# ------------------------------------------------------------------------------ idempotent, ordered replay
@SLOW
@given(
    windows=st.lists(st.integers(1, 6), min_size=1, max_size=5),
    replays=st.lists(st.tuples(st.integers(0, 10), st.booleans()), max_size=8),
)
def test_replaying_batches_never_changes_what_is_stored(windows, replays):
    """Delivering any committed batch again, under its own id (an acknowledgement lost after commit) or under a new
    id (a resend), never adds, removes or alters a stored record."""
    with tempfile.TemporaryDirectory() as tmp:
        store = make_store(Path(tmp) / "s")
        try:
            sess = Session(device(store))
            sent = [batch(sess.start())] + [batch(sess.windows(n)) for n in windows]
            first = [store.write_batch(b) for b in sent]
            assert not any(o.already_committed for o in first)
            expected = store.reader().record_counts(origins=SIM)
            top = store.reader().max_change_seq()
            for index, same_id in replays:
                original = sent[index % len(sent)]
                again = original if same_id else batch(*original.envelopes)
                out = store.write_batch(again)
                assert out.already_committed is same_id
                assert out.committed == []  # nothing is published again
                assert out.conflicts == 0
                if same_id:  # the original commit's outcome, reported again
                    assert out.inserted == first[index % len(sent)].inserted
                else:  # a resend: every record is a recognised duplicate
                    assert out.inserted == 0
                    assert out.duplicates == first[index % len(sent)].inserted
            assert store.reader().record_counts(origins=SIM) == expected
            assert store.reader().max_change_seq() == top
            assert expected["inference"] == sum(windows)
            assert store.reader().integrity_summary()["duplicate_identity_rows"] == 0
        finally:
            store.close()


# --------------------------------------------------------------------------------------- feed traversal
@SLOW
@given(
    rounds=st.lists(st.integers(1, 8), min_size=1, max_size=4),
    limit=st.integers(1, 7),
    interleave=st.booleans(),
)
def test_a_traversal_reads_every_change_exactly_once(rounds, limit, interleave):
    """However changes are committed between and during reads, and whatever the page size, a consumer following
    next_cursor sees every change of its scope once, in commit order."""
    with tempfile.TemporaryDirectory() as tmp:
        store = make_store(Path(tmp) / "s")
        try:
            feed = ChangeFeedReader(store)
            scope = FeedScope(frozenset({DataOrigin.SIMULATED}))
            sess = Session(device(store))
            store.write_batch(batch(sess.start()))
            cursor = feed.start(scope)
            seen: list[int] = []
            for n in rounds:
                store.write_batch(batch(sess.windows(n)))
                while True:
                    page = feed.read(cursor, scope, limit=limit)
                    seen += [c.change_seq for c in page.changes]
                    cursor = page.next_cursor
                    if interleave and page.has_more:
                        store.write_batch(batch(sess.windows(1)))
                    if not page.has_more:
                        break
            page = feed.read(cursor, scope, limit=limit)  # anything committed during the last traversal
            while True:
                seen += [c.change_seq for c in page.changes]
                if not page.has_more:
                    break
                page = feed.read(page.next_cursor, scope, limit=limit)
            all_changes = store.reader().changes(
                after=0, up_to=store.reader().max_change_seq(), origins=scope.origins, device_id=None, limit=10_000
            )
            assert seen == [c.change_seq for c in all_changes]
        finally:
            store.close()


# ----------------------------------------------------------------------------------------- percentiles
@given(st.lists(st.floats(0, 10, allow_nan=False), min_size=1, max_size=200), st.integers(1, 64))
def test_latency_percentiles_are_nearest_rank_over_the_window(durations, capacity):
    w = LatencyWindow(capacity)
    for d in durations:
        w.observe(d)
    window = sorted(durations[-capacity:])
    summary = w.summary()
    assert summary["count"] == len(durations)
    for q, key in ((0.50, "p50_ms"), (0.95, "p95_ms"), (0.99, "p99_ms")):
        expected = window[max(0, math.ceil(q * len(window)) - 1)] * 1000
        assert summary[key] == round(expected, 3)
    assert summary["max_ms"] == round(max(durations) * 1000, 3)  # lifetime maximum


def test_an_empty_latency_window_reports_no_percentiles():
    summary = LatencyWindow(4).summary()
    assert summary["count"] == 0
    assert summary["p50_ms"] is None


# ------------------------------------------------------------------- re-delivery, reconnects and restarts
#: The verification strategy's duplicate target (backend-verification-strategy.md section 2): at least 1 000
#: generated delivery sequences. Each example uses a new device in one shared store (a fresh store per example
#: would cost 0.2 s each), so the examples cannot see each other's records.
DELIVERY = settings(max_examples=1000, deadline=None)
_connection_ids = itertools.count(1)
_devices = itertools.count(1)


@st.composite
def delivery_sequences(draw: st.DrawFn) -> list[tuple[str, Any]]:
    """Steps of one device's delivery: new windows (each re-delivered 0-3 more times, later, in any batch), a
    reconnection (SESSION_START and the SNAPSHOT of the last window), a gateway restart, or a replay of an earlier
    batch under its own id (an acknowledgement lost after the commit)."""
    steps: list[tuple[str, Any]] = []
    for _ in range(draw(st.integers(1, 6))):
        kind = draw(st.sampled_from(["windows", "windows", "windows", "reconnect", "replay", "restart"]))
        if kind == "restart" and draw(st.integers(0, 3)) != 0:  # restarts cost a store reopen: about one in 24 steps
            kind = "reconnect"
        if kind == "windows":
            steps.append((kind, (draw(st.lists(st.integers(0, 3), min_size=1, max_size=4)), draw(st.integers(0, 6)))))
        else:
            steps.append((kind, draw(st.integers(0, 1_000))))
    return steps


@pytest.fixture(scope="module")
def shared_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("delivery") / "s"
    holder = {"root": root, "store": make_store(root)}
    yield holder
    holder["store"].close()


class _Delivery:
    """One device's deliveries into the shared store, with the counts the store must report."""

    def __init__(self, holder: dict[str, Any]) -> None:
        self.holder = holder
        self.sess = Session(device(holder["store"], f"peer-delivery-{next(_devices):06d}"))
        self.sess.h.link._new_id = lambda prefix: f"{prefix}_{next(_connection_ids):024x}"
        self.sent: list[WriteBatch] = []
        self.pending: list[IngestEnvelope] = []
        self.last_window: bytes | None = None
        self.connections = 1
        self.expected_duplicates = self.duplicates = 0
        self.write(batch(self.sess.start()))

    @property
    def store(self) -> TelemetryStore:
        return self.holder["store"]

    def write(self, b: WriteBatch) -> None:
        out = self.store.write_batch(b)
        assert out.conflicts == 0
        self.duplicates += out.duplicates
        self.sent.append(b)

    def windows(self, redeliveries: list[int], take: int) -> None:
        """New windows, each scheduled for ``extra`` later deliveries; ``take`` pending deliveries ride along."""
        sess, fresh = self.sess, []
        for extra in redeliveries:
            sess.h.now_ms += 5000
            self.last_window = W.inference_body(seq=sess.seq, window_end_ms=sess.h.now_ms)
            env = sess.envelope(sess.h.send(P.T_INFERENCE, self.last_window, flags=SYN))
            sess.seq += 1
            fresh.append(env)
            self.pending += [env] * extra
            self.expected_duplicates += extra
        due, self.pending = self.pending[:take], self.pending[take:]
        self.write(batch(*(fresh + due if take % 2 else due + fresh)))

    def replay(self, index: int) -> None:
        before = self.store.reader().max_change_seq()
        out = self.store.write_batch(self.sent[index % len(self.sent)])
        assert out.already_committed
        assert out.committed == []
        assert self.store.reader().max_change_seq() == before

    def reconnect(self) -> None:
        self.connections += 1
        sess = self.sess
        envs = [sess.start(first_session=False, session_id=self.connections, next_inference_seq=sess.seq)]
        if self.last_window is not None:  # the device restates its last window: same identity, same content
            envs.append(sess.envelope(sess.h.send(P.T_INFERENCE, self.last_window, flags=SYN | P.F_SNAPSHOT)))
            self.expected_duplicates += 1
        self.write(batch(*envs))

    def restart(self) -> None:
        """The gateway process restarts: the connection ends with it; the device reconnects to the new one."""
        self.store.close()
        self.holder["store"] = make_store(self.holder["root"])
        self.sess.h.link.disconnected("gateway_restart")
        self.reconnect()

    def finish(self) -> None:
        if self.pending:
            self.write(batch(*self.pending))
        self.write(batch(self.sess.stop()))


@DELIVERY
@given(steps=delivery_sequences())
def test_re_delivery_reconnects_and_restarts_never_store_a_record_twice(shared_store, steps):
    """Whatever is delivered again (in the same batch, a later one, after a reconnection or after a gateway restart)
    is stored once and counted as a duplicate; a replayed batch id changes nothing; no conflict appears."""
    d = _Delivery(shared_store)
    for kind, arg in steps:
        if kind == "windows":
            d.windows(*arg)
        elif kind == "replay":
            d.replay(arg)
        elif kind == "reconnect":
            d.write(batch(d.sess.stop()))
            d.reconnect()
        else:
            d.restart()
    d.finish()
    counts = d.store.reader().record_counts(origins=SIM, device_id=d.sess.ref.device_id)
    assert counts.get("inference", 0) == d.sess.seq  # every window once
    assert counts["session_start"] == d.connections
    assert d.duplicates == d.expected_duplicates  # every re-delivery recognised and counted
    with d.store.reader().snapshot() as conn:
        rows, keys = conn.execute(
            text(
                "SELECT count(*), count(DISTINCT record_key) FROM records r JOIN devices d ON d.id = r.device_pk "
                "WHERE d.device_id = :d"
            ),
            {"d": d.sess.ref.device_id},
        ).one()
    assert rows == keys  # no two rows share a key (no conflict rows either)
