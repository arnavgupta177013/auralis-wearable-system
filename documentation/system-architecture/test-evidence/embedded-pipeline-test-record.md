# Embedded pipeline: test record (2026-12-06)

Sanitised outputs of the verification runs described in `../embedded-signal-quality-pipeline.md`. Host PC only:
nothing here ran on an ESP32 or on the prototype hardware. Real-data results are pooled aggregates over the 15 WESAD
subjects; no raw or window-level data is included. Machine-specific paths are removed.

Environment: Windows 11, MSVC 2022 (`cl /O2 /fp:precise /W4 /WX`), Python 3.11.6, arduino-cli 1.6.0
with esp32:esp32 3.1.3. Branch `feature/embedded-signal-quality-pipeline` from `main` at 896b54b (uncommitted working tree).
Commands are run from `software/ml-models/wesad_edge_model/`.

Later results (ESP32 builds, device harness on the host, test tiers with 242 tests): `esp32-deployment-test-record.md`.

## 1. Synthetic unit checks: `pipeline_unit_tests all` (built by `tests/embedded_build.py`)
```
PASS max30100_fifo_empty
PASS max30100_fifo_partial
PASS max30100_fifo_pointer_wrap
PASS max30100_fifo_full_with_overflow
PASS max30100_overflow_counter_saturated
PASS max30100_mode_hr_only
PASS max30100_spo2_config_100sps_1600us_hires
PASS max30100_led_config_ir_27mA
PASS max30100_nominal_rate_table
PASS max30100_full_scale_16bit
PASS max30100_full_scale_13bit_left_justified
PASS max30100_ir_decode_msb_first
PASS clock_locks_and_outputs_64hz_grid
PASS clock_output_rate_64hz
PASS clock_single_reset_at_lock
PASS clock_absolute_time_within_one_sample_period
PASS clock_resampled_value_error_bounded
INFO clock_nominal_100Hz lag_us 4000 max_err_counts 1.39 rate_hz 100.0000 n_out 7357
PASS clock_measures_actual_rate_103Hz
PASS clock_no_spurious_resync_103Hz
PASS clock_output_stays_64hz_on_host_time_103Hz
PASS clock_waveform_preserved_103Hz
INFO clock_true_103Hz lag_us 0 max_err_counts 3.99 rate_hz 103.0057 n_out 7345
PASS clock_measures_actual_rate_96Hz
PASS clock_no_spurious_resync_96Hz
PASS clock_output_stays_64hz_on_host_time_96Hz
PASS clock_waveform_preserved_96Hz
INFO clock_true_96Hz lag_us 0 max_err_counts 4.24 rate_hz 95.9983 n_out 7360
PASS clock_irregular_reads_no_resync
PASS clock_output_per_burst_bounded
PASS overflow_burst_discarded
PASS overflow_records_discontinuity
PASS overflow_next_output_requests_filter_reset
PASS stall_detected_as_timing_discontinuity
PASS config_change_requests_filter_reset
PASS contact_loss_suppresses_output
PASS contact_recovery_requests_filter_reset
PASS saturation_suppresses_output
PASS implausible_rate_flagged
PASS no_output_before_clock_lock
PASS polarity_raw_gives_negative_upstroke_skew
PASS polarity_inverted_gives_positive_upstroke_skew
PASS g1_flat_flagged
PASS g1_clean_pulse_passes
PASS g1_clipped_flagged
PASS g1_empty_flagged
PASS g1_boundary_two_percent_not_flagged
PASS g1_above_two_percent_flagged
PASS g1_frontend_ring_matches_rule_variant0
PASS g1_frontend_ring_matches_rule_variant1
PASS g1_frontend_ring_matches_rule_variant2
PASS eda_frame_conductance_1MOhm
PASS eda_frame_zero_offset_subtracted
PASS eda_frame_without_supply_invalid
PASS eda_frame_too_few_conversions_invalid
PASS eda_frame_adc_rail_invalid
PASS eda_frame_open_circuit_invalid
PASS eda_frame_no_contact_invalid
PASS eda_frame_shorted_invalid
PASS eda_frame_counts_bus_errors_without_invalidating
PASS compat_split_api_bit_identical_to_fe_push_eda
PASS startup_first_window_at_30s
PASS startup_reasons_not_calibrated_and_insufficient_eda
PASS prediction_stride_5s
PASS calibrated_rest_window_eligible
PASS calibrated_rest_no_window_alert
PASS stress_window_alerts_when_valid
PASS missing_hr_legacy_imputation_would_alert
PASS missing_hr_window_withheld
PASS ppg_contact_loss_inside_window_withheld
PASS ppg_recovery_requires_36s_valid
PASS bvp_reset_without_event_requires_36s_valid
PASS eda_invalid_samples_withheld
PASS eda_recovery_requires_70s_valid
PASS calibration_kept_through_brief_contact_loss
PASS invalid_eda_never_enters_filters
PASS nonfinite_eda_treated_invalid
PASS nonfinite_bvp_treated_invalid
PASS stale_ppg_withheld
PASS flat_railed_ppg_withheld
PASS unlocked_ppg_clock_withheld
PASS implausible_ppg_rate_withheld
PASS phase_starts_waiting_for_signal
PASS phase_warmup_after_valid_eda
PASS warmup_lasts_60s
PASS calibration_starts_after_warmup
PASS calibration_start_on_window_grid
PASS eda_loss_during_calibration_returns_to_warmup
PASS calibration_completes_and_runs
PASS calibration_counts_55_windows
PASS calibration_sigmas_finite_positive
PASS calibration_rejects_flat_eda
PASS calibration_rejects_low_eda
PASS calibration_rejects_poor_ppg
PASS calibration_rejects_motion
PASS calibration_rejects_sigma_far_outside_training_range
PASS calibration_without_imu_warns_motion_unchecked
PASS recalibration_request_starts_calibration
PASS no_alert_while_recalibrating
PASS withheld_window_never_raises_smoothed_alert
PASS alert_active_before_signal_loss
PASS signal_loss_suspends_active_alert
PASS suspension_persists_while_signal_invalid
PASS suspension_resolves_only_on_valid_window
PASS new_alert_requires_four_valid_positive_windows
PASS alert_rising_edges_counted
PASS withheld_windows_never_actuate
PASS replay_12h_window_count_exact
PASS replay_12h_recovers_after_every_fault
PASS replay_12h_no_actuation_on_withheld_windows
PASS replay_12h_mostly_valid
PASS replay_12h_alerts_raised_during_stress
PASS replay_state_size_fixed
INFO inference_pipeline_bytes 9608 ppg_frontend_bytes 9944 fe_state_bytes 9280 windows 8635 valid 7909 withheld 726 alerts 42
SUMMARY group=all passed=110 failed=0
```

