/*
 * signal_quality_checks.h - constants and pure check functions for window gating and calibration validity.
 * Plain C99, no Arduino code. Every value below is either ported unchanged from the training / inference code
 * (tests/test_embedded_pipeline.py ContractConstants asserts equality with its source) or an engineering constant
 * derived from the filter design. Nothing here was tuned on WESAD or on prototype data.
 *
 * Classification (documentation/system-architecture/embedded-signal-quality-pipeline.md):
 *   TRAINING-PIPELINE RULES  the same quality flags that src/features.py and src/predict.py apply to WESAD windows
 *   VERIFIED (Step F, G1)    flat / railed / clipped PPG: caught 100 % of SYNTHETIC flat/railed/clipped windows and
 *                            flagged 0 of 17292 real WESAD windows. Its false-flag rate on quantised 16-bit MAX30100
 *                            data has NOT been measured (needs prototype recordings after IEC approval).
 *   EXPERIMENTAL             calibration fractions and the 10x sigma range: written for src/predict.py, never
 *                            validated on any device ("WESAD max" values are references, not validation)
 *   DESIGN-DERIVED           settle times: filter impulse-response / time-constant arithmetic, not physiology
 *
 * NOT included, deliberately: the Step F periodicity (autocorrelation) and HR-agreement checks. They failed to
 * reject band-limited noise with E4-derived thresholds and must be re-derived on prototype PPG against ECG.
 * Noise-only PPG is rejected instead by the separate acquisition-integrity rule (ppg_integrity.h), which compares
 * pulse-band power with the broadband noise floor and uses no E4-derived threshold.
 */
#ifndef AURALIS_SIGNAL_QUALITY_CHECKS_H
#define AURALIS_SIGNAL_QUALITY_CHECKS_H

/* Thresholds compared with features are DOUBLE literals: the Python rules compare in double precision, and a float
   literal (e.g. (double)0.02f < 0.02) would change the decision exactly at the boundary. */

/* ---- training-pipeline window quality flags (src/features.py quality_flags) ---- */
#define AURALIS_PPG_QUALITY_MIN       0.5     /* fraction of beat intervals passing the artefact rule */
#define AURALIS_MIN_BEATS_PER_WINDOW  15      /* MIN_BEATS_PER_10S (5) x 30 s / 10 s */
#define AURALIS_EDA_FLAT_RANGE_US     0.005   /* raw EDA max - min in the window below this: flat line */
#define AURALIS_EDA_MIN_US            0.05    /* raw EDA window mean below this: probably no skin contact */
#define AURALIS_MOTION_ENERGY_MAX_G   0.1     /* SD of |acc| over the window (diagnostic in windows, rule in calibration) */

/* ---- Step F gate G1 (src/predict.py PPG_RAIL_FRAC_WINDOW, src/ppg_gate.py RAIL_FRAC) ---- */
#define AURALIS_PPG_RAIL_FRAC         0.02    /* > 2 % of raw samples repeating the window max or min: railed */

/* ---- calibration validity (src/predict.py check_calibration; EXPERIMENTAL unless noted) ---- */
#define AURALIS_CAL_DURATION_S_CHECK  300     /* model contract (models/stress_lr_D_w30.json calibration.duration_s) */
#define AURALIS_WARMUP_S              60.0f   /* calibration_procedure.md: >= 60 s warm-up, UNVALIDATED design rule */
#define AURALIS_CAL_PPG_BAD_MAX_FRAC  0.5     /* > 50 % of calibration windows with unusable PPG: reject */
#define AURALIS_CAL_MOTION_MAX_FRAC   0.25    /* > 25 % of calibration windows with motion > 0.1 g: reject */
#define AURALIS_SIGMA_FAR             10.0    /* sigma outside [WESAD min / 10, WESAD max x 10]: reject */
#define AURALIS_EDA_US_MAX            100.0   /* src/predict.py EDA_US_MAX: above this is not skin conductance */
/* WESAD calibration statistics (uS), models/stress_lr_D_w30.json calibration.wesad_reference_values_uS */
#define AURALIS_WESAD_SIGMA_LP_CAL_MIN 0.00792669341223165
#define AURALIS_WESAD_SIGMA_LP_CAL_MAX 1.3998007323302315
#define AURALIS_WESAD_SIGMA_PH_CAL_MIN 0.0018397165173464232
#define AURALIS_WESAD_SIGMA_PH_CAL_MAX 0.12214848402171737

/* ---- recovery after a filter reset (DESIGN-DERIVED) ----
 * BVP: the causal 0.7-3.5 Hz band-pass impulse response falls below 1e-4 of its peak by 5.23 s (slowest pole
 *      tau 0.62 s); 6 s is used. EDA: 5 x the 8 s EMA tonic time constant, the frozen calibration procedure's own
 *      warm-up rationale. A window is eligible only when every sample in it was produced after the settle time,
 *      i.e. after settle + 30 s of uninterrupted valid samples. */
#define AURALIS_BVP_SETTLE_S          6.0f
#define AURALIS_EDA_SETTLE_S          40.0f

/* ---- acquisition integrity (DETERMINISTIC, from sampling periods) ---- */
#define AURALIS_PPG_STALE_S           0.25f   /* no new BVP sample within one EDA period (250 ms): stale */

/* Step F gate G1 on one window of RAW samples at the sensor's own rate (before resampling, which would smear a
   clipped plateau): flat (peak-to-peak 0, or no samples) or railed (more than AURALIS_PPG_RAIL_FRAC of the samples
   REPEAT the window's own max or min; the single extreme sample itself is not counted). Same rule as
   src/predict.py ppg_flat_railed. It does NOT detect noise: band-limited noise passes. */
static inline int auralis_flat_railed(const float *x, int n) {
    if (n <= 0) return 1;
    float mx = x[0], mn = x[0];
    for (int i = 1; i < n; i++) { if (x[i] > mx) mx = x[i]; if (x[i] < mn) mn = x[i]; }
    if (!(mx - mn > 0.0f)) return 1;
    int cmx = 0, cmn = 0;
    for (int i = 0; i < n; i++) { if (x[i] == mx) cmx++; if (x[i] == mn) cmn++; }
    int c = (cmx > cmn ? cmx : cmn) - 1;
    return (double)c / (double)n > AURALIS_PPG_RAIL_FRAC;     /* double, as the Python rule */
}

#endif /* AURALIS_SIGNAL_QUALITY_CHECKS_H */
