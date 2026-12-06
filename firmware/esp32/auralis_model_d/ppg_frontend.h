/*
 * ppg_frontend.h - sensor-independent PPG acquisition layer: sample clock, per-sample validity, resampling onto the
 * model's 64 Hz grid, and the raw-sample ring used by the flat/railed rule. Plain C99, no Arduino code, no I2C.
 *
 * Input:  bursts of raw optical samples read from a sensor FIFO (MAX30100 today: max30100_fifo.h + the sketch's Wire
 *         calls), each burst stamped with the host monotonic time of the read (esp_timer_get_time(), int64 us) and the
 *         number of samples lost to FIFO overflow. A different sensor (e.g. the MAX30102 planned for the custom PCB)
 *         needs only its own FIFO driver feeding the same call, and its own validation (see the pipeline document).
 * Output: samples on the absolute host-time grid t = m * 15625 us (64 Hz; EDA ticks at k * 250000 us fall on it),
 *         linearly interpolated between two consecutive VALID raw samples, never across an invalid sample or a gap.
 *         The first output after any discontinuity carries PPG_OUT_RESET: the consumer must restart its filters.
 *
 * Sample clock. The MAX30100 data sheet gives no sample-rate accuracy, and FIFO samples carry no timestamps, so:
 *   rate   least-squares slope of (sample index, read time) pairs collected every 250 ms over the last ~30 s.
 *          Each pair's read time lies 0 to 1 sample period after the newest sample was produced; the slope averages
 *          that out. No output before the first estimate from lock_baseline_s of data ("lock").
 *   phase  each burst's samples continue the previous sample times at the estimated period; the residual
 *          r = t_read - t_newest (expected in [0, T)) is steered toward T/2 with a small gain. With reads that are
 *          commensurate with the sample rate (e.g. exactly 4 samples per 40 ms read) the true sub-period phase is
 *          unobservable: absolute sample times are then known only to within one sample period. Relative timing
 *          (what hr_mean depends on) is tracked closely; tests/pipeline_unit_tests.c "clock" measures both.
 *   faults r outside [-timing_tolerance, T + timing_tolerance] -> timing resync (samples vanished, sensor reset, bus
 *          stall): RESET, no interpolation across. FIFO overflow (lost > 0) -> the burst is discarded and the next
 *          burst re-anchors the clock. A measured rate outside nominal +- rate_tolerance means the sensor is not
 *          configured as assumed (e.g. 50 sps instead of 100): no output while implausible.
 * Validity per raw sample (both thresholds are configuration, not physiology):
 *   contact     raw < contact_min_code (the prototype's bench value 10000 for a 16-bit fingertip reading; NOT
 *               validated: set from the prototype's IR printout, to be re-derived on recordings after IEC approval)
 *   saturation  raw >= full_scale_code (ADC at full scale: any change in LED current or ambient light is clipped)
 * Polarity: raw counts are proportional to detected light; more arterial blood absorbs more light, so counts fall at
 *   systole (reflectance-PPG physics; the MAX30100 data sheet does not state a sign). invert_polarity=1 outputs -raw
 *   so systolic peaks point up like WESAD BVP. Software handling is unit-tested on synthetic pulses only; the
 *   physical sign on the prototype is NOT validated.
 */
#ifndef AURALIS_PPG_FRONTEND_H
#define AURALIS_PPG_FRONTEND_H

#include <stdint.h>
#include <string.h>
#include <math.h>
#include "signal_quality_checks.h"

#define PPG_FE_GRID_US            15625      /* 1e6 / 64 */
#define PPG_FE_MAX_OUT_PER_BURST  48         /* 16 samples at >= 37.5 Hz span < 0.43 s: < 28 grid points, + margin */
#define PPG_OUT_RESET             0x01u      /* first sample of a new continuous segment: restart filters */
#define PPG_FE_BASE_CAP           128        /* rate-estimate pairs (one per 250 ms: ~32 s) */
#define PPG_FE_BASE_PUSH_US       250000
#define PPG_FE_BASE_SPAN_US       30000000LL
#define PPG_FE_RAW_CAP            4096       /* raw ring: > 30 s at 125 sps (100 sps + 25 %) */
#define PPG_FE_WINDOW_S           30.0       /* = model window (FE_WIN_S) */

