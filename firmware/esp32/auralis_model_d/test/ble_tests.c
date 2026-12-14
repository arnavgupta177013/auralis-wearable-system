/*
 * ble_tests.c - deterministic host tests of the BLE communication code (ble_protocol.h, ble_records.h, ble_link.h):
 * framing, CRC, fragmentation and bounded reassembly at default and negotiated MTUs, randomized malformed input,
 * connection lifecycle, security policy, scheduling and bounded memory, command authorization, and integration with
 * the production reliability / alert managers and inference pipeline driven by SYNTHETIC signals.
 *
 * The BLE stack is replaced by a simulated transport. These checks are software evidence only: they do not show that
 * the ESP32 BLE stack, the radio link, pairing or encryption behave as configured (physical tests: hardware
 * validation guide, BLE section).
 *
 *   usage: ble_tests <group>   groups: protocol fragment fuzz link commands integration all
 *          ble_tests vectors   golden protocol vectors (VEC <json> lines)
 *          ble_tests parity    serial JSON records and BLE messages from the same state (PARJ / PARB lines)
 *   output: "PASS <name>" / "FAIL <name>: <detail>" per check; exit code = number of failures (capped at 100).
 */
#ifdef _MSC_VER
#pragma warning(disable: 4127)
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../ble_link.h"
#include "../device_verification.h"
#include "../status_indicator.h"
#include "../power_safety.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static unsigned long g_rng = 12345UL;
static double urand(void) { g_rng = g_rng * 1103515245UL + 12345UL; return (double)((g_rng >> 8) & 0xFFFFFF) / 16777216.0; }
static uint32_t urand32(void) { uint32_t a = (uint32_t)(urand() * 65536.0), b = (uint32_t)(urand() * 65536.0); return (a << 16) ^ b; }
static double nrand(void) { double u = urand() + 1e-12, v = urand(); return sqrt(-2.0 * log(u)) * cos(2.0 * M_PI * v); }

static void hex(const uint8_t *d, int n, char *out) { static const char *H = "0123456789abcdef"; for (int i = 0; i < n; i++) { out[2 * i] = H[d[i] >> 4]; out[2 * i + 1] = H[d[i] & 15]; } out[2 * n] = 0; }

/* ================================================================== protocol */
static void test_protocol(void) {
    const uint8_t chk[9] = { '1', '2', '3', '4', '5', '6', '7', '8', '9' };
    CHECK("crc16_ccitt_false_check_value", blp_crc16(chk, 9) == 0x29B1u, "0x%04X", blp_crc16(chk, 9));

    uint8_t buf[8]; blp_wr w; blp_wr_init(&w, buf, 6);
    blp_u32(&w, 0x11223344u); blp_u32(&w, 0x55667788u);
    CHECK("writer_overflow_sticky_and_bounded", w.overflow && w.n == 4 && buf[0] == 0x44 && buf[3] == 0x11, "ovf %d n %d", w.overflow, w.n);
    blp_wr_init(&w, buf, 8); blp_f32(&w, NAN); blp_f32(&w, INFINITY);
    CHECK("non_finite_float_is_canonical_null", buf[0] == 0x00 && buf[1] == 0x00 && buf[2] == 0xC0 && buf[3] == 0x7F && buf[7] == 0x7F && buf[6] == 0xC0,
          "%02x%02x%02x%02x", buf[0], buf[1], buf[2], buf[3]);
    blp_wr_init(&w, buf, 8); blp_str(&w, "too-long-string", 4);
    CHECK("string_longer_than_field_is_an_error_not_truncated", w.overflow, "no overflow");

    uint8_t body[BLP_MAX_BODY + 1], m[BLP_MAX_MESSAGE + 4];
    for (int i = 0; i < (int)sizeof body; i++) body[i] = (uint8_t)(i * 7);
    uint16_t n = blp_msg_build(m, sizeof m, BLP_T_EVENT, BLP_F_SNAPSHOT, 0xDEADBEEFu, body, 16);
    blp_msg h; blp_status s = blp_msg_parse(m, n, &h);
    CHECK("message_roundtrip", s == BLP_OK && n == 28 && h.type == BLP_T_EVENT && h.flags == BLP_F_SNAPSHOT && h.t_ms == 0xDEADBEEFu &&
          h.body_len == 16 && memcmp(h.body, body, 16) == 0, "s %d n %d", s, n);
    CHECK("maximum_body_accepted", blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 0, body, BLP_MAX_BODY) == BLP_MAX_MESSAGE, "max");
    CHECK("oversized_body_refused", blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 0, body, BLP_MAX_BODY + 1) == 0, "built");
    n = blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 1, body, 16);
    m[12] ^= 0x01;
    CHECK("corrupted_body_detected_by_crc", blp_msg_parse(m, n, &h) == BLP_E_CRC, "accepted");
    m[12] ^= 0x01; m[0] = 2; { uint16_t c = blp_crc16(m, (uint32_t)n - 2u); m[n - 2] = (uint8_t)c; m[n - 1] = (uint8_t)(c >> 8); }
    CHECK("unsupported_major_version_rejected", blp_msg_parse(m, n, &h) == BLP_E_VERSION, "accepted");
    n = blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 1, body, 16);
    CHECK("truncated_message_rejected", blp_msg_parse(m, (uint16_t)(n - 1), &h) == BLP_E_LENGTH && blp_msg_parse(m, 5, &h) == BLP_E_SHORT, "accepted");
    m[1] = 9; { uint16_t c = blp_crc16(m, (uint32_t)n - 2u); m[n - 2] = (uint8_t)c; m[n - 1] = (uint8_t)(c >> 8); }
    CHECK("newer_minor_version_accepted", blp_msg_parse(m, n, &h) == BLP_OK && h.minor == 9, "rejected");

    /* body sizes of every device message (worst case) */
    auralis_inference_status st; memset(&st, 0, sizeof st);
    st.hr_mean_bpm = NAN; st.logit = 1.5f; st.inference = AURALIS_INFERENCE_WITHHELD; st.reasons = AURALIS_R_PPG_CONTACT;
    uint16_t bn = blr_inference_body(body, sizeof body, &st, 7);
    CHECK("inference_body_size", bn == BLP_BODY_INFERENCE, "%d", bn);
    CHECK("withheld_window_logit_is_null_not_zero", body[24] == 0 && body[25] == 0 && body[26] == 0xC0 && body[27] == 0x7F, "logit bytes %02x%02x", body[26], body[27]);
    CHECK("withheld_window_decisions_are_null", body[50] == 0xFF && body[51] == 0xFF, "%d %d", body[50], body[51]);
    CHECK("missing_hr_is_null_and_beats_null", body[32 + 3] == 0x7F && body[48] == 0xFF && body[49] == 0xFF, "hr %02x beats %02x%02x", body[35], body[48], body[49]);
    blr_event ev; memset(&ev, 0, sizeof ev);
    CHECK("event_body_size", blr_event_body(body, sizeof body, 1, &ev) == BLP_BODY_EVENT, "size");
    blr_device_info di; memset(&di, 0, sizeof di);
    di.fw_name = "auralis_model_d"; di.fw_version = "0.7.0"; di.model_config = "D"; di.feature_spec = "stepc-1";
    di.pin_profile = "perfboard_p4_as_built_wiring_confirmed"; di.reset_reason = "power_on"; di.board = "xiao_esp32c3_p4_as_built"; di.hw_revision = "perfboard_p4_as_built";
    bn = blr_info_body(body, sizeof body, &di);
    CHECK("as_built_board_and_revision_codes_are_5_and_retired_codes_kept",
          BLP_BOARD_CODES == 6 && BLP_PROTO_MINOR == 3 &&
          blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "xiao_esp32c3_p4_as_built") == 5 && blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, "perfboard_p4_as_built") == 5 &&
          blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "xiao_esp32c3_p4") == 4 && blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, "perfboard_p4") == 4 &&
          blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "xiao_esp32c3_p1") == 3 && blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, "perfboard_p1") == 3 &&
          blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "xiao_esp32c3_revc") == 2 && blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, "rev_c") == 2 &&
          blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "rev_c_pcb") == 0xFF && blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, "xiao_esp32c3_p2") == 0xFF &&
          body[0] == BLP_PROTO_MAJOR && body[1] == 3 && body[25] == 5 && body[26] == 5,
          "minor %d board %d rev %d", body[1], body[25], body[26]);
    CHECK("device_info_body_within_limit", bn >= BLP_BODY_DEVICE_INFO_MIN && bn + BLP_MSG_OVERHEAD <= BLP_MAX_MESSAGE, "%d", bn);
    blp_command c; uint8_t cm[64];
    n = blp_command_build(cm, sizeof cm, BLP_CMD_GET_STATUS, 0x1234, 5);
    CHECK("command_roundtrip", blp_command_decode(cm, n, &c) == BLP_RES_OK && c.cmd == BLP_CMD_GET_STATUS && c.request_id == 0x1234 && n == 15, "n %d", n);
    uint8_t b4[4] = { 2, 1, 0, 0 };
    n = blp_msg_build(cm, sizeof cm, BLP_T_COMMAND, 0, 0, b4, 4);
    CHECK("command_with_extra_byte_malformed", blp_command_decode(cm, n, &c) == BLP_RES_MALFORMED && c.request_id == 1, "res");
    n = blp_msg_build(cm, sizeof cm, BLP_T_EVENT, 0, 0, b4, 3);
    CHECK("command_with_wrong_type_malformed", blp_command_decode(cm, n, &c) == BLP_RES_MALFORMED, "res");
}

/* ================================================================== fragmentation and reassembly */
#define CANARY 0xA5
static uint8_t g_rbuf[BLP_MAX_MESSAGE + 16];
static int canary_ok(void) { for (int i = BLP_MAX_MESSAGE; i < (int)sizeof g_rbuf; i++) if (g_rbuf[i] != CANARY) return 0; return 1; }
static void reasm_new(blp_reasm *r) { memset(g_rbuf, CANARY, sizeof g_rbuf); blp_reasm_init(r, g_rbuf, BLP_MAX_MESSAGE, BLP_REASM_TIMEOUT_MS); }

/* fragments a message and reassembles it; returns 1 if identical */
static int roundtrip(const uint8_t *m, uint16_t len, uint16_t mtu, uint16_t seq, int *nfrag, int *maxlen) {
    blp_reasm r; reasm_new(&r);
    uint8_t f[BLP_ATT_MTU_MAX]; int done = 0; uint16_t ml = 0;
    int cnt = blp_frag_count(len, mtu); *nfrag = cnt; *maxlen = 0;
    for (int i = 0; i < cnt; i++) {
        uint16_t fl = blp_frag_build(f, m, len, seq, (uint16_t)i, mtu);
        if (!fl || fl > mtu - 3) return 0;
        if (fl > *maxlen) *maxlen = fl;
        if (blp_reasm_push(&r, f, fl, 100, &done, &ml) != BLP_OK) return 0;
        if (done != (i == cnt - 1)) return 0;
    }
    return done && ml == len && memcmp(g_rbuf, m, len) == 0 && canary_ok();
}

