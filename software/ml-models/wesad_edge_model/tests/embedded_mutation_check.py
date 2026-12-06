"""
Mutation check of the embedded C tests (manual tool, not part of a test tier; ~3 minutes with MSVC).

Each entry below injects one deliberate defect into a COPY of firmware/esp32/auralis_model_d (in the git-ignored
build folder) and recompiles test/pipeline_unit_tests.c. Every mutant must make at least one unit check fail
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
FW = EB.FIRMWARE
survived = []
for i, (f, old, new, name) in enumerate(M):
    d = SCR / f"m{i}"
    if d.exists(): shutil.rmtree(d)
    shutil.copytree(FW, d, ignore=shutil.ignore_patterns("*.ino"))
    p = d / f; s = p.read_text(encoding="utf-8")
    assert s.count(old) == 1, (name, s.count(old))
    p.write_text(s.replace(old, new), encoding="utf-8", newline="\n")
    try:
        exe = EB.compile_c(d / "test" / "pipeline_unit_tests.c", f"mut{i}")
    except RuntimeError as e:
        print(f"{name}: COMPILE ERROR"); survived.append(name); continue
    r = subprocess.run([str(exe), "all"], capture_output=True, text=True, timeout=1800)
    fails = [l[5:].split(":")[0] for l in r.stdout.splitlines() if l.startswith("FAIL ")]
    print(f"{name}: {'KILLED' if fails else 'SURVIVED'} {fails[:4]}")
    if not fails: survived.append(name)
print("SURVIVED:", survived)
sys.exit(1 if survived else 0)
