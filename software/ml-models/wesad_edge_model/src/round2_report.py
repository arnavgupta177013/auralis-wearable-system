"""
Reviewer runs round 2 — merge, statistics, figures and independent verification (NOTES.md, "Reviewer runs round 2 —
pre-registration"). Reads only the validated checkpoints written by src.round2_variants (never refits a model).

Run from software/ml-models/wesad_edge_model:
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_report               # build every CSV + figures, then verify
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_report --verify-only # independent recomputation checks only
"""

import argparse
import json
import statistics
import sys
from itertools import combinations
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import reviewer_common as rc
from src import round2_variants as rv

import numpy as np
import pandas as pd
from scipy.stats import spearmanr, wilcoxon
from sklearn.metrics import confusion_matrix

OUT = rv.OUT
SEEDS, REF, ALL = rv.SEEDS, rv.REF_SEED, rv.ALL_SEEDS
CLASSES3 = ["baseline", "stress", "amusement"]
LIMITATION = ("inherits non-causal features (filtfilt, centred moving average) and the 50 primary-scored windows "
              "that partly overlap calibration")
FEATURE_LABELS = {"hr_mean": "HR mean", "hr_std": "HR SD", "rmssd": "RMSSD", "sdnn": "SDNN", "pnn50": "pNN50",
                  "scl_mean": "SCL mean", "scl_std": "EDA SD", "scl_slope": "EDA slope", "scr_count": "SCR count",
                  "scr_amp_mean": "SCR amplitude", "temp_mean": "Skin temp. mean", "temp_slope": "Skin temp. slope",
                  "acc_mag_mean": "ACC magnitude", "motion_energy": "Motion energy"}
EXPECTED_ROWS = {
    "round2_per_subject_binary.csv": 6900, "round2_per_seed_binary.csv": 460, "round2_summary_binary.csv": 100,
    "round2_per_subject_f1_wide.csv": 900, "round2_wilcoxon_binary.csv": 87, "round2_variant_diagnostics.csv": 165,
    "round2_confusion_three_pooled.csv": 792, "round2_confusion_three_per_subject.csv": 11880,
    "round2_confusion_three_summary.csv": 144, "round2_fp_by_condition_binary.csv": 1472,
    "round2_fp_by_condition_binary_summary.csv": 20, "round2_rf_importance_per_fold.csv": 9240,
    "round2_rf_importance_summary.csv": 56, "round2_calibration_overlap_sensitivity_per_subject.csv": 90,
    "round2_calibration_overlap_sensitivity_summary.csv": 6}
FIGURES = ["round2_fig4_v0_importance_variance.png", "round2_fig4_v3_importance_variance.png"]


def run_type(detector: str, seed) -> str:
    if detector.startswith("rule"):
        return "deterministic"
    return "seed42_reference" if seed == REF else "robustness"


def seeds_for(detector: str) -> list:
    return [None] if detector.startswith("rule") else ALL


class Pieces:
    """Validated checkpoints + cached per-subject scoring (identical compute keys are scored once)."""

    def __init__(self, D):
        self.D, self.wb, self._p, self._s = D, rc.import_baseline(), {}, {}

    def preds(self, key):
        if key not in self._p:
            P = rv.load_piece(self.D, key)
            assert P is not None, f"missing or invalid checkpoint {key.name}; run `python -m src.round2_variants --run`"
            self._p[key] = P
        return self._p[key]["preds"]

    def importances(self, key):
        self.preds(key)
        return self._p[key]["importances"]

    def scored(self, key, policy):
        k = (key, policy)
        if k not in self._s:
            D, m = self.D, rv.score_mask(self.D, policy)
            raw_s = D.raw[m].reset_index(drop=True)
            per, _, _ = self.wb.score(raw_s, {"d": self.preds(key)[m]}, ["d"], key.task)
            h = {s: rc.window_hash(g.t_start_s.values, g.label.values) for s, g in raw_s.groupby("subject")}
            per["window_hash"] = per.subject.map(h)
            self._s[k] = per.drop(columns="method")
        return self._s[k]


# ----------------------------------------------------------------------------- binary performance
def binary_long(P: Pieces, variants: list) -> pd.DataFrame:
    rows = []
    for v in variants:
        policy, tf, group = rv.VARIANTS[v]
        for d in rv.DETECTORS:
            for s in seeds_for(d):
                key = rv.detector_key(v, d, "binary", s)
                per = P.scored(key, policy).copy()
                per.insert(0, "subject_", per.pop("subject"))
                for c, val in (("variant", v), ("variant_group", group), ("policy", policy),
                               ("personal_transform", tf), ("detector", d), ("kind", d.split("_")[0]),
                               ("variant_type", d.split("_")[1]), ("run_type", run_type(d, s)), ("seed", s)):
                    per[c] = val
                per["compute_key"] = key.name
                rows.append(per.rename(columns={"subject_": "subject"}))
    out = pd.concat(rows, ignore_index=True)
    out["seed"] = out.seed.astype("Int64")
    cols = ["variant", "variant_group", "policy", "personal_transform", "detector", "kind", "variant_type",
            "run_type", "seed", "subject", "n_windows", "f1", "accuracy", "compute_key", "window_hash"]
    return out[cols]


def per_seed_table(long: pd.DataFrame) -> pd.DataFrame:
    g = long.groupby(["variant", "variant_group", "detector", "run_type", "seed"], sort=False, dropna=False)
    return g.agg(n_subjects=("subject", "nunique"), f1_mean=("f1", "mean"),
                 f1_within_seed_subject_sd=("f1", lambda x: x.std(ddof=1)), accuracy_mean=("accuracy", "mean"),
                 accuracy_within_seed_subject_sd=("accuracy", lambda x: x.std(ddof=1))).reset_index()