typedef struct {
    float    nominal_rate_hz;      /* configured sensor rate (MAX30100: 100 sps)                              */
    uint32_t full_scale_code;      /* raw >= this: saturated (MAX30100 16-bit: 0xFFFF)                         */
    uint32_t contact_min_code;     /* raw < this: no tissue in front of the sensor (bench value, unvalidated)  */
    int      invert_polarity;      /* 1: output -raw (counts fall at systole)                                 */
    float    lock_baseline_s;      /* data needed before the first rate estimate                               */
    float    rate_tolerance;       /* |measured / nominal - 1| above this: rate implausible                    */
    float    timing_tolerance_s;   /* phase residual beyond [0, T] by more than this: timing resync           */
    float    phase_gain;           /* fraction of the phase residual corrected per burst                       */
} ppg_fe_config;

static inline void ppg_fe_default_config(ppg_fe_config *c) {
    c->nominal_rate_hz = 100.0f; c->full_scale_code = 0xFFFFu; c->contact_min_code = 10000u; c->invert_polarity = 1;
    c->lock_baseline_s = 5.0f; c->rate_tolerance = 0.25f; c->timing_tolerance_s = 0.030f; c->phase_gain = 1.0f / 32.0f;
}

typedef struct { int64_t t_us; float value; uint8_t flags; } ppg_out_sample;

typedef struct {   /* cumulative since ppg_fe_init; diagnostics only */
    unsigned long bursts, samples, outputs;
    unsigned long contact_invalid_samples, saturated_samples;
    unsigned long samples_lost_overflow, overflow_events, overflow_count_unknown;
    unsigned long timing_resyncs, config_changes, rate_implausible_events, output_overruns;
} ppg_fe_diagnostics;

typedef struct {
    ppg_fe_config cfg;
    /* sample clock */
    int locked, plausible, need_anchor;
    double period_us;                          /* estimated sample period                                     */
    double t_newest;                           /* assigned time of the newest sample (us)                      */
    uint32_t seg_count;                        /* samples since the rate baseline (re)started                 */
    int64_t base_t[PPG_FE_BASE_CAP]; uint32_t base_n[PPG_FE_BASE_CAP];
    int base_head, base_len; int64_t base_last_push;
    int64_t t_last_read; int have_read;
    /* resampler */
    int prev_valid; double prev_t; float prev_v;
    int64_t next_grid_m; int pending_reset;
    /* raw ring (all samples in arrival order, for the flat/railed rule) */
    uint16_t raw[PPG_FE_RAW_CAP]; int raw_head, raw_len;
    /* most recent events (host time, INT64_MIN = never) */
    int64_t last_discontinuity_us, last_contact_loss_us, last_saturation_us;
    ppg_fe_diagnostics diag;
} ppg_frontend;

static inline void ppg_fe_init(ppg_frontend *fe, const ppg_fe_config *c) {
    memset(fe, 0, sizeof *fe);
    fe->cfg = *c;
    fe->period_us = 1e6 / (double)c->nominal_rate_hz;
    fe->plausible = 1;
    fe->pending_reset = 1;
    fe->last_discontinuity_us = fe->last_contact_loss_us = fe->last_saturation_us = INT64_MIN;
}

static inline int   ppg_fe_clock_locked(const ppg_frontend *fe)   { return fe->locked; }
static inline int   ppg_fe_rate_plausible(const ppg_frontend *fe) { return fe->plausible; }
static inline float ppg_fe_rate_hz(const ppg_frontend *fe)        { return fe->locked ? (float)(1e6 / fe->period_us) : 0.0f; }

/* Sensor reconfigured (LED current, ADC range, mode) by the application: samples before and after are not comparable.
   A change of the SAMPLE RATE needs ppg_fe_init with the new nominal rate instead. */
static inline void ppg_fe_note_config_change(ppg_frontend *fe, int64_t t_us) {
    fe->diag.config_changes++;
    fe->last_discontinuity_us = t_us;
    fe->prev_valid = 0; fe->pending_reset = 1;
}

