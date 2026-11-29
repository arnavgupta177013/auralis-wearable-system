# Auralis — Reviewer Round 2: paper handoff

WESAD wrist (Empatica E4) data, 15 subjects, leave-one-subject-out. Stress is the WESAD laboratory stressor (TSST).
**Nothing here is panic or anxiety-attack detection.** All numbers come from the CSVs in this folder; 3-dp rounding is
for presentation only. Pre-registration: `NOTES.md`, "Reviewer runs round 2 — pre-registration" (commit `679a570`,
written before any Round 2 model was fitted).

## 1. Executive summary

- **Reproduction.** The published seed-42 results (binary and three-class) are reproduced exactly: 0 prediction
  differences from the unmodified `wesad_baseline.loso`, and zero difference in per-subject F1 / accuracy / window
  counts and pooled confusion matrices; binary RF fold-mean importances match to ≤ 2.8e-17. Ten-seed V0 results equal
  Round 1 exactly (600 rows, max difference 0.0).
- **No personal-versus-universal difference is statistically significant** in any variant, detector family or basis
  (smallest Holm-adjusted p over all 87 registered and additional tests: 0.230). This is not evidence of equivalence:
  n = 15.
- **The corrected protocol (V3: training-only SD floor + calibration windows excluded from training)** keeps personal
  ML point estimates below universal: ten-seed F1 RF 0.803 vs 0.884, XGB 0.788 vs 0.846; the HR rule gives 0.714
  (personal) vs 0.703 (universal). Relative to V0, V3 changes ten-seed mean F1 by −0.022 (RF personal) and −0.034
  (XGB personal); neither change is significant.
- **Candidate subject-mean-centring control (V4a, common training-population scale)** is the only personalised variant
  with ML point estimates above universal (cal_in: RF only; cal_out: both, RF 0.931 vs 0.884, XGB 0.891 vs 0.846; Holm p 0.44 and 0.35).
  Against V0 personal RF the raw p is 0.033 but Holm-adjusted 0.230. Treat as exploratory.
- **Common-map controls (V4b, V5)** behave like the universal detectors, as expected for per-feature affine maps
  (rules identical; at most a few RF/XGB predictions differ).
- **Error structure.** Personal ML detectors produce few baseline false positives but many amusement false positives:
  in V0, 93 % of their false positives are amusement windows (universal: 15–18 %), although amusement is 17.9 % of
  scored windows.
- **Feature importance** rankings are stable across folds (mean pairwise Spearman 0.94–0.97). HR mean leads for
  universal RF; SCL mean leads for personal RF.

## 2. Variants and motivation

All variants run rule / RF / XGB × universal / personal. Universal detectors use raw features and depend only on the
training-row policy.

| variant | personal transform | training rows | motivation |
|---|---|---|---|
| V0 | published: calib mean/SD, floor 0.1 × subject whole-session SD | all windows of 14 subjects | published reference |
| V1 | calib mean/SD, training-only floor | as V0 | remove held-out whole-session statistics |
| V2 | published (keeps whole-session floor) | calib = False only | keep calibration windows out of training |
| V3 | V1 | V2 | combined correction (primary corrected protocol) |
| V4a_cal_in / _out | (x − own calib mean) / population scale | V0 / V2 | subject-wise centring, training-population scale (candidate interpretation) |
| V4b_cal_in / _out | (x − population mean) / population scale | V0 / V2 | training-population control, **not** personalisation (candidate interpretation) |
| V5_cal_in / _out | (x − pooled training mean) / pooled training SD | V0 / V2 | additional global-training-statistics control (Section 5) |
| V3_strict | V1 | V2 minus calibration-overlapping windows | sensitivity only (Section 15) |

"Training rows" also governs rule-threshold fitting and median imputation. Calibration windows remain available for
calibration statistics in every variant. Primary variants score the published 1806 windows, **including 50 that partly
overlap the calibration period** (inherited limitation). None of the variants is leakage-free or deployment-ready.

## 3. Training-only SD floor (V1, V3)

For fold k (held-out subject h, training subjects T) and feature f:

- floor(k,f) = 0.1 × median over s ∈ T of w(s,f), with w(s,f) = whole-session SD of subject s (ddof 1; 0 or NaN → 1.0)
- z(s,f) = (x − calib mean(s,f)) / max(calib SD(s,f), floor(k,f)), calib SD ddof 1 (0 or NaN → 1.0)

The same floor transforms all subjects in the fold; h contributes only its calibration mean and SD. The median is a
pre-registered robust choice, not a published requirement. Observed: the training floor is a median 1.05 × the
published floor (range of per-fold medians 0.74–1.41); it binds on 2.0 of 14 features per held-out subject on average
(published floor: 1.5).

## 4. Calibration exclusion versus calibration overlap

- **Calibration exclusion (V2, V3, *_cal_out):** the 255 windows flagged `calib=True` are removed from classifier
  training, rule fitting and imputation (training rows per fold: mean 1923.6 → 1685.6). Scoring is unchanged.
- **Overlap policy (V3_strict only):** additionally removes, from training and scoring, every window [t, t + 60 s)
  that overlaps the first 300 s after the first baseline sample (50 scored windows, 3–4 per subject).

## 5. Chai et al.: verification status

The paper draft and project notes contain no Chai et al. citation. A search found **H. Chai, X. Luo, Z. Liu,
F. Jiang, "Artifact Annotations Partially Substitute for Per-User Calibration: SAFE-EDA and a Normalization-Controlled
Evaluation of Wrist-EDA Affect Recognition", arXiv:2610.01692v1** (HTML read 2026-11-29). That this is the paper the
reviewer meant is **likely but unconfirmed** — please confirm with the reviewer comment.

Verified quotes: "Global-train fits the mean and standard deviation on the training subjects and applies them unchanged
to the held-out subject, which corresponds to inductive use." and "Per-subject-z estimates them from all unlabeled
samples of the held-out subject; it is transductive, and it is how we implement per-user calibration." Neither regime
uses calibration-window statistics.

**Not verified:** pooling method, variance convention, eligible fitting rows, and whether normalisation is applied to
signals or features. Therefore **V5 is a global-training-statistics control consistent with the paper's reported
methodology, not an exact reproduction**. (The CSV label `variant_group = additional_verified_source` and the
pre-registration phrase "verified-source control" refer only to the quoted description.) The paper's per-subject-z
regime was not run. **V4a and V4b are our candidate interpretations and must not be attributed to Chai et al.**

V5 as implemented here (our choices where the source is silent):

| aspect | implementation |
|---|---|
| level | the 14 window-level features (not raw signals) |
| pooling | all eligible training rows of the 14 training subjects pooled (window-weighted, not per-subject averages) |
| eligible rows | cal_in: all their windows incl. calibration; cal_out: `calib=False` only |
| centre / scale | mean and population SD (ddof 0), NaN skipped, fitted before median imputation |
| fallback | zero or non-finite SD → 1.0; non-finite mean → 0.0 (never triggered) |
| application | the same map to all 15 subjects of the fold; held-out subject contributes nothing |

For V4a/V4b: population scale = √(mean over training subjects of calibration variance, ddof 1); population mean = mean of
training subjects' calibration means; fallback 1.0 never triggered.

## 6. Manuscript tables (published Table II = V0, seed 42)

### 6.1 Seed 42 (rules deterministic): mean ± SD across 15 subjects

Cells: F1 (stress) / accuracy.

