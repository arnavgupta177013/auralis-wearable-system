/*
 * reliability_manager.h - device-level reliability state, calibration lifecycle, bounded sensor recovery and
 * reset history, layered OVER the existing inference pipeline (inference_pipeline.h). Plain C99, no Arduino code.
 *
 * Stress detection only (WESAD laboratory stressor). Not panic or anxiety detection, not a medical device.
 *
 * This layer does not compete with the pipeline's session phases: it derives one operational state from the
 * pipeline phase and calibration state, the gating result of the latest window, acquisition events and sensor
 * health. It never changes a feature, the model, a gating rule or a calibration acceptance rule. Its only writes to
 * the pipeline are the existing ip_request_recalibration() and the additive ip_invalidate_calibration().
 *
 * Event categories (documentation/system-architecture/embedded-reliability-and-alert-management.md, section 4):
 *   1 SUSPEND INFERENCE       window withheld, calibration and filters kept: PPG contact loss, saturation, stale
 *                             PPG, low PPG quality, flat/railed PPG, flat or low EDA.
 *   2 SIGNAL-PROCESSING       filter restart + settle time, calibration kept: PPG discontinuity (FIFO overflow,
 *     REINITIALISATION        timing resync, MAX30100 re-initialisation), non-finite BVP, EDA invalid for less
 *                             than REL_CAL_INVALIDATE_EDA_SAMPLES (handled by the pipeline itself).
 *   3 FULL RECALIBRATION      any reset (no calibration is stored across resets), EDA zero step repeated, EDA
 *                             invalid for >= REL_CAL_INVALIDATE_EDA_SAMPLES (possible electrode removal), manual
 *                             request, rejected or interrupted calibration, latched-fault clearance.
 * The calibration baseline is EDA-only (sigma_lp_cal, sigma_ph_cal), so PPG faults never invalidate it.
 *
 * All parameters marked PROVISIONAL are engineering choices for the prototype, not validated on hardware or people.
 * Times are uint32_t milliseconds (unsigned differences, exact across the 2^32 wrap) except pipeline timestamps,
 * which stay int64_t microseconds on the EDA clock.
 */
#ifndef AURALIS_RELIABILITY_MANAGER_H
#define AURALIS_RELIABILITY_MANAGER_H

#include <stdint.h>
#include <string.h>
#include <math.h>
#include "inference_pipeline.h"

/* ---- PROVISIONAL engineering parameters ---- */
#define REL_SENSOR_RETRY_BASE_MS        2000u   /* first retry interval = the existing 2 s MAX30100 silence rule    */
#define REL_SENSOR_RETRY_MAX_MS         32000u  /* back-off cap: one bounded attempt every 32 s at most              */
#define REL_SENSOR_ATTENTION_FAILS      6u      /* unconfirmed recoveries in a row (~94 s) -> manual attention       */
#define REL_EDA_FAULT_FRAMES            8u      /* ADS1115 frames in a row without one conversion (2 s) -> fault     */
#define REL_CAL_INVALIDATE_EDA_SAMPLES  240u    /* 60 s of continuous invalid EDA -> calibration baseline discarded  */
#define REL_LATCH_ABNORMAL_RESETS       3u      /* abnormal resets in a row -> latched fault (actuator inhibited)    */
#define REL_HEALTHY_UPTIME_MS           600000u /* 10 min without a reset clears the consecutive-reset count         */

/* Gating reasons by meaning (inference_status.h bits). */
#define REL_SETTLE_REASONS  (AURALIS_R_PPG_INSUFFICIENT_DATA | AURALIS_R_EDA_INSUFFICIENT_DATA | AURALIS_R_PPG_CLOCK_UNLOCKED)
#define REL_HORIZON_REASONS (AURALIS_R_PPG_CONTACT | AURALIS_R_PPG_SATURATED | AURALIS_R_PPG_DISCONTINUITY | \
                             AURALIS_R_EDA_INVALID_SAMPLE | AURALIS_R_PPG_NO_PULSE_EVIDENCE)

