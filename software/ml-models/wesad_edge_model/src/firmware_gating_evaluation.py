"""
Retrospective evaluation of the embedded safety gating (firmware/esp32/auralis_model_d/inference_pipeline.h) on the
WESAD replay. NOT an independent validation and NOT a held-out estimate.

Run from software/ml-models/wesad_edge_model:
    python -m src.firmware_gating_evaluation --data C:\\datasets\\WESAD [--jobs 4] [--no-write]

WHAT IS COMPARED (definitions fixed before the first run; nothing here is tuned)
The frozen Model D (models/stress_lr_D_w30.json, OP1, 4-of-5 smoothing) is fitted on all 15 WESAD subjects, so every
number below is a RESUBSTITUTION figure: it is optimistic and is not comparable to the LOSO F1 0.762 [0.629, 0.863].
Its purpose is the DIFFERENCE between the unrestricted and the gated decisions on the same windows. The gating mask
does not depend on the model (quality, settle, calibration rules), so the direction of the effect carries over, but
its size under LOSO predictions is not estimated here.

Windows and labels: the evaluation's scored windows (results/metrics/features_w30.csv: label 1 baseline, 2 stress,
3 amusement; purity rule; calibration period excluded). Positive class = stress (label 2), as in training.
Calibration = first 300 s of baseline, as in training. The C pipeline runs in replay mode (no acquisition faults).

Decision variants on the scored windows:
  window_unrestricted    model window decision on every scored window (a_win of the offline evaluation)
  window_gated           C window decision on VALID windows, 0 on withheld / not-ready windows
  smoothed_offline       the evaluation's gap-aware 4-of-5 smoother over the scored table (a_s45)
  smoothed_device_unrestricted   device 4-of-5 smoother over every 5 s window, no gating (stream_ref float32)
  smoothed_gated         C smoothed decision (withheld windows enter the smoother as 0 and output 0)
OPERATIONAL figures use all scored windows; a withheld window counts as "no alert" (it is a missed stress window
when labelled stress). ELIGIBLE-ONLY figures use only the scored windows the C pipeline marks VALID, and report the
unrestricted smoother on the same subset for comparison.

Metrics: src/evaluate.binary_metrics (sensitivity, specificity, precision, F1, balanced accuracy, false-positive
windows and false-alarm events per hour of scored non-stress time, adjacent FP windows = one event). Per subject;
pooled; mean +/- SD and subject-bootstrap 95 % CI (2,000 resamples, seed 0) where defined. F1 and sensitivity are
undefined (NaN) for a subject without stress windows in the subset. AUCs are not reported (the gated output is a
decision, not a score).

Distinct alert events: runs of consecutive positive smoothed decisions on the device's full 5 s window sequence
after calibration (including unscored windows). An event is a "stress event" if it contains a scored stress window,
"false event" if it contains scored non-stress windows only, and "outside scored windows" otherwise (the dominant
WESAD label of its windows is reported: 0 transient, 4 meditation, other). A stress episode (one per subject) is
detected if a stress event exists; latency = end of the first alerted scored stress window minus the stress onset
(first label-2 sample), as src/runner.latency.

Suppressed outputs: positive unrestricted decisions that the gating removes, split by label (stress = lost true
positive; non-stress = avoided false positive), for windows and for smoothed decisions.

HELD-OUT (LOSO) EVALUATION  (--loso-dir; definitions written BEFORE any LOSO number was computed)
Input: the stored out-of-fold predictions of the final study (final_predictions.csv, config D; final_folds.csv and
final_results.csv for the checks), read in place from the research workspace and never copied. The model, its fold
thresholds (OP1), its 4-of-5 smoothing and the safety gates are used exactly as stored; nothing is refitted, tuned or
re-thresholded. The gate mask (VALID / withheld) is the C replay's, which does not depend on any model.
Prerequisites, checked first; if any fails the script stops and reports it without computing a comparison:
  V1 file shape (5,509 config-D rows, 15 subjects, no duplicate window); V2 the (subject, t_start) keys and labels equal
  the replay's scored windows one-to-one; V3 chronological order within each subject; V4 pred_op1 == (score >= the fold's
  own OP1 threshold from final_folds.csv); V5 pred_s45 == a chronological causal 4-of-5 over pred_op1 (windows missing
  from the table count as negative), recomputed here; V6 every stored headline metric of final_results.csv (config D,
  OP1 and OP1 smoothed 4-of-5: means, SDs, bootstrap CIs, pooled values, false alarms, latency, missed episodes) is
  reproduced from the predictions to 1e-9; V7 fold configuration (logreg, features hr_mean eda_slope_rel scr_count_rel,
  30 s, 7 parameters); V8 calibration: every C-replay calibration accepted, with as many calibration windows as the
  fold's n_test_calib (54); V9 the C pipeline's features on VALID scored windows agree with the offline features used
  by the folds (maximum differences reported) and no fold decision lies closer to its threshold than 1e-4.
Variants on the 5,509 scored windows (positive class = stress):
  window_ungated   pred_op1                       window_gated   pred_op1 AND VALID
  smoothed_ungated pred_s45 (stored 4-of-5)       smoothed_gated 4-of-5 over window_gated, output forced to 0 on
                                                  withheld windows (the device rule; unit-tested against the policy
                                                  smoother used for the replay)
OPERATIONAL = all scored windows (a withheld window is "no alert"); ELIGIBLE-ONLY = the VALID windows, ungated and gated
variants on the same subset. Smoothing runs over the scored table only (unscored windows count as negative, as in the
stored pred_s45); the device smoother also sees unscored windows, which the stored predictions do not contain.
Metrics as above. False alarms per hour = harness definition (src/evaluate.py: runs of adjacent false-positive windows
= one event, per hour of scored non-stress time). ALERT EVENT = run of positive smoothed decisions on consecutive (5 s
apart) scored windows of one subject; stress event if it contains a stress-labelled window, false event otherwise;
rates per hour of all scored time. Fragmentation = events per stress episode (only detected episodes), interruptions
(stress events minus one per detected episode), events of at most 2 windows, longest event.
Stress episode (one per subject) detected = any stress-labelled scored window with smoothed alert; latency as above.
Paired subject-level statistics: per-subject difference gated minus ungated, mean difference with a subject bootstrap 95 %
CI (2,000 resamples, seed 0, src/evaluate.py), exact/normal-approximation paired Wilcoxon signed-rank (two-sided), Holm
correction across the metrics of one family; counts of subjects better / equal / worse. Exploratory, 15 subjects.
Per-subject values are written only to local, git-ignored CSV files; the summary JSON is pooled and contains no
subject identifiers, paths or run-time values, and is reproducible byte for byte.

Outputs (no window-level data is written):
    results/metrics/embedded_gating_evaluation_subjects.csv          per-subject aggregates (git-ignored, local only)
    results/metrics/embedded_gating_evaluation_heldout_subjects.csv  per-subject held-out aggregates (git-ignored, local)
    results/metrics/embedded_gating_evaluation_summary.json          pooled statistics (deterministic)
"""