/* ---- internals ---- */
static inline void ppg_fe__base_clear(ppg_frontend *fe) { fe->base_len = 0; fe->base_head = 0; fe->seg_count = 0; }

static inline void ppg_fe__base_push(ppg_frontend *fe, uint32_t n, int64_t t) {
    if (fe->base_len > 0 && t - fe->base_last_push < PPG_FE_BASE_PUSH_US) return;
    int i = (fe->base_head + fe->base_len) % PPG_FE_BASE_CAP;
    if (fe->base_len == PPG_FE_BASE_CAP) { fe->base_head = (fe->base_head + 1) % PPG_FE_BASE_CAP; fe->base_len--; i = (fe->base_head + fe->base_len) % PPG_FE_BASE_CAP; }
    fe->base_n[i] = n; fe->base_t[i] = t; fe->base_len++; fe->base_last_push = t;
    while (fe->base_len > 2 && t - fe->base_t[fe->base_head] > PPG_FE_BASE_SPAN_US) {
        fe->base_head = (fe->base_head + 1) % PPG_FE_BASE_CAP; fe->base_len--;
    }
}

/* Least-squares period (us per sample) and the fitted read time at sample index n_at. Returns 0 if the baseline is
   too short for an estimate. */
static inline int ppg_fe__base_fit(const ppg_frontend *fe, uint32_t n_at, double *period, double *t_at) {
    if (fe->base_len < 3) return 0;
    int h = fe->base_head, l = (fe->base_head + fe->base_len - 1) % PPG_FE_BASE_CAP;
    double span_s = (double)(fe->base_t[l] - fe->base_t[h]) * 1e-6;
    if (span_s < (double)fe->cfg.lock_baseline_s) return 0;
    int64_t t0 = fe->base_t[h]; uint32_t n0 = fe->base_n[h];
    double sn = 0, st = 0;
    for (int k = 0; k < fe->base_len; k++) { int i = (h + k) % PPG_FE_BASE_CAP; sn += (double)(fe->base_n[i] - n0); st += (double)(fe->base_t[i] - t0); }
    double nb = sn / fe->base_len, tb = st / fe->base_len, snn = 0, snt = 0;
    for (int k = 0; k < fe->base_len; k++) {
        int i = (h + k) % PPG_FE_BASE_CAP; double dn = (double)(fe->base_n[i] - n0) - nb, dt = (double)(fe->base_t[i] - t0) - tb;
        snn += dn * dn; snt += dn * dt;
    }
    if (!(snn > 0)) return 0;
    *period = snt / snn;
    *t_at = (double)t0 + tb + *period * ((double)(n_at - n0) - nb);
    return *period > 0;
}

static inline void ppg_fe__update_plausible(ppg_frontend *fe) {
    double rate = 1e6 / fe->period_us, nom = (double)fe->cfg.nominal_rate_hz;
    int ok = fabs(rate / nom - 1.0) <= (double)fe->cfg.rate_tolerance;
    if (!ok && fe->plausible) fe->diag.rate_implausible_events++;
    if (ok != fe->plausible) { fe->prev_valid = 0; fe->pending_reset = 1; }
    fe->plausible = ok;
}

static inline void ppg_fe__raw_push(ppg_frontend *fe, uint32_t raw) {
    fe->raw[(fe->raw_head + fe->raw_len) % PPG_FE_RAW_CAP] = (uint16_t)(raw > 0xFFFFu ? 0xFFFFu : raw);
    if (fe->raw_len < PPG_FE_RAW_CAP) fe->raw_len++; else fe->raw_head = (fe->raw_head + 1) % PPG_FE_RAW_CAP;
}

static inline int64_t ppg_fe__ceil_grid(double t_us) { return (int64_t)ceil(t_us / (double)PPG_FE_GRID_US); }