/* ---- operational state ---- */
typedef enum {
    REL_STARTUP = 0,            /* boot: sensor initialisation and the EDA zero step                               */
    REL_CALIBRATION_REQUIRED,   /* no valid calibration: waiting for EDA contact or the 60 s pre-calibration warm-up */
    REL_CALIBRATING,            /* 300 s calibration in progress                                                    */
    REL_CALIBRATION_REJECTED,   /* the latest attempt was rejected (reasons kept); the retry may already be running  */
    REL_WARMUP,                 /* calibrated; windows not yet eligible only because filters are still settling      */
    REL_MONITORING_READY,       /* calibrated and the latest window VALID: the only state that permits an alert      */
    REL_DEGRADED_SIGNAL,        /* calibrated; signal quality or an acquisition event withholds the windows          */
    REL_SENSOR_FAULT,           /* a required sensor is not communicating; bounded recovery attempts running         */
    REL_RECOVERY,               /* after degradation or a fault: no new event, filters settling                      */
    REL_LATCHED_FAULT,          /* repeated abnormal resets: alerts inhibited until explicitly cleared               */
    REL_STATE_COUNT
} rel_state;

static const char *const REL_STATE_NAMES[REL_STATE_COUNT] = {
    "startup", "calibration_required", "calibrating", "calibration_rejected", "warmup", "monitoring_ready",
    "degraded_signal", "sensor_fault", "recovery", "latched_fault"
};

#define REL_B(s) (1u << (s))
/* Allowed transitions (from -> mask of to). Every state except LATCHED can reach SENSOR_FAULT and LATCHED; READY is
   reachable only from states in which a VALID window can be produced, never directly from a fault or startup. */
static const uint16_t REL_ALLOWED[REL_STATE_COUNT] = {
    /* STARTUP       */ REL_B(REL_CALIBRATION_REQUIRED) | REL_B(REL_SENSOR_FAULT) | REL_B(REL_LATCHED_FAULT),
    /* CAL_REQUIRED  */ REL_B(REL_CALIBRATING) | REL_B(REL_CALIBRATION_REJECTED) | REL_B(REL_SENSOR_FAULT) |
                        REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* CALIBRATING   */ REL_B(REL_CALIBRATION_REQUIRED) | REL_B(REL_CALIBRATION_REJECTED) | REL_B(REL_WARMUP) |
                        REL_B(REL_MONITORING_READY) | REL_B(REL_DEGRADED_SIGNAL) | REL_B(REL_SENSOR_FAULT) |
                        REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* CAL_REJECTED  */ REL_B(REL_CALIBRATING) | REL_B(REL_CALIBRATION_REQUIRED) | REL_B(REL_WARMUP) |
                        REL_B(REL_MONITORING_READY) | REL_B(REL_DEGRADED_SIGNAL) | REL_B(REL_SENSOR_FAULT) |
                        REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* WARMUP        */ REL_B(REL_MONITORING_READY) | REL_B(REL_DEGRADED_SIGNAL) | REL_B(REL_CALIBRATION_REQUIRED) |
                        REL_B(REL_CALIBRATING) | REL_B(REL_SENSOR_FAULT) | REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* READY         */ REL_B(REL_DEGRADED_SIGNAL) | REL_B(REL_RECOVERY) | REL_B(REL_CALIBRATION_REQUIRED) |
                        REL_B(REL_CALIBRATING) | REL_B(REL_SENSOR_FAULT) | REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* DEGRADED      */ REL_B(REL_MONITORING_READY) | REL_B(REL_RECOVERY) | REL_B(REL_CALIBRATION_REQUIRED) |
                        REL_B(REL_CALIBRATING) | REL_B(REL_SENSOR_FAULT) | REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* SENSOR_FAULT  */ REL_B(REL_STARTUP) | REL_B(REL_CALIBRATION_REQUIRED) | REL_B(REL_CALIBRATING) |
                        REL_B(REL_CALIBRATION_REJECTED) | REL_B(REL_RECOVERY) | REL_B(REL_DEGRADED_SIGNAL) |
                        REL_B(REL_LATCHED_FAULT),
    /* RECOVERY      */ REL_B(REL_MONITORING_READY) | REL_B(REL_DEGRADED_SIGNAL) | REL_B(REL_CALIBRATION_REQUIRED) |
                        REL_B(REL_CALIBRATING) | REL_B(REL_SENSOR_FAULT) | REL_B(REL_LATCHED_FAULT) | REL_B(REL_STARTUP),
    /* LATCHED       */ REL_B(REL_CALIBRATION_REQUIRED)
};

