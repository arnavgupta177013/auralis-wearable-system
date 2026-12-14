"""Session gate: state machine, fail-closed admission, stale-state invalidation, faults, gaps and record identity."""

from __future__ import annotations

import itertools

import pytest
from auralis_ble import protocol as P
from hypothesis import given, settings
from hypothesis import strategies as st

import _wire as W
from _harness import new_harness
from auralis_backend.ble.compatibility import CompatibilityPolicy, Finding, GattProfile, TransportKind
from auralis_backend.ble.gate import (
    ALLOWED,
    CONNECTED_STATES,
    FaultReason,
    GateLimits,
    GateResult,
    IllegalTransitionError,
    RejectionReason,
)
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.sessions import BootTransition, ConnectionState, GapKind, RecordType

S = ConnectionState
ALERT_EVENT = P.EVENT_NAMES.index("alert_state")


def reasons(r: GateResult) -> list[RejectionReason]:
    return [x.reason for x in r.rejections]


def gap_kinds(r: GateResult) -> list[GapKind]:
    return [g.kind for g in r.gaps]


def kinds(r: GateResult) -> list[str]:
    return [a.record for a in r.admitted]


def alert_event(h, seq: int, **kw):
    a, b = P.AM_STATE.index("idle"), P.AM_STATE.index("active")
    return h.send(P.T_EVENT, W.event_body(seq=seq, kind=ALERT_EVENT, a=a, b=b, t_ms=h.now_ms), **kw)


# --------------------------------------------------------------------------------------------- happy path
def test_compatible_device_streams_every_record_type(harness):
    r = harness.stream_up()
    assert harness.link.state is S.STREAMING
    assert [t.to_state for t in r.transitions] == [S.CONNECTING, S.COMPATIBILITY_CHECKING, S.COMPATIBLE, S.STREAMING]
    assert kinds(r) == ["session_start"]
    out = GateResult()
    out.extend(harness.send(P.T_INFERENCE, W.inference_body(seq=0)))
    out.extend(harness.send(P.T_DEVICE_STATUS, W.status_body()))
    out.extend(alert_event(harness, 0))
    out.extend(harness.send(P.T_COMM_DIAG, W.comm_diag_body()))
    out.extend(harness.send(P.T_CMD_RESPONSE, W.response_body(request_id=1, cmd=1, result=0)))
    out.extend(harness.send(P.T_DEVICE_INFO, W.Info().body()))
    assert out.rejections == []
    assert kinds(out) == [
        "inference_window",
        "device_status",
        "device_event",
        "link_diagnostics",
        "command_response",
        "device_info",
    ]
    assert all(a.provenance.origin is DataOrigin.DEVICE_LIVE for a in out.admitted)
    report = harness.link.compatibility
    assert report.verdict == "compatible"
    assert report.negotiated is False
    assert report.physical_verification == "not_verified"
    assert report.boot_transition is BootTransition.FIRST_CONNECTION


def test_admitted_records_carry_connection_and_session_provenance(harness):
    harness.stream_up(session_id=7)
    harness.now_ms = 40_000
    r = harness.send(P.T_INFERENCE, W.inference_body(seq=3, window_end_ms=39_000))
    (rec,) = r.admitted
    p = rec.provenance
    assert p.record_key == f"inf:{W.Info().boot_id:08x}:3"
    assert p.ble_session_id == 7
    assert p.connection_id == harness.link.conn.connection_id
    assert p.protocol_minor == 3
    assert p.device_built_ms == 40_000
    assert p.snapshot is False
    assert rec.window_end.method == "receipt_bounded_provisional_delivery_limit"
    assert rec.window_end.earliest < rec.window_end.latest


def test_event_time_has_no_lower_bound(harness):
    harness.stream_up()
    (rec,) = alert_event(harness, 0).admitted
    assert rec.occurred.earliest is None
    assert rec.occurred.method == "receipt_upper_bound_only"


# ------------------------------------------------------------------------------------- fail-closed admission
def test_nothing_is_admitted_before_the_assessment(harness):
    harness.connect()
    r = GateResult()
    r.extend(harness.session_start())
    r.extend(harness.send(P.T_INFERENCE, W.inference_body(seq=0)))
    assert r.admitted == []
    assert r.rejections == []
    assert len(harness.link.conn.pending) == 2


