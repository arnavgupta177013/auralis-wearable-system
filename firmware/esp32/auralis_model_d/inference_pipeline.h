/*
 * inference_pipeline.h - session state machine, calibration validity, window gating and alert policy around the
 * frozen Model D front end (auralis_features.h) and model header (stress_lr_D_w30.h, unchanged).
 * Plain C99, no Arduino code. Inputs: 64 Hz BVP grid samples (ppg_frontend.h), 4 Hz EDA samples (eda_frontend.h),
 * optional |acc| samples, and the PPG acquisition status. Output: one auralis_inference_status per 5 s window.
 *
 * Stress detection only (WESAD laboratory stressor). Not panic or anxiety detection, not a medical device.
 *
 * Rules (see documentation/system-architecture/embedded-signal-quality-pipeline.md for the classification):
 *   - A window is VALID only if every check passes. hr_mean is never replaced by the training median; a window with
 *     a missing input is WITHHELD (the model header's NaN imputation is never acted on).
 *   - Invalid samples never enter a filter (auralis_features.h). Eligibility needs every sample of the window to be
 *     produced after the filter settle time: BVP 6 s + 30 s, EDA 40 s + 30 s of uninterrupted valid samples.
 *   - Acquisition events (PPG contact loss, saturation, discontinuity; invalid EDA) inside that horizon withhold.
 *   - PPG acquisition integrity (ppg_integrity.h): a 2.5 s block without pulse-band power above the broadband noise
 *     floor is an acquisition event too (AURALIS_R_PPG_NO_PULSE_EVIDENCE). Features and model inputs are unchanged.
 *   - Withheld and not-ready windows enter the 4-of-5 smoother as 0, so they can never raise an alert.
 *   - Alert policy (UNVALIDATED design choice): ACTIVE only on a VALID window whose smoothed decision is 1. If an
 *     alert is active and windows become withheld: SUSPENDED_SIGNAL_LOSS, actuator off, until a VALID window decides.
 *     No cooldown or minimum duration is added; the 4-of-5 persistence is the model contract's.
 *   - Calibration: automatic after AURALIS_WARMUP_S (60 s) of valid EDA, aligned to the 5 s window grid, 300 s
 *     (1200 EDA samples), validity rules ported from src/predict.py check_calibration (all failing rules reported).
 *     Warm-up length and the re-calibration policy (automatic retry after a rejection; a calibration is kept through
 *     signal loss while RUNNING) are UNVALIDATED design rules.
 */
#ifndef AURALIS_INFERENCE_PIPELINE_H
#define AURALIS_INFERENCE_PIPELINE_H

#include <stdint.h>
#include <string.h>
#include <math.h>
#include "auralis_features.h"
#include "signal_quality_checks.h"
#include "inference_status.h"
#include "ppg_frontend.h"
#include "eda_frontend.h"
#include "ppg_integrity.h"

#define IP_STEP_N          (FE_STEP_S * FE_FS_EDA)                                   /* 20 EDA samples = 5 s  */
#define IP_MOTION_BLOCKS   (FE_WIN_S / FE_STEP_S)                                    /* 6 blocks of 5 s       */
#define IP_BVP_NEED        ((unsigned long)((AURALIS_BVP_SETTLE_S + FE_WIN_S) * FE_FS_BVP))   /* 2304 */
#define IP_EDA_NEED        ((unsigned long)((AURALIS_EDA_SETTLE_S + FE_WIN_S) * FE_FS_EDA))   /* 280  */
#define IP_PPG_HORIZON_US  ((int64_t)((AURALIS_BVP_SETTLE_S + FE_WIN_S) * 1e6))
#define IP_EDA_HORIZON_US  ((int64_t)((AURALIS_EDA_SETTLE_S + FE_WIN_S) * 1e6))
#define IP_STALE_US        ((int64_t)(AURALIS_PPG_STALE_S * 1e6))
#define IP_BVP_GAP_US      ((int64_t)PPG_FE_GRID_US * 3 / 2)   /* a missing grid sample: BVP discontinuity */

