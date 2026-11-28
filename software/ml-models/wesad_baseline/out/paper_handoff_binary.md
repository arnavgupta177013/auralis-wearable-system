# Auralis: binary WESAD baseline, paper handoff

Regenerated and verified on 2026-11-28. Every number below was read from the CSV/JSON files in this folder;
none was estimated from a figure. The paper (Overleaf) was not inspected or edited.

## A. Experiment identification

| item | value (verified in `wesad_baseline.py`) |
|---|---|
| Project | Auralis wrist wearable |
| Experiment | Original frozen WESAD baseline, `software/ml-models/wesad_baseline/wesad_baseline.py` |
| Task | Binary: stress (WESAD label 2) vs non-stress (labels 1 baseline + 3 amusement) |
| Dataset | WESAD, Empatica E4 **wrist** signals only (BVP 64 Hz, EDA 4 Hz, TEMP 4 Hz, ACC 32 Hz) |
| Subjects | 15 (S2-S11, S13-S17) |
| Windows | 60 s long, 15 s step, kept if >= 90 % of samples share one label (1, 2 or 3) |
| Window counts | 2061 total; 255 calibration windows (17 per subject) excluded from scoring; 1806 scored (869 baseline, 614 stress, 323 amusement) |
| Features | 14 per window (list in Section D) |
| Evaluation | Leave-one-subject-out (LOSO), 15 folds. F1 for the stress class computed per held-out subject on scored windows, then mean and SD across the 15 subjects |
| Personal baseline | Calibration = baseline-label windows that start no later than (first baseline window start + 5 min - 60 s), i.e. the windows inside the first 5 min of seated rest. Each feature is z-scored per subject: (x - calibration mean) / calibration SD, with SD floored at 0.1 x that subject's SD over all of their windows |
| Models | `rule_*`: one threshold on mean HR (raw bpm for universal, HR z-score for personal), chosen to maximise training-subject F1 over a 91-point quantile grid (5-95 %); missing HR = no alert. `rf_*`: Random Forest, 200 trees, max_depth 8, min_samples_leaf 3, class_weight balanced, random_state 42. `xgb_*`: XGBoost, 200 trees, max_depth 4, learning_rate 0.1, subsample 0.9, colsample_bytree 0.9, random_state 42. RF/XGB predict at the default 0.5 decision rule |
| Feature importance | scikit-learn impurity-based importance (`feature_importances_`, mean decrease in Gini impurity) of the RF trained in each LOSO fold, averaged arithmetically over the 15 folds, separately for universal and personal features. Each fold's importances sum to 1 |

**Scope.** This is the original WESAD baseline experiment. It is **not** the later ESP32 deployment model
(`software/ml-models/wesad_edge_model/`, logistic regression, 30 s windows, causal features), and none of its
figures or numbers are used here. WESAD stress is a laboratory stressor (Trier Social Stress Test: public speaking and
mental arithmetic). These results describe **laboratory-induced stress detection, not clinically confirmed panic or
anxiety attacks**.

Methodological details that the paper text should not contradict (recorded earlier in
`software/ml-models/wesad_edge_model/NOTES.md`, "Step 0 — Known differences between the paper draft and the code"):
- The SD floor uses the subject's whole-session SD, which for the held-out subject includes test-session windows.
- Only windows lying wholly inside the first 5 min are excluded as calibration. 50 of the 1806 scored windows
  partly overlap the first 5 min. Training subjects' calibration windows are used for training.
- BVP and EDA filtering is zero-phase (`filtfilt`) and the EDA tonic is a centred moving average, so the features are
  not causal/streaming as implemented.

## B. Section IV-B: F1 mean ± SD (from `summary_binary.csv`)

| Method | F1 mean | F1 SD | Accuracy mean | Accuracy SD |
|---|---:|---:|---:|---:|
| rule_universal (fixed universal rule) | 0.674 | 0.221 | 0.767 | 0.191 |
| rule_personal (personal baseline rule) | 0.723 | 0.219 | 0.814 | 0.135 |
| rf_universal | 0.908 | 0.114 | 0.937 | 0.083 |
| rf_personal | 0.846 | 0.236 | 0.918 | 0.107 |
| xgb_universal | 0.856 | 0.251 | 0.916 | 0.112 |
| xgb_personal | 0.821 | 0.272 | 0.899 | 0.116 |