## 2. Mutation check: `python -m tests.embedded_mutation_check`
```
hr_missing_gate_removed: KILLED ['missing_hr_window_withheld']
alert_on_withheld_window: KILLED ['missing_hr_window_withheld', 'signal_loss_suspends_active_alert', 'new_alert_requires_four_valid_positive_windows', 'withheld_windows_never_actuate']
eda_settle_removed: KILLED ['startup_reasons_not_calibrated_and_insufficient_eda']
bvp_settle_removed: KILLED ['bvp_reset_without_event_requires_36s_valid']
stale_check_removed: KILLED ['stale_ppg_withheld']
alert_held_through_loss: KILLED ['signal_loss_suspends_active_alert', 'suspension_persists_while_signal_invalid', 'suspension_resolves_only_on_valid_window', 'withheld_windows_never_actuate']
cal_motion_rule_removed: KILLED ['calibration_rejects_motion']
cal_flat_rule_removed: KILLED ['calibration_rejects_flat_eda']
cal_interruption_ignored: KILLED ['eda_loss_during_calibration_returns_to_warmup', 'calibration_completes_and_runs', 'calibration_counts_55_windows', 'calibration_sigmas_finite_positive']
overflow_not_discarded: KILLED ['overflow_burst_discarded', 'overflow_next_output_requests_filter_reset']
contact_check_removed: KILLED ['contact_loss_suppresses_output', 'contact_recovery_requests_filter_reset']
polarity_ignored: KILLED ['clock_absolute_time_within_one_sample_period', 'clock_resampled_value_error_bounded', 'clock_waveform_preserved_103Hz', 'clock_waveform_preserved_96Hz']
timing_fault_not_detected: KILLED ['stall_detected_as_timing_discontinuity']
phase_off_by_one_period: KILLED ['clock_resampled_value_error_bounded', 'clock_waveform_preserved_103Hz', 'clock_waveform_preserved_96Hz']
rate_estimate_biased_0.2pct: KILLED ['clock_measures_actual_rate_103Hz', 'clock_measures_actual_rate_96Hz', 'g1_frontend_ring_matches_rule_variant0', 'g1_frontend_ring_matches_rule_variant1']
invalid_eda_no_filter_reset: KILLED ['invalid_eda_never_enters_filters', 'nonfinite_eda_treated_invalid']
adc_rail_check_removed: KILLED ['eda_frame_adc_rail_invalid']
g1_boundary_inclusive: KILLED ['g1_boundary_two_percent_not_flagged']
SURVIVED: []
```

