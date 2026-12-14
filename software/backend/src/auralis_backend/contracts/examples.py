"""Example payloads for the frontend handoff (``contracts/examples/``).

Every example is built through the domain models, so an example that violates the contract cannot be generated.
Inference windows and device status come from the repository's synthetic telemetry fixtures
(documentation/system-architecture/telemetry/fixtures/, provenance "synthetic"), so the values are those of the
reference contract, not invented. Identifiers and times are fixed so the files are reproducible. Every example is
marked synthetic: ``origin`` is ``simulated``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..ble.mapping import device_status_from_serial, inference_window_from_serial, receipt_bounded
from ..domain.application import (
    AlertEpisode,
    Coverage,
    DeviceHealth,
    LiveSnapshot,
    RecordingSession,
    SessionAnalytics,
    SyncState,
    WindowCounts,
    WithheldReasonCount,
)
from ..domain.common import ContractModel, DataOrigin, Freshness, TimeEstimate
from ..domain.records import DeviceStatusRecord, InferenceWindowRecord
from ..domain.sessions import (
    BootTransition,
    CompatibilityFindingModel,
    CompatibilityReport,
    ConnectionState,
    DataGap,
    GapKind,
    RecordProvenance,
    RecordType,
)
from . import realtime as RT
from .api_models import ErrorBody, ErrorCode, ErrorResponse, PageInfo

FIXTURES = Path(__file__).resolve().parents[5] / "documentation" / "system-architecture" / "telemetry"
T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
DEVICE = "dev_0000000000examplep4dev"
SESSION = "ses_0000000000examplesession"
CONNECTION = "con_00000000000000000000ex01"
BOOT = "b0071d01"


def _fixture(rel: str, pick: Any) -> dict[str, Any]:
    path = FIXTURES / "fixtures" / rel
    if not path.is_file():
        raise FileNotFoundError(f"example source {path} is missing (run from a repository checkout)")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if pick(r):
                return dict(r)
    raise LookupError(f"no record in {rel} matches the example selector")


def _provenance(rtype: RecordType, key: str, transport_seq: int, built_ms: int, at: datetime) -> RecordProvenance:
    return RecordProvenance(
        origin=DataOrigin.SIMULATED,
        record_type=rtype,
        record_key=key,
        boot_id=BOOT,
        boot_generation=0,
        connection_id=CONNECTION,
        ble_session_id=1,
        transport_seq=transport_seq,
        protocol_minor=3,
        device_built_ms=built_ms,
        received_at=at,
        snapshot=False,
        diagnostic_build=False,
    )


def build_examples() -> dict[str, ContractModel]:
    valid = inference_window_from_serial(
        _fixture(
            "nominal_session.jsonl", lambda r: r["inference"]["state"] == "valid" and r["decision"]["window_alert"]
        )
    )
    withheld = inference_window_from_serial(
        _fixture("signal_loss_during_alert.jsonl", lambda r: r["inference"]["state"] == "withheld")
    )
    status_raw = _fixture(
        "device_status/reliability_session.jsonl", lambda r: r["reliability"]["state"] == "monitoring_ready"
    )
    status = device_status_from_serial(status_raw)

    at = T0 + timedelta(minutes=12)
    inference_record = InferenceWindowRecord(
        provenance=_provenance(
            RecordType.INFERENCE, f"inf:{BOOT}:{valid.device_seq}", 41, valid.window_end_device_ms + 120, at
        ),
        window=valid,
        window_end=receipt_bounded(
            at, valid.window_end_device_ms + 120, valid.window_end_device_ms, bounded_delivery=True
        ),
    )
    withheld_record = InferenceWindowRecord(
        provenance=_provenance(
            RecordType.INFERENCE, f"inf:{BOOT}:{withheld.device_seq}", 52, withheld.window_end_device_ms + 80, at
        ),
        window=withheld,
        window_end=receipt_bounded(
            at, withheld.window_end_device_ms + 80, withheld.window_end_device_ms, bounded_delivery=True
        ),
    )
    status_record = DeviceStatusRecord(
        provenance=_provenance(RecordType.DEVICE_STATUS, f"sts:{BOOT}:600000:0f1e2d3c4b5a6978", 40, 600_000, at),
        status=status,
        built=receipt_bounded(at, 600_000, 600_000, bounded_delivery=True),
    )
    report = CompatibilityReport(
        verdict="compatible",
        negotiated=False,
        findings=[
            CompatibilityFindingModel(
                code="pin_profile_provisional",
                severity="warning",
                detail="pin profile 'perfboard_p4_as_built_provisional' is not a confirmed wiring",
            )
        ],
        hardware_line="perfboard_p4_as_built",
        data_origin=DataOrigin.SIMULATED,
        physical_verification="not_verified",
        boot_transition=BootTransition.FIRST_CONNECTION,
        assessed_at=T0,
    )
    incompatible = CompatibilityReport(
        verdict="incompatible",
        negotiated=False,
        findings=[
            CompatibilityFindingModel(
                code="retired_hardware_profile",
                severity="rejection",
                detail="the retired provisional Rev C profile assumed a superseded EDA topology; its EDA values are "
                "not interpretable",
            )
        ],
        hardware_line="retired_rev_c_provisional",
        data_origin=DataOrigin.DEVICE_LIVE,
        physical_verification="not_verified",
        boot_transition=None,
        assessed_at=T0,
    )
    gap = DataGap(
        kind=GapKind.DISCONNECTED_INTERVAL,
        boot_id=BOOT,
        boot_generation=0,
        connection_id=CONNECTION,
        records_missing=None,
        device_duration_ms=45_000,
        detected_at=at,
        detail="the device had no session",
    )
    counts = WindowCounts(observed=140, valid=112, withheld=21, not_ready=7)
    coverage = Coverage(
        windows=counts,
        expected_windows=150,
        missing_windows_reported=9,
        unobserved_ms=45_000,
        valid_fraction_of_observed=round(112 / 140, 4),
    )
    session = RecordingSession(
        session_id=SESSION,
        device_id=DEVICE,
        boot_id=BOOT,
        boot_generation=0,
        origin=DataOrigin.SIMULATED,
        firmware_version="0.7.0",
        protocol_version="1.3",
        hardware_line="perfboard_p4_as_built",
        model_identity="D/stepc-1/f52d357a",
        first_received_at=T0,
        last_received_at=at,
        local_utc_offset_minutes=None,
        connections=2,
        open=True,
        coverage=coverage,
    )
    analytics = SessionAnalytics(
        session_id=SESSION,
        coverage=coverage,
        positive_smoothed_windows=9,
        positive_fraction_of_valid=round(9 / 112, 4),
        alert_episodes=[
            AlertEpisode(
                session_id=SESSION,
                first_device_seq=88,
                last_device_seq=96,
                windows=9,
                interval=TimeEstimate(
                    earliest=T0 + timedelta(minutes=7, seconds=20),
                    latest=T0 + timedelta(minutes=8, seconds=10),
                    method="receipt_bounded_provisional_delivery_limit",
                ),
                interrupted_by="withheld_window",
            )
        ],
        withheld_reasons=[
            WithheldReasonCount(reason="ppg_contact", windows=14),
            WithheldReasonCount(reason="eda_flat", windows=7),
        ],
        calibration_outcomes={"accepted": 1},
        gaps=1,
        limitations=[
            "Model D detects a pattern resembling the WESAD laboratory stressor response; it does not diagnose stress, "
            "anxiety or panic.",
            "Shares are of valid windows only; 28 of 140 observed windows were not valid and 45 s were not observed.",
            "The score is an uncalibrated logit compared with a fixed threshold; it is not a probability.",
            "Physical hardware behaviour has not been verified for this record set (simulated).",
        ],
    )
    live = LiveSnapshot(
        device_id=DEVICE,
        session_id=SESSION,
        connection_state=ConnectionState.STREAMING,
        inference=valid,
        inference_received_at=at,
        inference_freshness=Freshness.CURRENT,
        status=status,
        status_freshness=Freshness.CURRENT,
        open_gap=None,
    )
    sync = SyncState(
        device_id=DEVICE,
        transport="streaming",
        gateway_persistence="durable",
        last_admitted_at=at,
        last_change_cursor="c0000000000000001234",
        device_history_recoverable=False,
    )
    health = DeviceHealth(
        device_id=DEVICE,
        connection_state=ConnectionState.STREAMING,
        freshness=Freshness.CURRENT,
        last_seen_at=at,
        status=status,
        status_received_at=at,
        battery_mv_uncalibrated=None,
        compatibility=report,
    )
    seq = iter(range(1, 100))
    return {
        "rest/error-not-found": ErrorResponse(
            error=ErrorBody(
                code=ErrorCode.NOT_FOUND,
                message="Not Found.",
                correlation_id="5f0c2a7e9b1d4c3a8e6f0a1b2c3d4e5f",
                retryable=False,
            )
        ),
        "rest/page-info": PageInfo(next_cursor="c0000000000000001234", has_more=True, limit=200),
        "rest/recording-session": session,
        "rest/session-analytics": analytics,
        "rest/device-health": health,
        "rest/live-snapshot": live,
        "rest/compatibility-compatible": report,
        "rest/compatibility-incompatible": incompatible,
        "records/inference-valid": inference_record,
        "records/inference-withheld": withheld_record,
        "records/device-status": status_record,
        "records/data-gap": gap,
        "realtime/subscribe": RT.Subscribe(request_id="r1", topics=["live", "connection", "gaps"], device_ids=[DEVICE]),
        "realtime/welcome": RT.Welcome(seq=next(seq), sent_at=T0, connection_id="wsc_00000000000000000000ex01"),
        "realtime/snapshot": RT.Snapshot(
            seq=next(seq), sent_at=at, device_id=DEVICE, live=live, sync=sync, change_cursor="c0000000000000001234"
        ),
        "realtime/connection-state-changed": RT.ConnectionStateChanged(
            seq=next(seq),
            sent_at=at,
            device_id=DEVICE,
            from_state=ConnectionState.COMPATIBLE,
            to_state=ConnectionState.STREAMING,
            reason="session started",
        ),
        "realtime/inference-window": RT.InferenceWindowAdmitted(
            seq=next(seq), sent_at=at, device_id=DEVICE, change_cursor="c0000000000000001235", record=inference_record
        ),
        "realtime/data-gap": RT.GapDetected(
            seq=next(seq), sent_at=at, device_id=DEVICE, change_cursor="c0000000000000001236", gap=gap
        ),
        "realtime/freshness-changed": RT.FreshnessChanged(
            seq=next(seq),
            sent_at=at + timedelta(seconds=20),
            device_id=DEVICE,
            stream="inference",
            freshness="stale",
            last_received_at=at,
        ),
        "realtime/heartbeat": RT.Heartbeat(seq=next(seq), sent_at=at + timedelta(seconds=15)),
        "realtime/closing-slow-consumer": RT.Closing(
            seq=next(seq), sent_at=at + timedelta(seconds=30), close_code=4008, reason="slow_consumer"
        ),
    }
