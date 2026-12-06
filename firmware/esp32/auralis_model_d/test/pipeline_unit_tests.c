/*
 * pipeline_unit_tests.c - deterministic host tests for the embedded acquisition, signal-quality and inference-safety
 * layers (MAX30100 FIFO, PPG sample clock and resampler, ADS1115 EDA frames, window gating, calibration, alert policy).
 *
 * Every input here is SYNTHETIC (generated below). These tests check software behaviour only: they are not evidence
 * about real sensors, real skin or real physiology, and they never stand in for the real-data parity tests.
 *
 *   usage: pipeline_unit_tests <group>     groups: max30100 clock eda gating calibration alerts compat replay all
 *   output: one line per check, "PASS <name>" or "FAIL <name>: <detail>"; exit code = number of failures (capped).
 */
#ifdef _MSC_VER
#pragma warning(disable: 4127)   /* "conditional expression is constant": compile-time register checks below */
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../inference_pipeline.h"
#include "../ppg_frontend.h"
#include "../eda_frontend.h"
#include "../max30100_fifo.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* ------------------------------------------------------------------ deterministic synthetic generators */
static unsigned long g_rng = 12345UL;
static double urand(void) { g_rng = g_rng * 1103515245UL + 12345UL; return (double)((g_rng >> 8) & 0xFFFFFF) / 16777216.0; }
static double nrand(void) { double u = urand() + 1e-12, v = urand(); return sqrt(-2.0 * log(u)) * cos(2.0 * M_PI * v); }

/* Pulse-like waveform in blood-volume polarity (fast systolic rise, slow decay), period 60/hr s, value in [0, 1]:
   two half-Gaussians joined at the systolic peak (rise SD 0.06, decay SD 0.2 of the beat period). Smooth (C1) at the
   peak; the step at the beat boundary is 0.0036 of the amplitude. (An earlier sin/exp shape had a 3.3 % step at every
   beat boundary, which no interpolator can reproduce; it was replaced before any evaluation of the clock tests.) */
static double pulse_shape(double t, double hr) {
    double ph = fmod(t * hr / 60.0, 1.0), d = ph - 0.2;
    return ph < 0.2 ? exp(-0.5 * (d / 0.06) * (d / 0.06)) : exp(-0.5 * (d / 0.2) * (d / 0.2));
}
static double g_ppg_noise = 2.0;   /* SD of the simulated sensor noise in counts (0 for the value-accuracy runs) */
/* MAX30100 raw IR code for a finger: DC level minus the pulse (more blood absorbs more light: counts fall). */
static uint32_t raw_ir(double t, double hr, double dc, double ac) {
    double v = dc - ac * pulse_shape(t, hr) + g_ppg_noise * nrand();
    if (v < 0) v = 0;
    if (v > 65535) v = 65535;
    return (uint32_t)v;
}
/* EDA in uS: tonic level plus SCRs (fast rise, slow recovery) every scr_every_s seconds (0 = none). */
static double eda_value(double t, double level, double scr_every_s, double amp) {
    double v = level + 0.0005 * nrand();
    if (scr_every_s > 0) {
        double ph = fmod(t, scr_every_s);
        v += amp * (1.0 - exp(-ph / 0.7)) * exp(-ph / 3.0) * 2.0;
    }
    return v;
}

/* ------------------------------------------------------------------ MAX30100 register-level helpers */
static void test_max30100(void) {
    max30100_fifo_status s;
    s = max30100_fifo_decode(5, 0, 5);  CHECK("max30100_fifo_empty", s.available == 0 && s.lost == 0 && !s.lost_unknown, "avail %d", s.available);
    s = max30100_fifo_decode(9, 0, 4);  CHECK("max30100_fifo_partial", s.available == 5, "avail %d", s.available);
    s = max30100_fifo_decode(2, 0, 14); CHECK("max30100_fifo_pointer_wrap", s.available == 4, "avail %d", s.available);
    s = max30100_fifo_decode(7, 3, 7);  CHECK("max30100_fifo_full_with_overflow", s.available == 16 && s.lost == 3 && !s.lost_unknown,
                                              "avail %d lost %d", s.available, s.lost);
    s = max30100_fifo_decode(7, 15, 7); CHECK("max30100_overflow_counter_saturated", s.available == 16 && s.lost == 15 && s.lost_unknown,
                                              "lost %d unknown %d", s.lost, s.lost_unknown);
    /* datasheet register values: HR-only mode = 0x02; SpO2 config: HI_RES bit 6, SR=001 (100 sps) bits 4:2, PW=11
       (1600 us, 16-bit) bits 1:0 -> 0x47; LED config IR_PA = 1000 (27.1 mA) -> 0x08 */
    CHECK("max30100_mode_hr_only", MAX30100_MODE_HR_ONLY == 0x02, "0x%02X", MAX30100_MODE_HR_ONLY);
    CHECK("max30100_spo2_config_100sps_1600us_hires", max30100_spo2_config(1, MAX30100_SR_100, MAX30100_PW_1600US) == 0x47,
          "0x%02X", max30100_spo2_config(1, MAX30100_SR_100, MAX30100_PW_1600US));
    CHECK("max30100_led_config_ir_27mA", max30100_led_config(0x0, 0x8) == 0x08, "0x%02X", max30100_led_config(0, 8));
    CHECK("max30100_nominal_rate_table", max30100_sample_rate_hz(MAX30100_SR_100) == 100.0f && max30100_sample_rate_hz(MAX30100_SR_50) == 50.0f &&
          max30100_sample_rate_hz(MAX30100_SR_167) == 167.0f, "rate table");
    CHECK("max30100_full_scale_16bit", max30100_full_scale_code(MAX30100_PW_1600US) == 0xFFFFu, "0x%X", max30100_full_scale_code(MAX30100_PW_1600US));
    CHECK("max30100_full_scale_13bit_left_justified", max30100_full_scale_code(MAX30100_PW_200US) == 0xFFF8u,
          "0x%X", max30100_full_scale_code(MAX30100_PW_200US));
    { uint8_t b[4] = {0x5A, 0x3C, 0, 0}; CHECK("max30100_ir_decode_msb_first", max30100_decode_ir(b) == 0x5A3C, "0x%X", max30100_decode_ir(b)); }
}

/* ------------------------------------------------------------------ PPG sample clock and resampler */
typedef struct {            /* simulated MAX30100: true sample instants on its own oscillator, FIFO of 16 */
    double true_period_us, t_next_us; uint32_t fifo[16]; int n; int ovf; double hr, dc, ac;
    double t_fifo_first_us;  /* true time of the oldest sample in the FIFO */
} sim_ppg;
static void sim_init(sim_ppg *p, double rate_hz, double hr) {
    memset(p, 0, sizeof *p); p->true_period_us = 1e6 / rate_hz; p->t_next_us = 1000.0; p->hr = hr; p->dc = 23000; p->ac = 300;
}
/* advance simulated time to t_us (produce samples), honouring FIFO overflow semantics (newest samples lost) */
static void sim_advance(sim_ppg *p, double t_us) {
    while (p->t_next_us <= t_us) {
        if (p->n < 16) { if (p->n == 0) p->t_fifo_first_us = p->t_next_us; p->fifo[p->n++] = raw_ir(p->t_next_us * 1e-6, p->hr, p->dc, p->ac); }
        else if (p->ovf < 15) p->ovf++;
        else p->ovf = 15;
        p->t_next_us += p->true_period_us;
    }
}
/* read FIFO at t_us -> burst; returns n */
static int sim_read(sim_ppg *p, double t_us, uint32_t *out, int *lost, double *t_first) {
    sim_advance(p, t_us);
    int n = p->n; memcpy(out, p->fifo, sizeof(uint32_t) * n); *lost = p->ovf; *t_first = p->t_fifo_first_us;
    p->n = 0; p->ovf = 0; return n;
}