def test_held_records_are_released_in_order_after_a_compatible_assessment(harness):
    harness.connect()
    harness.session_start()
    harness.send(P.T_INFERENCE, W.inference_body(seq=0, window_end_ms=1), flags=P.F_SNAPSHOT)
    r = harness.read_info(W.Info())
    assert kinds(r) == ["session_start", "inference_window"]
    assert harness.link.state is S.STREAMING


def test_held_records_are_not_admitted_once_their_release_faults_the_connection(make_link):
    """Records held before the assessment are released in order; if one of them exhausts the rejection budget and
    faults the connection, the records still held behind it are refused, never admitted into a faulted session."""
    h = make_link(limits=GateLimits(max_rejected_records=0))
    h.connect()
    h.session_start()
    h.send(P.T_INFERENCE, W.inference_body(seq=0, threshold=0.25))  # contract violation once released
    h.send(P.T_INFERENCE, W.inference_body(seq=1))  # valid, but behind the record that faults the connection
    r = h.read_info(W.Info())
    assert kinds(r) == ["session_start"]
    assert reasons(r) == [RejectionReason.CONTRACT_VIOLATION, RejectionReason.NOT_ADMITTING]
    assert h.link.state is S.FAULTED
    assert h.link.conn.fault is FaultReason.REJECTED_RECORD_BUDGET_EXCEEDED


def test_in_stream_device_info_triggers_the_assessment(harness):
    """Firmware order: SESSION_START, DEVICE_INFO, snapshot INFERENCE (the INFO characteristic is optional)."""
    harness.connect()
    harness.session_start()
    r = harness.send(P.T_DEVICE_INFO, W.Info().body())
    assert kinds(r) == ["session_start", "device_info"]
    assert harness.link.state is S.STREAMING


@pytest.mark.parametrize(
    "info",
    [
        W.Info(model_digest=0x12345678),
        W.Info(board=2, hw_revision=2),
        W.Info(minor=4),
        W.Info(capabilities=W.caps("inference", "device_status", "events")),
    ],
    ids=["model", "retired_rev_c", "newer_minor", "no_lesc"],
)
def test_held_records_are_discarded_when_the_device_is_incompatible(harness, info):
    harness.connect()
    harness.session_start()
    harness.send(P.T_INFERENCE, W.inference_body(seq=0))
    r = harness.read_info(info)
    assert harness.link.state is S.INCOMPATIBLE
    assert r.admitted == []
    assert reasons(r) == [RejectionReason.PRE_ADMISSION_DISCARDED] * 2
    later = harness.send(P.T_INFERENCE, W.inference_body(seq=1))
    assert later.admitted == []
    assert reasons(later) == [RejectionReason.NOT_ADMITTING]


def test_synthetic_device_data_is_refused_on_a_physical_link(harness):
    harness.connect()
    r = harness.read_info(W.Info(), flags=P.F_SYNTHETIC)
    assert harness.link.state is S.INCOMPATIBLE
    assert {f.code for f in harness.link.compatibility.findings} == {Finding.SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT.value}
    assert r.admitted == []


def test_pre_admission_buffer_is_bounded_and_drops_the_oldest(make_link):
    h = make_link(limits=GateLimits(pre_admission_capacity=3))
    h.connect()
    for seq in range(5):
        h.send(P.T_INFERENCE, W.inference_body(seq=seq))
    drops = [g for r in h.log for g in r.gaps if g.kind is GapKind.PRE_ADMISSION_DROPPED]
    assert len(drops) == 2
    assert all(g.record_type is RecordType.INFERENCE for g in drops)
    assert len(h.link.conn.pending) == 3


def test_device_info_timeout_makes_the_connection_incompatible(harness):
    harness.connect()
    harness.session_start()
    assert harness.advance(9_999).transitions == []
    r = harness.advance(1)
    assert harness.link.state is S.INCOMPATIBLE
    assert harness.link.compatibility.findings[0].code == Finding.DEVICE_INFO_TIMEOUT.value
    assert reasons(r) == [RejectionReason.PRE_ADMISSION_DISCARDED]