import argparse
import json
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from src import evaluate as ev
from src import preprocessing as pp
from src import stream_ref as S
from src.firmware_pipeline_parity import REASONS, VALID, WORK, build_replay, run_c
from src.runner import latency, smooth

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "results" / "metrics"
SUSPENDED = 2
KEYS = ["sensitivity", "specificity", "precision", "f1", "balanced_accuracy", "fa_windows_per_h", "fa_events_per_h"]


def window_labels(label: np.ndarray, t_end_s: np.ndarray) -> np.ndarray:
    """Dominant 700 Hz WESAD label inside each 30 s window."""
    out = np.empty(len(t_end_s), int)
    for k, te in enumerate(t_end_s):
        seg = label[int(round((te - 30) * pp.FS_LABEL)):int(round(te * pp.FS_LABEL))]
        out[k] = int(np.bincount(seg.astype(int)).argmax()) if len(seg) else -1
    return out


def subject_job(args) -> dict:
    name, pkl, exe = args
    model = json.loads((S.MODELS / "stress_lr_D_w30.json").read_text(encoding="utf-8"))
    raw = pp.load_subject(pkl)
    c0, c1 = pp.calibration_period_s(raw["label"])
    i0, i1 = int(round(c0 * 4)), int(round(c1 * 4))
    bvp, eda = raw["BVP"], raw["EDA"]
    d = WORK / ("gating_" + name)
    d.mkdir(parents=True, exist_ok=True)
    np.savetxt(d / "bvp.txt", bvp, fmt="%.17g")
    np.savetxt(d / "eda.txt", eda, fmt="%.17g")
    np.savetxt(d / "acc.txt", np.linalg.norm(raw["ACC"], axis=1), fmt="%.17g")
    c, c_err = run_c(exe, ["replay", d / "bvp.txt", d / "eda.txt", i0, d / "acc.txt"])
    for f in d.glob("*.txt"):                       # no copies of the recording are left behind
        f.unlink()
    d.rmdir()
    ref32, _, _ = S.run_stream(bvp, eda, i0, i1, S.design_constants(), model, T=np.float32)
    assert len(c) == len(ref32)
    np.testing.assert_allclose(c.t_end_s.values, ref32.t_start_s.values + 30, atol=1e-6)
    lab = raw["label"]
    onset = float(np.flatnonzero(lab == 2)[0] / pp.FS_LABEL)
    seq = pd.DataFrame({
        "t_end_s": c.t_end_s.values, "valid": (c.inference.values == VALID), "reasons": c.reasons.values,
        "win_c": c.window_alert.values, "sm_c": c.smoothed_alert.values, "alert_state": c.alert_state.values,
        "win_ref": ref32.alert_z.values, "sm_dev": ref32.alert_smoothed_device.values,
        "wlabel": window_labels(lab, c.t_end_s.values), "post": c.t_end_s.values * 4 >= i1,
        "hr_c": c.hr_mean.values, "slope_c": c.eda_slope_rel.values, "scr_c": c.scr_count_rel.values})
    off = S.offline_table()
    al = S.alerts(off[off.subject == name], model)
    pos = {k: i for i, k in enumerate(np.rint(c.t_end_s.values - 30).astype(int))}
    idx = np.array([pos[int(round(t))] for t in al.t_start_s.values])
    sc = pd.DataFrame({"subject": name, "t_start_s": al.t_start_s.values, "t_end_s": al.t_start_s.values + 30,
                       "label": al.label.values, "a_win": al.a_win.values, "a_s45": al.a_s45.values, "idx": idx})
    return {"name": name, "seq": seq, "scored": sc, "onset": onset,
            "cal_result": int(c_err.split("cal_result ")[1].split()[0]),
            "cal_windows": int(c_err.split("cal_windows ")[1].split()[0])}