static ppg_fe_config cfg_max30100(void) {
    ppg_fe_config c; ppg_fe_default_config(&c);
    c.nominal_rate_hz = 100.0f; c.full_scale_code = 0xFFFF; c.contact_min_code = 10000; c.invert_polarity = 1;
    return c;
}

typedef struct { int n_out, n_reset; double max_err, lag_us; int64_t last_t; int monotonic, grid_ok; } run_stats;

/* Outputs of one run, for the timing analysis below. */
#define RC_CAP 20000
static int64_t rc_t[RC_CAP]; static float rc_v[RC_CAP]; static int rc_n;

/* Timing analysis. FIFO samples carry no timestamps: with reads commensurate with the sample rate (e.g. exactly 4
   samples per 40 ms read) the sub-period phase is unobservable, so absolute times are defined only to within one
   sample period. Relative timing is what hr_mean depends on. The best constant lag (assigned minus true time,
   least squares over -15..+15 ms in 50 us steps) is therefore estimated, |lag| must be <= one sample period, and the
   value error is measured after removing that constant lag.
   Error budget for the value checks (noise-free sensor, derived before evaluation, HR 66-72 bpm, AC 300 counts):
     linear interpolation of the pulse at 100 sps: h^2/8 x max|x''| ~ 1.5 counts; integer truncation ~ 1 count;
     beat-boundary step ~ 1.1 counts; residual timing wander after the constant lag: upstroke slope ~3.7 counts/ms.
   9 counts (3 % of AC) therefore allows ~1.5 ms of timing wander at the configured rate; 12 counts allows ~2.3 ms
   with a 3-4 % rate offset and +-5 ms read jitter. A one-sample (10 ms) timing slip would give up to ~37 counts. */
static void rc_fit(const sim_ppg *p, run_stats *rs) {
    double best = 1e300, best_lag = 0;
    for (int k = -300; k <= 300; k++) {
        double lag = k * 50.0, sse = 0;
        for (int i = 0; i < rc_n; i++) {
            double want = -(p->dc - p->ac * pulse_shape((rc_t[i] - lag) * 1e-6, p->hr)), e = rc_v[i] - want; sse += e * e;
        }
        if (sse < best) { best = sse; best_lag = lag; }
    }
    rs->lag_us = best_lag; rs->max_err = 0;
    for (int i = 0; i < rc_n; i++) {
        double want = -(p->dc - p->ac * pulse_shape((rc_t[i] - best_lag) * 1e-6, p->hr)), e = fabs(rc_v[i] - want);
        if (e > rs->max_err) rs->max_err = e;
    }
}

/* Drive the front end with a simulated sensor for dur_s; reads at a nominal interval with jitter. */
static run_stats run_clock(ppg_frontend *fe, sim_ppg *p, double dur_s, double read_ms, double jitter_ms, double t0_us) {
    run_stats rs; memset(&rs, 0, sizeof rs); rs.monotonic = 1; rs.grid_ok = 1; rs.last_t = -1; rc_n = 0;
    double t = t0_us; uint32_t burst[16]; ppg_out_sample out[PPG_FE_MAX_OUT_PER_BURST];
    while (t < t0_us + dur_s * 1e6) {
        t += (read_ms + jitter_ms * (urand() * 2 - 1)) * 1000.0;
        int lost; double tf; int n = sim_read(p, t, burst, &lost, &tf);
        int m = ppg_fe_push_burst(fe, burst, n, lost, lost >= 15, (int64_t)t, out, PPG_FE_MAX_OUT_PER_BURST);
        for (int i = 0; i < m; i++) {
            if (out[i].flags & PPG_OUT_RESET) rs.n_reset++;
            if (out[i].t_us <= rs.last_t) rs.monotonic = 0;
            if (out[i].t_us % PPG_FE_GRID_US != 0) rs.grid_ok = 0;
            rs.last_t = out[i].t_us; rs.n_out++;
            if (rc_n < RC_CAP) { rc_t[rc_n] = out[i].t_us; rc_v[rc_n] = out[i].value; rc_n++; }
        }
    }
    rc_fit(p, &rs);
    return rs;
}