static void test_fragment(void) {
    static const uint16_t mtus[] = { 23, 24, 27, 50, 64, 100, 185, 247, 512, 517 };
    uint8_t body[BLP_MAX_BODY], m[BLP_MAX_MESSAGE];
    for (int i = 0; i < BLP_MAX_BODY; i++) body[i] = (uint8_t)(i * 13 + 1);
    int bad = 0, cases = 0, frag_over = 0;
    for (int k = 0; k < (int)(sizeof mtus / sizeof mtus[0]); k++) {
        uint16_t p = blp_frag_payload(mtus[k]);
        uint16_t lens[9]; int nl = 0;
        lens[nl++] = 12; lens[nl++] = (uint16_t)(p - 1 > 12 ? p - 1 : 13); lens[nl++] = (uint16_t)(p > 12 ? p : 14);
        lens[nl++] = (uint16_t)(p + 1 > 12 ? p + 1 : 15); lens[nl++] = (uint16_t)(2 * p > 12 ? 2 * p : 16); lens[nl++] = (uint16_t)(2 * p + 1);
        lens[nl++] = 130; lens[nl++] = 244; lens[nl++] = BLP_MAX_MESSAGE;
        for (int j = 0; j < nl; j++) {
            if (lens[j] < 12 || lens[j] > BLP_MAX_MESSAGE) continue;
            uint16_t n = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, 0, 7, body, (uint16_t)(lens[j] - 12));
            int nf = 0, ml = 0; cases++;
            if (!roundtrip(m, n, mtus[k], (uint16_t)(k * 100 + j), &nf, &ml)) { bad++; printf("INFO roundtrip failed mtu %d len %d\n", mtus[k], n); }
            if (ml > mtus[k] - 3) frag_over++;
        }
    }
    CHECK("roundtrip_all_mtus_and_boundaries", bad == 0 && cases >= 70, "bad %d of %d", bad, cases);
    CHECK("no_fragment_exceeds_att_payload", frag_over == 0, "%d", frag_over);
    CHECK("default_mtu_payload_16", blp_frag_payload(23) == 16 && blp_frag_count(BLP_MAX_MESSAGE, 23) == BLP_MAX_FRAGMENTS, "%d", blp_frag_payload(23));
    CHECK("exact_boundary_fragment_counts", blp_frag_count(16, 23) == 1 && blp_frag_count(17, 23) == 2 && blp_frag_count(32, 23) == 2 &&
          blp_frag_count(33, 23) == 3, "counts");
    CHECK("below_minimum_mtu_clamped", blp_frag_payload(5) == 16 && blp_frag_payload(2000) == 510, "%d %d", blp_frag_payload(5), blp_frag_payload(2000));

    uint16_t n = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, 0, 7, body, 118);   /* 130 bytes, 9 fragments at MTU 23 */
    uint8_t f[10][64]; uint16_t fl[10];
    for (int i = 0; i < 9; i++) fl[i] = blp_frag_build(f[i], m, n, 77, (uint16_t)i, 23);
    blp_reasm r; int done; uint16_t ml; blp_status s;

    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); s = blp_reasm_push(&r, f[2], fl[2], 1, &done, &ml);
    CHECK("missing_fragment_detected_out_of_order", s == BLP_E_ORDER && !r.active && r.errors[BLP_E_ORDER] == 1, "s %d", s);
    reasm_new(&r); s = blp_reasm_push(&r, f[3], fl[3], 0, &done, &ml);
    CHECK("missing_first_fragment_rejected", s == BLP_E_ORDER && !r.active, "s %d", s);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); blp_reasm_push(&r, f[1], fl[1], 0, &done, &ml);
    s = blp_reasm_push(&r, f[1], fl[1], 0, &done, &ml);
    int ok = 1; for (int i = 2; i < 9; i++) if (blp_reasm_push(&r, f[i], fl[i], 0, &done, &ml) != BLP_OK) ok = 0;
    CHECK("identical_duplicate_ignored", s == BLP_OK && r.duplicates == 1 && ok && done && ml == n && memcmp(g_rbuf, m, n) == 0, "s %d dup %u", s, r.duplicates);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); blp_reasm_push(&r, f[1], fl[1], 0, &done, &ml);
    { uint8_t g[64]; memcpy(g, f[1], fl[1]); g[8] ^= 0xFF; s = blp_reasm_push(&r, g, fl[1], 0, &done, &ml); }
    CHECK("conflicting_duplicate_rejected", s == BLP_E_CONFLICT && !r.active, "s %d", s);
    reasm_new(&r); { uint8_t g[8] = { 1, 0, 0, 0 }; s = blp_reasm_push(&r, g, 4, 0, &done, &ml); }
    CHECK("empty_fragment_rejected", s == BLP_E_SHORT, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[3] = 0; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("fragment_count_zero_rejected", s == BLP_E_COUNT_FIELD, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[3] = 21; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("fragment_count_above_limit_rejected", s == BLP_E_COUNT_FIELD, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[2] = 9; g[3] = 9; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("index_not_below_count_rejected", s == BLP_E_COUNT_FIELD, "s %d", s);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml);
    { uint8_t g[20]; memcpy(g, f[1], fl[1]); g[3] = 8; s = blp_reasm_push(&r, g, fl[1], 0, &done, &ml); }
    CHECK("inconsistent_count_rejected", s == BLP_E_COUNT_FIELD, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[4 + 4] = 0x40; g[4 + 5] = 0x01; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("declared_length_above_buffer_never_allocated", s == BLP_E_OVERSIZE && canary_ok() && !r.active, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[4 + 4] = 2; g[4 + 5] = 0; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("fragment_longer_than_declared_message_rejected", s == BLP_E_LENGTH && canary_ok(), "s %d", s);
    reasm_new(&r); for (int i = 0; i < 8; i++) blp_reasm_push(&r, f[i], fl[i], 0, &done, &ml);
    s = blp_reasm_push(&r, f[8], (uint16_t)(fl[8] - 1), 0, &done, &ml);
    CHECK("short_last_fragment_rejected", s == BLP_E_LENGTH && !done, "s %d", s);
    reasm_new(&r); { uint8_t g[20]; memcpy(g, f[0], fl[0]); g[3] = 1; s = blp_reasm_push(&r, g, fl[0], 0, &done, &ml); }
    CHECK("early_end_rejected", s == BLP_E_LENGTH && !done, "s %d", s);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); blp_reasm_push(&r, f[1], fl[1], 1000, &done, &ml);
    s = blp_reasm_push(&r, f[2], fl[2], 1000 + BLP_REASM_TIMEOUT_MS, &done, &ml);
    CHECK("reassembly_timeout_discards_partial", r.errors[BLP_E_TIMEOUT] == 1 && s == BLP_E_ORDER, "timeouts %u s %d", r.errors[BLP_E_TIMEOUT], s);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); blp_reasm_reset(&r);
    s = blp_reasm_push(&r, f[1], fl[1], 0, &done, &ml);
    CHECK("reset_on_disconnect_drops_partial", s == BLP_E_ORDER, "s %d", s);
    /* a new message (new seq) while one is partial: the partial is abandoned and counted, the new one completes */
    uint8_t g2[10][64]; uint16_t gl[10];
    for (int i = 0; i < 9; i++) gl[i] = blp_frag_build(g2[i], m, n, 78, (uint16_t)i, 23);
    reasm_new(&r); blp_reasm_push(&r, f[0], fl[0], 0, &done, &ml); blp_reasm_push(&r, f[1], fl[1], 0, &done, &ml);
    ok = 1; for (int i = 0; i < 9; i++) if (blp_reasm_push(&r, g2[i], gl[i], 0, &done, &ml) != BLP_OK) ok = 0;
    CHECK("new_sequence_abandons_partial_message", ok && done && r.errors[BLP_E_SEQ_ABANDONED] == 1, "ok %d", ok);
    /* sequence wraparound: 65535 then 0 */
    int nf, mlen;
    CHECK("sequence_wraparound", roundtrip(m, n, 23, 65535, &nf, &mlen) && roundtrip(m, n, 23, 0, &nf, &mlen), "failed");
    { uint16_t a = 65535, b = 0; CHECK("sequence_gap_arithmetic_wraps", (uint16_t)(b - a) == 1, "gap"); }
}

/* ================================================================== randomized malformed input */
static void test_fuzz(void) {
    blp_reasm r; reasm_new(&r);
    uint8_t body[BLP_MAX_BODY], m[BLP_MAX_MESSAGE], f[BLP_ATT_MTU_MAX];
    long completed = 0, crc_ok_random = 0, pushes = 0; int canary_bad = 0;
    g_rng = 4242;
    for (int it = 0; it < 20000; it++) {
        int mode = (int)(urand() * 4);
        uint16_t fl;
        if (mode == 0) {                                              /* random bytes */
            fl = (uint16_t)(urand() * 80);
            for (int i = 0; i < fl; i++) f[i] = (uint8_t)urand32();
        } else {                                                      /* mutated valid fragment */
            uint16_t bl = (uint16_t)(urand() * BLP_MAX_BODY);
            for (int i = 0; i < bl; i++) body[i] = (uint8_t)urand32();
            uint16_t mtu = (uint16_t)(23 + urand() * 230);
            uint16_t n = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, 0, 0, body, bl);
            uint16_t cnt = blp_frag_count(n, mtu);
            fl = blp_frag_build(f, m, n, (uint16_t)urand32(), (uint16_t)(urand() * cnt), mtu);
            if (mode >= 2 && fl) { int k = (int)(urand() * 3) + 1; for (int j = 0; j < k; j++) f[(int)(urand() * fl)] ^= (uint8_t)(1u << (int)(urand() * 8)); }
            if (mode == 3 && fl > 5) fl = (uint16_t)(urand() * fl);
        }
        int done = 0; uint16_t ml = 0; pushes++;
        blp_reasm_push(&r, f, fl, (uint32_t)it * 10u, &done, &ml);
        if (!canary_ok()) canary_bad++;
        if (done) { completed++; blp_msg h; if (mode == 0 && blp_msg_parse(g_rbuf, ml, &h) == BLP_OK) crc_ok_random++; }
        if (done && ml > BLP_MAX_MESSAGE) canary_bad++;
    }
    CHECK("fuzz_never_writes_outside_buffer", canary_bad == 0, "%d", canary_bad);
    CHECK("fuzz_random_bytes_never_pass_crc", crc_ok_random == 0, "%ld", crc_ok_random);
    printf("INFO fuzz pushes %ld completed %ld errors short %u count %u order %u conflict %u length %u oversize %u\n", pushes, completed,
           r.errors[BLP_E_SHORT], r.errors[BLP_E_COUNT_FIELD], r.errors[BLP_E_ORDER], r.errors[BLP_E_CONFLICT], r.errors[BLP_E_LENGTH], r.errors[BLP_E_OVERSIZE]);
    /* every single-bit error and every double-bit error of one inference message is detected by the CRC */
    for (int i = 0; i < 118; i++) body[i] = (uint8_t)(i * 31);
    uint16_t n = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, 0, 99, body, 118);
    long undetected1 = 0, undetected2 = 0, tried2 = 0; blp_msg h;
    for (int b = 0; b < n * 8; b++) {
        m[b / 8] ^= (uint8_t)(1u << (b % 8));
        blp_status s = blp_msg_parse(m, n, &h);
        if (s == BLP_OK) undetected1++;
        m[b / 8] ^= (uint8_t)(1u << (b % 8));
    }
    for (int b = 0; b < n * 8; b += 3) for (int c = b + 1; c < n * 8; c += 7) {
        m[b / 8] ^= (uint8_t)(1u << (b % 8)); m[c / 8] ^= (uint8_t)(1u << (c % 8));
        if (blp_msg_parse(m, n, &h) == BLP_OK) undetected2++;
        tried2++;
        m[b / 8] ^= (uint8_t)(1u << (b % 8)); m[c / 8] ^= (uint8_t)(1u << (c % 8));
    }
    CHECK("crc_detects_every_single_bit_error", undetected1 == 0, "%ld", undetected1);
    CHECK("crc_detects_sampled_double_bit_errors", undetected2 == 0 && tried2 > 10000, "%ld of %ld", undetected2, tried2);
}

/* ================================================================== simulated transport */
static ble_link L;
static struct {
    int adv_calls, adv_rc, notify_calls, notify_rc, notify_busy_left, disconnects, clears, exec_calls, auto_conf;
    uint8_t exec_result, exec_detail;
    int unencrypted_sends, oversize_frags, last_disc_conn, cong_mode, conf_fail_next;
    blp_reasm cr; uint8_t cbuf[BLP_MAX_MESSAGE];
    int msgs; uint8_t types[4096], flags[4096]; uint16_t seqs[4096];
    uint8_t last[BLP_MAX_MESSAGE]; uint16_t last_len;
    int nresp; uint16_t resp_req[1024]; uint8_t resp_cmd[1024], resp_res[1024], resp_detail[1024];
    uint32_t sess_ev_missed, sess_inf_missed, sess_disc_ms; uint16_t sess_id;
    int nev; uint8_t ev_kind[1024];
} M;
static uint32_t g_now = 0;

static int m_adv(void *c) { (void)c; M.adv_calls++; return M.adv_rc; }
static int m_notify(void *c, uint16_t conn, const uint8_t *d, uint16_t n) {
    (void)c; (void)conn;
    if (M.notify_busy_left > 0) { M.notify_busy_left--; return 1; }
    if (M.notify_rc) return M.notify_rc;
    M.notify_calls++;
    if (!L.encrypted) M.unencrypted_sends++;
    if (n > L.mtu - 3) M.oversize_frags++;
    int done = 0; uint16_t ml = 0;
    blp_reasm_push(&M.cr, d, n, g_now, &done, &ml);
    if (done) {
        blp_msg h;
        if (blp_msg_parse(M.cbuf, ml, &h) == BLP_OK && M.msgs < 4096) {
            M.types[M.msgs] = h.type; M.flags[M.msgs] = h.flags; M.seqs[M.msgs] = (uint16_t)(d[0] | (d[1] << 8)); M.msgs++;
            memcpy(M.last, M.cbuf, ml); M.last_len = ml;
            if (h.type == BLP_T_CMD_RESPONSE && M.nresp < 1024) {
                M.resp_req[M.nresp] = (uint16_t)(h.body[0] | (h.body[1] << 8)); M.resp_cmd[M.nresp] = h.body[2];
                M.resp_res[M.nresp] = h.body[3]; M.resp_detail[M.nresp] = h.body[4]; M.nresp++;
            }
            if (h.type == BLP_T_EVENT && M.nev < 1024) M.ev_kind[M.nev++] = h.body[4];
            if (h.type == BLP_T_SESSION_START) {
                blp_rd rd; blp_rd_init(&rd, h.body, h.body_len);
                M.sess_id = blp_g16(&rd); blp_g8(&rd); blp_g8(&rd); blp_g32(&rd); blp_g32(&rd); blp_g32(&rd);
                M.sess_disc_ms = blp_g32(&rd); M.sess_ev_missed = blp_g32(&rd); M.sess_inf_missed = blp_g32(&rd);
            }
        }
    }
    if (M.auto_conf) {
        blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_TX_DONE; e.conn = conn;
        e.flag = M.conf_fail_next > 0 ? 0 : 1; if (M.conf_fail_next > 0) M.conf_fail_next--;
        blk_post(&L, &e);
    }
    if (M.cong_mode) { blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_CONGEST; e.conn = conn; e.flag = 1; blk_post(&L, &e); }
    return 0;
}
static int m_disc(void *c, uint16_t conn) { (void)c; M.disconnects++; M.last_disc_conn = conn; return 0; }
static void m_clear(void *c) { (void)c; M.clears++; }
static uint8_t m_exec(void *c, uint8_t cmd, uint8_t *detail) { (void)c; (void)cmd; M.exec_calls++; *detail = M.exec_detail; return M.exec_result; }
static void m_states(void *c, uint8_t *r, uint8_t *a) { (void)c; *r = 5; *a = 1; }