/* ---- active faults (bit mask) ---- */
enum {
    REL_F_PPG_SENSOR       = 1u << 0,   /* MAX30100 not found, silent or not communicating                    */
    REL_F_EDA_SENSOR       = 1u << 1,   /* ADS1115 not found or no conversion in REL_EDA_FAULT_FRAMES frames    */
    REL_F_PPG_ATTENTION    = 1u << 2,   /* MAX30100 recovery failed REL_SENSOR_ATTENTION_FAILS times in a row   */
    REL_F_EDA_ATTENTION    = 1u << 3,   /* ADS1115 recovery failed REL_SENSOR_ATTENTION_FAILS times in a row    */
    REL_F_LATCHED          = 1u << 4,   /* REL_LATCH_ABNORMAL_RESETS abnormal resets in a row                   */
    REL_F_SIGNAL_LOSS      = 1u << 5,   /* acquisition event or stale PPG since the latest window               */
    REL_F_PROGRESS_STALL   = 1u << 6,   /* progress watchdog withholding its feed (set by the sketch)           */
    REL_F_POWER_INTERLOCK  = 1u << 7,   /* Rev C: not a confirmed battery-only condition (power_safety.h)       */
    REL_F_EXCITATION       = 1u << 8    /* Rev C: EDA excitation fault latched (eda_excitation.h)               */
};
#define REL_F_COUNT 9
static const char *const REL_FAULT_NAMES[REL_F_COUNT] = {
    "ppg_sensor", "eda_sensor", "ppg_needs_attention", "eda_needs_attention", "repeated_reset_latched",
    "signal_loss", "progress_stall", "power_interlock", "eda_excitation_fault"
};

typedef enum { REL_CAL_OUTCOME_NONE = 0, REL_CAL_OUTCOME_ACCEPTED, REL_CAL_OUTCOME_REJECTED,
               REL_CAL_OUTCOME_INTERRUPTED } rel_cal_outcome;
static const char *const REL_CAL_OUTCOME_NAMES[4] = { "none", "accepted", "rejected", "interrupted" };

typedef enum { REL_INV_NONE = 0, REL_INV_MANUAL_REQUEST, REL_INV_PROLONGED_EDA_LOSS, REL_INV_PIPELINE_RESTART,
               REL_INV_LATCH_CLEARED, REL_INV_COUNT } rel_invalidation;
static const char *const REL_INV_NAMES[REL_INV_COUNT] = { "none", "manual_request", "prolonged_eda_loss",
                                                          "pipeline_restart", "latch_cleared" };

/* window classes (latest window seen by the reliability layer) */
typedef enum { REL_WC_NONE = 0, REL_WC_VALID, REL_WC_SETTLING, REL_WC_DEGRADED_QUALITY, REL_WC_DEGRADED_LOSS } rel_window_class;

/* ---- bounded sensor recovery (one per required sensor) ---- */
typedef struct {
    uint8_t present;             /* initialised at least once since boot                          */
    uint8_t fault;               /* communication fault active                                    */
    uint8_t awaiting_data;       /* re-initialised; recovery confirmed only when data flows       */
    uint8_t needs_attention;     /* REL_SENSOR_ATTENTION_FAILS unconfirmed recoveries in a row    */
    uint32_t consecutive_failures, consecutive_errors;
    uint32_t backoff_ms, next_attempt_ms, fault_since_ms;
    uint32_t attempts, recoveries, faults, comm_errors;
} rel_sensor_health;

static inline void rsh_init(rel_sensor_health *h) { memset(h, 0, sizeof *h); h->backoff_ms = REL_SENSOR_RETRY_BASE_MS; }

static inline void rsh__failed(rel_sensor_health *h) {
    h->consecutive_failures++;
    if (h->consecutive_failures >= REL_SENSOR_ATTENTION_FAILS) h->needs_attention = 1;
}

/* Declare (or re-confirm) a communication fault. A fault reported while awaiting data means the last recovery
   attempt did not deliver data: it counts as a failed attempt. */
static inline void rsh_fault(rel_sensor_health *h, uint32_t now_ms) {
    if (!h->fault) {
        h->fault = 1; h->faults++; h->fault_since_ms = now_ms;
        h->backoff_ms = REL_SENSOR_RETRY_BASE_MS; h->next_attempt_ms = now_ms; h->consecutive_failures = 0;
    } else if (h->awaiting_data) {
        h->awaiting_data = 0; rsh__failed(h);
    }
}