| variant | rule_universal | rule_personal | rf_universal | rf_personal | xgb_universal | xgb_personal |
|---|---|---|---|---|---|---|
| V0 | 0.674±0.221 / 0.767±0.191 | 0.723±0.219 / 0.814±0.135 | 0.908±0.114 / 0.937±0.083 | 0.846±0.236 / 0.918±0.107 | 0.856±0.251 / 0.916±0.112 | 0.821±0.272 / 0.899±0.116 |
| V1 | 0.674±0.221 / 0.767±0.191 | 0.719±0.219 / 0.808±0.140 | 0.908±0.114 / 0.937±0.083 | 0.797±0.320 / 0.904±0.122 | 0.856±0.251 / 0.916±0.112 | 0.781±0.345 / 0.901±0.125 |
| V2 | 0.703±0.199 / 0.761±0.197 | 0.730±0.216 / 0.811±0.140 | 0.885±0.219 / 0.933±0.101 | 0.811±0.285 / 0.906±0.123 | 0.844±0.253 / 0.902±0.126 | 0.810±0.287 / 0.897±0.118 |
| V3 | 0.703±0.199 / 0.761±0.197 | 0.714±0.214 / 0.792±0.150 | 0.885±0.219 / 0.933±0.101 | 0.811±0.295 / 0.909±0.116 | 0.844±0.253 / 0.902±0.126 | 0.782±0.341 / 0.899±0.128 |
| V4a_cal_in | 0.674±0.221 / 0.767±0.191 | 0.749±0.211 / 0.850±0.103 | 0.908±0.114 / 0.937±0.083 | 0.920±0.137 / 0.954±0.070 | 0.856±0.251 / 0.916±0.112 | 0.819±0.299 / 0.919±0.112 |
| V4a_cal_out | 0.703±0.199 / 0.761±0.197 | 0.759±0.209 / 0.857±0.101 | 0.885±0.219 / 0.933±0.101 | 0.932±0.119 / 0.959±0.065 | 0.844±0.253 / 0.902±0.126 | 0.895±0.235 / 0.951±0.097 |
| V4b_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.908±0.114 / 0.937±0.083 | 0.908±0.113 / 0.938±0.081 | 0.856±0.251 / 0.916±0.112 | 0.856±0.251 / 0.916±0.112 |
| V4b_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.885±0.219 / 0.933±0.101 | 0.884±0.220 / 0.932±0.102 | 0.844±0.253 / 0.902±0.126 | 0.844±0.253 / 0.902±0.126 |
| V5_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.908±0.114 / 0.937±0.083 | 0.908±0.113 / 0.938±0.081 | 0.856±0.251 / 0.916±0.112 | 0.856±0.251 / 0.916±0.112 |
| V5_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.885±0.219 / 0.933±0.101 | 0.885±0.219 / 0.933±0.101 | 0.844±0.253 / 0.902±0.126 | 0.844±0.253 / 0.902±0.126 |

### 6.2 Ten seeds 0–9: mean of seed-level means ± SD across seeds (rules deterministic: ± subject SD)

Cells: F1 (stress) / accuracy.

| variant | rule_universal | rule_personal | rf_universal | rf_personal | xgb_universal | xgb_personal |
|---|---|---|---|---|---|---|
| V0 | 0.674±0.221 / 0.767±0.191 | 0.723±0.219 / 0.814±0.135 | 0.886±0.010 / 0.935±0.004 | 0.824±0.011 / 0.910±0.005 | 0.851±0.003 / 0.909±0.002 | 0.822±0.002 / 0.901±0.001 |
| V1 | 0.674±0.221 / 0.767±0.191 | 0.719±0.219 / 0.808±0.140 | 0.886±0.010 / 0.935±0.004 | 0.795±0.008 / 0.904±0.003 | 0.851±0.003 / 0.909±0.002 | 0.805±0.016 / 0.908±0.005 |
| V2 | 0.703±0.199 / 0.761±0.197 | 0.730±0.216 / 0.811±0.140 | 0.884±0.011 / 0.931±0.003 | 0.830±0.008 / 0.914±0.004 | 0.846±0.005 / 0.904±0.005 | 0.812±0.004 / 0.900±0.002 |
| V3 | 0.703±0.199 / 0.761±0.197 | 0.714±0.214 / 0.792±0.150 | 0.884±0.011 / 0.931±0.003 | 0.803±0.008 / 0.907±0.003 | 0.846±0.005 / 0.904±0.005 | 0.788±0.005 / 0.902±0.002 |
| V4a_cal_in | 0.674±0.221 / 0.767±0.191 | 0.749±0.211 / 0.850±0.103 | 0.886±0.010 / 0.935±0.004 | 0.910±0.008 / 0.951±0.003 | 0.851±0.003 / 0.909±0.002 | 0.828±0.004 / 0.921±0.003 |
| V4a_cal_out | 0.703±0.199 / 0.761±0.197 | 0.759±0.209 / 0.857±0.101 | 0.884±0.011 / 0.931±0.003 | 0.931±0.004 / 0.959±0.002 | 0.846±0.005 / 0.904±0.005 | 0.891±0.004 / 0.949±0.001 |
| V4b_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.886±0.010 / 0.935±0.004 | 0.886±0.011 / 0.935±0.004 | 0.851±0.003 / 0.909±0.002 | 0.851±0.003 / 0.909±0.002 |
| V4b_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.884±0.011 / 0.931±0.003 | 0.884±0.011 / 0.931±0.003 | 0.846±0.005 / 0.904±0.005 | 0.847±0.005 / 0.905±0.005 |
| V5_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.886±0.010 / 0.935±0.004 | 0.886±0.011 / 0.935±0.004 | 0.851±0.003 / 0.909±0.002 | 0.851±0.003 / 0.909±0.002 |
| V5_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.884±0.011 / 0.931±0.003 | 0.884±0.010 / 0.931±0.003 | 0.846±0.005 / 0.904±0.005 | 0.846±0.005 / 0.904±0.005 |

### 6.3 Ten seeds: average within-seed SD across subjects (Table II-style spread)

Cells: F1 (stress) / accuracy.