def test_session_start_timeout_faults_a_compatible_connection(harness):
    harness.connect()
    harness.read_info(W.Info())
    assert harness.link.state is S.COMPATIBLE
    harness.advance(10_000)
    assert harness.link.state is S.FAULTED
    assert harness.link.conn.fault is FaultReason.SESSION_START_TIMEOUT


def test_records_before_session_start_are_rejected(harness):
    harness.connect()
    harness.read_info(W.Info())
    r = harness.send(P.T_INFERENCE, W.inference_body(seq=0))
    assert reasons(r) == [RejectionReason.RECORD_BEFORE_SESSION_START]
    assert r.admitted == []


def test_unsupported_major_version_during_checking_is_incompatible(harness):
    harness.connect()
    harness.send_raw(W.message(P.T_DEVICE_INFO, W.Info().body(), major=2))
    assert harness.link.state is S.INCOMPATIBLE
    assert harness.link.compatibility.findings[0].code == Finding.UNSUPPORTED_MAJOR_VERSION.value


# ------------------------------------------------------------------------------------ stale-state invalidation
def test_disconnect_discards_the_assessment_and_admits_nothing_afterwards(harness):
    harness.stream_up()
    harness.link.disconnected()
    assert harness.link.state is S.DISCONNECTED
    assert harness.link.compatibility is None
    assert not harness.link.admitting
    r = harness.link.notification(b"\x00\x00\x00\x01" + b"\x00" * 10, 0)
    assert reasons(r) == [RejectionReason.NOT_ADMITTING]


def test_reconnect_requires_a_fresh_assessment(harness):
    harness.stream_up()
    first = harness.link.conn.connection_id
    harness.link.disconnected()
    harness.link.reconnect_scheduled()
    harness.connect()
    assert harness.link.state is S.COMPATIBILITY_CHECKING
    assert harness.link.conn.connection_id != first
    r = harness.session_start(first_session=False, session_id=2)
    assert r.admitted == []  # held: the previous connection's verdict is never reused
    r = harness.read_info(W.Info())
    assert kinds(r) == ["session_start"]
    assert harness.link.compatibility.boot_transition is BootTransition.SAME_BOOT_RECONNECT


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (W.Info(boot_id=0x0B007002), BootTransition.DEVICE_REBOOTED),
        (W.Info(boot_id=0x0B007002, fw_version="0.5.1"), BootTransition.FIRMWARE_CHANGED),
        (W.Info(boot_id=0x0B007002, source_digest=0x11111111), BootTransition.FIRMWARE_CHANGED),
        (
            W.Info(boot_id=0x0B007002, board=1, hw_revision=1, pin_profile="perfboard_confirmed"),
            BootTransition.HARDWARE_IDENTITY_CHANGED,
        ),
    ],
    ids=["reboot", "fw_version", "source_digest", "hardware"],
)
def test_reconnect_classifies_the_boot_transition(harness, second, expected):
    harness.stream_up()
    harness.link.disconnected()
    harness.stream_up(second)
    assert harness.link.state is S.STREAMING
    assert harness.link.compatibility.boot_transition is expected


def test_same_boot_with_a_different_declaration_is_an_identity_conflict(harness):
    harness.stream_up()
    harness.link.disconnected()
    harness.connect()
    harness.read_info(W.Info(fw_version="0.5.1"))  # same boot_id
    assert harness.link.state is S.INCOMPATIBLE
    assert Finding.IDENTITY_CONFLICT.value in {f.code for f in harness.link.compatibility.findings}


def test_incompatible_connection_does_not_change_the_reference_identity(harness):
    harness.stream_up()
    reference = harness.link.last_compatible_identity
    harness.link.disconnected()
    harness.connect()
    harness.read_info(W.Info(boot_id=5, model_digest=1))
    assert harness.link.state is S.INCOMPATIBLE
    assert harness.link.last_compatible_identity == reference
    harness.link.disconnected()
    harness.stream_up(first_session=False, session_id=2)  # what the same boot reports on its next session
    assert harness.link.compatibility.boot_transition is BootTransition.SAME_BOOT_RECONNECT