static void lk_setup(int ok) {
    memset(&M, 0, sizeof M); g_now = 1000;
    blp_reasm_init(&M.cr, M.cbuf, sizeof M.cbuf, BLP_REASM_TIMEOUT_MS);
    blk_hal h; memset(&h, 0, sizeof h);
    h.adv_start = m_adv; h.notify = m_notify; h.disconnect = m_disc; h.clear_subscription = m_clear;
    h.execute = m_exec; h.states = m_states;
    blk_init(&L, &h, ok, g_now);
    M.auto_conf = 1; M.exec_result = BLP_RES_OK;
}
static void lk_ev(uint8_t kind, uint16_t conn, uint16_t value, uint8_t flag) {
    blk_event e; memset(&e, 0, sizeof e); e.kind = kind; e.conn = conn; e.value = value; e.flag = flag; blk_post(&L, &e);
}
static void lk_run(uint32_t ms, uint32_t step) { for (uint32_t t = 0; t < ms; t += step) { g_now += step; blk_service(&L, g_now); } }
static void lk_active(uint16_t conn) {          /* connect, encrypt (LESC Just Works, bonded), subscribe */
    lk_ev(BLK_EV_CONNECT, conn, 0, 0); lk_run(10, 10);
    lk_ev(BLK_EV_AUTH, conn, BLK_AUTH_SC | BLK_AUTH_BOND, 1); lk_ev(BLK_EV_SUBSCRIBE, conn, 1, 0); lk_run(10, 10);
}
static void lk_cmd(uint8_t cmd, uint16_t req) {
    uint8_t m[64], f[64]; uint16_t n = blp_command_build(m, sizeof m, cmd, req, g_now);
    uint16_t cnt = blp_frag_count(n, L.mtu);
    for (uint16_t i = 0; i < cnt; i++) {
        uint16_t fl = blp_frag_build(f, m, n, (uint16_t)(req + 1000), i, L.mtu);
        blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = L.conn; e.len = (uint8_t)fl; memcpy(e.data, f, fl);
        blk_post(&L, &e);
    }
}
static int count_type(uint8_t t) { int n = 0; for (int i = 0; i < M.msgs; i++) if (M.types[i] == t) n++; return n; }
static int last_resp_for(uint16_t req, uint8_t *res, uint8_t *detail) {
    *res = 0xEE; if (detail) *detail = 0xEE;
    for (int i = M.nresp - 1; i >= 0; i--) if (M.resp_req[i] == req) { *res = M.resp_res[i]; if (detail) *detail = M.resp_detail[i]; return 1; }
    return 0;
}
static auralis_inference_status fake_window(uint32_t idx, int valid) {
    auralis_inference_status st; memset(&st, 0, sizeof st);
    st.window_index = idx; st.window_end_us = (int64_t)idx * 5000000 + 30000000; st.phase = AURALIS_PHASE_RUNNING;
    st.cal_state = AURALIS_CAL_VALID; st.inference = valid ? AURALIS_INFERENCE_VALID : AURALIS_INFERENCE_WITHHELD;
    st.reasons = valid ? 0 : AURALIS_R_PPG_CONTACT; st.hr_mean_bpm = valid ? 71.5f : NAN; st.eda_slope_rel = 0.01f; st.scr_count_rel = 1.0f;
    st.logit = valid ? -0.75f : NAN; st.logit_threshold = 0.25f; st.ppg_quality = 0.9f; st.n_beats = valid ? 35 : 0;
    st.eda_mean_us = 2.0f; st.eda_range_us = 0.1f; st.motion_sd_g = 0.01f; st.ppg_rate_hz = 99.8f;
    return st;
}

/* Sustained workload at the default MTU (23): the firmware's periods (inference every 5 s, status every 10 s and on
   request, comm_diag every 30 s) plus event bursts, for 600 simulated seconds in three phases:
     A   0-200 s  capacity not limited (every notification accepted and confirmed)
     B 200-400 s  capacity limited by stack congestion: after each accepted notification the stack reports congestion,
                  released every 1.2 s (at most 4 fragments per 1.2 s, below the offered ~3.9 fragments/s)
     C 400-600 s  capacity restored
   Checks: no loss when capacity suffices; bounded queues under saturation; every record that entered a queue is
   delivered, superseded, dropped as stale, aborted or still pending (exact identity); event drops counted; delivery
   resumes without further loss once capacity returns. Simulated time and a mock stack: nothing here is a
   throughput measurement. */
static void test_link_sustained_load(void) {
    lk_setup(1); lk_run(10, 10);
    blk_set_info(&L, (const uint8_t *)"\x01\x00", 2, g_now);
    lk_active(1); lk_run(50, 10);
    uint8_t sbody[274]; memset(sbody, 0x11, sizeof sbody);        /* largest status body (286-byte message) */
    blr_event ev; memset(&ev, 0, sizeof ev); ev.kind = BLP_EV_BUTTON;
    /* entries counted from session start: SESSION_START + DEVICE_INFO + COMM_DIAG snapshot (no inference before it) */
    uint32_t in = 3, inf_off = 0, ev_acc = 0, ev_rej = 0, diag_next = L.next_diag_ms;
    uint32_t sup0 = 0, stale0 = 0, ab0 = 0, full0 = 0, hw_max = 0, inf_del_c0 = 0, ev_del_c0 = 0, msgs_c0 = 0;
    int ok_a = 0, bounded = 1, phase_c_lossless = 0;
    uint32_t t0 = g_now;
    for (uint32_t t = 0; t < 600000u; t += 10) {
        g_now += 10;
        uint32_t el = g_now - t0;
        if (el == 200000u) {                                       /* end of phase A */
            /* only the designed event-queue overflow (12-event bursts, queue of 8) may lose records here */
            ok_a = L.c.dropped_superseded == 0 && L.c.dropped_stale == 0 && L.c.dropped_queue_full == ev_rej && L.c.messages_aborted == 0
                   && (uint32_t)count_type(BLP_T_INFERENCE) == inf_off && (uint32_t)count_type(BLP_T_EVENT) == ev_acc;
            M.cong_mode = 1;
        }
        if (el == 400000u) { M.cong_mode = 0; lk_ev(BLK_EV_CONGEST, 1, 0, 0); }
        if (el == 420000u) {                                       /* phase C after a 20 s settling period */
            sup0 = L.c.dropped_superseded; stale0 = L.c.dropped_stale; ab0 = L.c.messages_aborted; full0 = L.c.dropped_queue_full;
            inf_del_c0 = (uint32_t)count_type(BLP_T_INFERENCE); ev_del_c0 = (uint32_t)count_type(BLP_T_EVENT); msgs_c0 = (uint32_t)M.msgs;
        }
        if (M.cong_mode && el % 1200u == 0) lk_ev(BLK_EV_CONGEST, 1, 0, 0);   /* stack releases congestion */
        if (el % 5000u == 0) { auralis_inference_status st = fake_window(el / 5000u, 1); inf_off++; in += (uint32_t)blk_offer_inference(&L, &st, g_now); }
        if (el % 45000u == 0) for (int i = 0; i < 12; i++) { if (blk_offer_event(&L, &ev, g_now)) { ev_acc++; in++; } else ev_rej++; }
        if (blk_wants_status(&L)) in += (uint32_t)blk_offer_status(&L, sbody, (uint16_t)sizeof sbody, 0, g_now);
        blk_service(&L, g_now);
        if (L.next_diag_ms != diag_next) { in++; diag_next = L.next_diag_ms; }
        if (L.c.queue_high_water > hw_max) hw_max = L.c.queue_high_water;
        if (blk__occupancy(&L) > (uint32_t)(BLK_S_COUNT + BLK_EVQ + BLK_RSQ + BLK_CMDQ + 1)) bounded = 0;
    }
    {
        uint32_t inf_c = (uint32_t)count_type(BLP_T_INFERENCE) - inf_del_c0, ev_c = (uint32_t)count_type(BLP_T_EVENT) - ev_del_c0;
        /* phase C from 420 s: windows at 425..600 s (the last may still be in flight) and bursts at 450/495/540/585 s,
           8 of 12 events each fitting the queue */
        phase_c_lossless = L.c.dropped_superseded == sup0 && L.c.dropped_stale == stale0 && L.c.messages_aborted == ab0 &&
                           L.c.dropped_queue_full - full0 == 4u * 4u && inf_c >= 35 && ev_c == 4u * 8u && (uint32_t)M.msgs > msgs_c0;
    }
    uint32_t out = (uint32_t)M.msgs + L.c.dropped_superseded + L.c.dropped_stale + L.c.messages_aborted + blk__occupancy(&L);
    printf("INFO sustained_load mtu=23 seconds=600 queued=%u sent=%u fragments=%u superseded=%u stale=%u aborted=%u "
           "event_queue_full=%u congestion=%u high_water=%u inference_offered=%u inference_delivered=%d\n", in, L.c.messages_sent,
           L.c.fragments_sent, L.c.dropped_superseded, L.c.dropped_stale, L.c.messages_aborted, L.c.dropped_queue_full,
           L.c.congestion_events, hw_max, inf_off, count_type(BLP_T_INFERENCE));
    CHECK("sustained_load_no_loss_with_capacity", ok_a, "phase A lost records");
    CHECK("sustained_load_saturation_bounded_and_lossy", bounded && hw_max <= (uint32_t)(BLK_S_COUNT + BLK_EVQ + BLK_RSQ + BLK_CMDQ + 1) &&
          L.c.dropped_superseded > 0 && L.c.congestion_events > 50, "bounded %d hw %u sup %u", bounded, hw_max, L.c.dropped_superseded);
    /* the client (mock reassembler, same 2000 ms rule) received every message the link counts as sent */
    CHECK("sustained_load_every_queued_record_accounted", in == out && (uint32_t)M.msgs == L.c.messages_sent,
          "in %u out %u (msgs %d sent %u)", in, out, M.msgs, L.c.messages_sent);
    CHECK("sustained_load_event_drops_counted", L.c.dropped_queue_full == ev_rej && ev_rej > 0 && L.c.dropped_queue_full >= 4u * 4u, "rej %u full %u", ev_rej, L.c.dropped_queue_full);
    CHECK("sustained_load_recovers_without_further_loss", phase_c_lossless, "phase C");
    CHECK("sustained_load_never_unencrypted_or_oversize", M.unencrypted_sends == 0 && M.oversize_frags == 0, "u %d o %d", M.unencrypted_sends, M.oversize_frags);

    /* a fragment the stack reports as not sent (completion with an error status) aborts the message it belongs to
       (counted); completions of another connection are ignored; the next message is delivered complete */
    lk_setup(1); lk_run(10, 10); lk_active(1); lk_run(300, 10);
    {
        uint32_t ab = L.c.messages_aborted, fl = L.c.tx_failures, sent = L.c.messages_sent; int msgs = M.msgs;
        lk_ev(BLK_EV_TX_DONE, 7, 0, 0); lk_run(10, 10);
        int other_ignored = L.c.tx_failures == fl;
        M.conf_fail_next = 1;
        auralis_inference_status s3 = fake_window(600, 1); blk_offer_inference(&L, &s3, g_now); lk_run(500, 10);
        s3 = fake_window(601, 1); blk_offer_inference(&L, &s3, g_now); lk_run(500, 10);
        CHECK("failed_completion_aborts_message_counted", other_ignored && L.c.tx_failures == fl + 1 && L.c.messages_aborted == ab + 1 &&
              L.c.messages_sent == sent + 1 && M.msgs - msgs == 1, "fail %u ab %u sent %u msgs %d",
              L.c.tx_failures - fl, L.c.messages_aborted - ab, L.c.messages_sent - sent, M.msgs - msgs);
    }

    /* a stall longer than the client's reassembly timeout aborts the started message (counted) instead of finishing a
       message the client has discarded; the next message is delivered complete */
    lk_setup(1); lk_run(10, 10); lk_active(1); lk_run(300, 10);
    {
        uint32_t ab = L.c.messages_aborted, sent = L.c.messages_sent; int msgs = M.msgs;
        uint8_t sb[274]; memset(sb, 0x22, sizeof sb);
        blk_offer_status(&L, sb, (uint16_t)sizeof sb, 0, g_now);
        g_now += 1; blk_service(&L, g_now);                      /* first fragments of an 18-fragment message */
        lk_ev(BLK_EV_CONGEST, 1, 0, 1); lk_run(BLK_TX_FRAGMENT_GAP_MS + 100, 10);
        int started = L.cur_active == 0 && L.c.messages_aborted == ab + 1;
        lk_ev(BLK_EV_CONGEST, 1, 0, 0); lk_run(800, 10);
        auralis_inference_status st2 = fake_window(500, 1); blk_offer_inference(&L, &st2, g_now); lk_run(1000, 10);
        CHECK("stalled_message_aborted_before_client_timeout", started && L.c.messages_sent > sent && M.msgs - msgs == (int)(L.c.messages_sent - sent) &&
              count_type(BLP_T_INFERENCE) >= 1, "aborted %u sent %u msgs %d", L.c.messages_aborted - ab, L.c.messages_sent - sent, M.msgs - msgs);
    }
}