typedef struct {
    int manual_calibration;   /* 1: calibration only through ip_begin_calibration (replay harness)          */
    int imu_present;          /* 0: motion during calibration cannot be checked (warning bit, not rejected) */
    float warmup_s;           /* AURALIS_WARMUP_S                                                           */
    int cal_duration_s;       /* model contract: 300                                                        */
} ip_config;

static inline void ip_default_config(ip_config *c) {
    c->manual_calibration = 0; c->imu_present = 1; c->warmup_s = AURALIS_WARMUP_S; c->cal_duration_s = AURALIS_CAL_DURATION_S_CHECK;
}

/* PPG acquisition status at the time of an EDA sample (from ppg_frontend.h via ip_ppg_status_from_frontend). */
typedef struct {
    int clock_locked, rate_plausible, flat_railed;
    int64_t last_contact_loss_us, last_saturation_us, last_discontinuity_us;   /* INT64_MIN = never */
    float rate_hz;
} ip_ppg_status;

static inline void ip_ppg_status_from_frontend(const ppg_frontend *fe, ip_ppg_status *ps) {
    ps->clock_locked = ppg_fe_clock_locked(fe); ps->rate_plausible = ppg_fe_rate_plausible(fe);
    ps->flat_railed = ppg_fe_flat_railed(fe);
    ps->last_contact_loss_us = fe->last_contact_loss_us; ps->last_saturation_us = fe->last_saturation_us;
    ps->last_discontinuity_us = fe->last_discontinuity_us; ps->rate_hz = ppg_fe_rate_hz(fe);
}

typedef struct {
    ip_config cfg;
    fe_state fe;
    auralis_phase phase;
    auralis_cal_state cal_state;
    uint32_t cal_result;           /* bits of the calibration in use, or of the last attempt          */
    uint32_t last_cal_result;      /* bits of the last completed attempt                              */
    unsigned long cal_start_n;     /* fe.n_eda when the calibration statistics started                */
    int cal_pending;               /* CALIBRATING requested; statistics start at the next grid point  */
    int cal_windows, cal_ppg_bad, cal_motion, cal_motion_unknown;
    float cal_raw_min, cal_raw_max; double cal_raw_sum; unsigned long cal_raw_n;
    /* motion: 5 s blocks aligned with the window grid */
    double mb_sum[IP_MOTION_BLOCKS], mb_sq[IP_MOTION_BLOCKS]; unsigned long mb_n[IP_MOTION_BLOCKS];
    int mb_head, mb_count; double cur_sum, cur_sq; unsigned long cur_n;
    /* acquisition bookkeeping */
    int64_t last_bvp_t; int have_bvp; int bvp_ok_prev;
    int64_t last_eda_invalid_us; int eda_ok_prev;
    ppg_integrity pi;              /* pulse evidence per 2.5 s block (ppg_integrity.h) */
    /* decisions */
    auralis_smoother sm;
    auralis_alert_state alert_state;
    uint32_t window_index;
    auralis_diagnostics diag;
} inference_pipeline;

static inline void ip_init(inference_pipeline *ip, const ip_config *c) {
    memset(ip, 0, sizeof *ip);
    ip->cfg = *c;
    fe_init(&ip->fe);
    ip->phase = AURALIS_PHASE_WAIT_SIGNAL;
    ip->cal_state = AURALIS_CAL_NONE;
    ip->last_eda_invalid_us = INT64_MIN;
    ppgi_init(&ip->pi);
    auralis_smoother_reset(&ip->sm);
    ip->alert_state = AURALIS_ALERT_NONE;
}

/* ---- inputs ---- */
static inline void ip__bvp_invalid(inference_pipeline *ip) {
    ip->diag.ppg_invalid_samples++;
    if (ip->bvp_ok_prev) ip->diag.bvp_filter_resets++;
    ip->bvp_ok_prev = 0;
    fe_bvp_reset(&ip->fe);
    ppgi_reset_segment(&ip->pi);
}