| variant | rule_universal | rule_personal | rf_universal | rf_personal | xgb_universal | xgb_personal |
|---|---|---|---|---|---|---|
| V0 | 0.674±0.221 / 0.767±0.191 | 0.723±0.219 / 0.814±0.135 | 0.886±0.213 / 0.935±0.097 | 0.824±0.270 / 0.910±0.113 | 0.851±0.254 / 0.909±0.126 | 0.822±0.270 / 0.901±0.114 |
| V1 | 0.674±0.221 / 0.767±0.191 | 0.719±0.219 / 0.808±0.140 | 0.886±0.213 / 0.935±0.097 | 0.795±0.320 / 0.904±0.123 | 0.851±0.254 / 0.909±0.126 | 0.805±0.315 / 0.908±0.118 |
| V2 | 0.703±0.199 / 0.761±0.197 | 0.730±0.216 / 0.811±0.140 | 0.884±0.205 / 0.931±0.096 | 0.830±0.268 / 0.914±0.113 | 0.846±0.253 / 0.904±0.123 | 0.812±0.289 / 0.900±0.118 |
| V3 | 0.703±0.199 / 0.761±0.197 | 0.714±0.214 / 0.792±0.150 | 0.884±0.205 / 0.931±0.096 | 0.803±0.307 / 0.907±0.119 | 0.846±0.253 / 0.904±0.123 | 0.788±0.336 / 0.902±0.126 |
| V4a_cal_in | 0.674±0.221 / 0.767±0.191 | 0.749±0.211 / 0.850±0.103 | 0.886±0.213 / 0.935±0.097 | 0.910±0.157 / 0.951±0.076 | 0.851±0.254 / 0.909±0.126 | 0.828±0.294 / 0.921±0.114 |
| V4a_cal_out | 0.703±0.199 / 0.761±0.197 | 0.759±0.209 / 0.857±0.101 | 0.884±0.205 / 0.931±0.096 | 0.931±0.119 / 0.959±0.065 | 0.846±0.253 / 0.904±0.123 | 0.891±0.241 / 0.949±0.097 |
| V4b_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.886±0.213 / 0.935±0.097 | 0.886±0.213 / 0.935±0.097 | 0.851±0.254 / 0.909±0.126 | 0.851±0.254 / 0.909±0.126 |
| V4b_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.884±0.205 / 0.931±0.096 | 0.884±0.205 / 0.931±0.096 | 0.846±0.253 / 0.904±0.123 | 0.847±0.253 / 0.905±0.122 |
| V5_cal_in | 0.674±0.221 / 0.767±0.191 | 0.674±0.221 / 0.767±0.191 | 0.886±0.213 / 0.935±0.097 | 0.886±0.213 / 0.935±0.097 | 0.851±0.254 / 0.909±0.126 | 0.851±0.254 / 0.909±0.126 |
| V5_cal_out | 0.703±0.199 / 0.761±0.197 | 0.703±0.199 / 0.761±0.197 | 0.884±0.205 / 0.931±0.096 | 0.884±0.205 / 0.931±0.096 | 0.846±0.253 / 0.904±0.123 | 0.846±0.253 / 0.904±0.123 |

## 7. Seed 42 versus ten seeds

Seed 42 is the published reference and is excluded from ten-seed statistics. As found in Round 1, the published seed
sits high for several detectors (V0 RF universal 0.908 vs 0.886 ± 0.010; RF personal 0.846 vs 0.824 ± 0.011). Report
ten-seed values for RF/XGB, or state that Table II shows a single seed.

## 8. Statistical comparisons (paired Wilcoxon signed-rank, subjects as units, n = 15)

For RF/XGB each subject's F1 is averaged over seeds 0–9 first. "Δ" = first minus second. W/L/T = subjects favouring
the first / second / tied. "method": e = exact, n = normal approximation, d = degenerate (all differences zero).
W/L/T and per-seed ranges are descriptive.

### 8.1 Personal/control versus universal (Holm over 3 within each variant)

| variant | kind | mean Δ | median Δ | W/L/T | zeros/ties | W | p raw | p Holm | method | single-seed p range |
|---|---|---|---|---|---|---|---|---|---|---|
| V0 | rule | +0.0495 | -0.0094 | 7/8/0 | 0/0 | 56 | 0.8469 | 1.0000 | e | — |
| V0 | rf | -0.0620 | -0.0114 | 6/8/1 | 1/0 | 45 | 0.6378 | 1.0000 | n | 0.397–0.975 |
| V0 | xgb | -0.0288 | -0.0101 | 7/8/0 | 0/0 | 55 | 0.8040 | 1.0000 | e | 0.730–0.875 |
| V1 | rule | +0.0453 | -0.0094 | 7/8/0 | 0/0 | 57 | 0.8904 | 1.0000 | e | — |
| V1 | rf | -0.0909 | -0.0163 | 5/9/1 | 1/0 | 37 | 0.3305 | 0.9916 | n | 0.152–0.753 |
| V1 | xgb | -0.0465 | +0.0009 | 8/6/1 | 1/0 | 50 | 0.8753 | 1.0000 | n | 0.807–1.000 |
| V2 | rule | +0.0261 | +0.0000 | 6/7/2 | 2/0 | 45 | 0.9721 | 1.0000 | n | — |
| V2 | rf | -0.0544 | +0.0000 | 7/7/1 | 1/0 | 47 | 0.7299 | 1.0000 | n | 0.510–0.975 |
| V2 | xgb | -0.0346 | -0.0127 | 6/8/1 | 1/0 | 49 | 0.8261 | 1.0000 | n | 0.638–0.975 |
| V3 | rule | +0.0106 | +0.0000 | 6/7/2 | 2/0 | 44 | 0.9165 | 1.0000 | n | — |
| V3 | rf | -0.0817 | -0.0226 | 5/9/1 | 1/0 | 37 | 0.3305 | 0.9916 | n | 0.221–0.730 |
| V3 | xgb | -0.0582 | +0.0000 | 7/6/2 | 2/0 | 45 | 0.9721 | 1.0000 | n | 0.754–1.000 |
| V4a_cal_in | rule | +0.0756 | +0.0147 | 9/5/1 | 1/0 | 32 | 0.1981 | 0.5944 | n | — |
| V4a_cal_in | rf | +0.0245 | +0.0141 | 8/5/2 | 2/0 | 33 | 0.3824 | 0.7647 | n | 0.279–0.638 |
| V4a_cal_in | xgb | -0.0232 | +0.0138 | 9/5/1 | 1/0 | 48 | 0.7776 | 0.7776 | n | 0.730–1.000 |
| V4a_cal_out | rule | +0.0554 | +0.0352 | 9/4/2 | 2/0 | 30 | 0.2787 | 0.4427 | n | — |
| V4a_cal_out | rf | +0.0466 | +0.0195 | 9/4/2 | 2/0 | 28 | 0.2213 | 0.4427 | n | 0.152–0.311 |
| V4a_cal_out | xgb | +0.0446 | +0.0514 | 11/2/2 | 2/0 | 23 | 0.1159 | 0.3476 | n | 0.101–0.173 |
| V4b_cal_in | rule | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | — |
| V4b_cal_in | rf | -0.0002 | +0.0000 | 1/3/11 | 11/0 | 2 | 0.2733 | 0.8200 | n | 0.109–1.000 |
| V4b_cal_in | xgb | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | 1.000–1.000 |
| V4b_cal_out | rule | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | — |
| V4b_cal_out | rf | -0.0001 | +0.0000 | 1/2/12 | 12/0 | 1 | 0.2850 | 0.8551 | n | 0.317–1.000 |
| V4b_cal_out | xgb | +0.0002 | +0.0000 | 1/0/14 | 14/0 | 0 | 0.3173 | 0.8551 | n | 0.317–1.000 |
| V5_cal_in | rule | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | — |
| V5_cal_in | rf | -0.0001 | +0.0000 | 2/3/10 | 10/0 | 5 | 0.5002 | 1.0000 | n | 0.109–1.000 |
| V5_cal_in | xgb | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | 1.000–1.000 |
| V5_cal_out | rule | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | — |
| V5_cal_out | rf | -0.0000 | +0.0000 | 2/2/11 | 11/0 | 4 | 0.7150 | 1.0000 | n | 0.317–1.000 |
| V5_cal_out | xgb | +0.0000 | +0.0000 | 0/0/15 | 15/0 | — | 1.0000 | 1.0000 | d | 1.000–1.000 |

Seed-42 reference tests (family R): smallest Holm p = 0.302 (registered), 0.952 (V5); none significant.

### 8.2 Variant personal/control versus V0 personal (Holm over 7 per detector kind; V5: over 2)

