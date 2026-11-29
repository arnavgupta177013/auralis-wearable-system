# Supplementary experiments for the WESAD manuscript — reviewer runs

Run 2026-11-29 (local pre-registration commit `a2e7222`, on top of `baa4593`).
Design: `wesad_edge_model/NOTES.md`, "Reviewer runs — pre-registration" (written before any experiment ran).
Every number below was copied from a CSV in this folder, which keeps full precision. Numbers are rounded to 3 dp
only in the manuscript-ready tables. WESAD "stress" means a laboratory stressor (TSST). Nothing here supports panic,
anxiety or clinical claims.

## 1. Executive summary

- **Causal harness at the main grid (60 s window, 15 s stride).** Subsetting the 5 s causal cache to the 15 s grid
  gives exactly the same features as recomputing at 15 s (max |diff| 0.0; S2, S3, S17). Both pipelines contain the
  same 2061 windows with identical labels. The causal harness scores 1756 of them; the main pipeline scores 1806.
  The difference is the 50 main-pipeline windows that partly overlap the 5-min calibration period. RF universal
  reaches F1 0.869 ± 0.216 at p > 0.5 (main pipeline: 0.908 ± 0.114). No statistically significant difference between
  the personal and universal variants was demonstrated (all Holm p ≥ 0.736).
- **Seed robustness.** The published seed-42 results were reproduced exactly: identical predictions for all six
  detectors and per-subject F1/accuracy differences of 0. Over ten new seeds (0–9), RF universal gives F1
  0.886 ± 0.010 (mean ± SD across seeds), RF personal 0.824 ± 0.011, XGB universal 0.851 ± 0.003 and XGB personal
  0.822 ± 0.002. The published seed-42 values for RF universal (0.908), RF personal (0.846) and XGB universal (0.856)
  lie above the maximum of all ten seeds. Personal vs universal is not significant (Holm p = 1.0; no single seed
  reached p < 0.05).
- **Temporal shortcut.** Elapsed recording time alone gives F1 0.932 ± 0.001 (RF) and 0.935 ± 0.003 (XGB). That is a
  higher mean than every physiology-only model (0.822–0.886), although no time-only vs physiology difference is
  significant after Holm. Adding time to the 14 features raises F1 by +0.039 to +0.133. This increase is significant
  after Holm only for XGB universal (+0.117, p_Holm 0.012). WESAD's fixed protocol makes elapsed time a near-proxy for
  the label. This laboratory-protocol shortcut is unlikely to generalise to uncontrolled wearable monitoring.
- **New methodological finding (tested environment only).** With xgboost 3.2.0 (CPU `hist`), the configuration in
  Section 2 and the machine used here (Windows 11, 12 logical CPUs), XGBoost results changed with the thread setting.
  The published XGB numbers were reproduced with 12 threads and not under a one-thread cap. Mean F1 of the
  causal-harness XGB detectors differed between the two settings by up to 0.038 (Section 6.4). Other versions,
  environments and configurations were not tested.

## 2. Configurations and pre-registered seeds

| item | value |
|---|---|
| Seeds (ten-seed statistics) | 0, 1, 2, 3, 4, 5, 6, 7, 8, 9 |
| Reference seed | 42 (published); reproduced, never part of the ten-seed statistics |
| RF | 200 trees, max_depth 8, min_samples_leaf 3, class_weight balanced, max_features sqrt (asserted equal to `wesad_baseline.make_model`) |
| XGBoost | 200 trees, max_depth 4, learning_rate 0.1, subsample 0.9, colsample_bytree 0.9, eval_metric logloss, no class weighting, tree_method hist (default), **12 threads** |
| Rules | single HR threshold (raw bpm / personal z) |
| Evaluation | leave-one-subject-out (LOSO), 15 subjects (S2–S11, S13–S17); binary stress (label 2) vs non-stress (1, 3) |
| Window | 60 s, 15 s stride, purity ≥ 0.90 (both parts) |
| Execution | RF: one thread per model, four worker processes (see Section 16); XGBoost: 12 threads, one model at a time |

