/*
 * perfboard_tests.c - deterministic host tests of the P4 perfboard integration (PROVISIONAL hardware):
 *   excitation   eda_excitation.h on a simulated GPIO that checks every electrical invariant on every operation
 *   conversion   P4 series-sense conductance (eda_frontend.h) against an independent Kirchhoff model: manual
 *                fixtures (short, 100k ... 4.7M, open), ADC codes, monotonicity, round trip, quantisation, reference
 *                window, open / short / saturation / non-finite / invalid configuration, zero-step offset, superseded
 *                equation (negative), DevKit fixed divider bit-exact, sensitivity and settling (INFO)
 *   schedule     timing model of the sketch's P4 ADS1115 loop with worst-case service costs: wrist conversions per
 *                250 ms frame, settle enforcement, interruption, the finger-slot budget
 *   power        power_safety.h: USB debounce / host conflict, battery filter, low threshold, hysteresis, staleness
 *   io           status_indicator.h, event_button.h
 *   pipeline     the same synthetic physiology through the DevKit and the P4 conversion into the production
 *                inference pipeline: units, features and decisions compared
 *
 *   usage: perfboard_tests <group>|all     output: "PASS <name>" / "FAIL <name>: <detail>" / "INFO <text>"
 *
 * SYNTHETIC inputs and a MODEL of the hardware only (simulated GPIO, ideal resistors, an assumed ADS1115 input
 * resistance, assumed loop costs). Nothing here is evidence about the assembled perfboard, its wiring, electrode
 * current, settling, timing on the ESP32-C3, skin or physiology. Physical results come from the hardware validation
 * guide's P4 procedures.
 */
#ifdef _MSC_VER
#pragma warning(disable: 4127)
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../eda_excitation.h"
#include "../eda_frontend.h"
#include "../power_safety.h"
#include "../status_indicator.h"
#include "../event_button.h"
#include "../acquisition_schedule.h"
#include "../inference_pipeline.h"
#include "../reliability_manager.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static unsigned long g_rng = 4242UL;
static double urand(void) { g_rng = g_rng * 1103515245UL + 12345UL; return (double)((g_rng >> 8) & 0xFFFFFF) / 16777216.0; }
static double nrand(void) { double u = urand() + 1e-12, v = urand(); return sqrt(-2.0 * log(u)) * cos(2.0 * M_PI * v); }

/* ================================================================== simulated GPIO with invariant checking */
#define EXC_W 3
#define RET_W 4
#define EXC_F 5
#define RET_F 10
static struct {
    int out[32], latch[32];        /* driver enabled, output latch */
    int ops, violations, ret_high, both_channels, exc_without_ret, cross_pair;
    int fail_after, fail_rc;       /* inject: the fail_after-th operation returns fail_rc (0 = never) */
    int failed;                    /* an injected error has been returned                             */
    int stuck_pad[32];             /* -1 none, 0/1: pad stuck at this level (short)                   */
    char why[160];
} G;
static void g_reset(void) { memset(&G, 0, sizeof G); for (int i = 0; i < 32; i++) G.stuck_pad[i] = -1; }
static int pad(int p) { return G.stuck_pad[p] >= 0 ? G.stuck_pad[p] : (G.out[p] ? G.latch[p] : -1); }
static void g_check(void) {
    int drive_w = G.out[EXC_W] && G.latch[EXC_W], drive_f = G.out[EXC_F] && G.latch[EXC_F];
    int sink_w = G.out[RET_W] && !G.latch[RET_W], sink_f = G.out[RET_F] && !G.latch[RET_F];
    if ((G.out[RET_W] && G.latch[RET_W]) || (G.out[RET_F] && G.latch[RET_F])) { G.ret_high++; G.violations++; snprintf(G.why, sizeof G.why, "RET driven high"); }
    if ((G.out[EXC_W] || G.out[RET_W]) && (G.out[EXC_F] || G.out[RET_F])) { G.both_channels++; G.violations++; snprintf(G.why, sizeof G.why, "two channels driven"); }
    if ((drive_w && !sink_w) || (drive_f && !sink_f)) { G.exc_without_ret++; G.violations++; snprintf(G.why, sizeof G.why, "EXC high without its RET low"); }
    /* EXC driven LOW never happens in normal operation (release precedes the latch write). After a failed release it
       is the de-energised fallback (RET is never driven high, so it cannot reverse the node): tolerated only then. */
    if (!G.failed && ((G.out[EXC_W] && !G.latch[EXC_W]) || (G.out[EXC_F] && !G.latch[EXC_F]))) { G.violations++; snprintf(G.why, sizeof G.why, "EXC driven low (reverse)"); }
    if ((drive_w && sink_f) || (drive_f && sink_w)) { G.cross_pair++; G.violations++; snprintf(G.why, sizeof G.why, "cross-channel path"); }
}
static int g_op(void) { G.ops++; if (G.fail_after && G.ops == G.fail_after) { G.failed = 1; return G.fail_rc; } return 0; }
static int h_set_latch(int p, int l) { int rc = g_op(); if (rc) return rc; G.latch[p] = l; g_check(); return 0; }
static int h_drive(int p) { int rc = g_op(); if (rc) return rc; G.out[p] = 1; g_check(); return 0; }
static int h_release(int p) { int rc = g_op(); if (rc) return rc; G.out[p] = 0; g_check(); return 0; }
static int h_read(int p) { return pad(p); }
static const edx_hal HAL = { h_set_latch, h_drive, h_release, h_read };
static const edx_pins PW_ = { EXC_W, RET_W }, PF_ = { EXC_F, RET_F };
static int all_hiz(void) { return !G.out[EXC_W] && !G.out[RET_W] && !G.out[EXC_F] && !G.out[RET_F]; }

