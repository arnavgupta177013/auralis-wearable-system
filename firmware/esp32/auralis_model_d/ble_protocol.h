/*
 * ble_protocol.h - AURALIS BLE wire protocol v1.0: message framing, CRC, fragmentation, bounded reassembly, command
 * and response encoding, and the code tables shared with the reference client. Plain C99 (also compiles as C++),
 * no Arduino or BLE-stack code: the transport (ble_transport_esp32.h) and the session layer (ble_link.h) use it, and
 * the host tests compile it unchanged.
 *
 * Specification: documentation/system-architecture/ble-communication-protocol.md (byte layouts, versioning rules,
 * golden vectors). Authoritative UUID / code registry: documentation/system-architecture/telemetry/
 * ble-gatt-registry-v1.json (the tests check that this header and the Python decoder agree with it).
 *
 * Stress detection only (WESAD laboratory stressor). Not panic or anxiety detection, not a medical device. The model
 * score carried in INFERENCE messages is an uncalibrated logit, never a probability.
 *
 * Wire conventions (all messages):
 *   - little-endian integers; floats are IEEE-754 binary32, little-endian; "null" / unavailable = quiet NaN
 *     0x7FC00000 (never 0); integer nulls use the documented sentinel of each field (-1 or all-ones).
 *   - message  = header (10) | body (body_len) | CRC-16 (2)
 *       header = major u8 | minor u8 | type u8 | flags u8 | body_len u16 | t_ms u32 (device uptime, ms, wraps)
 *       CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no xor-out) over header and body. It detects
 *       accidental corruption (reassembly or stack defects). It is NOT authentication: confidentiality and integrity
 *       against an attacker come only from the encrypted BLE link (ble_link.h security policy).
 *   - fragment = seq u16 | index u8 | count u8 | payload. One message is carried in `count` fragments with
 *       consecutive indexes 0..count-1 and the same seq (per-session message counter, wraps at 65536). Fragment 0
 *       carries the complete message header. Every fragment fits one ATT notification / write (ATT_MTU - 3 bytes).
 *   - Out-of-order fragments are REJECTED (an ATT bearer delivers in order; a gap means loss): the partial message is
 *     discarded and counted. An identical repeat of the previous fragment is ignored; a different one is a conflict.
 */
#ifndef AURALIS_BLE_PROTOCOL_H
#define AURALIS_BLE_PROTOCOL_H

#include <stdint.h>
#include <string.h>
#include <math.h>

/* ---- build configuration (firmware_build.py --ble sets AURALIS_BLE_ENABLED=1) ---- */
#ifndef AURALIS_BLE_ENABLED
#define AURALIS_BLE_ENABLED 0          /* 0: BLE not compiled in (default, all existing builds unchanged)          */
#endif
#ifndef AURALIS_BLE_STATE_COMMANDS
#define AURALIS_BLE_STATE_COMMANDS 0   /* 0: recalibration / dismissal over BLE refused (DISABLED_IN_CONFIGURATION);
                                          1: permitted only on an encrypted, bonded, MITM-authenticated link, which
                                          the current hardware (no display, no keypad) cannot establish            */
#endif

/* ---- versions and sizes ---- */
#define BLP_PROTO_MAJOR   1
#define BLP_PROTO_MINOR   3   /* 1.1: board / hw_revision code 3 (perfboard P1) added; 1.2: code 4 (perfboard P4)
                                  added, code 3 retired (decodable, never sent); 1.3: code 5 (as-built P4 perfboard),
                                  battery state code 5 "not_fitted" and interlock reason bit 6 "battery_not_fitted"
                                  added, code 4 retired (decodable, never sent); layouts unchanged */
#define BLP_FRAG_HDR      4
#define BLP_MSG_HDR       10
#define BLP_MSG_CRC       2
#define BLP_MSG_OVERHEAD  (BLP_MSG_HDR + BLP_MSG_CRC)
#define BLP_MAX_MESSAGE   320            /* largest device -> client message (header + body + CRC)          */
#define BLP_MAX_BODY      (BLP_MAX_MESSAGE - BLP_MSG_OVERHEAD)
#define BLP_CMD_MAX_MESSAGE 32           /* largest client -> device message accepted                       */
#define BLP_ATT_MTU_MIN   23             /* BLE default ATT_MTU; always supported                            */
#define BLP_ATT_MTU_MAX   517            /* largest ATT_MTU the protocol uses (larger values are clamped)    */
#define BLP_ATT_MTU_LOCAL 247            /* MTU the device requests (one LL PDU with data length extension) */
#define BLP_MAX_FRAGMENTS 20             /* BLP_MAX_MESSAGE at the default MTU: ceil(320 / 16)               */
#define BLP_REASM_TIMEOUT_MS 2000u       /* a partial message older than this is discarded                  */