## 3. Real WESAD replay: `python -m src.firmware_pipeline_parity` (pooled summary)
```json
{
 "n_subjects": 15,
 "tolerances_vs_float32": {
  "hr_mean": 0.001,
  "eda_slope_rel": 0.0001,
  "scr_count_rel": 0.0,
  "z": 0.0001
 },
 "emulation": {
  "true_rate_hz": 101.3,
  "configured_rate_hz": 100.0,
  "read_ms": 40.0,
  "jitter_ms": 10.0,
  "seed": 7
 },
 "n_windows_c": 17292,
 "n_windows_ref": 17292,
 "hr_mean_nan_mismatch_f32": 0,
 "hr_mean_max_abs_diff_f32": 4.999999987376214e-07,
 "hr_mean_n_both_finite_f32": 17291,
 "eda_slope_rel_nan_mismatch_f32": 0,
 "eda_slope_rel_max_abs_diff_f32": 2.0382175598188113e-05,
 "eda_slope_rel_n_both_finite_f32": 15914,
 "scr_count_rel_nan_mismatch_f32": 0,
 "scr_count_rel_max_abs_diff_f32": 0.0,
 "scr_count_rel_n_both_finite_f32": 15914,
 "z_nan_mismatch_f32": 0,
 "z_max_abs_diff_f32": 1.9094238279393494e-06,
 "z_n_both_finite_f32": 17292,
 "hr_mean_nan_mismatch_f64": 0,
 "hr_mean_max_abs_diff_f64": 0.8160298816410148,
 "hr_mean_n_both_finite_f64": 17291,
 "eda_slope_rel_nan_mismatch_f64": 0,
 "eda_slope_rel_max_abs_diff_f64": 8.023106643224864e-06,
 "eda_slope_rel_n_both_finite_f64": 15914,
 "scr_count_rel_nan_mismatch_f64": 0,
 "scr_count_rel_max_abs_diff_f64": 0.0,
 "scr_count_rel_n_both_finite_f64": 15914,
 "z_nan_mismatch_f64": 0,
 "z_max_abs_diff_f64": 0.033505316093151646,
 "z_n_both_finite_f64": 17292,
 "cal_windows_c": 810,
 "cal_accepted_c": 15,
 "cal_windows_py": 810,
 "valid_c": 15259,
 "eligible_py": 15259,
 "valid_set_mismatch": 0,
 "windows_after_calibration": 15914,
 "window_alert_diff_eligible_f32": 0,
 "smoothed_alert_diff_vs_policy_smoother_f32": 0,
 "ref_window_alerts_after_cal_f32": 4659,
 "ref_window_alerts_withheld_by_pipeline_f32": 282,
 "ref_smoothed_alerts_after_cal_f32": 3829,
 "smoothed_alert_lost_by_policy_f32": 367,
 "smoothed_alert_added_by_policy_f32": 0,
 "window_alert_diff_eligible_f64": 0,
 "smoothed_alert_diff_vs_policy_smoother_f64": 0,
 "ref_window_alerts_after_cal_f64": 4659,
 "ref_window_alerts_withheld_by_pipeline_f64": 282,
 "ref_smoothed_alerts_after_cal_f64": 3829,
 "smoothed_alert_lost_by_policy_f64": 367,
 "smoothed_alert_added_by_policy_f64": 0,
 "scored_windows": 5509,
 "scored_valid_c": 5394,
 "scored_offline_window_alerts": 1886,
 "scored_offline_window_alerts_withheld_by_c": 68,
 "scored_window_alert_diff_where_c_valid": 0,
 "scored_offline_smoothed_alerts": 1654,
 "scored_offline_smoothed_alerts_not_raised_by_c": 109,
 "scored_c_smoothed_alerts_not_in_offline": 38,
 "c_window_alerts": 4377,
 "c_smoothed_alerts": 3462,
 "emu_windows": 17292,
 "emu_valid": 15257,
 "emu_valid_set_mismatch_vs_py": 30,
 "emu_hr_both_finite": 17261,
 "emu_hr_nan_mismatch": 30,
 "emu_hr_abs_diff_median_subject_max": 0.0034179790527346654,
 "emu_hr_abs_diff_p95_subject_max": 1.1251136921923741,
 "emu_hr_abs_diff_max": 17.45776368740235,
 "emu_both_valid": 15243,
 "emu_window_alert_diff_both_valid": 13,
 "emu_rate_est_hz_subject_max": 101.30446,
 "emu_timing_resyncs": 0,
 "emu_overflow_events": 0,
 "emu_saturated": 0,
 "emu_contact_invalid": 0,
 "cal_reject_bits_c_vs_py_mismatch_subjects": 0,
 "cal_warning_bits_c_vs_py_mismatch_subjects": 2,
 "sigma_max_rel_diff_c_vs_py64": 4.995466174495533e-06,
 "sigma_max_rel_diff_py32_vs_py64": 1.1368198233441262e-05,
 "cal_result_emu_vs_c_mismatch_subjects": 0,
 "cal_windows_c_vs_py_mismatch_subjects": 0,
 "cal_result_bits_by_subject_count": {
  "0": 12,
  "65536": 3
 },
 "withheld_after_cal_by_reason": {
  "not_calibrated": 0,
  "not_calibrated__ref_alert": 0,
  "calibrating": 0,
  "calibrating__ref_alert": 0,
  "ppg_insufficient_data": 0,
  "ppg_insufficient_data__ref_alert": 0,
  "ppg_contact": 0,
  "ppg_contact__ref_alert": 0,
  "ppg_saturated": 0,
  "ppg_saturated__ref_alert": 0,
  "ppg_discontinuity": 0,
  "ppg_discontinuity__ref_alert": 0,
  "ppg_stale": 0,
  "ppg_stale__ref_alert": 0,
  "ppg_flat_railed": 0,
  "ppg_flat_railed__ref_alert": 0,
  "ppg_low_quality": 639,
  "ppg_low_quality__ref_alert": 282,
  "hr_missing": 1,
  "hr_missing__ref_alert": 0,
  "eda_insufficient_data": 0,
  "eda_insufficient_data__ref_alert": 0,
  "eda_invalid_sample": 0,
  "eda_invalid_sample__ref_alert": 0,
  "eda_flat": 15,
  "eda_flat__ref_alert": 0,
  "eda_low": 0,
  "eda_low__ref_alert": 0,
  "nonfinite_feature": 0,
  "nonfinite_feature__ref_alert": 0,
  "ppg_rate_implausible": 0,
  "ppg_rate_implausible__ref_alert": 0,
  "ppg_clock_unlocked": 0,
  "ppg_clock_unlocked__ref_alert": 0
 }
}
```