## 3. Causal harness, 60 s windows, 15 s stride (Part 1)

Protocol (the existing harness, unchanged): causal one-pass filters and EMA tonic; 14 causal equivalents of the 14
paper features (`scl_std` → `eda_std`, `scl_slope` → `eda_slope`). Feature definitions differ from the main pipeline:
causal SOS filters instead of `filtfilt`, causal EMA instead of a centred moving average, parabolic peak
interpolation, and TEMP at 1 Hz instead of 4 Hz. Training and scoring use only windows that do not overlap the
calibration period. The SD floor uses training subjects only, and calibration windows provide only the personal
mean/SD. All `checks.py` leakage assertions ran on every outer and inner fold. Decision rules (`decision_rule`):

- **A_main_pipeline**: for the rules, `wesad_baseline.fit_threshold` (91-quantile grid, maximum F1) on the fold's
  training rows, with missing HR → no alert. For RF/XGB, probability > 0.5 (= `predict`).
- **B_harness_inner_f1**: the harness operating point OP1, i.e. the maximum-F1 threshold on pooled inner
  GroupKFold(7) out-of-fold scores.

For RF/XGB, A and B use the same fitted model; only the threshold differs.

**Table S1. Causal harness, 60 s / 15 s, mean ± sample SD across 15 subjects (1756 scored windows).**

| detector | F1 (A, main-pipeline rule) | accuracy (A) | F1 (B, inner-fold threshold) | accuracy (B) |
|---|---|---|---|---|
| rule_universal | 0.655 ± 0.229 | 0.720 ± 0.201 | 0.664 ± 0.229 | 0.734 ± 0.191 |
| rule_personal | 0.756 ± 0.156 | 0.826 ± 0.111 | 0.757 ± 0.157 | 0.818 ± 0.131 |
| rf_universal | 0.869 ± 0.216 | 0.921 ± 0.097 | 0.868 ± 0.217 | 0.920 ± 0.102 |
| rf_personal | 0.808 ± 0.321 | 0.912 ± 0.119 | 0.785 ± 0.289 | 0.881 ± 0.117 |
| xgb_universal | 0.813 ± 0.240 | 0.883 ± 0.107 | 0.836 ± 0.241 | 0.909 ± 0.086 |
| xgb_personal | 0.758 ± 0.373 | 0.888 ± 0.135 | 0.835 ± 0.196 | 0.889 ± 0.099 |

Subjects with F1 0 at a fixed threshold: S2 (rf_personal A, xgb_personal A) and S14 (xgb_universal A and B). The
causal pipeline yields mean ROC-AUC 0.93 (rules), 0.99 (RF) and 0.98–0.99 (XGB). The large SDs therefore come mainly
from threshold placement for a few subjects, not from poor ranking. Cross-check: rules (B) and RF (A, B) equal the
existing `stepc_paper_ladder` N15 rung exactly (max |diff| 0).

## 4. Window accounting and feature equivalence

**Feature equivalence (pre-registered subjects S2, S3, S17).** The causal pipeline was recomputed in memory with
`make_windows(step_s=15)` and compared with `features_w60.csv` restricted to `t_start_s % 15 == 0`:

| subject | windows (cache / recomputed / matched) | max abs feature diff | NaN-pattern / flag mismatches |
|---|---|---|---|
| S2 | 131 / 131 / 131 | 0.0 | 0 / 0 |
| S3 | 132 / 132 / 132 | 0.0 | 0 / 0 |
| S17 | 143 / 143 / 143 | 0.0 | 0 / 0 |

The values are bit-identical, because window features depend only on the one-pass causal streams, not on the stride.

**Window accounting (`harness15_window_accounting.csv`, aggregate counts only).**