/* One failed transfer; limit consecutive failures declare a fault (limit 0: count only). */
static inline void rsh_comm_error(rel_sensor_health *h, uint32_t limit, uint32_t now_ms) {
    h->comm_errors++; h->consecutive_errors++;
    if (limit && h->consecutive_errors >= limit) rsh_fault(h, now_ms);
}

static inline int rsh_recovery_due(const rel_sensor_health *h, uint32_t now_ms) {
    return h->fault && !h->awaiting_data && (int32_t)(now_ms - h->next_attempt_ms) >= 0;
}

/* Result of one bounded recovery attempt (re-initialisation). The next attempt is scheduled with exponential
   back-off whatever the result, so a sensor that answers but delivers nothing cannot cause a tight retry loop. */
static inline void rsh_recovery_result(rel_sensor_health *h, int ok, uint32_t now_ms) {
    h->attempts++;
    if (ok) h->awaiting_data = 1; else rsh__failed(h);
    h->next_attempt_ms = now_ms + h->backoff_ms;
    h->backoff_ms = h->backoff_ms >= REL_SENSOR_RETRY_MAX_MS / 2 ? REL_SENSOR_RETRY_MAX_MS : h->backoff_ms * 2u;
}

/* Data arrived: the sensor is healthy; an active fault is cleared and counted as a recovery. */
static inline void rsh_data_ok(rel_sensor_health *h) {
    h->consecutive_errors = 0; h->present = 1;
    if (h->fault) {
        h->fault = 0; h->awaiting_data = 0; h->recoveries++;
        h->consecutive_failures = 0; h->needs_attention = 0; h->backoff_ms = REL_SENSOR_RETRY_BASE_MS;
    }
}

/* Transfers allowed: always without a fault; during a fault only after a successful re-initialisation. */
static inline int rsh_poll_allowed(const rel_sensor_health *h) { return !h->fault || h->awaiting_data; }

/* ---- reset history (kept by the sketch in RTC no-init memory: survives software, watchdog, panic and brownout
   resets, not power-on). Corrupted or first-boot contents are detected by the magic and check words. ---- */
typedef enum { REL_RESET_POWER_ON = 0, REL_RESET_ABNORMAL, REL_RESET_OTHER } rel_reset_class;
static const char *const REL_RESET_CLASS_NAMES[3] = { "power_on", "abnormal", "other" };

typedef struct { uint32_t magic, consecutive_abnormal, total_abnormal, boots, check; } rel_reset_record;
#define REL_RESET_MAGIC 0x41524C31u   /* "ARL1" */

static inline uint32_t rel__reset_check(const rel_reset_record *r) {
    return ~(r->magic ^ (r->consecutive_abnormal * 2654435761u) ^ (r->total_abnormal * 40503u) ^ (r->boots << 7));
}
static inline int rel_reset_record_valid(const rel_reset_record *r) {
    return r->magic == REL_RESET_MAGIC && r->check == rel__reset_check(r);
}
/* Update at boot. Returns the number of consecutive abnormal resets including this boot. */
static inline uint32_t rel_reset_record_update(rel_reset_record *r, rel_reset_class c) {
    if (!rel_reset_record_valid(r) || c == REL_RESET_POWER_ON) { memset(r, 0, sizeof *r); r->magic = REL_RESET_MAGIC; }
    r->boots++;
    if (c == REL_RESET_ABNORMAL) { r->consecutive_abnormal++; r->total_abnormal++; }
    r->check = rel__reset_check(r);
    return r->consecutive_abnormal;
}
static inline void rel_reset_record_clear_consecutive(rel_reset_record *r) {
    if (!rel_reset_record_valid(r)) return;
    r->consecutive_abnormal = 0; r->check = rel__reset_check(r);
}

