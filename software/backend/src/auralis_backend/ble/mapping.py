"""Decoded BLE records -> canonical domain models.

Inference and device-status records go through the reference client's canonical mapping (``to_telemetry`` /
``to_device_status``: the serial telemetry v1 and device_status v1 objects), so the domain model sees exactly the
fields, values and null rules of the serial contract. Validation failures raise ``pydantic.ValidationError``; the
gate counts them as contract violations and admits nothing.

Time bounds (backend-data-contracts.md, "Time"): the message header ``t_ms`` is the device time at which the
message was built. Its age at receipt is unknown but bounded for latest-value records: the device drops an unsent
inference older than 10 s and a status older than 5 s, and the client abandons a partial message after 2 s.
``MAX_LATEST_VALUE_DELIVERY_MS`` adds margin for host delivery. It is an **assumption, not a measurement**: no
physical BLE latency has been measured yet (protocol document section 10), and the method name of every estimate
that relies on it says so. Event FIFOs have no age limit, so an event's lower bound is left open.

The device-reported age is measured by the device clock, whose rate is not exactly true time. Both bounds are
widened by ``CLOCK_RATE_TOLERANCE`` of the age and rounded outward to whole milliseconds, so an interval is never
narrower or more precise than its inputs allow. Ages are computed modulo 2**32, which is correct for ages below
the 49.7-day wraparound of the device counter.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta
from typing import Any, Final

from auralis_ble import protocol as P

from ..domain.common import TimeEstimate
from ..domain.device_status import DeviceStatus, DiagnosticMeasurements
from ..domain.events import DeviceEvent
from ..domain.identity import DeviceInfo
from ..domain.records import CommandResponse
from ..domain.sessions import BleSessionStart, LinkDiagnostics
from ..domain.telemetry import InferenceWindow
from .compatibility import DeviceIdentity

#: Provisional upper bound of the delay between building a latest-value message and its receipt (ms):
#: 10 s inference stale limit + 2 s reassembly timeout + 3 s host margin.
MAX_LATEST_VALUE_DELIVERY_MS: Final = 15_000
#: Provisional bound on the device clock rate error (1,000 ppm): far wider than a crystal oscillator's tolerance,
#: to be checked by the physical timing benchmark.
CLOCK_RATE_TOLERANCE: Final = 1e-3
U32_MOD: Final = 1 << 32
#: ``TimeEstimate.method`` values.
METHOD_UPPER_BOUND_ONLY: Final = "receipt_upper_bound_only"
METHOD_PROVISIONAL_DELIVERY_LIMIT: Final = "receipt_bounded_provisional_delivery_limit"


def device_age_ms(built_ms: int, event_ms: int) -> int:
    """Milliseconds from ``event_ms`` to ``built_ms`` on the device clock (u32 wraparound-safe)."""
    return (built_ms - event_ms) % U32_MOD


def receipt_bounded(received_at: datetime, built_ms: int, event_ms: int, *, bounded_delivery: bool) -> TimeEstimate:
    """UTC interval containing device time ``event_ms``, from the receipt instant of a message built at ``built_ms``.

    ``latest``: the event is at least the device-reported age before receipt (less the clock-rate tolerance).
    ``earliest``: only for latest-value records, whose delivery delay the device bounds; it adds the provisional
    delivery limit and is null otherwise."""
    age = device_age_ms(built_ms, event_ms)
    latest = received_at - timedelta(milliseconds=math.floor(age * (1 - CLOCK_RATE_TOLERANCE)))
    earliest = (
        received_at - timedelta(milliseconds=math.ceil(age * (1 + CLOCK_RATE_TOLERANCE)) + MAX_LATEST_VALUE_DELIVERY_MS)
        if bounded_delivery
        else None
    )
    return TimeEstimate(
        earliest=earliest,
        latest=latest,
        method=METHOD_PROVISIONAL_DELIVERY_LIMIT if bounded_delivery else METHOD_UPPER_BOUND_ONLY,
    )


def body_digest(body: bytes) -> str:
    """16 hex digits of the SHA-256 of a message body: part of the identity of records without a device sequence.

    The header is left out on purpose: its SNAPSHOT flag and the transport framing differ between deliveries of the
    same record, so a digest over them would keep a re-delivery apart from the original."""
    return hashlib.sha256(body).hexdigest()[:16]


def inference_window_from_serial(tm: dict[str, Any]) -> InferenceWindow:
    """A serial telemetry v1 ``tm`` object -> InferenceWindow (``seq``/``t_ms`` are the device counter and the
    window end on the device clock; ``schema``, ``v`` and ``provenance`` belong to the record envelope)."""
    return InferenceWindow(
        device_seq=tm["seq"],
        window_index=tm["window_index"],
        window_end_device_ms=tm["t_ms"],
        phase=tm["phase"],
        calibration=tm["calibration"],
        inference=tm["inference"],
        score=tm["score"],
        features=tm["features"],
        decision=tm["decision"],
        alert=tm["alert"],
        signal=tm["signal"],
        health=tm["health"],
    )


def device_status_from_serial(ds: dict[str, Any], diagnostic: dict[str, Any] | None = None) -> DeviceStatus:
    """A serial device_status v1 ``ds`` object (plus the BLE-only diagnostic measurements) -> DeviceStatus."""
    return DeviceStatus(
        build=ds["build"],
        window_index=ds["window_index"],
        reliability=ds["reliability"],
        calibration=ds["calibration"],
        sensors=ds["sensors"],
        motion_quality=ds["motion_quality"],
        alert=ds["alert"],
        watchdog=ds["watchdog"],
        reset=ds["reset"],
        hardware=ds.get("hardware"),
        diagnostic_measurements=None if diagnostic is None else DiagnosticMeasurements.model_validate(diagnostic),
    )


def to_inference_window(msg: P.Message, d: dict[str, Any]) -> InferenceWindow:
    return inference_window_from_serial(P.to_telemetry(msg, d))


def to_device_status(msg: P.Message, d: dict[str, Any]) -> DeviceStatus:
    diag = {k: v for k, v in d["diagnostic_measurements"].items() if k != "note"}
    return device_status_from_serial(P.to_device_status(msg, d, 0), diag)


def to_device_event(d: dict[str, Any]) -> DeviceEvent:
    kind = d["kind"]
    payload: dict[str, Any] = {"kind": kind}
    if kind in ("reliability_state", "alert_state"):
        payload |= {"from_state": d["from"], "to_state": d["to"]}
    elif kind == "faults":
        payload |= {"raised": d["raised"], "cleared": d["cleared"], "faults": d["faults"]}
    elif kind == "calibration":
        payload |= {"outcome": d["outcome"], "flags": d["flags"]}
    elif kind == "calibration_invalidated":
        payload |= {"reason": d["reason"]}
    elif kind == "power_interlock":
        payload |= {"active": d["active"], "reasons": d["interlock"]}
    elif kind == "button":
        payload |= {"press": d["press"], "button_seq": d["detail"]}
    elif kind == "actuator_fault":
        payload |= {"fault": d["fault"]}
    # any other kind (unknown_N, invalid) is not an EventPayload member: validation refuses it
    return DeviceEvent.model_validate(
        {"event_seq": d["event_seq"], "event_device_ms": d["event_t_ms"], "payload": payload}
    )


def to_session_start(d: dict[str, Any]) -> BleSessionStart:
    return BleSessionStart.model_validate(d)


def to_link_diagnostics(d: dict[str, Any]) -> LinkDiagnostics:
    return LinkDiagnostics.model_validate(d)


def to_command_response(d: dict[str, Any]) -> CommandResponse:
    return CommandResponse.model_validate(d)


def to_device_info(ident: DeviceIdentity) -> DeviceInfo:
    return DeviceInfo.model_validate({k: getattr(ident, k) for k in ident.__dataclass_fields__})


def identity_from_device_info(info: DeviceInfo) -> DeviceIdentity:
    """The inverse of ``to_device_info`` (restoring a persisted identity; the domain model has validated it)."""
    d = info.model_dump(by_alias=True)
    return DeviceIdentity(**{**d, "capabilities": tuple(d["capabilities"])})
