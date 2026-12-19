"""Repeated reconnections within one boot and the loss they reveal (persistence/store.py, ``_unaccounted_loss``).

At each SESSION_START the device states the next sequence numbers and how many records it produced but did not
deliver since its previous session ended. Records between what is already accounted for and that next sequence,
neither stored nor reported missed, were lost after sending. "Already accounted for" is the larger of the highest
stored sequence and the gateway's persisted sequence floor of that boot generation (every record the gateway saw,
committed or recorded as an ingestion loss, and every earlier SESSION_START), so evidence is never counted twice:

* two reconnects with the same next sequence, or without any record persisted in between;
* device-reported missed records, earlier gateway ingestion-loss gaps, a gateway restart between reconnects;
* a record restated later (a snapshot) inside an earlier gap, late records, and a reused boot identity;
* an earlier SESSION_START of the boot generation with no record of the type stored since (its next sequence is
  the boundary, zero included), against a first observation of a boot, where nothing before it is counted.

The ground truth in every scenario is the number of sequence numbers the device produced that are not stored; the
count-bearing gaps of the session must add up to it (overlapping evidence would inflate completeness). Possible
interruption evidence (``gateway_interrupted``) carries no count and is never confirmed loss.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from auralis_ble import protocol as P
from sqlalchemy.exc import OperationalError

import _wire as W
from _store import SIM, SYN, Session, batch, device, make_store
from _synthetic import event_button_body
from auralis_backend.domain.sessions import DataGap, GapKind, RecordType
from auralis_backend.ingestion.service import IngestionConfig, IngestionLossError, IngestionService
from auralis_backend.persistence.batches import ConnectionEvent, IngestEnvelope
from auralis_backend.persistence.store import TelemetryStore

COUNTED_BY_GATEWAY = {
    GapKind.INFERENCE_SEQUENCE_GAP.value,
    GapKind.EVENT_SEQUENCE_GAP.value,
    GapKind.GATEWAY_INGESTION_LOSS.value,
    GapKind.DEVICE_REPORTED_MISSED.value,
}


@pytest.fixture
def root(tmp_path):
    return tmp_path / "store"


@pytest.fixture
def store(root):
    s = make_store(root)
    yield s
    s.close()


def _gaps(store: TelemetryStore, sess: Session, rtype: RecordType = RecordType.INFERENCE) -> list[dict[str, Any]]:
    """Every gap of the device's sessions that concerns ``rtype`` (or no particular record type)."""
    rd = store.reader()
    found = []
    for s in rd.sessions(device_id=sess.ref.device_id, origins=SIM):
        found += rd.session_gaps(s["session_id"], origins=SIM)
    return [g for g in found if g["record_type"] in (rtype.value, None)]


def _unaccounted(store: TelemetryStore, sess: Session, rtype: RecordType = RecordType.INFERENCE) -> list[Any]:
    kind = GapKind.INFERENCE_SEQUENCE_GAP if rtype is RecordType.INFERENCE else GapKind.EVENT_SEQUENCE_GAP
    return [
        json.loads(g["payload_json"])
        for g in _gaps(store, sess, rtype)
        if g["kind"] == kind.value and "absent from storage" in json.loads(g["payload_json"])["detail"]
    ]


def _counted(store: TelemetryStore, sess: Session, rtype: RecordType = RecordType.INFERENCE) -> int:
    return sum(g["records_missing"] or 0 for g in _gaps(store, sess, rtype) if g["kind"] in COUNTED_BY_GATEWAY)


def _stored(store: TelemetryStore, rtype: str = "inference") -> int:
    return store.reader().record_counts(origins=SIM).get(rtype, 0)


def _reconnect(store: TelemetryStore, sess: Session, n: int, nxt: int, *, missed: int = 0, **kw: Any) -> None:
    store.write_batch(batch(sess.stop()))
    sess.seq = nxt
    store.write_batch(
        batch(sess.start(first_session=False, session_id=n, next_inference_seq=nxt, inference_missed=missed, **kw))
    )


def _start(store: TelemetryStore, windows: int) -> Session:
    sess = Session(device(store))
    store.write_batch(batch(sess.start(), sess.windows(windows)))
    return sess