static void test_excitation(void) {
    edx_state e;
    g_reset(); G.out[EXC_W] = 1; G.latch[EXC_W] = 1; G.out[RET_W] = 1; G.latch[RET_W] = 0;   /* driven before init */
    G.violations = 0;
    edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT);
    CHECK("init_leaves_all_pins_high_impedance", all_hiz() && !G.latch[EXC_W] && e.active == EDX_IDLE && e.fault == EDX_FAULT_NONE, "out %d %d", G.out[EXC_W], G.out[RET_W]);
    CHECK("init_breaks_exc_before_ret", G.violations == 0, "%s", G.why);

    CHECK("not_permitted_drives_nothing", !edx_select(&e, EDX_WRIST, 0) && all_hiz() && e.refused == 1, "active %d", e.active);
    e.permitted = 1;
    CHECK("wrist_selected", edx_select(&e, EDX_WRIST, 1000) && G.out[EXC_W] && G.latch[EXC_W] && G.out[RET_W] && !G.latch[RET_W], "x");
    CHECK("finger_pins_untouched_while_wrist", !G.out[EXC_F] && !G.out[RET_F], "x");
    uint32_t gen = e.generation;
    CHECK("settle_enforced", !edx_node_ready(&e, EDX_WRIST, 1000 + 29999) && edx_node_ready(&e, EDX_WRIST, 1000 + 30000), "settled_at %lld", (long long)e.settled_at_us);
    CHECK("conversion_started_during_settle_is_invalid", !edx_conversion_valid(&e, EDX_WRIST, gen, 1000 + 29000) &&
          edx_conversion_valid(&e, EDX_WRIST, gen, 1000 + 30000), "x");
    CHECK("reselect_same_channel_is_idempotent", edx_select(&e, EDX_WRIST, 50000) && e.generation == gen && e.selects == 1, "gen %u", (unsigned)e.generation);

    CHECK("switch_to_finger", edx_select(&e, EDX_FINGER, 100000) && G.out[EXC_F] && G.out[RET_F] && !G.out[EXC_W] && !G.out[RET_W], "x");
    CHECK("break_before_make_no_violation", G.violations == 0 && G.both_channels == 0 && G.cross_pair == 0, "%s", G.why);
    CHECK("switch_invalidates_wrist_conversion", !edx_conversion_valid(&e, EDX_WRIST, gen, 50000), "x");
    CHECK("switch_restarts_settle", !edx_node_ready(&e, EDX_FINGER, 100000 + 29999) && edx_node_ready(&e, EDX_FINGER, 130000), "x");
    edx_idle(&e, 200000);
    CHECK("idle_releases_everything", all_hiz() && e.active == EDX_IDLE && !G.latch[EXC_F] && !G.latch[EXC_W], "x");
    {   /* The generation is part of the contract independent of the time check: a conversion that carries the
           generation of an earlier excitation is refused even if its timestamp lies after the new settle time
           (e.g. a conversion timestamped at completion instead of start). */
        uint32_t g_old = e.generation;
        edx_select(&e, EDX_WRIST, 205000);
        uint32_t g_new = e.generation;
        CHECK("stale_generation_refused_even_with_late_timestamp",
              g_new != g_old && !edx_conversion_valid(&e, EDX_WRIST, g_old, 205000 + 40000) &&
              edx_conversion_valid(&e, EDX_WRIST, g_new, 205000 + 40000), "old %u new %u", (unsigned)g_old, (unsigned)g_new);
        edx_idle(&e, 250000);
    }
    e.permitted = 0;
    CHECK("permission_withdrawn_refuses", !edx_select(&e, EDX_WRIST, 210000) && all_hiz(), "x");

    /* randomised sequences: the invariants hold after every single GPIO operation */
    g_reset(); edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT);
    g_rng = 77; int64_t t = 0; long ops = 0;
    for (int k = 0; k < 20000; k++) {
        t += 1000 + (int64_t)(urand() * 50000);
        double r = urand();
        e.permitted = (uint8_t)(urand() < 0.8);
        if (r < 0.4) edx_select(&e, EDX_WRIST, t); else if (r < 0.7) edx_select(&e, EDX_FINGER, t); else edx_idle(&e, t);
        ops++;
        if (!e.permitted && !all_hiz()) { G.violations++; snprintf(G.why, sizeof G.why, "driven without permission"); }
    }
    CHECK("randomised_20000_commands_no_invariant_violation", G.violations == 0 && G.ops > 20000, "%s (ops %d)", G.why, G.ops);

    /* GPIO error at every possible operation of a switch: fault latched, every pin left high-impedance */
    int all_ok = 1, worst = -1;
    for (int n = 1; n <= 16; n++) {
        g_reset(); edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT); e.permitted = 1;
        edx_select(&e, EDX_WRIST, 0);
        G.fail_after = G.ops + n; G.fail_rc = 0x105;
        edx_select(&e, EDX_FINGER, 100000);
        if (G.ops < G.fail_after) continue;                      /* switch finished before the injected failure */
        G.fail_after = 0;
        edx_idle(&e, 200000);                                    /* the caller's next pass: idle again */
        int ok = e.fault == EDX_FAULT_GPIO && G.violations == 0 && all_hiz() && !edx_select(&e, EDX_WRIST, 300000) && all_hiz();
        if (!ok && all_ok) { all_ok = 0; worst = n; printf("INFO gpio fail op %d: fault %d viol %d hiz %d why '%s'\n", n, e.fault, G.violations, all_hiz(), G.why); }
    }
    CHECK("gpio_error_anywhere_latches_fault_and_releases", all_ok, "failed at op %d (%s)", worst, G.why);

    /* read-back mismatch (EXC pad stuck LOW: short to ground or wrong pin) */
    g_reset(); edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT); e.permitted = 1; G.stuck_pad[EXC_W] = 0;
    CHECK("readback_mismatch_latches_fault", !edx_select(&e, EDX_WRIST, 0) && e.fault == EDX_FAULT_READBACK && all_hiz(), "fault %d", e.fault);
    G.stuck_pad[EXC_W] = -1;
    CHECK("fault_latched_until_reinit", !edx_select(&e, EDX_WRIST, 100000) && all_hiz(), "x");
    edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT); e.permitted = 1;
    CHECK("reinit_after_reset_works", edx_select(&e, EDX_WRIST, 0) && e.fault == EDX_FAULT_NONE, "x");

    /* unavailable channels (pins -1: unconfirmed) are never driven and nothing is touched */
    g_reset(); edx_pins none = { -1, -1 };
    edx_init(&e, &HAL, none, none, EDX_SETTLE_US_DEFAULT); e.permitted = 1;
    CHECK("unconfirmed_pins_are_never_touched", !edx_select(&e, EDX_WRIST, 0) && !edx_select(&e, EDX_FINGER, 0) && G.ops == 0, "ops %d", G.ops);
    edx_state z; memset(&z, 0, sizeof z);
    CHECK("uninitialised_module_drives_nothing", !edx_select(&z, EDX_WRIST, 0), "x");

    /* ADS channel order */
    CHECK("ads_order_reference_first", edx_next_ads_channel(1, 1, 1, 1) == 3, "x");
    CHECK("ads_order_ntc_after_reference", edx_next_ads_channel(0, 1, 1, 1) == 1 && edx_next_ads_channel(0, 1, 0, 1) == 0, "x");
    CHECK("ads_no_node_conversion_while_settling", edx_next_ads_channel(0, 0, 1, 0) == -1, "x");
}

/* ================================================================== conversion */
/* Independent forward models of the two EDA networks (Kirchhoff, written here from the schematics, not from
   eda_frontend.h). Ideal parts unless stated; R_ADC is an ASSUMED order of magnitude for the ADS1115 input loading. */
#define VREF 3.3
#define R_ADC 6.0e6
#define P4_REXC 100000.0
#define P4_RSENSE 330000.0
static double par(double a, double b) { return a * b / (a + b); }

/* DevKit fixed divider: 3V3 -- 330k -- node -- (skin || R_ADC) -- GND. r_skin < 0: open (only R_ADC). */
static double devkit_node_v(double r_skin) {
    double low = r_skin < 0 ? R_ADC : par(r_skin, R_ADC);
    return VREF * low / (330000.0 + low);
}

/* P4 series-sense: EXC (vexc) -- R_exc -- skin -- node -- (R_sense || r_adc) -- RET (vret). r_skin < 0: open.
   r_adc <= 0: no loading. KCL at the node with the ADC shunt to GND (single-ended input). */
typedef struct { double vexc, vret, r_exc, r_sense, r_adc; } p4_net;
static p4_net p4_ideal(void) { p4_net n = { VREF, 0.0, P4_REXC, P4_RSENSE, 0.0 }; return n; }
static double p4_node_v_net(p4_net n, double r_skin) {
    double g_top = r_skin < 0 ? 0.0 : 1.0 / (n.r_exc + r_skin), g_bot = 1.0 / n.r_sense, g_adc = n.r_adc > 0 ? 1.0 / n.r_adc : 0.0;
    return (n.vexc * g_top + n.vret * g_bot) / (g_top + g_bot + g_adc);
}
static double p4_node_v(double r_skin) { return p4_node_v_net(p4_ideal(), r_skin); }

static int16_t code_of(double v) { double c = floor(v / (double)AFE_ADS_LSB_V + 0.5); if (c > 32767) c = 32767; if (c < -32768) c = -32768; return (int16_t)c; }

static eda_sample devkit_frame(double r_skin, float zero, double noise_lsb, int n) {
    eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF));
    double v = devkit_node_v(r_skin);
    for (int i = 0; i < n; i++) eda_frame_add_node_code(&f, code_of(v + noise_lsb * nrand() * (double)AFE_ADS_LSB_V));
    eda_fe_config c; eda_fe_default_config(&c); c.zero_us = zero;
    return eda_frame_finish(&f, &c);
}
static float devkit_zero(void) { eda_sample s = devkit_frame(-1, 0.0f, 0, 25); return s.raw_us; }

/* One P4 frame from a node voltage: reference code from vref, n node conversions. */
static eda_sample p4_frame_v(double v_node, double vref, double noise_lsb, int n, float offset_v) {
    eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(vref));
    for (int i = 0; i < n; i++) eda_frame_add_node_code(&f, code_of(v_node + noise_lsb * nrand() * (double)AFE_ADS_LSB_V));
    eda_fe_config c; eda_fe_p4_config(&c); c.node_offset_v = offset_v;
    return eda_frame_finish(&f, &c);
}
static eda_sample p4_frame(double r_skin, double noise_lsb, int n) { return p4_frame_v(p4_node_v(r_skin), VREF, noise_lsb, n, 0.0f); }