All six values agree with the pre-run reference table.

**LaTeX replacement strings for the XGBoost placeholders:**
- XGBoost universal: `0.856 $\pm$ 0.251`
- XGBoost personal: `0.821 $\pm$ 0.272`

**The SD is a sample SD (`ddof=1`, pandas default) of the 15 per-subject F1 scores.** This was checked by
recomputing from `per_subject_binary.csv`: ddof=1 reproduces every stored value, ddof=0 does not. The script rounds
the summary to 3 decimals when it writes the CSV. The SD describes between-subject spread. It is not a standard
error or a confidence interval.

Unrounded means / SDs (from `per_subject_binary.csv`): rule_universal 0.673735 / 0.220580; rule_personal 0.723219 /
0.219231; rf_universal 0.907917 / 0.114011; rf_personal 0.846446 / 0.236394; xgb_universal 0.856268 / 0.251428;
xgb_personal 0.821229 / 0.271693.

Paired Wilcoxon signed-rank, two-sided, on per-subject F1, personal vs universal, n = 15, Holm across 3
(`wilcoxon_binary.csv`): rule median diff -0.0094, W = 56, p = 0.847 (exact), Holm p = 1.0; RF median diff 0.000,
W = 47, p = 0.730 (normal approximation, 1 zero difference), Holm p = 1.0; XGB median diff -0.0127, W = 47, p = 0.730
(normal approximation, 1 zero difference), Holm p = 1.0. No difference is significant.

Pooled F1 over all 1806 scored windows (`results_binary.json`; a different statistic from the per-subject mean):
rule_universal 0.679, rule_personal 0.738, rf_universal 0.906, rf_personal 0.878, xgb_universal 0.876,
xgb_personal 0.854.

## C. Section IV-C: subject-wise comparison (from `per_subject_binary.csv`)

Rule: difference = personal F1 - universal F1, compared at the stored full float precision. "Tie" means exactly
equal (tolerance 0). The smallest non-zero |difference| is 0.0094 (rule) and 0.0118 (RF), so no near-ties are hidden
by this rule. Values are shown rounded to 3 decimals.

### Rule (rule_personal vs rule_universal)

| Subject | Universal F1 | Personal F1 | Diff | Outcome |
|---|---:|---:|---:|---|
| S2 | 0.607 | 0.721 | +0.114 | improved |
| S3 | 0.678 | 0.632 | -0.046 | worse |
| S4 | 0.500 | 1.000 | +0.500 | improved |
| S5 | 1.000 | 0.919 | -0.081 | worse |
| S6 | 0.261 | 0.701 | +0.440 | improved |
| S7 | 0.947 | 0.867 | -0.081 | worse |
| S8 | 0.536 | 0.605 | +0.069 | improved |
| S9 | 0.448 | 0.510 | +0.062 | improved |
| S10 | 0.604 | 0.615 | +0.011 | improved |
| S11 | 0.880 | 0.871 | -0.009 | worse |
| S13 | 0.512 | 0.932 | +0.420 | improved |
| S14 | 0.750 | 0.737 | -0.013 | worse |
| S15 | 0.553 | 0.133 | -0.420 | worse |
| S16 | 0.830 | 0.678 | -0.152 | worse |
| S17 | 1.000 | 0.928 | -0.072 | worse |

- Improved (7): S2, S4, S6, S8, S9, S10, S13
- Worse (8): S3, S5, S7, S11, S14, S15, S16, S17
- Tied (0): none
- **Agrees with the expected list** (S3, S5, S7, S11, S14, S15, S16, S17). 15/15 subjects accounted for.

### Random Forest (rf_personal vs rf_universal)