def events(flag: np.ndarray) -> list:
    """(start, end) index ranges of runs of 1 (end exclusive)."""
    f = np.r_[0, np.asarray(flag, int), 0]
    st = np.flatnonzero(np.diff(f) == 1)
    en = np.flatnonzero(np.diff(f) == -1)
    return list(zip(st, en))


def classify_events(seq: pd.DataFrame, sc: pd.DataFrame, col: str) -> dict:
    post = seq[seq.post].reset_index()
    scored_lab = dict(zip(sc.idx.values, sc.label.values))
    out = {"events": 0, "stress_events": 0, "false_events": 0, "outside_events": 0,
           "outside_transient": 0, "outside_meditation": 0, "outside_other": 0, "event_windows": 0,
           "longest_event_windows": 0}
    for a, b in events(post[col].values):
        rows = post.iloc[a:b]
        labs = [scored_lab[i] for i in rows["index"].values if i in scored_lab]
        out["events"] += 1
        out["event_windows"] += b - a
        out["longest_event_windows"] = max(out["longest_event_windows"], b - a)
        if 2 in labs:
            out["stress_events"] += 1
        elif labs:
            out["false_events"] += 1
        else:
            out["outside_events"] += 1
            dom = int(np.bincount(rows.wlabel.values.clip(0)).argmax())
            out["outside_" + {0: "transient", 4: "meditation"}.get(dom, "other")] += 1
    out["monitored_h"] = float(seq.post.sum() * pp.STEP_S / 3600)
    return out


def metric_rows(df: pd.DataFrame, col: str) -> pd.DataFrame:
    rows = []
    for s, g in df.groupby("subject"):
        y = (g.label.values == 2).astype(int)
        m = ev.binary_metrics(y, g[col].values, g[col].values, g.t_start_s.values)
        if m["n_stress"] == 0:
            m["f1"] = m["sensitivity"] = np.nan
        rows.append({"subject": s, **{k: v for k, v in m.items() if k not in ("roc_auc", "pr_auc")}})
    return pd.DataFrame(rows)


def summary(df: pd.DataFrame, col: str) -> dict:
    per = metric_rows(df, col)
    y = (df.label.values == 2).astype(int)
    pooled = ev.binary_metrics(y, df[col].values, df[col].values)
    pooled["fa_events"] = int(per.fa_events.sum())
    pooled["fa_events_per_h"] = float(per.fa_events.sum() / per.nonstress_hours.sum())
    out = {"n_windows": int(len(df)), "pooled": {k: pooled[k] for k in
           ["tp", "fp", "tn", "fn"] + KEYS[:-2] + ["fa_windows_per_h", "fa_events", "fa_events_per_h"]}}
    for k in KEYS:
        v = per[k].values.astype(float)
        lo, hi = ev.bootstrap_ci(v)
        out[k] = {"mean": float(np.nanmean(v)), "sd": float(np.nanstd(v, ddof=1)), "ci_low": lo, "ci_high": hi,
                  "n_subjects_defined": int(np.isfinite(v).sum())}
    out["worst_f1"] = float(per.f1.min())
    return out, per


# ----------------------------------------------------------------------------- held-out (LOSO) evaluation
LOSO_FEATURES = "hr_mean eda_slope_rel scr_count_rel"
LOSO_PARAMS = ["accuracy", "balanced_accuracy", "precision", "sensitivity", "specificity", "f1", "fa_windows_per_h",
               "fa_events_per_h"]
PAIRED = ["sensitivity", "specificity", "balanced_accuracy", "f1", "fa_events_per_h"]
MAX_FLIPPABLE_FRACTION = 0.005      # V9 acceptance, fixed before the run: at most 0.5 % of VALID windows


