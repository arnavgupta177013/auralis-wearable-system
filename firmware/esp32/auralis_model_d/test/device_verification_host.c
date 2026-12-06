/*
 * device_verification_host.c - host build of the device verification harness (../device_verification.h).
 * Runs the same checks as the diagnostic firmware and prints the same "AUR1" evidence records, with
 * platform "host" and a SYNTHETIC cycle counter. Host output is never device evidence: it provides the host-golden
 * end-to-end reference and exercises the evidence parser.
 *
 *   usage: device_verification_host <group> [scenario]
 *     groups: model gate alert cal e2e bench schedule all   |   telemetry <scenario>   |   telemetry-max
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../firmware_identity.h"
#include "../device_verification.h"

static void sink_stdout(const char *line, void *ctx) { (void)ctx; fputs(line, stdout); fputc('\n', stdout); }

/* acquisition_schedule.h (the sketch's EDA tick clock) under irregular polling, stalls and long gaps: returned
   timestamps are on the 250 ms grid, never in the future and strictly increasing across calls, and every grid period
   between the first and the last returned tick is either returned or counted as skipped. */
static long check_schedule(dv_out *o) {
    const int64_t P = 250000; long n = 0, fail = 0;
    static const int64_t T0[4] = { 0, 123456789, 4295000000000LL, 1 };
    dv_test_begin(o, "acquisition_schedule", 4);
    for (int c = 0; c < 4; c++) {
        eda_tick_clock clk; eda_tick_reset(&clk, P);
        dv_lcg g; g.s = 12345u + (uint32_t)c;
        int64_t now = T0[c], last = -1, returned = 0, skipped_total = 0, first_grid = -1; long bad = 0;
        for (int i = 0; i < 200000; i++) {
            uint32_t r = dv_lcg_next(&g) >> 8;
            now += (r % 100 == 0) ? (int64_t)(r % 20000000) : (int64_t)(r % 30000);   /* 1 % stalls up to 20 s */
            int64_t first = 0, skipped = 0;
            int k = eda_tick_poll(&clk, now, 41, &first, &skipped);
            if (k < 0 || k > 41 || skipped < 0) bad++;
            if (k > 0) {
                if (first_grid < 0) first_grid = first;
                if (first % P != 0 || first <= last || first + (int64_t)(k - 1) * P > now) bad++;
                if (skipped && k != 41) bad++;
                last = first + (int64_t)(k - 1) * P;
                returned += k; skipped_total += skipped;
            }
        }
        /* periods between the first and the last returned tick: returned + skipped (skips before the final return) */
        int64_t expected = first_grid < 0 ? 0 : (last - first_grid) / P + 1;
        if (first_grid < 0 || expected - returned > skipped_total) bad++;
        dv_begin(o, "schedule_case"); dv_i(o, "case", c); dv_i(o, "returned", (long)returned);
        dv_i(o, "skipped", (long)skipped_total); dv_i(o, "violations", bad); dv_end(o);
        n++; if (bad) fail++;
    }
    dv_test_end(o, "acquisition_schedule", n, fail, 0);
    return fail;
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    int all = !strcmp(g, "all");
    static dv_out o; long fail = 0;
    dv_out_init(&o, sink_stdout, 0);
    dv_hello(&o, "host", "host", "host-test", AURALIS_SOURCE_DIGEST, AURALIS_FIRMWARE_VERSION, 0, "not_applicable", 0);
    if (!strcmp(g, "telemetry-max")) {        /* longest possible telemetry record: must fit in one line */
        auralis_inference_status st; memset(&st, 0, sizeof st);
        st.phase = AURALIS_PHASE_RUNNING; st.cal_state = AURALIS_CAL_REJECTED; st.cal_result = 0x3003Fu;
        st.inference = AURALIS_INFERENCE_WITHHELD; st.reasons = (1u << AURALIS_R_COUNT) - 1u;
        st.alert_state = AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS; st.window_index = 4294967295u;
        st.hr_mean_bpm = st.eda_slope_rel = st.scr_count_rel = st.logit = st.logit_threshold = -1.23456789e-30f;
        st.ppg_quality = st.ppg_rate_hz = st.eda_mean_us = st.eda_range_us = st.motion_sd_g = -1.23456789e-30f;
        st.n_beats = -2147483647; memset(&st.diag, 0xFF, sizeof st.diag);   /* every counter at its maximum */
        dv_emit_telemetry(&o, &st, "synthetic", 4294967295u, 4294967295u);
        return 0;
    }
    if (!strcmp(g, "telemetry")) {
        int s = argc > 2 ? atoi(argv[2]) : 1;
        if (s < 0 || s >= DV_N_SCENARIOS) return 2;
        dv_run_scenario(&o, s, 1);
        return 0;
    }
    if (all || !strcmp(g, "model")) fail += dv_run_model_parity(&o);
    if (all || !strcmp(g, "gate"))  fail += dv_run_gate_cases(&o);
    if (all || !strcmp(g, "alert")) fail += dv_run_alert_seqs(&o);
    if (all || !strcmp(g, "cal"))   fail += dv_run_cal_cases(&o);
    if (all || !strcmp(g, "e2e"))   fail += dv_run_e2e(&o);
    if (all || !strcmp(g, "bench")) fail += dv_run_benchmarks(&o, 0);
    if (all || !strcmp(g, "schedule")) fail += check_schedule(&o);
    dv_begin(&o, "done"); dv_i(&o, "device_failures", fail); dv_end(&o);
    return fail > 100 ? 100 : (int)fail;
}