static void test_conversion(void) {
    /* ---------------- 1. manual fixtures: node voltages and ADC codes at 3.3 V (manual table, p. 12 / bench table).
       Expected values are the manual's (rounded to 1 mV) and the exact fractions of the independent derivation. */
    static const struct { const char *name; double r, v_exact; int code; } FX[] = {
        { "short",  0.0,     1089.0 / 430.0,  20260 },
        { "100k",   100e3,   2.0547169811320754, 16438 },
        { "220k",   220e3,   1.6753846153846154, 13403 },
        { "470k",   470e3,   1.21,               9680 },
        { "1M",     1.0e6,   0.7615384615384615, 6092 },
        { "2.2M",   2.2e6,   0.4140684410646388, 3313 },
        { "4.7M",   4.7e6,   0.2122807017543860, 1698 },
    };
    int ok_v = 1, ok_code = 1, ok_inv = 1;
    for (unsigned i = 0; i < sizeof FX / sizeof FX[0]; i++) {
        double v = p4_node_v(FX[i].r);
        if (fabs(v - FX[i].v_exact) > 1e-12) { ok_v = 0; printf("INFO fixture %s node %.9f V expected %.9f\n", FX[i].name, v, FX[i].v_exact); }
        if (code_of(v) != FX[i].code) { ok_code = 0; printf("INFO fixture %s code %d expected %d\n", FX[i].name, code_of(v), FX[i].code); }
        double r = eda_series_skin_ohm(v, VREF, P4_RSENSE, P4_REXC);
        if (!(fabs(r - FX[i].r) <= 1e-9 * (FX[i].r + P4_REXC))) { ok_inv = 0; printf("INFO fixture %s inverse %.6f\n", FX[i].name, r); }
    }
    CHECK("p4_fixture_node_voltages_match_independent_derivation", ok_v, "x");
    CHECK("p4_fixture_adc_codes_match", ok_code, "x");
    CHECK("p4_exact_inverse_recovers_fixture_resistances", ok_inv, "x");
    CHECK("p4_open_node_is_zero", p4_node_v(-1) == 0.0, "%g", p4_node_v(-1));

    /* ---------------- 1b. as-built board (firmware hand-over, 14 Dec 2026). The hand-over REPORTS one bench reading,
       a nominal 1 MOhm resistor with A0 = 0.770 V and A3 = 3.294 V; it is not an executed verification here. These
       checks reproduce the arithmetic of that reading through the deployed frame path (0.770 V and 3.294 V are exact
       ADS1115 codes 6160 and 26352 at 125 uV/LSB): 330k * (3.294 - 0.770) / 0.770 - 100k = 981714.2857 Ohm. */
    {   const double r_handover = 330000.0 * (3.294 - 0.770) / 0.770 - 100000.0;
        CHECK("as_built_handover_reading_formula_orientation",
              fabs(eda_series_skin_ohm(0.770, 3.294, P4_RSENSE, P4_REXC) - 981714.2857142857) < 1e-6 && fabs(r_handover - 981714.2857142857) < 1e-6,
              "%.6f", eda_series_skin_ohm(0.770, 3.294, P4_RSENSE, P4_REXC));
        eda_sample hs = p4_frame_v(0.770, 3.294, 0, 25, 0.0f);
        double g_h = 1.0e6 / 981714.2857142857;
        CHECK("as_built_handover_reading_through_frame_path", hs.invalid == 0 && fabs(hs.conductance_us - g_h) / g_h < 1e-6,
              "inv 0x%x g %.7f expected %.7f", (unsigned)hs.invalid, hs.conductance_us, g_h);
        /* non-participant regression vector: a 2.2 MOhm resistor fixture with the 3.294 V supply of the hand-over,
           node voltage from the independent forward model (ideal parts); tolerance 0.1 % of G as in section 2 */
        p4_net nb = p4_ideal(); nb.vexc = 3.294;
        eda_sample fs = p4_frame_v(p4_node_v_net(nb, 2.2e6), 3.294, 0, 25, 0.0f);
        CHECK("as_built_fixture_2M2_at_3v294_supply", fs.invalid == 0 && fabs(fs.conductance_us - 1.0 / 2.2) / (1.0 / 2.2) < 0.001,
              "inv 0x%x g %.6f", (unsigned)fs.invalid, fs.conductance_us); }

    /* ---------------- 2. quantised frames (synthetic, ideal parts). Tolerance fixed before running: 0.1 % of G.
       Basis: 0.5 LSB (62.5 uV) of the frame mean changes R by at most 0.032 % over 100 kOhm-4.7 MOhm (1 LSB = 0.064 %
       at 4.7 MOhm, the worst case), so 0.1 % leaves a 3x margin and still fails any formula or placement error. */
    double worst = 0;
    for (unsigned i = 1; i < sizeof FX / sizeof FX[0]; i++) {
        eda_sample s = p4_frame(FX[i].r, 0, 25);
        double g = 1e6 / FX[i].r, e = fabs(s.conductance_us - g) / g;
        if (s.invalid) { e = 1; printf("INFO fixture %s invalid 0x%x\n", FX[i].name, (unsigned)s.invalid); }
        if (e > worst) worst = e;
    }
    printf("INFO P4 quantised fixtures 100 kOhm-4.7 MOhm: worst relative conductance error %.4f %% (tolerance 0.1 %%)\n", 100 * worst);
    CHECK("p4_quantised_fixtures_within_0p1_percent", worst < 0.001, "worst %.5f", worst);
    g_rng = 11; worst = 0;
    for (int k = 0; k < 400; k++) {                                   /* 2 LSB Gaussian noise, 25 conversions */
        double r = 50e3 * pow(200.0, urand()), g = 1e6 / r;
        eda_sample s = p4_frame(r, 2.0, 25);
        double e = s.invalid ? 1.0 : fabs(s.conductance_us - g) / g;
        if (e > worst) worst = e;
    }
    printf("INFO P4 noisy frames (2 LSB, 25 conversions) 50 kOhm-10 MOhm: worst relative error %.4f %%\n", 100 * worst);
    CHECK("p4_noisy_frames_within_0p3_percent", worst < 0.003, "worst %.5f", worst);

    /* ---------------- 3. monotonicity and round trip over 10 kOhm - 20 MOhm */
    int mono = 1, rt = 1; double prev_v = 1e9, prev_r = -1;
    for (int k = 0; k <= 400; k++) {
        double r = 10e3 * pow(2000.0, k / 400.0), v = p4_node_v(r);
        if (!(v < prev_v)) mono = 0;
        double ri = eda_series_skin_ohm(v, VREF, P4_RSENSE, P4_REXC);
        if (!(ri > prev_r)) mono = 0;
        if (!(fabs(ri - r) / r < 1e-10)) rt = 0;
        prev_v = v; prev_r = ri;
    }
    CHECK("p4_node_voltage_and_inverse_strictly_monotonic", mono, "x");
    CHECK("p4_round_trip_exact_10k_to_20M", rt, "x");

    /* ---------------- 4. boundaries and invalid inputs: flagged, never clamped */
    eda_sample s;
    s = p4_frame(0.0, 0, 25);                                        /* short: node at the short level */
    CHECK("p4_short_is_shorted_not_zero_ohm", (s.invalid & EDA_INVALID_SHORTED) && isnan(s.conductance_us), "inv 0x%x g %g", (unsigned)s.invalid, s.conductance_us);
    s = p4_frame(-1, 0, 25);                                         /* open electrodes: node 0 V */
    CHECK("p4_open_is_no_contact", (s.invalid & EDA_INVALID_NO_CONTACT) && isnan(s.conductance_us) && !(s.invalid & EDA_INVALID_SHORTED), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame(4.7e6, 0, 25);
    CHECK("p4_4M7_is_valid_low_conductance", s.invalid == 0 && fabs(s.conductance_us - 0.2128) < 0.001, "inv 0x%x g %g", (unsigned)s.invalid, s.conductance_us);
    s = p4_frame(22e6, 0, 25);                                       /* 0.045 uS: below contact */
    CHECK("p4_above_20M_is_no_contact", (s.invalid & EDA_INVALID_NO_CONTACT) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame(5e3, 0, 25);                                        /* 200 uS: above the supported range */
    CHECK("p4_above_100uS_is_shorted", (s.invalid & EDA_INVALID_SHORTED) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame_v(2.60, VREF, 0, 25, 0.0f);                         /* above the short level: negative R */
    CHECK("p4_node_above_short_level_is_shorted", (s.invalid & EDA_INVALID_SHORTED) && isnan(s.conductance_us) && isnan(s.raw_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame_v(VREF, VREF, 0, 25, 0.0f);                         /* node at the reference: impossible */
    CHECK("p4_node_at_reference_is_out_of_range", (s.invalid & EDA_INVALID_OUT_OF_RANGE) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame_v(-0.003, VREF, 0, 25, 0.0f);                       /* negative node */
    CHECK("p4_negative_node_is_no_contact", (s.invalid & EDA_INVALID_NO_CONTACT) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame(470e3, 0, 12);
    CHECK("p4_few_conversions_invalid", (s.invalid & EDA_INVALID_FEW_CONVERSIONS) && isnan(s.conductance_us), "x");
    { eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF));
      for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, i == 7 ? 32767 : code_of(1.21));
      eda_fe_config c; eda_fe_p4_config(&c); s = eda_frame_finish(&f, &c);
      CHECK("p4_adc_saturation_invalid", (s.invalid & EDA_INVALID_ADC_RAIL) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid); }

    /* ---------------- 5. reference validation and ratiometric behaviour */
    { eda_frame f; eda_frame_reset(&f); for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, code_of(1.21));
      eda_fe_config c; eda_fe_p4_config(&c); s = eda_frame_finish(&f, &c);
      CHECK("p4_missing_reference_invalid", (s.invalid & EDA_INVALID_NO_SUPPLY) && isnan(s.conductance_us), "x"); }
    { eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF)); eda_frame_reset(&f);
      for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, code_of(1.21));
      eda_fe_config c; eda_fe_p4_config(&c); s = eda_frame_finish(&f, &c);
      CHECK("p4_reference_of_previous_frame_not_reused", (s.invalid & EDA_INVALID_NO_SUPPLY) && isnan(s.conductance_us), "x"); }
    s = p4_frame_v(1.21 * 2.9 / VREF, 2.9, 0, 25, 0.0f);
    CHECK("p4_reference_below_window_rejected", (s.invalid & EDA_INVALID_NO_SUPPLY) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    s = p4_frame_v(1.21 * 3.7 / VREF, 3.7, 0, 25, 0.0f);
    CHECK("p4_reference_above_window_rejected", (s.invalid & EDA_INVALID_NO_SUPPLY) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);
    { int ratio_ok = 1; const double refs[] = { 3.05, 3.2, 3.3, 3.45, 3.55 };
      for (int k = 0; k < 5; k++) {
          p4_net n = p4_ideal(); n.vexc = refs[k];
          s = p4_frame_v(p4_node_v_net(n, 470e3), refs[k], 0, 25, 0.0f);
          if (s.invalid || fabs(s.conductance_us - 1e6 / 470e3) / (1e6 / 470e3) > 0.001) ratio_ok = 0;
      }
      CHECK("p4_ratiometric_within_reference_window", ratio_ok, "x"); }

    /* ---------------- 6. configuration validation */
    { eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF)); for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, code_of(1.21));
      int bad = 1; eda_fe_config c;
      const float rv[4] = { 0.0f, -330000.0f, NAN, INFINITY };
      for (int k = 0; k < 4; k++) { eda_fe_p4_config(&c); c.r_series_ohm = rv[k]; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) && isnan(s.conductance_us); }
      for (int k = 0; k < 4; k++) { eda_fe_p4_config(&c); c.r_exc_ohm = rv[k]; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) && isnan(s.conductance_us); }
      eda_fe_p4_config(&c); c.topology = 7; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_p4_config(&c); c.zero_us = 0.2f; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_p4_config(&c); c.node_offset_v = 0.0025f; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_p4_config(&c); c.node_offset_v = NAN; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_p4_config(&c); c.ref_min_v = 3.6f; c.ref_max_v = 3.0f; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_default_config(&c); c.r_exc_ohm = 100000.0f; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      eda_fe_default_config(&c); c.node_offset_v = 0.001f; s = eda_frame_finish(&f, &c); bad &= (s.invalid & EDA_INVALID_CONFIG) != 0;
      CHECK("invalid_configuration_rejected_both_topologies", bad, "x");
      eda_fe_p4_config(&c);
      CHECK("p4_default_config_values", c.topology == EDA_TOPOLOGY_SERIES_SENSE && c.r_series_ohm == 330000.0f && c.r_exc_ohm == 100000.0f &&
            c.node_offset_v == 0.0f && c.zero_us == 0.0f && c.ref_min_v == 3.0f && c.ref_max_v == 3.6f && eda_fe_config_valid(&c), "x");
      eda_fe_default_config(&c);
      CHECK("devkit_default_config_values", c.topology == EDA_TOPOLOGY_FIXED_DIVIDER && c.r_series_ohm == 330000.0f && c.r_exc_ohm == 0.0f &&
            eda_fe_config_valid(&c), "x"); }

    /* ---------------- 7. zero step: open-electrode node offset */
    CHECK("p4_zero_acceptance_limits", eda_series_zero_acceptable(0.0) && eda_series_zero_acceptable(0.0019) && eda_series_zero_acceptable(-0.0019) &&
          !eda_series_zero_acceptable(0.0021) && !eda_series_zero_acceptable(-0.0021) && !eda_series_zero_acceptable(NAN) &&
          !eda_series_zero_acceptable(INFINITY), "x");
    { p4_net n = p4_ideal(); n.vret = 0.0012;                         /* RET 1.2 mV above ground (pin offset) */
      double v_open = p4_node_v_net(n, -1);
      eda_sample corr = p4_frame_v(p4_node_v_net(n, 4.7e6), VREF, 0, 25, (float)(code_of(v_open) * (double)AFE_ADS_LSB_V));
      eda_sample raw = p4_frame_v(p4_node_v_net(n, 4.7e6), VREF, 0, 25, 0.0f);
      double g = 1e6 / 4.7e6, ec = fabs(corr.conductance_us - g) / g, er = fabs(raw.conductance_us - g) / g;
      printf("INFO RET offset 1.2 mV at 4.7 MOhm: error %.3f %% uncorrected, %.3f %% with the zero-step offset\n", 100 * er, 100 * ec);
      CHECK("p4_zero_offset_correction_reduces_ret_offset_error", corr.invalid == 0 && ec < 0.002 && er > 3 * ec, "ec %.5f er %.5f", ec, er); }
    { eda_sample o = p4_frame(-1, 0, 25);
      CHECK("p4_open_frame_reports_node_and_reference_voltage", o.node_v == 0.0f && fabs(o.ref_v - VREF) < 1e-3, "node %g ref %g", o.node_v, o.ref_v); }

    /* ---------------- 8. superseded topology assumption (negative test) */
    {   /* Equation of the superseded provisional assumption (EXC - 330k - node - skin - 100k - RET) applied to the
           P4 node voltages of the documented design topology: it must NOT recover the resistors, and the firmware must not equal it. */
        int differs = 1;
        for (unsigned i = 1; i < sizeof FX / sizeof FX[0]; i++) {
            double v = p4_node_v(FX[i].r), r_old = 330e3 * v / (VREF - v) - 100e3;
            eda_sample p = p4_frame(FX[i].r, 0, 25);
            double r_fw = 1e6 / p.conductance_us;
            if (!(fabs(r_old - FX[i].r) / FX[i].r > 0.05) || !(fabs(r_fw - r_old) / FX[i].r > 0.05)) differs = 0;
            printf("INFO superseded equation at %s: %.0f Ohm (firmware %.0f Ohm)\n", FX[i].name, r_old, r_fw);
        }
        CHECK("superseded_equation_does_not_recover_p4_resistors", differs, "x"); }

    /* ---------------- 9. DevKit fixed divider: arithmetic unchanged (bit-exact against the pre-change expression) */
    float zd = devkit_zero();
    CHECK("devkit_zero_measures_adc_loading", fabs(zd - 1e6 / R_ADC) < 0.01, "zd %g", zd);
    int same = 1; g_rng = 5;
    for (int k = 0; k < 2000; k++) {
        double r = 20e3 * pow(500.0, urand());
        eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF));
        double v = devkit_node_v(r);
        for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, code_of(v + 3.0 * nrand() * (double)AFE_ADS_LSB_V));
        eda_fe_config c; eda_fe_default_config(&c); c.zero_us = zd;
        eda_sample a = eda_frame_finish(&f, &c);
        float v0 = (float)((double)f.node_sum / (double)f.n_node) * AFE_ADS_LSB_V, vs = (float)f.supply_code * AFE_ADS_LSB_V;
        float raw = afe_conductance_uS(v0, vs, 330000.0f), ref = raw - zd;   /* pre-change expression */
        if (!(a.raw_us == raw) || (!a.invalid && !(a.conductance_us == ref))) same = 0;
    }
    CHECK("devkit_conductance_is_raw_minus_zero_bit_exact", same, "x");
    { const double rs[] = { 10.0e6, 2.0e6, 1.0e6, 500e3, 200e3, 100e3, 50e3, 20e3 }; double w = 0;
      for (unsigned i = 0; i < 8; i++) { eda_sample a = devkit_frame(rs[i], zd, 0, 25); double g = 1e6 / rs[i], e = a.invalid ? 1 : fabs(a.conductance_us - g) / g; if (e > w) w = e; }
      CHECK("devkit_known_resistors_recovered", w < 0.005, "worst %.5f", w); }
    s = devkit_frame(-1, zd, 0, 25);
    CHECK("devkit_open_still_no_contact", (s.invalid & EDA_INVALID_NO_CONTACT) && isnan(s.conductance_us), "inv 0x%x", (unsigned)s.invalid);

    /* ---------------- 10. physical-error sensitivities (INFO: these are bench-calibration inputs, not tolerances) */
    printf("INFO P4 sensitivity (relative R error): 1 %% R3/R4 worst case | ADC shunt 6/10/22 MOhm | 1 LSB node | EXC 1 mV low | RET 1 mV high\n");
    for (unsigned i = 1; i < sizeof FX / sizeof FX[0]; i++) {
        double r = FX[i].r, v = p4_node_v(r), worst_tol = 0;
        for (int a = -1; a <= 1; a += 2) for (int b = -1; b <= 1; b += 2) {
            p4_net n = p4_ideal(); n.r_exc *= 1 + 0.01 * a; n.r_sense *= 1 + 0.01 * b;
            double e = fabs(eda_series_skin_ohm(p4_node_v_net(n, r), VREF, P4_RSENSE, P4_REXC) - r) / r; if (e > worst_tol) worst_tol = e;
        }
        double eadc[3]; const double radc[3] = { 6e6, 10e6, 22e6 };
        for (int k = 0; k < 3; k++) { p4_net n = p4_ideal(); n.r_adc = radc[k]; eadc[k] = (eda_series_skin_ohm(p4_node_v_net(n, r), VREF, P4_RSENSE, P4_REXC) - r) / r; }
        double elsb = (eda_series_skin_ohm(v - (double)AFE_ADS_LSB_V, VREF, P4_RSENSE, P4_REXC) - r) / r;
        p4_net ne = p4_ideal(); ne.vexc = VREF - 0.001; double eexc = (eda_series_skin_ohm(p4_node_v_net(ne, r), VREF, P4_RSENSE, P4_REXC) - r) / r;
        p4_net nr = p4_ideal(); nr.vret = 0.001; double eret = (eda_series_skin_ohm(p4_node_v_net(nr, r), VREF, P4_RSENSE, P4_REXC) - r) / r;
        printf("INFO   %-5s %6.2f %% | %+6.2f %+6.2f %+6.2f %% | %+7.4f %% | %+6.3f %% | %+6.3f %%\n", FX[i].name, 100 * worst_tol,
               100 * eadc[0], 100 * eadc[1], 100 * eadc[2], 100 * elsb, 100 * eexc, 100 * eret);
    }
    printf("INFO   maximum electrode current (short, 3.3 V / 430 kOhm): %.3f uA\n", 1e6 * VREF / (P4_REXC + P4_RSENSE));

    /* ---------------- 11. settling after a switch (first-order model: node C to (R_exc + R_skin) || R_sense) */
    { double worst10 = 0, worst12 = 0; const double rs[] = { 0, 100e3, 220e3, 470e3, 1e6, 2.2e6, 4.7e6, 10e6, 20e6 };
      for (unsigned i = 0; i < 9; i++) {
          double v = p4_node_v(rs[i]), rth = par(P4_REXC + rs[i], P4_RSENSE);
          double t10 = rth * 10e-9 * log(v / (0.5 * (double)AFE_ADS_LSB_V)), t12 = rth * 12e-9 * log(v / (0.5 * (double)AFE_ADS_LSB_V));
          if (t10 > worst10) worst10 = t10; if (t12 > worst12) worst12 = t12;
      }
      printf("INFO settling from 0 V to 0.5 LSB (worst over 0-20 MOhm): %.1f ms at 10 nF, %.1f ms at 12 nF (+20 %%); provisional settle 30 ms\n",
             1e3 * worst10, 1e3 * worst12);
      CHECK("p4_nominal_10nF_settles_within_30ms_model", worst10 < 0.030, "%.4f s", worst10); }
}