| category | windows | per subject |
|---|---|---|
| eligible in both pipelines (same subject, start, end = start + 60 s) | 2061 | 131–143 |
| only main / only causal | 0 / 0 | |
| label disagreement on shared windows | 0 | |
| main-pipeline calibration windows (never scored by it) | 255 | 17 |
| causal calibration windows (fully inside first 5 min of baseline) | 240 | 16 |
| causal windows overlapping the calibration period (never trained/scored) | 305 | 20–21 |
| scored by the main pipeline | 1806 | 114–126 |
| scored by the causal harness | 1756 | 111–122 |
| scored by both | 1756 | |
| scored only by main pipeline, partly overlapping calibration | **50** (verified) | 3–4 |
| main calibration windows not fully inside the causal period | 15 | 1 |
| NaN hr_mean / any NaN feature among scored windows | 0 / 0 (both pipelines) | |
| training population | main: all windows of training subjects (incl. calibration); causal: scored windows only | |

The two experiments therefore match on window duration, start-time grid and eligible windows. They do **not** match
on scored windows (1806 vs 1756), on training rows, or on feature values (causal vs non-causal processing, TEMP rate,
peak interpolation). Matching the stride alone does not make the two experiments identical.

## 5. The original 5 s stride

Source: `wesad_edge_model/NOTES.md`. The Stage 2 plan lists "`STEP_S` (open question)". The Stage 2 section
"Decisions (user, 2026-11-10)" records: "Window step: fixed 5 s for all window lengths." No motivation is written
anywhere in NOTES.md, CLAUDE.md, README.md, DEMO.md or the `src/` docstrings. The decision is documented; the
reason for it is not.

**Publication-ready sentence:** "The causal harness used a fixed 5-s window step for all window lengths, a design
decision recorded without a stated rationale; with 20–60-s windows this gives 75–92 % overlap between consecutive
windows and a new prediction every 5 s, so consecutive windows share signal data and are non-independent
observations."

## 6. Ten-seed robustness of the main binary pipeline (Part 2)

### 6.1 Seed-42 reproducibility

The unmodified `wesad_baseline.loso` was run in-process. The new mirror loop (`seed_study.loso_predict`) was run
with seed 42 under the experiment's execution settings: RF with n_jobs 1 in 4 worker processes, XGB with 12 threads
run sequentially. Results:

- Predictions identical for all 6 detectors (0 mismatches).
- Per-subject F1 and accuracy vs `per_subject_binary.csv`: max |diff| 0.0 (90 rows).
- n_windows: 0 mismatches.
- `summary_binary.csv` (3 dp): 0.0.
- `wilcoxon_binary.csv`: 0.0.

The first checkpoint attempt **failed and stopped**: XGB max |ΔF1| was 0.118, while RF and the rules matched
exactly. The cause was traced and fixed before any seed 0–9 piece ran (Section 6.4).

### 6.2 Results (Table S2; ten-seed F1 = mean ± sample SD of the 10 seed-level means)

| detector | F1, ten seeds (across-seed SD) | accuracy, ten seeds | mean within-seed subject SD (F1 / acc.) | range of seed means (F1) | published seed 42 (F1 ± subject SD) |
|---|---|---|---|---|---|
| rf_universal | **0.886 ± 0.010** | 0.935 ± 0.004 | 0.213 / 0.097 | 0.877–0.907 | 0.908 ± 0.114 |
| rf_personal | **0.824 ± 0.011** | 0.910 ± 0.005 | 0.270 / 0.113 | 0.802–0.840 | 0.846 ± 0.236 |
| xgb_universal | **0.851 ± 0.003** | 0.909 ± 0.002 | 0.254 / 0.126 | 0.845–0.854 | 0.856 ± 0.251 |
| xgb_personal | **0.822 ± 0.002** | 0.901 ± 0.002 | 0.270 / 0.114 | 0.819–0.826 | 0.821 ± 0.272 |
| rule_universal | 0.674 (deterministic, evaluated once) | 0.767 | 0.221 / 0.191 (single run) | n/a | identical |
| rule_personal | 0.723 (deterministic, evaluated once) | 0.814 | 0.219 / 0.135 (single run) | n/a | identical |

LaTeX strings are in `seeds_summary_binary.csv` (`latex`), e.g. `$0.886 \pm 0.010$`.

### 6.3 Across-seed vs across-subject variability

- **Across-seed SD** (0.002–0.011 F1) measures model randomness: the SD of the ten seed-level means.
- **Across-subject SD** (about 0.21–0.27 F1 within a seed) measures differences between participants. It is about
  20–100 times larger.