def test_record_keys_are_stable_across_reconnects(harness):
    harness.stream_up()
    k1 = harness.send(P.T_INFERENCE, W.inference_body(seq=9)).admitted[0].provenance.record_key
    harness.link.disconnected()
    harness.stream_up(first_session=False, session_id=2, next_inference_seq=10)
    k2 = harness.send(P.T_INFERENCE, W.inference_body(seq=9), flags=P.F_SNAPSHOT).admitted[0].provenance.record_key
    assert k1 == k2


# -------------------------------------------------------------------------------------- mid-connection faults
@pytest.mark.parametrize(
    ("kw", "fault"),
    [
        ({"minor": 0}, FaultReason.PROTOCOL_MINOR_CHANGED),
        ({"flags": P.F_SYNTHETIC}, FaultReason.DATA_ORIGIN_CHANGED),
        ({"flags": P.F_DIAG_BUILD}, FaultReason.BUILD_CHANGED),
    ],
)
def test_header_departures_from_the_assessment_fault_the_connection(harness, kw, fault):
    harness.stream_up()
    r = harness.send(P.T_INFERENCE, W.inference_body(seq=0), **kw)
    assert harness.link.state is S.FAULTED
    assert harness.link.conn.fault is fault
    assert r.admitted == []
    after = harness.send(P.T_INFERENCE, W.inference_body(seq=1))
    assert after.admitted == []
    assert reasons(after) == [RejectionReason.NOT_ADMITTING]


def test_major_version_change_mid_stream_faults(harness):
    harness.stream_up()
    harness.send_raw(W.message(P.T_INFERENCE, W.inference_body(seq=0), major=2))
    assert harness.link.conn.fault is FaultReason.PROTOCOL_MAJOR_CHANGED


def test_changed_in_stream_device_info_faults(harness):
    harness.stream_up()
    harness.send(P.T_DEVICE_INFO, W.Info(fw_version="0.8.0").body())
    assert harness.link.conn.fault is FaultReason.IDENTITY_CHANGED_MID_CONNECTION


def test_changed_info_characteristic_faults_and_an_identical_one_does_not(harness):
    harness.stream_up()
    assert harness.read_info(W.Info()).transitions == []
    assert harness.link.state is S.STREAMING
    harness.read_info(W.Info(boot_id=1))
    assert harness.link.conn.fault is FaultReason.IDENTITY_CHANGED_MID_CONNECTION


def test_status_naming_another_board_faults(harness):
    harness.stream_up()
    # a coherent DevKit status record (battery not sensed) on an as-built connection
    r = harness.send(P.T_DEVICE_STATUS, W.status_body("status_calibrating"))
    assert r.admitted == []
    assert harness.link.conn.fault is FaultReason.IDENTITY_INCONSISTENT_ACROSS_RECORDS


def test_unencrypted_link_report_faults(harness):
    harness.stream_up()
    harness.send(P.T_COMM_DIAG, W.comm_diag_body(encrypted=False))
    assert harness.link.conn.fault is FaultReason.LINK_NOT_ENCRYPTED


# ------------------------------------------------------------------------------------------------ GATT profile
@pytest.mark.parametrize(
    ("gatt", "code"),
    [
        (GattProfile.of([], {P.UUID_INFO: ["read"], P.UUID_DATA: ["notify"]}), Finding.GATT_SERVICE_MISSING),
        (GattProfile.of([P.UUID_SERVICE], {P.UUID_DATA: ["notify"]}), Finding.GATT_CHARACTERISTIC_MISSING),
        (GattProfile.of([P.UUID_SERVICE], {P.UUID_INFO: ["read"]}), Finding.GATT_CHARACTERISTIC_MISSING),
        (
            GattProfile.of([P.UUID_SERVICE], {P.UUID_INFO: ["read"], P.UUID_DATA: ["read"]}),
            Finding.GATT_PROPERTY_MISSING,
        ),
    ],
    ids=["no_service", "no_info", "no_data", "data_not_notify"],
)
def test_a_peer_without_the_required_gatt_profile_is_incompatible_before_any_read(harness, gatt, code):
    harness.connect(gatt)
    assert harness.link.state is S.INCOMPATIBLE
    assert code.value in {f.code for f in harness.link.compatibility.findings}
    assert harness.read_info(W.Info()).admitted == []
    assert harness.link.state is S.INCOMPATIBLE