/* ---- the manager ---- */
typedef struct {
    rel_state state;
    uint32_t state_since_ms, transitions, illegal_transitions, entries[REL_STATE_COUNT];
    /* inputs kept by the manager */
    uint8_t startup_complete, latched, first_settle, loss_now, imu_present;
    rel_window_class window_class;
    int64_t prev_window_end_us;         /* INT64_MIN until the first window                         */
    uint32_t windows_seen, windows_by_class[5];
    uint32_t progress_stall;            /* REL_F_PROGRESS_STALL mirror, set by the sketch           */
    uint8_t power_inhibit;              /* Rev C power interlock active (rel_set_power_inhibit)     */
    uint8_t excitation_fault;           /* Rev C excitation fault latched (rel_set_excitation_fault) */
    /* calibration lifecycle */
    auralis_cal_state seen_cal_state;
    unsigned long seen_rejections, seen_interruptions;
    rel_cal_outcome last_cal_outcome;
    uint32_t last_rejection_flags;
    rel_invalidation last_invalidation;
    uint32_t cal_accepted, cal_rejected, cal_interrupted, cal_invalidations, recal_requests;
    uint32_t eda_invalid_run;           /* consecutive invalid EDA samples                           */
    /* sensors */
    rel_sensor_health ppg, eda;
    uint32_t imu_read_errors;
    /* reset */
    rel_reset_class reset_class;
    uint32_t consecutive_abnormal_resets;
    uint8_t healthy_uptime_reached;
} reliability_manager;

static inline void rel_init(reliability_manager *rm, rel_reset_class rc, uint32_t consecutive_abnormal, int imu_present,
                            uint32_t now_ms) {
    memset(rm, 0, sizeof *rm);
    rm->state = REL_STARTUP; rm->state_since_ms = now_ms; rm->entries[REL_STARTUP] = 1;
    rm->prev_window_end_us = INT64_MIN;
    rm->seen_cal_state = AURALIS_CAL_NONE;
    rm->reset_class = rc; rm->consecutive_abnormal_resets = consecutive_abnormal;
    rm->latched = consecutive_abnormal >= REL_LATCH_ABNORMAL_RESETS;
    rm->imu_present = (uint8_t)(imu_present != 0);
    rsh_init(&rm->ppg); rsh_init(&rm->eda);
}

static inline uint32_t rel_faults(const reliability_manager *rm) {
    uint32_t f = 0;
    if (rm->ppg.fault) f |= REL_F_PPG_SENSOR;
    if (rm->eda.fault) f |= REL_F_EDA_SENSOR;
    if (rm->ppg.needs_attention) f |= REL_F_PPG_ATTENTION;
    if (rm->eda.needs_attention) f |= REL_F_EDA_ATTENTION;
    if (rm->latched) f |= REL_F_LATCHED;
    if (rm->loss_now) f |= REL_F_SIGNAL_LOSS;
    if (rm->progress_stall) f |= REL_F_PROGRESS_STALL;
    if (rm->power_inhibit) f |= REL_F_POWER_INTERLOCK;
    if (rm->excitation_fault) f |= REL_F_EXCITATION;
    return f;
}

static inline int rel_calibration_valid(const inference_pipeline *ip) {
    return ip->cal_state == AURALIS_CAL_VALID && ip->fe.calibrated && !ip->fe.calibrating;
}

/* Inference eligibility and actuator permission at the reliability level: MONITORING_READY only. */
static inline int rel_inference_eligible(const reliability_manager *rm) { return rm->state == REL_MONITORING_READY; }

/* Preconditions for MONITORING_READY beyond the transition table. */
static inline int rel__ready_ok(const reliability_manager *rm, const inference_pipeline *ip) {
    return rm->window_class == REL_WC_VALID && rel_calibration_valid(ip) && ip->phase == AURALIS_PHASE_RUNNING &&
           !rm->loss_now && !rm->ppg.fault && !rm->eda.fault && rm->startup_complete && !rm->latched &&
           !rm->power_inhibit && !rm->excitation_fault;
}

/* Guarded transition. Returns 1 if the manager is in state `to` afterwards. Illegal transitions are refused and
   counted (state unchanged). Entry actions are deterministic and non-blocking. */
