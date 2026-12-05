"""
Reviewer runs, Parts 2-3: ten-seed robustness of the main (frozen) binary pipeline, and elapsed-recording-time
shortcut diagnostics. Design: NOTES.md, "Reviewer runs — pre-registration".

Run from software/ml-models/wesad_edge_model (resumable; finished pieces in results/reviewer_runs/_partial/ are
skipped):
    ..\\..\\..\\.venv\\Scripts\\python -m src.seed_study               # checkpoint (seed 42) + all pieces + merge + verify
    ..\\..\\..\\.venv\\Scripts\\python -m src.seed_study --merge-only  # rebuild final CSVs from _partial/
    ..\\..\\..\\.venv\\Scripts\\python -m src.seed_study --verify-only # independent recomputation checks only

What is reproduced / mirrored
  The published pipeline is wesad_baseline.loso on ../wesad_baseline/out/features.csv with wesad_baseline.personalise
  (transductive 10 % whole-session SD floor), training on ALL windows of the 14 training subjects (incl. calibration
  windows), median fill from training rows, scoring on ~calib (1806 windows). `loso_predict` mirrors that loop for
  one (model, variant) and changes ONLY random_state and n_jobs of wesad_baseline.make_model (RF n_jobs 1, verified
  thread-invariant; XGB pinned to the published 12 threads, run sequentially, because XGBoost 3.2 results depend on
  the thread count; no OMP/BLAS thread cap may be set). The seed-42
  checkpoint asserts identical predictions to the unmodified wesad_baseline.loso and equality with the published
  CSVs. The baseline's limitations are inherited, not fixed.

Time diagnostics (Part 3) are "Shortcut diagnostic — NOT a candidate deployment model": time_s = t_start_s (seconds
from recording start to window start), appended RAW after personalisation; they never pass through the causal
harness (src.runner / src.train), whose time-feature assertion is unchanged.
"""

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import reviewer_common as rc

import numpy as np
import pandas as pd
from joblib import Parallel, delayed

SEEDS = list(range(10))                  # pre-registered
REF_SEED = 42                            # published seed: reference only, never in the ten-seed statistics
TIME_COL = "time_s"
TOL = 1e-12


@dataclass(frozen=True)
class Cfg:
    name: str
    group: str                           # main | time_diagnostic
    kind: str                            # rf | xgb
    variant: str                         # universal | personal | none
    inputs: str                          # phys | phys+time | time_only

    @property
    def n_features(self) -> int:
        return {"phys": 14, "phys+time": 15, "time_only": 1}[self.inputs]


CONFIGS = [Cfg("rf_universal", "main", "rf", "universal", "phys"),
           Cfg("rf_personal", "main", "rf", "personal", "phys"),
           Cfg("xgb_universal", "main", "xgb", "universal", "phys"),
           Cfg("xgb_personal", "main", "xgb", "personal", "phys"),
           Cfg("rf_universal_time", "time_diagnostic", "rf", "universal", "phys+time"),
           Cfg("xgb_universal_time", "time_diagnostic", "xgb", "universal", "phys+time"),
           Cfg("rf_personal_time", "time_diagnostic", "rf", "personal", "phys+time"),
           Cfg("xgb_personal_time", "time_diagnostic", "xgb", "personal", "phys+time"),
           Cfg("rf_time_only", "time_diagnostic", "rf", "none", "time_only"),
           Cfg("xgb_time_only", "time_diagnostic", "xgb", "none", "time_only")]
CFG = {c.name: c for c in CONFIGS}
MAIN = [c.name for c in CONFIGS if c.group == "main"]
RULES = ["rule_universal", "rule_personal"]


# ----------------------------------------------------------------------------- data
def load_data():
    wb = rc.import_baseline()
    raw = pd.read_csv(rc.BASELINE_OUT / "features.csv").reset_index(drop=True)
    pers = wb.personalise(raw)                                  # the published (transductive) personalisation
    return wb, raw, pers


def design_matrix(raw: pd.DataFrame, pers: pd.DataFrame, features: list, cfg: Cfg) -> pd.DataFrame:
    """Model inputs for one configuration. Elapsed time is RAW t_start_s, appended AFTER personalisation (never
    z-scored); it is the last column. Subject, label, calib flag and protocol order are never inputs."""
    if cfg.inputs == "time_only":
        X = pd.DataFrame({TIME_COL: raw.t_start_s.astype(float).values}, index=raw.index)
    else:
        X = (raw if cfg.variant == "universal" else pers)[features].copy()
        if cfg.inputs == "phys+time":
            X[TIME_COL] = raw.t_start_s.astype(float).values
    forbidden = {"subject", "label", "calib", "order", "order_group", "y", "t_start_s"}
    assert not (set(X.columns) & forbidden), f"forbidden model input in {cfg.name}: {set(X.columns) & forbidden}"
    assert X.shape[1] == cfg.n_features, (cfg.name, X.shape)
    return X