/* payload bytes per fragment for a negotiated ATT_MTU (notification / write value = ATT_MTU - 3) */
static inline uint16_t blp_frag_payload(uint16_t att_mtu) {
    if (att_mtu < BLP_ATT_MTU_MIN) att_mtu = BLP_ATT_MTU_MIN;
    if (att_mtu > BLP_ATT_MTU_MAX) att_mtu = BLP_ATT_MTU_MAX;
    return (uint16_t)(att_mtu - 3u - BLP_FRAG_HDR);
}
static inline uint16_t blp_frag_count(uint16_t msg_len, uint16_t att_mtu) {
    uint16_t p = blp_frag_payload(att_mtu);
    return (uint16_t)((msg_len + p - 1u) / p);
}

/* ---- UUIDs (single source in firmware; registry JSON checked against these strings by the tests) ---- */
#define BLP_UUID_SERVICE "7a3e0001-5c2b-4f8e-9d61-2b4c8e1f9a70"   /* AURALIS primary service            */
#define BLP_UUID_INFO    "7a3e0002-5c2b-4f8e-9d61-2b4c8e1f9a70"   /* read: DEVICE_INFO message          */
#define BLP_UUID_DATA    "7a3e0003-5c2b-4f8e-9d61-2b4c8e1f9a70"   /* notify: device -> client fragments */
#define BLP_UUID_COMMAND "7a3e0004-5c2b-4f8e-9d61-2b4c8e1f9a70"   /* write: client -> device fragments  */
#define BLP_DEVICE_NAME  "Auralis"                                 /* scan response; no serial, no data  */

/* ---- message types (device -> client 0x01-0x3F, client -> device 0x40-0x7F) ---- */
enum {
    BLP_T_DEVICE_INFO   = 0x01,  /* identity, versions, capabilities (also the INFO characteristic value)       */
    BLP_T_INFERENCE     = 0x02,  /* one per 30 s window (5 s stride): telemetry v1 semantics                      */
    BLP_T_DEVICE_STATUS = 0x03,  /* device_status v1 semantics incl. the hardware object; on change and every 10 s */
    BLP_T_EVENT         = 0x04,  /* one state transition / generic event, event_seq numbered                      */
    BLP_T_COMM_DIAG     = 0x05,  /* communication counters                                                        */
    BLP_T_SESSION_START = 0x06,  /* first message of every session: session id, data-gap accounting              */
    BLP_T_CMD_RESPONSE  = 0x07,  /* result of one command                                                         */
    BLP_T_COMMAND       = 0x40   /* client -> device command                                                      */
};
/* message flags */
#define BLP_F_SYNTHETIC  0x01u   /* generated test data (host fixtures, simulated transport); never a measurement */
#define BLP_F_SNAPSHOT   0x02u   /* a re-sent current state (session start / request), not a new event           */
#define BLP_F_DIAG_BUILD 0x04u   /* produced by the diagnostic firmware build                                     */

/* minimum body length of each v1.0 device message (a newer minor version may append fields; receivers ignore
   trailing bytes they do not know and reject bodies shorter than these). */
#define BLP_BODY_DEVICE_INFO_MIN   45
#define BLP_BODY_INFERENCE         118
#define BLP_BODY_DEVICE_STATUS_MIN 234
#define BLP_BODY_EVENT             16
#define BLP_BODY_COMM_DIAG         128
#define BLP_BODY_SESSION_START     28
#define BLP_BODY_CMD_RESPONSE      8
#define BLP_BODY_COMMAND           3

