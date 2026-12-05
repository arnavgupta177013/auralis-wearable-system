"""
Reviewer run, Part 1: the causal classification harness at the main pipeline's window grid (60 s windows, 15 s
stride, start times 0, 15, 30, ... s). Design: NOTES.md, "Reviewer runs — pre-registration".

Run from software/ml-models/wesad_edge_model:
    ..\\..\\..\\.venv\\Scripts\\python -m src.harness15 --data "C:\\datasets\\WESAD"

Steps
  1.1  subset-vs-recompute check: features_w60.csv restricted to the 15 s grid vs the causal pipeline recomputed with
       a 15 s stride (subjects S2, S3, S17; in memory, nothing written to results/metrics)
  1.2  window accounting vs ../wesad_baseline/out/features.csv (aggregate counts only)
  1.3  six detectors through src.runner.run_loso_ext (unchanged harness, all leakage assertions), two decision rules:
         A_main_pipeline     rules: wesad_baseline.fit_threshold on training rows, missing HR -> no alert;
                             RF/XGB: probability > 0.5
         B_harness_inner_f1  harness OP1 (max F1 on pooled inner out-of-fold scores)
  1.4  per-subject metrics, mean / sample SD, Wilcoxon personal vs universal, Holm across 3 pairs per decision rule
Reads only; writes results/reviewer_runs/harness15_*.csv.
"""

import argparse
import functools
import json
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import reviewer_common as rc

import numpy as np
import pandas as pd
from joblib import Parallel, delayed
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from xgboost import XGBClassifier

from src import checks
from src import evaluate as ev
from src import feature_spec as fs
from src import preprocessing as pp
from src.paper_reconcile import per_subject, pooled
from src.runner import run_loso_ext
from src.small_models import PAPER_FEATURES, SpecX, _estimator, hr_spec, paper_rf_spec
from src.train import load_windows, prepare

WIN, STEP = 60, 15
CHECK_SUBJECTS = ("S2", "S3", "S17")            # pre-registered: first two and last subject in numeric order
TOL = 1e-12
DETECTORS = ["rule_universal", "rule_personal", "rf_universal", "rf_personal", "xgb_universal", "xgb_personal"]
RULES = {"A": "A_main_pipeline", "B": "B_harness_inner_f1"}
BASE_TO_CAUSAL = {"scl_std": "eda_std", "scl_slope": "eda_slope"}


# ----------------------------------------------------------------------------- data
def load_n15() -> pd.DataFrame:
    n60 = load_windows(WIN)
    n15 = n60[(n60.t_start_s % STEP) == 0].copy()
    pp.assert_calibration_never_scored(n15)
    return n15