def summary_table(per_seed: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (v, grp, d), g in per_seed.groupby(["variant", "variant_group", "detector"], sort=False):
        for rt in ("deterministic", "seed42_reference", "robustness"):
            h = g[g.run_type == rt]
            if h.empty:
                continue
            if rt == "robustness":
                assert len(h) == 10 and sorted(h.seed.tolist()) == SEEDS
                f1m, f1s = h.f1_mean.mean(), h.f1_mean.std(ddof=1)
                r = {"run_type": "ten_seed", "n_seeds": 10, "f1_mean": f1m, "f1_sd_across_seeds": f1s,
                     "accuracy_mean": h.accuracy_mean.mean(), "accuracy_sd_across_seeds": h.accuracy_mean.std(ddof=1),
                     "f1_within_seed_subject_sd": h.f1_within_seed_subject_sd.mean(),
                     "accuracy_within_seed_subject_sd": h.accuracy_within_seed_subject_sd.mean(),
                     "latex": rc.latex_pm(f1m, f1s),
                     "note": "seeds 0-9 (seed 42 excluded); SD across seeds = SD (ddof 1) of the 10 seed-level mean "
                             "F1; within-seed subject SD = mean of the 10 within-seed subject SDs"}
            else:
                assert len(h) == 1
                h = h.iloc[0]
                r = {"run_type": rt, "n_seeds": np.nan, "f1_mean": h.f1_mean, "f1_sd_across_seeds": np.nan,
                     "accuracy_mean": h.accuracy_mean, "accuracy_sd_across_seeds": np.nan,
                     "f1_within_seed_subject_sd": h.f1_within_seed_subject_sd,
                     "accuracy_within_seed_subject_sd": h.accuracy_within_seed_subject_sd,
                     "latex": rc.latex_pm(h.f1_mean, h.f1_within_seed_subject_sd),
                     "note": ("deterministic detector, evaluated once" if rt == "deterministic" else
                              "published reference seed 42; not in ten-seed statistics")
                     + "; across-seed SD NA (single run); latex = mean +/- subject SD (Table II convention)"}
            rows.append({"variant": v, "variant_group": grp, "detector": d, "n_subjects": 15, **r})
    cols = ["variant", "variant_group", "detector", "run_type", "n_seeds", "n_subjects", "f1_mean",
            "f1_sd_across_seeds", "f1_within_seed_subject_sd", "accuracy_mean", "accuracy_sd_across_seeds",
            "accuracy_within_seed_subject_sd", "latex", "note"]
    return pd.DataFrame(rows)[cols]


def wide_table(long: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (v, d, s), g in long.groupby(["variant", "detector", "subject"], sort=False):
        r = {"variant": v, "detector": d, "subject": s, "deterministic_f1": np.nan, "seed_42": np.nan}
        r.update({f"seed_{k}": np.nan for k in SEEDS})
        if d.startswith("rule"):
            r["deterministic_f1"] = g.f1.iloc[0]
            r["mean_seeds_0_9"] = r["sd_seeds_0_9"] = np.nan
        else:
            by = g.set_index("seed").f1
            r["seed_42"] = by[REF]
            vals = [by[k] for k in SEEDS]
            r.update({f"seed_{k}": x for k, x in zip(SEEDS, vals)})
            r["mean_seeds_0_9"], r["sd_seeds_0_9"] = float(np.mean(vals)), float(np.std(vals, ddof=1))
        rows.append(r)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- Wilcoxon
B_VARIANTS = ["V1", "V2", "V3", "V4a_cal_in", "V4a_cal_out", "V4b_cal_in", "V4b_cal_out"]


def families() -> list:
    """(family, family_type, holm pairs [((va, da), (vb, db))], basis) — exactly the pre-registered families."""
    fam = []
    for v in rv.REGISTERED + ["V5_cal_in", "V5_cal_out"]:
        pairs = [((v, f"{k}_personal"), (v, f"{k}_universal")) for k in ("rule", "rf", "xgb")]
        fam.append((f"pvu__{v}", "A_personal_vs_universal" if v in rv.REGISTERED else "V5_personal_vs_universal",
                    pairs, "ten_seed"))
    for k in ("rule", "rf", "xgb"):
        fam.append((f"vs_V0_personal__{k}", "B_vs_V0_personal",
                    [((v, f"{k}_personal"), ("V0", f"{k}_personal")) for v in B_VARIANTS], "ten_seed"))
    for k in ("rule", "rf", "xgb"):
        fam.append((f"vs_V0_personal_V5__{k}", "V5_vs_V0_personal",
                    [((v, f"{k}_personal"), ("V0", f"{k}_personal")) for v in ("V5_cal_in", "V5_cal_out")],
                    "ten_seed"))
    for v in rv.REGISTERED + ["V5_cal_in", "V5_cal_out"]:
        fam.append((f"ref_seed42_pvu__{v}", "R_reference_seed42" if v in rv.REGISTERED else "V5_reference_seed42",
                    [((v, f"{k}_personal"), (v, f"{k}_universal")) for k in ("rule", "rf", "xgb")], "seed42"))
    return fam


def subject_values(long: pd.DataFrame, v: str, d: str, basis: str) -> pd.Series:
    g = long[(long.variant == v) & (long.detector == d)]
    if d.startswith("rule"):
        return g.set_index("subject").f1
    if basis == "seed42":
        return g[g.seed == REF].set_index("subject").f1
    return g[g.run_type == "robustness"].groupby("subject").f1.mean()


def wilcoxon_table(long: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for fam, ftype, pairs, basis in families():
        fr = []
        for (va, da), (vb, db) in pairs:
            r = rc.wilcoxon_pair(subject_values(long, va, da, basis), subject_values(long, vb, db, basis))
            stoch = not da.startswith("rule")
            if stoch and basis == "ten_seed":
                ga, gb = long[(long.variant == va) & (long.detector == da)], long[(long.variant == vb) & (long.detector == db)]
                single = [rc.wilcoxon_pair(ga[ga.seed == s].set_index("subject").f1,
                                           gb[gb.seed == s].set_index("subject").f1)["p_raw"] for s in SEEDS]
                mn, mxp, nb = float(np.min(single)), float(np.max(single)), int(np.sum(np.asarray(single) < 0.05))
            else:
                mn = mxp = nb = np.nan
            basis_txt = ("deterministic rule F1 (single run)" if not stoch else
                         "per-subject F1 averaged over seeds 0-9" if basis == "ten_seed" else "seed 42 per-subject F1")
            fr.append({"family": fam, "family_type": ftype, "comparison": f"{va}:{da} vs {vb}:{db}",
                       "variant_a": va, "detector_a": da, "variant_b": vb, "detector_b": db,
                       "basis": basis_txt + "; subjects = paired units", "n_seeds": 10 if stoch and basis == "ten_seed"
                       else np.nan, **r, "min_single_seed_p_raw": mn, "max_single_seed_p_raw": mxp,
                       "n_single_seed_p_below_0_05": nb})
        for x, ph in zip(fr, rc.holm([x["p_raw"] for x in fr])):
            x["p_holm"], x["holm_family_size"] = ph, len(fr)
        rows += fr
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- stress vs amusement
def confusion_three(P: Pieces):
    D = P.D
    y = rv.target(D, "three")
    pooled, per = [], []
    for v in rv.THREE_VARIANTS:
        m = rv.score_mask(D, rv.VARIANTS[v][0])
        for d in rv.ML_DETECTORS:
            for s in ALL:
                pr = P.preds(rv.detector_key(v, d, "three", s))
                base = {"variant": v, "detector": d, "run_type": run_type(d, s), "seed": s}
                for subj, mm in [("ALL", m)] + [(h, m & (D.subj == h)) for h in D.subjects]:
                    cm = confusion_matrix(y[mm], pr[mm], labels=[0, 1, 2])
                    for i, ti in enumerate(CLASSES3):
                        tot = int(cm[i].sum())
                        for j, pj in enumerate(CLASSES3):
                            r = {**base, "subject": subj, "true_class": ti, "pred_class": pj, "count": int(cm[i, j]),
                                 "row_total": tot, "row_pct": 100.0 * cm[i, j] / tot if tot else np.nan}
                            (pooled if subj == "ALL" else per).append(r)
    pooled = pd.DataFrame(pooled).drop(columns="subject")
    return pooled, pd.DataFrame(per)


def confusion_three_summary(pooled: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (v, d, ti, pj), g in pooled.groupby(["variant", "detector", "true_class", "pred_class"], sort=False):
        a = g[g.run_type == "seed42_reference"].iloc[0]
        rows.append({"variant": v, "detector": d, "true_class": ti, "pred_class": pj, "run_type": "seed42_reference",
                     "n_seeds": np.nan, "count_mean": float(a["count"]), "count_sd_across_seeds": np.nan,
                     "row_pct_mean": a.row_pct, "row_pct_sd_across_seeds": np.nan, "row_total_mean": float(a.row_total),
                     "note": "observed integer count (single run)"})
        r = g[g.run_type == "robustness"]
        assert len(r) == 10
        rows.append({"variant": v, "detector": d, "true_class": ti, "pred_class": pj, "run_type": "ten_seed",
                     "n_seeds": 10, "count_mean": r["count"].mean(), "count_sd_across_seeds": r["count"].std(ddof=1),
                     "row_pct_mean": r.row_pct.mean(), "row_pct_sd_across_seeds": r.row_pct.std(ddof=1),
                     "row_total_mean": r.row_total.mean(),
                     "note": "mean of 10 per-seed integer counts (an average, not an observed count)"})
    return pd.DataFrame(rows)


def fp_binary(P: Pieces) -> pd.DataFrame:
    D = P.D
    rows = []
    for v in rv.THREE_VARIANTS:
        m = rv.score_mask(D, rv.VARIANTS[v][0])
        for d in rv.DETECTORS:
            for s in seeds_for(d):
                pr = P.preds(rv.detector_key(v, d, "binary", s))
                for subj, mm in [("ALL", m)] + [(h, m & (D.subj == h)) for h in D.subjects]:
                    lab, p1 = D.label[mm], pr[mm] == 1
                    nb, na, ns = int((lab == 1).sum()), int((lab == 3).sum()), int((lab == 2).sum())
                    fb, fa = int((p1 & (lab == 1)).sum()), int((p1 & (lab == 3)).sum())
                    fpt = int((p1 & (lab != 2)).sum())
                    assert fb + fa == fpt, "baseline + amusement FP must equal total FP"
                    rows.append({"variant": v, "detector": d, "run_type": run_type(d, s), "seed": s,
                                 "level": "pooled" if subj == "ALL" else "subject", "subject": subj,
                                 "n_baseline": nb, "n_amusement": na, "n_stress": ns, "fp_baseline": fb,
                                 "fp_amusement": fa, "fp_total": fpt, "tp": int((p1 & (lab == 2)).sum()),
                                 "fn": int((~p1 & (lab == 2)).sum()),
                                 "fpr_baseline": fb / nb if nb else np.nan, "fpr_amusement": fa / na if na else np.nan,
                                 "fpr_non_stress": fpt / (nb + na) if nb + na else np.nan,
                                 "amusement_share_of_fp": fa / fpt if fpt else np.nan,
                                 "na_reason": "; ".join(x for x, c in (("no baseline windows", nb == 0),
                                                                       ("no amusement windows", na == 0),
                                                                       ("no false positives: share undefined",
                                                                        fpt == 0)) if c)})
    out = pd.DataFrame(rows)
    out["seed"] = out.seed.astype("Int64")
    return out


def fp_summary(fp: pd.DataFrame) -> pd.DataFrame:
    rows = []
    cols = ["fp_baseline", "fp_amusement", "fp_total", "fpr_baseline", "fpr_amusement", "amusement_share_of_fp"]
    po = fp[fp.level == "pooled"]
    for (v, d), g in po.groupby(["variant", "detector"], sort=False):
        for rt in ("deterministic", "seed42_reference", "robustness"):
            h = g[g.run_type == rt]
            if h.empty:
                continue
            r = {"variant": v, "detector": d, "run_type": "ten_seed" if rt == "robustness" else rt,
                 "n_seeds": 10 if rt == "robustness" else np.nan, "n_baseline": int(h.n_baseline.iloc[0]),
                 "n_amusement": int(h.n_amusement.iloc[0])}
            for c in cols:
                r[f"{c}_mean"] = h[c].mean()
                r[f"{c}_sd_across_seeds"] = h[c].std(ddof=1) if rt == "robustness" else np.nan
            r["note"] = ("pooled over 15 subjects; ten_seed = mean/SD of the 10 per-seed pooled values"
                         if rt == "robustness" else "pooled over 15 subjects; single run")
            rows.append(r)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- importances
def importance_per_fold(P: Pieces) -> pd.DataFrame:
    D, rows = P.D, []
    for v in rv.THREE_VARIANTS:
        for vt in ("universal", "personal"):
            for s in ALL:
                imp = P.importances(rv.detector_key(v, f"rf_{vt}", "binary", s))
                for h in D.subjects:
                    x = pd.Series(imp[h], index=D.F)
                    rk = x.rank(ascending=False, method="min").astype(int)
                    for f in D.F:
                        rows.append({"variant": v, "seed": s, "run_type": run_type("rf", s), "held_out_subject": h,
                                     "variant_type": vt, "feature": f, "importance": float(x[f]),
                                     "rank_in_fold": int(rk[f])})
    return pd.DataFrame(rows)


def _mean_pairwise_spearman(M: np.ndarray):
    vals = []
    for i, j in combinations(range(len(M)), 2):
        if np.ptp(M[i]) == 0 or np.ptp(M[j]) == 0:
            continue
        vals.append(spearmanr(M[i], M[j]).statistic)
    return (float(np.mean(vals)) if vals else np.nan), len(vals), len(list(combinations(range(len(M)), 2)))


def importance_summary(imp: pd.DataFrame, features: list) -> pd.DataFrame:
    rows = []
    for (v, vt), g in imp.groupby(["variant", "variant_type"], sort=False):
        m42 = g[g.seed == REF].pivot(index="held_out_subject", columns="feature", values="importance")[features]
        r10 = g[g.run_type == "robustness"]
        avg = r10.groupby(["held_out_subject", "feature"]).importance.mean().unstack()[features]   # 15 x 14
        seed_fold_mean = r10.groupby(["seed", "feature"]).importance.mean().unstack()[features]   # 10 x 14
        rk42 = m42.rank(axis=1, ascending=False, method="min")
        rkav = avg.rank(axis=1, ascending=False, method="min")
        sp42, n42, npairs = _mean_pairwise_spearman(m42.values)
        spav, nav, _ = _mean_pairwise_spearman(avg.values)
        for f in features:
            rows.append({"variant": v, "variant_type": vt, "feature": f, "n_folds": len(m42),
                         "seed42_mean": m42[f].mean(), "seed42_sd_folds": m42[f].std(ddof=1),
                         "seed42_min_fold": m42[f].min(), "seed42_max_fold": m42[f].max(),
                         "seed42_median_rank": rk42[f].median(),
                         "tenseed_mean": avg[f].mean(), "tenseed_sd_folds": avg[f].std(ddof=1),
                         "tenseed_min_fold": avg[f].min(), "tenseed_max_fold": avg[f].max(),
                         "tenseed_median_rank": rkav[f].median(),
                         "tenseed_sd_across_seeds_of_fold_mean": seed_fold_mean[f].std(ddof=1),
                         "seed42_mean_pairwise_spearman": sp42, "seed42_n_defined_pairs": n42,
                         "tenseed_mean_pairwise_spearman": spav, "tenseed_n_defined_pairs": nav,
                         "n_fold_pairs": npairs,
                         "note": "tenseed_* = per fold mean over seeds 0-9, then across the 15 subject-indexed folds; "
                                 "ranks 1 = largest, ties = min; Spearman over 105 fold pairs, constant vectors "
                                 "excluded; impurity importance is not causal evidence"})
    return pd.DataFrame(rows)


def importance_figure(imp: pd.DataFrame, variant: str, order: list, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    g = imp[(imp.variant == variant) & (imp.seed == REF)]
    rng = np.random.default_rng(0)                        # jitter only (visual), fixed
    fig, axes = plt.subplots(1, 2, figsize=(7.16, 3.9), sharey=True)
    ypos = {f: i for i, f in enumerate(order)}
    shared = imp[(imp.variant.isin(rv.THREE_VARIANTS)) & (imp.seed == REF)]
    xmax = shared.importance.max() * 1.05                 # identical x range in the V0 and V3 figures
    for ax, vt in zip(axes, ("universal", "personal")):
        h = g[g.variant_type == vt]
        for f in order:
            x = h[h.feature == f].importance.values
            y = ypos[f] + rng.uniform(-0.18, 0.18, len(x))
            ax.scatter(x, y, s=9, color="#6b8fb5", alpha=0.75, linewidths=0, zorder=2,
                       label="fold (n = 15)" if f == order[0] else None)
            ax.scatter([x.mean()], [ypos[f]], marker="D", s=26, color="#1f2d3d", zorder=3,
                       label="mean over folds" if f == order[0] else None)
        ax.set_yticks(range(len(order)))
        ax.set_yticklabels([FEATURE_LABELS[f] for f in order], fontsize=8)
        ax.set_xlim(0, xmax)
        ax.set_xlabel(f"RF impurity importance ({vt} features)", fontsize=8.5)
        ax.tick_params(axis="x", labelsize=7.5)
        ax.grid(axis="x", alpha=0.3, zorder=0)
        ax.set_ylim(-0.6, len(order) - 0.4)
    axes[0].legend(fontsize=7, loc="lower right", frameon=False)
    fig.tight_layout()
    fig.savefig(path, dpi=300, bbox_inches="tight")
    fig.savefig(path.with_suffix(".pdf"), bbox_inches="tight")
    plt.close(fig)


# ----------------------------------------------------------------------------- sensitivity + diagnostics
def sensitivity(P: Pieces, long: pd.DataFrame):
    D = P.D
    rows = []
    for d in rv.DETECTORS:
        s = None if d.startswith("rule") else REF
        prim = long[(long.variant == "V3") & (long.detector == d) & (long.run_type != "robustness")].set_index("subject")
        strict = P.scored(rv.detector_key("V3_strict", d, "binary", s), "strict").set_index("subject")
        for h in D.subjects:
            te = D.subj == h
            rows.append({"detector": d, "run_type": run_type(d, s), "seed": s, "subject": h,
                         "n_windows_primary": int(prim.n_windows[h]), "n_windows_strict": int(strict.n_windows[h]),
                         "n_excluded_overlap": int((te & ~D.calib & D.overlap).sum()),
                         "n_train_rows_primary_fold": int(rv.train_mask(D, "cal_out", h).sum()),
                         "n_train_rows_strict_fold": int(rv.train_mask(D, "strict", h).sum()),
                         "f1_primary_v3": prim.f1[h], "f1_strict": strict.f1[h],
                         "f1_diff_strict_minus_primary": strict.f1[h] - prim.f1[h],
                         "accuracy_primary_v3": prim.accuracy[h], "accuracy_strict": strict.accuracy[h],
                         "accuracy_diff_strict_minus_primary": strict.accuracy[h] - prim.accuracy[h]})
    per = pd.DataFrame(rows)
    per["seed"] = per.seed.astype("Int64")
    summ = []
    for d, g in per.groupby("detector", sort=False):
        summ.append({"detector": d, "run_type": g.run_type.iloc[0], "n_subjects": len(g),
                     "n_windows_primary_total": int(g.n_windows_primary.sum()),
                     "n_windows_strict_total": int(g.n_windows_strict.sum()),
                     "n_excluded_overlap_total": int(g.n_excluded_overlap.sum()),
                     "n_calibration_windows_excluded_both": int(D.calib.sum()),
                     "mean_train_rows_primary_per_fold": g.n_train_rows_primary_fold.mean(),
                     "mean_train_rows_strict_per_fold": g.n_train_rows_strict_fold.mean(),
                     "f1_mean_primary_v3": g.f1_primary_v3.mean(), "f1_subject_sd_primary_v3": g.f1_primary_v3.std(ddof=1),
                     "f1_mean_strict": g.f1_strict.mean(), "f1_subject_sd_strict": g.f1_strict.std(ddof=1),
                     "f1_mean_diff": g.f1_diff_strict_minus_primary.mean(),
                     "f1_median_diff": g.f1_diff_strict_minus_primary.median(),
                     "n_subjects_f1_changed": int((g.f1_diff_strict_minus_primary != 0).sum()),
                     "accuracy_mean_primary_v3": g.accuracy_primary_v3.mean(),
                     "accuracy_mean_strict": g.accuracy_strict.mean(),
                     "note": "sensitivity analysis (seed 42 / deterministic rules); exclusion reasons: calib windows "
                             "(both) + windows overlapping [baseline onset, +300 s) (strict only); still non-causal "
                             "features; does not replace the primary V3 results"})
    return per, pd.DataFrame(summ)


EXPLAIN = {"V0": "published: own calib mean/SD, whole-session 10 % SD floor (transductive)",
           "V1": "own calib mean/SD, training-only floor 0.1 x median training whole-session SD",
           "V4a": "own calib mean, training-population calib scale",
           "V4b": "common positive affine map (population calib mean/scale): tree/quantile results expected equal to "
                  "universal in exact arithmetic; differences = finite-precision / binning effects",
           "V5": "common positive affine map (pooled training mean/SD, Chai et al. global-train): expected equal to "
                 "universal in exact arithmetic; differences = finite-precision / binning effects"}


def diagnostics(P: Pieces) -> pd.DataFrame:
    D = P.D
    base = pd.read_csv(rv.PARTIAL / "diagnostics_folds.csv")
    add = []
    for _, r in base.iterrows():
        v, h = r.variant, r.held_out_subject
        m = rv.score_mask(D, r.policy) & (D.subj == h)
        y = (D.label[m] == 2).astype(int)
        x = {"variant": v, "held_out_subject": h}
        seeds = [REF] if v == "V3_strict" else ALL
        for k in ("rule", "rf", "xgb"):
            ss = [None] if k == "rule" else seeds
            mis, dif = {}, {}
            for s in ss:
                pp = P.preds(rv.detector_key(v, f"{k}_personal", "binary", s))[m]
                pu = P.preds(rv.detector_key(v, f"{k}_universal", "binary", s))[m]
                from sklearn.metrics import f1_score
                mis[s] = int((pp != pu).sum())
                dif[s] = f1_score(y, pp, zero_division=0) - f1_score(y, pu, zero_division=0)
            if k == "rule":
                x["rule_pred_mismatch_vs_universal"], x["rule_f1_diff_vs_universal"] = mis[None], dif[None]
            else:
                x[f"{k}_pred_mismatch_vs_universal_seed42"] = mis[REF]
                x[f"{k}_f1_diff_vs_universal_seed42"] = dif[REF]
                x[f"{k}_pred_mismatch_vs_universal_seeds0_9_total"] = sum(mis[s] for s in SEEDS) if v != "V3_strict" else np.nan
                x[f"{k}_f1_diff_vs_universal_mean_seeds0_9"] = (float(np.mean([dif[s] for s in SEEDS]))
                                                                if v != "V3_strict" else np.nan)
        x["explanation"] = EXPLAIN[r["transform"]] + ("; " + LIMITATION if v != "V3_strict" else
                                                    "; strict calibration-overlap sensitivity (seed 42 only)")
        add.append(x)
    return base.merge(pd.DataFrame(add), on=["variant", "held_out_subject"], how="left", validate="1:1")


# ----------------------------------------------------------------------------- manuscript tables (local helper)
def manuscript_tables(summary: pd.DataFrame) -> str:
    lines = ["# Round 2 manuscript tables (3 dp; source round2_summary_binary.csv)", ""]
    for rt, title in (("seed42_reference", "Seed 42 / deterministic rules: F1 mean ± subject SD"),
                      ("ten_seed", "Ten seeds (0-9): F1 mean ± across-seed SD (rules: deterministic, subject SD)")):
        lines += [f"## {title}", "", "| variant | " + " | ".join(rv.DETECTORS) + " |",
                  "|---|" + "---|" * len(rv.DETECTORS)]
        for v in rv.MAIN_VARIANTS:
            cells = []
            for d in rv.DETECTORS:
                want = "deterministic" if d.startswith("rule") else rt
                r = summary[(summary.variant == v) & (summary.detector == d) & (summary.run_type == want)].iloc[0]
                sd = r.f1_within_seed_subject_sd if want != "ten_seed" else r.f1_sd_across_seeds
                cells.append(f"{r.f1_mean:.3f} ± {sd:.3f}")
            lines.append(f"| {v} | " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)


# ----------------------------------------------------------------------------- build
def build() -> dict:
    D = rv.Data()
    P = Pieces(D)
    OUT.mkdir(parents=True, exist_ok=True)
    long = binary_long(P, rv.MAIN_VARIANTS)
    per_seed = per_seed_table(long)
    summary = summary_table(per_seed)
    files = {"round2_per_subject_binary.csv": long, "round2_per_seed_binary.csv": per_seed,
             "round2_summary_binary.csv": summary, "round2_per_subject_f1_wide.csv": wide_table(long),
             "round2_wilcoxon_binary.csv": wilcoxon_table(long), "round2_variant_diagnostics.csv": diagnostics(P)}
    pooled, per3 = confusion_three(P)
    fp = fp_binary(P)
    imp = importance_per_fold(P)
    sens_per, sens_sum = sensitivity(P, long)
    files.update({"round2_confusion_three_pooled.csv": pooled, "round2_confusion_three_per_subject.csv": per3,
                  "round2_confusion_three_summary.csv": confusion_three_summary(pooled),
                  "round2_fp_by_condition_binary.csv": fp, "round2_fp_by_condition_binary_summary.csv": fp_summary(fp),
                  "round2_rf_importance_per_fold.csv": imp,
                  "round2_rf_importance_summary.csv": importance_summary(imp, D.F),
                  "round2_calibration_overlap_sensitivity_per_subject.csv": sens_per,
                  "round2_calibration_overlap_sensitivity_summary.csv": sens_sum})
    for f, df in files.items():
        rc.atomic_write_csv(df, OUT / f)
    s42u = imp[(imp.variant == "V0") & (imp.seed == REF) & (imp.variant_type == "universal")]
    order = s42u.groupby("feature").importance.mean().sort_values().index.tolist()   # same order in both figures
    importance_figure(imp, "V0", order, OUT / FIGURES[0])
    importance_figure(imp, "V3", order, OUT / FIGURES[1])
    (rv.PARTIAL / "manuscript_tables.md").write_text(manuscript_tables(summary), encoding="utf-8")
    return {f: len(df) for f, df in files.items()}


# ----------------------------------------------------------------------------- independent verification
def verify() -> dict:
    R = {f: pd.read_csv(OUT / f) for f in EXPECTED_ROWS}
    res = {"row_counts": {f: len(d) for f, d in R.items()},
           "row_counts_ok": all(len(R[f]) == n for f, n in EXPECTED_ROWS.items())}
    L = R["round2_per_subject_binary.csv"]
    res["registered_logical_rows"] = int((L.variant_group == "registered").sum())       # must be 5520
    res["no_duplicate_keys"] = bool(
        not L.duplicated(["variant", "detector", "seed", "subject"]).any()
        and not R["round2_per_seed_binary.csv"].duplicated(["variant", "detector", "seed"]).any()
        and not R["round2_summary_binary.csv"].duplicated(["variant", "detector", "run_type"]).any()
        and not R["round2_rf_importance_per_fold.csv"].duplicated(
            ["variant", "seed", "held_out_subject", "variant_type", "feature"]).any())
    st = L[L.kind != "rule"]
    res["coverage_ok"] = bool(st.groupby(["variant", "detector"]).seed.nunique().eq(11).all()
                              and L.groupby(["variant", "detector", "seed"], dropna=False).subject.nunique().eq(15).all()
                              and L[L.kind == "rule"].seed.isna().all() and L.variant.nunique() == 10
                              and sorted(st.seed.unique().tolist()) == sorted(ALL))
    res["metrics_in_0_1_finite"] = bool(np.isfinite(L[["f1", "accuracy"]].values).all()
                                        and L[["f1", "accuracy"]].stack().between(0, 1).all())
    res["n_windows_total_per_run_1806"] = bool(L.groupby(["variant", "detector", "seed"], dropna=False)
                                               .n_windows.sum().eq(1806).all())
    res["matched_windows_across_variants"] = bool(L.groupby("subject").window_hash.nunique().eq(1).all())
    # per-seed and summary recomputed with the statistics module
    mx = 0.0
    PS = R["round2_per_seed_binary.csv"]
    PSi = PS.assign(seed=PS.seed.fillna(-1)).set_index(["variant", "detector", "seed"])
    for (v, d, s), g in L.assign(seed=L.seed.fillna(-1)).groupby(["variant", "detector", "seed"]):
        r = PSi.loc[(v, d, s)]
        mx = max(mx, abs(statistics.fmean(g.f1) - r.f1_mean), abs(statistics.stdev(g.f1) - r.f1_within_seed_subject_sd),
                 abs(statistics.fmean(g.accuracy) - r.accuracy_mean),
                 abs(statistics.stdev(g.accuracy) - r.accuracy_within_seed_subject_sd))
    res["per_seed_recompute_max_abs_diff"] = mx
    S = R["round2_summary_binary.csv"]
    mx, sep_ok = 0.0, True
    for (v, d), g in PS.groupby(["variant", "detector"]):
        rob = g[g.run_type == "robustness"]
        if len(rob):
            sep_ok &= sorted(rob.seed.astype(int).tolist()) == SEEDS
            t = S[(S.variant == v) & (S.detector == d) & (S.run_type == "ten_seed")].iloc[0]
            mx = max(mx, abs(statistics.fmean(rob.f1_mean) - t.f1_mean),
                     abs(statistics.stdev(rob.f1_mean) - t.f1_sd_across_seeds),
                     abs(statistics.fmean(rob.accuracy_mean) - t.accuracy_mean),
                     abs(statistics.stdev(rob.accuracy_mean) - t.accuracy_sd_across_seeds))
            ref = g[g.run_type == "seed42_reference"].iloc[0]
            t42 = S[(S.variant == v) & (S.detector == d) & (S.run_type == "seed42_reference")].iloc[0]
            mx = max(mx, abs(ref.f1_mean - t42.f1_mean))
    res["summary_recompute_max_abs_diff"] = mx
    res["reference_vs_robustness_separated"] = bool(sep_ok and S[S.run_type != "ten_seed"].f1_sd_across_seeds.isna().all()
                                                    and S.run_type.value_counts().to_dict() ==
                                                    {"seed42_reference": 40, "ten_seed": 40, "deterministic": 20})
    # V0 seed 42 vs published
    pub = pd.read_csv(rc.BASELINE_OUT / "per_subject_binary.csv").rename(columns={"method": "detector"})
    v0 = L[(L.variant == "V0") & (L.run_type != "robustness")].merge(pub, on=["detector", "subject"], suffixes=("", "_p"))
    res["v0_seed42_vs_published_max_abs_diff"] = float(max((v0.f1 - v0.f1_p).abs().max(),
                                                           (v0.accuracy - v0.accuracy_p).abs().max())) if len(v0) == 90 else np.inf
    # wide vs long
    W = R["round2_per_subject_f1_wide.csv"]
    Li = L.assign(seed=L.seed.fillna(-1)).set_index(["variant", "detector", "subject", "seed"]).f1
    mx = 0.0
    for _, r in W.iterrows():
        if r.detector.startswith("rule"):
            mx = max(mx, abs(r.deterministic_f1 - Li[(r.variant, r.detector, r.subject, -1)]))
        else:
            vals = [Li[(r.variant, r.detector, r.subject, s)] for s in SEEDS]
            mx = max(mx, abs(r.seed_42 - Li[(r.variant, r.detector, r.subject, REF)]),
                     max(abs(r[f"seed_{s}"] - x) for s, x in zip(SEEDS, vals)),
                     abs(r.mean_seeds_0_9 - statistics.fmean(vals)), abs(r.sd_seeds_0_9 - statistics.stdev(vals)))
    res["wide_vs_long_max_abs_diff"] = mx
    # Wilcoxon: scipy directly from the wide table; Holm recomputed; family sizes
    WI = R["round2_wilcoxon_binary.csv"]
    Wi = W.set_index(["variant", "detector", "subject"])
    subs = sorted(W.subject.unique(), key=rc.subj_key)
    mx = 0.0
    for _, r in WI.iterrows():
        col = lambda v, d: ("deterministic_f1" if d.startswith("rule") else
                            "seed_42" if r.family.startswith("ref_") else "mean_seeds_0_9")
        a = np.array([Wi.loc[(r.variant_a, r.detector_a, s), col(r.variant_a, r.detector_a)] for s in subs])
        b = np.array([Wi.loc[(r.variant_b, r.detector_b, s), col(r.variant_b, r.detector_b)] for s in subs])
        if np.all(a == b):
            mx = max(mx, abs(r.p_raw - 1.0)) + (0.0 if pd.isna(r.W) else 1.0)
            continue
        t = wilcoxon(a, b, alternative="two-sided", method="auto")
        mx = max(mx, abs(t.pvalue - r.p_raw), abs(t.statistic - r.W))
    for fam, g in WI.groupby("family"):
        mx = max(mx, float(np.abs(rc.holm(g.p_raw.values) - g.p_holm.values).max()))
    res["wilcoxon_recompute_max_abs_diff"] = mx
    fs = WI.groupby("family_type").holm_family_size.agg(["min", "max", "size"]).to_dict("index")
    res["wilcoxon_families_ok"] = bool(
        (WI.n_subjects == 15).all() and fs["A_personal_vs_universal"] == {"min": 3, "max": 3, "size": 24}
        and fs["B_vs_V0_personal"] == {"min": 7, "max": 7, "size": 21}
        and fs["R_reference_seed42"] == {"min": 3, "max": 3, "size": 24})
    # three-class confusion totals
    C, CS = R["round2_confusion_three_pooled.csv"], R["round2_confusion_three_per_subject.csv"]
    tot = C.groupby(["variant", "detector", "seed"])["count"].sum()
    rt = C.groupby(["variant", "detector", "seed", "true_class"])["count"].sum().unstack()
    agg = CS.groupby(["variant", "detector", "seed", "true_class", "pred_class"])["count"].sum()
    Ci = C.set_index(["variant", "detector", "seed", "true_class", "pred_class"])["count"]
    res["confusion_three_totals_ok"] = bool(tot.eq(1806).all() and rt.baseline.eq(869).all() and rt.stress.eq(614).all()
                                            and rt.amusement.eq(323).all() and (agg.sort_index() == Ci.sort_index()).all()
                                            and C.groupby(["variant", "detector"]).seed.nunique().eq(11).all())
    # FP decomposition
    F = R["round2_fp_by_condition_binary.csv"]
    po, su = F[F.level == "pooled"], F[F.level == "subject"]
    sums = su.assign(seed=su.seed.fillna(-1)).groupby(["variant", "detector", "seed"])[
        ["fp_baseline", "fp_amusement", "fp_total", "n_baseline", "n_amusement"]].sum()
    poi = po.assign(seed=po.seed.fillna(-1)).set_index(["variant", "detector", "seed"])[sums.columns]
    Lb = L.assign(seed=L.seed.fillna(-1)).set_index(["variant", "detector", "seed", "subject"])
    sub_err = []
    for _, r in su.iterrows():                     # FP + FN = errors implied by the per-subject accuracy
        a = Lb.loc[(r.variant, r.detector, -1 if pd.isna(r.seed) else r.seed, r.subject)]
        sub_err.append(abs(a.n_windows * (1 - a.accuracy) - (r.fp_total + r.fn)))
    res["fp_decomposition_ok"] = bool((F.fp_baseline + F.fp_amusement == F.fp_total).all()
                                      and (sums.sort_index() == poi.sort_index()).all().all()
                                      and po.n_baseline.eq(869).all() and po.n_amusement.eq(323).all()
                                      and po.n_stress.eq(614).all() and max(sub_err) < 1e-9)
    res["amusement_prevalence_scored"] = 323 / 1806
    # importances
    I = R["round2_rf_importance_per_fold.csv"]
    sums_i = I.groupby(["variant", "seed", "held_out_subject", "variant_type"]).importance.sum()
    res["importance_ok"] = bool(np.isfinite(I.importance).all() and (I.importance >= 0).all()
                                and (np.abs(sums_i - 1) <= 1e-9).all()
                                and I.groupby(["variant", "seed", "held_out_subject", "variant_type"]).size().eq(14).all())
    res["importance_degenerate_models"] = int((sums_i == 0).sum())
    pimp = pd.read_csv(rc.BASELINE_OUT / "feature_importance_binary.csv", index_col=0)
    v42 = I[(I.variant == "V0") & (I.seed == REF)].groupby(["variant_type", "feature"]).importance.mean()
    res["importance_v0_seed42_vs_published_max_abs_diff"] = float(max(
        abs(v42[(vt, f)] - pimp.loc[f, vt]) for vt in ("universal", "personal") for f in pimp.index))
    IS = R["round2_rf_importance_summary.csv"].set_index(["variant", "variant_type", "feature"])
    mx = 0.0
    for (v, vt, f), g in I.groupby(["variant", "variant_type", "feature"]):
        s42 = g[g.seed == REF].importance.tolist()
        av = g[g.seed != REF].groupby("held_out_subject").importance.mean().tolist()
        sm = g[g.seed != REF].groupby("seed").importance.mean().tolist()
        r = IS.loc[(v, vt, f)]
        mx = max(mx, abs(statistics.fmean(s42) - r.seed42_mean), abs(statistics.stdev(s42) - r.seed42_sd_folds),
                 abs(statistics.fmean(av) - r.tenseed_mean), abs(statistics.stdev(av) - r.tenseed_sd_folds),
                 abs(statistics.stdev(sm) - r.tenseed_sd_across_seeds_of_fold_mean))
    res["importance_summary_recompute_max_abs_diff"] = mx
    # sensitivity
    SP = R["round2_calibration_overlap_sensitivity_per_subject.csv"]
    res["sensitivity_counts_ok"] = bool(SP.groupby("detector").n_windows_strict.sum().eq(1756).all()
                                        and SP.groupby("detector").n_excluded_overlap.sum().eq(50).all()
                                        and (SP.n_windows_primary - SP.n_windows_strict == SP.n_excluded_overlap).all())
    # diagnostics
    DG = R["round2_variant_diagnostics.csv"]
    res["diagnostics_ok"] = bool((DG[DG.policy != "cal_in"].n_train_calib_rows == 0).all()
                                 and (DG[DG.policy == "strict"].n_train_overlap_rows == 0).all()
                                 and DG.groupby("variant").held_out_subject.nunique().eq(15).all())
    # figures
    from PIL import Image
    figs = {}
    for f in FIGURES:
        p = OUT / f
        if p.exists():
            im = Image.open(p)
            figs[f] = {"size_px": im.size, "dpi": [round(x) for x in im.info.get("dpi", (0, 0))]}
    res["figures"] = figs
    res["figures_ok"] = bool(len(figs) == 2 and all(v["dpi"] == [300, 300] for v in figs.values()))
    verify_extended(R, res)
    diffs = [res[k] for k in res if k.endswith("max_abs_diff")]
    res["all_ok"] = bool(res["row_counts_ok"] and res["registered_logical_rows"] == 5520 and res["no_duplicate_keys"]
                         and res["coverage_ok"] and res["metrics_in_0_1_finite"] and res["n_windows_total_per_run_1806"]
                         and res["matched_windows_across_variants"] and res["reference_vs_robustness_separated"]
                         and res["wilcoxon_families_ok"] and res["confusion_three_totals_ok"]
                         and res["fp_decomposition_ok"] and res["importance_ok"] and res["sensitivity_counts_ok"]
                         and res["diagnostics_ok"] and res["figures_ok"] and res["extended_ok"]
                         and max(diffs) <= 1e-12)
    (rv.PARTIAL / "round2_verification.json").write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps(res, indent=2, default=str), flush=True)
    return res


def verify_extended(R: dict, res: dict) -> None:
    """Second layer: recompute the remaining summaries with independent code (statistics module / plain counts), and
    re-score every binary row and three-class count directly from the checkpoint predictions."""
    ok = []
    sd = statistics.stdev
    D = rv.Data()
    P = Pieces(D)
    # 1. every binary per-subject row from TP/FP/FN of the stored predictions
    L = R["round2_per_subject_binary.csv"]
    mx, cache = 0.0, {}
    for r in L.itertuples():
        k = (r.compute_key, r.policy, r.subject)
        key = rv.detector_key(r.variant, r.detector, "binary", None if r.kind == "rule" else int(r.seed))
        assert key.name == r.compute_key
        if k not in cache:
            m = rv.score_mask(D, r.policy) & (D.subj == r.subject)
            p, y = P.preds(key)[m] == 1, D.label[m] == 2
            tp, wrong = int((p & y).sum()), int((p != y).sum())
            cache[k] = (int(m.sum()), 2 * tp / (2 * tp + wrong) if (2 * tp + wrong) else 0.0, float((p == y).mean()))
        n, f1, acc = cache[k]
        mx = max(mx, abs(n - r.n_windows), abs(f1 - r.f1), abs(acc - r.accuracy))
    res["ext_binary_rows_from_predictions_max_abs_diff"] = mx
    # 2. three-class counts (pooled and per subject) from predictions
    C = R["round2_confusion_three_pooled.csv"]
    CP = R["round2_confusion_three_per_subject.csv"]
    code = {"baseline": 1, "stress": 2, "amusement": 3}
    pc = {"baseline": 0, "stress": 1, "amusement": 2}
    bad = 0
    for df in (C, CP):
        for r in df.to_dict("records"):
            m = rv.score_mask(D, rv.VARIANTS[r["variant"]][0])
            if "subject" in r:
                m = m & (D.subj == r["subject"])
            pr = P.preds(rv.detector_key(r["variant"], r["detector"], "three", int(r["seed"])))
            bad += int(((D.label[m] == code[r["true_class"]]) & (pr[m] == pc[r["pred_class"]])).sum() != r["count"])
    res["ext_confusion_cells_mismatched"] = bad
    ok.append(bad == 0)
    # 3. confusion summary
    CS = R["round2_confusion_three_summary.csv"]
    mx = 0.0
    for r in CS.itertuples():
        g = C[(C.variant == r.variant) & (C.detector == r.detector) & (C.true_class == r.true_class)
              & (C.pred_class == r.pred_class)]
        if r.run_type == "ten_seed":
            h = g[g.seed != REF]
            c, p = h["count"].tolist(), h.row_pct.tolist()
            mx = max(mx, abs(statistics.fmean(c) - r.count_mean), abs(sd(c) - r.count_sd_across_seeds),
                     abs(statistics.fmean(p) - r.row_pct_mean), abs(sd(p) - r.row_pct_sd_across_seeds))
        else:
            h = g[g.seed == REF]
            mx = max(mx, abs(h["count"].iloc[0] - r.count_mean), abs(h.row_pct.iloc[0] - r.row_pct_mean))
    res["ext_confusion_summary_max_abs_diff"] = mx
    # 4. FP summary
    F, FS = R["round2_fp_by_condition_binary.csv"], R["round2_fp_by_condition_binary_summary.csv"]
    mx = 0.0
    for r in FS.to_dict("records"):
        g = F[(F.level == "pooled") & (F.variant == r["variant"]) & (F.detector == r["detector"])]
        g = g[g.run_type == ("robustness" if r["run_type"] == "ten_seed" else r["run_type"])]
        vals = {"fp_baseline": g.fp_baseline, "fp_amusement": g.fp_amusement, "fp_total": g.fp_total,
                "fpr_baseline": g.fp_baseline / g.n_baseline, "fpr_amusement": g.fp_amusement / g.n_amusement,
                "amusement_share_of_fp": g.fp_amusement / g.fp_total}
        for c, v in vals.items():
            v = v.tolist()
            mx = max(mx, abs(statistics.fmean(v) - r[c + "_mean"]))
            if r["run_type"] == "ten_seed":
                mx = max(mx, abs(sd(v) - r[c + "_sd_across_seeds"]))
    res["ext_fp_summary_max_abs_diff"] = mx
    # 5. sensitivity per-subject values and summary
    SP = R["round2_calibration_overlap_sensitivity_per_subject.csv"]
    SS = R["round2_calibration_overlap_sensitivity_summary.csv"]
    mx = 0.0
    for r in SP.itertuples():
        prim = L[(L.variant == "V3") & (L.detector == r.detector) & (L.run_type != "robustness")
                 & (L.subject == r.subject)].iloc[0]
        key = rv.detector_key("V3_strict", r.detector, "binary", None if r.detector.startswith("rule") else REF)
        m = rv.score_mask(D, "strict") & (D.subj == r.subject)
        p, y = P.preds(key)[m] == 1, D.label[m] == 2
        tp, wrong = int((p & y).sum()), int((p != y).sum())
        f1 = 2 * tp / (2 * tp + wrong) if (2 * tp + wrong) else 0.0
        mx = max(mx, abs(prim.f1 - r.f1_primary_v3), abs(f1 - r.f1_strict), abs(int(m.sum()) - r.n_windows_strict),
                 abs((r.f1_strict - r.f1_primary_v3) - r.f1_diff_strict_minus_primary))
    for r in SS.itertuples():
        g = SP[SP.detector == r.detector]
        a, b, d = g.f1_primary_v3.tolist(), g.f1_strict.tolist(), g.f1_diff_strict_minus_primary.tolist()
        mx = max(mx, abs(statistics.fmean(a) - r.f1_mean_primary_v3), abs(statistics.fmean(b) - r.f1_mean_strict),
                 abs(sd(a) - r.f1_subject_sd_primary_v3), abs(sd(b) - r.f1_subject_sd_strict),
                 abs(statistics.fmean(d) - r.f1_mean_diff), abs(statistics.median(d) - r.f1_median_diff),
                 abs(statistics.fmean(g.accuracy_strict) - r.accuracy_mean_strict),
                 abs(statistics.fmean(g.accuracy_primary_v3) - r.accuracy_mean_primary_v3),
                 abs(int(g.n_windows_strict.sum()) - r.n_windows_strict_total))
    res["ext_sensitivity_max_abs_diff"] = mx
    # 6. importance ranks, min/max, median rank, mean pairwise Spearman
    I = R["round2_rf_importance_per_fold.csv"]
    IS = R["round2_rf_importance_summary.csv"].set_index(["variant", "variant_type", "feature"])
    bad = 0
    for _, g in I.groupby(["variant", "seed", "held_out_subject", "variant_type"]):
        v = g.importance.to_numpy()
        bad += int(sum(1 + int((v > x).sum()) != k for x, k in zip(v, g.rank_in_fold)))
    res["ext_rank_mismatches"] = bad
    ok.append(bad == 0)
    mx = 0.0
    for (v, vt), g in I.groupby(["variant", "variant_type"]):
        m42 = g[g.seed == REF].pivot(index="held_out_subject", columns="feature", values="importance")
        avg = g[g.seed != REF].groupby(["held_out_subject", "feature"]).importance.mean().unstack()
        for name, M in (("seed42", m42), ("tenseed", avg)):
            rk = np.array([[1 + int((row > x).sum()) for x in row] for row in M.to_numpy()])
            rows = [M.iloc[i].rank().tolist() for i in range(len(M))]
            rho = statistics.fmean(statistics.correlation(rows[i], rows[j]) for i, j in combinations(range(len(M)), 2))
            for k, f in enumerate(M.columns):
                r = IS.loc[(v, vt, f)]
                mx = max(mx, abs(M[f].min() - r[name + "_min_fold"]), abs(M[f].max() - r[name + "_max_fold"]),
                         abs(statistics.median(rk[:, k].tolist()) - r[name + "_median_rank"]),
                         abs(rho - r[name + "_mean_pairwise_spearman"]))
    res["ext_importance_ranks_spearman_max_abs_diff"] = mx
    # 7. Wilcoxon descriptive columns + near-tie robustness (differences rounded to 12 dp)
    WI = R["round2_wilcoxon_binary.csv"]
    mx, near = 0.0, []
    p_round = WI.p_raw.copy()
    for i, r in WI.iterrows():
        basis = "seed42" if r.family.startswith("ref_") else "ten_seed"
        a = subject_values(L, r.variant_a, r.detector_a, basis)
        b = subject_values(L, r.variant_b, r.detector_b, basis)
        d = (a - b.loc[a.index]).to_numpy(float)
        q = np.round(d, 12)
        nz_raw, nz = np.abs(d[d != 0]), np.abs(q[q != 0])
        n_zero, n_tied = int((d == 0).sum()), int(len(nz_raw) - len(np.unique(nz_raw)))
        mx = max(mx, abs(statistics.median(d.tolist()) - r.median_diff_f1),
                 abs(statistics.fmean(d.tolist()) - r.mean_diff_f1), abs(n_zero - r.n_zero_diffs),
                 abs(n_tied - r.n_tied_abs_diffs))
        if pd.notna(r.min_single_seed_p_raw):
            ps = []
            for s in SEEDS:
                x = L[(L.variant == r.variant_a) & (L.detector == r.detector_a) & (L.seed == s)].set_index("subject").f1
                z = L[(L.variant == r.variant_b) & (L.detector == r.detector_b) & (L.seed == s)].set_index("subject").f1
                dd = (x - z.loc[x.index]).to_numpy(float)
                ps.append(1.0 if np.all(dd == 0) else float(wilcoxon(dd, alternative="two-sided", method="auto").pvalue))
            mx = max(mx, abs(min(ps) - r.min_single_seed_p_raw), abs(max(ps) - r.max_single_seed_p_raw),
                     abs(sum(p < 0.05 for p in ps) - r.n_single_seed_p_below_0_05))
        n_zero_q, n_tied_q = int((q == 0).sum()), int(len(nz) - len(np.unique(nz)))
        if (n_zero_q, n_tied_q) != (n_zero, n_tied):
            p2 = 1.0 if len(nz) == 0 else float(wilcoxon(q, alternative="two-sided", method="auto").pvalue)
            p_round[i] = p2
            near.append({"family": r.family, "comparison": r.comparison, "zeros_ties_reported": [n_zero, n_tied],
                         "zeros_ties_rounded_12dp": [n_zero_q, n_tied_q], "p_raw_reported": float(r.p_raw),
                         "p_raw_diffs_rounded_12dp": p2})
    holm_r = WI.p_holm.copy()
    for _, g in WI.groupby("family"):
        holm_r.loc[g.index] = rc.holm(p_round.loc[g.index].to_numpy())
    res["ext_wilcoxon_descriptives_max_abs_diff"] = mx
    res["ext_wilcoxon_near_tie_comparisons"] = near
    res["ext_wilcoxon_significance_changes_after_rounding"] = int(
        (((holm_r < 0.05) != (WI.p_holm < 0.05)) | ((p_round < 0.05) != (WI.p_raw < 0.05))).sum())
    res["ext_wilcoxon_min_p_holm_reported"] = float(WI.p_holm.min())
    res["ext_wilcoxon_min_p_holm_rounded_12dp"] = float(holm_r.min())
    # 8. non-finite audit: no infinities; every column containing NA is listed
    inf, na = {}, {}
    for f, d in R.items():
        n_inf = int(np.isinf(d.select_dtypes("number").to_numpy(float)).sum())
        if n_inf:
            inf[f] = n_inf
        cols = {c: int(d[c].isna().sum()) for c in d.columns if d[c].isna().any()}
        if cols:
            na[f] = cols
    res["ext_infinite_values"], res["ext_na_columns"] = inf, na
    ok.append(not inf)
    res["extended_ok"] = bool(all(ok))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()
    if not args.verify_only:
        print(json.dumps(build(), indent=1), flush=True)
    sys.exit(0 if verify()["all_ok"] else 1)


if __name__ == "__main__":
    main()