static void test_link(void) {
    /* initialisation failure: defined, inert state */
    lk_setup(0);
    auralis_inference_status st = fake_window(1, 1);
    lk_run(5000, 10);
    CHECK("init_failure_state_failed_and_inert", L.state == BLK_FAILED && M.adv_calls == 0 && !blk_offer_inference(&L, &st, g_now) &&
          L.c.init_failures == 1, "state %s adv %d", BLK_STATE_NAMES[L.state], M.adv_calls);

    /* advertising and back-off */
    lk_setup(1); lk_run(10, 10);
    CHECK("advertising_starts", L.state == BLK_ADVERTISING && M.adv_calls == 1, "state %s", BLK_STATE_NAMES[L.state]);
    lk_setup(1); M.adv_rc = -1; lk_run(120000, 10);
    CHECK("advertising_failures_back_off_no_busy_loop", M.adv_calls >= 5 && M.adv_calls <= 9 && L.state == BLK_BACKOFF, "calls %d", M.adv_calls);
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_ADV_FAILED, 0, 3, 0); lk_run(500, 10);
    CHECK("async_advertising_failure_retried_after_backoff", M.adv_calls == 1 && L.c.adv_failures == 1, "calls %d", M.adv_calls); lk_run(600, 10);
    CHECK("async_advertising_failure_retry", M.adv_calls == 2, "calls %d", M.adv_calls);

    /* no data before encryption and subscription */
    lk_setup(1); lk_run(10, 10);
    lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_ev(BLK_EV_SUBSCRIBE, 1, 1, 0); lk_run(100, 10);
    blk_offer_inference(&L, &st, g_now); lk_run(100, 10);
    CHECK("no_notification_on_unencrypted_link", M.notify_calls == 0 && !L.session_active && L.state == BLK_CONNECTED, "sent %d", M.notify_calls);
    lk_ev(BLK_EV_AUTH, 1, BLK_AUTH_BOND, 1); lk_run(50, 10);   /* legacy pairing (no SC bit) */
    CHECK("legacy_pairing_refused_and_disconnected", M.disconnects == 1 && !L.encrypted && L.c.security_failures == 1, "disc %d", M.disconnects);
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_ev(BLK_EV_AUTH, 1, BLK_AUTH_SC, 0); lk_run(20, 10);
    CHECK("failed_pairing_disconnects", M.disconnects == 1 && L.c.security_failures == 1, "disc %d", M.disconnects);
    /* a bonded peer's encryption on another (refused) connection never marks this unencrypted link as secured */
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_ev(BLK_EV_CONNECT, 2, 0, 0);
    lk_ev(BLK_EV_AUTH, 2, BLK_AUTH_SC | BLK_AUTH_BOND, 1); lk_ev(BLK_EV_SUBSCRIBE, 1, 1, 0); lk_run(100, 10);
    blk_offer_inference(&L, &st, g_now); lk_run(100, 10);
    CHECK("auth_of_other_connection_not_applied", !L.encrypted && !L.session_active && M.notify_calls == 0 && L.state == BLK_CONNECTED,
          "enc %d sent %d", L.encrypted, M.notify_calls);
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_run(BLK_SECURE_TIMEOUT_MS + 20, 10);
    CHECK("unencrypted_connection_closed_after_timeout", M.disconnects == 1, "disc %d", M.disconnects);
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_ev(BLK_EV_AUTH, 1, BLK_AUTH_SC | BLK_AUTH_BOND, 1); lk_run(100, 10);
    CHECK("encrypted_without_subscription_sends_nothing", M.notify_calls == 0 && L.state == BLK_SECURED, "sent %d", M.notify_calls);
    /* unsubscribe while connected ends the session and discards its pending work: a command reassembled in the same
       pass is not executed (its response could never be delivered) and nothing further is sent */
    lk_setup(1); lk_run(10, 10); lk_active(1); lk_run(300, 10);
    {
        uint32_t acc0 = L.c.commands_accepted, rej0 = L.c.commands_rejected; int sent0 = M.notify_calls;
        lk_cmd(BLP_CMD_GET_STATUS, 77); lk_ev(BLK_EV_SUBSCRIBE, 1, 0, 0); lk_run(500, 10);
        CHECK("unsubscribe_discards_pending_command", !L.session_active && L.connected && L.c.commands_accepted == acc0 &&
              L.c.commands_rejected == rej0 && M.notify_calls == sent0 && L.cq_n == 0 && !L.want_status,
              "acc %u sent %d", L.c.commands_accepted - acc0, M.notify_calls - sent0);
    }

    /* active session: session start first, then device info, snapshot state */
    lk_setup(1); lk_run(10, 10);
    blk_set_info(&L, (const uint8_t *)"\x01\x00", 2, g_now);
    blk_offer_inference(&L, &st, g_now);
    lk_active(1); lk_run(200, 10);
    CHECK("session_starts_with_session_start_message", M.msgs >= 3 && M.types[0] == BLP_T_SESSION_START && M.seqs[0] == 0 &&
          M.types[1] == BLP_T_DEVICE_INFO, "msgs %d t0 %d t1 %d", M.msgs, M.msgs ? M.types[0] : -1, M.msgs > 1 ? M.types[1] : -1);
    int snap = -1; for (int i = 0; i < M.msgs; i++) if (M.types[i] == BLP_T_INFERENCE) snap = i;
    CHECK("latest_inference_resent_as_snapshot", snap > 0 && (M.flags[snap] & BLP_F_SNAPSHOT), "idx %d", snap);
    CHECK("fresh_status_requested_at_session_start", blk_wants_status(&L), "no request");
    CHECK("sends_only_on_encrypted_link", M.unencrypted_sends == 0 && M.oversize_frags == 0, "unenc %d over %d", M.unencrypted_sends, M.oversize_frags);
    CHECK("first_session_reports_no_previous_session", M.sess_id == 1 && M.sess_disc_ms == 0xFFFFFFFFu && M.sess_inf_missed == 1, "id %u disc %u missed %u",
          M.sess_id, M.sess_disc_ms, M.sess_inf_missed);
    int seq_ok = 1; for (int i = 1; i < M.msgs; i++) if (M.seqs[i] != (uint16_t)(M.seqs[i - 1] + 1)) seq_ok = 0;
    CHECK("message_sequence_consecutive", seq_ok, "gap");

    /* a latest inference older than the maximum age is not replayed as a snapshot when a session starts */
    {
        int msgs0;
        lk_setup(1); lk_run(10, 10);
        st = fake_window(90, 1); blk_offer_inference(&L, &st, g_now);
        lk_run(BLK_INFERENCE_MAX_AGE_MS + 500, 50);
        uint32_t stale0 = L.c.dropped_stale;
        msgs0 = M.msgs; lk_active(1); lk_run(300, 10);
        int n_inf = 0; for (int i = msgs0; i < M.msgs; i++) if (M.types[i] == BLP_T_INFERENCE) n_inf++;
        /* not even queued: a queued-then-expired snapshot would be reported in comm_diag as a stale drop */
        CHECK("stale_latest_inference_not_replayed_at_session_start", n_inf == 0 && M.msgs > msgs0 && L.c.dropped_stale == stale0,
              "inference %d stale %u", n_inf, L.c.dropped_stale - stale0);
    }
    lk_setup(1); lk_run(10, 10); blk_set_info(&L, (const uint8_t *)"\x01\x00", 2, g_now); st = fake_window(2, 1);
    blk_offer_inference(&L, &st, g_now); lk_active(1); lk_run(200, 10);

    /* MTU: fragment size follows the negotiated MTU */
    int before = M.notify_calls;
    st = fake_window(2, 1); blk_offer_inference(&L, &st, g_now); lk_run(100, 10);
    int at23 = M.notify_calls - before;
    lk_ev(BLK_EV_MTU, 1, 247, 0); lk_run(10, 10); before = M.notify_calls;
    st = fake_window(3, 1); blk_offer_inference(&L, &st, g_now); lk_run(100, 10);
    CHECK("default_mtu_inference_is_9_fragments_negotiated_1", at23 == 9 && M.notify_calls - before == 1, "%d %d", at23, M.notify_calls - before);

    /* bounded per-pass work and credits */
    lk_setup(1); lk_run(10, 10); lk_active(1); lk_run(500, 10);
    M.auto_conf = 0; before = M.notify_calls;
    st = fake_window(4, 1); blk_offer_inference(&L, &st, g_now); g_now += 1; blk_service(&L, g_now);
    CHECK("at_most_credit_limit_fragments_unconfirmed", M.notify_calls - before == BLK_TX_CREDITS, "%d", M.notify_calls - before);
    lk_run(BLK_CREDIT_TIMEOUT_MS + 10, 10);
    CHECK("credits_recovered_after_timeout_counted", L.c.credit_timeouts >= 1 && M.notify_calls - before > BLK_TX_CREDITS, "timeouts %u", L.c.credit_timeouts);
    M.auto_conf = 1; lk_run(2000, 10);
    before = M.notify_calls; st = fake_window(5, 1); blk_offer_inference(&L, &st, g_now); g_now += 1; blk_service(&L, g_now);
    CHECK("at_most_frags_per_pass", M.notify_calls - before <= BLK_FRAGS_PER_PASS, "%d", M.notify_calls - before);
    lk_run(200, 10);
    lk_ev(BLK_EV_CONGEST, 1, 0, 1); lk_run(10, 10); before = M.notify_calls;
    st = fake_window(6, 1); blk_offer_inference(&L, &st, g_now); lk_run(200, 10);
    CHECK("congestion_blocks_transmission", M.notify_calls == before && L.c.congestion_events == 1, "%d", M.notify_calls - before);
    lk_ev(BLK_EV_CONGEST, 1, 0, 0); lk_run(200, 10);
    CHECK("transmission_resumes_after_congestion", M.notify_calls > before, "none");

    /* stale, superseded, queue saturation, high-water mark */
    lk_ev(BLK_EV_CONGEST, 1, 0, 1); lk_run(10, 10);
    uint32_t sup = L.c.dropped_superseded, stale = L.c.dropped_stale;
    st = fake_window(7, 1); blk_offer_inference(&L, &st, g_now); st = fake_window(8, 1); blk_offer_inference(&L, &st, g_now);
    CHECK("newer_inference_supersedes_unsent", L.c.dropped_superseded == sup + 1, "%u", L.c.dropped_superseded - sup);
    lk_run(BLK_INFERENCE_MAX_AGE_MS + 100, 10); lk_ev(BLK_EV_CONGEST, 1, 0, 0); before = M.msgs; lk_run(300, 10);
    int inf_after = 0; for (int i = before; i < M.msgs; i++) if (M.types[i] == BLP_T_INFERENCE) inf_after++;
    CHECK("stale_inference_never_sent_as_current", L.c.dropped_stale >= stale + 1 && inf_after == 0, "stale %u sent %d", L.c.dropped_stale - stale, inf_after);
    lk_ev(BLK_EV_CONGEST, 1, 0, 1); lk_run(10, 10);
    uint32_t full = L.c.dropped_queue_full; blr_event ev; memset(&ev, 0, sizeof ev); ev.kind = BLP_EV_BUTTON;
    for (int i = 0; i < BLK_EVQ + 3; i++) blk_offer_event(&L, &ev, g_now);
    CHECK("event_queue_bounded_drops_counted", L.c.dropped_queue_full == full + 3 && L.ev_n == BLK_EVQ, "%u", L.c.dropped_queue_full - full);
    CHECK("queue_high_water_mark_recorded", L.c.queue_high_water >= BLK_EVQ && L.c.queue_high_water <= BLK_EVQ + BLK_RSQ + BLK_CMDQ + BLK_S_COUNT + 1,
          "%u", L.c.queue_high_water);
    lk_ev(BLK_EV_CONGEST, 1, 0, 0); lk_run(1000, 10);

    /* notification failures */
    st = fake_window(9, 1); M.notify_busy_left = 3; uint32_t ret = L.c.tx_retries; blk_offer_inference(&L, &st, g_now); lk_run(300, 10);
    CHECK("busy_stack_retried", L.c.tx_retries == ret + 3 && L.c.messages_aborted == 0, "retries %u aborted %u", L.c.tx_retries - ret, L.c.messages_aborted);
    st = fake_window(10, 1); M.notify_busy_left = 100; blk_offer_inference(&L, &st, g_now); lk_run(300, 10);
    CHECK("persistent_busy_aborts_message", L.c.messages_aborted == 1 && L.c.tx_failures == 1, "aborted %u", L.c.messages_aborted);
    M.notify_busy_left = 0; M.notify_rc = -1; st = fake_window(11, 1); blk_offer_inference(&L, &st, g_now); lk_run(100, 10);
    CHECK("stack_error_aborts_message", L.c.messages_aborted == 2 && L.c.tx_failures == 2, "aborted %u", L.c.messages_aborted);
    M.notify_rc = 0;

    /* inbox bounds and per-pass event limit */
    lk_setup(1);
    for (int i = 0; i < BLK_INBOX + 4; i++) lk_ev(BLK_EV_MTU, 9, 23, 0);
    CHECK("inbox_bounded_overflow_counted", L.in_n == BLK_INBOX && L.c.inbox_overflows == 4, "n %d ovf %u", L.in_n, L.c.inbox_overflows);
    g_now += 1; blk_service(&L, g_now);
    CHECK("events_per_pass_bounded", L.in_n == BLK_INBOX - BLK_EVENTS_PER_PASS, "left %d", L.in_n);

    /* second client, disconnect mid-message, reconnect with fresh state and gap accounting */
    lk_setup(1); lk_run(10, 10); blk_set_info(&L, (const uint8_t *)"\x01\x00", 2, g_now); lk_active(1); lk_run(300, 10);
    lk_ev(BLK_EV_CONNECT, 2, 0, 0); lk_run(10, 10);
    CHECK("second_client_refused", M.disconnects == 1 && M.last_disc_conn == 2 && L.conn == 1 && L.c.second_client_rejections == 1 && L.session_active,
          "disc %d conn %d", M.disconnects, L.conn);
    lk_ev(BLK_EV_AUTH, 2, BLK_AUTH_SC, 0); lk_ev(BLK_EV_AUTH, BLK_CONN_UNKNOWN, BLK_AUTH_BOND, 1); lk_run(10, 10);
    CHECK("other_connection_pairing_failure_does_not_touch_session", M.disconnects == 1 && L.session_active && L.encrypted && L.bonded &&
          L.c.security_failures == 0, "disc %d fail %u", M.disconnects, L.c.security_failures);
    lk_ev(BLK_EV_DISCONNECT, 2, 0, 0); lk_run(10, 10);
    CHECK("refused_client_disconnect_does_not_end_session", L.session_active, "ended");
    M.auto_conf = 0; st = fake_window(12, 1); blk_offer_inference(&L, &st, g_now); g_now += 1; blk_service(&L, g_now);
    CHECK("message_in_flight_before_disconnect", L.cur_active, "not in flight");
    uint32_t unauth0 = L.c.unauthorized_requests;
    lk_cmd(BLP_CMD_GET_STATUS, 1); lk_ev(BLK_EV_DISCONNECT, 1, 0x13, 0); g_now += 1; blk_service(&L, g_now);
    CHECK("disconnect_aborts_in_flight_and_clears_session", !L.cur_active && !L.session_active && L.ev_n == 0 && L.rs_n == 0 && L.cq_n == 0 &&
          !L.rx.active && M.clears == 1 && L.c.messages_aborted == 1, "cur %d cq %d", L.cur_active, L.cq_n);
    M.auto_conf = 1;
    for (int i = 0; i < 3; i++) { st = fake_window(13 + (uint32_t)i, 1); blk_offer_inference(&L, &st, g_now); }
    blk_offer_event(&L, &ev, g_now); blk_offer_event(&L, &ev, g_now);
    lk_run(2000, 10);
    CHECK("advertising_restarts_after_disconnect", M.adv_calls == 2 && L.state == BLK_ADVERTISING, "adv %d", M.adv_calls);
    int m0 = M.msgs; blp_reasm_reset(&M.cr);
    lk_active(1); lk_run(300, 10);
    CHECK("reconnect_new_session_seq_restarts", M.sess_id == 2 && M.types[m0] == BLP_T_SESSION_START && M.seqs[m0] == 0 && L.c.reconnects == 1,
          "id %u seq %u", M.sess_id, M.seqs[m0]);
    CHECK("reconnect_reports_data_gap", M.sess_ev_missed == 2 && M.sess_inf_missed == 3 && M.sess_disc_ms >= 2000 && M.sess_disc_ms < 3000,
          "ev %u inf %u disc %u", M.sess_ev_missed, M.sess_inf_missed, M.sess_disc_ms);
    int stale_after = 0, inf_snap = 0;
    for (int i = m0; i < M.msgs; i++) if (M.types[i] == BLP_T_INFERENCE) { inf_snap++; if (!(M.flags[i] & BLP_F_SNAPSHOT)) stale_after++; }
    CHECK("reconnect_sends_only_latest_snapshot_no_replay", inf_snap == 1 && stale_after == 0, "inference %d unflagged %d", inf_snap, stale_after);
    CHECK("pending_command_dropped_by_disconnect_not_executed", M.nresp == 0 && L.c.unauthorized_requests == unauth0, "responses %d unauth %u",
          M.nresp, L.c.unauthorized_requests - unauth0);

    /* events queued but not delivered when a session ends are reported as missed by the next session */
    lk_ev(BLK_EV_CONGEST, 1, 0, 1); lk_run(10, 10);
    for (int i = 0; i < 3; i++) blk_offer_event(&L, &ev, g_now);
    lk_ev(BLK_EV_SUBSCRIBE, 1, 0, 0); lk_run(20, 10); lk_ev(BLK_EV_CONGEST, 1, 0, 0);
    int ev0 = M.nev; lk_ev(BLK_EV_SUBSCRIBE, 1, 1, 0); lk_run(300, 10);
    CHECK("undelivered_events_reported_as_missed", M.sess_ev_missed == 3 && M.nev == ev0, "missed %u delivered %d", M.sess_ev_missed, M.nev - ev0);

    /* rapid reconnects */
    for (int k = 0; k < 20; k++) { lk_ev(BLK_EV_DISCONNECT, 1, 0, 0); lk_run(20, 10); lk_active(1); lk_run(20, 10); }
    CHECK("rapid_reconnects_bounded_state", L.session_active && L.session_id == 23 && L.ev_n <= BLK_EVQ && L.c.connections == 22, "id %u conn %u",
          L.session_id, L.c.connections);

    /* pairing window */
    lk_setup(1);
    CHECK("pairing_closed_by_default", !L.pairing_allowed, "open");
    blk_open_pairing_window(&L, g_now); lk_run(BLK_PAIRING_WINDOW_MS - 100, 50);
    int open_mid = L.pairing_allowed; lk_run(200, 50);
    CHECK("pairing_window_opens_and_closes", open_mid && !L.pairing_allowed, "mid %d end %d", open_mid, L.pairing_allowed);
    lk_ev(BLK_EV_PAIRING_REJECTED, 0, 0, 0); lk_run(10, 10);
    CHECK("pairing_rejection_counted", L.c.security_failures == 1 && L.c.unauthorized_requests == 1, "%u", L.c.security_failures);

    test_link_sustained_load();
}