| variant | kind | mean Δ | median Δ | W/L/T | zeros/ties | W | p raw | p Holm | method | single-seed p range |
|---|---|---|---|---|---|---|---|---|---|---|
| V1 | rule | -0.0042 | +0.0000 | 3/2/10 | 10/0 | 7 | 0.8927 | 1.0000 | n | — |
| V2 | rule | +0.0063 | +0.0000 | 4/6/5 | 5/0 | 22 | 0.5751 | 1.0000 | n | — |
| V3 | rule | -0.0092 | +0.0000 | 2/5/8 | 8/0 | 8 | 0.3105 | 1.0000 | n | — |
| V4a_cal_in | rule | +0.0261 | +0.0268 | 9/5/1 | 1/0 | 40 | 0.4326 | 1.0000 | n | — |
| V4a_cal_out | rule | +0.0356 | +0.0373 | 10/4/1 | 1/0 | 37 | 0.3305 | 1.0000 | n | — |
| V4b_cal_in | rule | -0.0495 | +0.0094 | 8/7/0 | 0/0 | 56 | 0.8469 | 1.0000 | e | — |
| V4b_cal_out | rule | -0.0198 | +0.0268 | 9/6/0 | 0/0 | 55 | 0.8040 | 1.0000 | e | — |
| V1 | rf | -0.0289 | +0.0000 | 5/5/5 | 5/0 | 24 | 0.7213 | 1.0000 | n | 0.139–0.859 |
| V2 | rf | +0.0058 | +0.0000 | 4/5/6 | 6/0 | 19 | 0.6784 | 1.0000 | n | 0.063–0.953 |
| V3 | rf | -0.0215 | +0.0000 | 6/5/4 | 4/0 | 32 | 0.9292 | 1.0000 | n | 0.327–1.000 |
| V4a_cal_in | rf | +0.0865 | +0.0114 | 8/5/2 | 2/0 | 20 | 0.0747 | 0.4484 | n | 0.026–0.272 |
| V4a_cal_out | rf | +0.1068 | +0.0676 | 9/2/4 | 4/0 | 9 | 0.0329 | 0.2300 | n | 0.021–0.047 |
| V4b_cal_in | rf | +0.0619 | +0.0114 | 8/6/1 | 1/0 | 45 | 0.6378 | 1.0000 | n | 0.397–0.975 |
| V4b_cal_out | rf | +0.0601 | +0.0078 | 8/6/1 | 1/0 | 45 | 0.6378 | 1.0000 | n | 0.363–0.925 |
| V1 | xgb | -0.0177 | +0.0000 | 4/4/7 | 7/0 | 16 | 0.7794 | 1.0000 | n | 0.499–1.000 |
| V2 | xgb | -0.0105 | +0.0000 | 3/4/8 | 8/0 | 13 | 0.8658 | 1.0000 | n | 0.273–0.917 |
| V3 | xgb | -0.0341 | +0.0000 | 5/3/7 | 7/0 | 16 | 0.7794 | 1.0000 | n | 0.600–0.866 |
| V4a_cal_in | xgb | +0.0056 | +0.0000 | 6/6/3 | 3/0 | 38 | 0.9375 | 1.0000 | n | 0.657–0.937 |
| V4a_cal_out | xgb | +0.0687 | +0.0025 | 8/3/4 | 4/0 | 17 | 0.1549 | 1.0000 | n | 0.131–0.386 |
| V4b_cal_in | xgb | +0.0288 | +0.0101 | 8/7/0 | 0/0 | 55 | 0.8040 | 1.0000 | e | 0.730–0.875 |
| V4b_cal_out | xgb | +0.0243 | +0.0101 | 8/6/1 | 1/0 | 47 | 0.7299 | 1.0000 | n | 0.638–0.875 |
| V5_cal_in | rule | -0.0495 | +0.0094 | 8/7/0 | 0/0 | 56 | 0.8469 | 1.0000 | e | — |
| V5_cal_out | rule | -0.0198 | +0.0268 | 9/6/0 | 0/0 | 55 | 0.8040 | 1.0000 | e | — |
| V5_cal_in | rf | +0.0619 | +0.0114 | 8/6/1 | 1/0 | 44 | 0.5936 | 1.0000 | n | 0.397–0.975 |
| V5_cal_out | rf | +0.0601 | +0.0078 | 8/6/1 | 1/0 | 45 | 0.6378 | 1.0000 | n | 0.363–0.925 |
| V5_cal_in | xgb | +0.0288 | +0.0101 | 8/7/0 | 0/0 | 55 | 0.8040 | 1.0000 | e | 0.730–0.875 |
| V5_cal_out | xgb | +0.0241 | +0.0101 | 8/6/1 | 1/0 | 47 | 0.7299 | 1.0000 | n | 0.638–0.875 |

Note: V4b/V5 "personal" detectors are effectively universal-type detectors, so their comparisons with V0 personal are
essentially universal-versus-V0-personal contrasts.

## 9. Stress versus amusement (three-class, V0 and V3)

Row-normalised % of true class, mean over seeds 0–9. Rows of 614 stress and 323 amusement windows per seed. These are
averages over seeds, not observed counts; integer counts per seed (pooled and per subject) are in the CSVs.

| variant | detector | true baseline → pred b / s / a | true stress → pred b / s / a | true amusement → pred b / s / a |
|---|---|---|---|---|
| V0 | rf_universal | 75.9 / 9.4 / 14.7 | 8.5 / 88.0 / 3.5 | 58.1 / 3.6 / 38.3 |
| V0 | rf_personal | 93.7 / 1.0 / 5.3 | 1.9 / 86.6 / 11.5 | 47.6 / 18.4 / 34.0 |
| V0 | xgb_universal | 81.4 / 8.7 / 9.9 | 8.4 / 89.0 / 2.6 | 59.5 / 8.5 / 32.0 |
| V0 | xgb_personal | 94.4 / 0.7 / 4.8 | 4.1 / 84.7 / 11.3 | 47.9 / 27.2 / 24.9 |
| V3 | rf_universal | 71.2 / 10.2 / 18.6 | 7.4 / 89.4 / 3.2 | 53.4 / 5.1 / 41.5 |
| V3 | rf_personal | 93.2 / 1.2 / 5.6 | 5.8 / 83.0 / 11.3 | 32.3 / 14.8 / 52.9 |
| V3 | xgb_universal | 77.8 / 9.9 / 12.3 | 7.4 / 89.5 / 3.0 | 58.8 / 9.8 / 31.4 |
| V3 | xgb_personal | 94.8 / 0.9 / 4.3 | 7.5 / 81.8 / 10.7 | 37.6 / 21.4 / 41.1 |

Seed-42 pooled integer counts:

| variant | detector | true baseline → pred b / s / a | true stress → pred b / s / a | true amusement → pred b / s / a |
|---|---|---|---|---|
| V0 | rf_universal | 647 / 87 / 135 | 53 / 544 / 17 | 196 / 11 / 116 |
| V0 | rf_personal | 818 / 7 / 44 | 10 / 533 / 71 | 153 / 61 / 109 |
| V0 | xgb_universal | 691 / 80 / 98 | 38 / 560 / 16 | 195 / 27 / 101 |
| V0 | xgb_personal | 821 / 7 / 41 | 27 / 518 / 69 | 156 / 88 / 79 |
| V3 | rf_universal | 621 / 87 / 161 | 41 / 555 / 18 | 180 / 19 / 124 |
| V3 | rf_personal | 811 / 10 / 48 | 39 / 510 / 65 | 104 / 39 / 180 |
| V3 | xgb_universal | 665 / 86 / 118 | 45 / 550 / 19 | 198 / 29 / 96 |
| V3 | xgb_personal | 825 / 7 / 37 | 46 / 503 / 65 | 123 / 67 / 133 |

- Universal detectors confuse stress and amusement rarely (stress→amusement 2.6–3.5 %, amusement→stress 3.6–9.9 %);
  their dominant amusement error is amusement→baseline.