| Subject | Universal F1 | Personal F1 | Diff | Outcome |
|---|---:|---:|---:|---|
| S2 | 0.896 | 0.311 | -0.584 | worse |
| S3 | 0.961 | 0.340 | -0.621 | worse |
| S4 | 1.000 | 0.987 | -0.013 | worse |
| S5 | 1.000 | 1.000 | 0.000 | tie |
| S6 | 0.865 | 1.000 | +0.135 | improved |
| S7 | 0.929 | 1.000 | +0.071 | improved |
| S8 | 0.921 | 1.000 | +0.079 | improved |
| S9 | 0.904 | 0.920 | +0.015 | improved |
| S10 | 0.703 | 1.000 | +0.297 | improved |
| S11 | 0.976 | 0.927 | -0.049 | worse |
| S13 | 0.911 | 1.000 | +0.089 | improved |
| S14 | 0.600 | 0.612 | +0.012 | improved |
| S15 | 0.966 | 0.857 | -0.108 | worse |
| S16 | 0.988 | 0.943 | -0.045 | worse |
| S17 | 1.000 | 0.800 | -0.200 | worse |

- Improved (7): S6, S7, S8, S9, S10, S13, S14
- Worse (7): S2, S3, S4, S11, S15, S16, S17
- Tied (1): S5 (both 1.000)
- **Agrees with the expected list** (S2, S3, S4, S11, S15, S16, S17). 15/15 subjects accounted for.

## D. Section IV-D: Random Forest feature importance (from `feature_importance_binary.csv`)

There are 14 features (`FEATURES` in the script; 14 rows in the CSV). The CSV rows are in the script's `FEATURES`
order. The two rankings below were sorted independently, and neither has ties. In the personal setting each feature
is the per-subject z-score of the same quantity.

### Ranking A: universal (raw) features

| Rank | Feature | Description | Importance |
|---:|---|---|---:|
| 1 | hr_mean | Mean heart rate (wrist PPG beat intervals) | 0.24619933748980424 |
| 2 | hr_std | SD of beat-to-beat heart rate within the window | 0.17287626666040223 |
| 3 | scr_count | Number of skin conductance responses (EDA phasic peaks) | 0.10603406637730563 |
| 4 | scl_mean | Mean skin conductance level (EDA tonic component) | 0.09172881243915364 |
| 5 | temp_mean | Mean wrist skin temperature | 0.08454058370255715 |
| 6 | scl_std | SD of low-pass-filtered EDA | 0.062291200644536374 |
| 7 | scr_amp_mean | Mean SCR amplitude (prominence) | 0.05163368949319002 |
| 8 | temp_slope | Linear slope of skin temperature | 0.04578118336524339 |
| 9 | sdnn | SD of beat intervals (HRV) | 0.028791037139321105 |
| 10 | scl_slope | Linear slope of EDA | 0.026674020533445083 |
| 11 | motion_energy | SD of acceleration magnitude | 0.025191311237183378 |
| 12 | acc_mag_mean | Mean acceleration magnitude | 0.022273533166556028 |
| 13 | pnn50 | Fraction of successive beat-interval differences > 50 ms (HRV) | 0.01993377897048481 |
| 14 | rmssd | RMS of successive beat-interval differences (HRV) | 0.016051178780817004 |

### Ranking B: personal (normalised) features

| Rank | Feature | Description | Importance |
|---:|---|---|---:|
| 1 | scl_mean | Mean skin conductance level | 0.21551987553852348 |
| 2 | hr_mean | Mean heart rate | 0.18410932226695972 |
| 3 | scr_count | Number of skin conductance responses | 0.11132917585952122 |
| 4 | temp_mean | Mean wrist skin temperature | 0.09862530374419437 |
| 5 | scl_std | SD of low-pass-filtered EDA | 0.09288792664007225 |
| 6 | hr_std | SD of beat-to-beat heart rate within the window | 0.08482631965073963 |
| 7 | scr_amp_mean | Mean SCR amplitude | 0.07639431803949925 |
| 8 | motion_energy | SD of acceleration magnitude | 0.037343997925557065 |
| 9 | scl_slope | Linear slope of EDA | 0.020972164683778157 |
| 10 | temp_slope | Linear slope of skin temperature | 0.019990958043886346 |
| 11 | acc_mag_mean | Mean acceleration magnitude | 0.01688019651429726 |
| 12 | sdnn | SD of beat intervals | 0.016378168300163684 |
| 13 | pnn50 | Fraction of successive differences > 50 ms | 0.013701443809114944 |
| 14 | rmssd | RMS of successive differences | 0.011040828983692645 |

