"""
Tests for the embedded acquisition, signal-quality and inference-safety layers (firmware/esp32/auralis_model_d).

    EmbeddedUnitGroups      host-compiled C unit tests on SYNTHETIC signals (needs a host C compiler)
    ContractConstants       C header constants equal their authoritative Python / JSON sources (self-contained)
    PeakTieOrder            C peak detector == Python port (stable tie order) on quantised signals (host compiler)
    RealDataPipelineParity  C pipeline vs the Python streaming reference on real WESAD recordings (needs WESAD)
    StoredPipelineParity    the 15-subject parity summary written by src/firmware_pipeline_parity.py (local file)

Synthetic tests check software behaviour only. They are never evidence about real sensors, skin or physiology.
"""

import json
import re
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from tests import embedded_build as EB
from tests.prerequisites import WESAD, dataset, host_compiler, local_artifacts

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
FW = EB.FIRMWARE


def _header_defines(name: str) -> dict:
    """Numeric #define values and 'static const float NAME = value' constants of one firmware header."""
    txt = (FW / name).read_text(encoding="utf-8")
    out = {}
    for m in re.finditer(r"^#define\s+(\w+)\s+\(?([-0-9.eE]+)f?\)?", txt, re.M):
        out[m.group(1)] = float(m.group(2))
    for m in re.finditer(r"static const (?:float|double|int|long|unsigned)\s+(\w+)\s*=\s*\(?([-0-9.eE]+)f?\)?\s*;", txt):
        out[m.group(1)] = float(m.group(2))
    return out


# ============================================================================= C unit test groups
@host_compiler
class EmbeddedUnitGroups(unittest.TestCase):
    # exact number of CHECK statements per group (a smaller count means checks were silently skipped)
    MIN_CHECKS = {"max30100": 12, "clock": 27, "g1": 9, "eda": 9, "compat": 1, "gating": 21, "calibration": 17,
                  "alerts": 8, "replay": 6}

    @classmethod
    def setUpClass(cls):
        cls.exe = EB.compile_c(FW / "test" / "pipeline_unit_tests.c", "pipeline_unit_tests")

    def _group(self, g):
        r = EB.run_groups(self.exe, g)
        self.assertFalse(r["fail"], "\n".join(f"{n}: {d}" for n, d in r["fail"]))
        self.assertEqual(r["returncode"], 0, r["stdout"][-2000:] + r["stderr"])
        self.assertGreaterEqual(len(r["pass"]), self.MIN_CHECKS[g], f"only {len(r['pass'])} checks ran in group {g}")
        return r

    def test_max30100_register_and_fifo_logic(self):
        self._group("max30100")

    def test_ppg_sample_clock_and_resampling(self):
        self._group("clock")

    def test_flat_railed_rule(self):
        self._group("g1")

    def test_ads1115_eda_frames(self):
        self._group("eda")

    def test_split_front_end_api_bit_identical(self):
        self._group("compat")

    def test_window_gating_and_reasons(self):
        self._group("gating")

    def test_calibration_rules_and_phases(self):
        self._group("calibration")

    def test_alert_policy(self):
        self._group("alerts")

    def test_long_duration_replay_with_faults(self):
        r = self._group("replay")
        self.assertTrue(any(i.startswith("inference_pipeline_bytes") for i in r["info"]))


