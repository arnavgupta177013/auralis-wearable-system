"""Test-only BLE message writers (the inverse of the reference client's readers).

The gateway never encodes device records; these writers exist so the tests can build any DEVICE_INFO, SESSION_START,
COMM_DIAG, EVENT or CMD_RESPONSE body, including ones a conforming firmware never sends. Each writer is checked
byte-for-byte against the golden protocol vectors (tests/test_wire_writers.py), so a writer that drifts from the
firmware layout fails there before it can make another test pass.

INFERENCE and DEVICE_STATUS bodies are not re-encoded: tests start from a golden body and patch named fields at
their documented offsets.

Every value here is synthetic. Nothing is derived from a participant recording.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from auralis_ble import protocol as P

REPO = Path(__file__).resolve().parents[3]
VECTORS_V1_3 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1.json"
VECTORS_V1_2 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_2_historical.json"
VECTORS_V1_1 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_1_historical.json"
VECTORS_V1_0 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_0_historical.json"

#: Frozen Model D identity as current firmware declares it.
MODEL_D_DIGEST = 0xF52D357A
OP1_THRESHOLD = 0.06438760147309143


def load_vectors(path: Path = VECTORS_V1_3) -> dict[str, dict[str, Any]]:
    return {v["name"]: v for v in json.loads(path.read_text(encoding="utf-8"))["vectors"]}


def golden_body(name: str, path: Path = VECTORS_V1_3) -> bytes:
    return P.parse_message(bytes.fromhex(load_vectors(path)[name]["hex"])).body


def _pstr(s: str) -> bytes:
    raw = s.encode("ascii")
    return bytes([len(raw)]) + raw


def caps(*names: str) -> int:
    return sum(1 << P.CAP_NAMES.index(n) for n in names)


#: Capabilities the current firmware declares on the as-built P4 board with every optional peripheral present
#: (no battery_voltage: the as-built board has no battery divider).
FIRMWARE_CAPS = (
    "inference",
    "device_status",
    "hardware_status",
    "events",
    "comm_diag",
    "cmd_query",
    "skin_temperature_uncalibrated",
    "le_secure_connections",
    "bonding_window",
    "motion_diagnostic",
    "event_button",
)


@dataclass(frozen=True)
class Info:
    """DEVICE_INFO fields. The defaults describe current firmware on the as-built P4 perfboard (normal build)."""

    major: int = 1
    minor: int = 3
    diagnostic: int = 0
    security: int = 1
    capabilities: int = field(default_factory=lambda: caps(*FIRMWARE_CAPS))
    max_message: int = 320
    max_fragments: int = 20
    reserved_a: int = 0
    source_digest: int = 0x2DC81DF1
    model_digest: int = MODEL_D_DIGEST
    boot_id: int = 0xB0071D01
    reset_reason: int = 0
    board: int = 5
    hw_revision: int = 5
    window_s: int = 30
    step_s: int = 5
    status_period_s: int = 10
    diag_period_s: int = 30
    reserved_b: int = 0
    calibration_duration_s: int = 300
    reserved_c: int = 0
    reserved_d: int = 0
    fw_name: str = "auralis_model_d"
    fw_version: str = "0.7.0"
    model_config: str = "D"
    feature_spec: str = "stepc-1"
    pin_profile: str = "perfboard_p4_as_built_wiring_confirmed"
    trailing: bytes = b""

    def body(self) -> bytes:
        head = struct.pack(
            "<BBBBIHBBIIIBBBBBBBBHHI",
            self.major,
            self.minor,
            self.diagnostic,
            self.security,
            self.capabilities,
            self.max_message,
            self.max_fragments,
            self.reserved_a,
            self.source_digest,
            self.model_digest,
            self.boot_id,
            self.reset_reason,
            self.board,
            self.hw_revision,
            self.window_s,
            self.step_s,
            self.status_period_s,
            self.diag_period_s,
            self.reserved_b,
            self.calibration_duration_s,
            self.reserved_c,
            self.reserved_d,
        )
        strings = b"".join(
            _pstr(s) for s in (self.fw_name, self.fw_version, self.model_config, self.feature_spec, self.pin_profile)
        )
        return head + strings + self.trailing

    def message(self, *, t_ms: int = 1500, flags: int | None = None, header_minor: int | None = None) -> bytes:
        f = (P.F_DIAG_BUILD if self.diagnostic else 0) if flags is None else flags
        minor = self.minor if header_minor is None else header_minor
        return P.build_message(P.T_DEVICE_INFO, self.body(), t_ms, f, minor)

    def with_(self, **changes: Any) -> Info:
        return replace(self, **changes)


#: The golden DEVICE_INFO vectors' fields (synthetic fixtures: placeholder model digest, no LE Secure Connections).
GOLDEN_INFO_V1_3 = Info(
    capabilities=caps("inference", "device_status", "events", "cmd_query"),
    model_digest=0x12345678,
    boot_id=0xCAFEF00D,
    board=1,
    hw_revision=1,
    pin_profile="compile_test",
)
GOLDEN_INFO_V1_2 = GOLDEN_INFO_V1_3.with_(minor=2, fw_version="0.6.0")
GOLDEN_INFO_V1_1 = GOLDEN_INFO_V1_3.with_(minor=1, fw_version="0.5.0")
GOLDEN_INFO_V1_0 = GOLDEN_INFO_V1_3.with_(minor=0, fw_version="0.4.0")


def session_start_body(
    *,
    session_id: int = 1,
    first_session: bool = True,
    next_event_seq: int = 0,
    next_inference_seq: int = 0,
    disconnected_ms: int | None = None,
    events_missed: int = 0,
    inference_missed: int = 0,
    reserved_a: int = 0,
    reserved_b: int = 0,
) -> bytes:
    return struct.pack(
        "<HBBIIIIII",
        session_id,
        int(first_session),
        reserved_a,
        reserved_b,
        next_event_seq,
        next_inference_seq,
        0xFFFFFFFF if disconnected_ms is None else disconnected_ms,
        events_missed,
        inference_missed,
    )


def comm_diag_body(
    *,
    state: int = 5,
    mtu: int = 23,
    subscribed: bool = True,
    encrypted: bool = True,
    bonded: bool = True,
    mitm: bool = False,
    pairing_window_open: bool = False,
    counters: dict[str, int] | None = None,
) -> bytes:
    head = struct.pack(
        "<BHBBBBB",
        state,
        mtu,
        int(subscribed),
        int(encrypted),
        int(bonded),
        int(mitm),
        int(pairing_window_open),
    )
    c = counters or {}
    return head + b"".join(struct.pack("<I", c.get(k, 0)) for k in P.COMM_COUNTERS)


def event_body(*, seq: int, kind: int, a: int = 0, b: int = 0, detail: int = 0, t_ms: int = 0) -> bytes:
    return struct.pack("<IBBBBII", seq, kind, a, b, 0, detail, t_ms)


def response_body(
    *, request_id: int, cmd: int, result: int, detail: int = 0, reliability: int = 0, alert: int = 0, pad: int = 0
) -> bytes:
    return struct.pack("<HBBBBBB", request_id, cmd, result, detail, reliability, alert, pad)


# ------------------------------------------------------------------------------------------- patched golden bodies
#: Byte offsets in the INFERENCE body (decode_inference).
INF_TM_SEQ, INF_WINDOW_INDEX, INF_WINDOW_END, INF_STATE_CODE, INF_THRESHOLD = 0, 4, 8, 14, 28


def inference_body(*, seq: int, window_end_ms: int | None = None, threshold: float = OP1_THRESHOLD) -> bytes:
    """The golden valid window with a new sequence number and the frozen operating point (the golden vector uses
    threshold 0.25, which the gateway's domain contract rejects for Model D)."""
    b = bytearray(golden_body("inference_valid"))
    struct.pack_into("<I", b, INF_TM_SEQ, seq)
    struct.pack_into("<I", b, INF_WINDOW_INDEX, seq)
    if window_end_ms is not None:
        struct.pack_into("<I", b, INF_WINDOW_END, window_end_ms)
    struct.pack_into("<f", b, INF_THRESHOLD, threshold)
    return bytes(b)


def withheld_body(*, seq: int, window_end_ms: int | None = None, not_ready: bool = False) -> bytes:
    """The golden withheld window with a new sequence number; ``not_ready`` changes only its state code."""
    b = bytearray(golden_body("inference_withheld"))
    struct.pack_into("<I", b, INF_TM_SEQ, seq)
    if window_end_ms is not None:
        struct.pack_into("<I", b, INF_WINDOW_END, window_end_ms)
    if not_ready:
        b[INF_STATE_CODE] = P.INF_STATE.index("not_ready")
    struct.pack_into("<f", b, INF_THRESHOLD, OP1_THRESHOLD)
    return bytes(b)


#: Offset of the hardware board code in the DEVICE_STATUS body: reliability 16 + calibration 32 + sensors 40 +
#: alert 44 + watchdog 28 + reset 8 + window index 4 + temperature 8 + supply 4 bytes (decode_status).
#: tests/test_wire_writers.py checks it against the decoder.
STATUS_HW_OFFSET = 184


def status_body(
    name: str = "status_battery_not_fitted", *, board: int | None = None, hw_revision: int | None = None
) -> bytes:
    """A golden DEVICE_STATUS body (default: the as-built board, interlock held), optionally naming another board or
    revision."""
    b = bytearray(golden_body(name))
    if board is not None:
        b[STATUS_HW_OFFSET] = board
    if hw_revision is not None:
        b[STATUS_HW_OFFSET + 1] = hw_revision
    return bytes(b)


# --------------------------------------------------------------------------------------------------- framing
def message(type_: int, body: bytes, *, t_ms: int = 0, flags: int = 0, minor: int = 3, major: int = 1) -> bytes:
    return P.build_message(type_, body, t_ms, flags, minor, major)


def fragments(msg: bytes, seq: int, att_mtu: int = 23) -> list[bytes]:
    return list(P.build_fragments(msg, seq, att_mtu))