- Personal detectors confuse them more in both directions (stress→amusement 10.7–11.5 %, amusement→stress
  14.8–27.2 %).
- V3 versus V0, personal RF: amusement recognised correctly rises from 34 % to 53 % and amusement→stress falls from
  18.4 % to 14.8 % (descriptive; no test pre-registered).

## 10. Binary false positives by true condition (V0 and V3)

Denominators: 869 baseline, 323 amusement, 614 stress scored windows (amusement = 17.9 % of scored, 27.1 % of
non-stress). Ten-seed rows are means (± SD across seeds) of per-seed pooled values. Per-subject rows are in the CSV;
the amusement share is NA where a subject has no false positive (699 of 1380 subject-level rows).

| variant | detector | basis | baseline→stress (n) | amusement→stress (n) | baseline FPR % | amusement FPR % | amusement share of FP % |
|---|---|---|---|---|---|---|---|
| V0 | rule_universal | deterministic | 182.0 | 74.0 | 20.9 | 22.9 | 28.9 |
| V0 | rule_personal | deterministic | 113.0 | 79.0 | 13.0 | 24.5 | 41.1 |
| V0 | rf_universal | ten seeds | 46.1±5.0 | 8.4±1.3 | 5.3±0.6 | 2.6±0.4 | 15.5±2.2 |
| V0 | rf_personal | ten seeds | 3.9±0.6 | 54.3±8.2 | 0.4±0.1 | 16.8±2.5 | 93.1±1.8 |
| V0 | xgb_universal | ten seeds | 78.2±3.2 | 16.6±1.3 | 9.0±0.4 | 5.1±0.4 | 17.5±1.3 |
| V0 | xgb_personal | ten seeds | 5.8±0.8 | 81.9±2.8 | 0.7±0.1 | 25.4±0.9 | 93.4±0.8 |
| V3 | rule_universal | deterministic | 215.0 | 94.0 | 24.7 | 29.1 | 30.4 |
| V3 | rule_personal | deterministic | 147.0 | 96.0 | 16.9 | 29.7 | 39.5 |
| V3 | rf_universal | ten seeds | 55.7±4.8 | 11.3±1.5 | 6.4±0.6 | 3.5±0.5 | 16.9±2.2 |
| V3 | rf_personal | ten seeds | 6.1±0.7 | 48.5±3.7 | 0.7±0.1 | 15.0±1.1 | 88.8±1.3 |
| V3 | xgb_universal | ten seeds | 85.8±7.6 | 22.6±3.3 | 9.9±0.9 | 7.0±1.0 | 20.8±1.9 |
| V3 | xgb_personal | ten seeds | 3.4±0.8 | 55.7±2.5 | 0.4±0.1 | 17.2±0.8 | 94.3±1.3 |

Seed-42 rows: `round2_fp_by_condition_binary_summary.csv`.

- Personal ML: baseline FPR 0.4–0.7 %, amusement FPR 15–25 %; about 89–94 % of false positives are amusement.
- Universal ML: baseline FPR 5–10 %, amusement FPR 3–7 %; 15–21 % of false positives are amusement.
- HR rules: 29–41 % of false positives are amusement.
- Interpretation caveat: calibration is seated rest from the same baseline segment that supplies the scored baseline
  windows (some overlapping), so the low personal baseline FPR is probably optimistic. A personal-rest reference may
  flag any departure from rest, including amusement; this is a hypothesis, not tested here.

## 11. Fig. 4: Random Forest impurity importance and its variability

Figures: `round2_fig4_v0_importance_variance.png` (published configuration, seed 42) and
`round2_fig4_v3_importance_variance.png` (corrected V3), 300 dpi, no title, shared x-axis, PDF copies. The published
Fig. 4 is not overwritten. Feature order in both figures follows V0 universal importance. Labels: SCL mean =
`scl_mean`, EDA SD = `scl_std`, EDA slope = `scl_slope`, ACC magnitude = `acc_mag_mean`.

Suggested caption: "Random Forest impurity-based feature importance in each of the 15 leave-one-subject-out folds
(points) and the fold mean (diamond), for universal and personal-baseline features (seed 42)."

Mean pairwise Spearman correlation between fold rankings (105 pairs, none undefined):

| variant | features | seed 42 | ten-seed averaged |
|---|---|---|---|
| V0 | universal | 0.958 | 0.973 |
| V0 | personal | 0.947 | 0.967 |
| V3 | universal | 0.965 | 0.965 |
| V3 | personal | 0.941 | 0.951 |

### V0, universal

| feature | seed 42 mean ± fold SD | fold range | median rank | ten-seed mean ± fold SD | across-seed SD | median rank (10) |
|---|---|---|---|---|---|---|
| hr_mean | 0.2462 ± 0.0208 | 0.1941–0.2886 | 1 | 0.2338 ± 0.0202 | 0.0117 | 1 |
| hr_std | 0.1729 ± 0.0152 | 0.1416–0.2007 | 2 | 0.1705 ± 0.0159 | 0.0084 | 2 |
| scr_count | 0.1060 ± 0.0145 | 0.0913–0.1405 | 3 | 0.1149 ± 0.0176 | 0.0080 | 3 |
| scl_mean | 0.0917 ± 0.0126 | 0.0677–0.1169 | 4 | 0.0880 ± 0.0122 | 0.0058 | 5 |
| temp_mean | 0.0845 ± 0.0116 | 0.0455–0.0952 | 5 | 0.0874 ± 0.0101 | 0.0029 | 4 |
| scl_std | 0.0623 ± 0.0077 | 0.0515–0.0775 | 6 | 0.0710 ± 0.0076 | 0.0077 | 6 |
| scr_amp_mean | 0.0516 ± 0.0055 | 0.0430–0.0595 | 7 | 0.0455 ± 0.0054 | 0.0066 | 8 |
| temp_slope | 0.0458 ± 0.0077 | 0.0345–0.0567 | 8 | 0.0474 ± 0.0071 | 0.0031 | 7 |
| sdnn | 0.0288 ± 0.0043 | 0.0193–0.0355 | 10 | 0.0289 ± 0.0034 | 0.0020 | 9 |
| scl_slope | 0.0267 ± 0.0038 | 0.0184–0.0324 | 10 | 0.0269 ± 0.0022 | 0.0025 | 11 |
| motion_energy | 0.0252 ± 0.0046 | 0.0153–0.0341 | 11 | 0.0281 ± 0.0042 | 0.0018 | 10 |
| acc_mag_mean | 0.0223 ± 0.0036 | 0.0132–0.0281 | 12 | 0.0224 ± 0.0034 | 0.0013 | 12 |
| pnn50 | 0.0199 ± 0.0039 | 0.0125–0.0301 | 13 | 0.0188 ± 0.0033 | 0.0010 | 13 |
| rmssd | 0.0161 ± 0.0018 | 0.0113–0.0190 | 14 | 0.0164 ± 0.0020 | 0.0005 | 14 |

### V0, personal

