"""
Tests for reviewer runs round 2 (src/round2_variants.py, src/round2_report.py).

Run from software/ml-models/wesad_edge_model:
    ..\\..\\..\\.venv\\Scripts\\python -m unittest tests.test_round2 -v

Transform/leakage tests use the real feature cache (read-only) or a small synthetic fixture; artifact tests read
results/reviewer_runs/round2/ and are skipped (not failed) while those outputs do not exist yet.
"""

import json
import statistics
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from src import reviewer_common as rc
from src import round2_report as rr
from src import round2_variants as rv
from tests.prerequisites import local_artifacts

WB = rc.import_baseline()


def fixture(n_subj: int = 4, n_win: int = 40, seed: int = 0) -> pd.DataFrame:
    """Baseline-format table: baseline (first 5 calib), stress, amusement; subject-specific scale; some NaN HR."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n_subj):
        s = f"S{i + 2}"
        for k in range(n_win):
            lab = 1 if k < 14 else (2 if k < 27 else 3)
            r = {"subject": s, "t_start_s": 15.0 * k + 30.0, "label": lab, "calib": bool(k < 5), "ppg_quality": 1.0}
            for j, f in enumerate(WB.FEATURES):
                r[f] = rng.normal(loc=(1.5 if lab == 2 else 0.0) * (j % 3) + i, scale=1.0 + 0.7 * i)
            rows.append(r)
    df = pd.DataFrame(rows)
    df.loc[df.index % 17 == 3, "hr_mean"] = np.nan
    return df


ONSET = {f"S{i + 2}": 30.0 for i in range(6)}


def fdata(df=None) -> rv.Data:
    return rv.Data(raw=fixture() if df is None else df, onset=ONSET)


def perturbed(df: pd.DataFrame, h: str, rows: str, a: float = 3.0, b: float = 7.0) -> pd.DataFrame:
    d = df.copy()
    m = d.subject == h
    m &= {"all": True, "noncalib": ~d.calib, "calib": d.calib}[rows]
    d.loc[m, WB.FEATURES] = d.loc[m, WB.FEATURES] * a + b
    return d


@local_artifacts("../wesad_baseline/out/features.csv", "results/metrics/stepc_condition_order.csv",
                 "results/reviewer_runs/harness15_window_accounting.csv")
class RealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.D = rv.Data()

    def test_generic_personalise_equals_published(self):
        Z = rv.personalise_with_floor(self.D, {s: 0.1 * self.D.stats[s]["w"] for s in self.D.subjects})
        self.assertTrue(np.array_equal(Z, WB.personalise(self.D.raw)[WB.FEATURES].to_numpy(float), equal_nan=True))

    def test_v1_floor_is_training_only_median(self):
        for h in self.D.subjects:
            st = rv.fold_statistics(self.D, "V1", "cal_in", h)
            others = [s for s in self.D.subjects if s != h]
            self.assertNotIn(h, st["stat_subjects"])
            exp = 0.1 * np.median(np.vstack([self.D.stats[s]["w"] for s in others]), axis=0)
            self.assertTrue(np.array_equal(st["floor"], exp))

    def test_feature_columns_restricted(self):
        self.assertEqual(self.D.F, list(WB.FEATURES))
        self.assertEqual(len(self.D.F), 14)
        self.assertFalse(set(self.D.F) & rv.FORBIDDEN)
        self.assertFalse(any("time" in f for f in self.D.F))

    def test_strict_overlap_mask(self):
        D = self.D
        self.assertEqual(int((D.overlap & ~D.calib).sum()), 50)
        self.assertEqual(int(rv.score_mask(D, "strict").sum()), 1756)
        self.assertEqual(int(rv.score_mask(D, "cal_in").sum()), 1806)
        for h in D.subjects:
            tr = rv.train_mask(D, "strict", h)
            self.assertFalse((tr & (D.overlap | D.calib)).any())

    def test_shared_universal_identity(self):
        for v, (policy, _, _) in rv.VARIANTS.items():
            ref = {"cal_in": "V0", "cal_out": "V2", "strict": "V3_strict"}[policy]
            for d in ("rule_universal", "rf_universal", "xgb_universal"):
                self.assertEqual(rv.detector_key(v, d, "binary", 0), rv.detector_key(ref, d, "binary", 0))
            for h in self.D.subjects[:2]:
                self.assertTrue(np.array_equal(rv.train_mask(self.D, policy, h),
                                               rv.train_mask(self.D, rv.VARIANTS[ref][0], h)))
        self.assertIs(rv.apply_transform(self.D, "raw", {}), self.D.X)

    def test_piece_and_logical_counts(self):
        keys = rv.all_keys()
        self.assertEqual(len(keys), 276 + 6 + 88)
        self.assertEqual(len(set(keys)), len(keys))
        ml = [k for k in keys if k.task == "binary" and k.kind != "rule" and k.policy != "strict"]
        self.assertEqual(sorted({k.seed for k in ml}), sorted(rv.ALL_SEEDS))
        # logical registered rows = 8 x 4 x 11 x 15 + 8 x 2 x 15
        self.assertEqual(len(rv.REGISTERED) * (4 * 11 + 2) * 15, 5520)


class Leakage(unittest.TestCase):
    def setUp(self):
        self.df = fixture()
        self.D = fdata(self.df)
        self.h = "S3"

    def _train_rows_equal(self, Z1, Z2, h):
        m = self.D.subj != h
        return np.array_equal(Z1[m], Z2[m], equal_nan=True)

    def test_heldout_never_changes_population_statistics(self):
        for tf, rows in (("V1", "all"), ("V4a", "noncalib"), ("V4a", "calib"), ("V4b", "all"), ("V5", "all")):
            for policy in ("cal_in", "cal_out"):
                D2 = fdata(perturbed(self.df, self.h, rows))
                s1, s2 = (rv.fold_statistics(D, tf, policy, self.h) for D in (self.D, D2))
                for k in ("floor", "scale", "center"):
                    if k in s1:
                        self.assertTrue(np.array_equal(s1[k], s2[k]), (tf, policy, rows, k))
                Z1, Z2 = (rv.apply_transform(D, tf, s) for D, s in ((self.D, s1), (D2, s2)))
                self.assertTrue(self._train_rows_equal(Z1, Z2, self.h), (tf, policy, rows))

    def test_v4a_uses_only_heldout_calibration_mean(self):
        D2 = fdata(perturbed(self.df, self.h, "noncalib"))
        st = rv.fold_statistics(self.D, "V4a", "cal_in", self.h)
        Z1, Z2 = rv.apply_transform(self.D, "V4a", st), rv.apply_transform(D2, "V4a", st)
        cal = (self.D.subj == self.h) & self.D.calib
        self.assertTrue(np.array_equal(Z1[cal], Z2[cal], equal_nan=True))       # calib rows: same calib mean
        mu = np.nanmean(self.D.X[cal], axis=0)
        self.assertTrue(np.allclose(self.D.stats[self.h]["mu"], mu))

    def test_v4b_v5_identical_map_for_all_subjects(self):
        for tf in ("V4b", "V5"):
            st = rv.fold_statistics(self.D, tf, "cal_in", self.h)
            Z = rv.apply_transform(self.D, tf, st)
            self.assertTrue(np.allclose(Z, (self.D.X - st["center"]) / st["scale"], equal_nan=True))
            self.assertTrue((st["scale"] > 0).all())

    def test_negative_fold_statistics_leak_detected(self):
        h, D = self.h, self.D
        st = rv.fold_statistics(D, "V1", "cal_in", h)
        leak = dict(st, floor=0.1 * np.median(np.vstack([D.stats[s]["w"] for s in D.subjects]), axis=0))
        self.assertFalse(np.array_equal(leak["floor"], st["floor"]))
        with self.assertRaises(AssertionError):
            rv.assert_fold_stats(D, "V1", "cal_in", h, leak)
        with self.assertRaises(AssertionError):
            rv.assert_fold_stats(D, "V1", "cal_in", h, dict(st, stat_subjects=D.subjects))
        st = rv.fold_statistics(D, "V4b", "cal_in", h)
        leak = dict(st, center=np.nanmean(np.vstack([D.stats[s]["mu"] for s in D.subjects]), axis=0))
        with self.assertRaises(AssertionError):
            rv.assert_fold_stats(D, "V4b", "cal_in", h, leak)
        st = rv.fold_statistics(D, "V5", "cal_out", h)
        leak = dict(st, center=np.nanmean(D.X, axis=0))                         # pooled incl. held-out rows
        with self.assertRaises(AssertionError):
            rv.assert_fold_stats(D, "V5", "cal_out", h, leak)
        rv.assert_fold_stats(D, "V5", "cal_out", h, st)                         # the correct one passes

    def test_negative_training_rows_leak_detected(self):
        h, D = self.h, self.D
        with self.assertRaises(AssertionError):
            rv.assert_training_rows(D, "cal_out", h, rv.train_mask(D, "cal_out", h) | (D.subj == h))
        with self.assertRaises(AssertionError):
            rv.assert_training_rows(D, "cal_out", h, rv.train_mask(D, "cal_in", h))     # calib rows present
        with self.assertRaises(AssertionError):
            rv.assert_training_rows(D, "strict", h, rv.train_mask(D, "cal_out", h))     # overlap rows present
        for p in ("cal_in", "cal_out", "strict"):
            rv.assert_training_rows(D, p, h, rv.train_mask(D, p, h))

    def test_cal_out_rule_fitting_rows(self):
        seen = []
        orig = WB.fit_threshold

        def spy(x, y):
            seen.append(len(x))
            return orig(x, y)
        with mock.patch.object(WB, "fit_threshold", side_effect=spy):
            rv.run_loso(self.D, rv.Key("binary", "cal_out", "V1", "rule", -1))
        self.assertEqual(seen, [int(rv.train_mask(self.D, "cal_out", h).sum()) for h in self.D.subjects])
        self.assertTrue(all(n < int((self.D.subj != h).sum()) for n, h in zip(seen, self.D.subjects)))

    def test_cal_out_classifier_rows(self):
        seen, orig = [], WB.make_model

        def mm(kind, n):
            m = orig(kind, n)
            f = m.fit

            def fit(X, y):
                seen.append(len(X))
                return f(X, y)
            m.fit = fit
            return m
        with mock.patch.object(WB, "make_model", side_effect=mm):
            rv.run_loso(self.D, rv.Key("binary", "cal_out", "V0", "rf", 0))
        self.assertEqual(seen, [int(rv.train_mask(self.D, "cal_out", h).sum()) for h in self.D.subjects])

    def test_imputation_uses_training_rows_only(self):
        D, h = self.D, self.h
        tr, te = rv.train_mask(D, "cal_out", h), D.subj == h
        Z = D.X.copy()
        Xtr1, Xte1 = rv.fill_from_train(Z, tr, te, D.F)
        Z2 = Z.copy()
        Z2[~tr & ~te] = 1e6                                                       # non-training rows changed
        Z2[te & ~np.isnan(Z[:, 0])] *= 5
        Xtr2, Xte2 = rv.fill_from_train(Z2, tr, te, D.F)
        self.assertTrue(np.array_equal(Xtr1, Xtr2))
        med = np.nanmedian(Z[tr], axis=0)
        nan_te = np.isnan(Z[te])
        self.assertTrue(np.allclose(Xte1[nan_te], np.broadcast_to(med, nan_te.shape)[nan_te]))
        self.assertTrue(np.allclose(Xte2[nan_te], np.broadcast_to(med, nan_te.shape)[nan_te]))

    def test_missing_hr_never_alerts(self):
        res = rv.run_loso(self.D, rv.Key("binary", "cal_in", "V1", "rule", -1))
        nan_hr = np.isnan(self.D.X[:, self.D.F.index("hr_mean")])
        self.assertTrue(nan_hr.any())
        self.assertTrue((res["preds"][nan_hr] == 0).all())

    def test_engine_mirrors_unmodified_baseline_on_fixture(self):
        methods, preds, _, imp = WB.loso(self.D.raw, WB.personalise(self.D.raw), "binary")
        for m in methods:
            r = rv.run_loso(self.D, rv.detector_key("V0", m, "binary", 42))
            self.assertTrue(np.array_equal(r["preds"], preds[m]), m)
            if m.startswith("rf"):
                vt = m.split("_")[1]
                got = np.array([r["importances"][h] for h in self.D.subjects])
                self.assertTrue(np.array_equal(got, imp[[f"{h}_{vt}" for h in self.D.subjects]].T.values))


class Checkpoints(unittest.TestCase):
    def test_reuse_only_complete_matching_pieces(self):
        D = fdata()
        key = rv.Key("binary", "cal_in", "V1", "rule", -1)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rv, "PIECES", Path(tmp)):
            res = rv.run_loso(D, key)
            rv.write_piece(D, key, res, 0.0)
            self.assertIsNotNone(rv.load_piece(D, key))
            p = rv.piece_path(key)
            good = json.loads(p.read_text())
            for mut in ({"status": "running"}, {"config_fp": "x"}, {"impl_fp": "old"}, {"input_fp": "x"},
                        {"preds": good["preds"][:-1]}, {"folds": good["folds"][:-1]}):
                p.write_text(json.dumps({**good, **mut}))
                self.assertIsNone(rv.load_piece(D, key), mut)
            p.write_text("{truncated")
            self.assertIsNone(rv.load_piece(D, key))
            p.write_text(json.dumps(good))
            D2 = fdata(perturbed(fixture(), "S2", "all"))                         # different input fingerprint
            self.assertIsNone(rv.load_piece(D2, key))
            self.assertIsNotNone(rv.load_piece(D, key))
            self.assertFalse(list(Path(tmp).glob("*.tmp")))


class Aggregation(unittest.TestCase):
    def _long(self):
        rng = np.random.default_rng(1)
        rows = []
        for d in ("rule_personal", "rf_personal"):
            for s in rr.seeds_for(d):
                for i in range(15):
                    rows.append({"variant": "V0", "variant_group": "registered", "detector": d,
                                 "run_type": rr.run_type(d, s), "seed": s, "subject": f"S{i + 2}",
                                 "f1": rng.uniform(), "accuracy": rng.uniform()})
        L = pd.DataFrame(rows)
        L["seed"] = L.seed.astype("Int64")
        return L

    def test_sample_sd_and_seed_separation(self):
        L = self._long()
        ps = rr.per_seed_table(L)
        for _, r in ps.iterrows():
            g = L[(L.detector == r.detector) & (L.seed.fillna(-1) == (-1 if pd.isna(r.seed) else r.seed))]
            self.assertAlmostEqual(r.f1_within_seed_subject_sd, statistics.stdev(g.f1), places=14)
        S = rr.summary_table(ps)
        t = S[(S.detector == "rf_personal") & (S.run_type == "ten_seed")].iloc[0]
        rob = ps[(ps.detector == "rf_personal") & (ps.run_type == "robustness")]
        self.assertEqual(len(rob), 10)
        self.assertAlmostEqual(t.f1_sd_across_seeds, statistics.stdev(rob.f1_mean), places=14)
        self.assertTrue(S[S.run_type != "ten_seed"].f1_sd_across_seeds.isna().all())

    def test_wilcoxon_units_are_subjects(self):
        L = self._long()
        v = rr.subject_values(L, "V0", "rf_personal", "ten_seed")
        self.assertEqual(len(v), 15)
        g = L[(L.detector == "rf_personal") & (L.run_type == "robustness")]
        self.assertAlmostEqual(v["S2"], g[g.subject == "S2"].f1.mean(), places=14)
        self.assertEqual(len(rr.subject_values(L, "V0", "rule_personal", "ten_seed")), 15)

    def test_registered_families(self):
        fam = rr.families()
        n = sum(len(p) for _, _, p, _ in fam)
        self.assertEqual(n, 87)
        sizes = {t: sorted({len(p) for _, tt, p, _ in fam if tt == t}) for _, t, _, _ in fam}
        self.assertEqual(sizes["A_personal_vs_universal"], [3])
        self.assertEqual(sizes["B_vs_V0_personal"], [7])


@local_artifacts("results/reviewer_runs/round2/_partial/seed42_check.json")
class Artifacts(unittest.TestCase):
    def test_seed42_check_passed(self):
        p = rv.PARTIAL / "seed42_check.json"
        if not p.exists():
            self.skipTest("seed-42 check not run yet")
        r = json.loads(p.read_text())
        self.assertTrue(r["passed"])
        self.assertEqual(r["impl_fp"], rv.IMPL_FP, "engine changed after the seed-42 check; re-run --check-seed42")

    def test_round1_crosscheck_passed(self):
        p = rv.PARTIAL / "round1_crosscheck.json"
        if not p.exists():
            self.skipTest("full run not done yet")
        self.assertTrue(json.loads(p.read_text())["passed"])

    def test_outputs_verify(self):
        if not all((rv.OUT / f).exists() for f in rr.EXPECTED_ROWS):
            self.skipTest("round 2 outputs not built yet")
        self.assertTrue(rr.verify()["all_ok"])


if __name__ == "__main__":
    unittest.main()
