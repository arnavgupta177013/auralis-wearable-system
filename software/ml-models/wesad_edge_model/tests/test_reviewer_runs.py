"""
Tests for the reviewer runs (src/reviewer_common.py, src/harness15.py, src/seed_study.py).

Run from software/ml-models/wesad_edge_model:
    ..\\..\\..\\.venv\\Scripts\\python -m unittest tests.test_reviewer_runs -v

Code-level tests use a small deterministic synthetic fixture (4 subjects); artifact tests read the saved outputs in
results/reviewer_runs/ and are skipped (not failed) if those outputs do not exist yet.
"""

import json
import unittest

import numpy as np
import pandas as pd

from src import checks
from src import evaluate as ev
from src import reviewer_common as rc
from src import seed_study as ss
from src.harness15 import detector_specs, verify_hyperparameters
from src.runner import run_loso_ext
from src.small_models import PAPER_FEATURES, SpecX
from tests.prerequisites import local_artifacts

WB = rc.import_baseline()


def fixture(n_subj: int = 4, n_win: int = 40, seed: int = 0) -> pd.DataFrame:
    """Baseline-format features table: first windows baseline (first 5 calib), then stress, then amusement."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n_subj):
        s = f"S{i + 2}"
        for k in range(n_win):
            lab = 1 if k < 14 else (2 if k < 27 else 3)
            r = {"subject": s, "t_start_s": 15.0 * k, "label": lab, "calib": bool(k < 5)}
            for j, f in enumerate(WB.FEATURES):
                r[f] = rng.normal(loc=(1.5 if lab == 2 else 0.0) * (j % 3), scale=1.0 + 0.1 * i)
            rows.append(r)
    df = pd.DataFrame(rows)
    df.loc[3, "hr_mean"] = np.nan                                      # exercise the median fill
    return df


class Mirror(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = fixture()
        cls.pers = WB.personalise(cls.raw)

    def test_mirror_equals_unmodified_baseline_loso_seed42(self):
        methods, preds, _, _ = WB.loso(self.raw, self.pers, "binary")
        for name in ss.MAIN:
            c = ss.CFG[name]
            X = ss.design_matrix(self.raw, self.pers, WB.FEATURES, c)
            p = ss.loso_predict(self.raw, X, c.kind, 42, WB.make_model)
            np.testing.assert_array_equal(p, preds[name], err_msg=name)

    def test_feature_counts(self):
        for c in ss.CONFIGS:
            X = ss.design_matrix(self.raw, self.pers, WB.FEATURES, c)
            self.assertEqual(X.shape[1], {"phys": 14, "phys+time": 15, "time_only": 1}[c.inputs], c.name)
            if c.inputs != "phys":
                self.assertEqual(X.columns[-1], "time_s")
            else:
                self.assertNotIn("time_s", X.columns)

    def test_time_appended_raw_after_personalisation(self):
        X = ss.design_matrix(self.raw, self.pers, WB.FEATURES, ss.CFG["rf_personal_time"])
        np.testing.assert_array_equal(X.time_s.values, self.raw.t_start_s.values)       # raw seconds, not z-scored
        pd.testing.assert_frame_equal(X[WB.FEATURES], self.pers[WB.FEATURES])          # physiology personalised
        Xu = ss.design_matrix(self.raw, self.pers, WB.FEATURES, ss.CFG["xgb_universal_time"])
        pd.testing.assert_frame_equal(Xu[WB.FEATURES], self.raw[WB.FEATURES])
        np.testing.assert_array_equal(Xu.time_s.values, self.raw.t_start_s.values)
        Xt = ss.design_matrix(self.raw, self.pers, WB.FEATURES, ss.CFG["rf_time_only"])
        self.assertEqual(list(Xt.columns), ["time_s"])

    def test_no_identity_label_or_order_inputs(self):
        for c in ss.CONFIGS:
            cols = set(ss.design_matrix(self.raw, self.pers, WB.FEATURES, c).columns)
            self.assertFalse(cols & {"subject", "label", "calib", "y", "order", "order_group", "t_start_s"})

    def test_subject_wise_separation(self):
        log = []
        c = ss.CFG["rf_universal_time"]
        ss.loso_predict(self.raw, ss.design_matrix(self.raw, self.pers, WB.FEATURES, c), c.kind, 0, WB.make_model,
                        fold_log=log)
        self.assertEqual(sorted(f["test_subject"] for f in log), sorted(self.raw.subject.unique()))
        for f in log:
            self.assertNotIn(f["test_subject"], f["train_subjects"])
            self.assertEqual(len(f["train_subjects"]), self.raw.subject.nunique() - 1)

    def test_matched_evaluation_windows(self):
        hashes = []
        for name in ("rf_universal", "rf_universal_time", "rf_time_only"):
            c = ss.CFG[name]
            p = ss.loso_predict(self.raw, ss.design_matrix(self.raw, self.pers, WB.FEATURES, c), c.kind, 1,
                                WB.make_model)
            per = ss.score_subjects(WB, self.raw, p, name)
            hashes.append(per.set_index("subject")[["window_hash", "n_windows"]])
            self.assertTrue((per.n_windows == (~self.raw.calib).groupby(self.raw.subject).sum()
                             .loc[per.subject].values).all())
        for h in hashes[1:]:
            pd.testing.assert_frame_equal(h, hashes[0])


class TimeFeatureExclusion(unittest.TestCase):
    def test_assertion_rejects_time_s(self):
        with self.assertRaises(AssertionError):
            checks.assert_no_time_feature(["hr_mean", "time_s"])
        with self.assertRaises(AssertionError):
            checks.assert_no_time_feature(["t_start_s"])

    def test_harness_refuses_spec_with_elapsed_time(self):
        spec = SpecX(key="x", display="x", model="rf_paper", features=PAPER_FEATURES + ["time_s"],
                     fit=lambda *a: None, score=lambda *a: None, grid=[{}], role="paper_reference")
        df = pd.DataFrame({"scored": [True], "subject": ["S2"]})
        with self.assertRaisesRegex(AssertionError, "LEAKAGE: forbidden time"):
            run_loso_ext(df, spec)

    def test_candidate_harness_specs_have_no_time(self):
        for m, s in detector_specs().items():
            checks.assert_no_time_feature(s.features)
            self.assertNotIn("time_s", s.features, m)

    def test_harness_hyperparameters_match_baseline(self):
        hp = verify_hyperparameters()                                  # asserts internally
        self.assertEqual(hp["rf"]["n_estimators"], 200)
        self.assertEqual(hp["xgb"]["max_depth"], 4)


class Threads(unittest.TestCase):
    """Regression for the seed-42 discrepancy: XGBoost 3.2 results depend on the thread count."""

    def test_thread_cap_guard(self):
        import os
        old = os.environ.get("OMP_NUM_THREADS")
        os.environ["OMP_NUM_THREADS"] = "1"
        try:
            with self.assertRaises(AssertionError):
                rc.assert_no_thread_cap()
        finally:
            if old is None:
                del os.environ["OMP_NUM_THREADS"]
            else:
                os.environ["OMP_NUM_THREADS"] = old
        rc.assert_no_thread_cap()

    def test_threads_pinned(self):
        from src.harness15 import xgb_paper_params
        self.assertEqual(ss.model_threads("xgb"), 12)
        self.assertEqual(ss.model_threads("rf"), 1)
        self.assertEqual(xgb_paper_params()["n_jobs"], 12)


class Aggregation(unittest.TestCase):
    def _long(self):
        rng = np.random.default_rng(3)
        rows = []
        for m in ("rf_universal", "xgb_personal"):
            for s in ss.SEEDS:
                for subj in ("S2", "S3", "S4"):
                    rows.append({"group": "main", "method": m, "seed": s, "subject": subj, "order_group": "x",
                                 "n_windows": 10, "f1": rng.uniform(), "accuracy": rng.uniform()})
        return pd.DataFrame(rows)

    def test_per_seed_and_summary_use_sample_sd(self):
        L = self._long()
        ps = ss.per_seed_table(L)
        g = L[(L.method == "rf_universal") & (L.seed == 0)].f1.values
        r = ps[(ps.method == "rf_universal") & (ps.seed == 0)].iloc[0]
        self.assertAlmostEqual(r.f1_mean, g.mean(), places=14)
        self.assertAlmostEqual(r.f1_subject_sd, np.std(g, ddof=1), places=14)
        self.assertNotAlmostEqual(r.f1_subject_sd, np.std(g, ddof=0), places=6)
        sm = ss.summary_table(ps).set_index("method")
        means = ps[ps.method == "rf_universal"].f1_mean.values
        self.assertEqual(sm.loc["rf_universal", "n_seeds"], 10)
        self.assertAlmostEqual(sm.loc["rf_universal", "f1_mean_over_seeds"], means.mean(), places=14)
        self.assertAlmostEqual(sm.loc["rf_universal", "f1_sd_across_seeds"], np.std(means, ddof=1), places=14)
        self.assertAlmostEqual(sm.loc["rf_universal", "f1_subject_sd_mean_over_seeds"],
                               ps[ps.method == "rf_universal"].f1_subject_sd.mean(), places=14)
        self.assertTrue(sm.loc["rf_universal", "latex"].startswith("$") and "\\pm" in sm.loc["rf_universal", "latex"])

    def test_reference_rows_never_report_zero_across_seed_sd(self):
        ref = pd.DataFrame({"method": ["rule_universal"] * 3, "run_type": ["deterministic_reference"] * 3,
                            "f1": [0.5, 0.6, 0.7], "accuracy": [0.6, 0.7, 0.8]})
        r = ss.reference_summary_rows(ref).iloc[0]
        self.assertTrue(np.isnan(r.f1_sd_across_seeds) and np.isnan(r.n_seeds))
        self.assertAlmostEqual(r.f1_subject_sd_mean_over_seeds, 0.1, places=14)

    def test_wide_matches_long(self):
        L = self._long()
        W = ss.wide_table(L, {"S2": "a", "S3": "a", "S4": "b"}).set_index(["method", "subject"])
        for (m, subj), g in L.groupby(["method", "subject"]):
            v = g.sort_values("seed").f1.values
            np.testing.assert_allclose(W.loc[(m, subj), [f"seed_{s}" for s in ss.SEEDS]].values.astype(float), v,
                                       rtol=0, atol=0)
            self.assertAlmostEqual(W.loc[(m, subj), "sd"], np.std(v, ddof=1), places=14)


class Statistics(unittest.TestCase):
    def test_wilcoxon_helper_reproduces_published_tests(self):
        pub = pd.read_csv(rc.BASELINE_OUT / "per_subject_binary.csv")
        pw = pd.read_csv(rc.BASELINE_OUT / "wilcoxon_binary.csv")
        piv = pub.pivot(index="subject", columns="method", values="f1")
        rows = [rc.wilcoxon_pair(piv[f"{k}_personal"], piv[f"{k}_universal"]) for k in ("rule", "rf", "xgb")]
        holm = rc.holm([r["p_raw"] for r in rows])
        for r, h, (_, p) in zip(rows, holm, pw.iterrows()):
            self.assertAlmostEqual(r["p_raw"], p.p_raw, places=12)
            self.assertAlmostEqual(r["W"], p.W, places=12)
            self.assertAlmostEqual(h, p.p_holm, places=12)
            self.assertEqual(r["scipy_method"], p.scipy_method)

    def test_holm_equals_harness_holm(self):
        p = np.random.default_rng(1).uniform(size=8)
        np.testing.assert_allclose(rc.holm(p), ev.holm(list(p)), rtol=0, atol=1e-15)

    def test_degenerate_wilcoxon(self):
        a = pd.Series([0.5] * 15, index=[f"S{i}" for i in range(2, 17)])
        r = rc.wilcoxon_pair(a, a.copy())
        self.assertEqual(r["p_raw"], 1.0)
        self.assertTrue(np.isnan(r["W"]))


@local_artifacts("results/reviewer_runs/_partial/seed42_check.json")
class Artifacts(unittest.TestCase):
    def test_seed42_reproduction(self):
        chk = rc.PARTIAL / "seed42_check.json"
        if not chk.exists():
            self.skipTest("seed-42 checkpoint not run yet")
        r = json.loads(chk.read_text())
        self.assertTrue(r["passed"])
        self.assertEqual(sum(r["prediction_mismatches"].values()), 0)
        pub = pd.read_csv(rc.BASELINE_OUT / "per_subject_binary.csv")
        for m in ss.MAIN:
            per = pd.read_csv(ss.partial_path(m, ss.REF_SEED)).merge(pub, on=["method", "subject"],
                                                                     suffixes=("", "_pub"))
            self.assertEqual(len(per), 15)
            self.assertTrue((per.n_windows == per.n_windows_pub).all())
            self.assertEqual(float((per.f1 - per.f1_pub).abs().max()), 0.0)
            self.assertEqual(float((per.accuracy - per.accuracy_pub).abs().max()), 0.0)

    def test_expected_record_counts(self):
        missing = [f for f in ss.EXPECTED_ROWS if not (rc.OUT / f).exists()]
        if missing:
            self.skipTest(f"seed-study outputs not merged yet: {missing}")
        for f, n in ss.EXPECTED_ROWS.items():
            self.assertEqual(len(pd.read_csv(rc.OUT / f)), n, f)
        s = pd.read_csv(rc.OUT / "seeds_summary_binary.csv").run_type.value_counts().to_dict()
        self.assertEqual(s, {"ten_seed": 10, "published_seed42_reference": 4, "deterministic_reference": 2})

    def test_harness15_counts(self):
        f = {"harness15_per_subject_binary.csv": 180, "harness15_summary_binary.csv": 12,
             "harness15_wilcoxon_binary.csv": 6}
        if not all((rc.OUT / k).exists() for k in f):
            self.skipTest("harness15 not run yet")
        for k, n in f.items():
            self.assertEqual(len(pd.read_csv(rc.OUT / k)), n, k)
        acc = pd.read_csv(rc.OUT / "harness15_window_accounting.csv")
        self.assertNotIn("t_start_s", acc.columns)                    # aggregate counts only


if __name__ == "__main__":
    unittest.main()