def test_missing_command_channel_is_a_warning_carried_into_the_report(harness):
    harness.connect(GattProfile.of([P.UUID_SERVICE.upper()], {P.UUID_INFO.upper(): ["READ"], P.UUID_DATA: ["notify"]}))
    harness.read_info(W.Info())
    assert harness.link.state is S.COMPATIBLE
    report = harness.link.compatibility
    assert [(f.code, f.severity) for f in report.findings] == [
        (Finding.GATT_COMMAND_CHANNEL_UNAVAILABLE.value, "warning")
    ]


@pytest.mark.parametrize(
    ("missing", "type_", "body"),
    [
        ("comm_diag", P.T_COMM_DIAG, W.comm_diag_body()),
        ("cmd_query", P.T_CMD_RESPONSE, W.response_body(request_id=1, cmd=1, result=0)),
    ],
)
def test_records_of_an_undeclared_type_are_refused(harness, missing, type_, body):
    caps = W.caps(*(c for c in W.FIRMWARE_CAPS if c != missing))
    harness.stream_up(W.Info(capabilities=caps))
    r = harness.send(type_, body)
    assert reasons(r) == [RejectionReason.UNDECLARED_RECORD_TYPE]
    assert r.admitted == []


# ------------------------------------------------------------------------------------- validation and budgets
def test_contract_violation_is_rejected_without_echoing_values(harness):
    harness.stream_up()
    r = harness.send(P.T_INFERENCE, W.inference_body(seq=0, threshold=0.25))
    assert reasons(r) == [RejectionReason.CONTRACT_VIOLATION]
    assert "0.25" not in r.rejections[0].detail
    assert gap_kinds(r) == [GapKind.REJECTED_RECORDS]
    assert harness.link.state is S.STREAMING


def test_rejected_record_budget_faults_the_connection(make_link):
    h = make_link(limits=GateLimits(max_rejected_records=2))
    h.stream_up()
    for seq in range(3):
        h.send(P.T_INFERENCE, W.inference_body(seq=seq, threshold=0.25))
    assert h.link.conn.fault is FaultReason.REJECTED_RECORD_BUDGET_EXCEEDED


def test_protocol_error_budget_faults_the_connection(make_link):
    h = make_link(limits=GateLimits(max_protocol_errors=2))
    h.stream_up()
    bad = bytearray(W.message(P.T_INFERENCE, W.inference_body(seq=0)))
    bad[-1] ^= 0xFF
    for _ in range(3):
        h.send_raw(bytes(bad))
    assert h.link.conn.fault is FaultReason.PROTOCOL_ERROR_BUDGET_EXCEEDED


def test_unknown_message_type_is_skipped_not_counted(harness):
    harness.stream_up()
    for _ in range(40):
        r = harness.send(0x3E, b"\x00" * 4)
        assert reasons(r) == [RejectionReason.UNKNOWN_RECORD_TYPE]
    assert harness.link.state is S.STREAMING


def test_command_messages_from_the_device_are_not_records(harness):
    harness.stream_up()
    r = harness.send(P.T_COMMAND, bytes([0x02, 0x01, 0x00]))
    assert reasons(r) == [RejectionReason.UNEXPECTED_RECORD_TYPE]


def test_unknown_event_kind_is_a_contract_violation(harness):
    harness.stream_up()
    r = harness.send(P.T_EVENT, W.event_body(seq=0, kind=200))
    assert reasons(r) == [RejectionReason.CONTRACT_VIOLATION]


