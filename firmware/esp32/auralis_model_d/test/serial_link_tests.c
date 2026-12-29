/*
 * serial_link_tests.c - host tests of the USB bench link: the line codec (serial_link_codec.h) and the wired mode of
 * the link layer (ble_link.h `wired`), driven the way serial_link_esp32.h drives them: every fragment the link hands
 * to the transport becomes one "AURL F <hex>" line, which is decoded again here and reassembled with the protocol's
 * own reassembler, as the gateway does.
 *
 * Software evidence only: the USB CDC port, its timing and the ESP32 are not exercised (physical steps: the bench
 * procedure in documentation/setup-guides/usb-bench-link.md).
 *
 *   usage: serial_link_tests            output: "PASS <name>" / "FAIL <name>: <detail>"; exit code = failures
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../ble_link.h"
#include "../serial_link_codec.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)

/* ------------------------------------------------------------------ the transport, as serial_link_esp32.h */
static ble_link L;
static uint32_t g_now = 1000;
static struct {
    char line[SLK_LINE_MAX + 1];
    int lines, bad_lines, msgs, disconnects;
    uint8_t types[256], flags[256];
    uint8_t cbuf[BLP_MAX_MESSAGE]; blp_reasm cr;
    uint8_t diag_encrypted, diag_seen;
    uint16_t max_fragment;
    int refuse;                                   /* >0: the next writes report "busy" */
} T;

static void on_message(const uint8_t *m, uint16_t len) {
    blp_msg h;
    if (blp_msg_parse(m, len, &h) != BLP_OK) { T.bad_lines++; return; }
    if (T.msgs < 256) { T.types[T.msgs] = h.type; T.flags[T.msgs] = h.flags; }
    T.msgs++;
    if (h.type == BLP_T_COMM_DIAG && h.body_len > 4) { T.diag_seen = 1; T.diag_encrypted = h.body[4]; }
}
static int t_notify(void *c, uint16_t conn, const uint8_t *d, uint16_t n) {
    (void)c;
    if (T.refuse > 0) { T.refuse--; return 1; }
    size_t len = slk_format(T.line, sizeof T.line, 'F', d, n);
    if (!len) return -1;
    T.lines++;
    if (n > T.max_fragment) T.max_fragment = n;
    /* the gateway side: "AURL F <hex>" -> bytes -> reassembly */
    uint8_t frag[SLK_FRAGMENT_MAX];
    if (strncmp(T.line, "AURL F ", 7) != 0 || T.line[len - 1] != '\n') { T.bad_lines++; return 0; }
    int fl = slk_unhex(T.line + 7, len - 8, frag, sizeof frag);
    if (fl != (int)n || memcmp(frag, d, n) != 0) { T.bad_lines++; return 0; }
    int done = 0; uint16_t ml = 0;
    if (blp_reasm_push(&T.cr, frag, (uint16_t)fl, g_now, &done, &ml) == BLP_OK && done) on_message(T.cbuf, ml);
    blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_TX_DONE; e.conn = conn; e.flag = 1; blk_post(&L, &e);
    return 0;
}
static int t_disc(void *c, uint16_t conn) { (void)c; (void)conn; T.disconnects++; return 0; }
static int t_adv(void *c) { (void)c; return 0; }

static void ev(uint8_t kind, uint16_t conn, uint16_t value, uint8_t flag) {
    blk_event e; memset(&e, 0, sizeof e); e.kind = kind; e.conn = conn; e.value = value; e.flag = flag; blk_post(&L, &e);
}
static void run(uint32_t ms, uint32_t step) { for (uint32_t t = 0; t < ms; t += step) { g_now += step; blk_service(&L, g_now); } }
static void setup(int wired) {
    memset(&T, 0, sizeof T); g_now = 1000;
    blp_reasm_init(&T.cr, T.cbuf, sizeof T.cbuf, BLP_REASM_TIMEOUT_MS);
    blk_hal h; memset(&h, 0, sizeof h);
    h.adv_start = t_adv; h.notify = t_notify; h.disconnect = t_disc;
    blk_init(&L, &h, 1, g_now);
    L.wired = (uint8_t)wired;
    L.diag_build = (uint8_t)wired;               /* the wired link exists only in the diagnostic build */
    blk_set_info(&L, (const uint8_t *)"\x01\x00\x02", 3, g_now);
}
static int count(uint8_t t) { int n = 0; for (int i = 0; i < T.msgs && i < 256; i++) if (T.types[i] == t) n++; return n; }
static auralis_inference_status window(uint32_t idx) {
    auralis_inference_status st; memset(&st, 0, sizeof st);
    st.window_index = idx; st.window_end_us = (int64_t)idx * 5000000 + 30000000; st.phase = AURALIS_PHASE_RUNNING;
    st.cal_state = AURALIS_CAL_VALID; st.inference = AURALIS_INFERENCE_WITHHELD; st.reasons = AURALIS_R_PPG_CONTACT;
    st.hr_mean_bpm = NAN; st.logit = NAN; st.logit_threshold = 0.25f; st.eda_mean_us = 1.0f; st.motion_sd_g = 0.02f;
    return st;
}