def test_two_reconnects_with_the_same_next_sequence_count_the_loss_once(store):
    sess = _start(store, 5)  # 0..4 stored
    _reconnect(store, sess, 2, 10)  # 5..9 sent, lost after sending
    _reconnect(store, sess, 3, 10)  # nothing new produced, nothing new stored
    [gap] = _unaccounted(store, sess)
    assert gap["records_missing"] == 5
    assert (gap["first_missing_seq"], gap["last_missing_seq"]) == (5, 9)  # nothing reported missed: exact
    assert _counted(store, sess) == 10 - _stored(store) == 5


def test_a_reconnect_that_adds_device_reported_misses_does_not_recount_earlier_loss(store):
    sess = _start(store, 5)
    _reconnect(store, sess, 2, 10)  # 5..9 lost after sending
    _reconnect(store, sess, 3, 14, missed=4, disconnected_ms=20_000)  # 10..13 produced while disconnected
    assert [g["records_missing"] for g in _unaccounted(store, sess)] == [5]
    assert _counted(store, sess) == 14 - _stored(store) == 9  # 5 lost after sending + 4 reported missed


def test_reported_misses_leave_positions_unknown(store):
    sess = _start(store, 5)
    _reconnect(store, sess, 2, 12, missed=2, disconnected_ms=60_000)
    [gap] = _unaccounted(store, sess)
    assert gap["records_missing"] == 5
    assert (gap["first_missing_seq"], gap["last_missing_seq"]) == (None, None)  # never fabricated
    assert _counted(store, sess) == 12 - _stored(store) == 7


def test_reconnects_without_newly_persisted_events_count_event_loss_once(store):
    sess = Session(device(store))
    start = sess.start()
    events = [sess.send(P.T_EVENT, event_button_body(i, 7000 + i)) for i in range(3)]
    store.write_batch(batch(start, *events))
    for n in (2, 3):
        store.write_batch(batch(sess.stop()))
        store.write_batch(batch(sess.start(first_session=False, session_id=n, next_event_seq=6)))
    [gap] = _unaccounted(store, sess, RecordType.EVENT)
    assert gap["records_missing"] == 3
    assert _counted(store, sess, RecordType.EVENT) == 6 - _stored(store, "event") == 3


def test_records_already_recorded_as_an_ingestion_loss_are_not_counted_again(store):
    sess = _start(store, 5)
    seen = sess.windows(5)  # 5..9 reached the gateway, then storage refused them
    loss = DataGap(
        kind=GapKind.GATEWAY_INGESTION_LOSS,
        boot_id=seen.records[0].provenance.boot_id,
        boot_generation=0,
        connection_id=sess.connection_id,
        records_missing=5,
        detected_at=seen.records[0].provenance.received_at,
        detail="admitted records the gateway could not store (storage unavailable or full)",
    )
    # What the ingestion recovery batch writes: the loss gap and the boot evidence (the sequence floor seen).
    store.write_batch(batch(IngestEnvelope(sess.ref, sess.origin, gaps=(("gap_loss_0001", loss),), boot=seen.boot)))
    _reconnect(store, sess, 2, 10)
    assert _unaccounted(store, sess) == []
    assert _counted(store, sess) == 10 - _stored(store) == 5


def test_a_gateway_restart_between_reconnects_keeps_the_accounting(root):
    s = make_store(root)
    sess = _start(s, 5)
    _reconnect(s, sess, 2, 10)
    s.write_batch(batch(sess.stop()))
    s.close()
    s = make_store(root)  # the sequence floor of the boot is restored from storage
    try:
        sess.seq = 10
        s.write_batch(batch(sess.start(first_session=False, session_id=3, next_inference_seq=10)))
        assert [g["records_missing"] for g in _unaccounted(s, sess)] == [5]
        assert _counted(s, sess) == 10 - _stored(s) == 5
    finally:
        s.close()