/* One raw sample at assigned time t (us): validity, then interpolation onto the grid. Returns outputs written. */
static inline int ppg_fe__sample(ppg_frontend *fe, uint32_t raw, double t, int emit, ppg_out_sample *out, int cap) {
    if (raw >= fe->cfg.full_scale_code) {
        fe->diag.saturated_samples++; fe->last_saturation_us = (int64_t)t;
        fe->prev_valid = 0; fe->pending_reset = 1; return 0;
    }
    if (raw < fe->cfg.contact_min_code) {
        fe->diag.contact_invalid_samples++; fe->last_contact_loss_us = (int64_t)t;
        fe->prev_valid = 0; fe->pending_reset = 1; return 0;
    }
    if (!emit) { fe->prev_valid = 0; fe->pending_reset = 1; return 0; }
    float v = fe->cfg.invert_polarity ? -(float)raw : (float)raw;
    int m = 0;
    if (!fe->prev_valid) {                                  /* segment start: first grid point at or after t */
        int64_t g = ppg_fe__ceil_grid(t);
        if (g > fe->next_grid_m) fe->next_grid_m = g;
    } else {
        while ((double)fe->next_grid_m * PPG_FE_GRID_US <= t) {
            double tg = (double)fe->next_grid_m * PPG_FE_GRID_US;
            if (tg >= fe->prev_t) {
                if (m >= cap) { fe->diag.output_overruns++; fe->pending_reset = 1; }
                else {
                    float frac = (float)((tg - fe->prev_t) / (t - fe->prev_t));
                    out[m].t_us = fe->next_grid_m * (int64_t)PPG_FE_GRID_US;
                    out[m].value = fe->prev_v + frac * (v - fe->prev_v);
                    out[m].flags = fe->pending_reset ? PPG_OUT_RESET : 0u;
                    fe->pending_reset = 0; m++;
                }
            }
            fe->next_grid_m++;
        }
    }
    fe->prev_valid = 1; fe->prev_t = t; fe->prev_v = v;
    return m;
}

/* Feed one FIFO burst. raw: n samples, oldest first. lost: samples lost to FIFO overflow before this read (from the
   sensor's overflow counter); lost_unknown: the counter saturated. t_read_us: host time of the read.
   Writes up to cap grid samples to out (cap >= PPG_FE_MAX_OUT_PER_BURST); returns how many. */