def gated_smooth(pred, valid, subject, t_start, m: int = 4, n: int = 5) -> np.ndarray:
    """Device rule on a table of windows: a withheld window enters the m-of-n history as 0 and its own output is 0."""
    valid = np.asarray(valid, bool)
    return smooth(np.where(valid, np.asarray(pred, int), 0), subject, t_start, m, n) * valid.astype(int)


def alert_event_table(d: pd.DataFrame, col: str, step_s: float = pp.STEP_S) -> pd.DataFrame:
    """One row per alert event: runs of positive decisions on windows adjacent on the step grid, per subject."""
    rows = []
    for s, g in d.sort_values(["subject", "t_start_s"]).groupby("subject", sort=False):
        t, p, lab = g.t_start_s.values, g[col].values.astype(int), g.label.values
        run = None
        for i in range(len(g)):
            if p[i] == 1 and run is not None and abs(t[i] - t[i - 1] - step_s) < 1e-6 and p[i - 1] == 1:
                run["n"] += 1
                run["stress"] |= bool(lab[i] == 2)
            else:
                if run is not None:
                    rows.append(run)
                run = {"subject": s, "n": 1, "stress": bool(lab[i] == 2)} if p[i] == 1 else None
        if run is not None:
            rows.append(run)
    return pd.DataFrame(rows, columns=["subject", "n", "stress"])


def event_summary(d: pd.DataFrame, col: str, detected: pd.Series) -> dict:
    ev_t = alert_event_table(d, col)
    hours = len(d) * pp.STEP_S / 3600.0
    st = ev_t[ev_t.stress]
    per = st.groupby("subject").size().reindex(detected.index).fillna(0)
    per_det = per[detected.values.astype(bool)]
    return {"events": int(len(ev_t)), "stress_events": int(len(st)), "false_events": int((~ev_t.stress).sum()),
            "events_per_scored_h": float(len(ev_t) / hours), "false_events_per_scored_h": float((~ev_t.stress).sum() / hours),
            "scored_hours": float(hours),
            "event_windows": int(ev_t.n.sum()), "event_len_median": float(ev_t.n.median()) if len(ev_t) else 0.0,
            "event_len_longest": int(ev_t.n.max()) if len(ev_t) else 0,
            "events_at_most_2_windows": int((ev_t.n <= 2).sum()),
            "stress_events_per_detected_episode_mean": float(per_det.mean()),
            "stress_events_per_detected_episode_max": int(per_det.max()),
            "stress_interruptions": int(np.maximum(per_det.values - 1, 0).sum())}


def paired_summary(per_g: pd.DataFrame, per_u: pd.DataFrame) -> dict:
    """Per-subject difference gated - ungated: mean, bootstrap CI, paired Wilcoxon, Holm across the metrics."""
    g, u = per_g.set_index("subject"), per_u.set_index("subject")
    rows = {}
    for m in PAIRED:
        diff = (g[m] - u[m]).astype(float)
        lo, hi = ev.bootstrap_ci(diff.values)
        w = ev.wilcoxon_paired(g[m].astype(float), u[m].astype(float))
        rows[m] = {"mean_diff": float(diff.mean()), "ci_low": lo, "ci_high": hi, "median_diff": float(diff.median()),
                   "n_better": int((diff > 1e-12).sum() if m != "fa_events_per_h" else (diff < -1e-12).sum()),
                   "n_equal": int((diff.abs() <= 1e-12).sum()),
                   "n_worse": int((diff < -1e-12).sum() if m != "fa_events_per_h" else (diff > 1e-12).sum()),
                   "wilcoxon_p": w["p"], "wilcoxon_method": w["method"]}
    for m, adj in zip(PAIRED, ev.holm([rows[m]["wilcoxon_p"] for m in PAIRED])):
        rows[m]["wilcoxon_p_holm"] = adj
    return rows


def episode_summary(d: pd.DataFrame, col: str, onset: dict) -> tuple:
    lat = latency(d.assign(pred=d[col]), col, onset)
    out = {"detected": int((~lat.missed).sum()), "missed": int(lat.missed.sum()),
           "latency_median_s": float(lat.latency_s.median()), "latency_max_s": float(lat.latency_s.max())}
    return out, lat.set_index("subject")