/* ---- commands ---- */
enum {
    BLP_CMD_GET_DEVICE_INFO = 0x01,   /* read-only: DEVICE_INFO snapshot                                       */
    BLP_CMD_GET_STATUS      = 0x02,   /* read-only: DEVICE_STATUS snapshot                                     */
    BLP_CMD_GET_COMM_DIAG   = 0x03,   /* read-only: COMM_DIAG snapshot                                         */
    BLP_CMD_GET_SNAPSHOT    = 0x04,   /* read-only: DEVICE_INFO + DEVICE_STATUS + latest INFERENCE + COMM_DIAG */
    BLP_CMD_RECALIBRATE     = 0x10,   /* state-changing: rel_cmd_request_recalibration() (existing path)       */
    BLP_CMD_DISMISS_ALERT   = 0x11,   /* state-changing: am_dismiss() (existing path)                          */
    /* 0x20-0x2F: PROHIBITED over BLE (always refused, never executed; listed so that clients get a definite answer) */
    BLP_CMD_P_ACTUATOR_ON   = 0x20, BLP_CMD_P_DISABLE_SAFETY = 0x21, BLP_CMD_P_CLEAR_LATCH = 0x22,
    BLP_CMD_P_SET_MODEL     = 0x23, BLP_CMD_P_EXCITATION     = 0x24, BLP_CMD_P_FINGER_EDA  = 0x25,
    BLP_CMD_P_MOTOR_PARAMS  = 0x26, BLP_CMD_P_BYPASS_POWER   = 0x27, BLP_CMD_P_SKIP_CAL    = 0x28,
    BLP_CMD_P_GPIO          = 0x29, BLP_CMD_P_FIRMWARE       = 0x2A, BLP_CMD_P_MEMORY      = 0x2B
};
#define BLP_CMD_PROHIBITED_FIRST 0x20
#define BLP_CMD_PROHIBITED_LAST  0x2F
static inline int blp_cmd_is_prohibited(uint8_t c) { return c >= BLP_CMD_PROHIBITED_FIRST && c <= BLP_CMD_PROHIBITED_LAST; }
static inline int blp_cmd_is_query(uint8_t c) { return c >= BLP_CMD_GET_DEVICE_INFO && c <= BLP_CMD_GET_SNAPSHOT; }
static inline int blp_cmd_is_state_changing(uint8_t c) { return c == BLP_CMD_RECALIBRATE || c == BLP_CMD_DISMISS_ALERT; }

/* response result codes */
enum {
    BLP_RES_OK = 0, BLP_RES_DUPLICATE = 1, BLP_RES_UNSUPPORTED_COMMAND = 2, BLP_RES_PROHIBITED = 3,
    BLP_RES_NOT_AUTHORIZED = 4, BLP_RES_REQUIRES_AUTHENTICATED_PAIRING = 5, BLP_RES_DISABLED_IN_CONFIGURATION = 6,
    BLP_RES_RATE_LIMITED = 7, BLP_RES_BUSY = 8, BLP_RES_MALFORMED = 9, BLP_RES_UNSUPPORTED_VERSION = 10,
    BLP_RES_REFUSED_STATE = 11, BLP_RES_COUNT = 12
};
static const char *const BLP_RESULT_NAMES[BLP_RES_COUNT] = {
    "ok", "duplicate", "unsupported_command", "prohibited", "not_authorized", "requires_authenticated_pairing",
    "disabled_in_configuration", "rate_limited", "busy", "malformed", "unsupported_version", "refused_state"
};

/* capability bits of DEVICE_INFO */
enum {
    BLP_CAP_INFERENCE = 1u << 0, BLP_CAP_DEVICE_STATUS = 1u << 1, BLP_CAP_HARDWARE_STATUS = 1u << 2,
    BLP_CAP_EVENTS = 1u << 3, BLP_CAP_COMM_DIAG = 1u << 4, BLP_CAP_CMD_QUERY = 1u << 5,
    BLP_CAP_CMD_RECALIBRATE = 1u << 6, BLP_CAP_CMD_DISMISS = 1u << 7, BLP_CAP_SKIN_TEMP_UNCALIBRATED = 1u << 8,
    BLP_CAP_MOTION_DIAG = 1u << 9, BLP_CAP_BATTERY_VOLTAGE = 1u << 10, BLP_CAP_EVENT_BUTTON = 1u << 11,
    BLP_CAP_FINGER_EDA = 1u << 12, BLP_CAP_RAW_PPG_STREAM = 1u << 13, BLP_CAP_SECURE_CONNECTIONS = 1u << 14,
    BLP_CAP_BONDING_WINDOW = 1u << 15, BLP_CAP_SYNTHETIC_SOURCE = 1u << 16
};
#define BLP_CAP_COUNT 17
static const char *const BLP_CAP_NAMES[BLP_CAP_COUNT] = {
    "inference", "device_status", "hardware_status", "events", "comm_diag", "cmd_query", "cmd_recalibrate",
    "cmd_dismiss_alert", "skin_temperature_uncalibrated", "motion_diagnostic", "battery_voltage", "event_button",
    "finger_eda", "raw_ppg_stream", "le_secure_connections", "bonding_window", "synthetic_source"
};