## 3a. Retrospective gating effect: `python -m src.firmware_gating_evaluation` (pooled aggregates)
Two evidence classes, kept apart. Per-subject values are in local git-ignored files and are not reproduced here.

### 3a.1 In-sample (RESUBSTITUTION with the frozen all-subject model: optimistic, not comparable with the LOSO F1)
Unrestricted window-level F1 reproduces the stored resubstitution F1 exactly.

Coverage of scored windows: 5394/5509 = 0.9791; stress 0.9615; non-stress 0.9886.

| variant | n | TP | FP | TN | FN | sens | spec | prec | F1 | BA | FA events/h | F1 per subject mean ± SD [95 % CI] |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| operational_window_unrestricted | 5509 | 1567 | 319 | 3267 | 356 | 0.815 | 0.911 | 0.831 | 0.823 | 0.863 | 17.87 | 0.797 ± 0.212 [0.682, 0.883] |
| operational_window_gated | 5509 | 1505 | 313 | 3273 | 418 | 0.783 | 0.913 | 0.828 | 0.805 | 0.848 | 17.87 | 0.776 ± 0.219 [0.659, 0.863] |
| operational_smoothed_offline | 5509 | 1465 | 189 | 3397 | 458 | 0.762 | 0.947 | 0.886 | 0.819 | 0.855 | 6.63 | 0.781 ± 0.246 [0.648, 0.879] |
| operational_smoothed_device_unrestricted | 5509 | 1505 | 193 | 3393 | 418 | 0.783 | 0.946 | 0.886 | 0.831 | 0.864 | 6.83 | 0.793 ± 0.249 [0.657, 0.892] |
| operational_smoothed_gated | 5509 | 1396 | 187 | 3399 | 527 | 0.726 | 0.948 | 0.882 | 0.796 | 0.837 | 6.63 | 0.756 ± 0.248 [0.621, 0.858] |
| eligible_window_unrestricted | 5394 | 1505 | 313 | 3232 | 344 | 0.814 | 0.912 | 0.828 | 0.821 | 0.863 | 18.08 | 0.793 ± 0.224 [0.672, 0.883] |
| eligible_window_gated | 5394 | 1505 | 313 | 3232 | 344 | 0.814 | 0.912 | 0.828 | 0.821 | 0.863 | 18.08 | 0.793 ± 0.224 [0.672, 0.883] |
| eligible_smoothed_device_unrestricted | 5394 | 1446 | 191 | 3354 | 403 | 0.782 | 0.946 | 0.883 | 0.830 | 0.864 | 6.91 | 0.791 ± 0.252 [0.653, 0.892] |
| eligible_smoothed_gated | 5394 | 1396 | 187 | 3358 | 453 | 0.755 | 0.947 | 0.882 | 0.814 | 0.851 | 6.70 | 0.773 ± 0.251 [0.636, 0.873] |