/* ------------------------------------------------------------------ codec */
static void test_codec(void) {
    CHECK("codec_link_lines", slk_is_link_line("AURL HELLO") && slk_is_link_line("AURL") && !slk_is_link_line("AURLX") &&
          !slk_is_link_line("AUR1 {} *00000000") && !slk_is_link_line("s 120") && !slk_is_link_line(NULL), "classification");
    CHECK("codec_commands", slk_parse("AURL HELLO") == SLK_HELLO && slk_parse("AURL OPEN") == SLK_OPEN &&
          slk_parse("AURL SUB") == SLK_SUB && slk_parse("AURL UNSUB") == SLK_UNSUB && slk_parse("AURL CLOSE  ") == SLK_CLOSE,
          "known words");
    CHECK("codec_unknown_and_arguments_refused", slk_parse("AURL open") == SLK_UNKNOWN && slk_parse("AURL SUB 1") == SLK_UNKNOWN &&
          slk_parse("AURL WRITE 00") == SLK_UNKNOWN && slk_parse("AURL") == SLK_UNKNOWN && slk_parse("c") == SLK_NONE,
          "no argument, no command write, console lines are not link lines");
    uint8_t d[SLK_FRAGMENT_MAX], back[SLK_FRAGMENT_MAX];
    for (unsigned i = 0; i < sizeof d; i++) d[i] = (uint8_t)(i * 37u + 11u);
    char line[SLK_LINE_MAX + 1];
    size_t n = slk_format(line, sizeof line, 'F', d, SLK_FRAGMENT_MAX);
    int got = n ? slk_unhex(line + 7, n - 8, back, sizeof back) : -1;
    CHECK("codec_roundtrip_largest_fragment", n == SLK_LINE_MAX && got == (int)SLK_FRAGMENT_MAX && !memcmp(d, back, SLK_FRAGMENT_MAX),
          "n %zu got %d", n, got);
    CHECK("codec_limits", slk_format(line, 10, 'F', d, 4) == 0 && slk_format(line, sizeof line, 'F', d, 0) == 0 &&
          slk_format(line, sizeof line, 'F', d, SLK_FRAGMENT_MAX + 1) == 0 && slk_unhex("abc", 3, back, 8) == -1 &&
          slk_unhex("zz", 2, back, 8) == -1 && slk_unhex("00112233", 8, back, 2) == -1, "bounds");
    size_t s = slk_format(line, sizeof line, 'I', (const uint8_t *)"\xab\x01", 2);
    CHECK("codec_format", s == 12 && !strcmp(line, "AURL I ab01\n"), "%s", line);
}