/* security level of DEVICE_INFO / COMM_DIAG (what the firmware is configured to require) */
enum { BLP_SEC_LESC_JUST_WORKS_BONDED = 1, BLP_SEC_LESC_MITM_BONDED = 2 };

/* event kinds */
enum {
    BLP_EV_RELIABILITY_STATE = 1,  /* a = from, b = to (REL_STATE_NAMES codes)                                   */
    BLP_EV_ALERT_STATE = 2,        /* a = from, b = to (AM_STATE_NAMES codes)                                    */
    BLP_EV_FAULTS = 3,             /* detail = (previous faults_raw << 16) | new faults_raw                      */
    BLP_EV_CALIBRATION = 4,        /* a = outcome code (accepted / rejected / interrupted), detail = flags raw   */
    BLP_EV_CAL_INVALIDATED = 5,    /* a = invalidation code                                                      */
    BLP_EV_POWER_INTERLOCK = 6,    /* a = 1 active / 0 released, detail = interlock reasons raw                  */
    BLP_EV_BUTTON = 7,             /* a = 1 press / 2 release, detail = button event sequence (no command)       */
    BLP_EV_ACTUATOR_FAULT = 8,     /* a = actuator fault code (AO_FAULT_IDS)                                     */
    BLP_EV_COUNT = 9
};
static const char *const BLP_EVENT_NAMES[BLP_EV_COUNT] = {
    "invalid", "reliability_state", "alert_state", "faults", "calibration", "calibration_invalidated",
    "power_interlock", "button", "actuator_fault"
};

/* ---- wire code tables (index = code). Each equals the enum of the device-status / telemetry v1 schema or the
   firmware name table it encodes; the tests compare them. ---- */
static const char *const BLP_PHASE_NAMES[4] = { "wait_signal", "warmup", "calibrating", "running" };
static const char *const BLP_CAL_STATE_NAMES[4] = { "none", "in_progress", "valid", "rejected" };
static const char *const BLP_INF_STATE_NAMES[3] = { "not_ready", "withheld", "valid" };
static const char *const BLP_ALERT_NAMES[3] = { "none", "active", "suspended_signal_loss" };
static const char *const BLP_SENSOR_STATUS_NAMES[5] = { "ok", "fault", "recovering", "not_present", "needs_attention" };
static const char *const BLP_RESET_REASON_NAMES[17] = {
    "power_on", "external_pin", "software", "panic", "interrupt_wdt", "task_wdt", "other_wdt", "deep_sleep",
    "brownout", "sdio", "usb", "jtag", "efuse", "power_glitch", "cpu_lockup", "unknown", "not_applicable" };
/* Code 2 is the retired provisional profile (protocol 1.0 records), code 3 the retired perfboard P1 (protocol 1.1
   records) and code 4 the retired as-designed perfboard P4 (protocol 1.2 records); this firmware never sends any of
   them. Codes are never reused. */
#define BLP_BOARD_CODES 6
static const char *const BLP_BOARD_NAMES[BLP_BOARD_CODES] = { "esp32_devkit", "xiao_esp32c3", "xiao_esp32c3_revc",
                                                              "xiao_esp32c3_p1", "xiao_esp32c3_p4",
                                                              "xiao_esp32c3_p4_as_built" };
static const char *const BLP_HW_REVISION_NAMES[BLP_BOARD_CODES] = { "breadboard_v0.3", "generic", "rev_c", "perfboard_p1",
                                                                    "perfboard_p4", "perfboard_p4_as_built" };
static const char *const BLP_TOPOLOGY_NAMES[2] = { "fixed_divider", "switched" };
static const char *const BLP_EXCITATION_NAMES[4] = { "not_present", "idle", "wrist", "finger" };
static const char *const BLP_EXC_FAULT_NAMES[4] = { "none", "gpio_error", "readback_mismatch", "not_permitted" };
static const char *const BLP_FINGER_NAMES[3] = { "not_present", "not_permitted", "disabled_acquisition_budget" };
static const char *const BLP_USB_NAMES[4] = { "not_sensed", "unknown", "absent", "present" };
/* battery state: not_sensed = no power sensing configured; not_fitted (1.3) = the board has no battery divider
   (capability absent); unknown = no valid fresh reading (temporary); low / recovering / ok = measured */