/* ================================================================== commands */
static void test_commands(void) {
    uint8_t res = 0xEE, det = 0;
    lk_setup(1); lk_run(10, 10); lk_ev(BLK_EV_CONNECT, 1, 0, 0); lk_run(10, 10);
    { uint8_t m[64], f[64]; uint16_t n = blp_command_build(m, sizeof m, BLP_CMD_GET_STATUS, 5, 0); uint16_t fl = blp_frag_build(f, m, n, 1, 0, 23);
      blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = (uint8_t)fl; memcpy(e.data, f, fl); blk_post(&L, &e); }
    lk_run(50, 10);
    CHECK("unencrypted_write_ignored", L.c.unauthorized_requests == 1 && L.cq_n == 0 && L.c.rx_messages == 0, "unauth %u", L.c.unauthorized_requests);

    lk_setup(1); lk_run(10, 10); blk_set_info(&L, (const uint8_t *)"\x01\x00", 2, g_now); lk_active(1); lk_run(300, 10);
    int info0 = count_type(BLP_T_DEVICE_INFO), diag0 = count_type(BLP_T_COMM_DIAG);
    lk_cmd(BLP_CMD_GET_DEVICE_INFO, 10); lk_run(300, 10);
    CHECK("query_device_info", last_resp_for(10, &res, NULL) && res == BLP_RES_OK && count_type(BLP_T_DEVICE_INFO) == info0 + 1, "res %d", res);
    lk_cmd(BLP_CMD_GET_COMM_DIAG, 11); lk_run(300, 10);
    CHECK("query_comm_diag", last_resp_for(11, &res, NULL) && res == BLP_RES_OK && count_type(BLP_T_COMM_DIAG) == diag0 + 1, "res %d", res);
    L.want_status = 0; lk_cmd(BLP_CMD_GET_STATUS, 12); lk_run(300, 10);
    CHECK("query_status_requests_fresh_status", last_resp_for(12, &res, NULL) && res == BLP_RES_OK && blk_wants_status(&L), "res %d", res);
    lk_run(1000, 10);
    lk_cmd(0x7F, 13); lk_run(300, 10);
    CHECK("unknown_command_unsupported", last_resp_for(13, &res, NULL) && res == BLP_RES_UNSUPPORTED_COMMAND, "res %d", res);
    int all_prohibited = 1;
    for (int c = BLP_CMD_PROHIBITED_FIRST; c <= BLP_CMD_PROHIBITED_LAST; c++) {
        lk_cmd((uint8_t)c, (uint16_t)(100 + c)); lk_run(300, 10);
        if (!last_resp_for((uint16_t)(100 + c), &res, NULL) || res != BLP_RES_PROHIBITED) all_prohibited = 0;
    }
    CHECK("every_prohibited_command_refused", all_prohibited, "res %d", res);
    CHECK("no_prohibited_command_reaches_executor", M.exec_calls == 0, "calls %d", M.exec_calls);
    int never_exec = 1;
    for (int c = 0; c < 256; c++) {
        if (blp_cmd_is_state_changing((uint8_t)c)) continue;
        lk_cmd((uint8_t)c, (uint16_t)(2000 + c)); lk_run(300, 10);
    }
    if (M.exec_calls) never_exec = 0;
    CHECK("no_command_code_except_the_two_state_commands_reaches_executor", never_exec, "calls %d", M.exec_calls);
    CHECK("no_actuator_command_exists", !blp_cmd_is_state_changing(BLP_CMD_P_ACTUATOR_ON) && blp_cmd_is_prohibited(BLP_CMD_P_ACTUATOR_ON) &&
          blp_cmd_is_prohibited(BLP_CMD_P_CLEAR_LATCH) && blp_cmd_is_prohibited(BLP_CMD_P_BYPASS_POWER), "classes");

    /* state-changing commands: configuration, pairing strength, rate, execution through the path */
    lk_cmd(BLP_CMD_RECALIBRATE, 20); lk_run(300, 10);
    CHECK("state_command_disabled_by_default", last_resp_for(20, &res, NULL) && res == BLP_RES_DISABLED_IN_CONFIGURATION && M.exec_calls == 0, "res %d", res);
    L.state_commands_enabled = 1;
    lk_cmd(BLP_CMD_DISMISS_ALERT, 21); lk_run(300, 10);
    CHECK("state_command_refused_without_mitm", last_resp_for(21, &res, NULL) && res == BLP_RES_REQUIRES_AUTHENTICATED_PAIRING && M.exec_calls == 0, "res %d", res);
    L.mitm = 1; M.exec_result = BLP_RES_REFUSED_STATE; M.exec_detail = 3;
    lk_cmd(BLP_CMD_RECALIBRATE, 22); lk_run(300, 10);
    CHECK("state_command_executed_through_path_with_its_result", last_resp_for(22, &res, &det) && res == BLP_RES_REFUSED_STATE && det == 3 && M.exec_calls == 1,
          "res %d det %d calls %d", res, det, M.exec_calls);
    lk_cmd(BLP_CMD_DISMISS_ALERT, 23); lk_run(300, 10);
    CHECK("state_commands_rate_limited", last_resp_for(23, &res, NULL) && res == BLP_RES_RATE_LIMITED && M.exec_calls == 1, "res %d", res);
    lk_cmd(BLP_CMD_RECALIBRATE, 22); lk_run(300, 10);
    CHECK("duplicate_request_not_reexecuted", last_resp_for(22, &res, &det) && res == BLP_RES_DUPLICATE && det == BLP_RES_REFUSED_STATE && M.exec_calls == 1,
          "res %d calls %d", res, M.exec_calls);
    lk_run(BLK_STATE_CMD_MIN_MS, 50); M.exec_result = BLP_RES_OK;
    lk_cmd(BLP_CMD_DISMISS_ALERT, 24); lk_run(300, 10);
    CHECK("state_command_after_interval_executed", last_resp_for(24, &res, NULL) && res == BLP_RES_OK && M.exec_calls == 2, "res %d", res);
    L.state_commands_enabled = 0; L.mitm = 0;

    /* rate limiting of all commands */
    lk_run(2000, 10);
    uint32_t dq0 = L.c.dropped_queue_full;
    for (int i = 0; i < 10; i++) lk_cmd(BLP_CMD_GET_COMM_DIAG, (uint16_t)(300 + i));
    for (int i = 0; i < 40; i++) { g_now += 1; blk_service(&L, g_now); }
    lk_run(500, 10);
    int okc = 0, limited = 0, busy = 0, missing = 0, exec_unanswered = 0;
    for (int i = 0; i < 10; i++) {
        if (last_resp_for((uint16_t)(300 + i), &res, NULL)) { if (res == BLP_RES_OK) okc++; else if (res == BLP_RES_RATE_LIMITED) limited++; else if (res == BLP_RES_BUSY) busy++; }
        else missing++;
    }
    for (int i = 0; i < BLK_CMDQ; i++) if (!last_resp_for((uint16_t)(300 + i), &res, NULL)) exec_unanswered++;   /* the queued ones */
    CHECK("command_burst_rate_limited_or_busy_never_unbounded", okc >= 1 && okc <= BLK_RATE_BURST && okc + limited <= BLK_CMDQ + BLK_CMDS_PER_PASS &&
          okc + limited + busy + missing == 10 && (uint32_t)missing == L.c.dropped_queue_full - dq0, "ok %d limited %d busy %d missing %d", okc, limited, busy, missing);
    CHECK("every_executed_command_answered", exec_unanswered == 0, "%d", exec_unanswered);
    CHECK("command_queue_bounded_busy_reported", busy >= 1 && L.cq_n <= BLK_CMDQ, "busy %d", busy);

    /* token bucket alone: commands arrive one per pass (queue never full) faster than the refill */
    lk_run(2000, 10);
    for (int i = 0; i < 8; i++) { lk_cmd(BLP_CMD_GET_COMM_DIAG, (uint16_t)(400 + i)); g_now += 2; blk_service(&L, g_now); }
    lk_run(500, 10);
    okc = 0; limited = 0;
    for (int i = 0; i < 8; i++) if (last_resp_for((uint16_t)(400 + i), &res, NULL)) { if (res == BLP_RES_OK) okc++; else if (res == BLP_RES_RATE_LIMITED) limited++; }
    CHECK("command_rate_limited_at_burst", okc == BLK_RATE_BURST && limited == 8 - BLK_RATE_BURST, "ok %d limited %d", okc, limited);

    /* malformed and version */
    lk_run(2000, 10);
    { uint8_t m[64], f[64]; uint8_t b[3] = { BLP_CMD_GET_STATUS, 40, 0 };
      uint16_t n = blp_msg_build(m, sizeof m, BLP_T_COMMAND, 0, 0, b, 3); m[0] = 2;
      uint16_t c = blp_crc16(m, (uint32_t)n - 2u); m[n - 2] = (uint8_t)c; m[n - 1] = (uint8_t)(c >> 8);
      uint16_t cnt = blp_frag_count(n, L.mtu);
      for (uint16_t i = 0; i < cnt; i++) { uint16_t fl = blp_frag_build(f, m, n, 4040, i, L.mtu);
        blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = (uint8_t)fl; memcpy(e.data, f, fl); blk_post(&L, &e); } }
    lk_run(300, 10);
    CHECK("unsupported_version_answered", last_resp_for(40, &res, NULL) && res == BLP_RES_UNSUPPORTED_VERSION, "res %d", res);
    { uint8_t m[64], f[64]; uint8_t b[3] = { BLP_CMD_GET_STATUS, 41, 0 };
      uint16_t n = blp_msg_build(m, sizeof m, BLP_T_COMMAND, 0, 0, b, 3); m[n - 1] ^= 0x55;
      uint16_t cnt = blp_frag_count(n, L.mtu);
      for (uint16_t i = 0; i < cnt; i++) { uint16_t fl = blp_frag_build(f, m, n, 4041, i, L.mtu);
        blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = (uint8_t)fl; memcpy(e.data, f, fl); blk_post(&L, &e); } }
    lk_run(300, 10);
    /* a frame failing its CRC is answered MALFORMED with request_id 0xFFFF: its own request_id cannot be trusted */
    CHECK("corrupted_command_malformed_with_untrusted_id", !last_resp_for(41, &res, NULL) && last_resp_for(0xFFFF, &res, NULL) && res == BLP_RES_MALFORMED,
          "res %d", res);
    uint32_t pe = L.c.protocol_errors;
    { blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = 20; e.flag = 1; blk_post(&L, &e); }
    lk_run(20, 10);
    CHECK("oversized_or_long_write_rejected", L.c.protocol_errors == pe + 1, "%u", L.c.protocol_errors - pe);
    { uint8_t big[60]; memset(big, 0, sizeof big); big[2] = 0; big[3] = 2; big[4] = 1; big[5] = 0; big[6] = BLP_T_COMMAND; big[8] = 40; big[9] = 0;
      blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = 20; memcpy(e.data, big, 20); blk_post(&L, &e); }
    lk_run(20, 10);
    CHECK("command_longer_than_buffer_never_reassembled", L.rx.errors[BLP_E_OVERSIZE] == 1 && L.c.protocol_errors == pe + 2, "oversize %u", L.rx.errors[BLP_E_OVERSIZE]);
    { uint8_t m[64], f[20]; uint16_t n = blp_command_build(m, sizeof m, BLP_CMD_GET_STATUS, 42, 0);   /* first of two fragments only */
      f[0] = 0x92; f[1] = 0x10; f[2] = 0; f[3] = 2; memcpy(f + 4, m, 12); (void)n;
      blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = 16; memcpy(e.data, f, 16); blk_post(&L, &e); }
    lk_run(BLP_REASM_TIMEOUT_MS + 100, 10);
    CHECK("partial_command_times_out", L.c.reasm_timeouts >= 1 && !L.rx.active && !last_resp_for(42, &res, NULL), "timeouts %u", L.c.reasm_timeouts);

    /* replay across sessions: the duplicate cache is per session (the link-layer encryption protects old frames) */
    lk_ev(BLK_EV_DISCONNECT, 1, 0, 0); lk_run(100, 10); blp_reasm_reset(&M.cr); lk_active(1); lk_run(500, 10);
    lk_cmd(BLP_CMD_GET_COMM_DIAG, 11); lk_run(300, 10);
    CHECK("request_ids_scoped_to_session", last_resp_for(11, &res, NULL) && res == BLP_RES_OK, "res %d", res);
}

