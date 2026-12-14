"""The test-only writers reproduce the firmware layout exactly (checked against the golden vectors)."""

from __future__ import annotations

import pytest
from auralis_ble import protocol as P
from auralis_ble.vectors import check_vector

import _wire as W


@pytest.mark.parametrize(
    ("path", "count"),
    [(W.VECTORS_V1_3, 22), (W.VECTORS_V1_2, 21), (W.VECTORS_V1_1, 21), (W.VECTORS_V1_0, 21)],
    ids=["v1.3", "v1.2_historical", "v1.1_historical", "v1.0_historical"],
)
def test_golden_vectors_still_decode_as_recorded(path, count):
    """The gateway depends on these vectors: they must pass the reference decoder unchanged."""
    vectors = W.load_vectors(path)
    assert len(vectors) == count
    failures = {name: problems for name, v in vectors.items() if (problems := check_vector(v))}
    assert failures == {}


@pytest.mark.parametrize(
    ("info", "path"),
    [
        (W.GOLDEN_INFO_V1_3, W.VECTORS_V1_3),
        (W.GOLDEN_INFO_V1_2, W.VECTORS_V1_2),
        (W.GOLDEN_INFO_V1_1, W.VECTORS_V1_1),
        (W.GOLDEN_INFO_V1_0, W.VECTORS_V1_0),
    ],
    ids=["v1.3", "v1.2", "v1.1", "v1.0"],
)
def test_device_info_writer_is_byte_exact(info, path):
    gold = bytes.fromhex(W.load_vectors(path)["device_info"]["hex"])
    assert info.message(flags=P.F_SYNTHETIC) == gold


def test_session_start_writer_is_byte_exact():
    gold = P.parse_message(bytes.fromhex(W.load_vectors()["session_start_after_gap"]["hex"])).body
    body = W.session_start_body(
        session_id=4,
        first_session=False,
        next_event_seq=120,
        next_inference_seq=96,
        disconnected_ms=45000,
        events_missed=9,
        inference_missed=9,
    )
    assert body == gold


def test_comm_diag_writer_is_byte_exact():
    gold = P.parse_message(bytes.fromhex(W.load_vectors()["comm_diag_active"]["hex"])).body
    counters = {"connections": 1, "messages_sent": 2, "fragments_sent": 12, "queue_high_water": 2, "adv_starts": 1}
    assert W.comm_diag_body(counters=counters) == gold


def test_event_writer_is_byte_exact():
    gold = P.parse_message(bytes.fromhex(W.load_vectors()["event_button_press"]["hex"])).body
    assert W.event_body(seq=18, kind=P.EVENT_NAMES.index("button"), a=1, detail=9, t_ms=610000) == gold


def test_response_writer_is_byte_exact():
    gold = P.parse_message(bytes.fromhex(W.load_vectors()["response_ok"]["hex"])).body
    rel = P.REL_STATE.index("monitoring_ready")
    assert W.response_body(request_id=258, cmd=0x02, result=0, reliability=rel) == gold


def test_status_hardware_offset_matches_the_decoder():
    for name in ("status_calibrating", "status_power_interlock", "status_faults_latched", "status_maximum_size"):
        body = W.status_body(name, board=0, hw_revision=2)
        hw = P.decode_status(body)["hardware"]
        assert (hw["board"], hw["hw_revision"]) == ("esp32_devkit", "rev_c"), name


def test_patched_inference_body_changes_only_the_named_fields():
    original = P.decode_inference(W.golden_body("inference_valid"))
    patched = P.decode_inference(W.inference_body(seq=7, window_end_ms=99))
    changed = {k for k in original if original[k] != patched[k]}
    assert changed == {"tm_seq", "window_index", "window_end_ms", "threshold"}
    assert P.f32_value(patched["threshold"]) == P.f32_value(W.OP1_THRESHOLD)