/* One 64 Hz BVP sample from ppg_frontend.h. RESET flag, a non-finite value or a missing grid sample restart the BVP
   filter (no sample bridges a gap). */
static inline void ip_push_bvp(inference_pipeline *ip, const ppg_out_sample *o) {
    if (!isfinite(o->value)) { ip__bvp_invalid(ip); return; }
    if ((o->flags & PPG_OUT_RESET) || (ip->have_bvp && o->t_us - ip->last_bvp_t > IP_BVP_GAP_US)) {
        if (ip->fe.bvp_run) ip->diag.bvp_filter_resets++;
        fe_bvp_reset(&ip->fe);
        ppgi_reset_segment(&ip->pi);
    }
    fe_push_bvp(&ip->fe, o->value);
    ppgi_push(&ip->pi, o->value, ip->fe.r_bvp[(ip->fe.h_bvp + FE_N_BVP - 1) % FE_N_BVP]);
    ip->diag.ppg_samples++;
    ip->last_bvp_t = o->t_us; ip->have_bvp = 1; ip->bvp_ok_prev = 1;
}

/* The acquisition layer reports an invalid PPG period (no output for it): restart the BVP filter. */
static inline void ip_note_ppg_invalid(inference_pipeline *ip) { ip__bvp_invalid(ip); }

/* One |acc| sample in g (any rate; diagnostic in windows, a rule in calibration). */
static inline void ip_push_motion(inference_pipeline *ip, float acc_mag_g) {
    if (!isfinite(acc_mag_g)) return;
    double d = (double)acc_mag_g;
    ip->cur_sum += d; ip->cur_sq += d * d; ip->cur_n++;
}

static inline void ip__motion_close_block(inference_pipeline *ip) {
    int i = (ip->mb_head + ip->mb_count) % IP_MOTION_BLOCKS;
    if (ip->mb_count == IP_MOTION_BLOCKS) { ip->mb_head = (ip->mb_head + 1) % IP_MOTION_BLOCKS; ip->mb_count--; i = (ip->mb_head + ip->mb_count) % IP_MOTION_BLOCKS; }
    ip->mb_sum[i] = ip->cur_sum; ip->mb_sq[i] = ip->cur_sq; ip->mb_n[i] = ip->cur_n; ip->mb_count++;
    ip->cur_sum = ip->cur_sq = 0; ip->cur_n = 0;
}

/* Population SD of |acc| over the last 30 s (src/features.py motion_energy); NAN without IMU or with a gap. */
static inline float ip__motion_sd(const inference_pipeline *ip) {
    if (!ip->cfg.imu_present || ip->mb_count < IP_MOTION_BLOCKS) return NAN;
    double s = 0, q = 0; unsigned long n = 0;
    for (int k = 0; k < IP_MOTION_BLOCKS; k++) {
        int i = (ip->mb_head + k) % IP_MOTION_BLOCKS;
        if (ip->mb_n[i] == 0) return NAN;
        s += ip->mb_sum[i]; q += ip->mb_sq[i]; n += ip->mb_n[i];
    }
    double m = s / (double)n, v = q / (double)n - m * m;
    return (float)sqrt(v > 0 ? v : 0);
}

static inline void ip__cal_begin(inference_pipeline *ip) {
    fe_cal_begin(&ip->fe, (unsigned long)ip->cfg.cal_duration_s * FE_FS_EDA);
    ip->phase = AURALIS_PHASE_CALIBRATING; ip->cal_state = AURALIS_CAL_IN_PROGRESS; ip->cal_pending = 0;
    ip->cal_start_n = ip->fe.n_eda;
    ip->cal_windows = ip->cal_ppg_bad = ip->cal_motion = ip->cal_motion_unknown = 0;
    ip->cal_raw_min = INFINITY; ip->cal_raw_max = -INFINITY; ip->cal_raw_sum = 0; ip->cal_raw_n = 0;
    ip->diag.cal_attempts++;
}