def verify_subset_equivalence(data_root: Path, subjects=CHECK_SUBJECTS) -> pd.DataFrame:
    """Recompute the causal features with a 15 s stride (same code, make_windows step_s=15) and compare with the
    5 s cache restricted to the 15 s grid. Returns one row per subject."""
    from src import features as F
    n60 = pd.read_csv(METRICS_W60)
    orig = pp.make_windows
    rows = []
    for name, pkl in pp.find_subjects(data_root):
        if name not in subjects:
            continue
        streams = pp.preprocess(pp.load_subject(pkl))
        pp.make_windows = functools.partial(orig, step_s=STEP)        # in-process only; module file untouched
        try:
            rec, _ = F.subject_windows(name, streams, WIN)
        finally:
            pp.make_windows = orig
        sub = n60[(n60.subject == name) & ((n60.t_start_s % STEP) == 0)].reset_index(drop=True)
        rec = rec.reset_index(drop=True)
        same_set = (len(rec) == len(sub)) and np.array_equal(rec.t_start_s.values, sub.t_start_s.values)
        assert list(rec.columns) == list(sub.columns), f"{name}: column mismatch"
        m = sub.merge(rec, on=["subject", "t_start_s"], suffixes=("_cache", "_recomp"))
        max_diff, nan_mismatch, bool_mismatch = 0.0, 0, 0
        for c in sub.columns:
            if c in ("subject", "t_start_s"):
                continue
            a, b = m[f"{c}_cache"], m[f"{c}_recomp"]
            if a.dtype == bool or b.dtype == bool:
                bool_mismatch += int((a.astype(bool) != b.astype(bool)).sum())
                continue
            a, b = a.astype(float).values, b.astype(float).values
            nan_mismatch += int((np.isnan(a) != np.isnan(b)).sum())
            ok = ~np.isnan(a) & ~np.isnan(b)
            if ok.any():
                max_diff = max(max_diff, float(np.abs(a[ok] - b[ok]).max()))
        rows.append({"subject": name, "n_windows_cache_subset": len(sub), "n_windows_recomputed": len(rec),
                     "n_matched": len(m), "same_window_set": bool(same_set), "max_abs_feature_diff": max_diff,
                     "nan_pattern_mismatches": nan_mismatch, "flag_mismatches": bool_mismatch,
                     "n_scored_cache": int(sub.scored.sum()), "n_scored_recomputed": int(rec.scored.sum()),
                     "equivalent": bool(same_set and max_diff <= TOL and nan_mismatch == 0 and bool_mismatch == 0)})
        print(f"  {name}: {rows[-1]}", flush=True)
    out = pd.DataFrame(rows)
    assert len(out) == len(subjects), "not every check subject was found"
    assert out.equivalent.all(), "STOP: subsetting the 5 s cache is NOT equivalent to recomputing at 15 s"
    return out


METRICS_W60 = rc.METRICS / f"features_w{WIN}.csv"