| feature | seed 42 mean ± fold SD | fold range | median rank | ten-seed mean ± fold SD | across-seed SD | median rank (10) |
|---|---|---|---|---|---|---|
| scl_mean | 0.2155 ± 0.0171 | 0.1958–0.2447 | 1 | 0.2105 ± 0.0153 | 0.0107 | 1 |
| hr_mean | 0.1841 ± 0.0161 | 0.1554–0.2118 | 2 | 0.1743 ± 0.0158 | 0.0122 | 2 |
| scr_count | 0.1113 ± 0.0080 | 0.0948–0.1266 | 3 | 0.1227 ± 0.0092 | 0.0076 | 3 |
| temp_mean | 0.0986 ± 0.0104 | 0.0719–0.1176 | 5 | 0.1013 ± 0.0100 | 0.0068 | 5 |
| scl_std | 0.0929 ± 0.0120 | 0.0754–0.1144 | 5 | 0.0960 ± 0.0106 | 0.0092 | 5 |
| hr_std | 0.0848 ± 0.0113 | 0.0659–0.1058 | 6 | 0.0879 ± 0.0087 | 0.0048 | 6 |
| scr_amp_mean | 0.0764 ± 0.0103 | 0.0623–0.0984 | 7 | 0.0730 ± 0.0078 | 0.0067 | 7 |
| motion_energy | 0.0373 ± 0.0057 | 0.0264–0.0470 | 8 | 0.0361 ± 0.0045 | 0.0026 | 8 |
| scl_slope | 0.0210 ± 0.0025 | 0.0176–0.0260 | 10 | 0.0197 ± 0.0015 | 0.0024 | 10 |
| temp_slope | 0.0200 ± 0.0045 | 0.0135–0.0279 | 10 | 0.0207 ± 0.0043 | 0.0013 | 10 |
| acc_mag_mean | 0.0169 ± 0.0027 | 0.0119–0.0237 | 11 | 0.0179 ± 0.0021 | 0.0008 | 11 |
| sdnn | 0.0164 ± 0.0028 | 0.0112–0.0205 | 12 | 0.0154 ± 0.0022 | 0.0009 | 12 |
| pnn50 | 0.0137 ± 0.0014 | 0.0104–0.0157 | 13 | 0.0132 ± 0.0010 | 0.0012 | 13 |
| rmssd | 0.0110 ± 0.0010 | 0.0094–0.0127 | 14 | 0.0113 ± 0.0012 | 0.0005 | 14 |

### V3, universal

| feature | seed 42 mean ± fold SD | fold range | median rank | ten-seed mean ± fold SD | across-seed SD | median rank (10) |
|---|---|---|---|---|---|---|
| hr_mean | 0.2268 ± 0.0227 | 0.1804–0.2683 | 1 | 0.2162 ± 0.0211 | 0.0117 | 1 |
| hr_std | 0.1760 ± 0.0177 | 0.1391–0.2126 | 2 | 0.1742 ± 0.0174 | 0.0077 | 2 |
| scr_count | 0.1156 ± 0.0171 | 0.0967–0.1569 | 3 | 0.1244 ± 0.0199 | 0.0094 | 3 |
| scl_mean | 0.0937 ± 0.0144 | 0.0721–0.1184 | 5 | 0.0877 ± 0.0115 | 0.0058 | 5 |
| temp_mean | 0.0839 ± 0.0100 | 0.0491–0.0902 | 4 | 0.0863 ± 0.0095 | 0.0028 | 5 |
| scl_std | 0.0749 ± 0.0072 | 0.0612–0.0871 | 6 | 0.0861 ± 0.0076 | 0.0090 | 5 |
| scr_amp_mean | 0.0564 ± 0.0052 | 0.0498–0.0687 | 7 | 0.0504 ± 0.0045 | 0.0072 | 7 |
| temp_slope | 0.0408 ± 0.0069 | 0.0282–0.0500 | 8 | 0.0391 ± 0.0066 | 0.0032 | 8 |
| motion_energy | 0.0278 ± 0.0054 | 0.0138–0.0346 | 9 | 0.0300 ± 0.0048 | 0.0019 | 9 |
| sdnn | 0.0268 ± 0.0039 | 0.0164–0.0329 | 10 | 0.0273 ± 0.0034 | 0.0022 | 10 |
| acc_mag_mean | 0.0224 ± 0.0033 | 0.0135–0.0264 | 11 | 0.0220 ± 0.0032 | 0.0009 | 11 |
| scl_slope | 0.0201 ± 0.0036 | 0.0125–0.0272 | 12 | 0.0214 ± 0.0018 | 0.0024 | 12 |
| pnn50 | 0.0184 ± 0.0033 | 0.0107–0.0242 | 13 | 0.0187 ± 0.0034 | 0.0008 | 13 |
| rmssd | 0.0164 ± 0.0023 | 0.0101–0.0202 | 14 | 0.0161 ± 0.0019 | 0.0005 | 14 |

### V3, personal

| feature | seed 42 mean ± fold SD | fold range | median rank | ten-seed mean ± fold SD | across-seed SD | median rank (10) |
|---|---|---|---|---|---|---|
| scl_mean | 0.2118 ± 0.0139 | 0.1974–0.2388 | 1 | 0.2015 ± 0.0139 | 0.0114 | 1 |
| hr_mean | 0.1558 ± 0.0180 | 0.1277–0.1907 | 2 | 0.1486 ± 0.0171 | 0.0107 | 2 |
| scr_count | 0.1199 ± 0.0101 | 0.0990–0.1397 | 3 | 0.1332 ± 0.0103 | 0.0085 | 3 |
| scl_std | 0.1087 ± 0.0169 | 0.0776–0.1356 | 4 | 0.1126 ± 0.0145 | 0.0104 | 4 |
| temp_mean | 0.0909 ± 0.0097 | 0.0706–0.1134 | 5 | 0.0953 ± 0.0089 | 0.0052 | 5 |
| scr_amp_mean | 0.0905 ± 0.0113 | 0.0708–0.1112 | 6 | 0.0827 ± 0.0087 | 0.0073 | 7 |
| hr_std | 0.0782 ± 0.0087 | 0.0686–0.0981 | 7 | 0.0854 ± 0.0073 | 0.0047 | 6 |
| motion_energy | 0.0440 ± 0.0067 | 0.0293–0.0541 | 8 | 0.0408 ± 0.0052 | 0.0026 | 8 |
| scl_slope | 0.0199 ± 0.0020 | 0.0172–0.0235 | 10 | 0.0180 ± 0.0014 | 0.0023 | 10 |
| sdnn | 0.0193 ± 0.0034 | 0.0112–0.0246 | 10 | 0.0193 ± 0.0030 | 0.0009 | 9 |
| pnn50 | 0.0168 ± 0.0020 | 0.0142–0.0215 | 11 | 0.0162 ± 0.0016 | 0.0012 | 12 |
| temp_slope | 0.0162 ± 0.0035 | 0.0110–0.0229 | 12 | 0.0171 ± 0.0034 | 0.0011 | 11 |
| acc_mag_mean | 0.0148 ± 0.0017 | 0.0127–0.0188 | 12 | 0.0156 ± 0.0018 | 0.0007 | 13 |
| rmssd | 0.0131 ± 0.0015 | 0.0093–0.0146 | 14 | 0.0136 ± 0.0013 | 0.0004 | 14 |

Seed-42 fold-level facts:

- V0 universal: HR mean ranks 1st and HR SD 2nd in 15/15 folds; SCR count is 3rd in 13/15 (SCL mean in 2).
- V0 personal: SCL mean ranks 1st in 12/15 folds, HR mean in 3/15; SCR count is in the top three in 12/15.
- V3 personal: SCL mean ranks 1st in 15/15; V3 universal: HR mean 1st and HR SD 2nd in 15/15.
- Skin temperature is never in a fold's top three (V0 and V3). RMSSD ranks 13th or 14th in every fold.