### Top three, and what this means for the text

- **Universal:** 1 mean heart rate (`hr_mean`), 2 within-window heart-rate SD (`hr_std`), 3 SCR count (`scr_count`).
  Skin conductance level (`scl_mean`) is 4th and skin temperature (`temp_mean`) is 5th.
- **Personal:** 1 skin conductance level (`scl_mean`), 2 mean heart rate (`hr_mean`), 3 SCR count (`scr_count`).
  Skin temperature (`temp_mean`) is 4th.
- **"Heart rate, skin conductance level and skin temperature are the three most important features" is NOT true
  for the binary run in either setting.** Skin temperature is not in the top three of either setting, and SCL is not
  in the universal top three. Heart-rate and electrodermal features take the top three places in both settings.
  The conventional beat-interval HRV features (rmssd, sdnn, pnn50) are among the four least important in both
  settings.
- `hr_std` is the standard deviation of instantaneous heart rate (60 / beat interval, in bpm) within the 60 s window.
  It is a heart-rate dispersion feature, **not** one of the conventional HRV metrics (RMSSD, SDNN, pNN50), which the
  script computes separately and which rank low. Do not describe `hr_std` as "HRV" in the paper.
- Abstract: any statement naming HR, SCL and skin temperature as the most important features needs revising.
  Suggested wording that matches the data: "Random Forest feature importance ranked heart-rate and electrodermal
  features highest: mean heart rate, within-window heart-rate standard deviation and skin conductance response count
  for raw features, and skin conductance level, mean heart rate and skin conductance response count for
  personal-baseline features." Skin temperature should not be named among the most important features.
- Section IV-D, universal sentence: mean HR > within-window HR SD (`hr_std`) > SCR count (then SCL, skin temperature).
- Section IV-D, personal sentence: SCL > mean HR > SCR count (then skin temperature, SCL SD).
- The `feature_importance.png` previously in this folder was not produced by the binary run (it differs from a
  binary re-run of the unmodified script). Any earlier statement based on that image should be treated as unverified.

Interpretation limits: impurity-based RF importance measures how much the trees used a feature to split the training
data. It favours continuous features, and it splits credit between correlated features (e.g. hr_mean and hr_std).
It does not show that a feature causes or clinically indicates stress. It describes one model on 15 laboratory
participants.

## E. Publication figures

| File | Pixels | DPI | Physical size |
|---|---|---|---|
| `out/f1_per_subject.png` | 1650 x 675 | 150 | 11 x 4.5 in |
| `out/feature_importance.png` | 1500 x 675 | 150 | 10 x 4.5 in |

Both are RGBA PNGs written by Matplotlib 3.11.2 with `--no-titles`.

Checks performed (images opened and viewed, plus pixel-margin measurement):
- Both figures were produced by the binary run (axis label "F1 (stress)"; bar heights and importances match the CSVs).
- No figure titles. `feature_importance.png` panels are labelled on the x axis: "Importance (universal features)"
  and "Importance (personal features)".
- Axis labels, tick labels, legend (6 methods, below the axes), all 15 subject IDs (S2-S17, no S1/S12) and all 14
  feature names are present. Nothing is clipped: the content keeps at least 22 px of margin on every side. No tick
  labels overlap.
- Default output is unchanged: run without `--no-titles`, the modified script produces PNGs byte-identical to the
  original script's.

Things to state in the captions or check by eye:
1. **`f1_per_subject.png` shows six methods** (rule, RF and XGB, each universal and personal), not only the four
   detectors in Table II. The frozen plotting code draws every evaluated method. A four-method version would need
   another code change, which was not authorised.
2. **Bars with F1 = 0 are invisible**: S3 xgb_personal and S14 xgb_universal are both exactly 0.000 (accuracy 0.661
   and 0.656). The gaps in the figure are real values, not missing data.