def model_threads(kind: str) -> int:
    """RF: 1 (thread-invariant, verified); XGB: the published 12 threads (results depend on the thread count)."""
    return rc.XGB_THREADS if kind == "xgb" else 1


def loso_predict(raw: pd.DataFrame, X: pd.DataFrame, kind: str, seed: int, make_model, fold_log: list = None):
    """Mirror of wesad_baseline.loso for one ML detector (binary). Only random_state and n_jobs differ from
    make_model(kind, 2) (n_jobs = model_threads(kind)). Returns hard predictions for every window (the baseline's
    `predict` = p > 0.5)."""
    if kind == "xgb":
        rc.assert_no_thread_cap()
    y = (raw.label == 2).astype(int).values                     # = wesad_baseline.target(..., "binary")
    preds = np.full(len(raw), -1)
    for test_s in sorted(raw.subject.unique(), key=rc.subj_key):
        tr = (raw.subject != test_s).values
        te = (raw.subject == test_s).values
        tr_subj, te_subj = set(raw.subject[tr]), set(raw.subject[te])
        assert tr_subj.isdisjoint(te_subj) and te_subj == {test_s}, "LEAKAGE: subject in train and test"
        med = X[tr].median()                                    # training rows only
        X_tr, X_te = X[tr].fillna(med), X[te].fillna(med)
        mdl = make_model(kind, 2).set_params(random_state=seed, n_jobs=model_threads(kind))
        mdl.fit(X_tr.values, y[tr])
        preds[te] = mdl.predict(X_te.values)
        if fold_log is not None:
            fold_log.append({"test_subject": test_s, "train_subjects": sorted(tr_subj, key=rc.subj_key),
                             "n_train": int(tr.sum()), "n_test": int(te.sum()), "n_features": X.shape[1]})
    assert (preds >= 0).all()
    return preds


def score_subjects(wb, raw: pd.DataFrame, preds: np.ndarray, method: str) -> pd.DataFrame:
    """wesad_baseline.score on the baseline's scoring set (~calib) + a hash of each subject's scored windows."""
    sc = ~raw.calib.values
    raw_s = raw[sc].reset_index(drop=True)
    per, _, _ = wb.score(raw_s, {method: preds[sc]}, [method], "binary")
    h = {s: rc.window_hash(g.t_start_s.values, g.label.values) for s, g in raw_s.groupby("subject")}
    per["window_hash"] = per.subject.map(h)
    return per


def partial_path(name: str, seed) -> Path:
    return rc.PARTIAL / f"seeds__{name}__seed{seed}.csv"


def run_piece(name: str, seed: int, raw: pd.DataFrame, pers: pd.DataFrame, return_preds: bool = False):
    """One (detector, seed): LOSO, per-subject scores, written atomically to _partial/."""
    wb = rc.import_baseline()
    cfg = CFG[name]
    t0 = time.time()
    X = design_matrix(raw, pers, wb.FEATURES, cfg)
    preds = loso_predict(raw, X, cfg.kind, seed, wb.make_model)
    per = score_subjects(wb, raw, preds, name)
    per.insert(0, "seed", seed)
    per.insert(0, "group", cfg.group)
    per["inputs"] = cfg.inputs
    per["n_features"] = X.shape[1]
    per["runtime_s"] = round(time.time() - t0, 2)
    rc.atomic_write_csv(per, partial_path(name, seed))
    return (per, preds) if return_preds else str(partial_path(name, seed))