#define BLP_BATTERY_CODES 6
static const char *const BLP_BATTERY_NAMES[BLP_BATTERY_CODES] = { "not_sensed", "unknown", "ok", "low", "recovering",
                                                                  "not_fitted" };
static const char *const BLP_BACKEND_NAMES[3] = { "none", "gpio", "pwm" };
static const char *const BLP_ACT_FAULT_NAMES[5] = { "none", "timer_create", "timer_start", "timer_stop", "output_init" };
static const char *const BLP_LED_NAMES[8] = { "not_configured", "off", "power_inhibit", "fault", "startup",
                                               "calibration", "ready", "degraded" };
static const char *const BLP_BUILD_NAMES[2] = { "normal", "diagnostic" };
static const char *const BLP_TEMP_STATUS_NAMES[2] = { "unavailable", "uncalibrated_beta" };
#define BLP_CODE_UNKNOWN 0xFFu

/* code of `name` in `table` (n entries); BLP_CODE_UNKNOWN when absent (the decoder reports it as an error) */
static inline uint8_t blp_code(const char *const *table, int n, const char *name) {
    if (!name) return BLP_CODE_UNKNOWN;
    for (int i = 0; i < n; i++) if (strcmp(table[i], name) == 0) return (uint8_t)i;
    return BLP_CODE_UNKNOWN;
}

/* ---- CRC-16/CCITT-FALSE ---- */
static inline uint16_t blp_crc16(const uint8_t *d, uint32_t n) {
    uint16_t c = 0xFFFFu;
    for (uint32_t i = 0; i < n; i++) {
        c = (uint16_t)(c ^ (uint16_t)((uint16_t)d[i] << 8));
        for (int b = 0; b < 8; b++) c = (uint16_t)((c & 0x8000u) ? (uint16_t)((c << 1) ^ 0x1021u) : (uint16_t)(c << 1));
    }
    return c;
}

/* ---- bounded little-endian writer / reader (overflow / underflow is sticky; nothing is written past cap) ---- */
typedef struct { uint8_t *p; uint16_t cap, n; uint8_t overflow; } blp_wr;
typedef struct { const uint8_t *p; uint16_t n, i; uint8_t err; } blp_rd;

static inline void blp_wr_init(blp_wr *w, uint8_t *buf, uint16_t cap) { w->p = buf; w->cap = cap; w->n = 0; w->overflow = 0; }
static inline void blp_put(blp_wr *w, const void *src, uint16_t len) {
    if (w->overflow || (uint32_t)w->n + len > w->cap) { w->overflow = 1; return; }
    if (len) memcpy(w->p + w->n, src, len);
    w->n = (uint16_t)(w->n + len);
}
static inline void blp_u8(blp_wr *w, uint32_t v) { uint8_t b = (uint8_t)(v & 0xFFu); blp_put(w, &b, 1); }
static inline void blp_u16(blp_wr *w, uint32_t v) { uint8_t b[2]; b[0] = (uint8_t)(v & 0xFFu); b[1] = (uint8_t)((v >> 8) & 0xFFu); blp_put(w, b, 2); }
static inline void blp_u32(blp_wr *w, uint32_t v) {
    uint8_t b[4];
    for (int k = 0; k < 4; k++) b[k] = (uint8_t)((v >> (8 * k)) & 0xFFu);
    blp_put(w, b, 4);
}
static inline void blp_i16(blp_wr *w, int32_t v) { blp_u16(w, (uint32_t)(uint16_t)(int16_t)v); }
static inline void blp_i32(blp_wr *w, int32_t v) { blp_u32(w, (uint32_t)v); }
#define BLP_NAN_BITS 0x7FC00000u
/* float32; any non-finite value (missing measurement) becomes the canonical null NaN */
static inline void blp_f32(blp_wr *w, float f) {
    uint32_t u;
    if (!isfinite(f)) u = BLP_NAN_BITS; else memcpy(&u, &f, 4);
    blp_u32(w, u);
}
/* length-prefixed ASCII string, at most maxlen bytes (longer strings are an encoding error, never truncated) */
static inline void blp_str(blp_wr *w, const char *s, uint8_t maxlen) {
    size_t n = s ? strlen(s) : 0;
    if (n > maxlen) { w->overflow = 1; return; }
    blp_u8(w, (uint32_t)n); blp_put(w, s, (uint16_t)n);
}