3. **`feature_importance.png` shares the y axis between the panels**, so both panels list features in the
   *universal* ranking order. The personal panel's bars are correct per feature but are not sorted by personal
   importance (its longest bar, scl_mean, is 4th from the top). Suggested caption wording: "features ordered by
   universal importance in both panels". Use Ranking B above for the personal order.
4. At single-column width (~3.5 in) the 8 pt legend and the tick labels will be small. Check legibility in the
   compiled PDF and prefer a full-width (`figure*`) placement.

Other figures from the same run (not requested for the paper): `resting_hr_by_subject.png` (title removed by
`--no-titles`, not clipped) and `confusion_matrices.png`. In the regenerated `confusion_matrices.png` the method-name
titles and the "predicted" axis labels touch the top and bottom image edges and are partly cut off. This layout issue
already exists in the original code, so the figure is **not publication-ready**.

**These two regenerated figures are not part of this contribution.** Their updated versions remain only in the
original local workspace. This contribution keeps the repository's existing versions of
`out/resting_hr_by_subject.png` and `out/confusion_matrices.png`, unchanged:
- The existing `resting_hr_by_subject.png` still has its plot title. It is byte-identical to a default-mode binary
  re-run; this plot does not depend on the task.
- The existing `confusion_matrices.png` is **not** from the binary run (it differs from a binary re-run of the
  unmodified script). Do not read it as binary results.

## F. Reproducibility

- Code change: `wesad_baseline.py` got an optional `--no-titles` flag (default off) and writes
  `out/feature_importance_<task>.csv`, the same fold-averaged Series that is plotted. Nothing else changed:
  training, prediction, scoring, thresholds and seeds are untouched.
- Command (repository root; `<WESAD_DIR>` is a placeholder, see the Dataset bullet below):

  ```
  # Windows (PowerShell), example path
  python .\software\ml-models\wesad_baseline\wesad_baseline.py --data "<WESAD_DIR>" --out ".\software\ml-models\wesad_baseline\out" --task binary --reuse-features --no-titles

  # macOS / Linux, example path
  python software/ml-models/wesad_baseline/wesad_baseline.py --data "<WESAD_DIR>" --out software/ml-models/wesad_baseline/out --task binary --reuse-features --no-titles
  ```

  Use a Python environment with the packages in `software/ml-models/wesad_baseline/requirements.txt` (versions used
  are listed below). `--reuse-features` only takes effect when `out/features.csv` exists. That cache is not
  distributed, so on a fresh checkout the script first extracts features from `<WESAD_DIR>` and writes the cache.
  The original run reused a cache that matched a fresh extraction (see "Feature cache check" below).

  Original run: exit code 0; 35.5 s wall time (the script reports 31 s); 15 LOSO folds; `xgboost=yes`; no warnings.
- Environment: Python 3.11.6; numpy 2.4.6, pandas 3.1.1, scikit-learn 1.9.1, scipy 1.17.1, matplotlib 3.11.2,
  xgboost 3.2.0, joblib 1.6.0, Pillow 13.0.0. Windows 11.
- Dataset: **not included in this repository.** Each user must supply their own authorised copy of WESAD, obtained
  from the dataset providers under their terms (see Section H). `<WESAD_DIR>` is the folder that contains the
  subject folders `S2` ... `S17`, each holding `SX.pkl` (example: `D:\data\WESAD` on Windows, `/data/WESAD` on
  macOS/Linux). The original run used 15 subject `.pkl` files.
- Feature cache check (`out/features.csv`, reused, unchanged):
  - Feature extraction takes no task argument, so the cache is task-independent.
  - 2061 rows, 14 features, 15 subjects, labels {1, 2, 3} only, 17 calibration windows per subject, no NaNs, no
    duplicate windows.
  - S2 and S17 were re-extracted from the raw `.pkl` in memory and are identical to the cache (max |diff| 0.0).
  - The binary target is `label == 2`.
- Numerical equivalence against the pre-run backup:
  - `summary_binary.csv`, `per_subject_binary.csv`, `thresholds_binary.csv`, `wilcoxon_binary.csv`: same rows,
    columns, subject and method identities, every value equal (max |diff| 0.0).
  - `results_binary.json`: parsed objects equal.
  - SHA-256 is also identical for all five files.