# ----------------------------------------------------------------------------- seed-42 checkpoint
def seed42_checkpoint(wb, raw, pers, workers: int) -> dict:
    """Unmodified wesad_baseline.loso (published settings) vs the mirror at seed 42 / n_jobs 1 in worker processes,
    and both vs the published CSVs. STOP (SystemExit) on any prediction or metric difference."""
    rc.assert_no_thread_cap()                                         # published run: no cap, n_jobs -1 = 12 threads
    t0 = time.time()
    methods, preds_ref, _, _ = wb.loso(raw, pers, "binary")          # unmodified function, n_jobs -1 as published
    t_loso = time.time() - t0
    sc = ~raw.calib.values
    per_ref, _, _ = wb.score(raw[sc].reset_index(drop=True), {m: p[sc] for m, p in preds_ref.items()}, methods,
                             "binary")
    pub = pd.read_csv(rc.BASELINE_OUT / "per_subject_binary.csv")
    chk = per_ref.merge(pub, on=["method", "subject"], suffixes=("", "_pub"), how="outer", indicator=True)
    assert (chk._merge == "both").all() and len(chk) == 90
    res = {"wesad_baseline_loso_runtime_s": round(t_loso, 1),
           "per_subject_rows_compared": int(len(chk)),
           "max_abs_f1_diff_vs_published": float((chk.f1 - chk.f1_pub).abs().max()),
           "max_abs_accuracy_diff_vs_published": float((chk.accuracy - chk.accuracy_pub).abs().max()),
           "n_windows_mismatches": int((chk.n_windows != chk.n_windows_pub).sum())}
    summ = per_ref.groupby("method")[["f1", "accuracy"]].agg(["mean", "std"]).round(3)
    pub_s = pd.read_csv(rc.BASELINE_OUT / "summary_binary.csv", header=[0, 1], index_col=0)
    res["max_abs_summary_diff_3dp"] = float((summ.loc[pub_s.index].values - pub_s.values).__abs__().max())
    wil = wb.wilcoxon_tests(per_ref, methods)
    pub_w = pd.read_csv(rc.BASELINE_OUT / "wilcoxon_binary.csv")
    res["max_abs_wilcoxon_diff"] = float(max((wil[c] - pub_w[c]).abs().max()
                                             for c in ("median_diff_f1", "W", "p_raw", "p_holm")))
    own = []
    for kind in ("rule", "rf", "xgb"):
        piv = per_ref.pivot(index="subject", columns="method", values="f1")
        own.append(rc.wilcoxon_pair(piv[f"{kind}_personal"], piv[f"{kind}_universal"]))
    own_holm = rc.holm([o["p_raw"] for o in own])
    res["max_abs_wilcoxon_pair_vs_baseline_fn"] = float(max(
        max(abs(o["p_raw"] - w), abs(h - wh), abs(o["W"] - ww), abs(o["median_diff_f1"] - md))
        for o, h, w, wh, ww, md in zip(own, own_holm, wil.p_raw, wil.p_holm, wil.W, wil.median_diff_f1)))
    # mirror, seed 42, with the execution settings used for seeds 0-9: RF n_jobs 1 in worker processes,
    # XGB 12 threads sequentially in this process
    rf_m = [m for m in MAIN if CFG[m].kind == "rf"]
    rf_out = dict(zip(rf_m, Parallel(n_jobs=workers)(delayed(run_piece)(m, REF_SEED, raw, pers, True)
                                                     for m in rf_m)))
    xgb_out = {m: run_piece(m, REF_SEED, raw, pers, True) for m in MAIN if CFG[m].kind == "xgb"}
    out = [{**rf_out, **xgb_out}[m] for m in MAIN]
    res["mirror_workers_rf"] = workers
    res["mirror_xgb_threads_sequential"] = rc.XGB_THREADS
    res["prediction_mismatches"] = {m: int((p != preds_ref[m]).sum()) for m, (_, p) in zip(MAIN, out)}
    mirror_per = pd.concat([per for per, _ in out], ignore_index=True)
    mm = mirror_per.merge(pub, on=["method", "subject"], suffixes=("", "_pub"))
    res["mirror_max_abs_f1_diff_vs_published"] = float((mm.f1 - mm.f1_pub).abs().max())
    res["mirror_max_abs_accuracy_diff_vs_published"] = float((mm.accuracy - mm.accuracy_pub).abs().max())
    res["passed"] = bool(res["max_abs_f1_diff_vs_published"] <= TOL and res["max_abs_accuracy_diff_vs_published"] <= TOL
                         and res["n_windows_mismatches"] == 0 and res["max_abs_summary_diff_3dp"] < 1e-9
                         and res["max_abs_wilcoxon_diff"] <= TOL and res["max_abs_wilcoxon_pair_vs_baseline_fn"] <= TOL
                         and sum(res["prediction_mismatches"].values()) == 0
                         and res["mirror_max_abs_f1_diff_vs_published"] <= TOL
                         and res["mirror_max_abs_accuracy_diff_vs_published"] <= TOL)
    # deterministic rules: evaluated once (from the unmodified baseline function)
    rules = per_ref[per_ref.method.isin(RULES)].copy()
    hashes = mirror_per.drop_duplicates("subject").set_index("subject").window_hash
    rules["window_hash"] = rules.subject.map(hashes)
    rc.atomic_write_csv(rules, rc.PARTIAL / "seeds__rules_deterministic.csv")
    (rc.PARTIAL / "seed42_check.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2), flush=True)
    if not res["passed"]:
        raise SystemExit("STOP: the published seed-42 results are NOT reproduced (see _partial/seed42_check.json)")
    return res


# ----------------------------------------------------------------------------- experiment
def run_pending(raw, pers, max_workers: int = 4) -> dict:
    jobs = [(c.name, s) for c in sorted(CONFIGS, key=lambda c: (c.kind, c.name)) for s in SEEDS]
    pending = [j for j in jobs if not partial_path(*j).exists()]
    print(f"{len(jobs) - len(pending)} of {len(jobs)} pieces already done; {len(pending)} to run", flush=True)
    log = []
    rf_pending = [j for j in pending if CFG[j[0]].kind == "rf"]
    xgb_pending = [j for j in pending if CFG[j[0]].kind == "xgb"]
    while rf_pending:                                   # RF: n_jobs 1 per model, up to 4 worker processes
        w = rc.n_workers(max_workers)
        ram = round(rc.free_ram_gb(), 2)
        batch, rf_pending = rf_pending[:2 * w], rf_pending[2 * w:]
        t0 = time.time()
        Parallel(n_jobs=w)(delayed(run_piece)(n, s, raw, pers) for n, s in batch)
        log.append({"kind": "rf", "workers": w, "free_ram_gb_before": ram, "n_pieces": len(batch),
                    "seconds": round(time.time() - t0, 1)})
        print(f"  RF batch of {len(batch)} on {w} workers: {log[-1]['seconds']} s; {len(rf_pending)} left",
              flush=True)
    t0 = time.time()
    for i, (n, s) in enumerate(xgb_pending):            # XGB: 12 threads, sequential, this process
        run_piece(n, s, raw, pers)
        print(f"  XGB {n} seed {s} done ({i + 1}/{len(xgb_pending)})", flush=True)
    if xgb_pending:
        log.append({"kind": "xgb", "workers": 1, "threads": rc.XGB_THREADS, "n_pieces": len(xgb_pending),
                    "seconds": round(time.time() - t0, 1)})
    return {"batches": log}


# ----------------------------------------------------------------------------- aggregation (pure functions)
def per_seed_table(long: pd.DataFrame) -> pd.DataFrame:
    g = long.groupby(["group", "method", "seed"], sort=False)
    return g.agg(n_subjects=("subject", "nunique"), f1_mean=("f1", "mean"),
                 f1_subject_sd=("f1", lambda x: x.std(ddof=1)), accuracy_mean=("accuracy", "mean"),
                 accuracy_subject_sd=("accuracy", lambda x: x.std(ddof=1))).reset_index()


def summary_table(per_seed: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (grp, m), g in per_seed.groupby(["group", "method"], sort=False):
        f1m, f1s = g.f1_mean.mean(), g.f1_mean.std(ddof=1)
        rows.append({"group": grp, "method": m, "run_type": "ten_seed", "n_seeds": int(g.seed.nunique()),
                     "f1_mean_over_seeds": f1m, "f1_sd_across_seeds": f1s,
                     "accuracy_mean_over_seeds": g.accuracy_mean.mean(),
                     "accuracy_sd_across_seeds": g.accuracy_mean.std(ddof=1),
                     "f1_subject_sd_mean_over_seeds": g.f1_subject_sd.mean(),
                     "accuracy_subject_sd_mean_over_seeds": g.accuracy_subject_sd.mean(),
                     "latex": rc.latex_pm(f1m, f1s),
                     "note": (rc.SHORTCUT_LABEL + "; " if grp == "time_diagnostic" else "")
                     + "seeds 0-9; SD across seeds = SD of the 10 seed-level mean F1 (model randomness)"})
    return pd.DataFrame(rows)


def reference_summary_rows(ref: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (m, rt), g in ref.groupby(["method", "run_type"], sort=False):
        rows.append({"group": "main", "method": m, "run_type": rt, "n_seeds": np.nan,
                     "f1_mean_over_seeds": g.f1.mean(), "f1_sd_across_seeds": np.nan,
                     "accuracy_mean_over_seeds": g.accuracy.mean(), "accuracy_sd_across_seeds": np.nan,
                     "f1_subject_sd_mean_over_seeds": g.f1.std(ddof=1),
                     "accuracy_subject_sd_mean_over_seeds": g.accuracy.std(ddof=1),
                     "latex": rc.latex_pm(g.f1.mean(), np.nan),
                     "note": ("deterministic; evaluated once" if rt == "deterministic_reference"
                              else "published seed 42, reproduced; NOT part of the ten-seed statistics")
                     + "; across-seed SD not applicable (NaN); subject SD of the single run in the *_subject_sd_* "
                       "columns (= published Table II SD)"})
    return pd.DataFrame(rows)


def wide_table(long: pd.DataFrame, order: dict) -> pd.DataFrame:
    w = long.pivot_table(index=["group", "method", "subject"], columns="seed", values="f1", aggfunc="first")
    w = w[SEEDS]
    w.columns = [f"seed_{s}" for s in SEEDS]
    cols = list(w.columns)
    w["mean"] = w[cols].mean(axis=1)
    w["sd"] = w[cols].std(axis=1, ddof=1)
    w = w.reset_index()
    w.insert(3, "order_group", w.subject.map(order))
    w["_m"] = w.method.map({c.name: i for i, c in enumerate(CONFIGS)})
    w["_s"] = w.subject.map(rc.subj_key)
    return w.sort_values(["_m", "_s"]).drop(columns=["_m", "_s"]).reset_index(drop=True)


WILCOXON_FAMILIES = {
    "main_personal_vs_universal": [("rf_personal", "rf_universal"), ("xgb_personal", "xgb_universal")],
    "time_personal_vs_universal": [("rf_personal_time", "rf_universal_time"),
                                   ("xgb_personal_time", "xgb_universal_time")],
    "time_vs_physiology": [(f"{k}_universal_time", f"{k}_universal") for k in ("rf", "xgb")]
                          + [(f"{k}_personal_time", f"{k}_personal") for k in ("rf", "xgb")]
                          + [(f"{k}_time_only", f"{k}_universal") for k in ("rf", "xgb")]
                          + [(f"{k}_time_only", f"{k}_personal") for k in ("rf", "xgb")],
}


def wilcoxon_table(long: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for fam, pairs in WILCOXON_FAMILIES.items():
        fam_rows = []
        for a, b in pairs:
            ga, gb = long[long.method == a], long[long.method == b]
            sa, sb = ga.groupby("subject").f1.mean(), gb.groupby("subject").f1.mean()
            r = rc.wilcoxon_pair(sa, sb)
            single = [rc.wilcoxon_pair(ga[ga.seed == s].set_index("subject").f1,
                                       gb[gb.seed == s].set_index("subject").f1)["p_raw"] for s in SEEDS]
            fam_rows.append({"family": fam, "comparison": f"{a} vs {b}", "detector_a": a, "detector_b": b,
                             "basis": "per-subject F1 averaged over seeds 0-9 (subjects = paired units)",
                             "n_seeds": len(SEEDS), **r,
                             "min_single_seed_p_raw": float(np.min(single)),
                             "max_single_seed_p_raw": float(np.max(single)),
                             "n_single_seed_p_below_0_05": int(np.sum(np.asarray(single) < 0.05))})
        for x, ph in zip(fam_rows, rc.holm([r["p_raw"] for r in fam_rows])):
            x["p_holm"] = ph
            x["holm_family_size"] = len(fam_rows)
        rows += fam_rows
    return pd.DataFrame(rows)


def reference_wilcoxon_rows(wb, ref: pd.DataFrame) -> pd.DataFrame:
    per = ref.rename(columns={})[["method", "subject", "f1", "accuracy", "n_windows"]]
    methods = RULES + MAIN
    wil = wb.wilcoxon_tests(per, methods)
    out = []
    for _, r in wil.iterrows():
        a, b = r.comparison.split(" vs ")
        out.append({"family": "reference_seed42", "comparison": r.comparison, "detector_a": a, "detector_b": b,
                    "basis": "published seed-42 run, reproduced (rules deterministic); wesad_baseline.wilcoxon_tests",
                    "n_seeds": np.nan, "n_subjects": int(r.n_subjects), "median_diff_f1": r.median_diff_f1,
                    "mean_diff_f1": np.nan, "n_zero_diffs": int(r.n_zero_diffs),
                    "n_tied_abs_diffs": int(r.n_tied_abs_diffs), "W": r.W, "p_raw": r.p_raw,
                    "scipy_method": r.scipy_method, "min_single_seed_p_raw": np.nan, "max_single_seed_p_raw": np.nan,
                    "n_single_seed_p_below_0_05": np.nan, "p_holm": r.p_holm, "holm_family_size": 3})
    return pd.DataFrame(out)


DELTA_COMPARISONS = [("phys_minus_phys_time", "{k}_{v}", "{k}_{v}_time"),
                     ("phys_minus_time_only", "{k}_{v}", "{k}_time_only"),
                     ("phys_time_minus_time_only", "{k}_{v}_time", "{k}_time_only")]


def deltas_table(long: pd.DataFrame, order: dict) -> pd.DataFrame:
    rows = []
    for comp, fa, fb in DELTA_COMPARISONS:
        for k in ("rf", "xgb"):
            for v in ("universal", "personal"):
                a, b = fa.format(k=k, v=v), fb.format(k=k, v=v)
                for s in SEEDS:
                    ga = long[(long.method == a) & (long.seed == s)].set_index("subject")
                    gb = long[(long.method == b) & (long.seed == s)].set_index("subject")
                    gb = gb.loc[ga.index]
                    assert (ga.window_hash == gb.window_hash).all() and (ga.n_windows == gb.n_windows).all(), \
                        "matched comparison on different windows"
                    d = ga.f1 - gb.f1
                    for subj in sorted(ga.index, key=rc.subj_key):
                        rows.append({"comparison": comp, "kind": k, "variant": v, "detector_a": a, "detector_b": b,
                                     "seed": s, "level": "subject", "subject": subj, "order_group": order[subj],
                                     "n_windows": int(ga.n_windows[subj]), "f1_a": ga.f1[subj], "f1_b": gb.f1[subj],
                                     "f1_delta_signed": d[subj], "f1_delta_abs": abs(d[subj]),
                                     "accuracy_a": ga.accuracy[subj], "accuracy_b": gb.accuracy[subj],
                                     "accuracy_delta_signed": ga.accuracy[subj] - gb.accuracy[subj],
                                     "mean_subject_f1_delta_abs": np.nan})
                    ma, mb = ga.f1.mean(), gb.f1.mean()
                    rows.append({"comparison": comp, "kind": k, "variant": v, "detector_a": a, "detector_b": b,
                                 "seed": s, "level": "seed_mean", "subject": "ALL", "order_group": "all",
                                 "n_windows": int(ga.n_windows.sum()), "f1_a": ma, "f1_b": mb,
                                 "f1_delta_signed": ma - mb, "f1_delta_abs": abs(ma - mb),
                                 "accuracy_a": ga.accuracy.mean(), "accuracy_b": gb.accuracy.mean(),
                                 "accuracy_delta_signed": ga.accuracy.mean() - gb.accuracy.mean(),
                                 "mean_subject_f1_delta_abs": float(d.abs().mean())})
    return pd.DataFrame(rows)


def by_order_table(long: pd.DataFrame, rules: pd.DataFrame, order: dict) -> pd.DataFrame:
    rows = []
    for c in CONFIGS:
        g = long[long.method == c.name].assign(order_group=lambda d: d.subject.map(order))
        for og in ("stress_first", "amusement_first"):
            h = g[g.order_group == og]
            subj = h.groupby("subject")[["f1", "accuracy"]].mean()            # seed-averaged per subject
            seed_means = h.groupby("seed").f1.mean()
            rows.append({"group": c.group, "method": c.name, "run_type": "ten_seed", "order_group": og,
                         "n_subjects": len(subj), "n_seeds": int(h.seed.nunique()),
                         "f1_mean": subj.f1.mean(), "f1_subject_sd": subj.f1.std(ddof=1),
                         "f1_min_subject": subj.f1.min(), "f1_max_subject": subj.f1.max(),
                         "f1_group_mean_sd_across_seeds": seed_means.std(ddof=1),
                         "accuracy_mean": subj.accuracy.mean(), "accuracy_subject_sd": subj.accuracy.std(ddof=1),
                         "note": (rc.SHORTCUT_LABEL + "; " if c.group == "time_diagnostic" else "")
                         + "descriptive retrospective subgroup; order never a model input; no significance test"})
    for m in RULES:
        g = rules[rules.method == m].assign(order_group=lambda d: d.subject.map(order))
        for og in ("stress_first", "amusement_first"):
            h = g[g.order_group == og]
            rows.append({"group": "main", "method": m, "run_type": "deterministic_reference", "order_group": og,
                         "n_subjects": len(h), "n_seeds": np.nan, "f1_mean": h.f1.mean(),
                         "f1_subject_sd": h.f1.std(ddof=1), "f1_min_subject": h.f1.min(),
                         "f1_max_subject": h.f1.max(), "f1_group_mean_sd_across_seeds": np.nan,
                         "accuracy_mean": h.accuracy.mean(), "accuracy_subject_sd": h.accuracy.std(ddof=1),
                         "note": "deterministic; evaluated once; descriptive retrospective subgroup"})
    return pd.DataFrame(rows)


def load_order() -> dict:
    from src.protocol import load_order as _lo
    o = _lo()
    m = dict(zip(o.subject, o.order))
    counts = pd.Series(m).value_counts().to_dict()
    assert counts == {"amusement_first": 8, "stress_first": 7}, counts
    return m


# ----------------------------------------------------------------------------- merge
def merge(wb) -> dict:
    order = load_order()
    pieces = []
    for c in CONFIGS:
        for s in SEEDS:
            p = partial_path(c.name, s)
            assert p.exists(), f"missing piece {p.name}; re-run `python -m src.seed_study`"
            pieces.append(pd.read_csv(p))
    long = pd.concat(pieces, ignore_index=True)
    assert set(order) == set(long.subject), "order mapping does not cover exactly the 15 subjects"
    long["order_group"] = long.subject.map(order)
    # matched windows across every piece
    hh = long.groupby("subject").window_hash.nunique()
    assert (hh == 1).all(), "different scored windows across pieces"
    nn = long.groupby("subject").n_windows.nunique()
    assert (nn == 1).all()
    for c in CONFIGS:
        assert (long[long.method == c.name].n_features == c.n_features).all(), c.name
    out_long = long[["group", "method", "seed", "subject", "order_group", "n_windows", "f1", "accuracy"]].copy()
    out_long["_m"] = out_long.method.map({c.name: i for i, c in enumerate(CONFIGS)})
    out_long["_s"] = out_long.subject.map(rc.subj_key)
    out_long = out_long.sort_values(["_m", "seed", "_s"]).drop(columns=["_m", "_s"]).reset_index(drop=True)

    per_seed = per_seed_table(out_long)
    summary = summary_table(per_seed)
    # references: deterministic rules + published seed 42 (reproduced)
    rules = pd.read_csv(rc.PARTIAL / "seeds__rules_deterministic.csv")
    s42 = pd.concat([pd.read_csv(partial_path(m, REF_SEED)) for m in MAIN], ignore_index=True)
    assert (rules.window_hash.map(lambda x: x) == rules.subject.map(long.drop_duplicates("subject")
                                                                     .set_index("subject").window_hash)).all()
    ref = pd.concat([rules.assign(run_type="deterministic_reference", seed=np.nan),
                     s42.assign(run_type="published_seed42_reference")], ignore_index=True)
    ref["group"] = "main"
    ref["order_group"] = ref.subject.map(order)
    ref = ref[["group", "method", "run_type", "seed", "subject", "order_group", "n_windows", "f1", "accuracy"]]
    summary = pd.concat([summary, reference_summary_rows(ref)], ignore_index=True)
    wide = wide_table(out_long, order)
    wil = pd.concat([wilcoxon_table(long), reference_wilcoxon_rows(wb, ref)], ignore_index=True)
    deltas = deltas_table(long, order)
    by_order = by_order_table(out_long, rules, order)

    files = {"seeds_summary_binary.csv": summary, "seeds_per_seed_binary.csv": per_seed,
             "seeds_per_subject_binary.csv": out_long, "seeds_per_subject_f1_wide.csv": wide,
             "seeds_reference_per_subject_binary.csv": ref, "seeds_wilcoxon_binary.csv": wil,
             "temporal_confounding_deltas.csv": deltas, "temporal_confounding_by_order.csv": by_order}
    for f, df in files.items():
        rc.atomic_write_csv(df, rc.OUT / f)
    return {f: len(df) for f, df in files.items()}


# ----------------------------------------------------------------------------- independent verification
EXPECTED_ROWS = {"seeds_summary_binary.csv": 16, "seeds_per_seed_binary.csv": 100,
                 "seeds_per_subject_binary.csv": 1500, "seeds_per_subject_f1_wide.csv": 150,
                 "seeds_reference_per_subject_binary.csv": 90, "seeds_wilcoxon_binary.csv": 15,
                 "temporal_confounding_deltas.csv": 1920, "temporal_confounding_by_order.csv": 24}


def verify() -> dict:
    """Recompute every summary from the detailed CSVs with independent code (Python `statistics`, scipy directly)."""
    from scipy.stats import wilcoxon
    R = {f: pd.read_csv(rc.OUT / f) for f in EXPECTED_ROWS}
    res = {"row_counts": {f: len(d) for f, d in R.items()},
           "row_counts_ok": all(len(R[f]) == n for f, n in EXPECTED_ROWS.items())}
    L = R["seeds_per_subject_binary.csv"]
    res["no_duplicate_keys"] = bool(not L.duplicated(["method", "seed", "subject"]).any()
                                    and not R["seeds_per_seed_binary.csv"].duplicated(["method", "seed"]).any()
                                    and not R["seeds_summary_binary.csv"].duplicated(["method", "run_type"]).any())
    res["all_configs_seeds_subjects"] = bool(L.groupby("method").seed.nunique().eq(10).all()
                                             and L.groupby(["method", "seed"]).subject.nunique().eq(15).all()
                                             and L.method.nunique() == 10 and sorted(L.seed.unique()) == SEEDS)
    res["metrics_finite_in_0_1"] = bool(np.isfinite(L[["f1", "accuracy"]].values).all()
                                        and L[["f1", "accuracy"]].stack().between(0, 1).all())
    # per-seed from long
    mx = 0.0
    PS = R["seeds_per_seed_binary.csv"].set_index(["method", "seed"])
    for (m, s), g in L.groupby(["method", "seed"]):
        f, a = list(g.f1), list(g.accuracy)
        mx = max(mx, abs(statistics.fmean(f) - PS.loc[(m, s), "f1_mean"]),
                 abs(statistics.stdev(f) - PS.loc[(m, s), "f1_subject_sd"]),
                 abs(statistics.fmean(a) - PS.loc[(m, s), "accuracy_mean"]),
                 abs(statistics.stdev(a) - PS.loc[(m, s), "accuracy_subject_sd"]))
    res["per_seed_recompute_max_abs_diff"] = mx
    # summary from per-seed (ddof 1 via statistics.stdev = sample SD)
    mx = 0.0
    S = R["seeds_summary_binary.csv"]
    S10 = S[S.run_type == "ten_seed"].set_index("method")
    for m, g in R["seeds_per_seed_binary.csv"].groupby("method"):
        mx = max(mx, abs(statistics.fmean(g.f1_mean) - S10.loc[m, "f1_mean_over_seeds"]),
                 abs(statistics.stdev(g.f1_mean) - S10.loc[m, "f1_sd_across_seeds"]),
                 abs(statistics.fmean(g.accuracy_mean) - S10.loc[m, "accuracy_mean_over_seeds"]),
                 abs(statistics.stdev(g.accuracy_mean) - S10.loc[m, "accuracy_sd_across_seeds"]),
                 abs(statistics.fmean(g.f1_subject_sd) - S10.loc[m, "f1_subject_sd_mean_over_seeds"]),
                 abs(statistics.fmean(g.accuracy_subject_sd) - S10.loc[m, "accuracy_subject_sd_mean_over_seeds"]))
    res["summary_recompute_max_abs_diff"] = mx
    res["reference_rows_have_nan_across_seed_sd"] = bool(S[S.run_type != "ten_seed"].f1_sd_across_seeds.isna().all()
                                                         and S[S.run_type != "ten_seed"].n_seeds.isna().all())
    res["summary_counts"] = S.run_type.value_counts().to_dict()
    # wide vs long
    W = R["seeds_per_subject_f1_wide.csv"]
    mx = 0.0
    Li = L.set_index(["method", "subject", "seed"]).f1
    for _, r in W.iterrows():
        vals = [Li[(r.method, r.subject, s)] for s in SEEDS]
        mx = max(mx, max(abs(r[f"seed_{s}"] - v) for s, v in zip(SEEDS, vals)),
                 abs(r["mean"] - statistics.fmean(vals)), abs(r["sd"] - statistics.stdev(vals)))
    res["wide_vs_long_max_abs_diff"] = mx
    # deltas from long
    D = R["temporal_confounding_deltas.csv"]
    ds = D[D.level == "subject"]
    mx = 0.0
    for _, r in ds.iterrows():
        dd = Li[(r.detector_a, r.subject, r.seed)] - Li[(r.detector_b, r.subject, r.seed)]
        mx = max(mx, abs(dd - r.f1_delta_signed), abs(abs(dd) - r.f1_delta_abs))
    res["deltas_recompute_max_abs_diff"] = mx
    # Wilcoxon from wide means, scipy directly
    WI = R["seeds_wilcoxon_binary.csv"]
    Wm = W.set_index(["method", "subject"])["mean"]
    mx = 0.0
    for _, r in WI[WI.family != "reference_seed42"].iterrows():
        subs = sorted(W.subject.unique(), key=rc.subj_key)
        a = np.array([Wm[(r.detector_a, s)] for s in subs]); b = np.array([Wm[(r.detector_b, s)] for s in subs])
        if np.all(a == b):
            continue
        t = wilcoxon(a, b, alternative="two-sided", method="auto")
        mx = max(mx, abs(t.pvalue - r.p_raw), abs(t.statistic - r.W))
    res["wilcoxon_recompute_max_abs_diff"] = mx
    res["wilcoxon_paired_n_15"] = bool((WI.n_subjects == 15).all())
    res["all_ok"] = bool(res["row_counts_ok"] and res["no_duplicate_keys"] and res["all_configs_seeds_subjects"]
                         and res["metrics_finite_in_0_1"] and res["reference_rows_have_nan_across_seed_sd"]
                         and max(res[k] for k in res if k.endswith("max_abs_diff")) <= 1e-12)
    (rc.PARTIAL / "seed_study_verification.json").write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps(res, indent=2, default=str), flush=True)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--recheck", action="store_true", help="re-run the seed-42 checkpoint even if it passed before")
    ap.add_argument("--merge-only", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--max-workers", type=int, default=4)
    args = ap.parse_args()
    t0 = time.time()
    rc.PARTIAL.mkdir(parents=True, exist_ok=True)
    if args.verify_only:
        sys.exit(0 if verify()["all_ok"] else 1)
    wb, raw, pers = load_data()
    meta_path = rc.PARTIAL / "seed_study_meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if not args.merge_only:
        chk = rc.PARTIAL / "seed42_check.json"
        done = chk.exists() and json.loads(chk.read_text()).get("passed") and \
            all(partial_path(m, REF_SEED).exists() for m in MAIN)
        if args.recheck or not done:
            print("seed-42 checkpoint", flush=True)
            seed42_checkpoint(wb, raw, pers, rc.n_workers(args.max_workers))
        else:
            print("seed-42 checkpoint already passed (use --recheck to repeat)", flush=True)
        meta.setdefault("runs", []).append({"started": time.strftime("%Y-%m-%d %H:%M:%S"),
                                            **run_pending(raw, pers, args.max_workers)})
    counts = merge(wb)
    print(json.dumps(counts, indent=2), flush=True)
    ok = verify()["all_ok"]
    meta.setdefault("wall_seconds", []).append(round(time.time() - t0, 1))
    meta_path.write_text(json.dumps(meta, indent=2))
    print(f"done in {time.time() - t0:.0f} s; verification {'PASSED' if ok else 'FAILED'}", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