- The published Table II SD is the across-subject SD of the single seed-42 run. The "mean within-seed subject SD" is
  a descriptive average over seeds; it is **not** the same quantity as the Table II SD. The 150 subject × seed values
  were never pooled into one SD.
- For RF, seed 42 happens to lie at the top of the seed distribution: RF universal 0.908 vs the ten-seed maximum
  0.907; RF personal 0.846 vs 0.840. A single-seed RF result can therefore overstate the expected F1 by about 0.02.
  For XGB the seed effect is small (SD ≤ 0.003).

### 6.4 Thread-count dependence of XGBoost in the tested environment (new limitation)

Tested environment: xgboost 3.2.0 (CPU, `hist`), Python 3.11.6, numpy 2.4.6, scikit-learn 1.9.1, Windows 11,
12 logical CPUs, with the XGBoost configuration in Section 2. The observations below apply to this version,
environment and configuration only; other versions, platforms, hyperparameters and devices were not tested.

- On one LOSO fold with fixed data and seed 42, probabilities differed between n_jobs 1, 2, 4 and 12 (largest |Δp|
  against n_jobs 1: 0.26). A repeated 12-thread (n_jobs −1) fit on that fold gave identical probabilities, and the
  12-thread pipeline reproduced the published seed-42 results exactly.
- With `OMP_NUM_THREADS=1` set, results changed even though `n_jobs=12` was requested, consistent with the variable
  capping the thread count. The first checkpoint failed for this reason: the new scripts had set that variable.
- The published XGB numbers correspond to n_jobs −1 on this machine, i.e. 12 threads.
- For comparison, RF seed-42 predictions, F1 and accuracy were identical between n_jobs 1 and the published
  n_jobs −1. (An earlier clean-state check found last-digit PR-AUC differences from multithreaded RF
  `predict_proba`.)
- In the causal harness, running XGB with 1 instead of 12 threads changed mean F1 by −0.038 (universal, B), −0.026
  (personal, B), −0.007 (universal, A) and −0.006 (personal, A). The superseded 1-thread outputs are local
  verification artifacts (`_partial/superseded_xgb_1thread/`) and are not published.
- **These shifts exceed the across-seed SD of the main-pipeline XGB detectors (≤ 0.003).** Recommended disclosure:
  report the XGBoost version, platform and thread count with XGBoost results.

## 7. Temporal confounding (Part 3) — shortcut diagnostics, NOT candidate deployment models

### 7.1 Variable

`time_s = t_start_s` from `wesad_baseline/out/features.csv`, i.e. seconds from the first sample of the recording to
the window start. This is the baseline's `extract_subject` loop, which starts at t0 = 0.0 at sample 0; all E4 streams
have the same duration as the label vector. It is not derived from labels, condition boundaries, stress onset,
window index, recording length or subject identity, and it has no subject-specific origin.

Using the window end instead would add a constant 60 s, which is immaterial to tree split ordering up to float
rounding. In the personal variants, time is appended **raw after** personalisation. A calibration z-score of time
would turn it into a subject-specific, calibration-relative variable.

The variable is **not** the harness's `time_since_baseline_start_min` (Section 7.5). These models ran outside the
causal harness. A new test confirms the harness rejects `time_s`; no harness assertion was changed.

### 7.2 Results (Table S3, ten seeds, same folds, windows, labels, hyperparameters, threshold p > 0.5 and seeds as Table S2)

| inputs | RF universal | RF personal | XGB universal | XGB personal |
|---|---|---|---|---|
| 14 physiological features | 0.886 ± 0.010 | 0.824 ± 0.011 | 0.851 ± 0.003 | 0.822 ± 0.002 |
| 14 features + elapsed time | 0.925 ± 0.006 | 0.924 ± 0.008 | 0.968 ± 0.008 | 0.955 ± 0.002 |
| elapsed time only | 0.932 ± 0.001 (RF) | (same model) | 0.935 ± 0.003 (XGB) | (same model) |