```
episodes_smoothed_device_unrestricted: {"detected": 15, "missed": 0, "latency_median_s": 29.092857142857156, "latency_max_s": 196.45428571428556}
episodes_smoothed_gated: {"detected": 14, "missed": 1, "latency_median_s": 30.78714285714284, "latency_max_s": 41.14571428571435}
episodes_smoothed_offline: {"detected": 15, "missed": 0, "latency_median_s": 44.092857142857156, "latency_max_s": 196.45428571428556}
suppressed_positive_outputs: {"window_stress": 62, "window_nonstress": 6, "smoothed_stress": 109, "smoothed_nonstress": 6, "window_added": 0, "smoothed_added": 0}
suspension: {"suspended_windows": 116, "suspension_episodes": 82}
alert_events: {"unrestricted_events": 267, "unrestricted_stress_events": 43, "unrestricted_false_events": 34, "unrestricted_outside_events": 190, "unrestricted_outside_transient": 176, "unrestricted_outside_meditation": 6, "unrestricted_outside_other": 8, "unrestricted_event_windows": 3829, "unrestricted_monitored_h": 22.102777777777778, "gated_events": 307, "gated_stress_events": 75, "gated_false_events": 33, "gated_outside_events": 199, "gated_outside_transient": 186, "gated_outside_meditation": 5, "gated_outside_other": 8, "gated_event_windows": 3462, "unrestricted_longest_event_windows": 245, "gated_longest_event_windows": 195, "unrestricted_events_per_monitored_h": 12.079929621716728, "unrestricted_non_stress_events_per_monitored_h": 10.134472791252986, "gated_events_per_monitored_h": 13.889656905869046, "gated_non_stress_events_per_monitored_h": 10.49641824808345}
withholding_reasons_scored (non-zero): {"ppg_low_quality__stress": 74, "ppg_low_quality__nonstress": 41, "ppg_low_quality__suppressed_unrestricted_window_alert": 68}
```