/* ================================================================== integration with the production managers */
typedef struct {
    inference_pipeline ip; ip_ppg_status ps; reliability_manager rm; alert_manager am;
    long n_bvp, n_eda; int64_t t_us; uint32_t ms0;
    double hr, eda_level, scr_every, scr_amp; int bvp_ok, eda_ok, flat_bvp;
    auralis_inference_status last; int got, cmd; long cmd_steps;
} sim;
static double pulse_shape(double t, double hr) {
    double ph = fmod(t * hr / 60.0, 1.0), d = ph - 0.2;
    return ph < 0.2 ? exp(-0.5 * (d / 0.06) * (d / 0.06)) : exp(-0.5 * (d / 0.2) * (d / 0.2));
}
static uint32_t sm_now(const sim *s) { return s->ms0 + (uint32_t)(s->t_us / 1000); }
static void sm_init(sim *s) {
    memset(s, 0, sizeof *s);
    ip_config c; ip_default_config(&c); c.imu_present = 1; ip_init(&s->ip, &c);
    s->ps.clock_locked = 1; s->ps.rate_plausible = 1; s->ps.rate_hz = 64.0f;
    s->ps.last_contact_loss_us = s->ps.last_saturation_us = s->ps.last_discontinuity_us = INT64_MIN;
    s->hr = 66; s->eda_level = 2.0; s->scr_every = 30; s->scr_amp = 0.05; s->bvp_ok = 1; s->eda_ok = 1; s->ms0 = 1000;
    rel_init(&s->rm, REL_RESET_POWER_ON, 0, 1, s->ms0); am_init(&s->am, NULL, 1, 0, s->ms0);
}
/* one 250 ms period; the link is serviced in the same "loop pass" exactly as in the sketch (bleService last) */
static int sm_step(sim *s, ble_link *l, blr_watch *wt) {
    for (int k = 0; k < 16; k++) {
        double t = s->n_bvp / 64.0; int64_t tb = (int64_t)s->n_bvp * PPG_FE_GRID_US;
        if (s->bvp_ok) { ppg_out_sample o; o.t_us = tb; o.flags = 0;
            o.value = s->flat_bvp ? (float)(2.0 * nrand()) : (float)(300.0 * pulse_shape(t, s->hr) + 2.0 * nrand()); ip_push_bvp(&s->ip, &o); }
        else { s->ps.last_contact_loss_us = tb; ip_note_ppg_invalid(&s->ip); }
        s->n_bvp++;
    }
    for (int k = 0; k < 8; k++) ip_push_motion(&s->ip, (float)(1.0 + 0.01 * nrand()));
    eda_sample e; double t = s->n_eda / 4.0; double v = s->eda_level + 0.0005 * nrand();
    if (s->scr_every > 0) { double ph = fmod(t, s->scr_every); v += s->scr_amp * (1.0 - exp(-ph / 0.7)) * exp(-ph / 3.0) * 2.0; }
    e.raw_us = (float)v; e.conductance_us = s->eda_ok ? e.raw_us : NAN; e.invalid = s->eda_ok ? 0 : EDA_INVALID_NO_CONTACT;
    s->n_eda++; s->t_us = (int64_t)s->n_eda * 250000;
    uint32_t now = sm_now(s);
    s->got = ip_push_eda(&s->ip, &e, s->t_us, &s->ps, &s->last);
    rel_note_eda_sample(&s->rm, &s->ip, s->eda_ok, now);
    if (s->got) {
        rel_on_window(&s->rm, &s->ip, &s->ps, &s->last, now);
        am_context c = am_context_from(&s->rm, &s->ip); am_on_window(&s->am, &c, &s->last, now);
        if (l) blk_offer_inference(l, &s->last, now);
    }
    rel_service(&s->rm, &s->ip, &s->ps, s->t_us, now);
    am_context c = am_context_from(&s->rm, &s->ip);
    s->cmd = am_service(&s->am, &c, now); if (s->cmd) s->cmd_steps++;
    if (l) {
        g_now = now; blk_service(l, now);
        blr_event ev[BLR_WATCH_MAX]; int n = blr_watch_poll(wt, &s->rm, &s->am, 0, 0, now, ev);
        for (int i = 0; i < n; i++) blk_offer_event(l, &ev[i], now);
    }
    return s->got;
}
static void sm_run(sim *s, ble_link *l, blr_watch *wt, double sec) { long n = (long)(sec * 4); for (long i = 0; i < n; i++) sm_step(s, l, wt); }

static uint32_t g_cmd_trace[8];
static void sm_session(sim *s, ble_link *l, blr_watch *wt, int with_link_events, unsigned long seed) {
    g_rng = seed; sm_init(s); sm_step(s, l, wt); rel_set_startup_complete(&s->rm, &s->ip, sm_now(s));
    if (l && with_link_events) { lk_active(1); }
    sm_run(s, l, wt, 60 + 150);
    if (l && with_link_events) { lk_ev(BLK_EV_DISCONNECT, 1, 0, 0); }        /* disconnect during calibration */
    sm_run(s, l, wt, 160);
    g_cmd_trace[0] = (uint32_t)s->rm.state; g_cmd_trace[1] = s->rm.cal_accepted;
    s->hr = 112; s->scr_every = 5; s->scr_amp = 0.15;
    if (l && with_link_events) { lk_active(1); }
    double ran = 0;
    while (ran < 120 && s->am.state != AM_ACTIVE) { sm_step(s, l, wt); ran += 0.25; }
    g_cmd_trace[2] = (uint32_t)s->am.state;
    if (l && with_link_events) {          /* a second client while the first is connected, then the first drops during the alert */
        lk_ev(BLK_EV_CONNECT, 2, 0, 0); g_now = sm_now(s); blk_service(l, g_now); lk_ev(BLK_EV_DISCONNECT, 1, 0, 0);
    }
    sm_run(s, l, wt, 180 - ran);
    s->bvp_ok = 0; sm_run(s, l, wt, 8); s->bvp_ok = 1;
    sm_run(s, l, wt, 120);
    g_cmd_trace[3] = (uint32_t)s->cmd_steps; g_cmd_trace[4] = s->am.alerts_started; g_cmd_trace[5] = s->am.activations;
}

static void test_integration(void) {
    static sim a, b, c; static blr_watch wa, wb;
    sm_session(&a, NULL, NULL, 0, 777);
    uint32_t ref[8]; memcpy(ref, g_cmd_trace, sizeof ref);
    lk_setup(0); memset(&wa, 0, sizeof wa);
    sm_session(&b, &L, &wa, 0, 777);
    CHECK("ble_init_failure_leaves_local_behaviour_identical", memcmp(ref, g_cmd_trace, sizeof ref) == 0 && a.cmd_steps == b.cmd_steps && a.cmd_steps > 0,
          "steps %ld vs %ld", a.cmd_steps, b.cmd_steps);
    lk_setup(1); memset(&wb, 0, sizeof wb);
    sm_session(&c, &L, &wb, 1, 777);
    CHECK("connect_disconnect_and_second_client_do_not_change_local_behaviour", memcmp(ref, g_cmd_trace, sizeof ref) == 0 && a.cmd_steps == c.cmd_steps &&
          a.am.state == c.am.state && a.rm.state == c.rm.state, "steps %ld vs %ld", a.cmd_steps, c.cmd_steps);
    CHECK("calibration_completes_through_disconnect", ref[1] == 1, "accepted %u", ref[1]);
    CHECK("alert_was_active_when_link_dropped", ref[2] == AM_ACTIVE && ref[4] >= 1, "am %u", ref[2]);
    CHECK("disconnect_during_alert_no_extra_activation", a.am.activations == c.am.activations, "%u vs %u", a.am.activations, c.am.activations);
    CHECK("events_numbered_through_disconnect", L.event_seq > 5 && L.c.second_client_rejections == 1, "events %u", L.event_seq);

    /* power interlock, latched fault and withheld windows reach the client as data, never as actions */
    static sim s; static blr_watch w; lk_setup(1); memset(&w, 0, sizeof w);
    g_rng = 31; sm_init(&s); sm_step(&s, &L, &w); rel_set_startup_complete(&s.rm, &s.ip, sm_now(&s));
    lk_active(1); sm_run(&s, &L, &w, 380);
    int m0 = M.msgs, ev_m0 = M.nev;
    rel_set_power_inhibit(&s.rm, &s.ip, 1, sm_now(&s)); sm_step(&s, &L, &w); sm_run(&s, &L, &w, 2);
    int saw_power = 0, saw_faults = 0;
    (void)m0; for (int i = ev_m0; i < M.nev; i++) if (M.ev_kind[i] == BLP_EV_POWER_INTERLOCK) saw_power = 1;
    { blr_event ev[BLR_WATCH_MAX]; blr_watch w2; memset(&w2, 0, sizeof w2); blr_watch_poll(&w2, &s.rm, &s.am, 0, 0, 0, ev);
      saw_faults = (rel_faults(&s.rm) & REL_F_POWER_INTERLOCK) != 0; }
    CHECK("usb_interlock_reported_as_event_and_actuator_off", saw_power && saw_faults && !s.cmd && !s.am.commanded_on, "ev %d f %d cmd %d", saw_power, saw_faults, s.cmd);
    rel_set_power_inhibit(&s.rm, &s.ip, 0, sm_now(&s));
    s.bvp_ok = 0; auralis_inference_status wst; memset(&wst, 0, sizeof wst);
    for (int i = 0; i < 80 && !(s.got && s.last.inference != AURALIS_INFERENCE_VALID); i++) sm_step(&s, &L, &w);
    wst = s.last;
    uint8_t body[BLP_BODY_INFERENCE]; blr_inference_body(body, sizeof body, &wst, 0);
    float lg; memcpy(&lg, body + 24, 4);
    CHECK("withheld_window_transmitted_without_score", wst.inference != AURALIS_INFERENCE_VALID && isnan(lg) && body[50] == 0xFF && wst.reasons != 0,
          "inference %d", wst.inference);
}