# ----------------------------------------------------------------------------- window accounting
def window_accounting(n15: pd.DataFrame, base: pd.DataFrame) -> pd.DataFrame:
    """Aggregate counts only (no timestamps, no window-level values)."""
    key = ["subject", "t_start_s"]
    b = base[key + ["label", "calib", "hr_mean"] + list(BASE_TO_CAUSAL)].copy()
    b["t_end_s"] = b.t_start_s + WIN
    n = n15.copy()
    assert np.allclose(n.t_end_s - n.t_start_s, WIN)
    m = b.merge(n[key + ["t_end_s", "label", "calib", "in_calib_period", "scored", "hr_mean"]],
                on=key, how="outer", suffixes=("_base", "_causal"), indicator=True)
    both = m[m._merge == "both"]
    assert np.allclose(both.t_end_s_base, both.t_end_s_causal), "window end times differ on shared windows"
    base_scored = m._merge.isin(["both", "left_only"]) & ~m.calib_base.fillna(True).astype(bool)
    causal_scored = m._merge.isin(["both", "right_only"]) & m.scored.fillna(False).astype(bool)
    feats_b = list(rc.import_baseline().FEATURES)
    base_nan_any = base[feats_b].isna().any(axis=1)
    n_nan_any = n15[PAPER_FEATURES].isna().any(axis=1)

    def per_subj(mask_df, mask):
        c = mask_df[mask].groupby("subject").size().reindex(sorted(n15.subject.unique(), key=rc.subj_key),
                                                             fill_value=0)
        return int(c.min()), int(c.max())

    rows = []

    def add(category, mask, note, frame=m):
        lo, hi = per_subj(frame, mask)
        rows.append({"category": category, "n_windows": int(mask.sum()), "per_subject_min": lo,
                     "per_subject_max": hi, "note": note})

    add("eligible_baseline", m._merge.isin(["both", "left_only"]),
        "baseline features.csv: 60 s windows, 15 s stride, purity >= 0.90, labels 1/2/3")
    add("eligible_causal", m._merge.isin(["both", "right_only"]),
        "features_w60.csv restricted to t_start_s % 15 == 0 (same purity / label rule)")
    add("eligible_both", m._merge == "both", "matched on subject + window start; end = start + 60 s in both")
    add("eligible_only_baseline", m._merge == "left_only", "")
    add("eligible_only_causal", m._merge == "right_only", "")
    add("label_disagreement_shared", (m._merge == "both") & (m.label_base != m.label_causal),
        "must be 0; binary label = (label == 2)")
    add("calibration_baseline_definition", m.calib_base.fillna(False).astype(bool),
        "baseline calib: label 1 and t_start <= first baseline WINDOW start + 300 - 60 s; never scored by baseline")
    add("calibration_causal_fully_inside", m.calib_causal.fillna(False).astype(bool),
        "harness calib: fully inside first 300 s after the first baseline SAMPLE; personal mean/SD only")
    add("excluded_causal_overlap_calibration", m.in_calib_period.fillna(False).astype(bool),
        "harness: any overlap with the calibration period -> never trained on or scored")
    add("scored_baseline", base_scored, "baseline scoring set (~calib)")
    add("scored_causal", causal_scored, "harness scoring set (= training population of the other subjects)")
    add("scored_both", base_scored & causal_scored, "")
    add("scored_only_baseline_overlap_calibration",
        base_scored & m.in_calib_period.fillna(False).astype(bool),
        "baseline scores these although they partly overlap the first 5 min of baseline (known difference 2)")
    add("scored_only_baseline_other", base_scored & ~causal_scored & ~m.in_calib_period.fillna(False).astype(bool),
        "must be 0")
    add("scored_only_causal", causal_scored & ~base_scored, "")
    add("baseline_calib_not_inside_causal_period",
        m.calib_base.fillna(False).astype(bool) & ~m.calib_causal.fillna(False).astype(bool),
        "baseline calibration windows that are not fully inside the harness calibration period")
    rows.append({"category": "training_rows_baseline_total", "n_windows": int(len(base)), "per_subject_min": np.nan,
                 "per_subject_max": np.nan,
                 "note": "baseline trains on ALL windows of the 14 training subjects incl. calibration windows"})
    rows.append({"category": "training_rows_causal_total", "n_windows": int(n15.scored.sum()),
                 "per_subject_min": np.nan, "per_subject_max": np.nan,
                 "note": "harness trains on scored windows of the 14 training subjects only"})
    bs = base[~base.calib]
    ns = n15[n15.scored]
    for nm, frame, mask, note in (
            ("nan_hr_mean_scored_baseline", bs, bs.hr_mean.isna(), "filled with training median (RF/XGB); rule: no alert"),
            ("nan_hr_mean_scored_causal", ns, ns.hr_mean.isna(),
             "filled with training median (all B detectors); rule A: no alert"),
            ("nan_any_feature_scored_baseline", bs, base_nan_any[bs.index], "kept, median-filled; not excluded"),
            ("nan_any_feature_scored_causal", ns, n_nan_any[ns.index], "kept, median-filled; not excluded")):
        lo, hi = per_subj(frame, mask)
        rows.append({"category": nm, "n_windows": int(mask.sum()), "per_subject_min": lo, "per_subject_max": hi,
                     "note": note})
    out = pd.DataFrame(rows)
    g = out.set_index("category").n_windows
    assert g["label_disagreement_shared"] == 0, "STOP: pipelines disagree on labels of shared windows"
    assert g["scored_only_baseline_other"] == 0
    return out


# ----------------------------------------------------------------------------- detector specs
def xgb_paper_params() -> dict:
    """Exactly wesad_baseline.make_model('xgb', 2), with the published 12 threads pinned (XGBoost 3.2 results depend
    on the thread count; see reviewer_common.XGB_THREADS)."""
    wb = rc.import_baseline()
    p = {k: v for k, v in wb.make_model("xgb", 2).get_params().items() if v is not None}
    p.pop("missing", None)                         # NaN default; the imputer fills before the model
    p["n_jobs"] = rc.XGB_THREADS
    return p