### 3a.2 Held out (stored leave-one-subject-out predictions, config D; read in place, not copied)
Prerequisites (all must hold or no comparison is computed):
```
{
 "V1_shape": {
  "ok": true,
  "rows": 5509,
  "subjects": 15
 },
 "V2_alignment_with_replay": {
  "ok": true,
  "keys_only_in_predictions": 0,
  "keys_only_in_replay": 0,
  "label_mismatches": 0
 },
 "V3_chronological_order": {
  "ok": true
 },
 "V4_fold_thresholds": {
  "ok": true,
  "folds": 15
 },
 "V5_chronological_4of5": {
  "ok": true
 },
 "V6_headline_reproduced": {
  "ok": true,
  "max_abs_diff": 0.0,
  "n_values_compared": 122
 },
 "V7_fold_configuration": {
  "ok": true
 },
 "V8_calibration": {
  "ok": true,
  "replay_calibrations_accepted": 15,
  "calibration_window_count_mismatches": 0
 },
 "V9_device_features_vs_fold_decisions": {
  "ok": true,
  "nan_pattern_mismatches": 0,
  "max_abs_feature_diff": {
   "hr_mean": 0.38283435314053804,
   "eda_slope_rel": 8.02310663804151e-06,
   "scr_count_rel": 0.0
  },
  "valid_windows": 5394,
  "windows_whose_logit_margin_is_smaller_than_the_feature_induced_bound": 0,
  "min_logit_margin": 1.4443689489641864e-05,
  "max_feature_induced_logit_change": 0.015718786712124386,
  "bound_uses": "deployed folded weights as a proxy for the fold weights (not stored)"
 }
}
```

Coverage: 5394/5509 = 0.9791; stress 0.9615; non-stress 0.9886.

| variant | n | TP | FP | TN | FN | sens | spec | prec | F1 | BA | FA events/h | F1 per subject mean ± SD [95 % CI] |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| operational_window_ungated | 5509 | 1547 | 388 | 3198 | 376 | 0.804 | 0.892 | 0.799 | 0.802 | 0.848 | 18.67 | 0.779 ± 0.217 [0.663, 0.871] |
| operational_window_gated | 5509 | 1485 | 382 | 3204 | 438 | 0.772 | 0.893 | 0.795 | 0.784 | 0.833 | 18.47 | 0.758 ± 0.222 [0.636, 0.852] |
| operational_smoothed_ungated | 5509 | 1444 | 253 | 3333 | 479 | 0.751 | 0.929 | 0.851 | 0.798 | 0.840 | 7.63 | 0.762 ± 0.244 [0.629, 0.863] |
| operational_smoothed_gated | 5509 | 1343 | 249 | 3337 | 580 | 0.698 | 0.931 | 0.844 | 0.764 | 0.814 | 7.43 | 0.726 ± 0.243 [0.594, 0.827] |
| eligible_window_ungated | 5394 | 1485 | 382 | 3163 | 364 | 0.803 | 0.892 | 0.795 | 0.799 | 0.848 | 18.69 | 0.775 ± 0.228 [0.651, 0.871] |
| eligible_window_gated | 5394 | 1485 | 382 | 3163 | 364 | 0.803 | 0.892 | 0.795 | 0.799 | 0.848 | 18.69 | 0.775 ± 0.228 [0.651, 0.871] |
| eligible_smoothed_ungated | 5394 | 1388 | 252 | 3293 | 461 | 0.751 | 0.929 | 0.846 | 0.796 | 0.840 | 7.72 | 0.760 ± 0.248 [0.624, 0.863] |
| eligible_smoothed_gated | 5394 | 1343 | 249 | 3296 | 506 | 0.726 | 0.930 | 0.844 | 0.781 | 0.828 | 7.51 | 0.742 ± 0.247 [0.609, 0.844] |

Paired subject-level differences, gated minus ungated (mean difference [bootstrap 95 % CI]; subjects better / equal / worse; Wilcoxon p, Holm-adjusted p):

paired_operational_smoothed:

| metric | mean difference [95 % CI] | better / equal / worse | p | p (Holm) |
|---|---|---|---|---|
| sensitivity | -0.0516 [-0.0933, -0.0184] | 0 / 4 / 11 | 0.0033 | 0.0167 |
| specificity | +0.0011 [+0.0000, +0.0031] | 2 / 13 / 0 | 0.1797 | 0.3594 |
| balanced_accuracy | -0.0252 [-0.0465, -0.0086] | 2 / 3 / 10 | 0.0047 | 0.0190 |
| f1 | -0.0363 [-0.0665, -0.0117] | 2 / 3 / 10 | 0.0060 | 0.0190 |
| fa_events_per_h | -0.2000 [-0.6000, +0.0000] | 1 / 14 / 0 | 0.3173 | 0.3594 |

paired_operational_window:

| metric | mean difference [95 % CI] | better / equal / worse | p | p (Holm) |
|---|---|---|---|---|
| sensitivity | -0.0319 [-0.0553, -0.0140] | 0 / 4 / 11 | 0.0033 | 0.0167 |
| specificity | +0.0017 [+0.0000, +0.0047] | 2 / 13 / 0 | 0.1797 | 0.3594 |
| balanced_accuracy | -0.0151 [-0.0272, -0.0057] | 1 / 4 / 10 | 0.0058 | 0.0234 |
| f1 | -0.0211 [-0.0366, -0.0077] | 1 / 4 / 10 | 0.0099 | 0.0298 |
| fa_events_per_h | -0.2087 [-0.6261, +0.0000] | 1 / 14 / 0 | 0.3173 | 0.3594 |

paired_eligible_smoothed:

| metric | mean difference [95 % CI] | better / equal / worse | p | p (Holm) |
|---|---|---|---|---|
| sensitivity | -0.0262 [-0.0517, -0.0075] | 0 / 7 / 8 | 0.0117 | 0.0586 |
| specificity | +0.0009 [+0.0000, +0.0026] | 1 / 14 / 0 | 0.3173 | 0.6346 |
| balanced_accuracy | -0.0127 [-0.0256, -0.0032] | 1 / 6 / 8 | 0.0152 | 0.0606 |
| f1 | -0.0176 [-0.0342, -0.0046] | 1 / 6 / 8 | 0.0209 | 0.0626 |
| fa_events_per_h | -0.2043 [-0.6128, +0.0000] | 1 / 14 / 0 | 0.3173 | 0.6346 |

```
episodes_smoothed_ungated: {"detected": 15, "missed": 0, "latency_median_s": 44.092857142857156, "latency_max_s": 196.45428571428556}
episodes_smoothed_gated: {"detected": 14, "missed": 1, "latency_median_s": 45.03714285714295, "latency_max_s": 87.37571428571437, "latency_median_difference_common_s": 0.0, "n_common_detected": 14}
alert_events_ungated: {"events": 81, "stress_events": 43, "false_events": 38, "events_per_scored_h": 10.586313305500092, "false_events_per_scored_h": 4.9664185877654745, "scored_hours": 7.651388888888889, "event_windows": 1697, "event_len_median": 7.0, "event_len_longest": 138, "events_at_most_2_windows": 15, "stress_events_per_detected_episode_mean": 2.8666666666666667, "stress_events_per_detected_episode_max": 5, "stress_interruptions": 28}
alert_events_gated: {"events": 109, "stress_events": 72, "false_events": 37, "events_per_scored_h": 14.245779633327283, "false_events_per_scored_h": 4.835723361771646, "scored_hours": 7.651388888888889, "event_windows": 1592, "event_len_median": 7.0, "event_len_longest": 138, "events_at_most_2_windows": 22, "stress_events_per_detected_episode_mean": 5.142857142857143, "stress_events_per_detected_episode_max": 11, "stress_interruptions": 58}
suppressed_positive_outputs: {"window_stress": 62, "window_nonstress": 6, "smoothed_stress": 101, "smoothed_nonstress": 4, "window_added": 0, "smoothed_added": 0}
withholding_reasons: {"ppg_low_quality": {"stress": 74, "nonstress": 41, "with_ungated_window_alert": 68}}
```