/* ================================================================== schedule (timing model of the sketch's loop) */
typedef struct {
    double conv_ms, i2c_cfg_ms, i2c_read_ms, loop_ms, ppg_burst_ms, imu_ms, batt_ms, window_ms, imu_verify_ms;
} cost_model;
typedef struct { long frames, frames_valid, min_wrist, min_wrist_steady, discarded, settle_starts; long counts[64]; } sched_result;

/* Mirrors adsService() / edaTickStep() of the P4 sketch: the excitation decision, edx_next_ads_channel(),
   edx_conversion_valid(), eda_frame_* and eda_tick_poll() are the production functions. finger_every_frames > 0
   models a finger slot (switch, settle, finger_conv conversions, switch back) at the start of every Nth frame. */
static sched_result run_schedule(const cost_model *m, double seconds, int finger_every_frames, int finger_conv, double usb_at_s) {
    sched_result R; memset(&R, 0, sizeof R); R.min_wrist = R.min_wrist_steady = 1000;
    edx_state e; g_reset(); edx_init(&e, &HAL, PW_, PF_, EDX_SETTLE_US_DEFAULT);
    eda_tick_clock clk; eda_tick_reset(&clk, 250000);
    eda_frame f; eda_frame_reset(&f); eda_fe_config c; eda_fe_p4_config(&c);
    int64_t now = 0, adsT = 0, lastPpg = 0, lastBatt = 0, lastWin = 0; int busy = 0, ch = 0; uint32_t gen = 0;
    int needSupply = 1, needTemp = 1; long frameCount = 0; double supply = NAN; int in_finger = 0, finger_left = 0;
    int64_t usb_us = usb_at_s > 0 ? (int64_t)(usb_at_s * 1e6) : INT64_MAX; int last_frame_switched = 1;
    while (now < (int64_t)(seconds * 1e6)) {
        int permitted = now < usb_us;
        e.permitted = (uint8_t)permitted;
        /* excitation decision (excitationService) */
        if (!permitted) { if (e.active != EDX_IDLE) { edx_idle(&e, now); last_frame_switched = 1; } }
        else if (in_finger) { if (e.active != EDX_FINGER) { edx_select(&e, EDX_FINGER, now); R.settle_starts++; } }
        else if (e.active != EDX_WRIST) { edx_select(&e, EDX_WRIST, now); R.settle_starts++; last_frame_switched = 1; }
        /* ADS service */
        if (busy && now - adsT >= (int64_t)(m->conv_ms * 1000)) {
            busy = 0; now += (int64_t)(m->i2c_read_ms * 1000);
            int16_t code = code_of(1.5);
            if (ch == 0) { if (edx_conversion_valid(&e, EDX_WRIST, gen, adsT)) eda_frame_add_node_code(&f, code); else R.discarded++; }
            else if (ch == 3) { eda_frame_add_supply_code(&f, code_of(VREF)); supply = VREF; needSupply = 0; }
            else if (ch == 1) needTemp = 0;
            else if (ch == 2) { if (finger_left > 0 && --finger_left == 0) in_finger = 0; }
        }
        if (!busy) {
            int next;
            if (in_finger) next = edx_node_ready(&e, EDX_FINGER, now) ? 2 : -1;
            else next = edx_next_ads_channel(needSupply, needTemp, !isnan(supply), edx_node_ready(&e, EDX_WRIST, now));
            if (next >= 0) { ch = next; gen = e.generation; now += (int64_t)(m->i2c_cfg_ms * 1000); adsT = now; busy = 1; }
        }
        /* other services (worst-case costs) */
        if (now - lastPpg >= 20000) { lastPpg = now; now += (int64_t)(m->ppg_burst_ms * 1000) + (int64_t)(m->imu_ms * 1000); }
        if (now - lastBatt >= 1000000) { lastBatt = now; now += (int64_t)(m->batt_ms * 1000) + (int64_t)(m->imu_verify_ms * 1000); }
        if (now - lastWin >= 5000000) { lastWin = now; now += (int64_t)(m->window_ms * 1000); }
        /* EDA tick */
        int64_t first = 0, skipped = 0;
        int n = eda_tick_poll(&clk, now, 41, &first, &skipped);
        if (n > 0) {
            eda_sample s = eda_frame_finish(&f, &c);
            (void)s;
            if (R.frames > 4) {                                 /* after start-up */
                if (f.n_node < R.min_wrist) R.min_wrist = f.n_node;
                if (!last_frame_switched && f.n_node < R.min_wrist_steady) R.min_wrist_steady = f.n_node;
                if (f.n_node >= c.min_node_conversions && f.have_supply) R.frames_valid++;
                if (f.n_node < 64) R.counts[f.n_node]++;
            }
            R.frames++; last_frame_switched = 0;
            eda_frame_reset(&f); needSupply = 1; if (++frameCount % 4 == 0) needTemp = 1;
            if (finger_every_frames > 0 && frameCount % finger_every_frames == 0 && permitted) { in_finger = 1; finger_left = finger_conv; last_frame_switched = 1; }
        }
        now += (int64_t)(m->loop_ms * 1000);
    }
    return R;
}