def test_a_record_restated_inside_an_earlier_gap_is_not_counted_again_and_is_reconcilable(store):
    sess = _start(store, 5)
    _reconnect(store, sess, 2, 10)  # 5..9 counted as lost after sending
    restated = sess.envelope(sess.h.send(P.T_INFERENCE, W.inference_body(seq=9), flags=SYN | P.F_SNAPSHOT))
    store.write_batch(batch(restated))  # the device restates its last window: 9 is stored after all
    _reconnect(store, sess, 3, 10)
    [gap] = _unaccounted(store, sess)
    assert gap["records_missing"] == 5  # detection-time evidence, never rewritten
    # Exact positions let a consumer reconcile: the gap's range minus what was stored later.
    stored_in_range = 1
    assert (gap["last_missing_seq"] - gap["first_missing_seq"] + 1) - stored_in_range == 10 - _stored(store)


def test_a_reused_boot_identity_is_accounted_separately(store):
    sess = _start(store, 5)
    _reconnect(store, sess, 2, 10)  # boot generation 0: 5 lost
    store.write_batch(batch(sess.stop()))
    sess.seq = 0  # the device rebooted and drew the same boot id: generation 1 starts over
    store.write_batch(batch(sess.start(first_session=True, session_id=1, next_inference_seq=0), sess.windows(3)))
    _reconnect(store, sess, 2, 6)  # generation 1: 3..5 lost
    gens = sorted((g["records_missing"], g["boot_generation"]) for g in _unaccounted(store, sess))
    assert gens == [(3, 1), (5, 0)]


def test_late_records_after_an_in_stream_gap_are_not_recounted_at_the_next_reconnect(store):
    sess = _start(store, 5)  # 0..4
    store.write_batch(batch(sess.windows(2, start=8)))  # 5..7 skipped in the stream: the gate counts 3, exact
    _reconnect(store, sess, 2, 12)  # 10..11 lost after sending
    _reconnect(store, sess, 3, 12)
    assert [g["records_missing"] for g in _unaccounted(store, sess)] == [2]
    assert _counted(store, sess) == 12 - _stored(store) == 5


def test_an_ingestion_outage_on_the_tail_then_a_reconnect_counts_each_record_once(store):
    """End to end through the ingestion service: the records lost while storage refused writes are recorded as an
    ingestion loss together with the boot evidence, so the next SESSION_START of the boot does not count them
    again as lost in transit."""

    async def go() -> Session:
        ing = IngestionService(
            store, IngestionConfig(flush_interval_s=0, batch_max_records=1, retry_attempts=1, recovery_interval_s=0)
        )
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        await (await ing.submit(sess.windows(5)))  # 0..4 stored
        real = store.write_batch

        def down(b):
            raise OperationalError("INSERT", {}, Exception("disk I/O error"))

        store.write_batch = down
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.windows(5)))  # 5..9 reach the gateway, storage refuses them
        store.write_batch = real
        await (await ing.submit(sess.stop()))  # storage is back: the recovery batch is written first
        sess.seq = 10
        await (await ing.submit(sess.start(first_session=False, session_id=2, next_inference_seq=10)))
        await ing.stop(timeout_s=2)
        assert ing.stopped_cleanly
        return sess

    sess = asyncio.run(go())
    assert _unaccounted(store, sess) == []
    kinds = [(g["kind"], g["records_missing"]) for g in _gaps(store, sess) if g["records_missing"]]
    assert kinds == [(GapKind.GATEWAY_INGESTION_LOSS.value, 5)]
    assert _counted(store, sess) == 10 - _stored(store) == 5


# =================================================================== a boundary before the first stored record
# A persisted SESSION_START of the same boot generation states the next sequence numbers: it is a boundary even when
# no record of a type has been stored since. Records sent after it, neither stored nor reported missed, are counted
# at the next SESSION_START. On a first observation of a boot there is no such boundary and nothing is counted.


def _begin(store: TelemetryStore, *, windows: int = 0, **session: Any) -> Session:
    """First connection of a boot: a SESSION_START (stored) and ``windows`` windows from its next sequence."""
    sess = Session(device(store))
    start = sess.start(**session)
    sess.seq = int(session.get("next_inference_seq", 0))
    store.write_batch(batch(start, *([sess.windows(windows)] if windows else [])))
    return sess


