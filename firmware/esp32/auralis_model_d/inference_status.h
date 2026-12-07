/*
 * inference_status.h - the record the inference pipeline publishes once per 5 s window, plus reason codes, states
 * and diagnostic counters. This is the stable interface for later BLE, backend and monitoring-UI work (none of which
 * is implemented here). Plain C99, no Arduino code.
 *
 * Stress detection only (WESAD laboratory stressor). Not panic or anxiety detection, not a medical device. The model
 * score (logit) is NOT a calibrated probability and must never be shown to a wearer as one.
 */
#ifndef AURALIS_INFERENCE_STATUS_H
#define AURALIS_INFERENCE_STATUS_H

#include <stdint.h>

/* ---- why a window is not eligible for inference (bit mask; 0 = eligible) ---- */
enum {
    AURALIS_R_NOT_CALIBRATED        = 1u << 0,   /* no valid calibration yet (or it was rejected)              */
    AURALIS_R_CALIBRATING           = 1u << 1,   /* calibration in progress                                    */
    AURALIS_R_PPG_INSUFFICIENT_DATA = 1u << 2,   /* fewer than settle + 30 s of uninterrupted valid PPG         */
    AURALIS_R_PPG_CONTACT           = 1u << 3,   /* PPG contact lost (raw IR below the contact level) recently  */
    AURALIS_R_PPG_SATURATED         = 1u << 4,   /* PPG ADC at full scale recently                              */
    AURALIS_R_PPG_DISCONTINUITY     = 1u << 5,   /* FIFO overflow, timing gap or sensor reconfiguration recently */
    AURALIS_R_PPG_STALE             = 1u << 6,   /* no PPG sample in the last EDA period                        */
    AURALIS_R_PPG_FLAT_RAILED       = 1u << 7,   /* Step F gate G1 on the raw window                            */
    AURALIS_R_PPG_LOW_QUALITY       = 1u << 8,   /* training rule: ppg_quality < 0.5 or fewer than 15 beats     */
    AURALIS_R_HR_MISSING            = 1u << 9,   /* hr_mean could not be computed (never replaced by a median)  */
    AURALIS_R_EDA_INSUFFICIENT_DATA = 1u << 10,  /* fewer than settle + 30 s of uninterrupted valid EDA         */
    AURALIS_R_EDA_INVALID_SAMPLE    = 1u << 11,  /* invalid EDA sample (contact, range, rail, supply) recently  */
    AURALIS_R_EDA_FLAT              = 1u << 12,  /* training rule: raw EDA range < 0.005 uS                     */
    AURALIS_R_EDA_LOW               = 1u << 13,  /* training rule: raw EDA mean < 0.05 uS                       */
    AURALIS_R_NONFINITE_FEATURE     = 1u << 14,  /* an EDA feature is not finite although its inputs were valid */
    AURALIS_R_PPG_RATE_IMPLAUSIBLE  = 1u << 15,  /* measured PPG sample rate outside the configured tolerance   */
    AURALIS_R_PPG_CLOCK_UNLOCKED    = 1u << 16,  /* PPG sample-rate estimate not yet established                */
    AURALIS_R_PPG_NO_PULSE_EVIDENCE = 1u << 17   /* a 2.5 s block without pulse power above the noise floor recently (ppg_integrity.h) */
};
#define AURALIS_R_COUNT 18

/* Short stable names for logs and later protocol mapping (index = bit number). */
static const char *const AURALIS_REASON_NAMES[AURALIS_R_COUNT] = {
    "not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated", "ppg_discontinuity",
    "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing", "eda_insufficient_data", "eda_invalid_sample",
    "eda_flat", "eda_low", "nonfinite_feature", "ppg_rate_implausible", "ppg_clock_unlocked",
    "ppg_no_pulse_evidence"
};