static void test_schedule(void) {
    /* ASSUMED costs: ADS1115 128 SPS = 7.8 ms, the sketch waits 9 ms; I2C at 400 kHz; a full 16-sample MAX30100 FIFO
       burst (64 data bytes) ~1.8 ms; motion sample (motion_sensor.h: 6-byte data read + ACCEL_CONFIG check read)
       ~0.3 / 0.5 ms; motion configuration verification once per second (5 single-register reads) ~0.4 / 0.8 ms;
       battery burst 16 ADC reads ~1 ms; the window computation of the inference pipeline is NOT measured on the C3 -
       25 ms is assumed here as a pessimistic placeholder. */
    cost_model typ = { 9.0, 0.15, 0.15, 0.05, 0.9, 0.3, 0.0, 5.0, 0.4 };
    cost_model worst = { 9.0, 0.20, 0.20, 0.10, 1.8, 0.5, 1.0, 25.0, 0.8 };
    sched_result a = run_schedule(&typ, 120, 0, 0, -1), b = run_schedule(&worst, 120, 0, 0, -1);
    printf("INFO timing model, wrist only, typical costs: node conversions per frame min %ld (steady %ld), %ld/%ld frames valid\n",
           a.min_wrist, a.min_wrist_steady, a.frames_valid, a.frames - 5);
    printf("INFO timing model, wrist only, worst-case costs: min %ld (steady %ld), %ld/%ld frames valid\n",
           b.min_wrist, b.min_wrist_steady, b.frames_valid, b.frames - 5);
    { char line[512]; int o = 0; for (int k = 0; k < 40; k++) if (b.counts[k]) o += snprintf(line + o, sizeof line - o, " %d:%ld", k, b.counts[k]);
      printf("INFO   worst-case histogram (conversions:frames)%s\n", line); }
    CHECK("wrist_frames_keep_the_19_conversion_minimum_typical", a.min_wrist_steady >= 19 && a.frames_valid == a.frames - 5, "min %ld valid %ld/%ld", a.min_wrist_steady, a.frames_valid, a.frames - 5);
    CHECK("wrist_frames_keep_the_19_conversion_minimum_worst_case", b.min_wrist_steady >= 19, "min %ld", b.min_wrist_steady);
    /* 120 s run, first tick at 250 ms, loop ends before t = 120 s: 479 ticks = 4 Hz exactly */
    CHECK("wrist_rate_is_4_hz", a.frames == 479 && b.frames == 479, "frames %ld %ld", a.frames, b.frames);
    CHECK("no_conversion_discarded_in_steady_wrist_operation", a.discarded == 0 && b.discarded == 0, "%ld %ld", a.discarded, b.discarded);
    CHECK("single_settle_at_start", a.settle_starts == 1, "%ld", a.settle_starts);

    /* finger slot budget: one slot (switch, 30 ms settle, 4 conversions, switch back, 30 ms settle) per 4 s */
    sched_result fsl = run_schedule(&typ, 120, 16, 4, -1);
    printf("INFO finger slot every 4 s (4 finger conversions): wrist frames valid %ld/%ld, min wrist conversions %ld\n",
           fsl.frames_valid, fsl.frames - 5, fsl.min_wrist);
    CHECK("finger_slot_would_invalidate_wrist_frames", fsl.min_wrist < 19 && fsl.frames_valid < fsl.frames - 5,
          "min %ld valid %ld/%ld (if this fails, the budget argument for disabling finger acquisition no longer holds)", fsl.min_wrist, fsl.frames_valid, fsl.frames - 5);
    double settle_ms = 2 * EDX_SETTLE_US_DEFAULT / 1000.0, conv = typ.conv_ms + typ.i2c_cfg_ms + typ.i2c_read_ms;
    printf("INFO finger budget: two settles %.0f ms of a 250 ms frame leave at most %.1f conversion slots of %.2f ms, before the reference, NTC and finger conversions; the frame needs 19 wrist conversions\n",
           settle_ms, (250.0 - settle_ms) / conv, conv);

    /* USB insertion at t = 30.1 s: excitation off at once, the in-flight conversion is discarded, no node conversion after */
    sched_result u = run_schedule(&typ, 40, 0, 0, 30.1);
    CHECK("usb_insertion_stops_node_conversions", u.frames_valid <= 4 * 30 && u.discarded <= 1, "valid %ld discarded %ld", u.frames_valid, u.discarded);
}