def _reconnect_both(store: TelemetryStore, sess: Session, n: int, *, inference: int, event: int, **kw: Any) -> None:
    store.write_batch(batch(sess.stop()))
    sess.seq = inference
    store.write_batch(
        batch(sess.start(first_session=False, session_id=n, next_inference_seq=inference, next_event_seq=event, **kw))
    )


def _span(gap: dict[str, Any]) -> tuple[int, int | None, int | None]:
    return gap["records_missing"], gap["first_missing_seq"], gap["last_missing_seq"]


def test_windows_lost_after_a_stored_session_start_with_next_sequence_zero_are_counted(store):
    sess = _begin(store)  # next inference sequence 0: the device had produced none
    _reconnect(store, sess, 2, 3)  # 0..2 sent, none stored, none reported missed
    assert [_span(g) for g in _unaccounted(store, sess)] == [(3, 0, 2)]
    assert _counted(store, sess) == 3 - _stored(store) == 3


def test_windows_lost_after_a_stored_session_start_with_a_nonzero_boundary_are_counted(store):
    sess = _begin(store, next_inference_seq=5)  # 0..4 predate the gateway's first observation: not its loss
    _reconnect(store, sess, 2, 8)
    assert [_span(g) for g in _unaccounted(store, sess)] == [(3, 5, 7)]
    assert _counted(store, sess) == 8 - 5 - _stored(store) == 3


def test_events_lost_after_a_stored_session_start_are_counted_while_windows_are_stored(store):
    sess = _begin(store, windows=3, next_event_seq=2)  # windows 0..2 stored, no event stored
    _reconnect_both(store, sess, 2, inference=3, event=4)  # events 2..3 lost, no window lost
    assert [_span(g) for g in _unaccounted(store, sess, RecordType.EVENT)] == [(2, 2, 3)]
    assert _unaccounted(store, sess) == []
    assert _counted(store, sess, RecordType.EVENT) == 4 - 2 - _stored(store, "event") == 2


def test_events_lost_from_a_zero_boundary_are_counted(store):
    sess = _begin(store, windows=2)  # next event sequence 0
    _reconnect_both(store, sess, 2, inference=2, event=3)
    assert [_span(g) for g in _unaccounted(store, sess, RecordType.EVENT)] == [(3, 0, 2)]
    assert _unaccounted(store, sess) == []


def test_a_first_observation_of_a_boot_counts_nothing_before_it(store):
    sess = _begin(store, first_session=False, session_id=4, next_inference_seq=3, next_event_seq=3)
    assert _unaccounted(store, sess) == []
    assert _unaccounted(store, sess, RecordType.EVENT) == []
    assert _counted(store, sess) == 0


def test_device_reported_misses_after_a_boundary_with_nothing_stored_leave_positions_unknown(store):
    sess = _begin(store, next_inference_seq=5)
    _reconnect(store, sess, 2, 12, missed=2, disconnected_ms=60_000)
    assert [_span(g) for g in _unaccounted(store, sess)] == [(5, None, None)]  # never fabricated
    assert _counted(store, sess) == 12 - 5 - _stored(store) == 7  # 5 lost after sending + 2 reported missed


def test_records_lost_to_ingestion_before_anything_was_stored_are_not_counted_again(store):
    """Storage refused the first envelopes of the boot (SESSION_START and windows 0..4): the recovery batch records
    the loss and the boot evidence. The next SESSION_START counts only what the gateway never saw."""
    sess = Session(device(store))
    start = sess.start()
    seen = sess.windows(5)  # reached the gateway, never stored
    loss = DataGap(
        kind=GapKind.GATEWAY_INGESTION_LOSS,
        boot_id=seen.records[0].provenance.boot_id,
        boot_generation=0,
        connection_id=sess.connection_id,
        records_missing=len(start.records) + 5,
        detected_at=seen.records[0].provenance.received_at,
        detail="admitted records the gateway could not store (storage unavailable or full)",
    )
    store.write_batch(batch(IngestEnvelope(sess.ref, sess.origin, gaps=(("gap_loss_0002", loss),), boot=seen.boot)))
    assert seen.boot is not None
    assert seen.boot.had_session
    _reconnect(store, sess, 2, 10)
    assert [_span(g) for g in _unaccounted(store, sess)] == [(5, 5, 9)]  # 0..4 are the ingestion loss
    assert _stored(store) == 0