- Default behaviour check: the original and modified scripts were both run without `--no-titles` into scratch
  folders. All 10 common outputs are byte-identical, and `feature_importance_binary.csv` from that run is
  byte-identical to the one here.
- Preserved files: SHA-256 of `features.csv`, `summary_three.csv`, `per_subject_three.csv`, `thresholds_three.csv`,
  `wilcoxon_three.csv` and `results_three.json` is unchanged. The three-class task was not run.
- Known nondeterminism (NOTES.md "Clean-state verification"): multithreaded RF `predict_proba` can change RF PR-AUC
  in the last digits. This baseline reports no PR-AUC, and all F1/accuracy values reproduced exactly.

## G. Files for the Overleaf update

All paths are relative to `software/ml-models/wesad_baseline/`:
- `out/summary_binary.csv`: Section IV-B table and XGBoost placeholders
- `out/per_subject_binary.csv`: Section IV-C subject-wise values
- `out/feature_importance_binary.csv`: Section IV-D rankings
- `out/f1_per_subject.png`: subject-wise F1 figure
- `out/feature_importance.png`: feature-importance figure
- `out/paper_handoff_binary.md`: this document

Read Section H before sharing any of these files outside the project.

Please cite WESAD as the dataset readme asks: Schmidt, Reiss, Duerichen, Marberger and Van Laerhoven, "Introducing
WESAD, a multimodal dataset for Wearable Stress and Affect Detection", ICMI 2018, https://doi.org/10.1145/3242969.3242985.

## H. Licensing and redistribution status

- **Primary source (verified 2026-11-28):** the original WESAD dataset page,
  https://ubi29.informatik.uni-siegen.de/usi/data_wesad.html, states: "You may use this data for scientific,
  non-commercial purposes, provided that you give credit to the owners when publishing any work based on this data."
  The local `wesad_readme.pdf` asks users to cite [Schmidt et al. 2018]. The UCI Machine Learning Repository entry
  defers to the original page ("See linked dataset for licensing information"). The older Siegen URL linked from UCI
  redirected to the university homepage when checked.
- **What this contribution contains:** source code (`wesad_baseline.py`); experimental evaluation results
  (`summary_binary.csv`, `per_subject_binary.csv`: per-subject F1, accuracy and window counts); fitted model
  thresholds (`thresholds_binary.csv`: one heart-rate threshold per LOSO fold, fitted on the training subjects);
  statistical results (`wilcoxon_binary.csv`); Random Forest feature importances (`feature_importance_binary.csv`);
  research figures (`f1_per_subject.png`, `feature_importance.png`); and this document. **It contains no raw
  recordings and no window-level physiological features.**
- **Publishing scientific findings vs redistributing the dataset.** The disclaimer permits scientific,
  non-commercial use of the data, provided the owners are credited in published work. Publishing the findings and
  research outputs above falls under that use, provided WESAD is credited as in Section G. The disclaimer does
  **not** explicitly address redistributing the dataset itself or its raw or window-level derivatives. This
  contribution therefore does not redistribute them: `out/features.csv` and the raw recordings stay excluded. No
  unrestricted-redistribution right is claimed.
- Approval to push or publish this contribution rests with the project owner and has not been given.
- The regenerated `out/resting_hr_by_subject.png` shows each participant's resting heart-rate distribution
  (pseudonymous subject IDs S2-S17), which is participant-level physiological information. It needs a separate review
  before any public redistribution, and it is **excluded from this contribution**: it remains only in the original
  local workspace. The repository's existing version, which shows the same kind of information, is unchanged here.
  `out/per_subject_binary.csv` contains per-subject model performance only (F1, accuracy, window count), not
  physiological values.
- The regenerated `out/confusion_matrices.png` is **not publication-ready** (some method titles and the "predicted"
  axis labels are clipped at the image edges; see Section E). It is **excluded from this contribution** and remains
  only in the original local workspace.
- Not included: `out/features.csv` (window-level physiological features), raw recordings, and private documents.