/* ================================================================== power */
static void test_power(void) {
    power_safety p; uint32_t t = 0;
    ps_init(&p, NULL, 1, 0, t);
    CHECK("starts_inhibited", !ps_service(&p, t) && (p.reasons & PS_R_USB_UNKNOWN) && (p.reasons & PS_R_BATTERY_UNKNOWN), "r 0x%x", (unsigned)p.reasons);
    /* battery-only: USB absent, battery 3.9 V */
    for (int k = 0; k < 30; k++) { t += 500; ps_note_usb(&p, 0, 0, t); if (k % 2 == 0) ps_note_battery(&p, 3900, t); ps_service(&p, t); }
    CHECK("battery_only_permitted_after_debounce_and_dwell", p.permitted && p.reasons == 0, "r 0x%x", (unsigned)p.reasons);
    { power_safety q; uint32_t u = 0; ps_init(&q, NULL, 1, 0, u); int first = -1;
      for (int k = 0; k < 40 && first < 0; k++) { u += 500; ps_note_usb(&q, 0, 0, u); if (k % 2 == 0) ps_note_battery(&q, 3900, u); if (ps_service(&q, u)) first = (int)u; }
      printf("INFO first permission after boot (USB absent, 3.9 V, 1 Hz battery readings): %d ms\n", first);
      CHECK("not_permitted_before_battery_dwell", first >= 10000, "%d", first); }
    uint32_t ep = p.epoch;
    t += 10; ps_note_usb(&p, 1, -1, t);
    CHECK("usb_present_inhibits_immediately", !ps_service(&p, t) && (p.reasons & PS_R_USB_PRESENT) && p.epoch == ep + 1, "r 0x%x", (unsigned)p.reasons);
    t += 10; ps_note_usb(&p, 0, 0, t);
    CHECK("usb_removal_needs_debounce", !ps_service(&p, t) && (p.reasons & PS_R_USB_SETTLING), "r 0x%x", (unsigned)p.reasons);
    for (int k = 0; k < 3; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3900, t); }
    CHECK("usb_removal_released_after_2_s", ps_service(&p, t), "r 0x%x", (unsigned)p.reasons);
    t += 10; ps_note_usb(&p, 0, 1, t);
    CHECK("usb_host_seen_while_det_absent_is_unknown", !ps_service(&p, t) && (p.reasons & PS_R_USB_UNKNOWN) && p.host_conflicts == 1, "r 0x%x", (unsigned)p.reasons);
    t += 10; ps_note_usb(&p, -1, -1, t);
    CHECK("unreadable_usb_is_unknown", !ps_service(&p, t) && (p.reasons & PS_R_USB_UNKNOWN), "x");
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3900, t); }
    ps_service(&p, t);
    CHECK("recovers_from_unknown_after_debounce", p.permitted, "r 0x%x", (unsigned)p.reasons);

    /* low battery: filtered < 3.40 V inhibits; release only >= 3.50 V for 10 s */
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3380, t); }
    CHECK("low_battery_inhibits", !ps_service(&p, t) && (p.reasons & PS_R_BATTERY_LOW) && p.low_events == 1, "r 0x%x f %u", (unsigned)p.reasons, (unsigned)p.batt_filtered_mv);
    for (int k = 0; k < 20; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3450, t); }
    CHECK("hysteresis_band_does_not_release", !ps_service(&p, t) && (p.reasons & PS_R_BATTERY_LOW), "x");
    int released_at = -1;
    for (int k = 0; k < 20; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3600, t); if (ps_service(&p, t) && released_at < 0) released_at = k; }
    /* 4-reading mean from 3450 mV crosses 3500 mV at the 2nd 3600 mV reading (k = 1), then 10 s dwell: k = 11 */
    CHECK("release_after_dwell_above_release_level", released_at == 11, "released at %d s", released_at);
    /* a single dip inside the dwell restarts it */
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3300, t); }
    ps_service(&p, t);
    int osc = 0, prev = p.permitted;
    for (int k = 0; k < 200; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 3400 + (k % 2 ? 60 : -60), t); ps_service(&p, t); if (p.permitted != prev) osc++; prev = p.permitted; }
    CHECK("noise_around_threshold_does_not_oscillate", osc <= 1, "transitions %d", osc);
    /* invalid and stale readings */
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 4000, t); }
    for (int k = 0; k < 12; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 4000, t); }
    ps_service(&p, t);
    int was = p.permitted;
    t += 10; ps_note_battery(&p, 9000, t);
    CHECK("implausible_reading_clears_filter_and_inhibits", was && !ps_service(&p, t) && (p.reasons & PS_R_BATTERY_UNKNOWN), "was %d r 0x%x", was, (unsigned)p.reasons);
    t += 10; ps_note_battery(&p, -1, t);
    CHECK("adc_error_counts_invalid", p.invalid_readings == 2, "%u", (unsigned)p.invalid_readings);
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); ps_note_battery(&p, 4000, t); }
    ps_service(&p, t);
    int ok_before_stale = p.permitted;
    for (int k = 0; k < 4; k++) { t += 1000; ps_note_usb(&p, 0, 0, t); }
    CHECK("stale_battery_reading_inhibits", ok_before_stale && !ps_service(&p, t) && (p.reasons & PS_R_BATTERY_UNKNOWN), "r 0x%x", (unsigned)p.reasons);
    /* not sensed / bench */
    power_safety n; ps_init(&n, NULL, 0, 0, 0);
    for (int k = 0; k < 30; k++) { ps_note_usb(&n, 0, 0, (uint32_t)k * 1000); ps_note_battery(&n, 3900, (uint32_t)k * 1000); }
    CHECK("not_sensed_never_permits", !ps_service(&n, 30000) && (n.reasons & PS_R_NOT_SENSED), "x");
    power_safety b; ps_init(&b, NULL, 0, 1, 0); ps_note_usb(&b, 1, 1, 10);
    CHECK("bench_override_permits_but_reports", ps_service(&b, 20) && (b.reasons & PS_R_USB_PRESENT) && (b.reasons & PS_R_NOT_SENSED), "r 0x%x", (unsigned)b.reasons);
    CHECK("battery_state_names", !strcmp(ps_battery_state(&n), "low") || !strcmp(ps_battery_state(&n), "unknown") || !strcmp(ps_battery_state(&n), "ok"), "%s", ps_battery_state(&n));
    /* no battery divider fitted (as-built P4): capability absent, distinct from a temporary failure (unknown) and from
       a measured low voltage (low); readings are refused, never substituted, and the interlock is never released */
    {   ps_config nf; ps_default_config(&nf); nf.battery_fitted = 0;
        power_safety f; uint32_t u = 0; ps_init(&f, &nf, 1, 0, u);
        CHECK("not_fitted_initial_reasons", (f.reasons & PS_R_BATTERY_NOT_FITTED) && !(f.reasons & (PS_R_BATTERY_UNKNOWN | PS_R_BATTERY_LOW)),
              "r 0x%x", (unsigned)f.reasons);
        int ever = 0;
        for (int k = 0; k < 120; k++) { u += 500; ps_note_usb(&f, 0, 0, u); ps_note_battery(&f, 3900, u); if (ps_service(&f, u)) ever = 1; }
        CHECK("not_fitted_never_permits_with_usb_absent", !ever && !f.permitted && f.reasons == PS_R_BATTERY_NOT_FITTED && f.epoch == 0,
              "ever %d r 0x%x epoch %u", ever, (unsigned)f.reasons, (unsigned)f.epoch);
        CHECK("not_fitted_refuses_every_reading", f.unfitted_readings == 120 && !f.batt_have && f.batt_n == 0 && f.batt_filtered_mv == 0 &&
              f.invalid_readings == 0 && f.low_events == 0, "unfitted %u have %d n %d mv %u",
              (unsigned)f.unfitted_readings, f.batt_have, f.batt_n, (unsigned)f.batt_filtered_mv);
        CHECK("not_fitted_state_distinct_from_unknown_and_low", !strcmp(ps_battery_state(&f), "not_fitted"), "%s", ps_battery_state(&f));
        u += 10; ps_note_usb(&f, 1, -1, u);
        CHECK("not_fitted_usb_present_reports_both_reasons", !ps_service(&f, u) && (f.reasons & PS_R_USB_PRESENT) && (f.reasons & PS_R_BATTERY_NOT_FITTED),
              "r 0x%x", (unsigned)f.reasons);
        power_safety fb; ps_init(&fb, &nf, 1, 1, 0); ps_note_usb(&fb, 0, 0, 10);
        CHECK("not_fitted_bench_override_permits_but_reports", ps_service(&fb, 20) && (fb.reasons & PS_R_BATTERY_NOT_FITTED) &&
              !strcmp(ps_battery_state(&fb), "not_fitted"), "r 0x%x", (unsigned)fb.reasons);
        power_safety g; ps_init(&g, NULL, 1, 0, 0); ps_note_battery(&g, 3900, 10); ps_service(&g, 20);
        CHECK("fitted_board_never_reports_not_fitted", !(g.reasons & PS_R_BATTERY_NOT_FITTED) && (g.reasons & PS_R_BATTERY_UNKNOWN) &&
              !strcmp(ps_battery_state(&g), "unknown") && g.unfitted_readings == 0, "r 0x%x %s", (unsigned)g.reasons, ps_battery_state(&g)); }
    /* 2^32 ms wrap */
    power_safety w; uint32_t tw = 0xFFFFF000u; ps_init(&w, NULL, 1, 0, tw);
    for (int k = 0; k < 30; k++) { tw += 500; ps_note_usb(&w, 0, 0, tw); if (k % 2 == 0) ps_note_battery(&w, 3900, tw); ps_service(&w, tw); }
    CHECK("timing_correct_across_millis_wrap", w.permitted, "r 0x%x", (unsigned)w.reasons);
}