/* ================================================================== parity output (serial JSON vs BLE bytes) */
static char g_line[DV_LINE_MAX + 8];
static void cap_sink(const char *line, void *ctx) { (void)ctx; snprintf(g_line, sizeof g_line, "%s", line); }
static void emit_bin(const char *kind, uint8_t type, uint8_t flags, uint32_t t_ms, const uint8_t *body, uint16_t n) {
    uint8_t m[BLP_MAX_MESSAGE]; char hx[2 * BLP_MAX_MESSAGE + 2];
    uint16_t ml = blp_msg_build(m, sizeof m, type, flags, t_ms, body, n); hex(m, ml, hx);
    printf("PARB %s %s\n", kind, hx);
}
static void fill_hw_pair(blr_hw_status *b, dv_hw_status *d, int variant, uint8_t power_inhibit, uint32_t interlock, const char *usb,
                         const char *bstate, long mv) {
    memset(b, 0, sizeof *b);
    if (variant == 0) {   /* DevKit inert defaults */
        b->board = "esp32_devkit"; b->hw_revision = "breadboard_v0.3"; b->pin_profile = "breadboard_schematic_v0.3";
        b->eda_topology = "fixed_divider"; b->excitation_state = "not_present"; b->excitation_fault = "none"; b->finger_status = "not_present";
        b->usb = "not_sensed"; b->battery_mv = -1; b->battery_state = "not_sensed"; b->actuator_backend = "gpio"; b->actuator_fault = "none";
        b->led_pattern = "not_configured"; b->button_events = -1;
    } else if (variant == 2) {   /* DevKit with the GPIO alert output compiled in (AURALIS_ACTUATOR_ENABLED) */
        b->board = "esp32_devkit"; b->hw_revision = "breadboard_v0.3"; b->pin_profile = "breadboard_schematic_v0.3";
        b->eda_topology = "fixed_divider"; b->excitation_state = "not_present"; b->excitation_fault = "none"; b->finger_status = "not_present";
        b->usb = "not_sensed"; b->battery_mv = -1; b->battery_state = "not_sensed"; b->actuator_backend = "gpio"; b->actuator_configured = 1;
        b->actuator_fault = "none"; b->led_pattern = "not_configured"; b->button_events = -1;
    } else {              /* P4 as built, every function confirmed (compile-only values); no battery divider fitted, so the
                             caller passes battery_state "not_fitted", battery_mv -1 and an interlock that is always held */
        b->board = "xiao_esp32c3_p4_as_built"; b->hw_revision = "perfboard_p4_as_built"; b->pin_profile = "perfboard_p4_as_built_wiring_confirmed"; b->pins_confirmed = 1;
        b->perm_eda_excitation = 1; b->perm_power_sense = 1; b->perm_status_led = 1; b->perm_motor = 1;
        b->eda_topology = "switched"; b->excitation_state = power_inhibit ? "idle" : "wrist"; b->excitation_fault = "none";
        b->excitation_selects = 3; b->excitation_discarded = 17; b->wrist_last_valid = !power_inhibit; b->finger_status = "not_permitted";
        b->power_sensed = 1; b->usb = usb; b->battery_mv = mv; b->battery_state = bstate; b->interlock_active = power_inhibit;
        b->interlock_raw = interlock; b->interlock_epoch = 2; b->actuator_backend = "pwm"; b->actuator_configured = 1; b->actuator_fault = "none";
        b->cap_trips = 1; b->led_pattern = power_inhibit ? "power_inhibit" : "ready"; b->button_events = 4;
    }
    memset(d, 0, sizeof *d);
    d->board = b->board; d->hw_revision = b->hw_revision; d->pin_profile = b->pin_profile; d->pins_confirmed = b->pins_confirmed;
    d->perm_eda_excitation = b->perm_eda_excitation; d->perm_finger_eda = b->perm_finger_eda; d->perm_power_sense = b->perm_power_sense;
    d->perm_status_led = b->perm_status_led; d->perm_motor = b->perm_motor; d->bench_only = b->bench_only;
    d->eda_topology = b->eda_topology; d->excitation_state = b->excitation_state; d->excitation_fault = b->excitation_fault;
    d->excitation_selects = b->excitation_selects; d->excitation_discarded = b->excitation_discarded; d->wrist_last_valid = b->wrist_last_valid;
    d->finger_status = b->finger_status; d->power_sensed = b->power_sensed; d->usb = b->usb; d->battery_mv = b->battery_mv;
    d->battery_state = b->battery_state; d->interlock_active = b->interlock_active; d->interlock_raw = b->interlock_raw;
    d->interlock_epoch = b->interlock_epoch; d->actuator_backend = b->actuator_backend; d->actuator_configured = b->actuator_configured;
    d->actuator_fault = b->actuator_fault; d->cap_trips = b->cap_trips; d->stale_callbacks = b->stale_callbacks;
    d->led_pattern = b->led_pattern; d->button_events = b->button_events; d->button_stuck = b->button_stuck;
}
static void emit_status_pair(sim *s, int variant, const char *usb, const char *bstate, long mv, float temp) {
    dv_out o; dv_out_init(&o, cap_sink, 0);
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 500); pw.feeds = 1234; pw.max_gap_ms[0] = 21; pw.max_gap_ms[1] = 252;
    dv_wdt_info dw = { 1, 5, "power_on" }; blr_wdt_info bw; bw.subscribed = 1; bw.timeout_s = 5; bw.reset_reason = "power_on";
    blr_hw_status bh; dv_hw_status dh;
    uint32_t il = (s->rm.power_inhibit && !strcmp(usb, "present")) ? (uint32_t)PS_R_USB_PRESENT : 0u;
    if (!strcmp(bstate, "not_fitted")) il |= PS_R_BATTERY_NOT_FITTED;
    fill_hw_pair(&bh, &dh, variant, s->rm.power_inhibit, il, usb, bstate, mv);
    long wi = s->got || s->last.window_index ? (long)s->last.window_index : -1;
    dv_emit_device_status(&o, &s->rm, &s->ip, &s->am, &pw, &dw, "normal", "live", 0, 0, wi, sm_now(s), &dh);
    printf("PARJ %s\n", g_line);
    uint8_t body[BLP_MAX_BODY]; blr_diag_meas dm; dm.skin_temp_c = temp; dm.supply_v = 3.3f;
    uint16_t n = blr_status_body(body, sizeof body, &s->rm, &s->ip, &s->am, &pw, &bw, wi, sm_now(s), &dm, &bh);
    emit_bin("status", BLP_T_DEVICE_STATUS, 0, 0u, body, n);   /* t_ms 0 as in the JSON record */
}
static void emit_tm_pair(const auralis_inference_status *st, uint32_t seq) {
    dv_out o; dv_out_init(&o, cap_sink, 0);
    dv_emit_telemetry(&o, st, "live", (uint32_t)(st->window_end_us / 1000), seq);
    printf("PARJ %s\n", g_line);
    uint8_t body[BLP_BODY_INFERENCE]; uint16_t n = blr_inference_body(body, sizeof body, st, seq);
    emit_bin("inference", BLP_T_INFERENCE, 0, (uint32_t)(st->window_end_us / 1000), body, n);
}
static void run_parity(void) {
    static sim s; g_rng = 555; sm_init(&s);
    emit_status_pair(&s, 0, "not_sensed", "not_sensed", -1, NAN);               /* boot, DevKit */
    sm_step(&s, NULL, NULL); rel_set_startup_complete(&s.rm, &s.ip, sm_now(&s));
    uint32_t seq = 0; int k = 0;
    /* monitoring states on the DevKit (the as-built P4 cannot monitor: no battery divider, interlock always held) */
    for (int i = 0; i < 4 * 700; i++) {
        if (i == 4 * 200) emit_status_pair(&s, 2, "not_sensed", "not_sensed", -1, 31.25f);  /* calibrating */
        if (i == 4 * 400) { s.hr = 112; s.scr_every = 5; s.scr_amp = 0.15; }
        if (i == 4 * 520) s.bvp_ok = 0;
        if (i == 4 * 530) s.bvp_ok = 1;
        if (sm_step(&s, NULL, NULL) && (k++ % 7 == 0 || s.last.inference != AURALIS_INFERENCE_VALID || s.last.smoothed_alert)) emit_tm_pair(&s.last, seq);
        if (s.got) seq++;
        if (i == 4 * 450) emit_status_pair(&s, 2, "not_sensed", "not_sensed", -1, 31.5f);  /* alert active */
    }
    /* as-built P4: held by the interlock in every state (USB present, and battery-only without a battery measurement) */
    rel_set_power_inhibit(&s.rm, &s.ip, 1, sm_now(&s)); sm_step(&s, NULL, NULL);
    emit_status_pair(&s, 1, "present", "not_fitted", -1, 31.5f);                /* USB present */
    rel_set_power_inhibit(&s.rm, &s.ip, 0, sm_now(&s)); rel_set_power_inhibit(&s.rm, &s.ip, 1, sm_now(&s)); sm_step(&s, NULL, NULL);
    emit_status_pair(&s, 1, "absent", "not_fitted", -1, NAN);                   /* battery only, no battery measurement */
    am_dismiss(&s.am, sm_now(&s)); sm_step(&s, NULL, NULL);
    emit_status_pair(&s, 1, "absent", "not_fitted", -1, NAN);
}