static inline void blp_rd_init(blp_rd *r, const uint8_t *p, uint16_t n) { r->p = p; r->n = n; r->i = 0; r->err = 0; }
static inline uint32_t blp_get(blp_rd *r, int bytes) {
    if (r->err || r->i + bytes > r->n) { r->err = 1; return 0; }
    uint32_t v = 0;
    for (int k = 0; k < bytes; k++) v |= (uint32_t)r->p[r->i + k] << (8 * k);
    r->i = (uint16_t)(r->i + bytes);
    return v;
}
static inline uint8_t blp_g8(blp_rd *r) { return (uint8_t)blp_get(r, 1); }
static inline uint16_t blp_g16(blp_rd *r) { return (uint16_t)blp_get(r, 2); }
static inline uint32_t blp_g32(blp_rd *r) { return blp_get(r, 4); }
static inline float blp_gf32(blp_rd *r) { uint32_t u = blp_get(r, 4); float f; memcpy(&f, &u, 4); return f; }

/* ---- message assembly ---- */
typedef struct {
    uint8_t major, minor, type, flags;
    uint16_t body_len;
    uint32_t t_ms;
    const uint8_t *body;          /* points into the message buffer */
} blp_msg;

/* Writes header + body + CRC into out (cap bytes). Returns the message length, 0 if it does not fit or the body is
   larger than BLP_MAX_BODY. */
static inline uint16_t blp_msg_build(uint8_t *out, uint16_t cap, uint8_t type, uint8_t flags, uint32_t t_ms,
                                     const uint8_t *body, uint16_t body_len) {
    if (body_len > BLP_MAX_BODY || (uint32_t)body_len + BLP_MSG_OVERHEAD > cap) return 0;
    blp_wr w; blp_wr_init(&w, out, cap);
    blp_u8(&w, BLP_PROTO_MAJOR); blp_u8(&w, BLP_PROTO_MINOR); blp_u8(&w, type); blp_u8(&w, flags);
    blp_u16(&w, body_len); blp_u32(&w, t_ms);
    blp_put(&w, body, body_len);
    blp_u16(&w, blp_crc16(out, (uint32_t)w.n));
    return w.overflow ? 0 : w.n;
}

/* parse results (also the reassembler's error kinds) */
typedef enum {
    BLP_OK = 0, BLP_E_SHORT, BLP_E_CRC, BLP_E_VERSION, BLP_E_LENGTH, BLP_E_BODY_SHORT, BLP_E_UNKNOWN_TYPE,
    BLP_E_COUNT_FIELD, BLP_E_ORDER, BLP_E_CONFLICT, BLP_E_TIMEOUT, BLP_E_OVERSIZE, BLP_E_SEQ_ABANDONED, BLP_E_KINDS
} blp_status;
static const char *const BLP_STATUS_NAMES[BLP_E_KINDS] = {
    "ok", "short", "crc", "unsupported_version", "length", "body_short", "unknown_type", "fragment_count",
    "out_of_order", "conflicting_duplicate", "timeout", "oversize", "abandoned_by_new_sequence"
};

/* Checks a complete message (length, CRC, major version). Unknown types and minors are left to the caller. */
static inline blp_status blp_msg_parse(const uint8_t *m, uint16_t len, blp_msg *out) {
    if (len < BLP_MSG_OVERHEAD) return BLP_E_SHORT;
    blp_rd r; blp_rd_init(&r, m, len);
    out->major = blp_g8(&r); out->minor = blp_g8(&r); out->type = blp_g8(&r); out->flags = blp_g8(&r);
    out->body_len = blp_g16(&r); out->t_ms = blp_g32(&r);
    if ((uint32_t)out->body_len + BLP_MSG_OVERHEAD != len) return BLP_E_LENGTH;
    uint16_t crc = (uint16_t)(m[len - 2] | (m[len - 1] << 8));
    if (blp_crc16(m, (uint32_t)len - 2u) != crc) return BLP_E_CRC;
    if (out->major != BLP_PROTO_MAJOR) return BLP_E_VERSION;
    out->body = m + BLP_MSG_HDR;
    return BLP_OK;
}