def verify_heldout(loso_dir: Path, sc: pd.DataFrame, res: list) -> tuple:
    """Prerequisites V1-V9 (see the module docstring). Returns (config-D frame aligned to sc, checks dict)."""
    p = pd.read_csv(loso_dir / "final_predictions.csv")
    folds = pd.read_csv(loso_dir / "final_folds.csv")
    results = pd.read_csv(loso_dir / "final_results.csv")
    d = p[p.config == "D"].copy().reset_index(drop=True)
    chk = {}

    def rec(name, ok, detail=None):
        chk[name] = {"ok": bool(ok)} if detail is None else {"ok": bool(ok), **detail}

    rec("V1_shape", len(d) == 5509 and d.subject.nunique() == 15 and not d.duplicated(["subject", "t_start_s"]).any(),
        {"rows": int(len(d)), "subjects": int(d.subject.nunique())})
    d["k"] = np.rint(d.t_start_s.values).astype(int)
    on_grid = bool(np.abs(d.t_start_s.values - d.k.values).max() < 1e-6)
    s2 = sc.assign(k=np.rint(sc.t_start_s.values).astype(int))[["subject", "k", "label", "valid", "reasons", "hr_c",
                                                                "slope_c", "scr_c"]]
    m = d.merge(s2, on=["subject", "k"], how="outer", suffixes=("", "_replay"), indicator=True, validate="one_to_one")
    both = m._merge == "both"
    rec("V2_alignment_with_replay", on_grid and bool(both.all()) and bool((m.label[both] == m.label_replay[both]).all())
        and bool((m.y[both] == (m.label[both] == 2).astype(int)).all()),
        {"keys_only_in_predictions": int((m._merge == "left_only").sum()),
         "keys_only_in_replay": int((m._merge == "right_only").sum()), "label_mismatches": int((m.label[both] != m.label_replay[both]).sum())})
    d = m[both].drop(columns=["_merge", "label_replay"]).reset_index(drop=True)
    ordered = all((np.diff(g.t_start_s.values) > 0).all() for _, g in d.groupby("subject"))
    rec("V3_chronological_order", ordered)
    fd = folds[(folds.config == "D") & (folds.part == "D") & (folds.role == "final") & (folds.task == "binary")]
    thr = fd.set_index("test_subject").thr_op1
    rec("V4_fold_thresholds", len(fd) == 15 and bool(((d.score.values >= d.subject.map(thr).values).astype(int) == d.pred_op1.values).all()),
        {"folds": int(len(fd))})
    rec("V5_chronological_4of5", bool((smooth(d.pred_op1.values, d.subject.values, d.t_start_s.values, 4, 5) == d.pred_s45.values).all()))
    rr = results[(results.config == "D") & (results.role == "final")].set_index("op")
    worst, nkeys = 0.0, 0
    for op, col in (("OP1", "pred_op1"), ("OP1_smooth4of5", "pred_s45")):
        per = ev.per_subject_metrics(d.assign(pred=d[col]))
        pooled = ev.pooled_metrics(d.assign(pred=d[col]), per)
        stats_ = ev.summarise(per, pooled)
        lat = latency(d.assign(pred=d[col]), col, {r["name"]: r["onset"] for r in res})
        stats_.update(latency_median_s=float(lat.latency_s.median()), latency_mean_s=float(lat.latency_s.mean()),
                      latency_max_s=float(lat.latency_s.max()), n_missed_episodes=int(lat.missed.sum()))
        for k, v in stats_.items():
            if k in rr.columns and isinstance(v, (int, float, np.floating, np.integer)):
                x, y_ = float(v), float(rr.loc[op, k])
                worst = max(worst, 0.0 if (np.isnan(x) and np.isnan(y_)) else (np.inf if np.isnan(x) != np.isnan(y_) else abs(x - y_)))
                nkeys += 1
    rec("V6_headline_reproduced", worst < 1e-9 and nkeys > 80, {"max_abs_diff": worst, "n_values_compared": nkeys})
    rec("V7_fold_configuration", bool((fd.features == LOSO_FEATURES).all() and (fd.window_s == 30).all()
                                      and (fd.model == "logreg").all() and (fd.n_params == 7).all()
                                      and (fd.feature_spec_version == "stepc-1").all()))
    cal = {r["name"]: (r["cal_result"], r["cal_windows"]) for r in res}
    ncal = fd.set_index("test_subject").n_test_calib
    rec("V8_calibration", all((v[0] & 0xFFFF) == 0 and v[1] == ncal[s] for s, v in cal.items()),
        {"replay_calibrations_accepted": int(sum((v[0] & 0xFFFF) == 0 for v in cal.values())),
         "calibration_window_count_mismatches": int(sum(v[1] != ncal[s] for s, v in cal.items()))})
    off = S.offline_table().assign(k=lambda x: np.rint(x.t_start_s.values).astype(int))
    j = d.merge(off[["subject", "k", "hr_mean", "eda_slope_rel", "scr_count_rel"]], on=["subject", "k"], validate="one_to_one")
    v = j[j.valid.astype(bool)]
    mdl = json.loads((S.MODELS / "stress_lr_D_w30.json").read_text(encoding="utf-8"))
    w_abs = np.abs(np.asarray(mdl["weights_folded"], float))          # deployed weights: proxy, fold weights are not stored
    diffs, nan_mm, dz = {}, 0, np.zeros(len(v))
    for i, (f, c) in enumerate((("hr_mean", "hr_c"), ("eda_slope_rel", "slope_c"), ("scr_count_rel", "scr_c"))):
        a, b = v[f].values.astype(float), v[c].values.astype(float)
        nan_mm += int((np.isfinite(a) != np.isfinite(b)).sum())
        ok = np.isfinite(a) & np.isfinite(b)
        diffs[f] = float(np.abs(a[ok] - b[ok]).max())
        dz[ok] += w_abs[i] * np.abs(a[ok] - b[ok])
    p_, t_ = np.clip(v.score.values, 1e-12, 1 - 1e-12), np.clip(v.subject.map(thr).values.astype(float), 1e-12, 1 - 1e-12)
    margin = np.abs(np.log(p_ / (1 - p_)) - np.log(t_ / (1 - t_)))
    flippable = int((dz >= margin).sum())
    rec("V9_device_features_vs_fold_decisions",
        nan_mm == 0 and flippable <= MAX_FLIPPABLE_FRACTION * len(v),
        {"nan_pattern_mismatches": nan_mm, "max_abs_feature_diff": diffs, "valid_windows": int(len(v)),
         "windows_whose_logit_margin_is_smaller_than_the_feature_induced_bound": flippable,
         "min_logit_margin": float(margin.min()), "max_feature_induced_logit_change": float(dz.max()),
         "bound_uses": "deployed folded weights as a proxy for the fold weights (not stored)"})
    return d, chk


