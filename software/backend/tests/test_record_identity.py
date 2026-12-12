"""Record identity (backend-data-contracts.md, "Record identity"): what a record key separates and what it merges.

A key never causes the gate to drop anything: the gate admits every valid record and only names it. These tests
pin the naming. Two deliveries of one record get one key; two observations get two keys, also when their content
is identical; a boot_id that a later boot drew again starts a new boot generation, so a sequence that restarted
cannot collide with the earlier boot's records.
"""

from __future__ import annotations

from auralis_ble import protocol as P

import _wire as W
from auralis_backend.ble import mapping as M
from auralis_backend.ble.compatibility import Finding
from auralis_backend.ble.gate import GateLimits
from auralis_backend.domain.sessions import BootTransition, GapKind

BOOT = f"{W.Info().boot_id:08x}"
ALERT_EVENT = P.EVENT_NAMES.index("alert_state")


def key(result) -> str:
    (record,) = result.admitted
    return record.provenance.record_key


def generation(result) -> int:
    (record,) = result.admitted
    return record.provenance.boot_generation


def findings(h) -> dict[str, str]:
    return {f.code: f.detail for f in h.link.compatibility.findings}


def event(h, seq: int, *, t_ms: int = 100):
    a, b = P.AM_STATE.index("idle"), P.AM_STATE.index("active")
    return h.send(P.T_EVENT, W.event_body(seq=seq, kind=ALERT_EVENT, a=a, b=b, t_ms=t_ms))


def reconnect(h, **session):
    h.link.disconnected()
    return h.stream_up(**session)


# -------------------------------------------------------------------------------- one record, one key
def test_a_re_sent_status_has_the_key_of_the_original(harness):
    """The SNAPSHOT flag and the transport framing are not part of the identity: only the body and build time."""
    harness.stream_up()
    first = key(harness.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=600_000))
    again = key(harness.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=600_000, flags=P.F_SNAPSHOT))
    assert first == again
    assert first == f"sts:{BOOT}:600000:{M.body_digest(W.status_body())}"


def test_the_body_digest_covers_the_body_only():
    body = W.comm_diag_body()
    assert M.body_digest(body) == M.body_digest(bytes(body))
    assert M.body_digest(body) != M.body_digest(body + b"\x00")
    assert len(M.body_digest(body)) == 16


def test_the_same_inference_window_after_a_reconnect_keeps_its_key(harness):
    harness.stream_up()
    k1 = key(harness.send(P.T_INFERENCE, W.inference_body(seq=9)))
    reconnect(harness, first_session=False, session_id=2, next_inference_seq=10)
    k2 = key(harness.send(P.T_INFERENCE, W.inference_body(seq=9), flags=P.F_SNAPSHOT))
    assert k1 == k2 == f"inf:{BOOT}:9"
    assert Finding.BOOT_ID_REUSE_DETECTED.value not in findings(harness)


# ------------------------------------------------------------------------- two observations, two keys
def test_identical_consecutive_events_are_two_records(harness):
    """Same kind, same transition, same device time: still two occurrences, told apart by event_seq."""
    harness.stream_up()
    assert key(event(harness, 0)) != key(event(harness, 1))


def test_identical_status_bodies_built_at_different_times_are_two_records(harness):
    harness.stream_up()
    k1 = key(harness.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=600_000))
    k2 = key(harness.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=605_000))
    assert k1 != k2


def test_a_session_counter_that_comes_round_again_is_a_new_session_start(harness):
    """session_id is 16 bits: within one boot it can repeat. The connection keeps the two SESSION_STARTs apart."""
    k1 = key(harness.stream_up(session_id=7))
    k2 = key(reconnect(harness, first_session=False, session_id=7))
    assert k1 != k2
    assert k1.startswith(f"ses:{BOOT}:7:con_")
    assert Finding.BOOT_ID_REUSE_DETECTED.value not in findings(harness)


def test_command_responses_are_scoped_to_their_connection(harness):
    harness.stream_up()
    k1 = key(harness.send(P.T_CMD_RESPONSE, W.response_body(request_id=1, cmd=1, result=0)))
    reconnect(harness, first_session=False, session_id=2)
    k2 = key(harness.send(P.T_CMD_RESPONSE, W.response_body(request_id=1, cmd=1, result=0)))
    assert k1 != k2