static inline int rel_transition(reliability_manager *rm, const inference_pipeline *ip, rel_state to, uint32_t now_ms) {
    if (to == rm->state) return 1;
    if ((unsigned)to >= REL_STATE_COUNT || !(REL_ALLOWED[rm->state] & REL_B(to)) ||
        (to == REL_MONITORING_READY && !rel__ready_ok(rm, ip))) {
        rm->illegal_transitions++;
        return 0;
    }
    rm->state = to; rm->state_since_ms = now_ms; rm->transitions++; rm->entries[to]++;
    switch (to) {                                     /* entry actions */
    case REL_SENSOR_FAULT:     rm->window_class = REL_WC_NONE; rm->first_settle = 0; break;
    case REL_DEGRADED_SIGNAL:  rm->first_settle = 0; break;
    case REL_MONITORING_READY: rm->first_settle = 0; break;
    case REL_STARTUP: case REL_CALIBRATION_REQUIRED: case REL_CALIBRATING: case REL_CALIBRATION_REJECTED:
    case REL_LATCHED_FAULT:    rm->first_settle = 0; rm->window_class = REL_WC_NONE; break;
    default: break;
    }
    return 1;
}

/* Target state from the current inputs (pure). */
static inline rel_state rel_target(const reliability_manager *rm, const inference_pipeline *ip) {
    if (rm->latched) return REL_LATCHED_FAULT;
    if (rm->power_inhibit) return REL_STARTUP;          /* acquisition held; restarts from the zero step     */
    if (rm->ppg.fault || rm->eda.fault || rm->excitation_fault) return REL_SENSOR_FAULT;
    if (!rm->startup_complete) return REL_STARTUP;
    if (ip->phase == AURALIS_PHASE_CALIBRATING)
        return rm->last_cal_outcome == REL_CAL_OUTCOME_REJECTED ? REL_CALIBRATION_REJECTED : REL_CALIBRATING;
    if (ip->phase != AURALIS_PHASE_RUNNING)
        return ip->cal_state == AURALIS_CAL_REJECTED ? REL_CALIBRATION_REJECTED : REL_CALIBRATION_REQUIRED;
    if (rm->loss_now) return REL_DEGRADED_SIGNAL;
    switch (rm->window_class) {
    case REL_WC_VALID: return REL_MONITORING_READY;
    case REL_WC_NONE: case REL_WC_SETTLING: return rm->first_settle ? REL_WARMUP : REL_RECOVERY;
    default: return REL_DEGRADED_SIGNAL;
    }
}

/* Calibration lifecycle bookkeeping from the pipeline's counters and state (outcomes are detected by counter deltas
   because a rejected calibration is retried within the same EDA sample). */
static inline void rel__track_calibration(reliability_manager *rm, const inference_pipeline *ip) {
    if (ip->diag.cal_rejections != rm->seen_rejections) {
        rm->cal_rejected += (uint32_t)(ip->diag.cal_rejections - rm->seen_rejections);
        rm->seen_rejections = ip->diag.cal_rejections;
        rm->last_cal_outcome = REL_CAL_OUTCOME_REJECTED; rm->last_rejection_flags = ip->last_cal_result;
    }
    if (ip->diag.cal_interruptions != rm->seen_interruptions) {
        rm->cal_interrupted += (uint32_t)(ip->diag.cal_interruptions - rm->seen_interruptions);
        rm->seen_interruptions = ip->diag.cal_interruptions;
        rm->last_cal_outcome = REL_CAL_OUTCOME_INTERRUPTED;
    }
    if (ip->cal_state == AURALIS_CAL_VALID && rm->seen_cal_state != AURALIS_CAL_VALID) {
        rm->cal_accepted++; rm->last_cal_outcome = REL_CAL_OUTCOME_ACCEPTED; rm->first_settle = 1;
    }
    rm->seen_cal_state = ip->cal_state;
}

static inline int64_t rel__latest_event(const inference_pipeline *ip, const ip_ppg_status *ps) {
    int64_t e = ps->last_contact_loss_us;
    if (ps->last_saturation_us > e) e = ps->last_saturation_us;
    if (ps->last_discontinuity_us > e) e = ps->last_discontinuity_us;
    if (ip->last_eda_invalid_us > e) e = ip->last_eda_invalid_us;
    if (ip->pi.last_fail_us > e) e = ip->pi.last_fail_us;      /* no pulse evidence (ppg_integrity.h) */
    return e;
}

/* Re-derive the state (called after every input). */
static inline void rel__update(reliability_manager *rm, const inference_pipeline *ip, uint32_t now_ms) {
    rel__track_calibration(rm, ip);
    rel_state t = rel_target(rm, ip);
    if (!rel_transition(rm, ip, t, now_ms)) {
        /* defence in depth: an unreachable target never leaves the manager in READY */
        if (rm->state == REL_MONITORING_READY) rel_transition(rm, ip, REL_DEGRADED_SIGNAL, now_ms);
    }
}