Limits: impurity importance favours features with many candidate split points, splits credit between correlated
features (e.g. HR mean / HR SD; the EDA features), is computed on training data, and is **not** evidence of causality or
physiological importance. Fold models share 13 of 14 training subjects, so fold-to-fold spread understates sampling
uncertainty. The 150 fold-seed fits are not independent samples.

## 12. Manuscript claims that need revision

Draft checked: `docs/Personal_Baseline_..._Study__1_.pdf` (Sections III-D, IV, V). Results sections contain
placeholders.

**Decision for the authors:** which protocol Table II reports. Recommendation: report V3 as the corrected result and
V0 beside it as the originally implemented protocol; do not choose among variants by their F1.

**III-D (Personal baseline).** The sentence "standard deviation floored at 10% of the subject's overall standard
deviation" describes V0 and uses held-out test-session data. If V3 is adopted: "floored at 10 % of the median
whole-session standard deviation of the training subjects; calibration windows were excluded from classifier training,
threshold fitting and scoring. Fifty scored windows partly overlap the calibration period, and feature filtering is not
causal."

**IV-B (Detector comparison)** — suggested text, V3, RF/XGB ten seeds:
"With the corrected protocol, the personal HR rule reached a mean F1 of 0.714 ± 0.214 against 0.703 ± 0.199 for the
fixed rule (SD across subjects; Wilcoxon p = 0.917, Holm p = 1.0, n = 15). Random Forest F1 was 0.803 with
personal-baseline features and 0.884 with raw features (SD across ten seeds 0.008 and 0.011; p = 0.33, Holm p = 0.99);
XGBoost gave 0.788 and 0.846 (SD 0.005 and 0.005; p = 0.97, Holm p = 1.0). None of the differences was statistically
significant."
If V0 is kept (seed 42, published): rule 0.723 vs 0.674; RF 0.846 vs 0.908; XGB 0.821 vs 0.856; no difference
significant. Table II should include XGBoost or state why not.

**IV-C (Per-subject behaviour)** — V3 (ten-seed per-subject means for ML): personal versus universal improved F1 for
6 subjects, reduced it for 7 (S5, S7, S8, S14, S15, S16, S17) and tied 2 for the rule; RF: improved 5, reduced 9
(S2, S3, S4, S9, S11, S14, S15, S16, S17), tied 1; XGB: improved 7, reduced 6 (S2, S3, S9, S11, S16, S17), tied 2. The
largest losses are S3 (XGB −0.894, RF −0.559) and S2 (RF −0.763, XGB −0.624).
V0: rule improved 7 / reduced 8; RF 6 / 8 / 1 tied; XGB 7 / 8.
No cause of the S2/S3 failures was investigated; do not offer one as established.

**IV-D (Feature importance)** — "For the universal Random Forest, mean heart rate ranked first and within-window heart
rate SD second in all 15 folds, followed in most folds by SCR count. With personal-baseline features, skin conductance
level ranked first in 12 of 15 folds (15 of 15 with the corrected protocol), and heart rate, SCL and SCR count formed the
top three in most folds. Skin temperature was not among the top three in any fold." The expectation "heart rate, SCL and
skin temperature are most important" is not supported.
Confusion sentence (V3, ten seeds, pooled): personal ML detectors made more misses than false alarms (RF 111 FN vs
55 FP; XGB 115 vs 59), universal RF was balanced (59 vs 67), universal XGB had more false alarms (108 vs 67), and
both rules had more false alarms than misses (universal 309 vs 125; personal 243 vs 133).

**V-A / V-D / Abstract.** Do not write that 5-minute calibration "improves" performance. Supported: "Personal-baseline
normalisation (published and corrected protocols) did not produce a statistically significant F1 change for any detector in this 15-subject evaluation; for
the tree ensembles it lowered the mean point estimate while shifting false alarms from baseline to amusement windows."
The draft explanation that z-scoring removes between-person offset (and therefore helps) is not demonstrated by these
results. If V4a is mentioned, call it an exploratory control with non-significant results.

## 13. Effect sizes and statistical limitations

- Effect sizes are the mean and median paired F1 differences (Section 8). They can disagree in sign (V0 rule: mean
  +0.050, median −0.009), which reflects a few subjects with large differences.
- n = 15: power is low, and a non-significant result is neither equivalence nor absence of an effect.
- Holm correction is within each pre-registered family, not across all families. Single-seed or raw p-values below
  0.05 (e.g. V4a_cal_out RF vs V0 personal: raw p < 0.05 in 10/10 seeds) must not be reported as significant.
- Zeros and ties force the normal approximation in many tests. A check with differences rounded to 12 decimals changed
  no zero/tie count.
- Across-seed SD measures model randomness only; subject SD measures between-person spread.
- No bootstrap confidence intervals, ROC-AUC or other extended metrics were computed (not part of the Round 2 scope).

## 14. Inherited limitations (not fixed)

Zero-phase `filtfilt` and a centred moving average make features **non-causal**; 50 primary-scored windows partly
overlap calibration; calibration is from the same session as testing; V0/V2 use the held-out subject's whole-session SD
in the floor; 15 young subjects, one laboratory stressor; wrist HRV is unreliable; Empatica E4 results do not transfer
to the prototype hardware without validation.

Normalisation diagnostics (held-out scored feature cells with |z| > 10): V0/V2 6.5 %, V1/V3 5.8 %, V4a 2.5 %,
V4b 3.8 %, V5 ≤ 0.03 %; maximum |z| 82 (V1/V3). Large z-values remain in calibration-based variants.

V4b/V5 equivalence (18,060 predictions per detector over seeds 0–9): rules identical to universal; RF differs in
10 / 4 / 11 / 5 predictions (V4b_in / V4b_out / V5_in / V5_out); XGB differs in 7 predictions in V4b_cal_out only. This
is consistent with finite-precision effects of the affine map on split thresholds; the cause was not isolated.

## 15. Calibration-overlap sensitivity (V3_strict, seed 42 / rules)

1806 → 1756 scored windows; mean training rows per fold 1685.6 → 1638.9.

| detector | V3 F1 ± subject SD | strict F1 ± subject SD | mean Δ | subjects changed | V3 acc | strict acc |
|---|---|---|---|---|---|---|
| rule_universal | 0.703 ± 0.199 | 0.709 ± 0.202 | +0.006 | 8 | 0.761 | 0.753 |
| rule_personal | 0.714 ± 0.214 | 0.704 ± 0.225 | -0.010 | 7 | 0.792 | 0.787 |
| rf_universal | 0.885 ± 0.219 | 0.878 ± 0.241 | -0.007 | 6 | 0.933 | 0.929 |
| rf_personal | 0.811 ± 0.295 | 0.807 ± 0.298 | -0.004 | 7 | 0.909 | 0.906 |
| xgb_universal | 0.844 ± 0.253 | 0.851 ± 0.251 | +0.007 | 8 | 0.902 | 0.906 |
| xgb_personal | 0.782 ± 0.341 | 0.785 ± 0.343 | +0.003 | 4 | 0.899 | 0.899 |

Mean changes are within ±0.011 and median changes are 0, but individual subjects move more (largest: rule personal S3
0.800 → 0.607; RF personal S9 0.800 → 0.889; RF universal S14 0.133 → 0.047). Ordering of universal versus personal ML
point estimates is unchanged; the rule pair changes order (0.709 universal vs 0.704 personal). Not tested
statistically. This does **not** remove non-causal filtering.

## 16. Reproducibility

From `software\ml-models\wesad_edge_model` (PowerShell):

