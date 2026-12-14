"""AURALIS BLE protocol v1.3: framing, CRC, fragmentation, bounded reassembly and body decoding.

Standard library only. The byte layouts and code tables mirror firmware/esp32/auralis_model_d/ble_protocol.h,
ble_records.h and ble_link.h; the repository tests compare every table and layout with the C sources and decode
the golden vectors (firmware/esp32/verification/ble_protocol_vectors_v1.json) produced by the C encoder.

Decoded records describe what the firmware reported. Nothing here is a measurement made by the host, and the
score is an uncalibrated logistic-regression logit for lab-stressor (WESAD TSST) stress detection: it is not a
probability, not a clinical measure and not panic or anxiety detection.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

# ---------------------------------------------------------------- constants (ble_protocol.h)
PROTO_MAJOR, PROTO_MINOR = 1, 3   # 1.1: code 3 (perfboard P1); 1.2: code 4 (perfboard P4), code 3 retired;
#                                   1.3: code 5 (P4 as built), code 4 retired, battery state not_fitted, interlock bit
#                                   battery_not_fitted; layouts as 1.0
FRAG_HDR, MSG_HDR, MSG_CRC = 4, 10, 2
MSG_OVERHEAD = MSG_HDR + MSG_CRC
MAX_MESSAGE = 320
MAX_BODY = MAX_MESSAGE - MSG_OVERHEAD
CMD_MAX_MESSAGE = 32
ATT_MTU_MIN, ATT_MTU_MAX = 23, 517
MAX_FRAGMENTS = 20
REASM_TIMEOUT_MS = 2000
NAN_BITS = 0x7FC00000

UUID_SERVICE = "7a3e0001-5c2b-4f8e-9d61-2b4c8e1f9a70"
UUID_INFO = "7a3e0002-5c2b-4f8e-9d61-2b4c8e1f9a70"
UUID_DATA = "7a3e0003-5c2b-4f8e-9d61-2b4c8e1f9a70"
UUID_COMMAND = "7a3e0004-5c2b-4f8e-9d61-2b4c8e1f9a70"
DEVICE_NAME = "Auralis"

T_DEVICE_INFO, T_INFERENCE, T_DEVICE_STATUS, T_EVENT, T_COMM_DIAG, T_SESSION_START, T_CMD_RESPONSE = range(1, 8)
T_COMMAND = 0x40
TYPE_NAMES = {1: "device_info", 2: "inference", 3: "device_status", 4: "event", 5: "comm_diag", 6: "session_start",
              7: "cmd_response", 0x40: "command"}
F_SYNTHETIC, F_SNAPSHOT, F_DIAG_BUILD = 0x01, 0x02, 0x04
MIN_BODY = {T_DEVICE_INFO: 45, T_INFERENCE: 118, T_DEVICE_STATUS: 234, T_EVENT: 16, T_COMM_DIAG: 128,
            T_SESSION_START: 28, T_CMD_RESPONSE: 8, T_COMMAND: 3}

COMMANDS = {0x01: "get_device_info", 0x02: "get_status", 0x03: "get_comm_diag", 0x04: "get_snapshot",
            0x10: "recalibrate", 0x11: "dismiss_alert",
            0x20: "prohibited_actuator_on", 0x21: "prohibited_disable_safety", 0x22: "prohibited_clear_latch",
            0x23: "prohibited_set_model", 0x24: "prohibited_excitation", 0x25: "prohibited_finger_eda",
            0x26: "prohibited_motor_params", 0x27: "prohibited_bypass_power", 0x28: "prohibited_skip_calibration",
            0x29: "prohibited_gpio", 0x2A: "prohibited_firmware", 0x2B: "prohibited_memory"}
COMMAND_CODES = {v: k for k, v in COMMANDS.items()}
QUERY_COMMANDS = (0x01, 0x02, 0x03, 0x04)
STATE_COMMANDS = (0x10, 0x11)
RESULT_NAMES = ["ok", "duplicate", "unsupported_command", "prohibited", "not_authorized",
                "requires_authenticated_pairing", "disabled_in_configuration", "rate_limited", "busy", "malformed",
                "unsupported_version", "refused_state"]
CAP_NAMES = ["inference", "device_status", "hardware_status", "events", "comm_diag", "cmd_query", "cmd_recalibrate",
             "cmd_dismiss_alert", "skin_temperature_uncalibrated", "motion_diagnostic", "battery_voltage",
             "event_button", "finger_eda", "raw_ppg_stream", "le_secure_connections", "bonding_window",
             "synthetic_source"]
SECURITY_NAMES = {1: "lesc_just_works_bonded", 2: "lesc_mitm_bonded"}
EVENT_NAMES = ["invalid", "reliability_state", "alert_state", "faults", "calibration", "calibration_invalidated",
               "power_interlock", "button", "actuator_fault"]
STATUS_NAMES = ["ok", "short", "crc", "unsupported_version", "length", "body_short", "unknown_type", "fragment_count",
                "out_of_order", "conflicting_duplicate", "timeout", "oversize", "abandoned_by_new_sequence"]
LINK_STATE_NAMES = ["off", "init_failed", "advertising", "connected", "secured", "active", "advertising_backoff"]
COMM_COUNTERS = ["connections", "disconnections", "reconnects", "messages_sent", "fragments_sent", "tx_failures",
                 "tx_retries", "messages_aborted", "congestion_events", "credit_timeouts", "dropped_superseded",
                 "dropped_stale", "dropped_queue_full", "dropped_no_session", "queue_high_water", "rx_fragments",
                 "rx_messages", "protocol_errors", "reasm_timeouts", "security_failures", "unauthorized_requests",
                 "commands_accepted", "commands_rejected", "rate_limited", "duplicates", "second_client_rejections",
                 "adv_starts", "adv_failures", "init_failures", "inbox_overflows"]

# wire code tables (index = code); equal to the schema enums / firmware name tables (checked by the tests)
PHASE = ["wait_signal", "warmup", "calibrating", "running"]
CAL_STATE = ["none", "in_progress", "valid", "rejected"]
INF_STATE = ["not_ready", "withheld", "valid"]
ALERT = ["none", "active", "suspended_signal_loss"]
SENSOR_STATUS = ["ok", "fault", "recovering", "not_present", "needs_attention"]
RESET_REASON = ["power_on", "external_pin", "software", "panic", "interrupt_wdt", "task_wdt", "other_wdt",
                "deep_sleep", "brownout", "sdio", "usb", "jtag", "efuse", "power_glitch", "cpu_lockup", "unknown",
                "not_applicable"]
# code 2 = retired provisional profile (decoded for 1.0 records, never sent by 1.1+ firmware); code 3 = retired perfboard
# P1 (decoded for 1.1 records, never sent by 1.2+ firmware); code 4 = retired as-designed P4 pin map (decoded for 1.2
# records, never sent by 1.3 firmware); code 5 = perfboard P4 as built. Codes are never reused. Decoding a retired code
# is not admission: deciding what a decoded identity is allowed to do belongs to the consumer (e.g. the backend gateway).
BOARD = ["esp32_devkit", "xiao_esp32c3", "xiao_esp32c3_revc", "xiao_esp32c3_p1", "xiao_esp32c3_p4",
         "xiao_esp32c3_p4_as_built"]
HW_REVISION = ["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4", "perfboard_p4_as_built"]
TOPOLOGY = ["fixed_divider", "switched"]
EXCITATION = ["not_present", "idle", "wrist", "finger"]
EXC_FAULT = ["none", "gpio_error", "readback_mismatch", "not_permitted"]
FINGER = ["not_present", "not_permitted", "disabled_acquisition_budget"]
USB = ["not_sensed", "unknown", "absent", "present"]
# not_fitted (1.3) = the board has no battery-voltage divider: capability absent, battery_mv always null
BATTERY = ["not_sensed", "unknown", "ok", "low", "recovering", "not_fitted"]
BACKEND = ["none", "gpio", "pwm"]
ACT_FAULT = ["none", "timer_create", "timer_start", "timer_stop", "output_init"]
LED = ["not_configured", "off", "power_inhibit", "fault", "startup", "calibration", "ready", "degraded"]
TEMP_STATUS = ["unavailable", "uncalibrated_beta"]
# firmware name tables used for bit sets / state codes
REL_STATE = ["startup", "calibration_required", "calibrating", "calibration_rejected", "warmup", "monitoring_ready",
             "degraded_signal", "sensor_fault", "recovery", "latched_fault"]
REL_FAULT = ["ppg_sensor", "eda_sensor", "ppg_needs_attention", "eda_needs_attention", "repeated_reset_latched",
             "signal_loss", "progress_stall", "power_interlock", "eda_excitation_fault"]
CAL_OUTCOME = ["none", "accepted", "rejected", "interrupted"]
INVALIDATION = ["none", "manual_request", "prolonged_eda_loss", "pipeline_restart", "latch_cleared"]
RESET_CLASS = ["power_on", "abnormal", "other"]
AM_STATE = ["idle", "active", "inhibited", "dismissed", "cooldown"]
AM_INHIBIT = ["no_actuator", "diagnostic_build", "not_ready", "invalid_window", "signal_loss", "not_calibrated",
              "latched_fault", "no_active_alert", "pulse_gap", "power_interlock"]
REASONS = ["not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated",
           "ppg_discontinuity", "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing",
           "eda_insufficient_data", "eda_invalid_sample", "eda_flat", "eda_low", "nonfinite_feature",
           "ppg_rate_implausible", "ppg_clock_unlocked", "ppg_no_pulse_evidence"]
CAL_FLAGS = ["sigma_invalid", "eda_flat", "eda_low", "ppg_poor", "motion", "sigma_out_of_range", "", "", "", "", "",
             "", "", "", "", "", "warn_sigma_outside_wesad", "warn_motion_unchecked"]
INTERLOCK = ["not_sensed", "usb_present", "usb_unknown", "usb_settling", "battery_unknown", "battery_low",
             "battery_not_fitted"]


class ProtocolError(ValueError):
    """A message or fragment that must be rejected. `kind` is one of STATUS_NAMES."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