# -------------------------------------------------------------------------------------------------------- gaps
def test_session_start_reports_become_gaps(harness):
    r = harness.stream_up(first_session=False, disconnected_ms=45_000, events_missed=2, inference_missed=9)
    gaps = {(g.kind, g.record_type): g for g in r.gaps}
    assert gaps[(GapKind.DEVICE_REPORTED_MISSED, RecordType.INFERENCE)].records_missing == 9
    assert gaps[(GapKind.DEVICE_REPORTED_MISSED, RecordType.EVENT)].records_missing == 2
    assert gaps[(GapKind.DISCONNECTED_INTERVAL, None)].device_duration_ms == 45_000


def test_sequence_jumps_become_gaps_and_snapshots_do_not(harness):
    harness.stream_up(next_inference_seq=5, next_event_seq=3)
    assert harness.send(P.T_INFERENCE, W.inference_body(seq=4), flags=P.F_SNAPSHOT).gaps == []
    assert harness.send(P.T_INFERENCE, W.inference_body(seq=5)).gaps == []
    (gap,) = harness.send(P.T_INFERENCE, W.inference_body(seq=8)).gaps
    assert (gap.kind, gap.records_missing, gap.first_missing_seq, gap.last_missing_seq) == (
        GapKind.INFERENCE_SEQUENCE_GAP,
        2,
        6,
        7,
    )
    (egap,) = alert_event(harness, 5).gaps
    assert (egap.kind, egap.records_missing) == (GapKind.EVENT_SEQUENCE_GAP, 2)


def test_a_late_window_neither_rewinds_the_sequence_nor_invents_a_gap(harness):
    """A window delivered out of order (not a snapshot) is admitted without a gap; the highest sequence seen is kept,
    so the next in-order window does not report the late window's successor as missing."""
    harness.stream_up(next_inference_seq=5)
    assert harness.send(P.T_INFERENCE, W.inference_body(seq=5)).gaps == []
    (gap,) = harness.send(P.T_INFERENCE, W.inference_body(seq=7)).gaps
    assert (gap.records_missing, gap.first_missing_seq, gap.last_missing_seq) == (1, 6, 6)
    late = harness.send(P.T_INFERENCE, W.inference_body(seq=6))
    assert (kinds(late), late.gaps, late.rejections) == (["inference_window"], [], [])
    assert harness.send(P.T_INFERENCE, W.inference_body(seq=8)).gaps == []
    assert harness.link.conn.last_inference_seq == 8


def test_transport_sequence_gap_is_reported(harness):
    harness.stream_up()
    harness.skip_seq(3)
    r = harness.send(P.T_INFERENCE, W.inference_body(seq=0))
    assert GapKind.TRANSPORT_SEQUENCE_GAP in gap_kinds(r)
    assert kinds(r) == ["inference_window"]


# ---------------------------------------------------------------------------------------------- state machine
def test_transition_table_covers_every_state():
    assert set(ALLOWED) == set(S)
    for targets in ALLOWED.values():
        assert targets <= set(S)
    assert S.STREAMING not in ALLOWED[S.COMPATIBILITY_CHECKING]  # compatibility is never skipped
    assert ALLOWED[S.INCOMPATIBLE] == {S.DISCONNECTED}
    assert ALLOWED[S.FAULTED] == {S.DISCONNECTED}


@pytest.mark.parametrize(
    "steps",
    [
        ["connected"],  # from discovered
        ["connecting", "reconnect_scheduled"],
        ["connecting", "connected", "connecting"],
        ["reconnect_abandoned"],
    ],
)
def test_illegal_transitions_raise(harness, steps):
    link = harness.link

    def step(name: str) -> None:
        getattr(link, name)(0, GattProfile.documented()) if name == "connected" else getattr(link, name)()

    for name in steps[:-1]:
        step(name)
    before = link.state
    with pytest.raises(IllegalTransitionError):
        step(steps[-1])
    assert link.state is before


def test_an_illegal_connected_call_leaves_the_streaming_connection_untouched(harness):
    harness.stream_up()
    conn = harness.link.conn
    with pytest.raises(IllegalTransitionError):
        harness.link.connected(5, GattProfile.documented())
    assert harness.link.conn is conn
    assert harness.link.state is S.STREAMING
    assert harness.send(P.T_INFERENCE, W.inference_body(seq=0)).admitted