# ============================================================================= constants vs authoritative sources
class ContractConstants(unittest.TestCase):
    """Every threshold the firmware uses either equals the training / inference code it was ported from, or is a
    documented engineering constant derived from the filter design. Nothing physiological is tuned here."""

    @classmethod
    def setUpClass(cls):
        cls.q = _header_defines("signal_quality_checks.h")
        cls.f = _header_defines("auralis_features.h")
        cls.coef = json.loads((MODELS / "stress_lr_D_w30.json").read_text(encoding="utf-8"))

    def test_window_stride_and_rates_equal_model_contract(self):
        c = self.coef
        self.assertEqual(self.f["FE_WIN_S"], c["window_s"])
        self.assertEqual(self.f["FE_STEP_S"], c["step_s"])
        self.assertEqual(self.f["FE_FS_BVP"], c["input_rates_hz"]["BVP"])
        self.assertEqual(self.f["FE_FS_EDA"], c["input_rates_hz"]["EDA"])
        self.assertEqual(self.q["AURALIS_CAL_DURATION_S_CHECK"], c["calibration"]["duration_s"])

    def test_training_quality_flags_equal_features_py(self):
        from src import features as ft
        self.assertEqual(self.q["AURALIS_PPG_QUALITY_MIN"], ft.PPG_QUALITY_MIN)
        self.assertEqual(self.q["AURALIS_MIN_BEATS_PER_WINDOW"], ft.MIN_BEATS_PER_10S * self.coef["window_s"] / 10)
        self.assertEqual(self.q["AURALIS_EDA_FLAT_RANGE_US"], ft.EDA_FLAT_RANGE_US)
        self.assertEqual(self.q["AURALIS_EDA_MIN_US"], ft.EDA_MIN_US)
        self.assertEqual(self.q["AURALIS_MOTION_ENERGY_MAX_G"], ft.MOTION_ENERGY_MAX_G)

    def test_calibration_rules_equal_predict_py(self):
        from src import predict as P
        self.assertEqual(self.q["AURALIS_PPG_RAIL_FRAC"], P.PPG_RAIL_FRAC_WINDOW)
        self.assertEqual(self.q["AURALIS_CAL_PPG_BAD_MAX_FRAC"], P.CAL_PPG_BAD_MAX_FRAC)
        self.assertEqual(self.q["AURALIS_CAL_MOTION_MAX_FRAC"], P.CAL_MOTION_MAX_FRAC)
        self.assertEqual(self.q["AURALIS_SIGMA_FAR"], P.SIGMA_FAR)
        self.assertEqual(self.q["AURALIS_WARMUP_S"], P.WARMUP_S)
        self.assertEqual(self.q["AURALIS_EDA_US_MAX"], P.EDA_US_MAX)

    def test_wesad_sigma_reference_equals_model_json(self):
        ref = self.coef["calibration"]["wesad_reference_values_uS"]
        for k in ("sigma_lp_cal_min", "sigma_lp_cal_max", "sigma_ph_cal_min", "sigma_ph_cal_max"):
            self.assertAlmostEqual(self.q["AURALIS_WESAD_" + k.upper()], ref[k], delta=abs(ref[k]) * 1e-6, msg=k)

    def test_recovery_settling_constants_follow_from_filter_design(self):
        """BVP: the band-pass impulse response must be below 1e-4 of its peak by the settle time. EDA: 5 x the EMA
        tonic time constant (the frozen calibration procedure's own warm-up rationale)."""
        from scipy import signal as sps
        from src import preprocessing as pp, stream_ref as sr
        sos = np.asarray(sr.design_constants()["bvp_sos"])
        imp = np.zeros(64 * 60); imp[0] = 1
        h = np.abs(sps.sosfilt(sos, imp))
        last = np.nonzero(h > 1e-4 * h.max())[0][-1] / 64.0
        self.assertLessEqual(last, self.q["AURALIS_BVP_SETTLE_S"])
        self.assertGreater(last, self.q["AURALIS_BVP_SETTLE_S"] - 1.0, "settle constant much larger than needed")
        self.assertEqual(self.q["AURALIS_EDA_SETTLE_S"], 5 * pp.EDA_TONIC_TAU_S)

    def test_frozen_model_header_unchanged(self):
        import hashlib
        a = (MODELS / "stress_lr_D_w30.h").read_bytes()
        b = (FW / "stress_lr_D_w30.h").read_bytes()
        self.assertEqual(a, b)
        src = hashlib.sha256((MODELS / "stress_lr_D_w30.json").read_bytes()).hexdigest()
        self.assertIn(src, a.decode("utf-8"))
        self.assertEqual(src, "8be23dcb34d9adba160d866383e437ef6a48c91f1f691f117e1a3c472e775b32")

    def test_no_periodicity_gate_enabled(self):
        """The Step F periodicity / HR-agreement checks (G2, G3) failed validation and must not be in the firmware."""
        for name in ("signal_quality_checks.h", "inference_pipeline.h", "ppg_frontend.h"):
            txt = (FW / name).read_text(encoding="utf-8")
            code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", txt, flags=re.S))   # comments may document the exclusion
            self.assertNotRegex(code, r"(?i)autocorr|periodic|hr_agree|\br_ac\b|\bt_ac\b", name)