def heldout_analysis(d: pd.DataFrame, onset: dict) -> tuple:
    d = d.copy()
    valid = d.valid.values.astype(bool)
    d["win_u"] = d.pred_op1.values
    d["win_g"] = np.where(valid, d.pred_op1.values, 0)
    d["sm_u"] = d.pred_s45.values
    d["sm_g"] = gated_smooth(d.pred_op1.values, valid, d.subject.values, d.t_start_s.values)
    out = {"n_windows": int(len(d)), "n_valid": int(valid.sum()), "coverage_pooled": float(valid.mean()),
           "coverage_stress_pooled": float(valid[d.label.values == 2].mean()),
           "coverage_nonstress_pooled": float(valid[d.label.values != 2].mean())}
    el = d[valid]
    per = {}
    for tag, frame, col in (("operational_window_ungated", d, "win_u"), ("operational_window_gated", d, "win_g"),
                            ("operational_smoothed_ungated", d, "sm_u"), ("operational_smoothed_gated", d, "sm_g"),
                            ("eligible_window_ungated", el, "win_u"), ("eligible_window_gated", el, "win_g"),
                            ("eligible_smoothed_ungated", el, "sm_u"), ("eligible_smoothed_gated", el, "sm_g")):
        out[tag], per[tag] = summary(frame, col)
    out["paired_operational_smoothed"] = paired_summary(per["operational_smoothed_gated"], per["operational_smoothed_ungated"])
    out["paired_operational_window"] = paired_summary(per["operational_window_gated"], per["operational_window_ungated"])
    out["paired_eligible_smoothed"] = paired_summary(per["eligible_smoothed_gated"], per["eligible_smoothed_ungated"])
    ep_u, lat_u = episode_summary(d, "sm_u", onset)
    ep_g, lat_g = episode_summary(d, "sm_g", onset)
    common = (~lat_u.missed) & (~lat_g.missed.reindex(lat_u.index))
    ep_g["latency_median_difference_common_s"] = float((lat_g.latency_s - lat_u.latency_s)[common].median())
    ep_g["n_common_detected"] = int(common.sum())
    out["episodes_smoothed_ungated"], out["episodes_smoothed_gated"] = ep_u, ep_g
    out["alert_events_ungated"] = event_summary(d, "sm_u", ~lat_u.missed)
    out["alert_events_gated"] = event_summary(d, "sm_g", ~lat_g.missed)
    stress = d.label.values == 2
    out["suppressed_positive_outputs"] = {
        "window_stress": int(((d.win_u == 1) & (d.win_g == 0) & stress).sum()),
        "window_nonstress": int(((d.win_u == 1) & (d.win_g == 0) & ~stress).sum()),
        "smoothed_stress": int(((d.sm_u == 1) & (d.sm_g == 0) & stress).sum()),
        "smoothed_nonstress": int(((d.sm_u == 1) & (d.sm_g == 0) & ~stress).sum()),
        "window_added": int(((d.win_u == 0) & (d.win_g == 1)).sum()),
        "smoothed_added": int(((d.sm_u == 0) & (d.sm_g == 1)).sum())}
    rs = {}
    for b, rn in enumerate(REASONS):
        w = ~valid & (((d.reasons.values >> b) & 1) == 1)
        if w.any():
            rs[rn] = {"stress": int((w & stress).sum()), "nonstress": int((w & ~stress).sum()),
                      "with_ungated_window_alert": int((w & (d.win_u.values == 1)).sum())}
    out["withholding_reasons"] = rs
    loc = pd.concat([per[k].assign(variant=k) for k in ("operational_smoothed_ungated", "operational_smoothed_gated",
                                                        "eligible_smoothed_ungated", "eligible_smoothed_gated")])
    loc = loc[["variant", "subject", "n", "n_stress", "n_nonstress", "tp", "fp", "tn", "fn", "sensitivity", "specificity",
               "precision", "f1", "balanced_accuracy", "fa_windows_per_h", "fa_events_per_h"]]
    return out, loc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--loso-dir", help="folder holding final_predictions.csv, final_folds.csv and final_results.csv "
                                       "(read in place, never copied)")
    ap.add_argument("--subjects", nargs="*")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--no-write", action="store_true")
    a = ap.parse_args()
    from joblib import Parallel, delayed
    exe = build_replay()
    subs = [s for s in pp.find_subjects(Path(a.data)) if not a.subjects or s[0] in a.subjects]
    t0 = time.time()
    res = Parallel(n_jobs=a.jobs)(delayed(subject_job)((n, p, exe)) for n, p in subs)

    scored, per_subject, ev_rows = [], [], []
    onset = {r["name"]: r["onset"] for r in res}
    reason_counts = {f"{r}__{lab}": 0 for r in REASONS for lab in ("stress", "nonstress")}
    reason_counts.update({f"{r}__suppressed_unrestricted_window_alert": 0 for r in REASONS})
    suppressed = {k: 0 for k in ("window_stress", "window_nonstress", "smoothed_stress", "smoothed_nonstress",
                                 "window_added", "smoothed_added")}
    susp = {"suspended_windows": 0, "suspension_episodes": 0}
    for r in res:
        seq, sc = r["seq"], r["scored"]
        g = seq.iloc[sc.idx.values].reset_index(drop=True)
        sc = sc.reset_index(drop=True)
        sc["valid"] = g.valid.values
        sc["win_gated"] = np.where(g.valid.values, g.win_c.values, 0)
        sc["sm_gated"] = g.sm_c.values
        sc["sm_dev"] = g.sm_dev.values
        sc["reasons"] = g.reasons.values
        sc["hr_c"], sc["slope_c"], sc["scr_c"] = g.hr_c.values, g.slope_c.values, g.scr_c.values
        stress = sc.label.values == 2
        for k, lab in ((stress, "stress"), (~stress, "nonstress")):
            for b, rn in enumerate(REASONS):
                reason_counts[f"{rn}__{lab}"] += int((((sc.reasons.values >> b) & 1) == 1)[k & ~sc.valid.values].sum())
        for b, rn in enumerate(REASONS):
            reason_counts[f"{rn}__suppressed_unrestricted_window_alert"] += int(
                ((((sc.reasons.values >> b) & 1) == 1) & ~sc.valid.values & (sc.a_win.values == 1)).sum())
        suppressed["window_stress"] += int(((sc.a_win == 1) & (sc.win_gated == 0) & stress).sum())
        suppressed["window_nonstress"] += int(((sc.a_win == 1) & (sc.win_gated == 0) & ~stress).sum())
        suppressed["window_added"] += int(((sc.a_win == 0) & (sc.win_gated == 1)).sum())
        suppressed["smoothed_stress"] += int(((sc.sm_dev == 1) & (sc.sm_gated == 0) & stress).sum())
        suppressed["smoothed_nonstress"] += int(((sc.sm_dev == 1) & (sc.sm_gated == 0) & ~stress).sum())
        suppressed["smoothed_added"] += int(((sc.sm_dev == 0) & (sc.sm_gated == 1)).sum())
        st = (seq.alert_state.values == SUSPENDED).astype(int)
        susp["suspended_windows"] += int(st.sum())
        susp["suspension_episodes"] += len(events(st))
        e_un, e_ga = classify_events(seq, sc, "sm_dev"), classify_events(seq, sc, "sm_c")
        ev_rows.append({"subject": r["name"], **{f"unrestricted_{k}": v for k, v in e_un.items()},
                        **{f"gated_{k}": v for k, v in e_ga.items() if k != "monitored_h"}})
        post = seq[seq.post]
        per_subject.append({
            "subject": r["name"], "scored": len(sc), "scored_valid": int(sc.valid.sum()),
            "stress_scored": int(stress.sum()), "stress_valid": int((stress & sc.valid).sum()),
            "nonstress_scored": int((~stress).sum()), "nonstress_valid": int((~stress & sc.valid).sum()),
            "post_cal_windows": int(len(post)), "post_cal_valid": int(post.valid.sum()),
            "coverage_scored": float(sc.valid.mean()), "coverage_stress": float(sc.valid[stress].mean()),
            "coverage_nonstress": float(sc.valid[~stress].mean()), "coverage_post_cal": float(post.valid.mean())})
        scored.append(sc)
    sc = pd.concat(scored, ignore_index=True)
    elig = sc[sc.valid]
    out = {"basis": "RESUBSTITUTION: frozen Model D fitted on all 15 subjects; retrospective safety-policy "
                    "evaluation on the WESAD replay, not a held-out or independent estimate",
           "n_subjects": len(res), "n_scored_windows": int(len(sc)),
           "n_scored_valid": int(sc.valid.sum()), "coverage_scored_pooled": float(sc.valid.mean()),
           "coverage_stress_pooled": float(sc.valid[sc.label == 2].mean()),
           "coverage_nonstress_pooled": float(sc.valid[sc.label != 2].mean())}
    cov = pd.DataFrame(per_subject)
    for k in ("coverage_scored", "coverage_stress", "coverage_nonstress", "coverage_post_cal"):
        out[k + "_subject_min"] = float(cov[k].min())
        out[k + "_subject_median"] = float(cov[k].median())
    per_frames = {}
    for tag, frame, col in (("operational_window_unrestricted", sc, "a_win"),
                            ("operational_window_gated", sc, "win_gated"),
                            ("operational_smoothed_offline", sc, "a_s45"),
                            ("operational_smoothed_device_unrestricted", sc, "sm_dev"),
                            ("operational_smoothed_gated", sc, "sm_gated"),
                            ("eligible_window_unrestricted", elig, "a_win"),
                            ("eligible_window_gated", elig, "win_gated"),
                            ("eligible_smoothed_device_unrestricted", elig, "sm_dev"),
                            ("eligible_smoothed_gated", elig, "sm_gated")):
        out[tag], per_frames[tag] = summary(frame, col)
    for tag, col in (("smoothed_device_unrestricted", "sm_dev"), ("smoothed_gated", "sm_gated"),
                     ("smoothed_offline", "a_s45")):
        lat = latency(sc.assign(pred=sc[col]), col, onset)
        out[f"episodes_{tag}"] = {"detected": int((~lat.missed).sum()), "missed": int(lat.missed.sum()),
                                  "latency_median_s": float(lat.latency_s.median()),
                                  "latency_max_s": float(lat.latency_s.max())}
    evdf = pd.DataFrame(ev_rows)
    out["alert_events"] = {c: (float(evdf[c].sum()) if c.endswith("_h") else int(evdf[c].sum()))
                           for c in evdf.columns if c != "subject" and "longest" not in c}
    out["alert_events"]["unrestricted_longest_event_windows"] = int(evdf.unrestricted_longest_event_windows.max())
    out["alert_events"]["gated_longest_event_windows"] = int(evdf.gated_longest_event_windows.max())
    h = out["alert_events"]["unrestricted_monitored_h"]
    for p in ("unrestricted", "gated"):
        out["alert_events"][f"{p}_events_per_monitored_h"] = out["alert_events"][f"{p}_events"] / h
        out["alert_events"][f"{p}_non_stress_events_per_monitored_h"] = (
            out["alert_events"][f"{p}_false_events"] + out["alert_events"][f"{p}_outside_events"]) / h
    out["withholding_reasons_scored"] = reason_counts
    out["suppressed_positive_outputs"] = suppressed
    out["suspension"] = susp

    subj = cov.merge(evdf, on="subject")
    for tag in ("operational_smoothed_device_unrestricted", "operational_smoothed_gated",
                "eligible_smoothed_gated", "operational_window_unrestricted", "operational_window_gated"):
        p = per_frames[tag].set_index("subject")
        for k in ("sensitivity", "specificity", "f1", "balanced_accuracy", "fa_events_per_h"):
            subj[f"{tag}__{k}"] = subj.subject.map(p[k])
    if a.loso_dir:
        d, chk = verify_heldout(Path(a.loso_dir), sc, res)
        out["heldout_prerequisites"] = chk
        failed = [k for k, v in chk.items() if not v["ok"]]
        print(json.dumps(chk, indent=1))
        if failed:
            print("HELD-OUT PREREQUISITES NOT MET: " + ", ".join(failed) + " - no comparison computed.", file=sys.stderr)
            sys.exit(3)
        ho, loc = heldout_analysis(d, onset)
        out["heldout_loso"] = {"basis": "HELD-OUT: stored leave-one-subject-out predictions of the final study (config D); "
                                        "gate mask from the C replay; no refit, no re-thresholding, no tuning. Retrospective "
                                        "safety-policy comparison, not an independent validation; the feature configuration "
                                        "was selected after inspecting held-out results (selection optimism)", **ho}
    print(json.dumps(out, indent=1))
    print(f"elapsed {time.time() - t0:.1f} s", file=sys.stderr)
    if not a.no_write:
        subj.to_csv(METRICS / "embedded_gating_evaluation_subjects.csv", index=False)
        if a.loso_dir:
            loc.to_csv(METRICS / "embedded_gating_evaluation_heldout_subjects.csv", index=False)
        (METRICS / "embedded_gating_evaluation_summary.json").write_text(json.dumps(out, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