# -------------------------------------------------------------------------------- reused boot_id
def test_a_first_session_under_a_known_boot_id_is_a_new_boot(harness):
    harness.stream_up()
    before = harness.send(P.T_INFERENCE, W.inference_body(seq=5))
    after_start = reconnect(harness, first_session=True, session_id=1, next_inference_seq=0)
    after = harness.send(P.T_INFERENCE, W.inference_body(seq=5))
    assert key(before) == f"inf:{BOOT}:5"
    assert key(after) == f"inf:{BOOT}.1:5"
    assert (generation(before), generation(after)) == (0, 1)
    assert generation(after_start) == 1  # the SESSION_START itself belongs to the new boot
    assert harness.link.compatibility.boot_transition is BootTransition.DEVICE_REBOOTED
    assert "first session since boot" in findings(harness)[Finding.BOOT_ID_REUSE_DETECTED.value]


def test_an_inference_sequence_that_went_back_is_a_new_boot(harness):
    harness.stream_up()
    harness.send(P.T_INFERENCE, W.inference_body(seq=40))
    reconnect(harness, first_session=False, session_id=2, next_inference_seq=3)
    assert key(harness.send(P.T_INFERENCE, W.inference_body(seq=3))) == f"inf:{BOOT}.1:3"
    assert "inference sequence went back" in findings(harness)[Finding.BOOT_ID_REUSE_DETECTED.value]


def test_an_event_sequence_that_went_back_is_a_new_boot(harness):
    harness.stream_up()
    event(harness, 12)
    reconnect(harness, first_session=False, session_id=2, next_event_seq=0)
    assert key(event(harness, 0)) == f"evt:{BOOT}.1:0"
    assert "event sequence went back" in findings(harness)[Finding.BOOT_ID_REUSE_DETECTED.value]


def test_a_session_start_announcing_a_later_sequence_is_the_same_boot(harness):
    harness.stream_up()
    harness.send(P.T_INFERENCE, W.inference_body(seq=40))
    event(harness, 12)
    reconnect(harness, first_session=False, session_id=2, next_inference_seq=41, next_event_seq=13)
    assert key(harness.send(P.T_INFERENCE, W.inference_body(seq=41))) == f"inf:{BOOT}:41"
    assert harness.link.compatibility.boot_transition is BootTransition.SAME_BOOT_RECONNECT
    assert (
        findings(harness).keys().isdisjoint({Finding.BOOT_ID_REUSE_DETECTED.value, Finding.DEVICE_TIME_REGRESSED.value})
    )


def test_device_time_going_back_alone_separates_without_claiming_a_reboot(harness):
    """The 49.7-day wraparound looks the same: a new generation, but the transition is not rewritten."""
    harness.stream_up()
    harness.send(P.T_INFERENCE, W.inference_body(seq=40), t_ms=4_000_000_000)
    reconnect(harness, first_session=False, session_id=2, next_inference_seq=41)
    assert key(harness.send(P.T_INFERENCE, W.inference_body(seq=41))) == f"inf:{BOOT}.1:41"
    assert harness.link.compatibility.boot_transition is BootTransition.SAME_BOOT_RECONNECT
    assert "device time went back" in findings(harness)[Finding.DEVICE_TIME_REGRESSED.value]
    assert Finding.BOOT_ID_REUSE_DETECTED.value not in findings(harness)


def test_a_boot_id_returning_after_another_boot_is_still_told_apart(harness):
    harness.stream_up()
    harness.send(P.T_INFERENCE, W.inference_body(seq=5))
    harness.link.disconnected()  # first boot is over: another boot_id follows ...
    harness.stream_up(W.Info(boot_id=0x0B007002))
    harness.link.disconnected()
    harness.stream_up()  # ... and then a boot that drew the first boot_id again
    assert key(harness.send(P.T_INFERENCE, W.inference_body(seq=5))) == f"inf:{BOOT}.1:5"


def test_gaps_name_the_boot_generation(harness):
    harness.stream_up()
    harness.send(P.T_INFERENCE, W.inference_body(seq=5))
    r = reconnect(harness, first_session=True, inference_missed=2)
    (gap,) = [g for g in r.gaps if g.kind is GapKind.DEVICE_REPORTED_MISSED]
    assert (gap.boot_id, gap.boot_generation) == (BOOT, 1)


def test_the_boot_history_is_bounded(make_link):
    """A boot forgotten under the bound cannot be recognised again (backend-data-contracts.md documents this)."""
    h = make_link(limits=GateLimits(boot_history=2))
    for boot_id in (0x0B007001, 0x0B007002, 0x0B007003):
        h.stream_up(W.Info(boot_id=boot_id))
        h.link.disconnected()
    assert list(h.link.boots) == ["0b007002", "0b007003"]


def test_an_incompatible_connection_records_no_boot(harness):
    harness.stream_up()
    harness.link.disconnected()
    harness.connect()
    harness.read_info(W.Info(boot_id=0x0B0070FF, model_digest=1))
    assert "0b0070ff" not in harness.link.boots