/* Manual mode (replay harness): start the 300 s calibration now. Also usable on a device after a user prompt. */
static inline void ip_begin_calibration(inference_pipeline *ip) { ip__cal_begin(ip); }

/* Re-calibrate (e.g. user command). The filters stay warm; statistics start at the next window grid point. */
static inline void ip_request_recalibration(inference_pipeline *ip) {
    if (ip->phase == AURALIS_PHASE_CALIBRATING) return;
    if (ip->phase == AURALIS_PHASE_WAIT_SIGNAL) return;          /* calibration follows the warm-up anyway */
    ip->fe.calibrating = 0; ip->fe.calibrated = 0;
    ip->phase = AURALIS_PHASE_CALIBRATING; ip->cal_state = AURALIS_CAL_IN_PROGRESS; ip->cal_pending = 1;
}

/* ---- calibration lifecycle hooks for the reliability layer (reliability_manager.h). Additive: no other function
   calls them, so the gating, calibration rules and window arithmetic above and below are unchanged. ---- */

/* Discard the calibration baseline, or abort a calibration in progress. The filters keep running (an EDA filter that
   needs a restart has already been reset by its invalid samples); a new calibration starts automatically on the
   window grid once AURALIS_WARMUP_S of uninterrupted valid EDA exist. Never reuses the discarded sigmas. */
static inline void ip_invalidate_calibration(inference_pipeline *ip) {
    ip->fe.calibrating = 0; ip->fe.calibrated = 0;
    ip->cal_pending = 0;
    ip->cal_state = AURALIS_CAL_NONE; ip->cal_result = 0;
    ip->phase = ip->fe.eda_run > 0 ? AURALIS_PHASE_WARMUP : AURALIS_PHASE_WAIT_SIGNAL;
}

/* Fraction of the 300 s calibration completed (0 while waiting for the grid point); NAN when not calibrating. */
static inline float ip_calibration_progress(const inference_pipeline *ip) {
    if (ip->phase != AURALIS_PHASE_CALIBRATING) return NAN;
    if (ip->cal_pending || !ip->fe.calibrating) return 0.0f;
    float p = (float)(ip->fe.n_eda - ip->cal_start_n) / ((float)ip->cfg.cal_duration_s * (float)FE_FS_EDA);
    return p > 1.0f ? 1.0f : p;
}

/* Fraction of the pre-calibration warm-up (uninterrupted valid EDA) completed, 0..1. */
static inline float ip_warmup_progress(const inference_pipeline *ip) {
    float need = ip->cfg.warmup_s * (float)FE_FS_EDA;
    float p = need > 0.0f ? (float)ip->fe.eda_run / need : 1.0f;
    return p > 1.0f ? 1.0f : p;
}

/* src/predict.py check_calibration, every failing rule reported (the Python version stops at the first). */
static inline uint32_t ip__cal_evaluate(inference_pipeline *ip) {
    uint32_t r = 0;
    int ok = ip->fe.cal_ok;
    if (!ok) r |= AURALIS_CAL_SIGMA_INVALID;
    double range = ip->cal_raw_n ? (double)ip->cal_raw_max - (double)ip->cal_raw_min : 0.0;
    double mean = ip->cal_raw_n ? ip->cal_raw_sum / (double)ip->cal_raw_n : NAN;
    if (range < AURALIS_EDA_FLAT_RANGE_US) r |= AURALIS_CAL_EDA_FLAT;
    if (!(mean >= AURALIS_EDA_MIN_US)) r |= AURALIS_CAL_EDA_LOW;
    double fppg = ip->cal_windows ? (double)ip->cal_ppg_bad / (double)ip->cal_windows : 1.0;
    if (fppg > AURALIS_CAL_PPG_BAD_MAX_FRAC) r |= AURALIS_CAL_PPG_POOR;
    if (!ip->cfg.imu_present || ip->cal_motion_unknown) r |= AURALIS_CAL_WARN_MOTION_UNCHECKED;
    if (ip->cfg.imu_present && ip->cal_windows) {
        double fm = (double)ip->cal_motion / (double)ip->cal_windows;
        if (fm > AURALIS_CAL_MOTION_MAX_FRAC) r |= AURALIS_CAL_MOTION;
    }
    if (ok) {
        double s[2] = { (double)ip->fe.sigma_lp_cal, (double)ip->fe.sigma_ph_cal };
        double lo[2] = { AURALIS_WESAD_SIGMA_LP_CAL_MIN, AURALIS_WESAD_SIGMA_PH_CAL_MIN };
        double hi[2] = { AURALIS_WESAD_SIGMA_LP_CAL_MAX, AURALIS_WESAD_SIGMA_PH_CAL_MAX };
        for (int k = 0; k < 2; k++) {
            if (!(lo[k] / AURALIS_SIGMA_FAR <= s[k] && s[k] <= hi[k] * AURALIS_SIGMA_FAR)) r |= AURALIS_CAL_SIGMA_OUT_OF_RANGE;
            else if (!(lo[k] <= s[k] && s[k] <= hi[k])) r |= AURALIS_CAL_WARN_SIGMA_OUTSIDE_WESAD;
        }
    }
    return r;
}