/* ------------------------------------------------------------------ wired link */
static void test_wired_session(void) {
    setup(1); run(10, 10);
    ev(BLK_EV_CONNECT, 1, 0, 0); ev(BLK_EV_MTU, 1, BLP_ATT_MTU_LOCAL, 0); run(10, 10);
    CHECK("wired_no_session_before_subscribe", !L.session_active && L.connected, "session %d", L.session_active);
    ev(BLK_EV_SUBSCRIBE, 1, 1, 0); run(50, 10);
    CHECK("wired_session_without_ble_encryption", L.session_active && !L.encrypted && !L.bonded && !L.mitm,
          "active %d enc %d", L.session_active, L.encrypted);
    for (uint32_t w = 0; w < 6; w++) { auralis_inference_status st = window(w); blk_offer_inference(&L, &st, g_now); run(5000, 50); }
    CHECK("wired_records_arrive_in_order", T.msgs >= 9 && T.types[0] == BLP_T_SESSION_START && count(BLP_T_DEVICE_INFO) == 1 &&
          count(BLP_T_INFERENCE) == 6 && T.bad_lines == 0, "msgs %d inf %d bad %d", T.msgs, count(BLP_T_INFERENCE), T.bad_lines);
    int diag_all = 1; for (int i = 0; i < T.msgs && i < 256; i++) if (!(T.flags[i] & BLP_F_DIAG_BUILD)) diag_all = 0;
    CHECK("diagnostic_build_flag_on_every_message", diag_all && T.msgs > 0, "a message without DIAG_BUILD");
    CHECK("wired_mtu_used", T.max_fragment > 23 && T.max_fragment <= BLP_ATT_MTU_LOCAL - 3, "max fragment %u", T.max_fragment);
    CHECK("wired_comm_diag_reports_not_encrypted", T.diag_seen && T.diag_encrypted == 0, "seen %d enc %d", T.diag_seen, T.diag_encrypted);
    /* no command over the wired link: COMMAND writes are refused before reassembly */
    uint32_t unauth = L.c.unauthorized_requests;
    uint8_t m[64], f[64]; uint16_t mn = blp_command_build(m, sizeof m, BLP_CMD_RECALIBRATE, 7, g_now);
    uint16_t fl = blp_frag_build(f, m, mn, 1, 0, L.mtu);
    blk_event e; memset(&e, 0, sizeof e); e.kind = BLK_EV_WRITE; e.conn = 1; e.len = (uint8_t)fl; memcpy(e.data, f, fl); blk_post(&L, &e);
    run(100, 10);
    CHECK("wired_refuses_command_writes", L.c.unauthorized_requests == unauth + 1 && L.c.commands_accepted == 0 && count(BLP_T_CMD_RESPONSE) == 0,
          "unauth %lu accepted %lu", (unsigned long)L.c.unauthorized_requests, (unsigned long)L.c.commands_accepted);
    /* host closes; records produced meanwhile are counted as missed and reported by the next SESSION_START */
    ev(BLK_EV_DISCONNECT, 1, 0, 0); run(10, 10);
    for (uint32_t w = 6; w < 9; w++) { auralis_inference_status st = window(w); blk_offer_inference(&L, &st, g_now); run(5000, 100); }
    CHECK("wired_close_ends_session", !L.session_active && !L.connected && L.inf_missed == 3, "missed %lu", (unsigned long)L.inf_missed);
    int before = T.msgs;
    ev(BLK_EV_CONNECT, 2, 0, 0); ev(BLK_EV_MTU, 2, BLP_ATT_MTU_LOCAL, 0); ev(BLK_EV_SUBSCRIBE, 2, 1, 0); run(200, 10);
    CHECK("wired_reconnect_starts_new_session_with_gap_accounting", L.session_active && L.session_id == 2 && L.c.reconnects == 1 &&
          T.msgs > before && T.types[before] == BLP_T_SESSION_START && L.inf_missed == 0,
          "session %u reconnects %lu", L.session_id, (unsigned long)L.c.reconnects);
    /* a host that cannot read fast enough: bounded retries, no blocking */
    int inf_before = count(BLP_T_INFERENCE);
    T.refuse = 3; auralis_inference_status st = window(9); blk_offer_inference(&L, &st, g_now); run(2000, 10);
    CHECK("wired_busy_host_is_retried", L.c.tx_retries >= 3 && count(BLP_T_INFERENCE) == inf_before + 1, "retries %lu inf %d -> %d",
          (unsigned long)L.c.tx_retries, inf_before, count(BLP_T_INFERENCE));
}

/* The BLE behaviour is unchanged: without the wired flag no session starts without LE Secure Connections, and an
   unencrypted connection is closed after BLK_SECURE_TIMEOUT_MS; the wired link is never closed for that reason. */
