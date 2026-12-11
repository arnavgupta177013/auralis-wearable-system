/*
 * device_verification.h - portable verification and benchmark harness for the production inference code.
 * Compiled into the DIAGNOSTIC firmware build only (auralis_model_d.ino with AURALIS_DIAGNOSTIC_BUILD=1) and into the
 * host test program test/device_verification_host.c. Plain C99 (also valid C++), no Arduino code, no heap.
 *
 * What it runs, always through the production headers (stress_lr_D_w30.h, auralis_features.h, inference_pipeline.h,
 * ppg_frontend.h, eda_frontend.h, max30100_fifo.h, acquisition_schedule.h); nothing here re-implements them:
 *   model_parity   frozen model on SYNTHETIC feature vectors (normal, threshold boundary, extreme, non-finite)
 *   gate_cases     window eligibility and reason codes (inference_pipeline.h ip__window on constructed states)
 *   alert_seqs     4-of-5 smoother and alert-state transitions over sequences of valid / withheld windows
 *   cal_cases      calibration acceptance / rejection rules (ip__cal_evaluate on constructed statistics)
 *   e2e            end-to-end scenarios: integer-exact synthetic signals through a simulated MAX30100 FIFO and
 *                  simulated ADS1115 frames (or straight onto the 64 Hz grid) into the production pipeline, with
 *                  injected faults (contact loss, saturation, overflow, I2C failure, silence, stalls, EDA faults)
 *   benchmarks     latency kernels (cycle counts) for model inference, feature extraction, feature-to-decision,
 *                  sample processing and calibration, on the same synthetic workload
 * Expected values come from software/ml-models/wesad_edge_model/src/device_reference_vectors.py (independent Python
 * reference) and firmware/esp32/verification/device_reference_v1.json; the host evidence parser
 * (firmware/esp32/tools/device_evidence.py) recomputes every verdict from the emitted records.
 *
 * Every input is SYNTHETIC. Nothing here is evidence about real sensors, skin or physiology. Stress detection only
 * (WESAD laboratory stressor); not panic or anxiety detection, not a medical device.
 *
 * Output: one line per record, "AUR1 <json> *<crc32>" (schema auralis.device-evidence, version 1); the CRC-32
 * (IEEE, as zlib.crc32) covers the JSON text. Lines are written through a caller-supplied sink.
 */
#ifndef AURALIS_DEVICE_VERIFICATION_H
#define AURALIS_DEVICE_VERIFICATION_H

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "inference_pipeline.h"
#include "reliability_manager.h"
#include "alert_manager.h"
#include "progress_watchdog.h"
#include "power_safety.h"
#include "max30100_fifo.h"
#include "acquisition_schedule.h"
#include "firmware_identity.h"

/* Called every 64 simulated EDA periods (16 s of simulated signal), never inside a timed region. The device blocks
   briefly so that lower-priority tasks run (the ESP32-C3 has a single core). */
#ifndef DV_YIELD
#define DV_YIELD() ((void)0)
#endif

#define DV_SCHEMA          "auralis.device-evidence"
#define DV_SCHEMA_VERSION  1
#define DV_LINE_MAX        4096             /* worst-case record: device status with the hardware object ~3.2 kB (status-max test) */
#define DV_MAX_DEPTH       6                /* record > ds > hardware > power > interlock[]: 5 */

/* Cycle counter for the benchmarks. The device defines DV_CYCLES() (CPU cycle counter) and DV_TIMER_NAME before
   including this file. The host default is a SYNTHETIC counter: it only exercises the statistics plumbing. */
#ifndef DV_CYCLES
static uint32_t dv_synthetic_cycles_state = 0;
static inline uint32_t dv_synthetic_cycles(void) {
    dv_synthetic_cycles_state += 5u + ((dv_synthetic_cycles_state >> 4) & 7u);
    return dv_synthetic_cycles_state;
}
#define DV_CYCLES() dv_synthetic_cycles()
#define DV_TIMER_NAME "synthetic"
#endif

/* ================================================================== record output */
typedef void (*dv_sink_fn)(const char *line, void *ctx);

typedef struct {
    dv_sink_fn sink; void *ctx;
    uint32_t seq;
    char line[DV_LINE_MAX]; int len; int overflow;
    int first[DV_MAX_DEPTH]; int depth;
} dv_out;

static inline void dv_out_init(dv_out *o, dv_sink_fn sink, void *ctx) {
    memset(o, 0, sizeof *o); o->sink = sink; o->ctx = ctx;
}