/* Classify a completed window (call right after ip_push_eda() returned 1). */
static inline void rel_on_window(reliability_manager *rm, const inference_pipeline *ip, const ip_ppg_status *ps,
                                 const auralis_inference_status *st, uint32_t now_ms) {
    int64_t ev = rel__latest_event(ip, ps);
    int new_event = ev != INT64_MIN && (rm->prev_window_end_us == INT64_MIN || ev > rm->prev_window_end_us);
    rel_window_class wc;
    if (st->inference == AURALIS_INFERENCE_VALID) wc = REL_WC_VALID;
    else if (st->phase != AURALIS_PHASE_RUNNING) wc = REL_WC_NONE;
    else if (new_event || (st->reasons & AURALIS_R_PPG_STALE)) wc = REL_WC_DEGRADED_LOSS;
    else if ((st->reasons & ~(uint32_t)(REL_SETTLE_REASONS | REL_HORIZON_REASONS)) == 0) wc = REL_WC_SETTLING;
    else wc = REL_WC_DEGRADED_QUALITY;
    rm->window_class = wc; rm->windows_seen++; rm->windows_by_class[wc]++;
    rm->prev_window_end_us = st->window_end_us;
    rm->loss_now = (uint8_t)(rm->eda_invalid_run > 0 || ppgi_failing(&ip->pi));   /* past events are represented by
                                       wc; an ongoing EDA dropout or PPG without pulse evidence remains a current loss */
    rel__update(rm, ip, now_ms);
}

/* Per-loop service: immediate signal-loss detection between windows, then re-derivation. now_us is on the same
   host clock as the pipeline timestamps. Returns the faults mask. */
static inline uint32_t rel_service(reliability_manager *rm, const inference_pipeline *ip, const ip_ppg_status *ps,
                                   int64_t now_us, uint32_t uptime_ms) {
    int64_t ev = rel__latest_event(ip, ps);
    int event = ev != INT64_MIN && (rm->prev_window_end_us == INT64_MIN || ev > rm->prev_window_end_us);
    int stale = ip->phase == AURALIS_PHASE_RUNNING && (!ip->have_bvp || now_us - ip->last_bvp_t > IP_STALE_US);
    int ongoing = rm->eda_invalid_run > 0 || ppgi_failing(&ip->pi);   /* still invalid: no flicker per window */
    int loss = (event || stale || ongoing) && rm->prev_window_end_us != INT64_MIN;
    if (loss && !rm->loss_now) rm->window_class = REL_WC_DEGRADED_LOSS;   /* READY again only after a new VALID window */
    rm->loss_now = (uint8_t)loss;
    if (uptime_ms >= REL_HEALTHY_UPTIME_MS) rm->healthy_uptime_reached = 1;
    rel__update(rm, ip, uptime_ms);
    return rel_faults(rm);
}

/* One EDA sample was pushed (valid or not). Prolonged loss discards the calibration baseline (category 3). */
static inline void rel_note_eda_sample(reliability_manager *rm, inference_pipeline *ip, int valid, uint32_t now_ms) {
    if (valid) { rm->eda_invalid_run = 0; return; }
    if (rm->eda_invalid_run < 0xFFFFFFFFu) rm->eda_invalid_run++;
    if (rm->eda_invalid_run >= REL_CAL_INVALIDATE_EDA_SAMPLES && ip->cal_state == AURALIS_CAL_VALID) {
        ip_invalidate_calibration(ip);
        rm->cal_invalidations++; rm->last_invalidation = REL_INV_PROLONGED_EDA_LOSS;
        rm->last_cal_outcome = REL_CAL_OUTCOME_NONE;
        rel__update(rm, ip, now_ms);
    }
}