static void test_ble_unchanged(void) {
    setup(0); run(10, 10);
    ev(BLK_EV_CONNECT, 1, 0, 0); ev(BLK_EV_SUBSCRIBE, 1, 1, 0); run(1000, 10);
    CHECK("ble_needs_encryption_for_a_session", !L.session_active, "active %d", L.session_active);
    run(BLK_SECURE_TIMEOUT_MS, 100);
    CHECK("ble_unencrypted_connection_closed", T.disconnects >= 1 && L.c.security_failures >= 1, "disc %d", T.disconnects);
    ev(BLK_EV_DISCONNECT, 1, 0, 0); ev(BLK_EV_CONNECT, 2, 0, 0); run(10, 10);
    ev(BLK_EV_AUTH, 2, BLK_AUTH_SC | BLK_AUTH_BOND, 1); ev(BLK_EV_SUBSCRIBE, 2, 1, 0); run(100, 10);
    int none_diag = T.msgs > 0; for (int i = 0; i < T.msgs && i < 256; i++) if (T.flags[i] & BLP_F_DIAG_BUILD) none_diag = 0;
    CHECK("normal_build_messages_without_diag_flag", none_diag && L.session_active, "msgs %d", T.msgs);
    setup(1); run(10, 10);
    ev(BLK_EV_CONNECT, 1, 0, 0); ev(BLK_EV_SUBSCRIBE, 1, 1, 0); run(BLK_SECURE_TIMEOUT_MS + 5000, 100);
    CHECK("wired_not_closed_by_the_encryption_timeout", T.disconnects == 0 && L.session_active, "disc %d", T.disconnects);
}

/* The bench raw-sample line: every key present, "nan" for a value not held, counts and the IR range restart after
   each line, values are copies (bounded line length), and a too-small buffer writes nothing. */
static void test_raw_line(void) {
    slk_raw r; slk_raw_init(&r);
    char out[SLK_RAW_LINE_MAX];
    size_t n = slk_format_raw(out, sizeof out, 1234, &r);
    CHECK("raw_line_before_any_sample", n > 0 && strstr(out, "AURL R ms=1234 ir=0 ir_min=0 ir_max=0 ir_n=0 node_v=nan") == out &&
          strstr(out, "temp_c=nan") && strstr(out, "motion_g=nan motion_n=0 hr_bpm=nan hr_q=nan hr_n=0\n"), "%s", out);
    uint32_t ir[4] = {51000, 50500, 70000, 51200};   /* 70000 is clamped to the 16-bit range */
    slk_raw_ppg(&r, ir, 4);
    slk_raw_eda(&r, 1.2345f, 3.2901f, 1.0012f, 0.9876f, 0x4u);
    slk_raw_temp(&r, 25.314f, 3.291f);
    slk_raw_motion(&r, 1.00213f); slk_raw_motion(&r, 0.99876f);
    slk_raw_beat(&r, 72.04f, 0.951f, 36);
    n = slk_format_raw(out, sizeof out, 5000, &r);
    CHECK("raw_line_carries_the_copies", n > 0 && strstr(out, "ir=51200 ir_min=50500 ir_max=65535 ir_n=4") &&
          strstr(out, "node_v=1.2345 ref_v=3.2901 raw_us=1.0012 eda_us=0.9876 eda_inv=4 eda_n=1") &&
          strstr(out, "temp_c=25.31 supply_v=3.291 motion_g=0.9988 motion_n=2 hr_bpm=72.0 hr_q=0.95 hr_n=36\n"), "%s", out);
    CHECK("raw_line_is_bounded", n < SLK_RAW_LINE_MAX && n == strlen(out) && out[n - 1] == '\n', "len %zu", n);
    slk_raw_reset(&r);
    n = slk_format_raw(out, sizeof out, 6000, &r);
    CHECK("raw_counts_restart_and_slow_values_stay", n > 0 && strstr(out, "ir=0 ir_min=0 ir_max=0 ir_n=0") &&
          strstr(out, "eda_n=0") && strstr(out, "temp_c=25.31") && strstr(out, "motion_n=0"), "%s", out);
    CHECK("raw_line_needs_room", slk_format_raw(out, 40, 1, &r) == 0, "too small");
    CHECK("raw_line_is_not_a_host_command", slk_parse("AURL R ms=1") == SLK_UNKNOWN, "parse");
}

int main(void) {
    test_codec();
    test_raw_line();
    test_wired_session();
    test_ble_unchanged();
    printf("INFO serial_link_tests passed %d failed %d\n", g_pass, g_fail);
    return g_fail > 100 ? 100 : g_fail;
}