/* ---- calibration result (bit mask; rejection bits make the calibration invalid, warning bits do not) ---- */
enum {
    AURALIS_CAL_SIGMA_INVALID         = 1u << 0,  /* sigma 0 or not finite (saved validity rule, untested)   */
    AURALIS_CAL_EDA_FLAT              = 1u << 1,  /* raw EDA range over the calibration < 0.005 uS            */
    AURALIS_CAL_EDA_LOW               = 1u << 2,  /* raw EDA mean over the calibration < 0.05 uS              */
    AURALIS_CAL_PPG_POOR              = 1u << 3,  /* > 50 % of calibration windows with unusable PPG          */
    AURALIS_CAL_MOTION                = 1u << 4,  /* > 25 % of calibration windows with motion > 0.1 g        */
    AURALIS_CAL_SIGMA_OUT_OF_RANGE    = 1u << 5,  /* sigma more than 10x outside the WESAD range              */
    AURALIS_CAL_WARN_SIGMA_OUTSIDE_WESAD = 1u << 16, /* outside the WESAD range but within 10x: accepted       */
    AURALIS_CAL_WARN_MOTION_UNCHECKED = 1u << 17  /* no motion sensor: motion during calibration not checked */
};
#define AURALIS_CAL_REJECT_MASK 0x0000FFFFu

typedef enum {
    AURALIS_PHASE_WAIT_SIGNAL = 0,  /* no valid EDA yet                                                 */
    AURALIS_PHASE_WARMUP,           /* filters running on valid EDA; calibration starts after 60 s      */
    AURALIS_PHASE_CALIBRATING,      /* 300 s seated rest                                                */
    AURALIS_PHASE_RUNNING           /* calibrated; windows gated individually                           */
} auralis_phase;

typedef enum { AURALIS_CAL_NONE = 0, AURALIS_CAL_IN_PROGRESS, AURALIS_CAL_VALID, AURALIS_CAL_REJECTED } auralis_cal_state;

typedef enum {
    AURALIS_INFERENCE_NOT_READY = 0, /* not calibrated / calibrating: no inference attempted            */
    AURALIS_INFERENCE_WITHHELD,      /* calibrated, but this window failed a check (see reasons)        */
    AURALIS_INFERENCE_VALID          /* every check passed: the window decision is the model's          */
} auralis_inference_state;

/* Alert policy (UNVALIDATED engineering design, see the pipeline documentation):
 *   NONE                    no smoothed alert on the latest valid evidence
 *   ACTIVE                  smoothed (4-of-5) alert on a valid window: actuator on
 *   SUSPENDED_SIGNAL_LOSS   an alert was active or the state cannot be confirmed because windows are withheld:
 *                           actuator off, status reported; it resolves only through a later VALID window. */
typedef enum { AURALIS_ALERT_NONE = 0, AURALIS_ALERT_ACTIVE, AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS } auralis_alert_state;

/* Cumulative counters since power-on (diagnostics only; they never change a decision). */
typedef struct {
    unsigned long windows_total, windows_valid, windows_withheld, windows_not_ready;
    unsigned long alerts_raised;                 /* transitions into ACTIVE from NONE */
    unsigned long ppg_samples, ppg_invalid_samples, bvp_filter_resets;
    unsigned long eda_samples, eda_invalid_samples, eda_filter_resets;
    unsigned long cal_attempts, cal_rejections, cal_interruptions;
} auralis_diagnostics;

/* Published once per window (every 5 s on the EDA clock). Feature values are NAN when not computed. */
typedef struct {
    uint32_t window_index;           /* 0, 1, 2, ... since power-on                                       */
    int64_t  window_end_us;          /* host monotonic time of the window end (EDA clock)                 */
    auralis_phase phase;
    auralis_cal_state cal_state;
    uint32_t cal_result;             /* AURALIS_CAL_* bits of the calibration in use (or the last attempt) */
    auralis_inference_state inference;
    uint32_t reasons;                /* AURALIS_R_* bits; 0 when inference == VALID                       */
    float hr_mean_bpm, eda_slope_rel, scr_count_rel;   /* model inputs, feature_spec.json units            */
    float logit;                     /* model score z (NOT a probability); NAN unless all three inputs exist */
    float logit_threshold;           /* OP1 threshold on z                                                 */
    float ppg_quality; int n_beats;  /* training PPG quality statistics                                    */
    float eda_range_us, eda_mean_us; /* raw EDA statistics of the window                                   */
    float motion_sd_g;               /* SD of |acc| over the window (NAN without IMU); diagnostic only     */
    float ppg_rate_hz;               /* measured PPG sample rate (0 if unknown)                            */
    uint8_t window_alert;            /* OP1 decision of this window (0 unless VALID)                       */
    uint8_t smoothed_alert;          /* 4-of-5 over consecutive windows; withheld windows count as 0       */
    auralis_alert_state alert_state;
    uint8_t actuator_on;             /* drive the LED / haptic only from this                              */
    auralis_diagnostics diag;
} auralis_inference_status;

#endif /* AURALIS_INFERENCE_STATUS_H */