/* ---- fragmentation (sender) ---- */
/* Writes fragment `index` of message m (len bytes) for att_mtu into out; returns its length (0 if index is out of
   range). out must hold blp_frag_payload(att_mtu) + BLP_FRAG_HDR bytes. */
static inline uint16_t blp_frag_build(uint8_t *out, const uint8_t *m, uint16_t len, uint16_t seq, uint16_t index,
                                      uint16_t att_mtu) {
    uint16_t p = blp_frag_payload(att_mtu), count = blp_frag_count(len, att_mtu);
    if (len == 0 || count > BLP_MAX_FRAGMENTS || index >= count) return 0;
    uint16_t off = (uint16_t)(index * p), n = (uint16_t)((len - off) < p ? (len - off) : p);
    out[0] = (uint8_t)(seq & 0xFFu); out[1] = (uint8_t)(seq >> 8); out[2] = (uint8_t)index; out[3] = (uint8_t)count;
    memcpy(out + BLP_FRAG_HDR, m + off, n);
    return (uint16_t)(n + BLP_FRAG_HDR);
}

/* ---- bounded reassembly (receiver; used by the firmware for commands and by the host tests) ---- */
typedef struct {
    uint8_t *buf; uint16_t cap;           /* message buffer supplied by the owner (fixed size, never reallocated) */
    uint8_t active; uint8_t count, next;
    uint16_t seq, len, total;
    uint16_t prev_off, prev_len;          /* previous fragment's place in buf (duplicate / conflict check)       */
    uint32_t last_ms;
    uint32_t timeout_ms;
    /* counters */
    uint32_t fragments, messages, duplicates, errors[BLP_E_KINDS];
} blp_reasm;

static inline void blp_reasm_init(blp_reasm *r, uint8_t *buf, uint16_t cap, uint32_t timeout_ms) {
    memset(r, 0, sizeof *r); r->buf = buf; r->cap = cap; r->timeout_ms = timeout_ms;
}
/* drop a partial message (disconnect, session change); counters are kept */
static inline void blp_reasm_reset(blp_reasm *r) { r->active = 0; r->len = r->total = 0; r->count = r->next = 0; }
static inline blp_status blp__reasm_fail(blp_reasm *r, blp_status e) { r->errors[e]++; blp_reasm_reset(r); return e; }

/* Call periodically: discards a partial message whose last fragment is older than the timeout. */
static inline int blp_reasm_tick(blp_reasm *r, uint32_t now_ms) {
    if (r->active && (uint32_t)(now_ms - r->last_ms) >= r->timeout_ms) { blp__reasm_fail(r, BLP_E_TIMEOUT); return 1; }
    return 0;
}

/* Feeds one fragment. Returns BLP_OK with *done = 1 and *msg_len when a message is complete (bytes in r->buf,
   CRC not yet checked: blp_msg_parse does that); BLP_OK with *done = 0 when more fragments are needed or an
   identical duplicate was ignored; an error kind otherwise (the partial message is discarded). */