# ---------------------------------------------------------------- primitives
def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final XOR)."""
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def frag_payload(att_mtu: int) -> int:
    return min(max(att_mtu, ATT_MTU_MIN), ATT_MTU_MAX) - 3 - FRAG_HDR


def frag_count(msg_len: int, att_mtu: int) -> int:
    p = frag_payload(att_mtu)
    return (msg_len + p - 1) // p


class Reader:
    """Little-endian reader; reading past the end raises ProtocolError('body_short')."""

    def __init__(self, data: bytes):
        self.d, self.i = data, 0

    def _take(self, n: int) -> bytes:
        if self.i + n > len(self.d):
            raise ProtocolError("body_short", f"need {self.i + n} bytes, have {len(self.d)}")
        b = self.d[self.i:self.i + n]
        self.i += n
        return b

    def u8(self) -> int: return self._take(1)[0]
    def u16(self) -> int: return struct.unpack("<H", self._take(2))[0]
    def u32(self) -> int: return struct.unpack("<I", self._take(4))[0]
    def i16(self) -> int: return struct.unpack("<h", self._take(2))[0]
    def i32(self) -> int: return struct.unpack("<i", self._take(4))[0]

    def f32(self):
        """float32; NaN (the protocol's null) becomes None."""
        v = struct.unpack("<f", self._take(4))[0]
        return None if math.isnan(v) else v

    def pstr(self, maxlen: int) -> str:
        n = self.u8()
        if n > maxlen:
            raise ProtocolError("length", f"string of {n} bytes exceeds {maxlen}")
        raw = self._take(n)
        try:
            return raw.decode("ascii")
        except UnicodeDecodeError as e:
            raise ProtocolError("length", "non-ASCII string") from e


def f32_value(x: float) -> float:
    """The float32 value nearest to x (what the firmware would hold)."""
    return struct.unpack("<f", struct.pack("<f", x))[0]


# ---------------------------------------------------------------- messages
@dataclass
class Message:
    major: int
    minor: int
    type: int
    flags: int
    t_ms: int
    body: bytes

    @property
    def type_name(self) -> str:
        return TYPE_NAMES.get(self.type, f"unknown_0x{self.type:02x}")

    @property
    def synthetic(self) -> bool:
        return bool(self.flags & F_SYNTHETIC)

    @property
    def snapshot(self) -> bool:
        return bool(self.flags & F_SNAPSHOT)


def build_message(type_: int, body: bytes, t_ms: int = 0, flags: int = 0, minor: int = PROTO_MINOR,
                  major: int = PROTO_MAJOR) -> bytes:
    if len(body) > MAX_BODY:
        raise ProtocolError("oversize", f"body {len(body)} > {MAX_BODY}")
    hdr = struct.pack("<BBBBHI", major, minor, type_, flags, len(body), t_ms & 0xFFFFFFFF)
    m = hdr + bytes(body)
    return m + struct.pack("<H", crc16(m))


def parse_message(m: bytes) -> Message:
    """Length, CRC and major version checks (the order of blp_msg_parse)."""
    if len(m) < MSG_OVERHEAD:
        raise ProtocolError("short", f"{len(m)} bytes")
    major, minor, type_, flags, body_len, t_ms = struct.unpack("<BBBBHI", m[:MSG_HDR])
    if body_len + MSG_OVERHEAD != len(m):
        raise ProtocolError("length", f"declared body {body_len}, message {len(m)}")
    if crc16(m[:-2]) != struct.unpack("<H", m[-2:])[0]:
        raise ProtocolError("crc")
    if major != PROTO_MAJOR:
        raise ProtocolError("unsupported_version", f"major {major}")
    return Message(major, minor, type_, flags, t_ms, bytes(m[MSG_HDR:-2]))


def build_fragments(m: bytes, seq: int, att_mtu: int = ATT_MTU_MIN) -> list:
    p, n = frag_payload(att_mtu), frag_count(len(m), att_mtu)
    if not m or n > MAX_FRAGMENTS:
        raise ProtocolError("fragment_count", f"{n} fragments")
    return [struct.pack("<HBB", seq & 0xFFFF, i, n) + m[i * p:(i + 1) * p] for i in range(n)]


def build_command(cmd: int, request_id: int, t_ms: int = 0) -> bytes:
    return build_message(T_COMMAND, struct.pack("<BH", cmd, request_id & 0xFFFF), t_ms)


class Reassembler:
    """Bounded, in-order reassembly of one message at a time (the same rules as blp_reasm in the firmware).
    push() returns the complete message bytes or None; rejected fragments raise ProtocolError and drop the partial
    message. Every kind of rejection is counted in `errors`."""

    def __init__(self, cap: int = MAX_MESSAGE, timeout_ms: int = REASM_TIMEOUT_MS):
        self.cap, self.timeout_ms = cap, timeout_ms
        self.errors = {k: 0 for k in STATUS_NAMES}
        self.duplicates = self.messages = self.fragments = 0
        self.reset()

    def reset(self):
        self.active, self.buf, self.prev = False, bytearray(), b""
        self.seq = self.count = self.next = self.total = 0
        self.last_ms = 0

    def _fail(self, kind: str, detail: str = ""):
        self.errors[kind] += 1
        self.reset()
        raise ProtocolError(kind, detail)

    def tick(self, now_ms: int) -> bool:
        if self.active and (now_ms - self.last_ms) % (1 << 32) >= self.timeout_ms:
            self.errors["timeout"] += 1
            self.reset()
            return True
        return False

    def push(self, frag: bytes, now_ms: int = 0):
        """Same checks, in the same order, as blp_reasm_push (ble_protocol.h)."""
        self.tick(now_ms)
        self.fragments += 1
        if len(frag) <= FRAG_HDR:
            self._fail("short", f"fragment of {len(frag)} bytes")
        seq, idx, cnt = struct.unpack("<HBB", frag[:FRAG_HDR])
        payload = bytes(frag[FRAG_HDR:])
        if cnt == 0 or cnt > MAX_FRAGMENTS or idx >= cnt:
            self._fail("fragment_count", f"index {idx} count {cnt}")
        if self.active and seq == self.seq and idx + 1 == self.next:          # repeat of the previous fragment
            if payload == self.prev:
                self.duplicates += 1
                self.last_ms = now_ms
                return None
            self._fail("conflicting_duplicate", f"fragment {idx}")
        if self.active and seq != self.seq:
            self.errors["abandoned_by_new_sequence"] += 1
            self.reset()
        if not self.active:
            if idx != 0:
                self._fail("out_of_order", f"first fragment has index {idx}")
            if len(payload) < MSG_HDR:
                self._fail("short", "fragment 0 must carry the whole message header")
            total = struct.unpack("<H", payload[4:6])[0] + MSG_OVERHEAD
            if total > self.cap:
                self._fail("oversize", f"declared message {total} > {self.cap}")
            self.active, self.seq, self.count, self.next, self.total = True, seq, cnt, 0, total
            self.buf = bytearray()
        elif idx != self.next or cnt != self.count:
            self._fail("out_of_order" if idx != self.next else "fragment_count", f"index {idx} count {cnt}")
        if len(self.buf) + len(payload) > self.total:
            self._fail("length", "fragment longer than the declared message")
        self.buf += payload
        self.prev, self.next, self.last_ms = payload, self.next + 1, now_ms
        last = self.next == self.count
        if last != (len(self.buf) == self.total):
            self._fail("length", "early end or short last fragment")
        if not last:
            return None
        m = bytes(self.buf)
        self.messages += 1
        self.reset()
        return m


# ---------------------------------------------------------------- body decoders
def _bits(raw: int, names: list) -> list:
    return [names[b] if b < len(names) and names[b] else f"bit{b}" for b in range(32) if (raw >> b) & 1]


def _code(table: list, v: int, what: str) -> str:
    if v >= len(table):
        raise ProtocolError("length", f"{what} code {v} unknown")
    return table[v]


def _tri(v: int):
    return None if v == 0xFF else bool(v)


def decode_inference(body: bytes) -> dict:
    r = Reader(body)
    d = {"tm_seq": r.u32(), "window_index": r.u32(), "window_end_ms": r.u32(),
         "phase": _code(PHASE, r.u8(), "phase"), "cal_state": _code(CAL_STATE, r.u8(), "cal_state"),
         "inference": _code(INF_STATE, r.u8(), "inference"), "alert_state": _code(ALERT, r.u8(), "alert")}
    d["cal_flags_raw"], d["reasons_raw"] = r.u32(), r.u32()
    d["cal_flags"], d["reasons"] = _bits(d["cal_flags_raw"], CAL_FLAGS), _bits(d["reasons_raw"], REASONS)
    d["logit"], d["threshold"] = r.f32(), r.f32()
    d["hr_mean_bpm"], d["eda_slope_rel"], d["scr_count_rel"], d["ppg_quality"] = r.f32(), r.f32(), r.f32(), r.f32()
    beats = r.i16()
    d["ppg_beats"] = None if beats < 0 else beats
    d["window_alert"], d["smoothed_alert"] = _tri(r.u8()), _tri(r.u8())
    d["actuator_requested"] = bool(r.u8())
    r.u8()
    d["ppg_rate_hz"], d["eda_mean_us"], d["eda_range_us"], d["motion_sd_g"] = r.f32(), r.f32(), r.f32(), r.f32()
    d["health"] = {k: r.u32() for k in ("windows_total", "windows_valid", "windows_withheld", "windows_not_ready",
                                        "alerts_raised", "ppg_invalid_samples", "eda_invalid_samples",
                                        "bvp_filter_resets", "eda_filter_resets", "cal_attempts", "cal_rejections",
                                        "cal_interruptions")}
    if d["inference"] != "valid" and (d["logit"] is not None or d["window_alert"] is not None):
        raise ProtocolError("length", "score or decision present on a window that is not valid")
    return d


def _sensor(r: Reader, status: str) -> dict:
    return {"status": status, "attempts": r.u32(), "recoveries": r.u32(), "faults": r.u32(), "comm_errors": r.u32()}


def decode_status(body: bytes) -> dict:
    r = Reader(body)
    d = {}
    st, elig, f = r.u8(), r.u8(), r.u16()
    d["reliability"] = {"state": _code(REL_STATE, st, "reliability state"), "state_ms": r.u32(),
                        "inference_eligible": bool(elig), "faults": _bits(f, REL_FAULT), "faults_raw": f,
                        "transitions": r.u32(), "illegal_transitions": r.u32()}
    valid, outcome, inv = r.u8(), r.u8(), r.u8()
    r.u8()
    prog, warm = r.i16(), r.i16()
    d["calibration"] = {"valid": bool(valid), "progress_permille": None if prog < 0 else prog,
                        "warmup_permille": warm, "last_outcome": _code(CAL_OUTCOME, outcome, "cal outcome"),
                        "last_rejection_flags_raw": r.u32(),
                        "last_invalidation": _code(INVALIDATION, inv, "invalidation"),
                        "accepted": r.u32(), "rejected": r.u32(), "interrupted": r.u32(), "invalidations": r.u32(),
                        "recal_requests": r.u32()}
    ppg_s, eda_s, imu_np = r.u8(), r.u8(), r.u8()
    r.u8()
    ppg = _sensor(r, _code(SENSOR_STATUS, ppg_s, "sensor status"))
    eda = _sensor(r, _code(SENSOR_STATUS, eda_s, "sensor status"))
    imu = {"status": "not_present" if imu_np else "present_unvalidated", "read_errors": r.u32()}
    d["sensors"] = {"ppg": ppg, "eda": eda, "imu": imu}
    d["motion_quality"] = "unavailable" if imu_np else "unvalidated"
    ast, permitted, policy, commanded = r.u8(), r.u8(), r.u8(), r.u8()
    inhibit, fresh = r.u16(), r.u8()
    r.u8()
    cool = r.u32()
    d["alert"] = {"state": _code(AM_STATE, ast, "alert state"), "inhibit": _bits(inhibit, AM_INHIBIT),
                  "inhibit_raw": inhibit, "actuator_permitted": bool(permitted), "policy_output": bool(policy),
                  "actuator_commanded": bool(commanded),
                  "cooldown_remaining_ms": None if cool == 0xFFFFFFFF else cool, "fresh_valid_windows": fresh}
    for k in ("started", "ended", "dismissals", "rate_limited", "budget_exhausted", "fault_inhibitions",
              "activations", "max_on_trips"):
        d["alert"][k] = r.u32()
    sub = r.u8()
    r.u8()
    tmo = r.i16()
    d["watchdog"] = {"subscribed": bool(sub), "timeout_s": None if tmo < 0 else tmo, "stale_limit_ms": r.u32(),
                     "feeds": r.u32(), "withheld": r.u32(), "stall_events": r.u32(), "max_gap_ppg_ms": r.u32(),
                     "max_gap_eda_ms": r.u32()}
    reason, cls, latched = r.u8(), r.u8(), r.u8()
    r.u8()
    d["reset"] = {"reason": _code(RESET_REASON, reason, "reset reason"), "class": _code(RESET_CLASS, cls, "reset class"),
                  "consecutive_abnormal": r.u32(), "latched": bool(latched)}
    wi = r.i32()
    d["window_index"] = None if wi < 0 else wi
    temp = r.f32()
    tstat = r.u8()
    r.u8()
    r.u16()
    d["diagnostic_measurements"] = {
        "skin_temp_c": temp, "skin_temp_status": _code(TEMP_STATUS, tstat, "temperature status"),
        "supply_v": r.f32(),
        "note": "diagnostic only: uncalibrated NTC beta, not a model input, not a clinical temperature"}
    hw = {"board": _code(BOARD, r.u8(), "board"), "hw_revision": _code(HW_REVISION, r.u8(), "hw revision")}
    pins_confirmed, perm = r.u8(), r.u8()
    topo, exc, excf, wlv, fing, sensed, usb, batt, il_active = (r.u8() for _ in range(9))
    r.u8()
    il_raw = r.u16()
    mv = r.u16()
    r.u16()
    epoch, selects, discarded = r.u32(), r.u32(), r.u32()
    backend, configured, afault, led = r.u8(), r.u8(), r.u8(), r.u8()
    cap_trips, stale = r.u32(), r.u32()
    bev, stuck = r.i32(), r.u8()
    hw["pin_profile"] = r.pstr(40)
    hw["pins_confirmed"] = bool(pins_confirmed)
    hw["physical_verification"] = "not_verified_by_firmware"
    hw["permissions"] = {k: bool(perm & (1 << i)) for i, k in enumerate(
        ("eda_excitation", "finger_eda", "power_sense", "status_led", "motor", "bench_only"))}
    hw["eda"] = {"topology": _code(TOPOLOGY, topo, "topology"), "excitation": _code(EXCITATION, exc, "excitation"),
                 "excitation_fault": _code(EXC_FAULT, excf, "excitation fault"), "selects": selects,
                 "discarded_conversions": discarded, "wrist_last_valid": bool(wlv),
                 "finger": _code(FINGER, fing, "finger")}
    hw["power"] = {"sensed": bool(sensed), "usb": _code(USB, usb, "usb"), "battery_mv": None if mv == 0xFFFF else mv,
                   "battery_state": _code(BATTERY, batt, "battery state"), "interlock_active": bool(il_active),
                   "interlock": _bits(il_raw, INTERLOCK), "interlock_raw": il_raw, "interlock_epoch": epoch}
    hw["actuator"] = {"backend": _code(BACKEND, backend, "backend"), "configured": bool(configured),
                      "fault": _code(ACT_FAULT, afault, "actuator fault"), "cap_trips": cap_trips,
                      "stale_callbacks": stale, "output_basis": "commanded_not_measured"}
    hw["status_led"] = _code(LED, led, "led pattern")
    hw["event_button"] = {"events": None if bev < 0 else bev, "stuck": bool(stuck)}
    d["hardware"] = hw
    return d


def decode_info(body: bytes) -> dict:
    r = Reader(body)
    major, minor, diag, sec = r.u8(), r.u8(), r.u8(), r.u8()
    caps = r.u32()
    d = {"protocol": f"{major}.{minor}", "build": "diagnostic" if diag else "normal",
         "security_level": SECURITY_NAMES.get(sec, f"unknown_{sec}"), "capabilities_raw": caps,
         "capabilities": _bits(caps, CAP_NAMES), "max_message": r.u16(), "max_fragments": r.u8()}
    r.u8()
    d["source_digest32"] = f"{r.u32():08x}"
    d["model_digest"] = f"{r.u32():08x}"
    d["boot_id"] = f"{r.u32():08x}"
    d["reset_reason"] = _code(RESET_REASON, r.u8(), "reset reason")
    d["board"] = _code(BOARD, r.u8(), "board")
    d["hw_revision"] = _code(HW_REVISION, r.u8(), "hw revision")
    d["window_s"], d["step_s"], d["status_period_s"], d["diag_period_s"] = r.u8(), r.u8(), r.u8(), r.u8()
    r.u8()
    d["calibration_duration_s"] = r.u16()
    r.u16()
    r.u32()
    d["fw_name"], d["fw_version"], d["model_config"] = r.pstr(24), r.pstr(16), r.pstr(4)
    d["feature_spec"], d["pin_profile"] = r.pstr(16), r.pstr(40)
    return d


def decode_event(body: bytes) -> dict:
    r = Reader(body)
    seq, kind, a, b = r.u32(), r.u8(), r.u8(), r.u8()
    r.u8()
    detail, t = r.u32(), r.u32()
    k = EVENT_NAMES[kind] if kind < len(EVENT_NAMES) else f"unknown_{kind}"
    d = {"event_seq": seq, "kind": k, "event_t_ms": t, "a": a, "b": b, "detail": detail}
    if k == "reliability_state":
        d["from"], d["to"] = _code(REL_STATE, a, "state"), _code(REL_STATE, b, "state")
    elif k == "alert_state":
        d["from"], d["to"] = _code(AM_STATE, a, "state"), _code(AM_STATE, b, "state")
    elif k == "faults":
        old, new = detail >> 16, detail & 0xFFFF
        d["raised"], d["cleared"] = _bits(new & ~old, REL_FAULT), _bits(old & ~new, REL_FAULT)
        d["faults"] = _bits(new, REL_FAULT)
    elif k == "calibration":
        d["outcome"], d["flags"] = _code(CAL_OUTCOME, a, "outcome"), _bits(detail, CAL_FLAGS)
    elif k == "calibration_invalidated":
        d["reason"] = _code(INVALIDATION, a, "invalidation")
    elif k == "power_interlock":
        d["active"], d["interlock"] = bool(a), _bits(detail, INTERLOCK)
    elif k == "button":
        d["press"], d["button_seq"] = a == 1, detail
        d["note"] = "generic event marker; no command semantics"
    elif k == "actuator_fault":
        d["fault"] = _code(ACT_FAULT, a, "actuator fault")
    return d


def decode_comm_diag(body: bytes) -> dict:
    r = Reader(body)
    st, mtu, sub, enc, bonded, mitm, pair = r.u8(), r.u16(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8()
    d = {"state": _code(LINK_STATE_NAMES, st, "link state"), "mtu": mtu, "subscribed": bool(sub),
         "encrypted": bool(enc), "bonded": bool(bonded), "mitm": bool(mitm), "pairing_window_open": bool(pair)}
    d["counters"] = {k: r.u32() for k in COMM_COUNTERS}
    return d


def decode_session_start(body: bytes) -> dict:
    r = Reader(body)
    sid, first = r.u16(), r.u8()
    r.u8()
    r.u32()
    d = {"session_id": sid, "first_session": bool(first), "next_event_seq": r.u32(), "next_inference_seq": r.u32()}
    disc = r.u32()
    d["disconnected_ms"] = None if disc == 0xFFFFFFFF else disc
    d["events_missed"], d["inference_missed"] = r.u32(), r.u32()
    return d


def decode_response(body: bytes) -> dict:
    r = Reader(body)
    req, cmd, res, detail, rel, am = r.u16(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8()
    return {"request_id": req, "cmd": COMMANDS.get(cmd, f"unknown_0x{cmd:02x}"),
            "result": RESULT_NAMES[res] if res < len(RESULT_NAMES) else f"unknown_{res}", "detail": detail,
            "reliability_state": REL_STATE[rel] if rel < len(REL_STATE) else f"unknown_{rel}",
            "alert_state": AM_STATE[am] if am < len(AM_STATE) else f"unknown_{am}"}


def decode_command(body: bytes) -> dict:
    if len(body) != MIN_BODY[T_COMMAND]:
        raise ProtocolError("length", f"command body {len(body)} bytes")
    cmd, req = struct.unpack("<BH", body)
    return {"cmd": COMMANDS.get(cmd, f"unknown_0x{cmd:02x}"), "request_id": req}


DECODERS = {T_DEVICE_INFO: decode_info, T_INFERENCE: decode_inference, T_DEVICE_STATUS: decode_status,
            T_EVENT: decode_event, T_COMM_DIAG: decode_comm_diag, T_SESSION_START: decode_session_start,
            T_CMD_RESPONSE: decode_response, T_COMMAND: decode_command}


def decode(m: Message) -> dict:
    """Body of a parsed message as a dict. Unknown types raise ProtocolError('unknown_type') (callers skip them);
    bodies shorter than the v1.0 minimum raise 'body_short'; trailing bytes of a newer minor version are ignored."""
    if m.type not in DECODERS:
        raise ProtocolError("unknown_type", f"type 0x{m.type:02x}")
    if len(m.body) < MIN_BODY[m.type]:
        raise ProtocolError("body_short", f"{m.type_name} body {len(m.body)} < {MIN_BODY[m.type]}")
    return DECODERS[m.type](m.body)


# ---------------------------------------------------------------- canonical JSON (serial record equivalents)
def to_telemetry(m: Message, d: dict) -> dict:
    """INFERENCE -> the `tm` object of the serial telemetry v1 record (same keys, values and null rules)."""
    return {"schema": "auralis.telemetry", "v": 1, "seq": d["tm_seq"], "t_ms": d["window_end_ms"],
            "window_index": d["window_index"], "provenance": "synthetic" if m.synthetic else "live",
            "phase": d["phase"],
            "calibration": {"state": d["cal_state"], "flags": _bits(d["cal_flags_raw"], CAL_FLAGS),
                            "flags_raw": d["cal_flags_raw"]},
            "inference": {"state": d["inference"], "reasons": _bits(d["reasons_raw"], REASONS),
                          "reasons_raw": d["reasons_raw"]},
            "score": {"logit": d["logit"], "threshold": d["threshold"], "kind": "uncalibrated_logit"},
            "features": {"hr_mean_bpm": d["hr_mean_bpm"], "eda_slope_rel": d["eda_slope_rel"],
                         "scr_count_rel": d["scr_count_rel"]},
            "decision": {"window_alert": d["window_alert"], "smoothed_alert": d["smoothed_alert"]},
            "alert": {"state": d["alert_state"], "actuator_requested": d["actuator_requested"]},
            "signal": {"ppg_quality": d["ppg_quality"], "ppg_beats": d["ppg_beats"], "ppg_rate_hz": d["ppg_rate_hz"],
                       "eda_mean_us": d["eda_mean_us"], "eda_range_us": d["eda_range_us"],
                       "motion_sd_g": d["motion_sd_g"]},
            "health": dict(d["health"])}


def to_device_status(m: Message, d: dict, seq: int = 0) -> dict:
    """DEVICE_STATUS -> the `ds` object of the serial device_status v1 record. `seq` is the client's own record
    counter (the BLE message sequence is a transport counter). The BLE-only diagnostic measurements are not part
    of `ds`; they are returned by decode_status() under 'diagnostic_measurements'."""
    return {"schema": "auralis.device_status", "v": 1, "seq": seq, "t_ms": m.t_ms, "window_index": d["window_index"],
            "provenance": "synthetic" if m.synthetic else "live",
            "build": "diagnostic" if m.flags & F_DIAG_BUILD else "normal",
            "reliability": d["reliability"], "calibration": d["calibration"], "sensors": d["sensors"],
            "motion_quality": d["motion_quality"], "alert": d["alert"], "watchdog": d["watchdog"],
            "reset": d["reset"], "hardware": d["hardware"]}