static void test_clock(void) {
    ppg_frontend fe; ppg_fe_config c = cfg_max30100(); sim_ppg p; run_stats r;

    /* (a) delivered rate == configured rate, regular 40 ms reads */
    g_ppg_noise = 0.0;   /* value-accuracy runs (a), (b): noise-free sensor, see the error budget above */
    g_rng = 1; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, 120, 40, 0, 0);
    CHECK("clock_locks_and_outputs_64hz_grid", ppg_fe_clock_locked(&fe) && r.grid_ok && r.monotonic, "locked %d grid %d mono %d",
          ppg_fe_clock_locked(&fe), r.grid_ok, r.monotonic);
    /* after lock, ~ (120 - lock) s of output at 64 Hz */
    CHECK("clock_output_rate_64hz", r.n_out > 64 * 110 && r.n_out <= 64 * 120, "n_out %d", r.n_out);
    CHECK("clock_single_reset_at_lock", r.n_reset == 1, "resets %d", r.n_reset);
    CHECK("clock_absolute_time_within_one_sample_period", fabs(r.lag_us) <= 10000.0, "lag %.0f us", r.lag_us);
    CHECK("clock_resampled_value_error_bounded", r.max_err < 9.0, "max err %.2f counts (lag %.0f us)", r.max_err, r.lag_us);
    printf("INFO clock_nominal_100Hz lag_us %.0f max_err_counts %.2f rate_hz %.4f n_out %d\n", r.lag_us, r.max_err, ppg_fe_rate_hz(&fe), r.n_out);

    /* (b) delivered rate differs from configured: +3 % and -4 % */
    double rates[2] = {103.0, 96.0};
    for (int k = 0; k < 2; k++) {
        g_rng = 2 + k; ppg_fe_init(&fe, &c); sim_init(&p, rates[k], 72); r = run_clock(&fe, &p, 120, 40, 5, 0);
        float est = ppg_fe_rate_hz(&fe);
        char nm[80]; snprintf(nm, sizeof nm, "clock_measures_actual_rate_%.0fHz", rates[k]);
        CHECK(nm, fabs(est - rates[k]) / rates[k] < 1e-3, "estimated %.4f Hz, true %.1f", est, rates[k]);
        snprintf(nm, sizeof nm, "clock_no_spurious_resync_%.0fHz", rates[k]);
        CHECK(nm, r.n_reset == 1 && fe.diag.timing_resyncs == 0, "resets %d resyncs %lu", r.n_reset, fe.diag.timing_resyncs);
        snprintf(nm, sizeof nm, "clock_output_stays_64hz_on_host_time_%.0fHz", rates[k]);
        CHECK(nm, r.grid_ok && r.n_out > 64 * 110, "n_out %d", r.n_out);
        snprintf(nm, sizeof nm, "clock_waveform_preserved_%.0fHz", rates[k]);
        CHECK(nm, r.max_err < 12.0 && fabs(r.lag_us) <= 1e6 / rates[k], "max err %.2f counts lag %.0f us", r.max_err, r.lag_us);
        printf("INFO clock_true_%.0fHz lag_us %.0f max_err_counts %.2f rate_hz %.4f n_out %d\n", rates[k], r.lag_us, r.max_err, est, r.n_out);
    }
    g_ppg_noise = 2.0;

    /* (c) irregular reads: 5-150 ms intervals (FIFO 16 = 160 ms never overflows) */
    g_rng = 7; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 66);
    { double t = 0; uint32_t b[16]; ppg_out_sample o[PPG_FE_MAX_OUT_PER_BURST]; int resets = 0, maxm = 0;
      while (t < 300e6) { t += (5.0 + 145.0 * urand()) * 1000.0; int lost; double tf; int n = sim_read(&p, t, b, &lost, &tf);
          int m = ppg_fe_push_burst(&fe, b, n, lost, lost >= 15, (int64_t)t, o, PPG_FE_MAX_OUT_PER_BURST);
          if (m > maxm) maxm = m; for (int i = 0; i < m; i++) if (o[i].flags & PPG_OUT_RESET) resets++; }
      CHECK("clock_irregular_reads_no_resync", resets == 1 && fe.diag.timing_resyncs == 0, "resets %d resyncs %lu", resets, fe.diag.timing_resyncs);
      CHECK("clock_output_per_burst_bounded", maxm <= PPG_FE_MAX_OUT_PER_BURST, "max %d", maxm); }

    /* (d) FIFO overflow: reader stalls 400 ms -> lost samples -> burst discarded, discontinuity, RESET on next output */
    g_rng = 8; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, 30, 40, 0, 0);
    { unsigned long lost0 = fe.diag.samples_lost_overflow; uint32_t b[16]; ppg_out_sample o[PPG_FE_MAX_OUT_PER_BURST];
      double t = 30e6 + 400e3; int lost; double tf; int n = sim_read(&p, t, b, &lost, &tf);
      int m = ppg_fe_push_burst(&fe, b, n, lost, lost >= 15, (int64_t)t, o, PPG_FE_MAX_OUT_PER_BURST);
      CHECK("overflow_burst_discarded", m == 0 && lost > 0 && fe.diag.samples_lost_overflow == lost0 + (unsigned long)lost,
            "m %d lost %d", m, lost);
      CHECK("overflow_records_discontinuity", fe.last_discontinuity_us == (int64_t)t, "t %lld", (long long)fe.last_discontinuity_us);
      r = run_clock(&fe, &p, 5, 40, 0, t);
      CHECK("overflow_next_output_requests_filter_reset", r.n_reset == 1 && r.n_out > 0, "resets %d out %d", r.n_reset, r.n_out); }

    /* (e) stall without overflow information (e.g. bus fault, sensor reset): 2 s gap -> timing resync */
    g_rng = 9; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, 30, 40, 0, 0);
    { unsigned long rs0 = fe.diag.timing_resyncs; p.n = 0; p.ovf = 0; p.t_next_us = 32e6;   /* samples produced 30-32 s vanish */
      r = run_clock(&fe, &p, 5, 40, 0, 32e6 - 40e3);
      CHECK("stall_detected_as_timing_discontinuity", fe.diag.timing_resyncs == rs0 + 1 && r.n_reset == 1, "resyncs %lu resets %d",
            fe.diag.timing_resyncs, r.n_reset); }

    /* (f) configuration change (LED current / range) -> RESET */
    g_rng = 10; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, 30, 40, 0, 0);
    ppg_fe_note_config_change(&fe, (int64_t)30e6);
    r = run_clock(&fe, &p, 5, 40, 0, 30e6);
    CHECK("config_change_requests_filter_reset", r.n_reset == 1 && fe.diag.config_changes == 1, "resets %d", r.n_reset);

    /* (g) contact loss (IR below threshold) and saturation (full-scale code) -> no output while invalid, RESET after */
    g_rng = 11; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, 30, 40, 0, 0);
    p.dc = 500; p.ac = 5; { run_stats r2 = run_clock(&fe, &p, 3, 40, 0, 30e6);
      CHECK("contact_loss_suppresses_output", r2.n_out == 0 && fe.last_contact_loss_us > (int64_t)30e6, "out %d", r2.n_out); }
    p.dc = 23000; p.ac = 300; r = run_clock(&fe, &p, 3, 40, 0, 33e6);
    CHECK("contact_recovery_requests_filter_reset", r.n_reset == 1 && r.n_out > 0, "resets %d out %d", r.n_reset, r.n_out);
    p.dc = 70000; { run_stats r3 = run_clock(&fe, &p, 2, 40, 0, 36e6);
      CHECK("saturation_suppresses_output", r3.n_out == 0 && fe.last_saturation_us > (int64_t)36e6 && fe.diag.saturated_samples > 0,
            "out %d sat %lu", r3.n_out, fe.diag.saturated_samples); }

    /* (h) implausible delivered rate (configured 100 Hz, sensor at 50 Hz) -> rate fault, no output */
    g_rng = 12; ppg_fe_init(&fe, &c); sim_init(&p, 50.0, 70); r = run_clock(&fe, &p, 60, 40, 0, 0);
    CHECK("implausible_rate_flagged", !ppg_fe_rate_plausible(&fe) && r.n_out == 0, "plausible %d out %d", ppg_fe_rate_plausible(&fe), r.n_out);

    /* (i) no output before the clock has locked (rate estimate baseline) */
    g_rng = 13; ppg_fe_init(&fe, &c); sim_init(&p, 100.0, 70); r = run_clock(&fe, &p, c.lock_baseline_s * 0.8, 40, 0, 0);
    CHECK("no_output_before_clock_lock", r.n_out == 0 && !ppg_fe_clock_locked(&fe), "out %d", r.n_out);

    /* (j) polarity (software handling only; physical sign NOT validated here): raw counts fall with each pulse.
       With invert_polarity=1 the output rises steeply (systolic upstroke) and decays slowly -> derivative skew > 0. */
    for (int inv = 0; inv <= 1; inv++) {
        g_rng = 14; ppg_fe_config ci = cfg_max30100(); ci.invert_polarity = inv; ppg_fe_init(&fe, &ci); sim_init(&p, 100.0, 70);
        double t = 0, s1 = 0, s2 = 0, s3 = 0, prev = 0; int nd = 0, have = 0; uint32_t b[16]; ppg_out_sample o[PPG_FE_MAX_OUT_PER_BURST];
        while (t < 60e6) { t += 40e3; int lost; double tf; int n = sim_read(&p, t, b, &lost, &tf);
            int m = ppg_fe_push_burst(&fe, b, n, lost, 0, (int64_t)t, o, PPG_FE_MAX_OUT_PER_BURST);
            for (int i = 0; i < m; i++) { if (have) { double d = o[i].value - prev; s1 += d; s2 += d * d; s3 += d * d * d; nd++; } prev = o[i].value; have = 1; } }
        double mu = s1 / nd, var = s2 / nd - mu * mu, skew = (s3 / nd - 3 * mu * var - mu * mu * mu) / pow(var, 1.5);
        CHECK(inv ? "polarity_inverted_gives_positive_upstroke_skew" : "polarity_raw_gives_negative_upstroke_skew",
              inv ? skew > 0.5 : skew < -0.5, "skew %.3f", skew);
    }
}