def test_repeated_reconnects_and_a_gateway_restart_with_nothing_stored_count_each_range_once(root):
    s = make_store(root)
    sess = _begin(s, next_inference_seq=5)
    _reconnect(s, sess, 2, 8)  # 5..7
    _reconnect(s, sess, 3, 8)  # nothing new
    s.write_batch(batch(sess.stop()))
    s.close()
    s = make_store(root)  # the boot evidence (floor and earlier session) is restored from storage
    try:
        sess.seq = 9
        s.write_batch(batch(sess.start(first_session=False, session_id=4, next_inference_seq=9)))  # 8
        assert sorted(_span(g) for g in _unaccounted(s, sess)) == [(1, 8, 8), (3, 5, 7)]
        assert _counted(s, sess) == 9 - 5 - _stored(s) == 4
    finally:
        s.close()


def test_a_new_boot_generation_starts_without_a_boundary_and_then_counts_its_own(store):
    sess = _begin(store, next_inference_seq=5)
    _reconnect(store, sess, 2, 8)  # generation 0: 5..7
    store.write_batch(batch(sess.stop()))
    sess.seq = 0  # the device rebooted and drew the same boot id: generation 1, first session since boot
    store.write_batch(batch(sess.start(first_session=True, session_id=1, next_inference_seq=0)))
    _reconnect(store, sess, 2, 2)  # generation 1: 0..1
    gens = sorted((g["records_missing"], g["boot_generation"]) for g in _unaccounted(store, sess))
    assert gens == [(2, 1), (3, 0)]  # nothing of generation 0 carried into generation 1


def test_a_record_restated_after_a_boundary_only_gap_is_not_counted_again(store):
    sess = _begin(store, next_inference_seq=5)
    _reconnect(store, sess, 2, 8)  # 5..7 counted
    restated = sess.envelope(sess.h.send(P.T_INFERENCE, W.inference_body(seq=7), flags=SYN | P.F_SNAPSHOT))
    store.write_batch(batch(restated))  # the device restates its last window: 7 is stored after all
    _reconnect(store, sess, 3, 8)
    assert [_span(g) for g in _unaccounted(store, sess)] == [(3, 5, 7)]  # detection-time evidence, not recounted


def test_a_connection_that_ended_before_its_session_start_is_no_boundary(store):
    """DEVICE_INFO was read (the boot is persisted, without a session) and the link dropped before SESSION_START:
    the next SESSION_START is still the gateway's first statement of this boot's sequences."""
    sess = Session(device(store))
    r = sess.h.connect()
    cid = sess.connection_id
    r.extend(sess.h.read_info(sess.info, flags=SYN))
    opened = sess.envelope(r, ConnectionEvent("opened", cid, sess.clock.now))
    assert opened.boot is not None
    assert not opened.boot.had_session
    store.write_batch(batch(opened))
    sess.seq = 3
    store.write_batch(batch(sess.stop()))
    store.write_batch(batch(sess.start(first_session=False, session_id=2, next_inference_seq=3, next_event_seq=3)))
    assert _unaccounted(store, sess) == []
    assert _unaccounted(store, sess, RecordType.EVENT) == []


def test_a_reused_boot_identity_starting_above_the_earlier_boundary_is_a_first_observation(store):
    """The device rebooted, drew the same boot id and produced 7 windows before connecting: generation 1 has no
    boundary yet, and the earlier generation's (5) must not be applied to it."""
    sess = _begin(store, next_inference_seq=5)
    store.write_batch(batch(sess.stop()))
    sess.seq = 7
    store.write_batch(batch(sess.start(first_session=True, session_id=1, next_inference_seq=7)))
    assert _unaccounted(store, sess) == []
    assert {s["boot_generation"] for s in store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)} == {0, 1}