Values are F1, mean ± across-seed SD. Mean within-seed subject SD of F1: physiology 0.21–0.27; physiology + time
0.08–0.21; time only 0.07–0.09.

### 7.3 Matched differences (signed = A − B; mean over seeds of the seed-level difference [min, max over seeds])

| comparison | RF universal | RF personal | XGB universal | XGB personal |
|---|---|---|---|---|
| physiology − (physiology + time) | −0.039 [−0.051, −0.023] | −0.100 [−0.126, −0.082] | −0.117 [−0.130, −0.104] | −0.133 [−0.137, −0.128] |
| physiology − time only | −0.046 [−0.055, −0.025] | −0.108 [−0.132, −0.091] | −0.084 [−0.093, −0.074] | −0.112 [−0.121, −0.104] |
| (physiology + time) − time only | −0.007 [−0.019, −0.002] | −0.009 [−0.019, +0.007] | +0.034 [+0.024, +0.047] | +0.021 [+0.015, +0.028] |

The mean absolute per-subject F1 difference is 0.06–0.19 (`mean_subject_f1_delta_abs`). Subject-level paired
differences, signed and absolute, are in `temporal_confounding_deltas.csv`.

### 7.4 Protocol-order subgroups (descriptive; stress first n = 7, amusement first n = 8; seed-averaged per-subject F1)

| detector | stress first | amusement first |
|---|---|---|
| rf_universal | 0.830 (min 0.163) | 0.935 |
| rf_personal | 0.680 (min 0.199) | 0.950 |
| xgb_universal | 0.794 (min 0.000) | 0.901 |
| xgb_personal | 0.686 (min 0.000) | 0.942 |
| rf / xgb universal + time | 0.854 / 0.944 | 0.988 / 0.989 |
| rf / xgb personal + time | 0.856 / 0.923 | 0.983 / 0.983 |
| rf / xgb time only | 0.946 / 0.923 | 0.920 / 0.945 |
| rule universal / personal | 0.636 / 0.693 | 0.707 / 0.750 |

The physiology-only models are weaker in the stress-first group, which contains S2, S3 and S14, subjects with low
scores in earlier analyses. Time-only performs similarly in both groups. No significance tests were run within these
small groups.

### 7.5 Existing harness time-only reference (quoted, not rerun; `results/metrics/stepb_results.csv`, 60 s row)

F1 0.952 ± 0.074, accuracy 0.966 ± 0.054, PR-AUC 0.965 ± 0.075, ROC-AUC 0.984. Configuration:

- variable `time_since_baseline_start_min` (minutes from the first baseline sample);
- causal-harness windows: 60 s, **5 s** stride, scored windows only (calibration overlap excluded);
- a decision tree with depth tuned in {1, 2, 3, 4} by inner GroupKFold, inner-fold maximum-F1 threshold, seed 0.

It differs from Section 7.2 in time origin, stride, window population, model and threshold. The two results are
consistent in direction (time alone ≈ 0.93–0.95 F1) but are not interchangeable.

## 8. Statistics (paired two-sided Wilcoxon, subjects as units, n = 15; `seeds_wilcoxon_binary.csv`, `harness15_wilcoxon_binary.csv`)

The ten-seed tests use per-subject F1 averaged over seeds 0–9. Ties follow scipy `method="auto"`, the baseline
convention: the normal approximation is used when there are zero or tied |differences| (reported per row). A
comparison where every difference is zero would be reported as degenerate (p = 1); none occurred.