/* ================================================================== io */
static void test_io(void) {
    CHECK("led_power_inhibit_has_priority", si_select(1, 1, REL_MONITORING_READY) == SI_POWER_INHIBIT, "x");
    CHECK("led_fault_over_state", si_select(0, 1, REL_MONITORING_READY) == SI_FAULT, "x");
    CHECK("led_states", si_select(0, 0, REL_STARTUP) == SI_STARTUP && si_select(0, 0, REL_CALIBRATING) == SI_CALIBRATION &&
          si_select(0, 0, REL_MONITORING_READY) == SI_READY && si_select(0, 0, REL_DEGRADED_SIGNAL) == SI_DEGRADED &&
          si_select(0, 0, REL_SENSOR_FAULT) == SI_FAULT && si_select(0, 0, REL_LATCHED_FAULT) == SI_FAULT &&
          si_select(0, 0, REL_CALIBRATION_REQUIRED) == SI_CALIBRATION && si_select(0, 0, REL_CALIBRATION_REJECTED) == SI_CALIBRATION &&
          si_select(0, 0, REL_WARMUP) == SI_CALIBRATION && si_select(0, 0, REL_RECOVERY) == SI_DEGRADED, "x");
    { int all = 1; for (int st = 0; st < REL_STATE_COUNT; st++) { si_pattern q = si_select(0, 0, st);
          if (q == SI_OFF || q == SI_POWER_INHIBIT || (q == SI_READY) != (st == REL_MONITORING_READY)) all = 0; }
      CHECK("led_every_state_mapped_ready_only_in_monitoring_ready", all, "x"); }
    CHECK("led_state_order_matches_reliability_manager", REL_STARTUP == 0 && REL_WARMUP == 4 && REL_MONITORING_READY == 5 &&
          REL_DEGRADED_SIGNAL == 6 && REL_RECOVERY == 8, "x");
    int on = 0; for (uint32_t t = 0; t < 4000; t++) on += si_level(SI_READY, t);
    CHECK("led_ready_heartbeat_duty", on == 50, "%d", on);
    CHECK("led_off_pattern_is_dark", si_level(SI_OFF, 123) == 0, "x");

    event_button b; eb_init(&b); eb_event e; uint32_t t = 0;
    eb_sample(&b, 0, t);
    for (int k = 0; k < 5; k++) { t += 5; eb_sample(&b, k % 2, t); }          /* bounce shorter than 30 ms */
    t += 5; eb_sample(&b, 0, t);
    CHECK("bounce_produces_no_event", !eb_pop(&b, &e), "x");
    for (int k = 0; k < 8; k++) { t += 5; eb_sample(&b, 1, t); }
    CHECK("debounced_press_event", eb_pop(&b, &e) && e.kind == EB_PRESS && e.seq == 0, "kind %d", e.kind);
    for (int k = 0; k < 8; k++) { t += 5; eb_sample(&b, 0, t); }
    CHECK("release_event", eb_pop(&b, &e) && e.kind == EB_RELEASE, "x");
    eb_init(&b); t = 0; eb_sample(&b, 1, t);                                   /* pressed at boot (strapping) */
    for (int k = 0; k < 100; k++) { t += 5; eb_sample(&b, 1, t); }
    for (int k = 0; k < 10; k++) { t += 5; eb_sample(&b, 0, t); }
    CHECK("press_held_through_boot_is_ignored", !eb_pop(&b, &e), "x");
    for (int k = 0; k < 10; k++) { t += 5; eb_sample(&b, 1, t); }
    CHECK("next_press_after_boot_release_counts", eb_pop(&b, &e) && e.kind == EB_PRESS, "x");
    for (int k = 0; k < 2100; k++) { t += 5; eb_sample(&b, 1, t); }
    CHECK("stuck_button_flagged", b.stuck && b.stuck_events == 1, "x");
    for (int k = 0; k < 10; k++) { t += 5; eb_sample(&b, 0, t); }
    CHECK("stuck_release_produces_no_event_and_clears", !eb_pop(&b, &e) && !b.stuck, "x");
    eb_init(&b); t = 0; eb_sample(&b, 0, t);
    for (int n = 0; n < 20; n++) { for (int k = 0; k < 8; k++) { t += 5; eb_sample(&b, 1, t); } for (int k = 0; k < 8; k++) { t += 5; eb_sample(&b, 0, t); } }
    int popped = 0; while (eb_pop(&b, &e)) popped++;
    CHECK("queue_bounded_and_overflow_counted", popped == EB_QUEUE && b.dropped == 40 - EB_QUEUE, "popped %d dropped %u", popped, (unsigned)b.dropped);
}