```
..\..\..\.venv\Scripts\python -m src.round2_variants --check-seed42
..\..\..\.venv\Scripts\python -m src.round2_variants --run
..\..\..\.venv\Scripts\python -m src.round2_report
..\..\..\.venv\Scripts\python -m unittest discover -s tests -t .
..\..\..\.venv\Scripts\python -m src.round2_integrity --compare
```

`--run` resumes: only checkpoints with matching configuration, input (`9a7081eb20006348-6bbf6204d7a6825a`) and
implementation (`40de10ebe92288c5`) fingerprints are reused. To refit from scratch, move `round2/_partial/pieces`
elsewhere. `--snapshot` of the integrity tool is one-time and refuses to overwrite.

## 17. Expected versus actual output counts

| file | expected | actual |
|---|---|---|
| round2_per_subject_binary.csv | 6900 | 6900 |
| round2_per_seed_binary.csv | 460 | 460 |
| round2_summary_binary.csv | 100 | 100 |
| round2_per_subject_f1_wide.csv | 900 | 900 |
| round2_wilcoxon_binary.csv | 87 | 87 |
| round2_variant_diagnostics.csv | 165 | 165 |
| round2_confusion_three_pooled.csv | 792 | 792 |
| round2_confusion_three_per_subject.csv | 11880 | 11880 |
| round2_confusion_three_summary.csv | 144 | 144 |
| round2_fp_by_condition_binary.csv | 1472 | 1472 |
| round2_fp_by_condition_binary_summary.csv | 20 | 20 |
| round2_rf_importance_per_fold.csv | 9240 | 9240 |
| round2_rf_importance_summary.csv | 56 | 56 |
| round2_calibration_overlap_sensitivity_per_subject.csv | 90 | 90 |
| round2_calibration_overlap_sensitivity_summary.csv | 6 | 6 |
| round2_fig4_v0_importance_variance.png | file | present |
| round2_fig4_v3_importance_variance.png | file | present |

Primary binary rows: 6,900 = 5,520 registered (8 variants) + 1,380 additional V5. Sensitivity rows (90) are separate.
Compute checkpoints: 370 of 370.

## 18. Tests and deviations

Tests: full suite 141 run, OK, 0 skipped, 1 expected failure (the pre-existing documented PPG limitation, not a regression); 118 pre-existing + 23 Round 2 tests (tests/test_round2.py). The two tests skipped before the full run (Round 1 cross-check and output verification) now run and pass.

Independent verification (`round2/_partial/round2_verification.json`): all checks pass — row counts, keys, coverage,
metric ranges, summaries recomputed from detail files (max difference 1.4e-14), every binary row re-scored from stored
predictions (difference 0), every three-class cell recounted (0 mismatches), Wilcoxon and Holm recomputed, no infinite
values; every NA column corresponds to an inapplicable statistic (deterministic or single-run rows, transforms without
a floor/scale, degenerate tests, zero false positives, V3_strict seeds 0–9).

Deviations and post-pre-registration changes:

1. V5 is described as "consistent with the reported methodology", not as a verified-source reproduction (Section 5).
   No code or numerical change.
2. `round2_report.py` was edited after the model run: a column-access bug that stopped the first build before any file
   was written was fixed; the two figures were given a shared x-axis; a second verification layer was added. No model
   was refitted; checkpoint code is unchanged.
3. `round2_integrity.py` was corrected before the full run (JSON tuple/list comparison; separate listing of rebuilt
   build outputs).
4. The existing `test_stream_esp32` rebuilds four git-ignored files in `build/esp32_export/` (`h_double.obj`,
   `h_float.obj`, `model_harness_double.exe`, `model_harness_float.exe`). Their hashes differ from the initial snapshot.
   They are not models or firmware; the backup was not modified.

## 19. Runtime and resources

Seed-42 checkpoint 173 s; full run 1483 s (360 new pieces: RF/rules 914 s on 4 workers, free RAM 6.3–7.2 GB before
batches; 174 XGB pieces 564 s, sequential, 12 threads); report and verification take a few minutes at most; test suite
200–470 s. Python 3.11.6, numpy 2.4.6, pandas 3.1.1, scikit-learn 1.9.1, xgboost 3.2.0, scipy 1.17.1; 12 logical
CPUs, 15.4 GB RAM. XGBoost results in this environment depend on thread count (Round 1); 12 threads reproduces the
published run. No thread-cap variables were set.

## 20. WESAD attribution and publication restrictions

This work uses WESAD: P. Schmidt, A. Reiss, R. Duerichen, C. Marberger and K. Van Laerhoven, "Introducing WESAD, a
Multimodal Dataset for Wearable Stress and Affect Detection", ICMI 2018, https://doi.org/10.1145/3242969.3242985.

**Scientific publication.** The dataset page, https://ubi29.informatik.uni-siegen.de/usi/data_wesad.html (accessed
2026-11-29), states: "You may use this data for scientific, non-commercial purposes, provided that you give credit to
the owners when publishing any work based on this data." This permits scientific, non-commercial use and contemplates
published work based on the data, with credit to the owners.

**Redistribution (unresolved).** The terms do not explicitly address redistribution or derived material; no right to
redistribute WESAD is claimed or granted. In our reading, publishing per-subject results is reasonably supported as
publication of research findings, but it is not explicitly addressed. Commercial use is outside the quoted permission.
Obtain the data from its owners.

**Attribution notice (to accompany these results):**

> Results here are derived from WESAD (Schmidt et al., 2018, https://doi.org/10.1145/3242969.3242985), whose owners
> permit use for scientific, non-commercial purposes with credit. The dataset is not included. No licence on this
> repository's code grants rights in WESAD.

Round 2 files: derived performance metrics, window counts, confusion counts, aggregate diagnostics, model feature
importances and statistical results under pseudonymous subject IDs. No recordings, window-level features, timestamps,
demographics or per-participant normalisation parameters. Before publishing, consider: (a)
`round2_variant_diagnostics.csv` holds per-fold extreme-value and floor-ratio summaries that derive from single
held-out subjects — publish aggregated by variant if in doubt; (b) `compute_key` and `window_hash` in the per-subject
file are internal verification fields (a truncated hash) and can be dropped; (c) **never stage
`results/reviewer_runs/round2/_partial/`** — it holds window-level predictions and is not git-ignored.
## Publication packaging and diagnostic data minimisation

The original round2_variant_diagnostics.csv contains 165 fold-level
diagnostic records and is retained locally for reproducibility.

The public deliverables use round2_variant_diagnostics_aggregate.csv,
which contains 11 configuration-level records, each summarising 15 folds.
Participant identifiers, participant-linked normalisation statistics
and individual prediction differences are excluded from this export.

The aggregation is a publication-packaging safeguard only. It does not
change model training, predictions, evaluation metrics, statistical
tests or feature importance results.

The _partial/ directory and its window-level predictions are excluded
from publication.

This safeguard does not establish unrestricted redistribution rights
for WESAD or its derivatives. The existing attribution and scientific,
non-commercial use caveats remain applicable.

The exact identification of the reviewer-referenced Chai et al. paper
remains subject to co-author confirmation.

### Public release verification

This publication package contains 20 files: 15 CSVs,
four figures and this handoff document.

The original fold-level diagnostics are replaced by
the 11-row aggregated diagnostics export.

The internal compute_key and window_hash columns have
been removed from the public per-subject binary CSV.
All 6,900 records and all retained evaluation values
are unchanged.

Implementation code and rerun instructions described
in this document refer to the local research workspace.
This results-only release does not include the full
Round 2 implementation or internal checkpoints.