static inline int ppg_fe_push_burst(ppg_frontend *fe, const uint32_t *raw, int n, int lost, int lost_unknown,
                                    int64_t t_read_us, ppg_out_sample *out, int cap) {
    fe->diag.bursts++;
    int64_t dt_read = fe->have_read ? t_read_us - fe->t_last_read : 0;
    fe->t_last_read = t_read_us; fe->have_read = 1;
    if (lost > 0) {                                         /* overflow: discard, re-anchor on the next burst */
        fe->diag.samples_lost_overflow += (unsigned long)lost; fe->diag.overflow_events++;
        if (lost_unknown) fe->diag.overflow_count_unknown++;
        fe->diag.samples += (unsigned long)(n > 0 ? n : 0);
        fe->last_discontinuity_us = t_read_us;
        fe->prev_valid = 0; fe->pending_reset = 1; fe->need_anchor = 1;
        ppg_fe__base_clear(fe);
        return 0;
    }
    if (n <= 0) return 0;
    fe->diag.samples += (unsigned long)n;
    for (int i = 0; i < n; i++) ppg_fe__raw_push(fe, raw[i]);

    double T = fe->period_us;
    if (!fe->locked) {
        /* before the first rate estimate: a read gap the FIFO cannot have bridged without overflowing means samples
           vanished without the counter seeing it (sensor reset, bus fault): restart the baseline */
        double max_gap = 16.0 * 1e6 / ((double)fe->cfg.nominal_rate_hz * (1.0 - (double)fe->cfg.rate_tolerance));
        if (fe->need_anchor || (double)dt_read > max_gap) { ppg_fe__base_clear(fe); fe->need_anchor = 0; }
        fe->seg_count += (uint32_t)n;
        ppg_fe__base_push(fe, fe->seg_count - 1, t_read_us);
        double p, t_at;
        if (!ppg_fe__base_fit(fe, fe->seg_count - 1, &p, &t_at)) {
            for (int i = 0; i < n; i++) {                   /* validity bookkeeping only (no sample times yet) */
                if (raw[i] >= fe->cfg.full_scale_code) { fe->diag.saturated_samples++; fe->last_saturation_us = t_read_us; }
                else if (raw[i] < fe->cfg.contact_min_code) { fe->diag.contact_invalid_samples++; fe->last_contact_loss_us = t_read_us; }
            }
            return 0;
        }
        fe->locked = 1; fe->period_us = p; T = p;
        fe->t_newest = t_at - 0.5 * T;                      /* read times lie on average T/2 after the newest sample */
        fe->prev_valid = 0; fe->pending_reset = 1;
        ppg_fe__update_plausible(fe);
        int m = 0, emit = fe->plausible;
        for (int i = 0; i < n; i++) {
            double t = fe->t_newest - (double)(n - 1 - i) * T;
            m += ppg_fe__sample(fe, raw[i], t, emit, out + m, cap - m);
        }
        fe->diag.outputs += (unsigned long)m;
        return m;
    }

    double t_first, step;
    if (fe->need_anchor) {                                  /* after an overflow: anchor on this read */
        fe->need_anchor = 0;
        fe->t_newest = (double)t_read_us - 0.5 * T;
        t_first = fe->t_newest - (double)(n - 1) * T; step = T;
        fe->prev_valid = 0; fe->pending_reset = 1;
        ppg_fe__base_clear(fe);
    } else {
        double t_new = fe->t_newest + (double)n * T, r = (double)t_read_us - t_new;
        double tol = (double)fe->cfg.timing_tolerance_s * 1e6;
        if (r < -tol || r > T + tol) {                      /* timing fault: samples missing or clock inconsistent */
            fe->diag.timing_resyncs++;
            fe->last_discontinuity_us = t_read_us;
            fe->t_newest = (double)t_read_us - 0.5 * T;
            t_first = fe->t_newest - (double)(n - 1) * T; step = T;
            fe->prev_valid = 0; fe->pending_reset = 1;
            ppg_fe__base_clear(fe);
        } else {
            double c = (double)fe->cfg.phase_gain * (r - 0.5 * T);
            if (c > 0.25 * T) c = 0.25 * T;
            if (c < -0.25 * T) c = -0.25 * T;
            step = T + c / (double)n;                       /* spread the correction over the burst */
            t_first = fe->t_newest + step;
            fe->t_newest = t_new + c;
        }
    }
    fe->seg_count += (uint32_t)n;
    ppg_fe__base_push(fe, fe->seg_count - 1, t_read_us);
    { double p, t_at; if (ppg_fe__base_fit(fe, fe->seg_count - 1, &p, &t_at)) { fe->period_us = p; ppg_fe__update_plausible(fe); } }

    int m = 0, emit = fe->plausible;
    for (int i = 0; i < n; i++) m += ppg_fe__sample(fe, raw[i], t_first + (double)i * step, emit, out + m, cap - m);
    fe->diag.outputs += (unsigned long)m;
    return m;
}

/* Step F gate G1 (flat / railed / clipped) on the most recent model window of RAW samples at the sensor's own rate
   (30 s x measured rate, or nominal before lock). Same rule as auralis_flat_railed() in signal_quality_checks.h,
   evaluated on the integer codes (exact). Fewer samples than a window: evaluated on what exists (0 samples: flagged). */
static inline int ppg_fe_flat_railed(const ppg_frontend *fe) {
    double rate = fe->locked ? 1e6 / fe->period_us : (double)fe->cfg.nominal_rate_hz;
    int n = (int)lround(PPG_FE_WINDOW_S * rate);
    if (n > fe->raw_len) n = fe->raw_len;
    if (n <= 0) return 1;
    int s = fe->raw_head + fe->raw_len - n;
    uint16_t mx = 0, mn = 0xFFFF;
    for (int k = 0; k < n; k++) { uint16_t v = fe->raw[(s + k) % PPG_FE_RAW_CAP]; if (v > mx) mx = v; if (v < mn) mn = v; }
    if (mx == mn) return 1;
    int cmx = 0, cmn = 0;
    for (int k = 0; k < n; k++) { uint16_t v = fe->raw[(s + k) % PPG_FE_RAW_CAP]; if (v == mx) cmx++; if (v == mn) cmn++; }
    int c = (cmx > cmn ? cmx : cmn) - 1;
    return (double)c / (double)n > AURALIS_PPG_RAIL_FRAC;
}

#endif /* AURALIS_PPG_FRONTEND_H */