def xgb_paper_spec(scheme: str, features: list) -> SpecX:
    fs.assert_spec_order(features)
    params = xgb_paper_params()

    def fit(X, y, _params):
        return Pipeline([("impute", SimpleImputer(strategy="median")),
                         ("model", XGBClassifier(**params))]).fit(X[features].values, y)

    def score(fitted, X):
        return fitted.predict_proba(X[features].values)[:, 1]
    return SpecX(key=f"xgb_paper__{scheme}__{len(features)}f", display=f"XGB-200 (paper) {scheme}", model="xgb",
                 features=list(features), fit=fit, score=score, grid=[{}], personal=scheme.startswith("personal_z"),
                 candidate=False, order=901, role="paper_reference", floor="train",
                 meta={"scheme": scheme, "model_family": "xgb_paper"})


def detector_specs() -> dict:
    return {"rule_universal": hr_spec(False), "rule_personal": hr_spec(True, "train"),
            "rf_universal": paper_rf_spec("universal", PAPER_FEATURES),
            "rf_personal": paper_rf_spec("personal_z", PAPER_FEATURES, "train"),
            "xgb_universal": xgb_paper_spec("universal", PAPER_FEATURES),
            "xgb_personal": xgb_paper_spec("personal_z", PAPER_FEATURES)}


def verify_hyperparameters() -> dict:
    """Assert that the harness RF and the new XGB spec use the baseline's configuration (apart from n_jobs)."""
    wb = rc.import_baseline()
    rf_b = wb.make_model("rf", 2).get_params()
    rf_h = _estimator("rf_paper", {}, np.array([0, 1])).get_params()
    diff_rf = {k: (rf_b[k], rf_h[k]) for k in rf_b if rf_b[k] != rf_h[k]}
    assert set(diff_rf) == {"n_jobs"}, f"RF config differs from the baseline: {diff_rf}"
    assert (rf_h["n_estimators"], rf_h["max_depth"], rf_h["min_samples_leaf"], rf_h["class_weight"],
            rf_h["random_state"]) == (200, 8, 3, "balanced", 42)
    xb = wb.make_model("xgb", 2).get_params()
    xh = XGBClassifier(**xgb_paper_params()).get_params()
    diff_x = {k: (xb[k], xh[k]) for k in xb if not (xb[k] == xh[k] or (pd.isna(xb[k]) and pd.isna(xh[k])))}
    assert set(diff_x) <= {"n_jobs"}, f"XGB config differs from the baseline: {diff_x}"
    return {"rf": {k: rf_h[k] for k in ("n_estimators", "max_depth", "min_samples_leaf", "class_weight",
                                         "max_features", "random_state", "n_jobs")},
            "rf_diff_vs_baseline": {k: [str(a), str(b)] for k, (a, b) in diff_rf.items()},
            "xgb": {k: xh[k] for k in ("n_estimators", "max_depth", "learning_rate", "subsample", "colsample_bytree",
                                        "eval_metric", "random_state", "n_jobs", "tree_method", "scale_pos_weight")},
            "xgb_diff_vs_baseline": {k: [str(a), str(b)] for k, (a, b) in diff_x.items()}}


# ----------------------------------------------------------------------------- decision rule A for the rules
def rule_main_pipeline_preds(df_all: pd.DataFrame, personal: bool) -> pd.DataFrame:
    """wesad_baseline.fit_threshold on the fold's training rows (harness population and normalisation), missing HR
    -> no alert. Same LOSO folds and assertions as the harness."""
    wb = rc.import_baseline()
    spec = hr_spec(personal, "train")
    sc = df_all[df_all.scored]
    out = []
    for test_s in sorted(sc.subject.unique(), key=rc.subj_key):
        train, test = sc[sc.subject != test_s], sc[sc.subject == test_s]
        tr_s = set(train.subject)
        checks.assert_no_subject_overlap(tr_s, {test_s})
        checks.assert_no_calibration_rows(train, "training set")
        checks.assert_no_calibration_rows(test, "test set")
        X = prepare(df_all, pd.concat([train, test]), spec, tr_s)       # training-only floor (asserted)
        Xtr = X.loc[train.index]
        checks.assert_fitted_on_train_only(set(Xtr.subject), tr_s, {test_s}, "rule threshold (A)")
        t = wb.fit_threshold(Xtr.hr_mean.values, train.y.values)
        x = X.loc[test.index].hr_mean.values
        out.append(pd.DataFrame({"subject": test_s, "t_start_s": test.t_start_s.values,
                                 "pred_A": (np.nan_to_num(x, nan=-np.inf) >= t).astype(int), "thr_A": t}))
    return pd.concat(out, ignore_index=True)