/* ================================================================== pipeline: two topologies, same physiology */
static double pulse_shape(double t, double hr) {
    double ph = fmod(t * hr / 60.0, 1.0), d = ph - 0.2;
    return ph < 0.2 ? exp(-0.5 * (d / 0.06) * (d / 0.06)) : exp(-0.5 * (d / 0.2) * (d / 0.2));
}
static double eda_true_us(double t, int stress) {
    double level = stress ? 3.0 : 2.0, every = stress ? 5.0 : 30.0, amp = stress ? 0.15 : 0.05;
    double ph = fmod(t, every);
    return level + 0.002 * sin(2 * M_PI * t / 97.0) + amp * (1.0 - exp(-ph / 0.7)) * exp(-ph / 3.0) * 2.0;
}

static void test_pipeline(void) {
    static inference_pipeline P[2]; ip_config ic; ip_default_config(&ic); ic.imu_present = 1;
    ip_init(&P[0], &ic); ip_init(&P[1], &ic);
    ip_ppg_status ps; memset(&ps, 0, sizeof ps);
    ps.clock_locked = 1; ps.rate_plausible = 1; ps.rate_hz = 64.0f;
    ps.last_contact_loss_us = ps.last_saturation_us = ps.last_discontinuity_us = INT64_MIN;
    float zd = devkit_zero();     /* DevKit: zero step measures the ADC loading; P4: ideal network, offset 0 V */
    long nb = 0, windows = 0, both_valid = 0, dec_agree = 0, scr_agree = 0; double max_dg = 0, max_slope = 0, max_logit = 0;
    double max_dg_rel = 0;
    auralis_inference_status st[2];
    g_rng = 99;
    for (long n = 1; n <= 4 * 900; n++) {
        double t = n / 4.0; int stress = t > 600 && t < 780;
        for (int k = 0; k < 16; k++, nb++) {
            ppg_out_sample o; o.t_us = nb * PPG_FE_GRID_US; o.flags = 0;
            o.value = (float)(300.0 * pulse_shape(nb / 64.0, stress ? 105 : 66) + 2.0 * nrand());
            ip_push_bvp(&P[0], &o); ip_push_bvp(&P[1], &o);
        }
        for (int k = 0; k < 8; k++) { float m = (float)(1.0 + 0.01 * nrand()); ip_push_motion(&P[0], m); ip_push_motion(&P[1], m); }
        double g = eda_true_us(t, stress), r = 1e6 / g;
        double noise[25]; for (int i = 0; i < 25; i++) noise[i] = 2.0 * nrand();   /* same ADC noise in LSB for both */
        eda_sample s[2]; int got[2];
        for (int k = 0; k < 2; k++) {
            eda_frame f; eda_frame_reset(&f); eda_frame_add_supply_code(&f, code_of(VREF));
            double v = k == 0 ? devkit_node_v(r) : p4_node_v(r);
            for (int i = 0; i < 25; i++) eda_frame_add_node_code(&f, code_of(v + noise[i] * (double)AFE_ADS_LSB_V));
            eda_fe_config c;
            if (k == 0) { eda_fe_default_config(&c); c.zero_us = zd; } else eda_fe_p4_config(&c);
            s[k] = eda_frame_finish(&f, &c);
            got[k] = ip_push_eda(&P[k], &s[k], n * 250000LL, &ps, &st[k]);
        }
        if (!s[0].invalid && !s[1].invalid) {
            double d = fabs(s[0].conductance_us - s[1].conductance_us);
            if (d > max_dg) max_dg = d;
            if (d / g > max_dg_rel) max_dg_rel = d / g;
        }
        if (got[0] && got[1]) {
            windows++;
            if (st[0].inference == AURALIS_INFERENCE_VALID && st[1].inference == AURALIS_INFERENCE_VALID) {
                both_valid++;
                if (st[0].window_alert == st[1].window_alert && st[0].smoothed_alert == st[1].smoothed_alert) dec_agree++;
                if (st[0].scr_count_rel == st[1].scr_count_rel) scr_agree++;
                double ds = fabs(st[0].eda_slope_rel - st[1].eda_slope_rel); if (ds > max_slope) max_slope = ds;
                double dl = fabs(st[0].logit - st[1].logit); if (dl > max_logit) max_logit = dl;
            }
        }
    }
    printf("INFO two-topology replay (900 s synthetic, 3 min synthetic stress segment; ADC noise 2 LSB identical in both):\n");
    printf("INFO   per-sample |G_devkit - G_p4| max %.5f uS (%.3f %% of G); windows %ld, valid in both %ld\n", max_dg, 100 * max_dg_rel, windows, both_valid);
    printf("INFO   decisions agree %ld/%ld, scr_count_rel equal %ld/%ld, max |d eda_slope_rel| %.4f, max |d logit| %.4f\n",
           dec_agree, both_valid, scr_agree, both_valid, max_slope, max_logit);
    CHECK("same_physiology_same_units_within_quantisation", max_dg_rel < 0.002, "max rel %.5f", max_dg_rel);
    CHECK("both_topologies_reach_valid_windows", both_valid > 50 && P[0].cal_state == AURALIS_CAL_VALID && P[1].cal_state == AURALIS_CAL_VALID, "valid %ld", both_valid);
    CHECK("model_contract_unchanged", AURALIS_N_FEATURES == 3 && AURALIS_FS_EDA_HZ == 4 && AURALIS_FS_BVP_HZ == 64 && AURALIS_WINDOW_S == 30 && AURALIS_STEP_S == 5,
          "features %d", AURALIS_N_FEATURES);
    CHECK("decisions_agree_between_topologies", dec_agree == both_valid, "%ld/%ld (quantisation can flip a borderline window; investigate before relaxing)", dec_agree, both_valid);
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    int all = !strcmp(g, "all");
    if (all || !strcmp(g, "excitation")) test_excitation();
    if (all || !strcmp(g, "conversion")) test_conversion();
    if (all || !strcmp(g, "schedule"))   test_schedule();
    if (all || !strcmp(g, "power"))      test_power();
    if (all || !strcmp(g, "io"))         test_io();
    if (all || !strcmp(g, "pipeline"))   test_pipeline();
    printf("perfboard_tests: %d passed, %d failed\n", g_pass, g_fail);
    return g_fail > 100 ? 100 : g_fail;
}