/* ------------------------------------------------------------------ flat / railed rule (Step F gate G1) */
static void test_g1(void) {
    float x[3000];
    for (int i = 0; i < 3000; i++) x[i] = 1000.0f;
    CHECK("g1_flat_flagged", auralis_flat_railed(x, 3000), "flat");
    for (int i = 0; i < 3000; i++) x[i] = (float)(1000.0 + 50.0 * sin(2 * M_PI * 1.2 * i / 100.0) + 0.37 * (i % 7));
    CHECK("g1_clean_pulse_passes", !auralis_flat_railed(x, 3000), "clean");
    for (int i = 0; i < 3000; i++) if (x[i] > 1040.0f) x[i] = 1040.0f;      /* clipped tops: many samples at the max */
    CHECK("g1_clipped_flagged", auralis_flat_railed(x, 3000), "clipped");
    CHECK("g1_empty_flagged", auralis_flat_railed(x, 0), "empty");
    /* exactly at the 2 % limit is NOT flagged (rule is "> 2 %"): 61 samples at the max of 3000 -> (61-1)/3000 = 0.02 */
    for (int i = 0; i < 3000; i++) x[i] = (float)(i % 50);
    for (int i = 0; i < 3000; i++) if (x[i] >= 49.0f) x[i] = 48.0f;
    for (int i = 0; i < 61; i++) x[i * 7] = 100.0f;
    CHECK("g1_boundary_two_percent_not_flagged", !auralis_flat_railed(x, 3000), "boundary");
    x[5] = 100.0f; CHECK("g1_above_two_percent_flagged", auralis_flat_railed(x, 3000), "above");
    /* the acquisition layer evaluates the same rule on its raw ring (integer codes, last 30 s at the measured rate) */
    for (int variant = 0; variant < 3; variant++) {
        static ppg_frontend fe; ppg_fe_config c; ppg_fe_default_config(&c); ppg_fe_init(&fe, &c);
        static uint32_t raw[3000]; static float xf[3000]; ppg_out_sample o[PPG_FE_MAX_OUT_PER_BURST];
        for (int i = 0; i < 3000; i++) {
            double v = 20000.0 + 300.0 * sin(2 * M_PI * 1.1 * i / 100.0) + (i * 37 % 11);
            if (variant == 1 && v > 20290.0) v = 20290.0;               /* clipped tops */
            if (variant == 2) v = 20000.0 + (i % 50);                    /* sawtooth: 60 samples at the max of 3000 */
            raw[i] = (uint32_t)v; xf[i] = (float)raw[i];
        }
        for (int b = 0; b < 3000 / 15; b++) ppg_fe_push_burst(&fe, raw + 15 * b, 15, 0, 0, (int64_t)(b + 1) * 150000, o, PPG_FE_MAX_OUT_PER_BURST);
        char nm[80]; snprintf(nm, sizeof nm, "g1_frontend_ring_matches_rule_variant%d", variant);
        CHECK(nm, ppg_fe_flat_railed(&fe) == auralis_flat_railed(xf, 3000) && ppg_fe_rate_hz(&fe) > 99.9f && ppg_fe_rate_hz(&fe) < 100.1f,
              "ring %d rule %d rate %.3f", ppg_fe_flat_railed(&fe), auralis_flat_railed(xf, 3000), ppg_fe_rate_hz(&fe));
    }
}