/* ================================================================== golden vectors */
static void vec(const char *name, const uint8_t *m, uint16_t n, const char *expect_json) {
    char hx[2 * BLP_MAX_MESSAGE + 2]; hex(m, n, hx);
    printf("VEC {\"name\": \"%s\", \"hex\": \"%s\", \"expect\": %s}\n", name, hx, expect_json);
}
static void run_vectors(void) {
    uint8_t body[BLP_MAX_BODY], m[BLP_MAX_MESSAGE]; uint16_t n, ml;
    /* valid inference */
    auralis_inference_status st = fake_window(41, 1); st.window_alert = 1; st.smoothed_alert = 0;
    st.diag.windows_total = 50; st.diag.windows_valid = 42; st.diag.windows_withheld = 3; st.diag.windows_not_ready = 5;
    n = blr_inference_body(body, sizeof body, &st, 41); ml = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, BLP_F_SYNTHETIC, 235000u, body, n);
    vec("inference_valid", m, ml, "{\"type\": 2, \"seq\": 41, \"window_index\": 41, \"window_end_ms\": 235000, \"inference\": \"valid\", \"reasons_raw\": 0, "
        "\"logit\": -0.75, \"threshold\": 0.25, \"hr_mean_bpm\": 71.5, \"window_alert\": true, \"smoothed_alert\": false, \"ppg_beats\": 35, "
        "\"windows_total\": 50, \"windows_valid\": 42, \"synthetic\": true}");
    /* withheld */
    st = fake_window(42, 0);
    n = blr_inference_body(body, sizeof body, &st, 42); ml = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, BLP_F_SYNTHETIC, 240000u, body, n);
    vec("inference_withheld", m, ml, "{\"type\": 2, \"seq\": 42, \"inference\": \"withheld\", \"reasons_raw\": 8, \"reasons\": [\"ppg_contact\"], "
        "\"logit\": null, \"hr_mean_bpm\": null, \"window_alert\": null, \"smoothed_alert\": null, \"ppg_beats\": null}");
    /* missing physiological fields: not ready, all features unavailable */
    memset(&st, 0, sizeof st); st.window_index = 3; st.window_end_us = 45000000; st.hr_mean_bpm = st.eda_slope_rel = st.scr_count_rel = NAN;
    st.logit = NAN; st.logit_threshold = 0.25f; st.ppg_quality = NAN; st.eda_mean_us = st.eda_range_us = st.motion_sd_g = NAN;
    st.reasons = AURALIS_R_NOT_CALIBRATED | AURALIS_R_PPG_INSUFFICIENT_DATA | AURALIS_R_EDA_INSUFFICIENT_DATA;
    n = blr_inference_body(body, sizeof body, &st, 3); ml = blp_msg_build(m, sizeof m, BLP_T_INFERENCE, BLP_F_SYNTHETIC, 45000u, body, n);
    vec("inference_missing_fields", m, ml, "{\"type\": 2, \"inference\": \"not_ready\", \"phase\": \"wait_signal\", \"reasons_raw\": 1029, "
        "\"hr_mean_bpm\": null, \"eda_slope_rel\": null, \"scr_count_rel\": null, \"ppg_rate_hz\": null, \"motion_sd_g\": null, \"logit\": null}");
    /* calibration in progress (status of a fresh pipeline under calibration) */
    static sim s; g_rng = 9; sm_init(&s); sm_step(&s, NULL, NULL); rel_set_startup_complete(&s.rm, &s.ip, sm_now(&s)); sm_run(&s, NULL, NULL, 210);
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 0);
    blr_wdt_info wd; wd.subscribed = 1; wd.timeout_s = 5; wd.reset_reason = "power_on";
    blr_diag_meas dm; dm.skin_temp_c = 31.25f; dm.supply_v = 3.3f;
    blr_hw_status hw; dv_hw_status dh; fill_hw_pair(&hw, &dh, 2, 0, 0, "not_sensed", "not_sensed", -1);
    n = blr_status_body(body, sizeof body, &s.rm, &s.ip, &s.am, &pw, &wd, (long)s.last.window_index, sm_now(&s), &dm, &hw);
    ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_STATUS, BLP_F_SYNTHETIC, sm_now(&s), body, n);
    {   char e[256]; snprintf(e, sizeof e, "{\"type\": 3, \"reliability_state\": \"calibrating\", \"calibration_valid\": false, \"progress_permille\": %d, "
                              "\"board\": \"esp32_devkit\", \"battery_mv\": null, \"skin_temp_c\": 31.25, \"interlock_active\": false}",
                              (int)blr__permille(ip_calibration_progress(&s.ip)));
        vec("status_calibrating", m, ml, e); }
    /* as-built P4 power interlock (USB present; no battery divider fitted) */
    rel_set_power_inhibit(&s.rm, &s.ip, 1, sm_now(&s)); sm_step(&s, NULL, NULL);
    fill_hw_pair(&hw, &dh, 1, 1, PS_R_USB_PRESENT | PS_R_BATTERY_NOT_FITTED, "present", "not_fitted", -1);
    n = blr_status_body(body, sizeof body, &s.rm, &s.ip, &s.am, &pw, &wd, (long)s.last.window_index, sm_now(&s), &dm, &hw);
    ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_STATUS, BLP_F_SYNTHETIC, sm_now(&s), body, n);
    vec("status_power_interlock", m, ml, "{\"type\": 3, \"interlock_active\": true, \"usb\": \"present\", \"interlock\": [\"usb_present\", \"battery_not_fitted\"], "
        "\"board\": \"xiao_esp32c3_p4_as_built\", \"faults_include\": \"power_interlock\", \"actuator_commanded\": false, \"inhibit_include\": \"power_interlock\"}");
    /* as-built P4 on battery only: still held, because no battery measurement exists (never a substitute voltage) */
    fill_hw_pair(&hw, &dh, 1, 1, PS_R_BATTERY_NOT_FITTED, "absent", "not_fitted", -1);
    n = blr_status_body(body, sizeof body, &s.rm, &s.ip, &s.am, &pw, &wd, (long)s.last.window_index, sm_now(&s), &dm, &hw);
    ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_STATUS, BLP_F_SYNTHETIC, sm_now(&s), body, n);
    vec("status_battery_not_fitted", m, ml, "{\"type\": 3, \"interlock_active\": true, \"usb\": \"absent\", \"interlock\": [\"battery_not_fitted\"], "
        "\"battery_state\": \"not_fitted\", \"battery_mv\": null, \"board\": \"xiao_esp32c3_p4_as_built\", \"faults_include\": \"power_interlock\", "
        "\"actuator_commanded\": false}");
    /* device faults: latched + sensor fault */
    static reliability_manager rm; static inference_pipeline ip; static alert_manager am;
    ip_config c; ip_default_config(&c); ip_init(&ip, &c);
    rel_init(&rm, REL_RESET_ABNORMAL, 3, 1, 0); rsh_fault(&rm.ppg, 0); am_init(&am, NULL, 0, 0, 0);
    { am_context ac = am_context_from(&rm, &ip); am_service(&am, &ac, 0); }
    fill_hw_pair(&hw, &dh, 0, 0, 0, "not_sensed", "not_sensed", -1); wd.reset_reason = "task_wdt"; dm.skin_temp_c = NAN;
    n = blr_status_body(body, sizeof body, &rm, &ip, &am, &pw, &wd, -1, 0, &dm, &hw);
    ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_STATUS, BLP_F_SYNTHETIC, 0, body, n);
    vec("status_faults_latched", m, ml, "{\"type\": 3, \"latched\": true, \"reset_reason\": \"task_wdt\", \"faults_include\": \"repeated_reset_latched\", "
        "\"ppg_status\": \"not_present\", \"window_index\": null, \"skin_temp_c\": null, \"battery_mv\": null, \"board\": \"esp32_devkit\"}");
    /* maximum-size status record */
    memset(&rm, 0xFF, sizeof rm); rm.state = REL_CALIBRATION_REJECTED; rm.last_cal_outcome = REL_CAL_OUTCOME_INTERRUPTED; rm.last_invalidation = REL_INV_PROLONGED_EDA_LOSS;
    rm.reset_class = REL_RESET_ABNORMAL; rm.state_since_ms = 0; rm.ppg.awaiting_data = 0; rm.eda.needs_attention = 1;
    memset(&am, 0xFF, sizeof am); am.state = AM_COOLDOWN; am.inhibit = (1u << AM_I_COUNT) - 1u; am.cooldown_start_ms = 0; am.cfg.cooldown_ms = 0xFFFFFFFFu;
    memset(&pw, 0xFF, sizeof pw); wd.timeout_s = 32767; wd.reset_reason = "not_applicable";
    fill_hw_pair(&hw, &dh, 1, 1, (1u << PS_R_COUNT) - 1u, "unknown", "recovering", 65534);
    hw.excitation_selects = hw.excitation_discarded = hw.interlock_epoch = hw.cap_trips = hw.stale_callbacks = 0xFFFFFFFFu; hw.button_events = 2147483647L;
    n = blr_status_body(body, sizeof body, &rm, &ip, &am, &pw, &wd, 2147483647L, 1u, &dm, &hw);
    ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_STATUS, BLP_F_SYNTHETIC, 0xFFFFFFFFu, body, n);
    {   char e[160]; snprintf(e, sizeof e, "{\"type\": 3, \"message_bytes\": %d, \"fragments_at_mtu_23\": %d, \"alert_state\": \"cooldown\"}", ml, blp_frag_count(ml, 23));
        vec("status_maximum_size", m, ml, e); }
    /* alert transitions and generic events */
    blr_event ev; ev.kind = BLP_EV_ALERT_STATE; ev.a = AM_IDLE; ev.b = AM_ACTIVE; ev.detail = 0; ev.t_ms = 600000;
    n = blr_event_body(body, sizeof body, 17, &ev); ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, BLP_F_SYNTHETIC, 600001u, body, n);
    vec("event_alert_activated", m, ml, "{\"type\": 4, \"event_seq\": 17, \"kind\": \"alert_state\", \"from\": \"idle\", \"to\": \"active\", \"event_t_ms\": 600000}");
    ev.kind = BLP_EV_BUTTON; ev.a = 1; ev.b = 0; ev.detail = 9; ev.t_ms = 610000;
    n = blr_event_body(body, sizeof body, 18, &ev); ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, BLP_F_SYNTHETIC, 610002u, body, n);
    vec("event_button_press", m, ml, "{\"type\": 4, \"event_seq\": 18, \"kind\": \"button\", \"press\": true, \"button_seq\": 9}");
    ev.kind = BLP_EV_FAULTS; ev.a = 0; ev.b = 0; ev.detail = (0u << 16) | REL_F_POWER_INTERLOCK; ev.t_ms = 620000;
    n = blr_event_body(body, sizeof body, 19, &ev); ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, BLP_F_SYNTHETIC, 620000u, body, n);
    vec("event_faults_power_interlock", m, ml, "{\"type\": 4, \"event_seq\": 19, \"kind\": \"faults\", \"raised\": [\"power_interlock\"], \"cleared\": []}");
    /* command and response */
    ml = blp_command_build(m, sizeof m, BLP_CMD_GET_STATUS, 0x0102, 5000u);
    vec("command_get_status", m, ml, "{\"type\": 64, \"cmd\": \"get_status\", \"request_id\": 258}");
    ml = blp_command_build(m, sizeof m, BLP_CMD_P_ACTUATOR_ON, 7, 5001u);
    vec("command_prohibited_actuator_on", m, ml, "{\"type\": 64, \"cmd\": \"prohibited_actuator_on\", \"request_id\": 7}");
    n = blp_response_body(body, 7, BLP_CMD_P_ACTUATOR_ON, BLP_RES_PROHIBITED, 0, REL_MONITORING_READY, AM_IDLE);
    ml = blp_msg_build(m, sizeof m, BLP_T_CMD_RESPONSE, BLP_F_SYNTHETIC, 5003u, body, n);
    vec("response_prohibited", m, ml, "{\"type\": 7, \"request_id\": 7, \"result\": \"prohibited\", \"reliability_state\": \"monitoring_ready\", \"alert_state\": \"idle\"}");
    n = blp_response_body(body, 0x0102, BLP_CMD_GET_STATUS, BLP_RES_OK, 0, REL_MONITORING_READY, AM_IDLE);
    ml = blp_msg_build(m, sizeof m, BLP_T_CMD_RESPONSE, BLP_F_SYNTHETIC, 5004u, body, n);
    vec("response_ok", m, ml, "{\"type\": 7, \"request_id\": 258, \"result\": \"ok\"}");
    /* session start, comm diag */
    lk_setup(1); lk_run(10, 10); L.synthetic = 1; lk_active(3); lk_run(100, 10);
    {   uint8_t b2[BLP_BODY_SESSION_START]; blp_wr w; blp_wr_init(&w, b2, sizeof b2);
        blp_u16(&w, 4); blp_u8(&w, 0); blp_u8(&w, 0); blp_u32(&w, 0); blp_u32(&w, 120); blp_u32(&w, 96); blp_u32(&w, 45000); blp_u32(&w, 9); blp_u32(&w, 9);
        ml = blp_msg_build(m, sizeof m, BLP_T_SESSION_START, BLP_F_SYNTHETIC, 700000u, b2, w.n);
        vec("session_start_after_gap", m, ml, "{\"type\": 6, \"session_id\": 4, \"first_session\": false, \"next_event_seq\": 120, \"next_inference_seq\": 96, "
            "\"disconnected_ms\": 45000, \"events_missed\": 9, \"inference_missed\": 9}"); }
    n = blk_diag_body(&L, body, sizeof body); ml = blp_msg_build(m, sizeof m, BLP_T_COMM_DIAG, BLP_F_SYNTHETIC, 700100u, body, n);
    {   char e[200]; snprintf(e, sizeof e, "{\"type\": 5, \"state\": \"active\", \"mtu\": 23, \"encrypted\": true, \"connections\": 1, \"messages_sent\": %u}", L.c.messages_sent);
        vec("comm_diag_active", m, ml, e); }
    /* device info */
    blr_device_info di; memset(&di, 0, sizeof di);
    di.security_level = BLP_SEC_LESC_JUST_WORKS_BONDED; di.capabilities = BLP_CAP_INFERENCE | BLP_CAP_DEVICE_STATUS | BLP_CAP_EVENTS | BLP_CAP_CMD_QUERY;
    di.source_digest32 = 0x2dc81df1u; di.model_digest = 0x12345678u; di.boot_id = 0xCAFEF00Du; di.reset_reason = "power_on";
    di.board = "xiao_esp32c3"; di.hw_revision = "generic"; di.pin_profile = "compile_test"; di.fw_name = "auralis_model_d"; di.fw_version = "0.7.0";
    di.model_config = "D"; di.feature_spec = "stepc-1"; di.window_s = 30; di.step_s = 5; di.status_period_s = 10; di.diag_period_s = 30; di.cal_duration_s = 300;
    n = blr_info_body(body, sizeof body, &di); ml = blp_msg_build(m, sizeof m, BLP_T_DEVICE_INFO, BLP_F_SYNTHETIC, 1500u, body, n);
    vec("device_info", m, ml, "{\"type\": 1, \"protocol\": \"1.3\", \"board\": \"xiao_esp32c3\", \"fw_version\": \"0.7.0\", \"model_config\": \"D\", "
        "\"window_s\": 30, \"step_s\": 5, \"capabilities_include\": \"inference\", \"cmd_recalibrate\": false}");
    /* unknown / unsupported protocol data */
    uint8_t b0[4] = { 1, 2, 3, 4 };
    ml = blp_msg_build(m, sizeof m, 0x3E, 0, 1u, b0, 4);
    vec("unknown_message_type", m, ml, "{\"error\": \"unknown_type\", \"type\": 62}");
    ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 1u, b0, 4); m[0] = 2;
    { uint16_t cc = blp_crc16(m, (uint32_t)ml - 2u); m[ml - 2] = (uint8_t)cc; m[ml - 1] = (uint8_t)(cc >> 8); }
    vec("unsupported_major_version", m, ml, "{\"error\": \"unsupported_version\"}");
    ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 1u, b0, 4);
    vec("event_body_too_short", m, ml, "{\"error\": \"body_short\"}");
    ml = blp_msg_build(m, sizeof m, BLP_T_EVENT, 0, 1u, body, 16); m[ml - 1] ^= 1;
    vec("crc_mismatch", m, ml, "{\"error\": \"crc\"}");
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    int all = !strcmp(g, "all");
    if (!strcmp(g, "vectors")) { run_vectors(); return 0; }
    if (!strcmp(g, "parity")) { run_parity(); return 0; }
    if (all || !strcmp(g, "protocol")) test_protocol();
    if (all || !strcmp(g, "fragment")) test_fragment();
    if (all || !strcmp(g, "fuzz")) test_fuzz();
    if (all || !strcmp(g, "link")) test_link();
    if (all || !strcmp(g, "commands")) test_commands();
    if (all || !strcmp(g, "integration")) test_integration();
    printf("INFO ble_tests passed %d failed %d link_struct_bytes %u\n", g_pass, g_fail, (unsigned)sizeof(ble_link));
    return g_fail > 100 ? 100 : g_fail;
}