| family (Holm within family) | comparison | median Δ | W | p raw | p Holm | single-seed p range |
|---|---|---|---|---|---|---|
| main (2) | rf_personal vs rf_universal | −0.011 | 45 | 0.638 | 1.000 | 0.397–0.975 |
| main (2) | xgb_personal vs xgb_universal | −0.010 | 55 | 0.804 | 1.000 | 0.730–0.875 |
| time p-vs-u (2) | rf_personal_time vs rf_universal_time | 0.000 | 33 | 0.638 | 0.883 | 0.450–0.721 |
| time p-vs-u (2) | xgb_personal_time vs xgb_universal_time | 0.000 | 16 | 0.441 | 0.883 | 0.441–0.594 |
| time vs physiology (8) | rf_universal_time vs rf_universal | +0.024 | 11 | 0.028 | 0.140 | 0.012–0.239 |
| time vs physiology (8) | xgb_universal_time vs xgb_universal | +0.055 | 8 | 0.0015 | **0.012** | 0.0015–0.011 |
| time vs physiology (8) | rf_personal_time vs rf_personal | +0.009 | 4 | 0.017 | 0.100 | 0.005–0.051 |
| time vs physiology (8) | xgb_personal_time vs xgb_personal | +0.030 | 3 | 0.008 | 0.054 | 0.005–0.012 |
| time vs physiology (8) | rf_time_only vs rf_universal | +0.011 | 56 | 0.847 | 1.000 | 0.679–0.890 |
| time vs physiology (8) | xgb_time_only vs xgb_universal | +0.053 | 44 | 0.389 | 1.000 | 0.233–0.489 |
| time vs physiology (8) | rf_time_only vs rf_personal | 0.000 | 39 | 0.397 | 1.000 | 0.246–0.600 |
| time vs physiology (8) | xgb_time_only vs xgb_personal | 0.000 | 18 | 0.182 | 0.729 | 0.139–0.286 |
| causal 15 s, A (3) | rule / rf / xgb personal vs universal | +0.019 / 0.000 / +0.033 | 41 / 43 / 51 | 0.303 / 0.861 / 0.639 | 0.908 / 1.000 / 1.000 | n/a |
| causal 15 s, B (3) | rule / rf / xgb personal vs universal | +0.029 / −0.030 / +0.025 | 34 / 29 / 58 | 0.246 / 0.249 / 0.934 | 0.737 / 0.737 / 0.934 | n/a |

The seed-42 reference rows (`family = reference_seed42`) reproduce the published tests exactly: p 0.847 / 0.730 /
0.730, all with Holm p 1.0.

## 9. Methodological descriptions (publication-ready)

- *Seed robustness.* "To assess sensitivity to model randomness, the RF and XGBoost detectors were re-evaluated
  under the identical LOSO protocol with ten pre-registered random seeds (0–9), changing only the model seed; we
  report the mean and sample standard deviation of the ten seed-level mean F1 scores (across-seed variability),
  separately from the across-subject standard deviation."
- *Shortcut diagnostic.* "As a shortcut diagnostic, not a candidate model, we added the elapsed recording time
  (seconds from recording start to window start) as a raw, non-personalised input, and also trained models on
  elapsed time alone, with identical folds, windows, hyperparameters, thresholds and seeds."
- *Causal check.* "We also ran the causal, streaming-compatible feature pipeline on the same 60-s/15-s window grid;
  it scores 1756 of the 2061 windows because windows overlapping the calibration period are excluded from both
  training and scoring."

## 10. Suggested interpretation (grounded in the results above)

- **Model randomness is small relative to between-subject variability.** The single-seed RF universal F1 (0.908)
  sits at the top of its seed distribution; quote 0.886 ± 0.010 (ten seeds) as the seed-robust estimate.
- **No statistically significant improvement from personal baseline normalisation over universal features was
  demonstrated**, whether with ten seeds (Holm p = 1.0), in the causal pipeline (Holm p ≥ 0.736) or in the original
  single-seed analysis (Holm p = 1.0).
- **Elapsed time is a strong shortcut in WESAD.** Time alone reaches F1 ≈ 0.93, higher on average than every
  physiology-only model, though not significantly so. Adding time raises F1 for every model (significant after Holm
  only for XGB universal). Because WESAD uses a fixed protocol (baseline first, then one of two orders), elapsed time
  encodes condition membership. These diagnostics show that time is predictive; they do not establish that the
  physiological models exploit it.
- **What WESAD cannot disentangle.** Physiological change caused by the stressor; slow drift since sensor placement
  (EDA level, skin temperature); and protocol position. The stress-first subgroup is where the physiology-only models
  are weakest, but that group also contains subjects with low scores in earlier analyses, so order and subject effects
  are confounded (n = 7 vs 8).