/* ------------------------------------------------------------------ ADS1115 EDA frames */
static int16_t node_code_for(double r_skin, double vs, double r_series) {
    double v0 = vs * r_skin / (r_series + r_skin); return (int16_t)lround(v0 / AFE_ADS_LSB_V);
}
static void test_eda(void) {
    eda_fe_config c; eda_fe_default_config(&c); eda_frame f; eda_sample s;
    const double vs = 3.30;
    int16_t vs_code = (int16_t)lround(vs / AFE_ADS_LSB_V);
    /* 1 MOhm skin -> ~1 uS (code quantisation: 125 uV LSB) */
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code);
    for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, node_code_for(1e6, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_conductance_1MOhm", s.invalid == 0 && fabs(s.conductance_us - 1.0) < 2e-3, "G %.5f invalid 0x%X", s.conductance_us, s.invalid);
    c.zero_us = 0.15f; s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_zero_offset_subtracted", s.invalid == 0 && fabs(s.conductance_us - 0.85) < 2e-3 && fabs(s.raw_us - 1.0) < 2e-3,
          "G %.5f raw %.5f", s.conductance_us, s.raw_us);
    c.zero_us = 0.0f;
    eda_frame_reset(&f); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, node_code_for(1e6, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_without_supply_invalid", (s.invalid & EDA_INVALID_NO_SUPPLY) != 0 && isnan(s.conductance_us), "0x%X", s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); for (int i = 0; i < 5; i++) eda_frame_add_node_code(&f, node_code_for(1e6, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_too_few_conversions_invalid", (s.invalid & EDA_INVALID_FEW_CONVERSIONS) != 0, "0x%X", s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, i == 3 ? 32767 : node_code_for(1e6, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_adc_rail_invalid", (s.invalid & EDA_INVALID_ADC_RAIL) != 0, "0x%X", s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, vs_code);
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_open_circuit_invalid", (s.invalid & EDA_INVALID_OUT_OF_RANGE) != 0, "0x%X", s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, node_code_for(1e9, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_no_contact_invalid", (s.invalid & EDA_INVALID_NO_CONTACT) != 0, "G raw %.4f 0x%X", s.raw_us, s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, node_code_for(5e3, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_shorted_invalid", (s.invalid & EDA_INVALID_SHORTED) != 0, "G %.1f 0x%X", s.raw_us, s.invalid);
    eda_frame_reset(&f); eda_frame_add_supply_code(&f, vs_code); eda_frame_add_error(&f); for (int i = 0; i < 24; i++) eda_frame_add_node_code(&f, node_code_for(1e6, vs, c.r_series_ohm));
    s = eda_frame_finish(&f, &c);
    CHECK("eda_frame_counts_bus_errors_without_invalidating", s.invalid == 0 && f.errors == 1, "0x%X err %d", s.invalid, f.errors);
}

/* ------------------------------------------------------------------ pipeline helpers (64 Hz BVP / 4 Hz EDA streams) */
typedef struct {
    inference_pipeline ip; ip_ppg_status ps; long n_bvp; long n_eda; int64_t t_us;
    double hr, eda_level, scr_every, scr_amp; int bvp_ok, eda_ok; double motion_g;  /* scenario controls */
    int low_freq_bvp;                                                                /* 0.3 Hz "pulse": no valid HR */
    int reset_next;                                                                  /* flag the next BVP sample RESET */
    auralis_inference_status last; int n_windows;
} sim_pipe;

static void sp_init(sim_pipe *s, int manual_cal) {
    memset(s, 0, sizeof *s);
    ip_config c; ip_default_config(&c); c.manual_calibration = manual_cal; c.imu_present = 1;
    ip_init(&s->ip, &c);
    s->ps.clock_locked = 1; s->ps.rate_plausible = 1; s->ps.flat_railed = 0;
    s->ps.last_contact_loss_us = s->ps.last_saturation_us = s->ps.last_discontinuity_us = INT64_MIN;
    s->hr = 66; s->eda_level = 2.0; s->scr_every = 30; s->scr_amp = 0.05; s->bvp_ok = 1; s->eda_ok = 1; s->motion_g = 0.01;
}
/* advance one EDA period (250 ms): 16 BVP samples, 8 motion samples, 1 EDA sample. Returns 1 if a window came out. */
static int sp_step(sim_pipe *s) {
    for (int k = 0; k < 16; k++) {
        double t = s->n_bvp / 64.0;
        if (s->bvp_ok) {
            ppg_out_sample o; o.t_us = (int64_t)s->n_bvp * PPG_FE_GRID_US; o.flags = s->reset_next ? PPG_OUT_RESET : 0; s->reset_next = 0;
            o.value = (float)(s->low_freq_bvp ? 300.0 * sin(2 * M_PI * 0.3 * t) : 300.0 * pulse_shape(t, s->hr)) + (float)(2.0 * nrand());
            ip_push_bvp(&s->ip, &o);
        } else {
            s->ps.last_contact_loss_us = (int64_t)s->n_bvp * PPG_FE_GRID_US;
            ip_note_ppg_invalid(&s->ip);
        }
        s->n_bvp++;
    }
    for (int k = 0; k < 8; k++) ip_push_motion(&s->ip, (float)(1.0 + s->motion_g * nrand()));
    eda_sample e; double t = s->n_eda / 4.0;
    e.raw_us = (float)eda_value(t, s->eda_level, s->scr_every, s->scr_amp);
    e.conductance_us = s->eda_ok ? e.raw_us : NAN; e.invalid = s->eda_ok ? 0 : EDA_INVALID_NO_CONTACT;
    s->n_eda++; s->t_us = (int64_t)s->n_eda * 250000;
    int got = ip_push_eda(&s->ip, &e, s->t_us, &s->ps, &s->last);
    if (got) s->n_windows++;
    return got;
}
static void sp_run(sim_pipe *s, double seconds) { long n = (long)(seconds * 4); for (long i = 0; i < n; i++) sp_step(s); }
/* run to the next window and return it */
static auralis_inference_status sp_next_window(sim_pipe *s) { while (!sp_step(s)) {} return s->last; }

/* bring a pipeline to RUNNING with a valid calibration (automatic warm-up + calibration) */
static void sp_calibrated(sim_pipe *s) {
    sp_init(s, 0);
    sp_run(s, 60 + 300 + 10);
}

/* ------------------------------------------------------------------ backward compatibility of the front end */
static void test_compat(void) {
    /* the split API (sample push + window compute) must give bit-identical features to the original fe_push_eda */
    static fe_state a, b; fe_init(&a); fe_init(&b); g_rng = 21;
    int mism = 0, nw = 0;
    for (long j = 0; j < 4 * 900; j++) {
        for (int k = 0; k < 16; k++) { double t = (j * 16 + k) / 64.0; float v = (float)(300 * pulse_shape(t, j < 2400 ? 66 : 100) + 2 * nrand()); fe_push_bvp(&a, v); fe_push_bvp(&b, v); }
        if (j == 240) { fe_cal_begin(&a, 1200); fe_cal_begin(&b, 1200); }
        float e = (float)eda_value(j / 4.0, 2.0, j < 2400 ? 30 : 6, 0.08);
        fe_window wa, wb; int ra = fe_push_eda(&a, e, 0, &wa); int rb = fe_push_eda_sample(&b, e);
        if (ra != rb) mism++;
        if (rb) { fe_compute_window(&b, &wb); nw++;
            if (memcmp(&wa.hr_mean, &wb.hr_mean, sizeof(float)) || memcmp(&wa.eda_slope_rel, &wb.eda_slope_rel, sizeof(float)) ||
                memcmp(&wa.scr_count_rel, &wb.scr_count_rel, sizeof(float)) || memcmp(&wa.z, &wb.z, sizeof(float))) mism++; }
    }
    CHECK("compat_split_api_bit_identical_to_fe_push_eda", mism == 0 && nw > 150, "mismatches %d windows %d", mism, nw);
}

/* ------------------------------------------------------------------ gating (window eligibility and reasons) */
static void test_gating(void) {
    static sim_pipe s; auralis_inference_status w;

    /* startup: windows exist but are not eligible (insufficient data, not calibrated) */
    g_rng = 31; sp_init(&s, 0); w = sp_next_window(&s);
    CHECK("startup_first_window_at_30s", w.window_end_us == 30000000LL && w.inference != AURALIS_INFERENCE_VALID, "end %lld", (long long)w.window_end_us);
    CHECK("startup_reasons_not_calibrated_and_insufficient_eda", (w.reasons & AURALIS_R_NOT_CALIBRATED) && (w.reasons & AURALIS_R_EDA_INSUFFICIENT_DATA),
          "reasons 0x%X", w.reasons);
    { auralis_inference_status w2 = sp_next_window(&s);
      CHECK("prediction_stride_5s", w2.window_end_us - w.window_end_us == 5000000LL, "stride %lld", (long long)(w2.window_end_us - w.window_end_us)); }

    /* calibrated, rest -> eligible windows; stress (HR 110) -> alerts on eligible windows */
    g_rng = 32; sp_calibrated(&s); w = sp_next_window(&s);
    CHECK("calibrated_rest_window_eligible", s.ip.phase == AURALIS_PHASE_RUNNING && w.inference == AURALIS_INFERENCE_VALID && w.reasons == 0,
          "phase %d inference %d reasons 0x%X cal 0x%X", s.ip.phase, w.inference, w.reasons, w.cal_result);
    CHECK("calibrated_rest_no_window_alert", w.window_alert == 0, "z %.3f", w.logit);
    s.hr = 110; s.scr_every = 5; s.scr_amp = 0.15; sp_run(&s, 60); w = s.last;
    CHECK("stress_window_alerts_when_valid", w.inference == AURALIS_INFERENCE_VALID && w.window_alert == 1 && w.smoothed_alert == 1 &&
          w.alert_state == AURALIS_ALERT_ACTIVE && w.actuator_on, "inference %d alert %d sm %d z %.3f", w.inference, w.window_alert, w.smoothed_alert, w.logit);

    /* missing HR: no valid beat intervals while EDA shows many SCRs. The original firmware path (fe_push_eda,
       median imputation) would alert; the pipeline must withhold with HR_MISSING. */
    g_rng = 33; sp_calibrated(&s); s.low_freq_bvp = 1; s.scr_every = 3.5; s.scr_amp = 0.2; sp_run(&s, 40); w = sp_next_window(&s);
    { auralis_real xin[3] = { NAN, w.eda_slope_rel, w.scr_count_rel }; int legacy = auralis_window_alert(xin);
      CHECK("missing_hr_legacy_imputation_would_alert", legacy == 1, "legacy %d scr %.0f", legacy, w.scr_count_rel);
      CHECK("missing_hr_window_withheld", isnan(w.hr_mean_bpm) && (w.reasons & AURALIS_R_HR_MISSING) && w.window_alert == 0 &&
            w.inference == AURALIS_INFERENCE_WITHHELD && isnan(w.logit), "hr %.1f reasons 0x%X alert %d", w.hr_mean_bpm, w.reasons, w.window_alert); }

    /* partial-window PPG contact loss: 2 s lost 10 s before the window end must withhold the window (the old firmware
       judged only the last 5 s) and keep withholding until 36 s (6 s settle + 30 s) of valid samples exist */
    g_rng = 34; sp_calibrated(&s); sp_next_window(&s);
    sp_run(&s, 20 - 0.25); s.bvp_ok = 0; sp_run(&s, 2); s.bvp_ok = 1; sp_run(&s, 3);
    w = sp_next_window(&s);
    CHECK("ppg_contact_loss_inside_window_withheld", (w.reasons & AURALIS_R_PPG_CONTACT) && w.inference == AURALIS_INFERENCE_WITHHELD,
          "reasons 0x%X", w.reasons);
    { int first_ok = -1; for (int k = 1; k <= 12; k++) { w = sp_next_window(&s); if (w.inference == AURALIS_INFERENCE_VALID) { first_ok = k; break; } }
      /* recovery started 5 s + 0.25 s before the first window above; eligible once >= 36 s of valid samples */
      CHECK("ppg_recovery_requires_36s_valid", first_ok == 7, "first eligible window after %d further windows", first_ok); }

    /* BVP filter restart with no acquisition event attached (RESET flag only): the settle time alone must withhold.
       Reset at the first sample after a window at W: bvp_run = 320 k at W + 5k s; 2304 needed -> k = 8 (6 without settle) */
    g_rng = 341; sp_calibrated(&s); sp_next_window(&s); s.reset_next = 1;
    { int first_ok = -1; for (int k = 1; k <= 12; k++) { w = sp_next_window(&s); if (w.inference == AURALIS_INFERENCE_VALID) { first_ok = k; break; } }
      CHECK("bvp_reset_without_event_requires_36s_valid", first_ok == 8, "first eligible window after %d further windows", first_ok); }

    /* partial-window EDA invalid samples: withheld; eligible again only after 70 s (40 s settle + 30 s) */
    g_rng = 35; sp_calibrated(&s); sp_next_window(&s);
    s.eda_ok = 0; sp_run(&s, 1); s.eda_ok = 1;
    w = sp_next_window(&s);
    CHECK("eda_invalid_samples_withheld", (w.reasons & AURALIS_R_EDA_INVALID_SAMPLE) && w.inference == AURALIS_INFERENCE_WITHHELD,
          "reasons 0x%X", w.reasons);
    { int k_ok = -1; for (int k = 1; k <= 20; k++) { w = sp_next_window(&s); if (w.inference == AURALIS_INFERENCE_VALID) { k_ok = k; break; } }
      CHECK("eda_recovery_requires_70s_valid", k_ok == 14, "first eligible after %d further windows", k_ok); }
    CHECK("calibration_kept_through_brief_contact_loss", s.ip.cal_state == AURALIS_CAL_VALID && s.ip.phase == AURALIS_PHASE_RUNNING,
          "cal %d phase %d", s.ip.cal_state, s.ip.phase);

    /* invalid EDA samples never reach the filters: after recovery the EDA rings equal those of a front end that was
       restarted at the recovery point with the same calibration (no memory of zeros or pre-gap samples) */
    {
        static fe_state ref; fe_init(&ref);
        ref.sigma_lp_cal = s.ip.fe.sigma_lp_cal; ref.sigma_ph_cal = s.ip.fe.sigma_ph_cal; ref.calibrated = 1;
        g_rng = 36; static sim_pipe u; sp_calibrated(&u);
        u.eda_ok = 0; sp_run(&u, 2); u.eda_ok = 1;
        unsigned long rec = u.ip.fe.n_eda; int same = 1;
        for (int j = 0; j < 400; j++) {
            unsigned long rng_save = g_rng; sp_step(&u);
            /* replay the same EDA value into the reference front end */
            double t = (u.n_eda - 1) / 4.0; g_rng = rng_save;
            for (int k = 0; k < 16; k++) (void)nrand();      /* keep the generator aligned with sp_step's BVP noise */
            for (int k = 0; k < 8; k++) (void)nrand();
            float e = (float)eda_value(t, u.eda_level, u.scr_every, u.scr_amp);
            fe_push_eda_sample(&ref, e);
            if (j >= 120) {
                for (int i = 0; i < FE_N_EDA; i++) {
                    int ju = (u.ip.fe.h_eda + i) % FE_N_EDA, jr = (ref.h_eda + i) % FE_N_EDA;
                    if (memcmp(&u.ip.fe.r_lp[ju], &ref.r_lp[jr], sizeof(float)) || memcmp(&u.ip.fe.r_ph[ju], &ref.r_ph[jr], sizeof(float))) same = 0;
                }
            }
        }
        (void)rec;
        CHECK("invalid_eda_never_enters_filters", same, "rings differ from a clean restart at the recovery point");
    }

    /* non-finite inputs */
    g_rng = 37; sp_calibrated(&s); sp_next_window(&s);
    { eda_sample e; e.raw_us = INFINITY; e.conductance_us = INFINITY; e.invalid = 0;
      auralis_inference_status o; unsigned long inv0 = s.ip.diag.eda_invalid_samples;
      s.n_eda++; s.t_us += 250000; ip_push_eda(&s.ip, &e, s.t_us, &s.ps, &o);
      CHECK("nonfinite_eda_treated_invalid", s.ip.diag.eda_invalid_samples == inv0 + 1 && s.ip.fe.eda_run == 0, "inv %lu run %lu",
            s.ip.diag.eda_invalid_samples, s.ip.fe.eda_run);
      ppg_out_sample b; b.t_us = (int64_t)s.n_bvp * PPG_FE_GRID_US; b.value = NAN; b.flags = 0; s.n_bvp++;
      unsigned long r0 = s.ip.diag.ppg_invalid_samples; ip_push_bvp(&s.ip, &b);
      CHECK("nonfinite_bvp_treated_invalid", s.ip.diag.ppg_invalid_samples == r0 + 1 && s.ip.fe.bvp_run == 0, "run %lu", s.ip.fe.bvp_run); }

    /* stale PPG: no BVP samples arrive at all (sensor silent, not reported invalid) */
    g_rng = 38; sp_calibrated(&s); sp_next_window(&s);
    { long n = 4 * 5; for (long i = 0; i < n; i++) {
          for (int k = 0; k < 8; k++) ip_push_motion(&s.ip, 1.0f);
          eda_sample e; e.raw_us = e.conductance_us = (float)eda_value(s.n_eda / 4.0, 2.0, 30, 0.05); e.invalid = 0;
          s.n_eda++; s.t_us = (int64_t)s.n_eda * 250000; if (ip_push_eda(&s.ip, &e, s.t_us, &s.ps, &w)) break; }
      CHECK("stale_ppg_withheld", (w.reasons & AURALIS_R_PPG_STALE) && w.inference == AURALIS_INFERENCE_WITHHELD, "reasons 0x%X", w.reasons); }

    /* flat/railed PPG status from the acquisition layer (G1) withholds the window */
    g_rng = 39; sp_calibrated(&s); s.ps.flat_railed = 1; w = sp_next_window(&s);
    CHECK("flat_railed_ppg_withheld", (w.reasons & AURALIS_R_PPG_FLAT_RAILED) && w.window_alert == 0, "reasons 0x%X", w.reasons);
    s.ps.flat_railed = 0; s.ps.clock_locked = 0; w = sp_next_window(&s);
    CHECK("unlocked_ppg_clock_withheld", (w.reasons & AURALIS_R_PPG_CLOCK_UNLOCKED) != 0, "reasons 0x%X", w.reasons);
    s.ps.clock_locked = 1; s.ps.rate_plausible = 0; w = sp_next_window(&s);
    CHECK("implausible_ppg_rate_withheld", (w.reasons & AURALIS_R_PPG_RATE_IMPLAUSIBLE) != 0, "reasons 0x%X", w.reasons);
}

/* ------------------------------------------------------------------ calibration and session phases */
static void test_calibration(void) {
    static sim_pipe s;
    g_rng = 41; sp_init(&s, 0);
    CHECK("phase_starts_waiting_for_signal", s.ip.phase == AURALIS_PHASE_WAIT_SIGNAL, "phase %d", s.ip.phase);
    sp_run(&s, 1); CHECK("phase_warmup_after_valid_eda", s.ip.phase == AURALIS_PHASE_WARMUP, "phase %d", s.ip.phase);
    sp_run(&s, 58); CHECK("warmup_lasts_60s", s.ip.phase == AURALIS_PHASE_WARMUP, "phase %d", s.ip.phase);
    sp_run(&s, 2); CHECK("calibration_starts_after_warmup", s.ip.phase == AURALIS_PHASE_CALIBRATING && s.ip.cal_state == AURALIS_CAL_IN_PROGRESS,
                         "phase %d", s.ip.phase);
    CHECK("calibration_start_on_window_grid", s.ip.cal_start_n % 20 == 0 && s.ip.cal_start_n >= 240, "start %lu", s.ip.cal_start_n);
    /* EDA contact lost during calibration -> back to warm-up (filters reset), no calibration */
    sp_run(&s, 100); s.eda_ok = 0; sp_run(&s, 0.5); s.eda_ok = 1; sp_run(&s, 0.25);
    CHECK("eda_loss_during_calibration_returns_to_warmup", s.ip.phase == AURALIS_PHASE_WARMUP && s.ip.diag.cal_interruptions == 1 &&
          s.ip.cal_state == AURALIS_CAL_NONE, "phase %d interruptions %lu", s.ip.phase, s.ip.diag.cal_interruptions);
    sp_run(&s, 60 + 300 + 6);
    CHECK("calibration_completes_and_runs", s.ip.phase == AURALIS_PHASE_RUNNING && s.ip.cal_state == AURALIS_CAL_VALID && s.ip.cal_result == 0,
          "phase %d cal %d result 0x%X", s.ip.phase, s.ip.cal_state, s.ip.cal_result);
    CHECK("calibration_counts_55_windows", s.ip.cal_windows == 55, "windows %d", s.ip.cal_windows);
    CHECK("calibration_sigmas_finite_positive", s.ip.fe.sigma_lp_cal > 0 && s.ip.fe.sigma_ph_cal > 0, "%g %g", s.ip.fe.sigma_lp_cal, s.ip.fe.sigma_ph_cal);

    /* rejection rules (ported from src/predict.py check_calibration) */
    struct { const char *name; double level, scr_amp, noise_motion; int low_bvp; uint32_t want; } cases[] = {
        {"calibration_rejects_flat_eda",        2.0, 0.0,   0.01, 0, AURALIS_CAL_EDA_FLAT},
        {"calibration_rejects_low_eda",         0.02, 0.002, 0.01, 0, AURALIS_CAL_EDA_LOW},
        {"calibration_rejects_poor_ppg",        2.0, 0.05,  0.01, 1, AURALIS_CAL_PPG_POOR},
        {"calibration_rejects_motion",          2.0, 0.05,  0.3,  0, AURALIS_CAL_MOTION},
    };
    for (unsigned k = 0; k < sizeof cases / sizeof cases[0]; k++) {
        g_rng = 50 + k; sp_init(&s, 0); s.eda_level = cases[k].level; s.scr_amp = cases[k].scr_amp; s.motion_g = cases[k].noise_motion;
        s.low_freq_bvp = cases[k].low_bvp;
        if (cases[k].scr_amp == 0.0) s.scr_every = 0;
        sp_run(&s, 60 + 300 + 1);
        CHECK(cases[k].name, (s.ip.last_cal_result & cases[k].want) && s.ip.cal_state != AURALIS_CAL_VALID && s.ip.diag.cal_rejections >= 1,
              "result 0x%X state %d", s.ip.last_cal_result, s.ip.cal_state);
    }
    /* flat EDA: the EDA noise term is tiny but nonzero, so the range must be checked, not only sigma > 0 */
    /* EDA in the wrong unit (x1000: nS mistaken for uS) -> sigma far outside the WESAD range -> rejected */
    g_rng = 60; sp_init(&s, 0); s.eda_level = 2000.0; s.scr_amp = 50.0; sp_run(&s, 361);
    CHECK("calibration_rejects_sigma_far_outside_training_range", (s.ip.last_cal_result & AURALIS_CAL_SIGMA_OUT_OF_RANGE) && s.ip.cal_state != AURALIS_CAL_VALID,
          "result 0x%X", s.ip.last_cal_result);
    /* no IMU: motion cannot be checked -> calibration accepted with an explicit warning bit */
    g_rng = 61; sp_init(&s, 0); s.ip.cfg.imu_present = 0; sp_run(&s, 361);
    CHECK("calibration_without_imu_warns_motion_unchecked", s.ip.cal_state == AURALIS_CAL_VALID && (s.ip.cal_result & AURALIS_CAL_WARN_MOTION_UNCHECKED),
          "state %d result 0x%X", s.ip.cal_state, s.ip.cal_result);
    /* recalibration request from RUNNING keeps the filters (already warm) and recalibrates */
    g_rng = 62; sp_calibrated(&s); ip_request_recalibration(&s.ip); sp_run(&s, 0.25);
    CHECK("recalibration_request_starts_calibration", s.ip.phase == AURALIS_PHASE_CALIBRATING && s.ip.fe.calibrated == 0, "phase %d", s.ip.phase);
    { auralis_inference_status w = sp_next_window(&s);
      CHECK("no_alert_while_recalibrating", w.window_alert == 0 && (w.reasons & AURALIS_R_CALIBRATING), "reasons 0x%X", w.reasons); }
}

/* ------------------------------------------------------------------ alert policy */
static void test_alerts(void) {
    /* exhaustive: pushing a withheld window (0) into the 4-of-5 smoother can never raise the smoothed alert */
    int bad = 0;
    for (unsigned h = 0; h < 32; h++) { auralis_smoother sm; sm.hist = (unsigned char)h;
        int before = 0; for (int i = 0; i < 5; i++) before += (h >> i) & 1u; before = before >= 4;
        int after = auralis_smooth_push(&sm, 0); if (after && !before) bad++; }
    CHECK("withheld_window_never_raises_smoothed_alert", bad == 0, "%d histories", bad);

    static sim_pipe s; auralis_inference_status w;
    g_rng = 71; sp_calibrated(&s); s.hr = 112; s.scr_every = 5; s.scr_amp = 0.15; sp_run(&s, 60); w = s.last;
    CHECK("alert_active_before_signal_loss", w.alert_state == AURALIS_ALERT_ACTIVE && w.actuator_on, "state %d", w.alert_state);
    unsigned long raised = s.ip.diag.alerts_raised;
    s.bvp_ok = 0; w = sp_next_window(&s);
    CHECK("signal_loss_suspends_active_alert", w.alert_state == AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS && !w.actuator_on && w.window_alert == 0,
          "state %d actuator %d", w.alert_state, w.actuator_on);
    int stays = 1; for (int k = 0; k < 10; k++) { w = sp_next_window(&s); if (w.alert_state != AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS || w.actuator_on) stays = 0; }
    CHECK("suspension_persists_while_signal_invalid", stays, "state %d", w.alert_state);
    /* signal returns at rest: the alert resolves only through valid windows, to NONE */
    s.bvp_ok = 1; s.hr = 66; s.scr_every = 30; s.scr_amp = 0.05; int valid_seen = 0, wrong = 0;
    for (int k = 0; k < 20; k++) { w = sp_next_window(&s);
        if (w.inference != AURALIS_INFERENCE_VALID && w.alert_state != AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS) wrong++;
        if (w.inference == AURALIS_INFERENCE_VALID) { valid_seen = 1; break; } }
    CHECK("suspension_resolves_only_on_valid_window", valid_seen && wrong == 0 && w.alert_state == AURALIS_ALERT_NONE, "valid %d wrong %d state %d",
          valid_seen, wrong, w.alert_state);
    /* after a long loss the smoother history is cleared: a new alert needs 4 of 5 valid positive windows */
    s.bvp_ok = 0; for (int k = 0; k < 6; k++) sp_next_window(&s); s.bvp_ok = 1; s.hr = 112; s.scr_every = 5; s.scr_amp = 0.15;
    int first_valid = -1, first_alert = -1;
    for (int k = 0; k < 30; k++) { w = sp_next_window(&s);
        if (w.inference == AURALIS_INFERENCE_VALID && first_valid < 0) first_valid = k;
        if (w.alert_state == AURALIS_ALERT_ACTIVE) { first_alert = k; break; } }
    CHECK("new_alert_requires_four_valid_positive_windows", first_valid >= 0 && first_alert == first_valid + 3, "first valid %d first alert %d",
          first_valid, first_alert);
    CHECK("alert_rising_edges_counted", s.ip.diag.alerts_raised == raised + 1, "raised %lu -> %lu", raised, s.ip.diag.alerts_raised);

    /* intermittent invalidity during stress: the alert state never becomes ACTIVE on a withheld window */
    g_rng = 72; sp_calibrated(&s); s.hr = 112; s.scr_every = 5; s.scr_amp = 0.15; int viol = 0;
    for (int k = 0; k < 200; k++) {
        s.bvp_ok = (k % 13) < 9;
        w = sp_next_window(&s);
        if (w.inference != AURALIS_INFERENCE_VALID && (w.alert_state == AURALIS_ALERT_ACTIVE || w.actuator_on || w.window_alert)) viol++;
    }
    CHECK("withheld_windows_never_actuate", viol == 0, "%d violations", viol);
}

/* ------------------------------------------------------------------ long-duration synthetic replay with faults */
static void test_replay(void) {
    static sim_pipe s; g_rng = 81; sp_init(&s, 0);
    size_t sz = sizeof(inference_pipeline);
    long hours = 12, steps = hours * 3600 * 4; long valid = 0, withheld = 0, windows = 0, bad_actuation = 0, recovered = 0;
    int in_fault = 0;
    for (long i = 0; i < steps; i++) {
        long sec = i / 4;
        /* every 20 min: 3 min of stress; every 17 min: 8 s PPG contact loss; every 29 min: 3 s EDA loss */
        int stress = (sec % 1200) >= 900 && (sec % 1200) < 1080;
        s.hr = stress ? 112 : 66; s.scr_every = stress ? 5 : 30; s.scr_amp = stress ? 0.15 : 0.05;
        int f1 = sec > 600 && (sec % 1020) < 8, f2 = sec > 600 && (sec % 1740) < 3;
        s.bvp_ok = !f1; s.eda_ok = !f2;
        if ((f1 || f2) && !in_fault) in_fault = 1;
        if (sp_step(&s)) {
            windows++;
            if (s.last.inference == AURALIS_INFERENCE_VALID) { valid++; if (in_fault) { recovered++; in_fault = 0; } }
            else withheld++;
            if (s.last.inference != AURALIS_INFERENCE_VALID && s.last.actuator_on) bad_actuation++;
        }
    }
    long want_windows = (steps - FE_N_EDA) / 20 + 1;
    CHECK("replay_12h_window_count_exact", windows == want_windows, "windows %ld want %ld", windows, want_windows);
    CHECK("replay_12h_recovers_after_every_fault", recovered >= 60, "recovered %ld", recovered);
    CHECK("replay_12h_no_actuation_on_withheld_windows", bad_actuation == 0, "%ld", bad_actuation);
    CHECK("replay_12h_mostly_valid", valid > 0.85 * windows && withheld > 0, "valid %ld withheld %ld", valid, withheld);
    CHECK("replay_12h_alerts_raised_during_stress", s.ip.diag.alerts_raised >= 30, "alerts %lu", s.ip.diag.alerts_raised);
    CHECK("replay_state_size_fixed", sizeof(inference_pipeline) == sz, "size changed");
    printf("INFO inference_pipeline_bytes %lu ppg_frontend_bytes %lu fe_state_bytes %lu windows %ld valid %ld withheld %ld alerts %lu\n",
           (unsigned long)sizeof(inference_pipeline), (unsigned long)sizeof(ppg_frontend), (unsigned long)sizeof(fe_state),
           windows, valid, withheld, s.ip.diag.alerts_raised);
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    int all = !strcmp(g, "all");
    if (all || !strcmp(g, "max30100"))    test_max30100();
    if (all || !strcmp(g, "clock"))       test_clock();
    if (all || !strcmp(g, "g1"))          test_g1();
    if (all || !strcmp(g, "eda"))         test_eda();
    if (all || !strcmp(g, "compat"))      test_compat();
    if (all || !strcmp(g, "gating"))      test_gating();
    if (all || !strcmp(g, "calibration")) test_calibration();
    if (all || !strcmp(g, "alerts"))      test_alerts();
    if (all || !strcmp(g, "replay"))      test_replay();
    printf("SUMMARY group=%s passed=%d failed=%d\n", g, g_pass, g_fail);
    return g_fail > 100 ? 100 : g_fail;
}