def _run(df, spec):
    return run_loso_ext(df, spec)


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    args = ap.parse_args()
    t0 = time.time()
    rc.OUT.mkdir(parents=True, exist_ok=True)

    print("1.1 subset vs recompute (S2, S3, S17)", flush=True)
    eq = verify_subset_equivalence(Path(args.data))
    rc.atomic_write_csv(eq, rc.PARTIAL / "harness15_feature_equivalence.csv")

    print("1.2 window accounting", flush=True)
    n15 = load_n15()
    base = pd.read_csv(rc.BASELINE_OUT / "features.csv").reset_index(drop=True)
    acc = window_accounting(n15, base)
    acc.insert(0, "step_s", STEP); acc.insert(0, "window_s", WIN)
    rc.atomic_write_csv(acc, rc.OUT / "harness15_window_accounting.csv")
    print(acc[["category", "n_windows", "per_subject_min", "per_subject_max"]].to_string(index=False), flush=True)

    print("1.3 detectors", flush=True)
    hp = verify_hyperparameters()
    specs = detector_specs()
    for s in specs.values():
        checks.assert_no_time_feature(s.features)
    nw = rc.n_workers()
    rc.assert_no_thread_cap()
    par = [m for m in specs if not m.startswith("xgb")]
    print(f"  rules/RF: {nw} workers (free RAM {rc.free_ram_gb():.1f} GB), n_jobs 1 per model; "
          f"XGB: {rc.XGB_THREADS} threads, sequential", flush=True)
    res = dict(zip(par, Parallel(n_jobs=nw)(delayed(_run)(n15, specs[m]) for m in par)))
    for m in specs:
        if m.startswith("xgb"):
            res[m] = _run(n15, specs[m])
    rule_a = {m: rule_main_pipeline_preds(n15, m == "rule_personal") for m in ("rule_universal", "rule_personal")}

    per_rows, sum_rows = [], []
    for m in DETECTORS:
        pred, folds = res[m]
        cols = {"B": pred.pred_op1.values}
        if m.startswith("rule"):
            a = pred[["subject", "t_start_s"]].merge(rule_a[m], on=["subject", "t_start_s"], how="left")
            assert len(a) == len(pred) and a.pred_A.notna().all()
            cols["A"] = a.pred_A.values.astype(int)
        else:
            cols["A"] = (pred.score.values > 0.5).astype(int)
        for r, pcol in cols.items():
            p = pred.assign(pred=pcol)
            per = per_subject(p, STEP)
            per = per.rename(columns={"n": "n_windows"})
            per.insert(0, "decision_rule", RULES[r]); per.insert(0, "method", m)
            per.insert(2, "step_s", STEP); per.insert(2, "window_s", WIN)
            per_rows.append(per)
            sm = ev.summarise(per.rename(columns={"n_windows": "n"}), pooled(p, per.rename(columns={"n_windows": "n"})))
            sum_rows.append({"method": m, "decision_rule": RULES[r], "window_s": WIN, "step_s": STEP,
                             "n_subjects": int(per.subject.nunique()), "n_windows_scored": int(per.n_windows.sum()),
                             "f1_mean": per.f1.mean(), "f1_sd": per.f1.std(ddof=1),
                             "accuracy_mean": per.accuracy.mean(), "accuracy_sd": per.accuracy.std(ddof=1),
                             "latex": rc.latex_pm(per.f1.mean(), per.f1.std(ddof=1)),
                             "features": " ".join(specs[m].features),
                             **{k: v for k, v in sm.items() if not k.startswith(("f1_mean", "f1_sd",
                                                                                 "accuracy_mean", "accuracy_sd"))}})
    per_all = pd.concat(per_rows, ignore_index=True)
    summary = pd.DataFrame(sum_rows)

    # Wilcoxon personal vs universal, Holm across the 3 pairs within each decision rule
    wil = []
    for rule, g in per_all.groupby("decision_rule"):
        fam = []
        for kind in ("rule", "rf", "xgb"):
            a = g[g.method == f"{kind}_personal"].set_index("subject").f1
            b = g[g.method == f"{kind}_universal"].set_index("subject").f1
            fam.append({"decision_rule": rule, "window_s": WIN, "step_s": STEP,
                        "comparison": f"{kind}_personal vs {kind}_universal", **rc.wilcoxon_pair(a, b)})
        for x, ph in zip(fam, rc.holm([f["p_raw"] for f in fam])):
            x["p_holm"] = ph
            x["holm_family"] = f"3 personal-vs-universal pairs within {rule}"
        wil += fam
    wil = pd.DataFrame(wil)

    # cross-check B (rules, RF) and A (RF, p > 0.5) against the existing N15 rung of the Part A ladder
    lad = pd.read_csv(rc.METRICS / "stepc_paper_per_subject.csv")
    lad = lad[lad.step == "N15"]
    xmax = 0.0
    for m in ("rule_universal", "rule_personal", "rf_universal", "rf_personal"):
        for r, th in (("B_harness_inner_f1", "inner F1 (OP1)"), ("A_main_pipeline", "p >= 0.5 (paper)")):
            if m.startswith("rule") and r == "A_main_pipeline":
                continue
            ref = lad[(lad.detector == m) & (lad.threshold == th)].set_index("subject")
            new = per_all[(per_all.method == m) & (per_all.decision_rule == r)].set_index("subject")
            assert len(ref) == len(new) == 15
            for c in ("f1", "accuracy"):
                xmax = max(xmax, float((ref[c] - new.loc[ref.index, c]).abs().max()))
    assert xmax <= TOL, f"STOP: harness15 does not reproduce the existing N15 rung (max |diff| {xmax})"
    print(f"  N15 cross-check (rules B, RF A/B): max |diff| = {xmax:.3g}", flush=True)

    assert len(per_all) == 180 and len(summary) == 12 and len(wil) == 6
    assert not per_all.duplicated(["method", "decision_rule", "subject"]).any()
    assert per_all.f1.between(0, 1).all() and per_all.accuracy.between(0, 1).all()
    rc.atomic_write_csv(per_all, rc.OUT / "harness15_per_subject_binary.csv")
    rc.atomic_write_csv(summary, rc.OUT / "harness15_summary_binary.csv")
    rc.atomic_write_csv(wil, rc.OUT / "harness15_wilcoxon_binary.csv")
    meta = {"hyperparameters": hp, "n15_crosscheck_max_abs_diff": xmax, "workers": nw,
            "feature_equivalence": eq.to_dict(orient="records"), "runtime_s": round(time.time() - t0, 1),
            "thresholds_A_rules": {m: rule_a[m].groupby("subject").thr_A.first().to_dict() for m in rule_a}}
    (rc.PARTIAL / "harness15_meta.json").write_text(json.dumps(meta, indent=2, default=str))
    show = summary[["method", "decision_rule", "n_windows_scored", "f1_mean", "f1_sd", "accuracy_mean", "accuracy_sd"]]
    print(show.round(4).to_string(index=False))
    print(wil[["decision_rule", "comparison", "median_diff_f1", "W", "p_raw", "p_holm", "scipy_method"]]
          .round(4).to_string(index=False))
    print(f"done in {time.time() - t0:.0f} s", flush=True)


if __name__ == "__main__":
    main()