static inline blp_status blp_reasm_push(blp_reasm *r, const uint8_t *f, uint16_t flen, uint32_t now_ms, int *done,
                                        uint16_t *msg_len) {
    *done = 0; *msg_len = 0;
    blp_reasm_tick(r, now_ms);
    r->fragments++;
    if (flen <= BLP_FRAG_HDR) return blp__reasm_fail(r, BLP_E_SHORT);
    uint16_t seq = (uint16_t)(f[0] | (f[1] << 8));
    uint8_t idx = f[2], cnt = f[3];
    const uint8_t *pl = f + BLP_FRAG_HDR;
    uint16_t pn = (uint16_t)(flen - BLP_FRAG_HDR);
    if (cnt == 0 || cnt > BLP_MAX_FRAGMENTS || idx >= cnt) return blp__reasm_fail(r, BLP_E_COUNT_FIELD);
    if (r->active && seq == r->seq && idx + 1u == r->next) {            /* repeat of the previous fragment */
        if (pn == r->prev_len && memcmp(r->buf + r->prev_off, pl, pn) == 0) { r->duplicates++; r->last_ms = now_ms; return BLP_OK; }
        return blp__reasm_fail(r, BLP_E_CONFLICT);
    }
    if (r->active && seq != r->seq) { r->errors[BLP_E_SEQ_ABANDONED]++; blp_reasm_reset(r); }
    if (!r->active) {
        if (idx != 0) return blp__reasm_fail(r, BLP_E_ORDER);            /* missing start: nothing to attach to */
        if (pn < BLP_MSG_HDR) return blp__reasm_fail(r, BLP_E_SHORT);    /* fragment 0 carries the whole header */
        uint32_t total = (uint32_t)(pl[4] | (pl[5] << 8)) + BLP_MSG_OVERHEAD;
        if (total > r->cap) return blp__reasm_fail(r, BLP_E_OVERSIZE);   /* never allocate from a received length */
        r->active = 1; r->seq = seq; r->count = cnt; r->next = 0; r->len = 0; r->total = (uint16_t)total;
    } else if (idx != r->next || cnt != r->count) {
        return blp__reasm_fail(r, idx != r->next ? BLP_E_ORDER : BLP_E_COUNT_FIELD);
    }
    if ((uint32_t)r->len + pn > r->total) return blp__reasm_fail(r, BLP_E_LENGTH);
    memcpy(r->buf + r->len, pl, pn);
    r->prev_off = r->len; r->prev_len = pn;
    r->len = (uint16_t)(r->len + pn); r->next++; r->last_ms = now_ms;
    int last = r->next == r->count;
    if (last != (r->len == r->total)) return blp__reasm_fail(r, BLP_E_LENGTH);   /* early end or short last */
    if (!last) return BLP_OK;
    *done = 1; *msg_len = r->len; r->messages++; r->active = 0;
    return BLP_OK;
}

/* ---- commands and responses ---- */
typedef struct { uint8_t cmd; uint16_t request_id; uint8_t minor; } blp_command;

/* Decodes a complete client message. Returns BLP_RES_OK and fills c, or the response code to send:
   MALFORMED (length / CRC / type / body length), UNSUPPORTED_VERSION. request_id is filled whenever it could be
   read (0xFFFF otherwise), so the response can still be matched. */
static inline uint8_t blp_command_decode(const uint8_t *m, uint16_t len, blp_command *c) {
    blp_msg h;
    c->cmd = 0; c->request_id = 0xFFFFu; c->minor = 0;
    blp_status s = blp_msg_parse(m, len, &h);
    if (s == BLP_E_VERSION) {
        if (h.body_len >= 3) { c->cmd = m[BLP_MSG_HDR]; c->request_id = (uint16_t)(m[BLP_MSG_HDR + 1] | (m[BLP_MSG_HDR + 2] << 8)); }
        return BLP_RES_UNSUPPORTED_VERSION;
    }
    if (s != BLP_OK) return BLP_RES_MALFORMED;
    if (h.body_len >= 3) { c->cmd = h.body[0]; c->request_id = (uint16_t)(h.body[1] | (h.body[2] << 8)); }
    if (h.type != BLP_T_COMMAND || h.body_len != BLP_BODY_COMMAND) return BLP_RES_MALFORMED;   /* exact length */
    c->minor = h.minor;
    return BLP_RES_OK;
}

/* command message (client side; used by the host tests and mirrored by the Python client) */
static inline uint16_t blp_command_build(uint8_t *out, uint16_t cap, uint8_t cmd, uint16_t request_id, uint32_t t_ms) {
    uint8_t b[3];
    b[0] = cmd; b[1] = (uint8_t)(request_id & 0xFFu); b[2] = (uint8_t)(request_id >> 8);
    return blp_msg_build(out, cap, BLP_T_COMMAND, 0, t_ms, b, 3);
}

/* response body (8 bytes): request_id u16 | cmd u8 | result u8 | detail u8 | reliability state u8 |
   alert manager state u8 | reserved u8 */
static inline uint16_t blp_response_body(uint8_t *out, uint16_t request_id, uint8_t cmd, uint8_t result, uint8_t detail,
                                         uint8_t rel_state, uint8_t am_state) {
    blp_wr w; blp_wr_init(&w, out, BLP_BODY_CMD_RESPONSE);
    blp_u16(&w, request_id); blp_u8(&w, cmd); blp_u8(&w, result); blp_u8(&w, detail);
    blp_u8(&w, rel_state); blp_u8(&w, am_state); blp_u8(&w, 0);
    return w.n;
}

#endif /* AURALIS_BLE_PROTOCOL_H */