- **Generalisation.** The time shortcut arises from WESAD's fixed laboratory protocol. It is unlikely to generalise
  to uncontrolled wearable monitoring, where stress is not expected to follow a fixed recording schedule; this was
  not tested here. WESAD performance should not be read as an estimate of real-world accuracy, and none of these
  results supports panic or anxiety detection or clinical use.
- Physiological features are **not** shown to be useless. The HR rule alone gives F1 0.67–0.76, and physiology-only
  models reach ROC-AUC ≈ 0.99 in the causal pipeline. High time-only performance only shows that the benchmark
  cannot separate the two sources of signal.

## 11. Limitations

Inherited from the main pipeline (verified in `wesad_baseline.py`; reproduced, **not fixed**):

- the personal-z SD floor uses 10 % of the subject's whole-session SD, including the held-out subject's own stress
  windows (transductive);
- 50 scored windows partly overlap the calibration period;
- the models train on calibration windows;
- the filtering is non-causal: `filtfilt` band-pass/low-pass and a centred `uniform_filter1d` EDA tonic.

Reproducing the published numbers does not make them leakage-free.

Causal harness: strict (training-only floor, calibration overlap excluded, causal filters).

Temporal diagnostics: intentionally include a shortcut variable; they are not models.

New:

- XGBoost thread-count dependence, observed for the tested version, environment and configuration (Section 6.4).
- Seed 42 is favourable for RF (Section 6.3).
- Consecutive windows overlap, so they are non-independent observations; per-window counts are not counts of
  independent samples.
- The order subgroups are small.
- Results come from 15 mostly male participants on wrist E4 signals and do not transfer to the Auralis prototype
  without validation.

Possible additional sensitivity analyses (not run; they need approval): ten seeds on the causal harness, and
time-only on the causal harness with `time_s` defined from recording start.

## 12. Validation outcomes

- All 24 pre-specified checks passed; the main items are below. The detailed check records
  (`_partial/seed_study_verification.json`, `_partial/seed42_check.json`) are local verification artifacts and are
  not published (Section 13).
- LOSO folds are disjoint (asserted in every fold, and tested).
- Fitted transformations use training rows only (median fill, threshold, model); the harness assertions ran
  unchanged.
- `time_s` never enters a harness model (test).
- Subject, label and order are never inputs (asserted and tested).
- No future-derived time variable is used.
- Matched comparisons use identical windows and labels (per-subject window hashes, asserted).
- Seed 42 was reproduced exactly; all 10 seeds, 15 subjects and 10 configurations are present.
- Hyperparameters were asserted equal to the baseline's; the subset-vs-recompute check gives a max diff of 0.
- Integrity checks: no duplicate keys, no missing or non-finite metrics, and all F1/accuracy values lie in [0, 1].
- Every standard deviation is a sample SD (ddof 1).
- Summaries were recomputed independently with Python `statistics`: max |diff| 3.3e-16. Wide vs long: 2.3e-16.
  Deltas: 0. Wilcoxon: 0.
- Tests: see NOTES.md, "Reviewer runs — results".

## 13. Output files (`wesad_edge_model/results/reviewer_runs/`)