/* The sketch restarted the pipeline (EDA zero step repeated): startup again, calibration gone. */
static inline void rel_note_pipeline_restart(reliability_manager *rm, const inference_pipeline *ip, uint32_t now_ms) {
    if (rm->seen_cal_state == AURALIS_CAL_VALID) { rm->cal_invalidations++; rm->last_invalidation = REL_INV_PIPELINE_RESTART; }
    rm->startup_complete = 0; rm->prev_window_end_us = INT64_MIN; rm->window_class = REL_WC_NONE; rm->loss_now = 0;
    rm->seen_cal_state = ip->cal_state; rm->seen_rejections = ip->diag.cal_rejections;
    rm->seen_interruptions = ip->diag.cal_interruptions; rm->last_cal_outcome = REL_CAL_OUTCOME_NONE;
    rm->eda_invalid_run = 0;
    rel__update(rm, ip, now_ms);
}

/* Rev C power interlock (power_safety.h). While active the target is STARTUP (no inference, no alert); the sketch
   also restarts the pipeline (rel_note_pipeline_restart), so the calibration is discarded and a release resumes
   only through a new zero step, warm-up and calibration. */
static inline void rel_set_power_inhibit(reliability_manager *rm, const inference_pipeline *ip, int on, uint32_t now_ms) {
    rm->power_inhibit = (uint8_t)(on != 0);
    rel__update(rm, ip, now_ms);
}

/* Rev C excitation fault (latched by eda_excitation.h until reset): the EDA front end cannot acquire. */
static inline void rel_set_excitation_fault(reliability_manager *rm, const inference_pipeline *ip, int on, uint32_t now_ms) {
    rm->excitation_fault = (uint8_t)(on != 0);
    rel__update(rm, ip, now_ms);
}

static inline void rel_set_startup_complete(reliability_manager *rm, const inference_pipeline *ip, uint32_t now_ms) {
    rm->startup_complete = 1;
    rel__update(rm, ip, now_ms);
}

/* ---- internal command interface (serial now; BLE later, after authentication is designed) ---- */
typedef enum { REL_CMD_ACCEPTED = 0, REL_CMD_ALREADY_CALIBRATING, REL_CMD_AFTER_WARMUP, REL_CMD_REFUSED_STARTUP,
               REL_CMD_REFUSED_LATCHED, REL_CMD_NOT_LATCHED, REL_CMD_COUNT } rel_cmd_result;
static const char *const REL_CMD_NAMES[REL_CMD_COUNT] = { "accepted", "already_calibrating", "after_warmup",
                                                          "refused_startup", "refused_latched", "not_latched" };

static inline rel_cmd_result rel_cmd_request_recalibration(reliability_manager *rm, inference_pipeline *ip, uint32_t now_ms) {
    if (rm->latched) return REL_CMD_REFUSED_LATCHED;
    if (!rm->startup_complete) return REL_CMD_REFUSED_STARTUP;
    if (ip->phase == AURALIS_PHASE_CALIBRATING) return REL_CMD_ALREADY_CALIBRATING;
    if (ip->phase == AURALIS_PHASE_WAIT_SIGNAL) return REL_CMD_AFTER_WARMUP;   /* calibration follows the warm-up */
    if (ip->cal_state == AURALIS_CAL_VALID) { rm->cal_invalidations++; rm->last_invalidation = REL_INV_MANUAL_REQUEST; }
    ip_request_recalibration(ip);
    rm->recal_requests++; rm->last_cal_outcome = REL_CAL_OUTCOME_NONE;
    rel__update(rm, ip, now_ms);
    return REL_CMD_ACCEPTED;
}

/* Manual intervention after repeated abnormal resets: clears the latch and requires a fresh calibration. */
static inline rel_cmd_result rel_cmd_clear_latch(reliability_manager *rm, inference_pipeline *ip, uint32_t now_ms) {
    if (!rm->latched) return REL_CMD_NOT_LATCHED;
    rm->latched = 0; rm->consecutive_abnormal_resets = 0;
    if (ip->cal_state == AURALIS_CAL_VALID || ip->phase == AURALIS_PHASE_CALIBRATING) {
        ip_invalidate_calibration(ip);
        rm->cal_invalidations++;
    }
    rm->last_invalidation = REL_INV_LATCH_CLEARED; rm->last_cal_outcome = REL_CAL_OUTCOME_NONE;
    rel_transition(rm, ip, REL_CALIBRATION_REQUIRED, now_ms);
    rel__update(rm, ip, now_ms);
    return REL_CMD_ACCEPTED;
}

#endif /* AURALIS_RELIABILITY_MANAGER_H */