# ============================================================================= ADS1115 / NTC conversions (v0.3)
@host_compiler
class AnalogFrontEndConversions(unittest.TestCase):
    """Runs the v0.3 conversion test (test/afe_test.c, unchanged): EDA conductance from known skin resistances,
    ratiometric supply independence, open/short handling, NTC temperature and ADS1115 configuration words.
    Arithmetic only: says nothing about the built circuit (that needs a known-resistor bench test)."""

    def test_afe_conversions(self):
        exe = EB.compile_c(FW / "test" / "afe_test.c", "afe_test")
        r = __import__("subprocess").run([str(exe)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ALL PASSED (0 failures)", r.stdout)
        self.assertEqual(r.stdout.count(" ok\n") + r.stdout.count(" ok\r\n"), 11, r.stdout)


# ============================================================================= equal-height peaks (deviation D1)
@host_compiler
class PeakTieOrder(unittest.TestCase):
    """Regression test for the equal-height peak-ordering issue: the firmware's fe_find_peaks must keep the stable
    (height, index) order of src/stream_ref.find_peaks_port, which differs from scipy's argsort only for exactly equal
    heights. Quantised inputs make such ties frequent."""

    def test_c_peaks_equal_python_port_on_ties(self):
        from scipy import signal as sps
        from src import stream_ref as S
        exe = EB.compile_c(FW / "test" / "pipeline_replay.c", "pipeline_replay")
        rng = np.random.default_rng(11)
        f = EB.BUILD / "peaks_in.txt"
        n_tie_cases = n_scipy_diff = 0
        for i in range(120):
            n = int(rng.integers(60, 1900))
            x = np.round(rng.normal(0, 3, n)) if i % 2 == 0 else np.round(8 * np.sin(np.arange(n) / rng.uniform(3, 12)))
            x = x.astype(np.float32)
            dist = int(rng.integers(2, 25))
            prom = float(np.float32(rng.uniform(0, 1.2) * float(np.std(x))))
            f.write_text(f"{n} {dist} {prom!r}\n" + "\n".join(repr(float(v)) for v in x) + "\n", encoding="ascii")
            r = __import__("subprocess").run([str(exe), "peaks", str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            got = [int(v) for v in r.stdout.split()]
            ref = S.find_peaks_port([np.float32(v) for v in x], dist, np.float32(prom))
            self.assertEqual(got, list(ref), f"case {i}")
            peaks_x = x[sps.argrelextrema(x, np.greater_equal)[0]]
            n_tie_cases += len(peaks_x) != len(set(peaks_x.tolist()))
            n_scipy_diff += got != list(sps.find_peaks(x, distance=dist, prominence=prom)[0])
        self.assertGreater(n_tie_cases, 50, "the inputs must contain equal-height maxima")
        print(f"  [quantised cases: C == stable port 120/120; differs from scipy argsort order: {n_scipy_diff}/120]")


# ============================================================================= real WESAD data
REAL_ARTIFACTS = ("results/metrics/features_w30.csv", "results/metrics/features_eda_w30.csv")


def _assert_parity(tc, s):
    """Pass criteria fixed in src/firmware_pipeline_parity.py before its first run."""
    from src import firmware_pipeline_parity as FP
    for f, tol in FP.TOL.items():
        tc.assertEqual(s[f"{f}_nan_mismatch_f32"], 0, f)
        tc.assertLessEqual(s[f"{f}_max_abs_diff_f32"], tol, f)
        tc.assertEqual(s[f"{f}_nan_mismatch_f64"], 0, f)
    tc.assertEqual(s["valid_set_mismatch"], 0)
    for tag in ("f32", "f64"):
        tc.assertEqual(s[f"window_alert_diff_eligible_{tag}"], 0, tag)
        tc.assertEqual(s[f"smoothed_alert_diff_vs_policy_smoother_{tag}"], 0, tag)
        tc.assertEqual(s[f"smoothed_alert_added_by_policy_{tag}"], 0, tag)      # gating can only remove alerts
    tc.assertEqual(s["scored_window_alert_diff_where_c_valid"], 0)


@dataset
@host_compiler
@local_artifacts(*REAL_ARTIFACTS)
class RealDataPipelineParity(unittest.TestCase):
    def test_subject_s5_live(self):
        from src import firmware_pipeline_parity as FP
        out, _ = FP.subject_job(("S5", WESAD / "S5" / "S5.pkl", FP.build_replay()))
        s, _ = FP.summarise([out], [_])
        _assert_parity(self, s)
        self.assertEqual(s["cal_reject_bits_c_vs_py_mismatch_subjects"], 0)
        self.assertGreater(s["valid_c"], 500)


@local_artifacts("results/metrics/embedded_pipeline_parity_summary.json")
class StoredPipelineParity(unittest.TestCase):
    def test_fifteen_subjects(self):
        s = json.loads((ROOT / "results" / "metrics" / "embedded_pipeline_parity_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(s["n_subjects"], 15)
        self.assertEqual(s["n_windows_c"], 17292)
        self.assertEqual(s["scored_windows"], 5509)
        _assert_parity(self, s)
        self.assertEqual(s["cal_reject_bits_c_vs_py_mismatch_subjects"], 0)
        self.assertEqual(s["cal_windows_c_vs_py_mismatch_subjects"], 0)
        # PPG acquisition integrity (ppg_integrity.h): no WESAD block fails, none lies near the limit
        self.assertEqual((s["integrity_blocks"], s["integrity_blocks_failed"], s["integrity_blocks_near_limit"]), (34734, 0, 0))
        self.assertGreater(s["integrity_ratio_min_subject_min"], 1.0)
        self.assertEqual(s["withheld_after_cal_by_reason"]["ppg_no_pulse_evidence"], 0)


class HeldOutGatingMachinery(unittest.TestCase):
    """Data-free checks of the helpers behind the retrospective gating evaluation (src/firmware_gating_evaluation.py)."""

    def test_gated_smoother_equals_the_policy_smoother_on_gapless_tables(self):
        from src import firmware_gating_evaluation as G
        from src import firmware_pipeline_parity as FP
        for seed in range(8):
            rng = np.random.default_rng(seed)
            n = 400
            alerts = (rng.random(n) < rng.uniform(0.2, 0.8)).astype(int)
            valid = rng.random(n) < rng.uniform(0.5, 1.0)
            want = FP.smooth_policy(alerts, valid)
            got = G.gated_smooth(alerts, valid, np.array(["A"] * n), 5.0 * np.arange(n))
            self.assertTrue((want == got).all(), seed)
            self.assertTrue((got[~valid] == 0).all())            # a withheld window never outputs an alert

    def test_withheld_windows_cannot_raise_the_smoothed_decision(self):
        from src import firmware_gating_evaluation as G
        pred = np.ones(12, int)
        valid = np.array([1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 1, 1], bool)
        out = G.gated_smooth(pred, valid, np.array(["A"] * 12), 5.0 * np.arange(12))
        self.assertEqual(out.tolist(), [0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0])

    def test_alert_events_split_on_gaps_and_subjects_and_are_classified(self):
        from src import firmware_gating_evaluation as G
        d = pd.DataFrame({
            "subject": ["A"] * 6 + ["B"] * 2,
            "t_start_s": [0, 5, 10, 15, 40, 45, 0, 5],
            "label": [1, 2, 1, 1, 1, 1, 1, 1],
            "p": [1, 1, 0, 1, 1, 1, 1, 1]})
        t = G.alert_event_table(d, "p")
        self.assertEqual(t.n.tolist(), [2, 1, 2, 2])             # A: [0,5] stress, [15], [40,45]; B: [0,5]
        self.assertEqual(t.stress.tolist(), [True, False, False, False])

    def test_paired_summary_orients_false_alarms_as_lower_is_better(self):
        from src import firmware_gating_evaluation as G
        subj = [f"S{i}" for i in range(2, 17)]
        base = pd.DataFrame({"subject": subj, "sensitivity": np.linspace(0.5, 0.9, 15), "specificity": 0.9,
                             "balanced_accuracy": 0.8, "f1": 0.7, "fa_events_per_h": 10.0})
        g = base.copy()
        g["sensitivity"] -= 0.05
        g["fa_events_per_h"] = [9.0] * 3 + [10.0] * 12
        r = G.paired_summary(g, base)
        self.assertEqual((r["sensitivity"]["n_better"], r["sensitivity"]["n_worse"]), (0, 15))
        self.assertEqual((r["fa_events_per_h"]["n_better"], r["fa_events_per_h"]["n_worse"]), (3, 0))
        self.assertAlmostEqual(r["sensitivity"]["mean_diff"], -0.05)


@local_artifacts("results/metrics/embedded_gating_evaluation_summary.json")
class StoredGatingEvaluation(unittest.TestCase):
    """Invariants of the stored retrospective gating evaluation: in-sample (frozen all-subject model) and, when it was
    generated with the research predictions, held-out (LOSO). Neither is an independent validation."""

    @classmethod
    def setUpClass(cls):
        cls.s = json.loads((ROOT / "results" / "metrics" / "embedded_gating_evaluation_summary.json").read_text(encoding="utf-8"))

    def test_publication_safe_and_deterministic_layout(self):
        text = json.dumps(self.s)
        self.assertNotIn("per_subject", self.s)
        self.assertIsNone(re.search(r'"S\d+"|runtime|elapsed|[A-Za-z]:\\|/Users/', text))

    def test_in_sample_invariants(self):
        s = self.s
        final = json.loads((ROOT / "results" / "metrics" / "final_summary.json").read_text(encoding="utf-8"))
        self.assertIn("RESUBSTITUTION", s["basis"])
        self.assertEqual((s["n_subjects"], s["n_scored_windows"]), (15, 5509))
        # alignment anchor: the unrestricted window decisions reproduce the stored resubstitution F1 exactly
        self.assertAlmostEqual(s["operational_window_unrestricted"]["pooled"]["f1"],
                               final["deployment_inner"]["resubstitution_NOT_an_estimate"]["f1_op1"], places=12)
        # gating can only remove positive outputs, never add them
        self.assertEqual(s["suppressed_positive_outputs"]["window_added"], 0)
        self.assertEqual(s["suppressed_positive_outputs"]["smoothed_added"], 0)
        # on eligible windows the C window decision is the model's decision
        e_u, e_g = s["eligible_window_unrestricted"]["pooled"], s["eligible_window_gated"]["pooled"]
        self.assertEqual([e_u[k] for k in "tp fp tn fn".split()], [e_g[k] for k in "tp fp tn fn".split()])
        self.assertEqual(s["n_scored_valid"], s["eligible_window_gated"]["n_windows"])

    def test_held_out_invariants(self):
        s = self.s
        if "heldout_loso" not in s:
            self.skipTest("generated without --loso-dir (needs the research predictions)")
        self.assertTrue(all(v["ok"] for v in s["heldout_prerequisites"].values()), s["heldout_prerequisites"])
        self.assertEqual(s["heldout_prerequisites"]["V6_headline_reproduced"]["max_abs_diff"], 0.0)
        h = s["heldout_loso"]
        self.assertEqual((h["n_windows"], h["n_valid"]), (5509, 5394))
        # the ungated held-out smoothed decisions are the published ones (per-subject mean F1 0.762, CI [0.629, 0.863])
        f = h["operational_smoothed_ungated"]["f1"]
        self.assertAlmostEqual(f["mean"], 0.762210, places=5)
        self.assertAlmostEqual(f["ci_low"], 0.628670, places=5)
        self.assertAlmostEqual(f["ci_high"], 0.862863, places=5)
        self.assertEqual(h["suppressed_positive_outputs"]["window_added"], 0)
        self.assertEqual(h["suppressed_positive_outputs"]["smoothed_added"], 0)
        e_u, e_g = h["eligible_window_ungated"]["pooled"], h["eligible_window_gated"]["pooled"]
        self.assertEqual([e_u[k] for k in "tp fp tn fn".split()], [e_g[k] for k in "tp fp tn fn".split()])
        # gating can only take positive decisions away
        for tag in ("window", "smoothed"):
            u, g = h[f"operational_{tag}_ungated"]["pooled"], h[f"operational_{tag}_gated"]["pooled"]
            self.assertLessEqual(g["tp"], u["tp"])
            self.assertLessEqual(g["fp"], u["fp"])


if __name__ == "__main__":
    unittest.main()