## 3b. Calibration warning-bit differences (C vs Python reference)
Two of 15 subjects differ in the warning bit AURALIS_CAL_WARN_SIGMA_OUTSIDE_WESAD only. Each is the subject whose own
calibration sigma defines the WESAD maximum or minimum, so its value sits on the bound itself; the C value (float32
accumulation) lands 3.4e-8 (relative) above the maximum and 3.8e-7 below the minimum, the float32 Python value inside.
Calibration acceptance reads bits 0-15 only; for both subjects the valid windows and all window and smoothed
decisions agree with the reference (0 differences).

## 4. Test tiers
Two different claims, kept apart:

- **Fresh-clone public reproducibility** = what a checkout of the repository can run on its own: the self-contained tier
  (tracked files and synthetic signals only) and the strict full tier *without* the restricted research artifacts.
- **Complete local regression** = the strict full tier on this machine with the WESAD dataset and the research workspace's
  derived artifacts present. It is not reproducible from a clone: the artifacts are restricted and git-ignored.

### 4.1 Fresh-clone view: `python -m tests.run_tests selfcontained`
```
Ran 153 tests in 82.998s
OK (expected failures=1)
tier selfcontained: discovered 194, selected 153, ran 153
  failures 0, errors 0, unexpected successes 0, expected failures 1
  NOT RUN in this tier: 41 tests that need dataset (7), local-artifacts (38)
RESULT: PASS
```
### 4.2 Fresh-clone view of the strict full tier (research artifacts absent)
The runner counts every skip as a failure, so this reports FAIL by design; no test failed. The 22 skipped tests need the
restricted artifacts listed in 4.4.
```
Ran 194 tests in 182.435s
OK (skipped=22, expected failures=1)
tier full: discovered 194, selected 194, ran 194
  failures 0, errors 0, unexpected successes 0, expected failures 1
RESULT: FAIL
```
### 4.3 Complete local regression: `python -m tests.run_tests full` (research artifacts present, runner unmodified)
```
Ran 194 tests in 367.346s
OK (expected failures=1)
tier full: discovered 194, selected 194, ran 194
  failures 0, errors 0, unexpected successes 0, expected failures 1
RESULT: PASS
```
Skipped tests in this run: 0. Test count unchanged at 194 between 4.2 and 4.3 (the same tests, now executed).

### 4.4 Prerequisites that resolved the 22 skips (copied read-only from the research workspace into git-ignored paths)
All destinations were verified git-ignored, untracked and absent before copying; source and destination SHA-256 were
equal for every file and unchanged after the run. 542 files, 11,001,778 bytes; the copies were removed after the run.

| prerequisite (relative to `software/ml-models/`) | tests it enables | SHA-256 |
|---|---|---|
| wesad_edge_model/results/metrics/features_w20.csv | 10 (`test_leakage` 8, `test_stepc` 2) | f112213a0ba2004c... |
| wesad_edge_model/results/reviewer_runs/_partial/seed42_check.json (+ the reviewer_runs tree) | 3 (`test_reviewer_runs`) | df5bff26659c9e3e... |
| wesad_edge_model/results/reviewer_runs/round2/_partial/seed42_check.json (+ round2 tree) | 3 (`test_round2` artifacts) | 826954055bdb8db8... |
| wesad_baseline/out/features.csv | 6 (`test_round2` real data) | 9a7081eb200063480e8b5cd675e38916... |
| wesad_edge_model/results/metrics/stepc_condition_order.csv | (same 6) | 6bbf6204d7a6825a... |
| wesad_edge_model/results/reviewer_runs/harness15_window_accounting.csv | (same 6) | 04bf0be84975b46637c52e15e3ed7af8... |

The full inventory (542 paths with sizes and SHA-256) was kept outside the repository. Hashes of the individual files above are truncated here.

## 5. ESP32 compile (`arduino-cli compile --fqbn esp32:esp32:esp32 --warnings all`; not flashed)
```
Sketch uses 332832 bytes (25%) of program storage space. Maximum is 1310720 bytes.
Global variables use 64312 bytes (19%) of dynamic memory, leaving 263368 bytes for local variables. Maximum is 327680 bytes.
lines containing 'warning': 0
```