def test_reconnect_cycle_and_rediscovery(harness):
    harness.connect()
    harness.link.disconnected()
    harness.link.reconnect_scheduled()
    harness.link.reconnect_abandoned()
    harness.link.rediscovered()
    assert harness.link.state is S.DISCOVERED
    assert len(harness.link.history) == 6


def test_simulated_transport_admits_only_synthetic_records(make_link):
    h = make_link(transport=TransportKind.SIMULATED)
    h.connect()
    h.read_info(W.Info(), flags=P.F_SYNTHETIC)
    h.send(P.T_SESSION_START, W.session_start_body(), flags=P.F_SYNTHETIC)
    r = h.send(P.T_INFERENCE, W.inference_body(seq=0), flags=P.F_SYNTHETIC)
    assert r.admitted[0].provenance.origin is DataOrigin.SIMULATED
    h.send(P.T_INFERENCE, W.inference_body(seq=1))
    assert h.link.conn.fault is FaultReason.DATA_ORIGIN_CHANGED


def test_allowed_synthetic_device_data_is_labelled(make_link):
    h = make_link(policy=CompatibilityPolicy(allow_synthetic_device_data=True))
    h.connect()
    h.read_info(W.Info(), flags=P.F_SYNTHETIC)
    h.send(P.T_SESSION_START, W.session_start_body(), flags=P.F_SYNTHETIC)
    r = h.send(P.T_INFERENCE, W.inference_body(seq=0), flags=P.F_SYNTHETIC)
    assert r.admitted[0].provenance.origin is DataOrigin.DEVICE_SYNTHETIC


# ------------------------------------------------------------------------------------------------- properties
OPS = st.sampled_from(
    [
        "connect",
        "info_ok",
        "info_bad",
        "info_other_boot",
        "session",
        "inference",
        "inference_bad",
        "status",
        "synthetic",
        "minor0",
        "garbage",
        "advance",
        "disconnect",
        "reconnect",
    ]
)


@settings(max_examples=300, deadline=None)
@given(ops=st.lists(OPS, max_size=40))
def test_property_records_are_admitted_only_from_a_compatible_streaming_connection(ops):
    h = new_harness()
    seq = itertools.count()
    for op in ops:
        before = h.link.state
        try:
            r = {
                "connect": h.connect,
                "info_ok": lambda: h.read_info(W.Info()),
                "info_bad": lambda: h.read_info(W.Info(model_digest=1)),
                "info_other_boot": lambda: h.read_info(W.Info(boot_id=77)),
                "session": h.session_start,
                "inference": lambda: h.send(P.T_INFERENCE, W.inference_body(seq=next(seq))),
                "inference_bad": lambda: h.send(P.T_INFERENCE, W.inference_body(seq=next(seq), threshold=1.0)),
                "status": lambda: h.send(P.T_DEVICE_STATUS, W.status_body()),
                "synthetic": lambda: h.send(P.T_INFERENCE, W.inference_body(seq=next(seq)), flags=P.F_SYNTHETIC),
                "minor0": lambda: h.send(P.T_INFERENCE, W.inference_body(seq=next(seq)), minor=0),
                "garbage": lambda: h._keep(h.link.notification(b"\x07\x00\x00\x02garbage", h.now_ms)),
                "advance": lambda: h.advance(4_000),
                "disconnect": h.link.disconnected,
                "reconnect": h.link.reconnect_scheduled,
            }[op]()
        except IllegalTransitionError:
            assert h.link.state is before  # a refused transition changes nothing
            continue
        if r.admitted:
            assert h.link.state in (S.COMPATIBLE, S.STREAMING) or any(t.to_state is S.STREAMING for t in r.transitions)
            report = h.link.compatibility
            assert report is not None
            assert report.verdict == "compatible"
            for a in r.admitted:
                assert a.provenance.origin is DataOrigin.DEVICE_LIVE
                assert a.provenance.protocol_minor == 1
                assert a.provenance.connection_id == h.link.conn.connection_id
        if h.link.state not in CONNECTED_STATES:
            assert h.link.conn is None