static inline uint32_t dv_crc32(const char *s, int n) {
    uint32_t c = 0xFFFFFFFFu;
    for (int i = 0; i < n; i++) {
        c ^= (uint8_t)s[i];
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return c ^ 0xFFFFFFFFu;
}

static inline void dv__put(dv_out *o, const char *s) {
    int n = (int)strlen(s);
    if (o->len + n >= DV_LINE_MAX - 16) { o->overflow = 1; return; }
    memcpy(o->line + o->len, s, (size_t)n); o->len += n; o->line[o->len] = 0;
}
static inline void dv__key(dv_out *o, const char *k) {
    if (!o->first[o->depth]) dv__put(o, ",");
    o->first[o->depth] = 0;
    if (k) { dv__put(o, "\""); dv__put(o, k); dv__put(o, "\":"); }
}
static inline void dv_begin(dv_out *o, const char *type) {
    char b[48];
    o->len = 0; o->overflow = 0; o->depth = 0; o->first[0] = 1;
    dv__put(o, "AUR1 {");
    snprintf(b, sizeof b, "%lu", (unsigned long)o->seq);
    dv__key(o, "seq"); dv__put(o, b);
    dv__key(o, "type"); dv__put(o, "\""); dv__put(o, type); dv__put(o, "\"");
}
static inline void dv_i(dv_out *o, const char *k, long v) { char b[24]; snprintf(b, sizeof b, "%ld", v); dv__key(o, k); dv__put(o, b); }
static inline void dv_u(dv_out *o, const char *k, unsigned long v) { char b[24]; snprintf(b, sizeof b, "%lu", v); dv__key(o, k); dv__put(o, b); }
static inline void dv_x(dv_out *o, const char *k, unsigned long v) { char b[24]; snprintf(b, sizeof b, "\"%08lx\"", v); dv__key(o, k); dv__put(o, b); }
static inline void dv_b(dv_out *o, const char *k, int v) { dv__key(o, k); dv__put(o, v ? "true" : "false"); }
static inline void dv_null(dv_out *o, const char *k) { dv__key(o, k); dv__put(o, "null"); }
static inline void dv_s(dv_out *o, const char *k, const char *v) { dv__key(o, k); dv__put(o, "\""); dv__put(o, v); dv__put(o, "\""); }
/* float32 value, round-trip exact (%.9g); non-finite as the strings "nan", "inf", "-inf" (evidence records) */
static inline void dv_f(dv_out *o, const char *k, double v) {
    char b[32];
    if (v != v) snprintf(b, sizeof b, "\"nan\"");
    else if (isinf(v)) snprintf(b, sizeof b, v > 0 ? "\"inf\"" : "\"-inf\"");
    else snprintf(b, sizeof b, "%.9g", v);
    dv__key(o, k); dv__put(o, b);
}
/* nullable number (telemetry): not finite -> null, never 0 */
static inline void dv_fn(dv_out *o, const char *k, double v) {
    if (!isfinite(v)) { dv_null(o, k); return; }
    char b[32]; snprintf(b, sizeof b, "%.9g", v); dv__key(o, k); dv__put(o, b);
}
static inline void dv_obj(dv_out *o, const char *k) { dv__key(o, k); dv__put(o, "{"); if (o->depth < DV_MAX_DEPTH - 1) o->depth++; else o->overflow = 1; o->first[o->depth] = 1; }
static inline void dv_arr(dv_out *o, const char *k) { dv__key(o, k); dv__put(o, "["); if (o->depth < DV_MAX_DEPTH - 1) o->depth++; else o->overflow = 1; o->first[o->depth] = 1; }
static inline void dv_close_obj(dv_out *o) { dv__put(o, "}"); if (o->depth > 0) o->depth--; }
static inline void dv_close_arr(dv_out *o) { dv__put(o, "]"); if (o->depth > 0) o->depth--; }
static inline void dv_end(dv_out *o) {
    if (o->overflow) {                               /* bounded: replace by an explicit error record */
        o->len = 0; o->overflow = 0; o->depth = 0; o->first[0] = 1;
        char b[48]; dv__put(o, "AUR1 {"); snprintf(b, sizeof b, "%lu", (unsigned long)o->seq);
        dv__key(o, "seq"); dv__put(o, b); dv__key(o, "type"); dv__put(o, "\"error\""); dv_s(o, "error", "line_overflow");
    }
    dv__put(o, "}");
    uint32_t c = dv_crc32(o->line + 5, o->len - 5);
    char b[16]; snprintf(b, sizeof b, " *%08lx", (unsigned long)c);
    memcpy(o->line + o->len, b, strlen(b) + 1); o->len += (int)strlen(b);
    o->sink(o->line, o->ctx);
    o->seq++;
}

/* ================================================================== identities (firmware_identity.h) */
static inline uint32_t dv_f32_bits(float f) { return auralis_f32_bits(f); }
static inline float dv_bits_f32(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }
static inline uint32_t dv_model_digest(void) { return auralis_model_digest(); }

/* ================================================================== deterministic integer signal generator */
typedef struct { uint32_t s; } dv_lcg;
static inline uint32_t dv_lcg_next(dv_lcg *g) { g->s = g->s * 1664525u + 1013904223u; return g->s; }
/* uniform integer in [-amp, amp]; draws nothing when amp <= 0 (the Python reference does the same) */
static inline int32_t dv_noise(dv_lcg *g, int32_t amp) {
    if (amp <= 0) return 0;
    return (int32_t)((dv_lcg_next(g) >> 16) % (uint32_t)(2 * amp + 1)) - amp;
}

/* ---- the generated reference data (tables, vectors, cases, scenarios) ---- */
enum { DV_CAT_NORMAL = 0, DV_CAT_BOUNDARY, DV_CAT_EXTREME, DV_CAT_NONFINITE };
typedef struct { uint32_t x[3]; uint32_t z_ref; uint8_t d_ref; uint8_t ambiguous; uint8_t category; } dv_model_vector;

typedef struct {
    uint8_t phase, calibrated;
    uint32_t hr, slope, scr, quality; int16_t n_beats; uint32_t eda_range, eda_mean;   /* float32 bits */
    uint8_t bvp_full, eda_level;          /* eda_level: 0 < 30 s since reset, 1 >= 30 s, 2 >= settle + 30 s */
    uint8_t contact, saturation, discontinuity, stale, flat_railed, clock_locked, rate_plausible, eda_invalid_recent;
    uint8_t exp_inference; uint32_t exp_reasons; uint8_t exp_window_alert;
} dv_gate_case;

/* alert-sequence step codes */
enum { DV_STEP_VALID_LOW = 0, DV_STEP_VALID_HIGH, DV_STEP_WITHHELD_HIGH, DV_STEP_WITHHELD_LOW, DV_STEP_NOT_READY_HIGH };
typedef struct { uint16_t first, count; } dv_alert_seq;     /* into DV_ALERT_STEPS / DV_ALERT_EXPECT */

typedef struct {
    uint8_t cal_ok; uint32_t sigma_lp, sigma_ph, raw_min, raw_max, raw_mean; uint16_t raw_n;
    uint16_t windows, ppg_bad, motion, motion_unknown; uint8_t imu_present;
    uint32_t exp_bits;
} dv_cal_case;

enum {
    DV_EV_STRESS = 1, DV_EV_PPG_NO_CONTACT, DV_EV_PPG_SATURATE, DV_EV_PPG_FLAT, DV_EV_PPG_SILENT, DV_EV_PPG_CORRUPT,
    DV_EV_FIFO_STALL, DV_EV_PPG_I2C_FAIL, DV_EV_EDA_DISCONNECT, DV_EV_EDA_SHORT, DV_EV_EDA_RAIL, DV_EV_EDA_FRAME_ERRORS,
    DV_EV_EDA_FLAT, DV_EV_LOOP_STALL
};
typedef struct { uint8_t kind; int32_t start_ms, end_ms; } dv_event;
enum { DV_PATH_GRID = 0, DV_PATH_ACQ = 1 };
typedef struct {
    const char *name; uint8_t path; uint32_t seed; uint32_t t0_hi, t0_lo; int32_t duration_s;
    int32_t ppg_rate_mhz, read_ms, read_jitter_us, ppg_dc, ppg_ac, ppg_noise;
    int32_t hr_rest_mbpm, hr_stress_mbpm;
    int32_t eda_rest_ns, eda_stress_ns, scr_period_rest_s, scr_period_stress_s, scr_amp_rest_ns, scr_amp_stress_ns;
    int32_t eda_noise_ns, node_noise_lsb; uint8_t imu_present;
    uint16_t first_event, n_events;
} dv_scenario;

#include "device_reference_vectors.h"

static inline int32_t dv_pulse(uint32_t phase) {             /* pulse shape 0..1000, linear table interpolation */
    uint32_t i = phase >> 24, fr = (phase >> 8) & 0xFFFFu;
    int64_t a = DV_PULSE_TABLE[i], b = DV_PULSE_TABLE[(i + 1) & 255u];
    return (int32_t)((a * (int64_t)(65536u - fr) + b * (int64_t)fr) >> 16);
}
static inline uint32_t dv_phase_step(int32_t hr_mbpm, int64_t rate_mhz) {
    return (uint32_t)(((uint64_t)(uint32_t)hr_mbpm << 32) / (uint64_t)(60 * rate_mhz));
}

/* ================================================================== status names (telemetry v1 vocabulary) */
static const char *const DV_PHASE_NAMES[4] = { "wait_signal", "warmup", "calibrating", "running" };
static const char *const DV_CAL_NAMES[4] = { "none", "in_progress", "valid", "rejected" };
static const char *const DV_INF_NAMES[3] = { "not_ready", "withheld", "valid" };
static const char *const DV_ALERT_NAMES[3] = { "none", "active", "suspended_signal_loss" };
static const char *const DV_CAL_FLAG_NAMES[18] = {
    "sigma_invalid", "eda_flat", "eda_low", "ppg_poor", "motion", "sigma_out_of_range", "", "", "", "", "", "", "", "",
    "", "", "warn_sigma_outside_wesad", "warn_motion_unchecked" };

static inline void dv_hello(dv_out *o, const char *platform, const char *board, const char *build,
                            uint32_t source_digest, const char *firmware_version, long cpu_mhz,
                            const char *reset_reason, uint32_t boot_id) {
    dv_begin(o, "hello");
    dv_s(o, "schema", DV_SCHEMA); dv_i(o, "version", DV_SCHEMA_VERSION);
    dv_s(o, "platform", platform); dv_s(o, "board", board); dv_s(o, "build", build); dv_s(o, "firmware_version", firmware_version);
    dv_x(o, "source_digest", source_digest); dv_x(o, "model_digest", dv_model_digest());
    dv_x(o, "reference_digest", DV_REFERENCE_DIGEST);
    dv_s(o, "model", AURALIS_MODEL_CONFIG); dv_s(o, "feature_spec", AURALIS_FEATURE_SPEC_VERSION);
    dv_s(o, "timer", DV_TIMER_NAME); dv_i(o, "cpu_mhz", cpu_mhz); dv_s(o, "reset_reason", reset_reason);
    dv_x(o, "boot_id", boot_id);
    dv_end(o);
}

static inline void dv_test_begin(dv_out *o, const char *test, long n_expected) {
    dv_begin(o, "test_begin"); dv_s(o, "test", test); dv_i(o, "n_expected", n_expected); dv_end(o);
}
static inline void dv_test_end(dv_out *o, const char *test, long n, long failures, long ambiguous) {
    dv_begin(o, "test_end"); dv_s(o, "test", test); dv_i(o, "n", n); dv_i(o, "failures", failures);
    dv_i(o, "ambiguous", ambiguous); dv_s(o, "device_verdict", failures ? "FAIL" : "PASS"); dv_end(o);
}

/* ================================================================== 1. model-level parity */
static inline int dv_same_class(float a, float b) {      /* both NaN, or both the same infinity */
    if (a != a || b != b) return a != a && b != b;
    if (isinf(a) || isinf(b)) return a == b;
    return 1;
}
static inline long dv_run_model_parity(dv_out *o) {
    long fail = 0, amb = 0;
    dv_test_begin(o, "model_parity", DV_N_MODEL_VECTORS);
    for (int i = 0; i < DV_N_MODEL_VECTORS; i++) {
        const dv_model_vector *v = &DV_MODEL_VECTORS[i];
        auralis_real x[3] = { dv_bits_f32(v->x[0]), dv_bits_f32(v->x[1]), dv_bits_f32(v->x[2]) };
        float z = (float)auralis_logit(x);
        int d = auralis_window_alert(x);
        int same = 1;
        for (int r = 0; r < 2; r++) {                       /* repeated inference: bit-identical, stateless */
            float z2 = (float)auralis_logit(x); int d2 = auralis_window_alert(x);
            if (dv_f32_bits(z2) != dv_f32_bits(z) || d2 != d) same = 0;
        }
        float zr = dv_bits_f32(v->z_ref);
        int ok = same && dv_same_class(z, zr);
        if (ok && isfinite(zr)) ok = fabsf(z - zr) <= (float)DV_Z_TOL;
        if (ok && !v->ambiguous) ok = d == v->d_ref;
        if (v->ambiguous) amb++;
        if (!ok) fail++;
        dv_begin(o, "model_vector"); dv_i(o, "i", i); dv_f(o, "z", z); dv_i(o, "d", d); dv_b(o, "repeat_identical", same);
        dv_b(o, "ok", ok); dv_end(o);
    }
    dv_test_end(o, "model_parity", DV_N_MODEL_VECTORS, fail, amb);
    return fail;
}

/* ================================================================== 2. eligibility and reason codes */
static inference_pipeline dv_ip;                     /* scratch pipeline for the constructed-state checks */
#define DV_T_CASE ((int64_t)1000000000)

static inline void dv_gate_setup(inference_pipeline *ip, const dv_gate_case *c, ip_ppg_status *ps, fe_window *w) {
    ip_config cfg; ip_default_config(&cfg); ip_init(ip, &cfg);
    ip->phase = (auralis_phase)c->phase; ip->fe.calibrated = c->calibrated;
    ip->cal_state = c->phase == AURALIS_PHASE_CALIBRATING ? AURALIS_CAL_IN_PROGRESS : c->calibrated ? AURALIS_CAL_VALID : AURALIS_CAL_NONE;
    ip->fe.bvp_run = c->bvp_full ? IP_BVP_NEED : IP_BVP_NEED - 1;
    ip->fe.eda_run = c->eda_level == 2 ? IP_EDA_NEED : c->eda_level == 1 ? (unsigned long)FE_N_EDA : (unsigned long)FE_N_EDA - 1;
    ip->have_bvp = 1;
    ip->last_bvp_t = c->stale ? DV_T_CASE - IP_STALE_US - 1 : DV_T_CASE - PPG_FE_GRID_US;
    ip->last_eda_invalid_us = c->eda_invalid_recent ? DV_T_CASE - 1000000 : INT64_MIN;
    ps->clock_locked = c->clock_locked; ps->rate_plausible = c->rate_plausible; ps->flat_railed = c->flat_railed;
    ps->last_contact_loss_us = c->contact ? DV_T_CASE - 1000000 : INT64_MIN;
    ps->last_saturation_us = c->saturation ? DV_T_CASE - 1000000 : INT64_MIN;
    ps->last_discontinuity_us = c->discontinuity ? DV_T_CASE - 1000000 : INT64_MIN;
    ps->rate_hz = 100.0f;
    memset(w, 0, sizeof *w);
    w->hr_mean = dv_bits_f32(c->hr); w->eda_slope_rel = dv_bits_f32(c->slope); w->scr_count_rel = dv_bits_f32(c->scr);
    w->ppg_quality = dv_bits_f32(c->quality); w->n_beats = c->n_beats;
    w->eda_range = dv_bits_f32(c->eda_range); w->eda_mean_raw = dv_bits_f32(c->eda_mean);
}

static inline long dv_run_gate_cases(dv_out *o) {
    long fail = 0;
    dv_test_begin(o, "gate_cases", DV_N_GATE_CASES);
    for (int i = 0; i < DV_N_GATE_CASES; i++) {
        const dv_gate_case *c = &DV_GATE_CASES[i];
        ip_ppg_status ps; fe_window w; auralis_inference_status st;
        dv_gate_setup(&dv_ip, c, &ps, &w);
        ip__window(&dv_ip, DV_T_CASE, &w, NAN, &ps, &st);
        int ok = (int)st.inference == c->exp_inference && st.reasons == c->exp_reasons && st.window_alert == c->exp_window_alert
              && !(st.inference != AURALIS_INFERENCE_VALID && (st.actuator_on || st.window_alert));
        if (!ok) fail++;
        dv_begin(o, "gate_case"); dv_i(o, "i", i); dv_i(o, "inference", (long)st.inference); dv_u(o, "reasons", st.reasons);
        dv_i(o, "window_alert", st.window_alert); dv_i(o, "smoothed_alert", st.smoothed_alert); dv_i(o, "alert", (long)st.alert_state);
        dv_i(o, "actuator", st.actuator_on); dv_b(o, "ok", ok); dv_end(o);
    }
    dv_test_end(o, "gate_cases", DV_N_GATE_CASES, fail, 0);
    return fail;
}

/* ================================================================== 3. smoother and alert-state transitions */
static inline void dv_step_inputs(int code, fe_window *w, ip_ppg_status *ps, inference_pipeline *ip) {
    int high = code == DV_STEP_VALID_HIGH || code == DV_STEP_WITHHELD_HIGH || code == DV_STEP_NOT_READY_HIGH;
    w->hr_mean = high ? 140.0f : 60.0f; w->eda_slope_rel = high ? 1.0f : 0.0f; w->scr_count_rel = high ? 6.0f : 0.0f;
    ps->last_contact_loss_us = (code == DV_STEP_WITHHELD_HIGH || code == DV_STEP_WITHHELD_LOW) ? DV_T_CASE - 1000000 : INT64_MIN;
    ip->phase = code == DV_STEP_NOT_READY_HIGH ? AURALIS_PHASE_CALIBRATING : AURALIS_PHASE_RUNNING;
}

static inline long dv_run_alert_seqs(dv_out *o) {
    long fail = 0, n = 0;
    dv_test_begin(o, "alert_seqs", DV_N_ALERT_STEPS);
    for (int s = 0; s < DV_N_ALERT_SEQS; s++) {
        const dv_alert_seq *q = &DV_ALERT_SEQS[s];
        ip_ppg_status ps; fe_window w; auralis_inference_status st;
        dv_gate_setup(&dv_ip, &DV_GATE_CASES[0], &ps, &w);          /* case 0 = a fully valid running window */
        for (int k = 0; k < q->count; k++) {
            int code = DV_ALERT_STEPS[q->first + k];
            dv_step_inputs(code, &w, &ps, &dv_ip);
            ip__window(&dv_ip, DV_T_CASE, &w, NAN, &ps, &st);
            uint8_t e = DV_ALERT_EXPECT[q->first + k];
            int got = st.window_alert | (st.smoothed_alert << 1) | ((int)st.alert_state << 2) | (st.actuator_on << 4);
            int ok = got == e;
            if (!ok) fail++;
            n++;
            dv_begin(o, "alert_step"); dv_i(o, "q", s); dv_i(o, "k", k); dv_i(o, "code", code); dv_i(o, "inference", (long)st.inference);
            dv_i(o, "window_alert", st.window_alert); dv_i(o, "smoothed_alert", st.smoothed_alert); dv_i(o, "alert", (long)st.alert_state);
            dv_i(o, "actuator", st.actuator_on); dv_b(o, "ok", ok); dv_end(o);
        }
    }
    dv_test_end(o, "alert_seqs", n, fail, 0);
    return fail;
}

/* ================================================================== 4. calibration rules */
static inline long dv_run_cal_cases(dv_out *o) {
    long fail = 0;
    dv_test_begin(o, "cal_cases", DV_N_CAL_CASES);
    for (int i = 0; i < DV_N_CAL_CASES; i++) {
        const dv_cal_case *c = &DV_CAL_CASES[i];
        ip_config cfg; ip_default_config(&cfg); cfg.imu_present = c->imu_present; ip_init(&dv_ip, &cfg);
        dv_ip.fe.cal_ok = c->cal_ok; dv_ip.fe.sigma_lp_cal = dv_bits_f32(c->sigma_lp); dv_ip.fe.sigma_ph_cal = dv_bits_f32(c->sigma_ph);
        dv_ip.cal_raw_n = c->raw_n; dv_ip.cal_raw_min = dv_bits_f32(c->raw_min); dv_ip.cal_raw_max = dv_bits_f32(c->raw_max);
        dv_ip.cal_raw_sum = (double)dv_bits_f32(c->raw_mean) * (double)c->raw_n;
        dv_ip.cal_windows = c->windows; dv_ip.cal_ppg_bad = c->ppg_bad; dv_ip.cal_motion = c->motion; dv_ip.cal_motion_unknown = c->motion_unknown;
        uint32_t bits = ip__cal_evaluate(&dv_ip);
        int ok = bits == c->exp_bits;
        if (!ok) fail++;
        dv_begin(o, "cal_case"); dv_i(o, "i", i); dv_u(o, "bits", bits); dv_b(o, "accepted", !(bits & AURALIS_CAL_REJECT_MASK)); dv_b(o, "ok", ok); dv_end(o);
    }
    dv_test_end(o, "cal_cases", DV_N_CAL_CASES, fail, 0);
    return fail;
}

/* ================================================================== telemetry record (contract v1) */
static inline void dv_emit_telemetry(dv_out *o, const auralis_inference_status *st, const char *provenance, uint32_t t_ms,
                                     uint32_t tm_seq) {
    int valid = st->inference == AURALIS_INFERENCE_VALID;
    dv_begin(o, "telemetry");
    dv_obj(o, "tm");
    dv_s(o, "schema", "auralis.telemetry"); dv_i(o, "v", 1); dv_u(o, "seq", tm_seq); dv_u(o, "t_ms", t_ms);
    dv_u(o, "window_index", st->window_index); dv_s(o, "provenance", provenance);
    dv_s(o, "phase", DV_PHASE_NAMES[(int)st->phase & 3]);
    dv_obj(o, "calibration"); dv_s(o, "state", DV_CAL_NAMES[(int)st->cal_state & 3]); dv_arr(o, "flags");
    for (int b = 0; b < 18; b++) if ((st->cal_result >> b) & 1u) { dv__key(o, 0); dv__put(o, "\""); dv__put(o, DV_CAL_FLAG_NAMES[b]); dv__put(o, "\""); }
    dv_close_arr(o); dv_u(o, "flags_raw", st->cal_result); dv_close_obj(o);
    dv_obj(o, "inference"); dv_s(o, "state", DV_INF_NAMES[(int)st->inference % 3]); dv_arr(o, "reasons");
    for (int b = 0; b < AURALIS_R_COUNT; b++) if ((st->reasons >> b) & 1u) { dv__key(o, 0); dv__put(o, "\""); dv__put(o, AURALIS_REASON_NAMES[b]); dv__put(o, "\""); }
    dv_close_arr(o); dv_u(o, "reasons_raw", st->reasons); dv_close_obj(o);
    dv_obj(o, "score"); if (valid) dv_fn(o, "logit", st->logit); else dv_null(o, "logit");
    dv_fn(o, "threshold", st->logit_threshold); dv_s(o, "kind", "uncalibrated_logit"); dv_close_obj(o);
    dv_obj(o, "features"); dv_fn(o, "hr_mean_bpm", st->hr_mean_bpm); dv_fn(o, "eda_slope_rel", st->eda_slope_rel);
    dv_fn(o, "scr_count_rel", st->scr_count_rel); dv_close_obj(o);
    dv_obj(o, "decision");
    if (valid) { dv_b(o, "window_alert", st->window_alert); dv_b(o, "smoothed_alert", st->smoothed_alert); }
    else { dv_null(o, "window_alert"); dv_null(o, "smoothed_alert"); }
    dv_close_obj(o);
    dv_obj(o, "alert"); dv_s(o, "state", DV_ALERT_NAMES[(int)st->alert_state % 3]); dv_b(o, "actuator_requested", st->actuator_on); dv_close_obj(o);
    dv_obj(o, "signal"); dv_fn(o, "ppg_quality", st->ppg_quality);
    if (isfinite(st->hr_mean_bpm) || st->n_beats > 0) dv_i(o, "ppg_beats", st->n_beats); else dv_null(o, "ppg_beats");
    dv_fn(o, "ppg_rate_hz", st->ppg_rate_hz > 0.0f ? (double)st->ppg_rate_hz : NAN);
    dv_fn(o, "eda_mean_us", st->eda_mean_us); dv_fn(o, "eda_range_us", st->eda_range_us); dv_fn(o, "motion_sd_g", st->motion_sd_g); dv_close_obj(o);
    dv_obj(o, "health");
    dv_u(o, "windows_total", st->diag.windows_total); dv_u(o, "windows_valid", st->diag.windows_valid);
    dv_u(o, "windows_withheld", st->diag.windows_withheld); dv_u(o, "windows_not_ready", st->diag.windows_not_ready);
    dv_u(o, "alerts_raised", st->diag.alerts_raised); dv_u(o, "ppg_invalid_samples", st->diag.ppg_invalid_samples);
    dv_u(o, "eda_invalid_samples", st->diag.eda_invalid_samples); dv_u(o, "bvp_filter_resets", st->diag.bvp_filter_resets);
    dv_u(o, "eda_filter_resets", st->diag.eda_filter_resets); dv_u(o, "cal_attempts", st->diag.cal_attempts);
    dv_u(o, "cal_rejections", st->diag.cal_rejections); dv_u(o, "cal_interruptions", st->diag.cal_interruptions);
    dv_close_obj(o);
    dv_close_obj(o);
    dv_end(o);
}

/* ================================================================== 4b. device status (contract auralis.device_status v1)
   Companion record to telemetry v1 (which is unchanged): reliability state, calibration lifecycle, sensor health,
   alert lifecycle, actuator permission and command, watchdog and reset information. Integers and strings only (no
   float formatting), so a record is identical on every compiler. Schema:
   documentation/system-architecture/telemetry/device-status-v1.schema.json. */
typedef struct {
    int subscribed;            /* TWDT user added                                              */
    long timeout_s;            /* TWDT timeout from sdkconfig, -1 = unknown                    */
    const char *reset_reason;  /* esp_reset_reason() name, "not_applicable" on the host        */
} dv_wdt_info;

static inline void dv__sensor(dv_out *o, const char *k, const rel_sensor_health *h) {
    const char *st = h->needs_attention ? "needs_attention" : (h->fault && h->awaiting_data) ? "recovering"
                   : (h->fault && !h->present) ? "not_present" : h->fault ? "fault" : "ok";
    dv_obj(o, k); dv_s(o, "status", st); dv_u(o, "attempts", h->attempts); dv_u(o, "recoveries", h->recoveries);
    dv_u(o, "faults", h->faults); dv_u(o, "comm_errors", h->comm_errors); dv_close_obj(o);
}

static inline void dv__names(dv_out *o, const char *k, uint32_t bits, const char *const *names, int n) {
    dv_arr(o, k);
    for (int b = 0; b < n; b++) if ((bits >> b) & 1u) { dv__key(o, 0); dv__put(o, "\""); dv__put(o, names[b]); dv__put(o, "\""); }
    dv_close_arr(o);
}

static inline long dv__permille(float p) { return isfinite(p) ? (long)(p * 1000.0f + 0.5f) : -1; }

/* Optional "hardware" object of device status v1 (additive; absent in records of earlier firmware): board profile,
   compile-time permissions, EDA excitation and channels, power interlock, actuator backend and faults, status LED and
   event button. Values describe what the FIRMWARE configured and commanded; none is a physical measurement except
   battery_mv (uncalibrated ADC estimate). Filled by the sketch (or a host test). */
typedef struct {
    const char *board, *hw_revision, *pin_profile;
    uint8_t pins_confirmed;
    uint8_t perm_eda_excitation, perm_finger_eda, perm_power_sense, perm_status_led, perm_motor, bench_only;
    const char *eda_topology;          /* "fixed_divider" | "switched"                                          */
    const char *excitation_state;      /* EDX_CHANNEL_NAMES, or "not_present"                                   */
    const char *excitation_fault;      /* EDX_FAULT_NAMES                                                       */
    uint32_t excitation_selects, excitation_discarded;
    uint8_t wrist_last_valid;          /* latest wrist EDA sample valid                                          */
    const char *finger_status;         /* "not_present" | "not_permitted" | "disabled_acquisition_budget"       */
    uint8_t power_sensed;
    const char *usb;                   /* "not_sensed" | PS_USB_NAMES                                           */
    long battery_mv;                   /* filtered, uncalibrated; -1 = null                                     */
    const char *battery_state;         /* "not_sensed" | ps_battery_state()                                     */
    uint8_t interlock_active; uint32_t interlock_raw, interlock_epoch;
    const char *actuator_backend;      /* "none" | "gpio" | "pwm"                                               */
    uint8_t actuator_configured;       /* the firmware may drive the actuator (compile time, normal build)       */
    const char *actuator_fault;        /* AO_FAULT_IDS                                                          */
    uint32_t cap_trips, stale_callbacks;
    const char *led_pattern;           /* "not_configured" | SI_PATTERN_NAMES                                   */
    long button_events;                /* -1 = not configured (null)                                            */
    uint8_t button_stuck;
} dv_hw_status;

static inline void dv_emit_device_status(dv_out *o, const reliability_manager *rm, const inference_pipeline *ip,
                                         const alert_manager *am, const progress_watchdog *pw, const dv_wdt_info *wd,
                                         const char *build, const char *provenance, uint32_t t_ms, uint32_t seq,
                                         long window_index, uint32_t now_ms, const dv_hw_status *hw) {
    uint32_t f = rel_faults(rm);
    dv_begin(o, "device_status");
    dv_obj(o, "ds");
    dv_s(o, "schema", "auralis.device_status"); dv_i(o, "v", 1); dv_u(o, "seq", seq); dv_u(o, "t_ms", t_ms);
    if (window_index >= 0) dv_i(o, "window_index", window_index); else dv_null(o, "window_index");
    dv_s(o, "provenance", provenance); dv_s(o, "build", build);
    dv_obj(o, "reliability");
    dv_s(o, "state", REL_STATE_NAMES[rm->state]); dv_u(o, "state_ms", (uint32_t)(now_ms - rm->state_since_ms));
    dv_b(o, "inference_eligible", rel_inference_eligible(rm));
    dv__names(o, "faults", f, REL_FAULT_NAMES, REL_F_COUNT); dv_u(o, "faults_raw", f);
    dv_u(o, "transitions", rm->transitions); dv_u(o, "illegal_transitions", rm->illegal_transitions);
    dv_close_obj(o);
    dv_obj(o, "calibration");
    dv_b(o, "valid", rel_calibration_valid(ip));
    { long p = dv__permille(ip_calibration_progress(ip)); if (p >= 0) dv_i(o, "progress_permille", p); else dv_null(o, "progress_permille"); }
    dv_i(o, "warmup_permille", dv__permille(ip_warmup_progress(ip)));
    dv_s(o, "last_outcome", REL_CAL_OUTCOME_NAMES[rm->last_cal_outcome & 3]);
    dv_u(o, "last_rejection_flags_raw", rm->last_rejection_flags);
    dv_s(o, "last_invalidation", REL_INV_NAMES[rm->last_invalidation % REL_INV_COUNT]);
    dv_u(o, "accepted", rm->cal_accepted); dv_u(o, "rejected", rm->cal_rejected); dv_u(o, "interrupted", rm->cal_interrupted);
    dv_u(o, "invalidations", rm->cal_invalidations); dv_u(o, "recal_requests", rm->recal_requests);
    dv_close_obj(o);
    dv_obj(o, "sensors");
    dv__sensor(o, "ppg", &rm->ppg); dv__sensor(o, "eda", &rm->eda);
    dv_obj(o, "imu"); dv_s(o, "status", rm->imu_present ? "present_unvalidated" : "not_present");
    dv_u(o, "read_errors", rm->imu_read_errors); dv_close_obj(o);
    dv_close_obj(o);
    dv_s(o, "motion_quality", rm->imu_present ? "unvalidated" : "unavailable");
    dv_obj(o, "alert");
    dv_s(o, "state", AM_STATE_NAMES[am->state % AM_STATE_COUNT]);
    dv__names(o, "inhibit", am->inhibit, AM_INHIBIT_NAMES, AM_I_COUNT); dv_u(o, "inhibit_raw", am->inhibit);
    dv_b(o, "actuator_permitted", am_actuator_permitted(am)); dv_b(o, "policy_output", am->policy_on);
    dv_b(o, "actuator_commanded", am->commanded_on);
    if (am->state == AM_COOLDOWN) dv_u(o, "cooldown_remaining_ms", am_cooldown_remaining(am, now_ms)); else dv_null(o, "cooldown_remaining_ms");
    dv_u(o, "fresh_valid_windows", am->fresh_valid);
    dv_u(o, "started", am->alerts_started); dv_u(o, "ended", am->alerts_ended); dv_u(o, "dismissals", am->dismissals);
    dv_u(o, "rate_limited", am->rate_limited); dv_u(o, "budget_exhausted", am->budget_exhausted);
    dv_u(o, "fault_inhibitions", am->fault_inhibitions); dv_u(o, "activations", am->activations);
    dv_u(o, "max_on_trips", am->max_on_trips);
    dv_close_obj(o);
    dv_obj(o, "watchdog");
    dv_b(o, "subscribed", wd->subscribed);
    if (wd->timeout_s >= 0) dv_i(o, "timeout_s", wd->timeout_s); else dv_null(o, "timeout_s");
    dv_u(o, "stale_limit_ms", pw->stale_ms); dv_u(o, "feeds", pw->feeds); dv_u(o, "withheld", pw->withheld);
    dv_u(o, "stall_events", pw->stall_events);
    dv_u(o, "max_gap_ppg_ms", pw->max_gap_ms[PW_CP_PPG_SERVICE]); dv_u(o, "max_gap_eda_ms", pw->max_gap_ms[PW_CP_EDA_TICK]);
    dv_close_obj(o);
    dv_obj(o, "reset");
    dv_s(o, "reason", wd->reset_reason); dv_s(o, "class", REL_RESET_CLASS_NAMES[rm->reset_class % 3]);
    dv_u(o, "consecutive_abnormal", rm->consecutive_abnormal_resets); dv_b(o, "latched", rm->latched);
    dv_close_obj(o);
    if (hw) {
        dv_obj(o, "hardware");
        dv_s(o, "board", hw->board); dv_s(o, "hw_revision", hw->hw_revision); dv_s(o, "pin_profile", hw->pin_profile);
        dv_b(o, "pins_confirmed", hw->pins_confirmed); dv_s(o, "physical_verification", "not_verified_by_firmware");
        dv_obj(o, "permissions");
        dv_b(o, "eda_excitation", hw->perm_eda_excitation); dv_b(o, "finger_eda", hw->perm_finger_eda);
        dv_b(o, "power_sense", hw->perm_power_sense); dv_b(o, "status_led", hw->perm_status_led);
        dv_b(o, "motor", hw->perm_motor); dv_b(o, "bench_only", hw->bench_only);
        dv_close_obj(o);
        dv_obj(o, "eda");
        dv_s(o, "topology", hw->eda_topology); dv_s(o, "excitation", hw->excitation_state);
        dv_s(o, "excitation_fault", hw->excitation_fault); dv_u(o, "selects", hw->excitation_selects);
        dv_u(o, "discarded_conversions", hw->excitation_discarded); dv_b(o, "wrist_last_valid", hw->wrist_last_valid);
        dv_s(o, "finger", hw->finger_status);
        dv_close_obj(o);
        dv_obj(o, "power");
        dv_b(o, "sensed", hw->power_sensed); dv_s(o, "usb", hw->usb);
        if (hw->battery_mv >= 0) dv_i(o, "battery_mv", hw->battery_mv); else dv_null(o, "battery_mv");
        dv_s(o, "battery_state", hw->battery_state); dv_b(o, "interlock_active", hw->interlock_active);
        dv__names(o, "interlock", hw->interlock_raw, PS_REASON_NAMES, PS_R_COUNT); dv_u(o, "interlock_raw", hw->interlock_raw);
        dv_u(o, "interlock_epoch", hw->interlock_epoch);
        dv_close_obj(o);
        dv_obj(o, "actuator");
        dv_s(o, "backend", hw->actuator_backend); dv_b(o, "configured", hw->actuator_configured);
        dv_s(o, "fault", hw->actuator_fault); dv_u(o, "cap_trips", hw->cap_trips); dv_u(o, "stale_callbacks", hw->stale_callbacks);
        dv_s(o, "output_basis", "commanded_not_measured");
        dv_close_obj(o);
        dv_s(o, "status_led", hw->led_pattern);
        dv_obj(o, "event_button");
        if (hw->button_events >= 0) dv_i(o, "events", hw->button_events); else dv_null(o, "events");
        dv_b(o, "stuck", hw->button_stuck);
        dv_close_obj(o);
        dv_close_obj(o);
    }
    dv_close_obj(o);
    dv_end(o);
}

/* ================================================================== 5. end-to-end scenarios */
#define DV_EDA_TICK_US      250000
#define DV_SUPPLY_CODE      26400            /* 3.300 V at 125 uV per count */
#define DV_NODE_CONVERSIONS 25               /* EDA conversions in a 250 ms frame (sketch: ~25)        */
#define DV_R_SERIES_OHM     330000
#define DV_MAX_TICKS        41               /* sketch: the frame plus at most 40 missed ticks          */
#define DV_SILENCE_US       2000000          /* sketch PPG_SILENCE_REINIT_US                            */

/* latency samples (benchmark mode); each kernel has its own bounded buffer */
typedef struct { const char *name; uint32_t *v; int cap; int n; long skipped; int warm; int warm_left; } dv_samples;

typedef struct {
    const dv_scenario *sc; int64_t t0;
    inference_pipeline ip; ppg_frontend ppg; ppg_fe_config pcfg; eda_fe_config ecfg; eda_tick_clock clk;
    /* simulated MAX30100: register-level FIFO (WR, RD, OVF) with the data sheet's overflow semantics */
    int64_t s_next_ns, s_period_ns; uint32_t s_phase; uint32_t s_count;
    uint16_t s_fifo[16]; uint8_t s_wr, s_rd, s_ovf; int s_n;
    int64_t last_sample_us, frame_start_us, stall_start_us;
    dv_lcg g_ppg, g_read, g_eda, g_node;
    /* sketch-glue counters */
    unsigned long reads, i2c_failures, reinits, ticks_missed, ticks_skipped, frames; int fifo_max;
    /* grid path: G1 on the raw BVP grid samples */
    float g1[FE_N_BVP]; int g1_head; long g1_n;
    /* results */
    auralis_inference_status st; long windows, valid, withheld, not_ready, actuated_invalid;
    /* benchmark hooks (NULL in parity runs) */
    dv_samples *b_f2d, *b_fe, *b_bvp, *b_burst, *b_eda_run, *b_eda_cal, *b_frame, *b_cal_finish;
} dv_sim;

static volatile float dv_bench_sink;          /* results of timed calls end here (not optimised away) */

static dv_sim dv_s_;
static float dv_g1_tmp[FE_N_BVP];

static inline int dv_active(const dv_sim *s, int kind, int64_t t_us) {
    int64_t rel_ms = (t_us - s->t0) / 1000;
    for (int i = 0; i < s->sc->n_events; i++) {
        const dv_event *e = &DV_EVENTS[s->sc->first_event + i];
        if (e->kind == kind && rel_ms >= e->start_ms && rel_ms < e->end_ms) return 1;
    }
    return 0;
}
static inline int64_t dv_event_end_us(const dv_sim *s, int kind, int64_t t_us) {
    int64_t rel_ms = (t_us - s->t0) / 1000;
    for (int i = 0; i < s->sc->n_events; i++) {
        const dv_event *e = &DV_EVENTS[s->sc->first_event + i];
        if (e->kind == kind && rel_ms >= e->start_ms && rel_ms < e->end_ms) return s->t0 + (int64_t)e->end_ms * 1000;
    }
    return t_us;
}

/* EDA conductance in nS at EDA-clock time t_us (identical integer arithmetic in the Python reference) */
static inline int32_t dv_eda_ns(dv_sim *s, int64_t t_us) {
    const dv_scenario *c = s->sc;
    int stress = dv_active(s, DV_EV_STRESS, t_us);
    int32_t g = stress ? c->eda_stress_ns : c->eda_rest_ns;
    if (dv_active(s, DV_EV_EDA_FLAT, t_us)) return g;
    int32_t period = stress ? c->scr_period_stress_s : c->scr_period_rest_s, amp = stress ? c->scr_amp_stress_ns : c->scr_amp_rest_ns;
    if (period > 0) {
        int64_t k = ((t_us - s->t0) / 1000) / 250;
        int64_t idx = k % ((int64_t)period * 4);
        if (idx < 64) g += (int32_t)(((int64_t)amp * DV_SCR_TABLE[idx]) / 1000);
    }
    return g + dv_noise(&s->g_eda, c->eda_noise_ns);
}

static inline void dv_record_window(dv_out *o, dv_sim *s, int scenario, int telemetry) {
    const auralis_inference_status *st = &s->st;
    s->windows++;
    if (st->inference == AURALIS_INFERENCE_VALID) s->valid++;
    else if (st->inference == AURALIS_INFERENCE_WITHHELD) s->withheld++;
    else s->not_ready++;
    if (st->inference != AURALIS_INFERENCE_VALID && (st->actuator_on || st->window_alert || st->alert_state == AURALIS_ALERT_ACTIVE)) s->actuated_invalid++;
    if (!o) return;
    int32_t t_ms = (int32_t)((st->window_end_us - s->t0) / 1000);
    if (telemetry) { dv_emit_telemetry(o, st, "synthetic", (uint32_t)t_ms, (uint32_t)s->windows - 1u); return; }
    dv_begin(o, "e2e_window"); dv_i(o, "s", scenario); dv_u(o, "w", st->window_index); dv_i(o, "t_ms", t_ms);
    dv_i(o, "phase", (long)st->phase); dv_i(o, "cal", (long)st->cal_state); dv_u(o, "cal_bits", st->cal_result);
    dv_i(o, "inference", (long)st->inference); dv_u(o, "reasons", st->reasons);
    dv_f(o, "hr", st->hr_mean_bpm); dv_f(o, "slope", st->eda_slope_rel); dv_f(o, "scr", st->scr_count_rel); dv_f(o, "z", st->logit);
    dv_f(o, "q", st->ppg_quality); dv_i(o, "nb", st->n_beats); dv_f(o, "eda_mean", st->eda_mean_us); dv_f(o, "eda_range", st->eda_range_us);
    dv_i(o, "window_alert", st->window_alert); dv_i(o, "smoothed_alert", st->smoothed_alert); dv_i(o, "alert", (long)st->alert_state);
    dv_i(o, "actuator", st->actuator_on);
    dv_end(o);
}

static inline void dv_bench_add(dv_samples *b, uint32_t v) {
    if (!b) return;
    if (b->warm_left > 0) { b->warm_left--; return; }      /* warm-up iterations: measured, not recorded */
    if (b->n < b->cap) b->v[b->n++] = v; else b->skipped++;
}

/* one EDA sample into the production pipeline (timed in benchmark mode) */
static inline void dv_push_eda(dv_out *o, dv_sim *s, int scenario, int telemetry, const eda_sample *e, int64_t t, const ip_ppg_status *ps) {
    auralis_phase before = s->ip.phase;
    uint32_t c0 = DV_CYCLES();
    int got = ip_push_eda(&s->ip, e, t, ps, &s->st);
    uint32_t c1 = DV_CYCLES();
    if (got && before == AURALIS_PHASE_RUNNING && s->ip.phase == AURALIS_PHASE_RUNNING) {
        dv_bench_add(s->b_f2d, c1 - c0);
        if (s->b_fe) { fe_window w; uint32_t a = DV_CYCLES(); fe_compute_window(&s->ip.fe, &w); uint32_t b = DV_CYCLES(); dv_bench_sink += w.hr_mean; dv_bench_add(s->b_fe, b - a); }
    } else if (!got && before == AURALIS_PHASE_RUNNING) dv_bench_add(s->b_eda_run, c1 - c0);
    else if (before == AURALIS_PHASE_CALIBRATING && s->ip.phase == AURALIS_PHASE_CALIBRATING && !got) dv_bench_add(s->b_eda_cal, c1 - c0);
    else if (before == AURALIS_PHASE_CALIBRATING && s->ip.phase != AURALIS_PHASE_CALIBRATING) dv_bench_add(s->b_cal_finish, c1 - c0);
    if (got) dv_record_window(o, s, scenario, telemetry);
}

/* ---- simulated MAX30100 ---- */
static inline void dv_sensor_write(dv_sim *s, uint16_t code) {
    if (s->s_n < MAX30100_FIFO_DEPTH) { s->s_fifo[s->s_wr] = code; s->s_wr = (uint8_t)((s->s_wr + 1) & 15); s->s_n++; }
    else if (s->s_ovf < MAX30100_OVF_SATURATED) s->s_ovf++;
}
static inline void dv_sensor_advance(dv_sim *s, int64_t t_us) {
    const dv_scenario *c = s->sc;
    while (s->s_next_ns <= t_us * 1000) {
        int64_t ts = s->s_next_ns / 1000;
        int stress = dv_active(s, DV_EV_STRESS, ts);
        if (!dv_active(s, DV_EV_PPG_SILENT, ts)) {
            int32_t v;
            if (dv_active(s, DV_EV_PPG_NO_CONTACT, ts)) v = 1500 + dv_noise(&s->g_ppg, 3);
            else if (dv_active(s, DV_EV_PPG_SATURATE, ts)) v = 65535;
            else if (dv_active(s, DV_EV_PPG_FLAT, ts)) v = c->ppg_dc;
            else if (dv_active(s, DV_EV_PPG_CORRUPT, ts) && (s->s_count % 50u) == 0u) v = 65535;
            else v = c->ppg_dc - (c->ppg_ac * dv_pulse(s->s_phase)) / 1000 + dv_noise(&s->g_ppg, c->ppg_noise);
            if (v < 0) v = 0;
            if (v > 65535) v = 65535;
            dv_sensor_write(s, (uint16_t)v);
            s->s_count++;
        }
        s->s_phase += dv_phase_step(stress ? c->hr_stress_mbpm : c->hr_rest_mbpm, c->ppg_rate_mhz);
        s->s_next_ns += s->s_period_ns;
    }
}
static inline void dv_sensor_clear(dv_sim *s) { s->s_wr = s->s_rd = 0; s->s_n = 0; s->s_ovf = 0; }

/* mirror of the sketch's ppgService() for one poll at t_read (the I2C transfers are simulated) */
static inline void dv_ppg_poll(dv_sim *s, int64_t t_read) {
    uint32_t raw[MAX30100_FIFO_DEPTH]; ppg_out_sample out[PPG_FE_MAX_OUT_PER_BURST];
    dv_sensor_advance(s, t_read);
    s->reads++;
    if (s->sc->imu_present) ip_push_motion(&s->ip, 1.0f);
    max30100_fifo_status fs = max30100_fifo_decode(s->s_wr, s->s_ovf, s->s_rd);
    int n = 0;
    if (fs.available > s->fifo_max) s->fifo_max = fs.available;
    if (fs.available > 0) {
        if (dv_active(s, DV_EV_PPG_I2C_FAIL, t_read)) {       /* burst read fails: data gone, discontinuity */
            s->i2c_failures++;
            s->s_rd = (uint8_t)((s->s_rd + fs.available) & 15); s->s_n -= fs.available; if (s->s_n < 0) s->s_n = 0; s->s_ovf = 0;
            ppg_fe_note_config_change(&s->ppg, t_read);
            return;
        }
        for (int i = 0; i < fs.available; i++) {
            uint16_t code = s->s_fifo[(s->s_rd + i) & 15];
            uint8_t b[4] = { (uint8_t)(code >> 8), (uint8_t)(code & 0xFF), 0, 0 };
            raw[i] = max30100_decode_ir(b);
        }
        s->s_rd = (uint8_t)((s->s_rd + fs.available) & 15); s->s_n -= fs.available; if (s->s_n < 0) s->s_n = 0; s->s_ovf = 0;
        n = fs.available;
        s->last_sample_us = t_read;
    }
    uint32_t c0 = DV_CYCLES();
    int m = ppg_fe_push_burst(&s->ppg, raw, n, fs.lost, fs.lost_unknown, t_read, out, PPG_FE_MAX_OUT_PER_BURST);
    uint32_t c1 = DV_CYCLES();
    if (s->ip.phase == AURALIS_PHASE_RUNNING) dv_bench_add(s->b_burst, c1 - c0);
    for (int i = 0; i < m; i++) {
        if (s->b_bvp && s->ip.phase == AURALIS_PHASE_RUNNING && (s->ppg.diag.outputs % 64u) == 0u) {
            uint32_t a = DV_CYCLES(); ip_push_bvp(&s->ip, &out[i]); uint32_t b = DV_CYCLES(); dv_bench_add(s->b_bvp, b - a);
        } else ip_push_bvp(&s->ip, &out[i]);
    }
    if (t_read - s->last_sample_us > DV_SILENCE_US) {            /* sketch: sensor silent for 2 s -> re-initialise */
        s->reinits++;
        dv_sensor_clear(s);
        ppg_fe_note_config_change(&s->ppg, t_read);
        s->last_sample_us = t_read;
    }
}

/* one simulated ADS1115 frame ending at t_tick (sketch: supply once, ~25 EDA conversions, AIN1 every 4th frame) */
static inline eda_sample dv_eda_frame(dv_sim *s, int64_t t_tick) {
    eda_frame f; eda_frame_reset(&f);
    int32_t g = dv_eda_ns(s, t_tick);
    int conversions = DV_NODE_CONVERSIONS;
    if (dv_active(s, DV_EV_EDA_FRAME_ERRORS, t_tick)) { conversions = 10; for (int k = 0; k < 15; k++) eda_frame_add_error(&f); }
    if (s->stall_start_us > s->frame_start_us && s->stall_start_us < t_tick) {   /* loop stalled inside this frame */
        conversions = (int)((int64_t)DV_NODE_CONVERSIONS * (s->stall_start_us - s->frame_start_us) / DV_EDA_TICK_US) + 1;
    }
    eda_frame_add_supply_code(&f, (int16_t)DV_SUPPLY_CODE);
    for (int k = 0; k < conversions; k++) {
        int32_t code;
        if (dv_active(s, DV_EV_EDA_DISCONNECT, t_tick)) code = DV_SUPPLY_CODE - 1;
        else if (dv_active(s, DV_EV_EDA_SHORT, t_tick)) code = 300;
        else if (dv_active(s, DV_EV_EDA_RAIL, t_tick)) code = 32767;
        else {
            int64_t r = g > 0 ? (int64_t)1000000000 / g : (int64_t)1000000000;
            code = (int32_t)((int64_t)DV_SUPPLY_CODE * r / (DV_R_SERIES_OHM + r)) + dv_noise(&s->g_node, s->sc->node_noise_lsb);
        }
        eda_frame_add_node_code(&f, (int16_t)code);
    }
    uint32_t c0 = DV_CYCLES();
    eda_sample e = eda_frame_finish(&f, &s->ecfg);
    uint32_t c1 = DV_CYCLES();
    if (s->ip.phase == AURALIS_PHASE_RUNNING) dv_bench_add(s->b_frame, c1 - c0);
    s->frames++;
    s->frame_start_us = t_tick;
    return e;
}

/* mirror of the sketch's EDA tick handling (acquisition_schedule.h: frame first, then the missed periods) */
static inline void dv_eda_ticks(dv_out *o, dv_sim *s, int scenario, int telemetry, int64_t now) {
    int64_t first = 0, skipped = 0;
    int n = eda_tick_poll(&s->clk, now, DV_MAX_TICKS, &first, &skipped);
    if (n <= 0) return;
    s->ticks_missed += (unsigned long)(n - 1); s->ticks_skipped += (unsigned long)skipped;
    eda_sample e = dv_eda_frame(s, first);
    ip_ppg_status ps; ip_ppg_status_from_frontend(&s->ppg, &ps);
    dv_push_eda(o, s, scenario, telemetry, &e, first, &ps);
    for (int k = 1; k < n; k++) {
        eda_sample bad; bad.conductance_us = NAN; bad.raw_us = NAN; bad.node_v = NAN; bad.ref_v = NAN; bad.invalid = EDA_INVALID_FEW_CONVERSIONS;
        dv_push_eda(o, s, scenario, telemetry, &bad, first + (int64_t)k * DV_EDA_TICK_US, &ps);
    }
    s->frame_start_us = now;
    s->stall_start_us = 0;
}

static inline void dv_sim_init(dv_sim *s, int idx) {
    const dv_scenario *c = &DV_SCENARIOS[idx];
    dv_samples *keep[8] = { s->b_f2d, s->b_fe, s->b_bvp, s->b_burst, s->b_eda_run, s->b_eda_cal, s->b_frame, s->b_cal_finish };
    memset(s, 0, sizeof *s);
    s->b_f2d = keep[0]; s->b_fe = keep[1]; s->b_bvp = keep[2]; s->b_burst = keep[3];
    s->b_eda_run = keep[4]; s->b_eda_cal = keep[5]; s->b_frame = keep[6]; s->b_cal_finish = keep[7];
    s->sc = c; s->t0 = ((int64_t)c->t0_hi << 32) | (int64_t)c->t0_lo;
    ip_config ic; ip_default_config(&ic); ic.imu_present = c->imu_present; ip_init(&s->ip, &ic);
    ppg_fe_default_config(&s->pcfg); s->pcfg.nominal_rate_hz = 100.0f; s->pcfg.full_scale_code = 0xFFFFu;
    ppg_fe_init(&s->ppg, &s->pcfg);
    eda_fe_default_config(&s->ecfg); s->ecfg.r_series_ohm = (float)DV_R_SERIES_OHM;
    eda_tick_reset(&s->clk, DV_EDA_TICK_US);
    s->g_ppg.s = c->seed; s->g_read.s = c->seed ^ 0x9E3779B9u; s->g_eda.s = c->seed ^ 0x85EBCA6Bu; s->g_node.s = c->seed ^ 0xC2B2AE35u;
    s->s_period_ns = (int64_t)1000000000000LL / (int64_t)c->ppg_rate_mhz;
    s->s_next_ns = (s->t0 + 1000) * 1000;
    s->last_sample_us = s->t0; s->frame_start_us = s->t0;
}

static inline void dv_scenario_summary(dv_out *o, dv_sim *s, int idx) {
    dv_begin(o, "e2e_summary"); dv_i(o, "s", idx); dv_s(o, "name", s->sc->name);
    dv_i(o, "windows", s->windows); dv_i(o, "valid", s->valid); dv_i(o, "withheld", s->withheld); dv_i(o, "not_ready", s->not_ready);
    dv_i(o, "actuated_invalid", s->actuated_invalid); dv_u(o, "alerts_raised", s->ip.diag.alerts_raised);
    dv_u(o, "cal_attempts", s->ip.diag.cal_attempts); dv_u(o, "cal_rejections", s->ip.diag.cal_rejections);
    dv_u(o, "cal_interruptions", s->ip.diag.cal_interruptions); dv_u(o, "eda_invalid", s->ip.diag.eda_invalid_samples);
    dv_u(o, "ppg_overflow_events", s->ppg.diag.overflow_events); dv_u(o, "ppg_lost", s->ppg.diag.samples_lost_overflow);
    dv_u(o, "ppg_contact_invalid", s->ppg.diag.contact_invalid_samples); dv_u(o, "ppg_saturated", s->ppg.diag.saturated_samples);
    dv_u(o, "ppg_resyncs", s->ppg.diag.timing_resyncs); dv_u(o, "ppg_config_changes", s->ppg.diag.config_changes);
    dv_u(o, "i2c_failures", s->i2c_failures); dv_u(o, "reinits", s->reinits); dv_u(o, "ticks_missed", s->ticks_missed);
    dv_u(o, "ticks_skipped", s->ticks_skipped); dv_i(o, "fifo_max", s->fifo_max);
    dv_end(o);
}

/* Run one scenario. o may be NULL (benchmark mode: no records). telemetry=1 emits telemetry records instead of
   e2e_window records (synthetic frontend fixtures). Returns the number of windows that actuated while not VALID. */
static inline long dv_run_scenario(dv_out *o, int idx, int telemetry) {
    dv_sim *s = &dv_s_;
    dv_sim_init(s, idx);
    const dv_scenario *c = s->sc;
    int64_t end = s->t0 + (int64_t)c->duration_s * 1000000;
    if (c->path == DV_PATH_GRID) {
        long n_eda = (long)c->duration_s * 4; ppg_out_sample ob;
        for (long k = 0; k < n_eda; k++) {
            int64_t te = s->t0 + (int64_t)(k + 1) * DV_EDA_TICK_US;
            if ((k & 63) == 0) DV_YIELD();
            for (int j = 0; j < 16; j++) {
                long nb = k * 16 + j; int64_t tb = s->t0 + (int64_t)nb * PPG_FE_GRID_US;
                int stress = dv_active(s, DV_EV_STRESS, tb);
                int32_t v = (c->ppg_ac * dv_pulse(s->s_phase)) / 1000 + dv_noise(&s->g_ppg, c->ppg_noise);
                s->s_phase += dv_phase_step(stress ? c->hr_stress_mbpm : c->hr_rest_mbpm, (int64_t)FE_FS_BVP * 1000);
                ob.t_us = tb; ob.value = (float)v; ob.flags = 0;
                ip_push_bvp(&s->ip, &ob);
                s->g1[s->g1_head] = ob.value; s->g1_head = (s->g1_head + 1) % FE_N_BVP; s->g1_n++;
            }
            if (c->imu_present) for (int j = 0; j < 8; j++) ip_push_motion(&s->ip, 1.0f);
            int32_t g = dv_eda_ns(s, te);
            eda_sample e; e.conductance_us = (float)g / 1000.0f; e.raw_us = e.conductance_us; e.node_v = NAN; e.ref_v = NAN; e.invalid = 0;
            int nw = s->g1_n < FE_N_BVP ? (int)s->g1_n : FE_N_BVP;
            for (int i = 0; i < nw; i++) dv_g1_tmp[i] = s->g1[(s->g1_head - nw + i + FE_N_BVP) % FE_N_BVP];
            ip_ppg_status ps; ps.clock_locked = 1; ps.rate_plausible = 1; ps.flat_railed = auralis_flat_railed(dv_g1_tmp, nw);
            ps.last_contact_loss_us = ps.last_saturation_us = ps.last_discontinuity_us = INT64_MIN; ps.rate_hz = (float)FE_FS_BVP;
            dv_push_eda(o, s, idx, telemetry, &e, te, &ps);
        }
    } else {
        int64_t next_read = s->t0 + (int64_t)c->read_ms * 1000;
        int64_t first = 0, skipped = 0;
        eda_tick_poll(&s->clk, s->t0, DV_MAX_TICKS, &first, &skipped);            /* start the EDA clock at t0 */
        for (;;) {
            int64_t t = next_read < s->clk.next_us ? next_read : s->clk.next_us;
            if (t > end) break;
            if (dv_active(s, DV_EV_LOOP_STALL, t)) {               /* loop blocked: nothing runs until the stall ends */
                s->stall_start_us = t;
                t = dv_event_end_us(s, DV_EV_LOOP_STALL, t);
                dv_ppg_poll(s, t);
                next_read = t + (int64_t)c->read_ms * 1000 + dv_noise(&s->g_read, c->read_jitter_us);
                dv_eda_ticks(o, s, idx, telemetry, t);
                continue;
            }
            if (next_read <= s->clk.next_us) {
                if (!dv_active(s, DV_EV_FIFO_STALL, next_read)) dv_ppg_poll(s, next_read);
                next_read += (int64_t)c->read_ms * 1000 + dv_noise(&s->g_read, c->read_jitter_us);
            } else {
                if ((s->frames & 63u) == 0u) DV_YIELD();
                dv_eda_ticks(o, s, idx, telemetry, s->clk.next_us);
            }
        }
    }
    if (o && !telemetry) dv_scenario_summary(o, s, idx);
    return s->actuated_invalid;
}

static inline long dv_run_e2e(dv_out *o) {
    long fail = 0;
    dv_test_begin(o, "e2e", DV_N_E2E);
    for (int i = 0; i < DV_N_E2E; i++) fail += dv_run_scenario(o, i, 0) ? 1 : 0;
    /* the device verdict covers the invariant only (no actuation on a non-VALID window); window-level parity with
       the reference is evaluated by the host parser */
    dv_test_end(o, "e2e", DV_N_E2E, fail, 0);
    return fail;
}

/* ================================================================== 6. statistics and benchmarks */
static inline int dv_cmp_u32(const void *a, const void *b) {
    uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
    return x < y ? -1 : x > y ? 1 : 0;
}
/* nearest-rank percentile of a SORTED array: element ceil(p/100 * n), 1-based */
static inline uint32_t dv_pct(const uint32_t *v, int n, int p) {
    long r = ((long)p * n + 99) / 100;
    if (r < 1) r = 1;
    return v[r - 1];
}

/* Emits the raw samples (measurement order) and the device-computed summary, then sorts the buffer. */
static inline void dv_bench_report(dv_out *o, dv_samples *b, const char *unit, long cpu_mhz, const char *boundary) {
    for (int i = 0; i < b->n; i += 40) {
        dv_begin(o, "bench_samples"); dv_s(o, "bench", b->name); dv_s(o, "unit", unit); dv_i(o, "offset", i); dv_arr(o, "v");
        for (int k = i; k < b->n && k < i + 40; k++) { char t[16]; snprintf(t, sizeof t, "%lu", (unsigned long)b->v[k]); dv__key(o, 0); dv__put(o, t); }
        dv_close_arr(o); dv_end(o);
    }
    dv_begin(o, "bench_summary"); dv_s(o, "bench", b->name); dv_s(o, "unit", unit); dv_i(o, "n", b->n); dv_i(o, "warmup", b->warm);
    dv_i(o, "not_recorded", b->skipped); dv_i(o, "cpu_mhz", cpu_mhz); dv_s(o, "boundary", boundary);
    if (b->n > 0) {
        qsort(b->v, (size_t)b->n, sizeof(uint32_t), dv_cmp_u32);
        dv_u(o, "min", b->v[0]); dv_u(o, "p50", dv_pct(b->v, b->n, 50)); dv_u(o, "p95", dv_pct(b->v, b->n, 95));
        dv_u(o, "p99", dv_pct(b->v, b->n, 99)); dv_u(o, "max", b->v[b->n - 1]);
    }
    dv_end(o);
}

/* Model inference latency: auralis_logit + auralis_window_alert (the production call pair in ip__window) on the
   finite synthetic vectors, one timed call per sample. The result feeds a volatile sink (not optimised away). */
static inline void dv_bench_model(dv_samples *b, dv_samples *overhead, int warmup) {
    int idx[DV_N_MODEL_VECTORS]; int nf = 0;
    for (int i = 0; i < DV_N_MODEL_VECTORS; i++) if (DV_MODEL_VECTORS[i].category != DV_CAT_NONFINITE) idx[nf++] = i;
    for (int i = -warmup; i < b->cap; i++) {
        const volatile uint32_t *src = DV_MODEL_VECTORS[idx[(i + warmup) % nf]].x;   /* volatile loads: inputs */
        auralis_real x[3] = { dv_bits_f32(src[0]), dv_bits_f32(src[1]), dv_bits_f32(src[2]) };  /* not hoisted */
        uint32_t c0 = DV_CYCLES();
        float z = (float)auralis_logit(x); int d = auralis_window_alert(x);
        uint32_t c1 = DV_CYCLES();
        dv_bench_sink += z + (float)d;
        if (i >= 0) dv_bench_add(b, c1 - c0);
    }
    b->warm = warmup;
    for (int i = -warmup; i < overhead->cap; i++) {      /* cost of reading the counter twice, reported separately */
        uint32_t c0 = DV_CYCLES(); uint32_t c1 = DV_CYCLES();
        if (i >= 0) dv_bench_add(overhead, c1 - c0);
    }
    overhead->warm = warmup;
}

#ifndef DV_BENCH_N_MODEL
#define DV_BENCH_N_MODEL   2000
#endif
#define DV_BENCH_N_WINDOWS 1100
#define DV_BENCH_N_SAMPLES 2000
/* Sample storage (~65 kB). The host keeps it static. The ESP32 static DRAM segment cannot hold it next to the live
   pipeline, so the diagnostic firmware defines DV_BENCH_ALLOC / DV_BENCH_FREE and the buffers live on the heap for
   the duration of the benchmark run only (allocated before, freed after; never inside a timed region). */
typedef struct {
    uint32_t model[DV_BENCH_N_MODEL], ovh[DV_BENCH_N_MODEL], f2d[DV_BENCH_N_WINDOWS], fe[DV_BENCH_N_WINDOWS],
             bvp[DV_BENCH_N_SAMPLES], burst[DV_BENCH_N_SAMPLES], eda[DV_BENCH_N_SAMPLES], cal[DV_BENCH_N_SAMPLES],
             frame[DV_BENCH_N_SAMPLES], calfin[8];
} dv_bench_bufs;
#ifndef DV_BENCH_ALLOC
static dv_bench_bufs dv_bench_static;
#define DV_BENCH_ALLOC(n) ((void)(n), (void *)&dv_bench_static)
#define DV_BENCH_FREE(p) ((void)(p))
#endif

static inline void dv_samples_init(dv_samples *b, const char *name, uint32_t *v, int cap, int warm) {
    b->name = name; b->v = v; b->cap = cap; b->n = 0; b->skipped = 0; b->warm = warm; b->warm_left = warm;
}

/* All latency benchmarks. The stream kernels run on the benchmark workload scenario (DV_BENCH_SCENARIO: nominal
   synthetic acquisition, 100 sps MAX30100 FIFO polled every 20 ms, 4 Hz ADS1115 frames, periodic stress segments),
   timed only after the pipeline reached RUNNING; records are emitted after all timing has finished. */
static inline long dv_run_benchmarks(dv_out *o, long cpu_mhz) {
    dv_samples model, ovh, f2d, fe, bvp, burst, eda, cal, frame, calfin;
    dv_bench_bufs *bb = (dv_bench_bufs *)DV_BENCH_ALLOC(sizeof(dv_bench_bufs));
    if (!bb) {
        dv_test_begin(o, "benchmarks", 10);
        dv_begin(o, "error"); dv_s(o, "error", "benchmark_buffer_allocation_failed"); dv_u(o, "bytes", (unsigned long)sizeof(dv_bench_bufs)); dv_end(o);
        dv_test_end(o, "benchmarks", 0, 1, 0);
        return 1;
    }
    dv_samples_init(&model, "model_inference", bb->model, DV_BENCH_N_MODEL, 0);
    dv_samples_init(&ovh, "timer_overhead", bb->ovh, DV_BENCH_N_MODEL, 0);
    dv_samples_init(&f2d, "feature_to_decision", bb->f2d, DV_BENCH_N_WINDOWS, 20);
    dv_samples_init(&fe, "feature_extraction", bb->fe, DV_BENCH_N_WINDOWS, 20);
    dv_samples_init(&bvp, "bvp_sample_push", bb->bvp, DV_BENCH_N_SAMPLES, 100);
    dv_samples_init(&burst, "ppg_burst_frontend", bb->burst, DV_BENCH_N_SAMPLES, 100);
    dv_samples_init(&eda, "eda_sample_push", bb->eda, DV_BENCH_N_SAMPLES, 100);
    dv_samples_init(&cal, "eda_sample_push_calibrating", bb->cal, DV_BENCH_N_SAMPLES, 100);
    dv_samples_init(&frame, "eda_frame_conversion", bb->frame, DV_BENCH_N_SAMPLES, 100);
    dv_samples_init(&calfin, "calibration_finish", bb->calfin, 8, 0);
    dv_test_begin(o, "benchmarks", 10);
    dv_bench_model(&model, &ovh, 200);
    dv_sim *s = &dv_s_;
    s->b_f2d = &f2d; s->b_fe = &fe; s->b_bvp = &bvp; s->b_burst = &burst; s->b_eda_run = &eda; s->b_eda_cal = &cal;
    s->b_frame = &frame; s->b_cal_finish = &calfin;
    long bad = dv_run_scenario(0, DV_BENCH_SCENARIO, 0);
    long windows = s->windows, valid = s->valid;
    s->b_f2d = s->b_fe = s->b_bvp = s->b_burst = s->b_eda_run = s->b_eda_cal = s->b_frame = s->b_cal_finish = 0;
    dv_bench_report(o, &model, "cycles", cpu_mhz, "auralis_logit + auralis_window_alert (production call pair), one feature vector");
    dv_bench_report(o, &ovh, "cycles", cpu_mhz, "two consecutive cycle-counter reads (not subtracted from other results)");
    dv_bench_report(o, &f2d, "cycles", cpu_mhz, "ip_push_eda call that closes a window: features, gating, model, smoother, alert state");
    dv_bench_report(o, &fe, "cycles", cpu_mhz, "fe_compute_window on the same window (feature extraction only)");
    dv_bench_report(o, &bvp, "cycles", cpu_mhz, "ip_push_bvp, one 64 Hz grid sample (every 64th sample timed)");
    dv_bench_report(o, &burst, "cycles", cpu_mhz, "ppg_fe_push_burst, one FIFO poll (clock, validity, resampling)");
    dv_bench_report(o, &eda, "cycles", cpu_mhz, "ip_push_eda without a window, RUNNING phase");
    dv_bench_report(o, &cal, "cycles", cpu_mhz, "ip_push_eda without a window, CALIBRATING phase (calibration statistics)");
    dv_bench_report(o, &frame, "cycles", cpu_mhz, "eda_frame_finish, one 250 ms ADS1115 frame to one EDA sample");
    dv_bench_report(o, &calfin, "cycles", cpu_mhz, "ip_push_eda call that ends the 300 s calibration (rule evaluation)");
    dv_begin(o, "bench_workload"); dv_s(o, "scenario", DV_SCENARIOS[DV_BENCH_SCENARIO].name);
    dv_i(o, "duration_s", DV_SCENARIOS[DV_BENCH_SCENARIO].duration_s); dv_i(o, "windows", windows); dv_i(o, "valid", valid);
    dv_i(o, "actuated_invalid", bad); dv_end(o);
    DV_BENCH_FREE(bb);
    dv_test_end(o, "benchmarks", 10, bad ? 1 : 0, 0);
    return bad ? 1 : 0;
}

#endif /* AURALIS_DEVICE_VERIFICATION_H */