static inline void ip__cal_finish(inference_pipeline *ip) {
    uint32_t r = ip__cal_evaluate(ip);
    ip->cal_result = r; ip->last_cal_result = r;
    if (r & AURALIS_CAL_REJECT_MASK) {
        ip->fe.calibrated = 0;
        ip->cal_state = AURALIS_CAL_REJECTED; ip->diag.cal_rejections++;
        ip->phase = AURALIS_PHASE_WARMUP;            /* filters are warm: retried at the next grid point (auto mode) */
    } else {
        ip->cal_state = AURALIS_CAL_VALID; ip->phase = AURALIS_PHASE_RUNNING;
    }
}

static inline int ip__within(int64_t t_end, int64_t ev, int64_t horizon) {
    return ev != INT64_MIN && t_end - ev < horizon;
}

/* Gate one window and update the alert state. */
static inline void ip__window(inference_pipeline *ip, int64_t t_us, const fe_window *w, float motion_sd,
                              const ip_ppg_status *ps, auralis_inference_status *st) {
    uint32_t R = 0;
    const fe_state *fe = &ip->fe;
    if (ip->phase == AURALIS_PHASE_CALIBRATING) R |= AURALIS_R_CALIBRATING;
    else if (!fe->calibrated) R |= AURALIS_R_NOT_CALIBRATED;
    /* PPG */
    if (fe->bvp_run < IP_BVP_NEED) R |= AURALIS_R_PPG_INSUFFICIENT_DATA;
    if (ip__within(t_us, ps->last_contact_loss_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_CONTACT;
    if (ip__within(t_us, ps->last_saturation_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_SATURATED;
    if (ip__within(t_us, ps->last_discontinuity_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_DISCONTINUITY;
    if (!ip->have_bvp || t_us - ip->last_bvp_t > IP_STALE_US) R |= AURALIS_R_PPG_STALE;
    if (ps->flat_railed) R |= AURALIS_R_PPG_FLAT_RAILED;
    if (ip__within(t_us, ip->pi.last_fail_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;
    if (!ps->clock_locked) R |= AURALIS_R_PPG_CLOCK_UNLOCKED;
    if (!ps->rate_plausible) R |= AURALIS_R_PPG_RATE_IMPLAUSIBLE;
    if (isnan(w->hr_mean)) R |= AURALIS_R_HR_MISSING;
    else if (!isfinite(w->hr_mean)) R |= AURALIS_R_NONFINITE_FEATURE;
    else if ((double)w->ppg_quality < AURALIS_PPG_QUALITY_MIN || w->n_beats < AURALIS_MIN_BEATS_PER_WINDOW) R |= AURALIS_R_PPG_LOW_QUALITY;
    /* EDA */
    if (fe->eda_run < IP_EDA_NEED) R |= AURALIS_R_EDA_INSUFFICIENT_DATA;
    if (ip__within(t_us, ip->last_eda_invalid_us, IP_EDA_HORIZON_US)) R |= AURALIS_R_EDA_INVALID_SAMPLE;
    if (fe->eda_run >= FE_N_EDA) {
        if ((double)w->eda_range < AURALIS_EDA_FLAT_RANGE_US) R |= AURALIS_R_EDA_FLAT;
        if ((double)w->eda_mean_raw < AURALIS_EDA_MIN_US) R |= AURALIS_R_EDA_LOW;
        if (fe->calibrated && (!isfinite(w->eda_slope_rel) || !isfinite(w->scr_count_rel))) R |= AURALIS_R_NONFINITE_FEATURE;
    }

    auralis_inference_state inf = ip->phase != AURALIS_PHASE_RUNNING ? AURALIS_INFERENCE_NOT_READY
                                : R ? AURALIS_INFERENCE_WITHHELD : AURALIS_INFERENCE_VALID;
    auralis_real xin[AURALIS_N_FEATURES] = { w->hr_mean, w->eda_slope_rel, w->scr_count_rel };
    int all_finite = isfinite(w->hr_mean) && isfinite(w->eda_slope_rel) && isfinite(w->scr_count_rel);
    float z = all_finite ? (float)auralis_logit(xin) : NAN;
    int wa = (inf == AURALIS_INFERENCE_VALID) ? auralis_window_alert(xin) : 0;
    int sm = auralis_smooth_push(&ip->sm, wa);       /* withheld / not-ready windows enter as 0 */

    auralis_alert_state prev = ip->alert_state, nxt;
    if (inf == AURALIS_INFERENCE_VALID) {
        nxt = sm ? AURALIS_ALERT_ACTIVE : AURALIS_ALERT_NONE;
        if (nxt == AURALIS_ALERT_ACTIVE && prev == AURALIS_ALERT_NONE) ip->diag.alerts_raised++;
    } else {
        nxt = (prev == AURALIS_ALERT_NONE) ? AURALIS_ALERT_NONE : AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS;
    }
    ip->alert_state = nxt;

    ip->diag.windows_total++;
    if (inf == AURALIS_INFERENCE_VALID) ip->diag.windows_valid++;
    else if (inf == AURALIS_INFERENCE_WITHHELD) ip->diag.windows_withheld++;
    else ip->diag.windows_not_ready++;

    st->window_index = ip->window_index++;
    st->window_end_us = t_us;
    st->phase = ip->phase; st->cal_state = ip->cal_state; st->cal_result = ip->cal_result;
    st->inference = inf; st->reasons = (inf == AURALIS_INFERENCE_VALID) ? 0u : R;
    st->hr_mean_bpm = w->hr_mean; st->eda_slope_rel = w->eda_slope_rel; st->scr_count_rel = w->scr_count_rel;
    st->logit = z; st->logit_threshold = (float)AURALIS_LOGIT_THRESHOLD_OP1;
    st->ppg_quality = w->ppg_quality; st->n_beats = w->n_beats;
    st->eda_range_us = fe->eda_run >= FE_N_EDA ? w->eda_range : NAN;
    st->eda_mean_us = fe->eda_run >= FE_N_EDA ? w->eda_mean_raw : NAN;
    st->motion_sd_g = motion_sd; st->ppg_rate_hz = ps->rate_hz;
    st->window_alert = (uint8_t)wa;
    st->smoothed_alert = (uint8_t)(inf == AURALIS_INFERENCE_VALID ? sm : 0);
    st->alert_state = nxt; st->actuator_on = (uint8_t)(nxt == AURALIS_ALERT_ACTIVE);
    st->diag = ip->diag;
}

/* One 4 Hz EDA sample at host time t_us (the EDA clock; k * 250000 us on the device). Returns 1 and fills *st when a
   30 s window ends here (every 5 s once 30 s of EDA samples exist, valid or not). */
static inline int ip_push_eda(inference_pipeline *ip, const eda_sample *e, int64_t t_us, const ip_ppg_status *ps,
                              auralis_inference_status *st) {
    fe_state *fe = &ip->fe;
    int valid = e && e->invalid == 0 && isfinite(e->conductance_us);
    int due, cal_ended = 0;
    if (valid) {
        float x = e->conductance_us;
        int in_cal = fe->calibrating;
        due = fe_push_eda_sample(fe, x);
        ip->diag.eda_samples++; ip->eda_ok_prev = 1;
        if (in_cal) {
            if (x < ip->cal_raw_min) ip->cal_raw_min = x;
            if (x > ip->cal_raw_max) ip->cal_raw_max = x;
            ip->cal_raw_sum += (double)x; ip->cal_raw_n++;
            cal_ended = !fe->calibrating;
        }
        if (ip->phase == AURALIS_PHASE_WAIT_SIGNAL) ip->phase = AURALIS_PHASE_WARMUP;
    } else {
        ip->diag.eda_invalid_samples++;
        if (ip->eda_ok_prev) ip->diag.eda_filter_resets++;
        ip->eda_ok_prev = 0;
        due = fe_push_eda_invalid(fe);
        ip->last_eda_invalid_us = t_us;
        if (ip->phase == AURALIS_PHASE_CALIBRATING) {     /* calibration needs uninterrupted valid EDA */
            ip->diag.cal_interruptions++;
            ip->phase = AURALIS_PHASE_WARMUP; ip->cal_state = AURALIS_CAL_NONE; ip->cal_pending = 0;
            fe->calibrated = 0;
        }
    }
    if (fe->n_eda % IP_STEP_N == 0) ip__motion_close_block(ip);
    if (fe->n_eda % PPGI_BLOCK_EDA_N == 0) ppgi_close_block(&ip->pi, t_us);   /* before this tick's window */

    int produced = 0;
    if (due) {
        fe_window w; fe_compute_window(fe, &w);
        float msd = ip__motion_sd(ip);
        /* calibration windows: those lying entirely inside the calibration samples */
        unsigned long n = fe->n_eda;
        if ((fe->calibrating || cal_ended) && n >= ip->cal_start_n + FE_N_EDA &&
            n <= ip->cal_start_n + (unsigned long)ip->cfg.cal_duration_s * FE_FS_EDA) {
            ip->cal_windows++;
            int bad = isnan(w.hr_mean) || (double)w.ppg_quality < AURALIS_PPG_QUALITY_MIN || w.n_beats < AURALIS_MIN_BEATS_PER_WINDOW
                   || ps->flat_railed || !ps->clock_locked || !ps->rate_plausible
                   || ip__within((int64_t)t_us, ps->last_contact_loss_us, (int64_t)(FE_WIN_S * 1e6))
                   || ip__within((int64_t)t_us, ps->last_saturation_us, (int64_t)(FE_WIN_S * 1e6));
            if (bad) ip->cal_ppg_bad++;
            if (isnan(msd)) ip->cal_motion_unknown++;
            else if ((double)msd > AURALIS_MOTION_ENERGY_MAX_G) ip->cal_motion++;
        }
        if (cal_ended) { ip__cal_finish(ip); cal_ended = 0; }
        ip__window(ip, t_us, &w, msd, ps, st);
        produced = 1;
    }
    if (cal_ended) ip__cal_finish(ip);

    /* automatic calibration start (and pending re-calibration) on the window grid after the warm-up */
    if (fe->n_eda % IP_STEP_N == 0 && fe->eda_run >= (unsigned long)(ip->cfg.warmup_s * FE_FS_EDA) && !fe->calibrating) {
        if ((ip->phase == AURALIS_PHASE_CALIBRATING && ip->cal_pending) ||
            (ip->phase == AURALIS_PHASE_WARMUP && !ip->cfg.manual_calibration))
            ip__cal_begin(ip);
    }
    return produced;
}

#endif /* AURALIS_INFERENCE_PIPELINE_H */
