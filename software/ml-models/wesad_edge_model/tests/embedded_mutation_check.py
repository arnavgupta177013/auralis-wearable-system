"""
Mutation check of the embedded C tests (manual tool, not part of a test tier; ~3 minutes with MSVC).

Each entry below injects one deliberate defect into a COPY of firmware/esp32/auralis_model_d (in the git-ignored
build folder) and recompiles test/pipeline_unit_tests.c (pipeline mutants) or test/reliability_tests.c (reliability,
alert-management and progress-watchdog mutants, the "R" list). Every mutant must make at least one unit check fail
("KILLED"); a "SURVIVED" mutant means the tests cannot see that defect.

    python -m tests.embedded_mutation_check
"""
import shutil, sys, subprocess
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import embedded_build as EB
SCR = EB.BUILD / "mutants"
M = [
 ("inference_pipeline.h", "if (isnan(w->hr_mean)) R |= AURALIS_R_HR_MISSING;", "if (0) R |= AURALIS_R_HR_MISSING;", "hr_missing_gate_removed"),
 ("inference_pipeline.h", "int wa = (inf == AURALIS_INFERENCE_VALID) ? auralis_window_alert(xin) : 0;", "int wa = auralis_window_alert(xin);", "alert_on_withheld_window"),
 ("inference_pipeline.h", "if (fe->eda_run < IP_EDA_NEED)", "if (fe->eda_run < FE_N_EDA)", "eda_settle_removed"),
 ("inference_pipeline.h", "if (fe->bvp_run < IP_BVP_NEED)", "if (fe->bvp_run < FE_N_BVP)", "bvp_settle_removed"),
 ("inference_pipeline.h", "t_us - ip->last_bvp_t > IP_STALE_US", "t_us - ip->last_bvp_t > 1000000000LL", "stale_check_removed"),
 ("inference_pipeline.h", "nxt = (prev == AURALIS_ALERT_NONE) ? AURALIS_ALERT_NONE : AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS;", "nxt = prev;", "alert_held_through_loss"),
 ("inference_pipeline.h", "if (fm > AURALIS_CAL_MOTION_MAX_FRAC)", "if (fm > 1e9)", "cal_motion_rule_removed"),
 ("inference_pipeline.h", "if (range < AURALIS_EDA_FLAT_RANGE_US) r |= AURALIS_CAL_EDA_FLAT;", "if (range < -1.0) r |= AURALIS_CAL_EDA_FLAT;", "cal_flat_rule_removed"),
 ("inference_pipeline.h", "if (ip->phase == AURALIS_PHASE_CALIBRATING) {     /* calibration", "if (0) {     /* calibration", "cal_interruption_ignored"),
 ("ppg_frontend.h", "    if (lost > 0) {", "    if (0) {", "overflow_not_discarded"),
 ("ppg_frontend.h", "if (raw < fe->cfg.contact_min_code) {\n        fe->diag.contact_invalid_samples++;", "if (0) {\n        fe->diag.contact_invalid_samples++;", "contact_check_removed"),
 ("ppg_frontend.h", "float v = fe->cfg.invert_polarity ? -(float)raw : (float)raw;", "float v = (float)raw;", "polarity_ignored"),
 ("ppg_frontend.h", "if (r < -tol || r > T + tol) {", "if (r < -tol * 1e9 || r > T + tol * 1e9) {", "timing_fault_not_detected"),
 ("ppg_frontend.h", "fe->t_newest = t_at - 0.5 * T;", "fe->t_newest = t_at - 1.5 * T;", "phase_off_by_one_period"),
 ("ppg_frontend.h", "*period = snt / snn;", "*period = snt / snn * 1.002;", "rate_estimate_biased_0.2pct"),
 ("auralis_features.h", "    fe_eda_reset(s);\n    s->r_lp", "    s->r_lp", "invalid_eda_no_filter_reset"),
 ("eda_frontend.h", "if (f->rail) s.invalid |= EDA_INVALID_ADC_RAIL;", "", "adc_rail_check_removed"),
 ("signal_quality_checks.h", "return (double)c / (double)n > AURALIS_PPG_RAIL_FRAC;", "return (double)c / (double)n >= AURALIS_PPG_RAIL_FRAC;", "g1_boundary_inclusive"),
]
R = [
 ("alert_manager.h", "am->commanded_on = (uint8_t)(am->policy_on && !(inh & AM_I_PERMISSION_MASK));", "am->commanded_on = am->policy_on;", "actuator_ignores_permission"),
 ("alert_manager.h", "#define AM_I_PERMISSION_MASK 0x7Fu", "#define AM_I_PERMISSION_MASK 0x7Bu", "not_ready_does_not_inhibit"),
 ("alert_manager.h", "if (on_for >= am->cfg.max_continuous_on_ms) {", "if (on_for >= 0xFFFFFFFFu) {", "continuous_on_cap_removed"),
 ("alert_manager.h", "am->fresh_valid >= AM_FRESH_VALID_WINDOWS && !am->rearm_needs_negative", "am->fresh_valid >= 1 && !am->rearm_needs_negative", "fresh_evidence_one_window"),
 ("alert_manager.h", "(uint32_t)(now_ms - am->cooldown_start_ms) >= am->cfg.cooldown_ms) am__set(am, AM_IDLE, now_ms);", "1) am__set(am, AM_IDLE, now_ms);", "cooldown_skipped"),
 ("alert_manager.h", "return n < am->cfg.max_alerts_per_window;", "return 1;", "rate_limit_removed"),
 ("reliability_manager.h", "return rm->window_class == REL_WC_VALID && rel_calibration_valid(ip) &&", "return rm->window_class == REL_WC_VALID &&", "ready_without_calibration"),
 ("reliability_manager.h", "!rm->loss_now && !rm->ppg.fault && !rm->eda.fault && rm->startup_complete && !rm->latched;", "!rm->ppg.fault && !rm->eda.fault && rm->startup_complete && !rm->latched;", "ready_during_signal_loss"),
 ("reliability_manager.h", "rm->latched = consecutive_abnormal >= REL_LATCH_ABNORMAL_RESETS;", "rm->latched = 0;", "reset_latch_removed"),
 ("reliability_manager.h", "REL_SENSOR_RETRY_MAX_MS : h->backoff_ms * 2u;", "REL_SENSOR_RETRY_MAX_MS : h->backoff_ms;", "no_exponential_backoff"),
 ("reliability_manager.h", "rm->loss_now = (uint8_t)loss;", "rm->loss_now = 0;", "immediate_loss_detection_removed"),
 ("reliability_manager.h", "if (rm->eda_invalid_run >= REL_CAL_INVALIDATE_EDA_SAMPLES && ip->cal_state == AURALIS_CAL_VALID) {", "if (0) {", "prolonged_eda_loss_keeps_calibration"),
 ("ppg_integrity.h", "return sy * 6.0 * (double)nd > AURALIS_PPG_PULSE_POWER_RATIO_MIN * sd * (double)ny;", "return sy * 6.0 * (double)nd >= AURALIS_PPG_PULSE_POWER_RATIO_MIN * sd * (double)ny;", "integrity_boundary_inclusive"),
 ("ppg_integrity.h", "if (ny == 0 || nd == 0 || !(sd > 0.0) || !(sy > 0.0)) return 0;", "if (ny == 0 || nd == 0) return 0;", "integrity_accepts_noise_free_input"),
 ("ppg_integrity.h", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 1.0 ", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 0.05 ", "integrity_limit_below_noise_gain"),
 ("ppg_integrity.h", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 1.0 ", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 20.0 ", "integrity_limit_rejects_valid_pulses"),
 ("ppg_integrity.h", "else { v = PPGI_FAIL; p->blocks_fail++; p->last_fail_us = t_us; }", "else { v = PPGI_FAIL; p->blocks_fail++; p->last_fail_us = p->last_fail_us + 0 * t_us; }", "integrity_failure_not_recorded"),
 ("ppg_integrity.h", "static inline void ppgi_reset_segment(ppg_integrity *p) {\n    p->sy = p->sd = 0.0; p->ny = p->nd = 0; p->nx = 0;", "static inline void ppgi_reset_segment(ppg_integrity *p) {\n    (void)p;", "integrity_block_spans_reset"),
 ("inference_pipeline.h", "if (ip__within(t_us, ip->pi.last_fail_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "if (0) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "integrity_does_not_withhold"),
 ("inference_pipeline.h", "if (ip__within(t_us, ip->pi.last_fail_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "if (ip__within(t_us, ip->pi.last_fail_us, (int64_t)(FE_WIN_S * 1e6))) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "integrity_horizon_shortened"),
 ("inference_pipeline.h", "    if (fe->n_eda % PPGI_BLOCK_EDA_N == 0) ppgi_close_block(&ip->pi, t_us);", "", "integrity_blocks_never_closed"),
 ("reliability_manager.h", "    if (ip->pi.last_fail_us > e) e = ip->pi.last_fail_us;", "", "integrity_not_an_acquisition_event"),
 ("reliability_manager.h", "int ongoing = rm->eda_invalid_run > 0 || ppgi_failing(&ip->pi);", "int ongoing = rm->eda_invalid_run > 0;", "integrity_loss_not_ongoing"),
 ("progress_watchdog.h", "if (stale || !pw->required) { pw->withheld++; return 0; }", "if (!pw->required) { pw->withheld++; return 0; }", "watchdog_fed_while_stalled"),
 ("progress_watchdog.h", "if ((pw->required & (1u << i)) && !pw_fresh(pw, i, now_ms)) stale |= 1u << i;", "if (i == 0 && (pw->required & 1u) && !pw_fresh(pw, 0, now_ms)) stale |= 1u;", "watchdog_checks_one_checkpoint"),
 ("actuator_output.h", "    if (rc != 0) {                                                       /* not armed", "    if (0) {                                                       /* not armed", "arm_failure_ignored"),
 ("actuator_output.h", "if (create_rc != 0) ao__fault", "if (0) ao__fault", "create_failure_ignored"),
 ("actuator_output.h", "if (ao->fault != AO_FAULT_NONE) return;\n", "", "fault_does_not_latch"),
 ("actuator_output.h", "else if (h->now_us() < ao->deadline_us) ao->stale_callbacks++;", "else if (0) ao->stale_callbacks++;", "stale_callback_accepted"),
 ("actuator_output.h", "if (rc != 0 && !(rc == AO_ERR_NOT_RUNNING && h->now_us() >= deadline)) ao__fault", "if (rc == AO_ERR_NOT_RUNNING && h->now_us() < deadline) ao__fault", "stop_error_ignored"),
 ("actuator_output.h", "rc == AO_ERR_NOT_RUNNING && h->now_us() >= deadline", "rc == AO_ERR_NOT_RUNNING && deadline >= 0", "lost_timer_treated_as_expired"),
 ("actuator_output.h", "if (ao->phase == AO_ARMING && h->now_us() < ao->deadline_us) {", "if (1) {", "high_after_expiry_while_arming"),
 ("actuator_output.h", "ao->tripped = 1; ao->cap_trips++;", "ao->cap_trips++;", "rearm_after_cap_trip"),
 ("actuator_output.h", "if (ao->phase != AO_OFF || ao->tripped) {", "if (ao->tripped) {", "repeated_on_extends_the_cap"),
 ("actuator_output.h", "    h->pin_low(); ao->phase = AO_OFF; ao->tripped = 0;\n", "    ao->phase = AO_OFF; ao->tripped = 0;\n", "off_command_leaves_pin"),
 ("actuator_output.h", "am->hw_actuator = 0; am->commanded_on = 0;", "am->commanded_on = 0;", "fault_keeps_actuator_permission"),
]
FW = EB.FIRMWARE
survived = []
only = sys.argv[1] if len(sys.argv) > 1 else "all"           # all | pipeline | reliability
jobs = ([(e, "pipeline_unit_tests.c") for e in M] if only in ("all", "pipeline") else []) + \
       ([(e, "reliability_tests.c") for e in R] if only in ("all", "reliability") else [])
for i, ((f, old, new, name), test) in enumerate(jobs):
    d = SCR / f"m{i}"
    if d.exists(): shutil.rmtree(d)
    shutil.copytree(FW, d, ignore=shutil.ignore_patterns("*.ino"))
    p = d / f; s = p.read_text(encoding="utf-8")
    assert s.count(old) == 1, (name, s.count(old))
    p.write_text(s.replace(old, new), encoding="utf-8", newline="\n")
    try:
        exe = EB.compile_c(d / "test" / test, f"mut{i}")
    except RuntimeError as e:
        print(f"{name}: COMPILE ERROR"); survived.append(name); continue
    r = subprocess.run([str(exe), "all"], capture_output=True, text=True, timeout=1800)
    fails = [l[5:].split(":")[0] for l in r.stdout.splitlines() if l.startswith("FAIL ")]
    print(f"{name}: {'KILLED' if fails else 'SURVIVED'} {fails[:4]}")
    if not fails: survived.append(name)
print("SURVIVED:", survived)
sys.exit(1 if survived else 0)