| file | rows | content |
|---|---|---|
| `harness15_summary_binary.csv` | 12 | method, decision_rule, window_s, step_s, n_subjects, n_windows_scored, f1/accuracy mean+SD, latex, full harness metric set with bootstrap CIs |
| `harness15_per_subject_binary.csv` | 180 | per method × decision rule × subject: n_windows, f1, accuracy, confusion counts, AUCs, false alarms/h |
| `harness15_window_accounting.csv` | 22 | category, n_windows, per-subject min/max, note (aggregate only) |
| `harness15_wilcoxon_binary.csv` | 6 | decision_rule, comparison, W, p_raw, p_holm, method, ties/zeros |
| `seeds_summary_binary.csv` | 16 | 10 ten-seed + 2 deterministic + 4 seed-42 reference rows (`run_type`); schema as requested + `note` |
| `seeds_per_seed_binary.csv` | 100 | group, method, seed, n_subjects, f1_mean, f1_subject_sd, accuracy_mean, accuracy_subject_sd |
| `seeds_per_subject_binary.csv` | 1500 | group, method, seed, subject, order_group, n_windows, f1, accuracy |
| `seeds_per_subject_f1_wide.csv` | 150 | group, method, subject, order_group, seed_0…seed_9, mean, sd |
| `seeds_reference_per_subject_binary.csv` | 90 | rules (deterministic) + seed-42 RF/XGB per subject |
| `seeds_wilcoxon_binary.csv` | 15 | family, comparison, n_subjects, W, p_raw, p_holm, single-seed p min/max, ties |
| `temporal_confounding_deltas.csv` | 1920 | comparison, kind, variant, seed, level (subject / seed_mean), f1_a, f1_b, f1_delta_signed, f1_delta_abs, accuracy |
| `temporal_confounding_by_order.csv` | 24 | method × order group: n_subjects, mean/SD/min/max F1, accuracy |

`_partial/` contains **local verification artifacts** and is **intentionally excluded from publication**:
intermediate per-detector, per-seed pieces, run logs, check JSON files, window hashes, the superseded 1-thread XGBoost
outputs and `harness15_meta.json` (per-fold HR thresholds). References to `_partial/` in this document point to files
kept only in the local workspace.

## 14. Reproduction

Run from `software/ml-models/wesad_edge_model` with the project's Python environment activated. `<WESAD_DIR>` is the
folder that contains the subject folders S2 to S17. Do not set `OMP_NUM_THREADS` or other thread-capping variables.
The XGBoost runs use 12 threads and need at least 12 logical CPUs; the scripts check both conditions (Section 6.4).

```
python -m src.harness15 --data "<WESAD_DIR>"      # Part 1, ~2.5 min
python -m src.seed_study                          # Parts 2-3, ~4 min; resumable
python -m src.seed_study --verify-only            # independent recomputation
python -m unittest tests.test_reviewer_runs -v
```

`seed_study` skips pieces already in the local `_partial/` folder. Use `--recheck` to repeat the seed-42 checkpoint.

## 15. WESAD attribution and licensing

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

**Contents.** These files contain derived performance metrics, window counts, protocol-order groups and statistical
results under the dataset's pseudonymous subject IDs. They contain no recordings, window-level features or
timestamps.

**Attribution notice (to accompany these results):**

> Results here are derived from WESAD (Schmidt et al., 2018, https://doi.org/10.1145/3242969.3242985), whose owners
> permit use for scientific, non-commercial purposes with credit. The dataset is not included. No licence on this
> repository's code grants rights in WESAD.

## 16. Deviations from the pre-registration

1. **XGBoost threads.** The pre-registration, following the requested setting, said one thread per model (XGB n_jobs
   1, thread-capping environment variables). That made the seed-42 checkpoint fail: in the tested environment
   (Section 6.4) XGBoost results depended on the thread setting, and the published run used 12 threads. XGB is now
   pinned to 12 threads and run sequentially (no workers, no oversubscription). The thread variables are no longer
   set, and their absence is asserted. RF is unchanged (n_jobs 1).
   - The change was decided from the failed reproduction check, before any seed 0–9 result existed; it was not chosen
     for favourable results.
   - Part 1 XGB was rerun with 12 threads, for consistency with the baseline configuration. The 1-thread results are
     kept as the sensitivity record in Section 6.4.
2. Part 1 `harness15_window_accounting.csv` has 22 category rows (the number was not pre-specified).

There were no other deviations from the pre-registration.

**Worker count: four RF workers, not the initially requested limit of two.** The initial resource instruction was to
start with at most two parallel workers. An addendum to the same instruction, received before the pre-registration,
allowed up to four workers while free RAM stayed above 4 GB, with one thread per model, and the pre-registration
adopted that rule. Four RF workers were used for the seed-42 RF checkpoint, for all 50 seed 0–9 RF pieces (7 batches;
free RAM 4.95–5.66 GB when checked before each batch) and for the Part 1 rule and RF jobs (6.6 GB free). RAM was
checked before batches, not monitored continuously.
