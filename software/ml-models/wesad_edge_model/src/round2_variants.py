"""
Reviewer runs round 2 — compute engine (design: NOTES.md, "Reviewer runs round 2 — pre-registration").

Run from software/ml-models/wesad_edge_model (resumable; finished pieces in results/reviewer_runs/round2/_partial/pieces/
with matching fingerprints are reused, anything else is recomputed):
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_variants --check-seed42   # V0 seed-42 reproduction (STOP on failure)
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_variants --run            # all pieces + fold diagnostics + Round 1 check
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_report                    # merge, statistics, figures, verification

Variants (all with rule/rf/xgb x universal/personal; training-row policy x personal transform):
    V0 published (cal_in, V0)          V1 training-only SD floor (cal_in, V1)
    V2 calib excluded (cal_out, V0)    V3 combined (cal_out, V1)
    V4a_cal_in/out (subject calib mean, population calib scale)     V4b_cal_in/out (population calib mean and scale)
    V5_cal_in/out (verified-source "global-train" control, Chai et al. arXiv:2610.01692: pooled training mean/SD)
    V3_strict (sensitivity: V3 + windows overlapping the calibration period excluded from training and scoring)
The frozen baseline (../wesad_baseline/wesad_baseline.py) is imported read-only. Inherited limitations (non-causal
features, 50 primary-scored windows partly overlapping calibration) are NOT fixed here.

Execution (Round 1 verified): RF n_jobs 1 in up to 4 joblib workers (RAM rule of reviewer_common.n_workers); XGB 12
threads, sequential, main process; no thread-cap variable (the process re-executes itself without them if set).
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import NamedTuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import reviewer_common as rc

import numpy as np
import pandas as pd
from joblib import Parallel, delayed

OUT = rc.OUT / "round2"
PARTIAL = OUT / "_partial"
PIECES = PARTIAL / "pieces"
SEEDS = list(range(10))                      # robustness seeds (pre-registered)
REF_SEED = 42                                # published reference; never in ten-seed statistics
ALL_SEEDS = [REF_SEED] + SEEDS
TOL = 1e-12
IMPL_FP = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
ORDER_CSV = rc.METRICS / "stepc_condition_order.csv"
HARNESS_ACCOUNTING = rc.OUT / "harness15_window_accounting.csv"
FORBIDDEN = {"subject", "label", "calib", "t_start_s", "ppg_quality", "order", "order_group", "time_s", "y"}

# name: (training-row policy, personal transform, group)
VARIANTS = {
    "V0": ("cal_in", "V0", "registered"), "V1": ("cal_in", "V1", "registered"),
    "V2": ("cal_out", "V0", "registered"), "V3": ("cal_out", "V1", "registered"),
    "V4a_cal_in": ("cal_in", "V4a", "registered"), "V4a_cal_out": ("cal_out", "V4a", "registered"),
    "V4b_cal_in": ("cal_in", "V4b", "registered"), "V4b_cal_out": ("cal_out", "V4b", "registered"),
    "V5_cal_in": ("cal_in", "V5", "additional_verified_source"),
    "V5_cal_out": ("cal_out", "V5", "additional_verified_source"),
    "V3_strict": ("strict", "V1", "sensitivity"),
}
REGISTERED = [v for v, (_, _, g) in VARIANTS.items() if g == "registered"]
MAIN_VARIANTS = REGISTERED + ["V5_cal_in", "V5_cal_out"]
DETECTORS = ["rule_universal", "rule_personal", "rf_universal", "rf_personal", "xgb_universal", "xgb_personal"]
ML_DETECTORS = DETECTORS[2:]
THREE_VARIANTS = ["V0", "V3"]


class Key(NamedTuple):
    task: str          # binary | three
    policy: str        # cal_in | cal_out | strict
    transform: str     # raw | V0 | V1 | V4a | V4b | V5
    kind: str          # rule | rf | xgb
    seed: int          # -1 for the deterministic rule

    @property
    def name(self) -> str:
        return f"{self.task}__{self.policy}__{self.transform}__{self.kind}__seed{self.seed}"


def detector_key(variant: str, detector: str, task: str, seed) -> Key:
    """Logical (variant, detector, seed) -> compute key. Universal detectors use raw features, so every variant with
    the same training-row policy shares one universal computation."""
    kind, vtype = detector.split("_")
    policy, tf, _ = VARIANTS[variant]
    return Key(task, policy, "raw" if vtype == "universal" else tf, kind, -1 if kind == "rule" else int(seed))


def model_threads(kind: str) -> int:
    return rc.XGB_THREADS if kind == "xgb" else 1


def _sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# ----------------------------------------------------------------------------- data
class Data:
    """Arrays + per-subject calibration/whole-session statistics (published conventions). Picklable (no module refs).
    `raw`/`onset` may be given for synthetic tests; otherwise the validated cache and label-derived baseline onsets."""

    def __init__(self, raw: pd.DataFrame = None, onset: dict = None):
        wb = rc.import_baseline()
        real = raw is None
        self.F = list(wb.FEATURES)
        assert len(self.F) == 14 and not (set(self.F) & FORBIDDEN), "feature list must be the 14 physiological features"
        if real:
            raw = pd.read_csv(rc.BASELINE_OUT / "features.csv")
            order = pd.read_csv(ORDER_CSV).set_index("subject")
            onset = order.baseline_onset_s.to_dict()
            self.input_fp = (_sha_file(rc.BASELINE_OUT / "features.csv")[:16] + "-" + _sha_file(ORDER_CSV)[:16])
        else:
            self.input_fp = "synthetic-" + hashlib.sha256(pd.util.hash_pandas_object(raw).values.tobytes()).hexdigest()[:16]
        self.raw = raw.reset_index(drop=True)
        self.subjects = sorted(self.raw.subject.unique(), key=rc.subj_key)
        self.X = self.raw[self.F].to_numpy(float)
        self.subj = self.raw.subject.to_numpy()
        self.label = self.raw.label.to_numpy(int)
        self.calib = self.raw.calib.to_numpy(bool)
        self.pers_v0 = wb.personalise(self.raw)[self.F].to_numpy(float)
        t = self.raw.t_start_s.to_numpy(float)
        b = self.raw.subject.map(onset).to_numpy(float)
        assert np.isfinite(b).all(), "baseline onset missing for a subject"
        period = wb.CALIB_MIN * 60.0
        # window = label samples [t, t + WIN_S); calibration period = [b, b + 300 s); any overlap
        self.overlap = (t < b + period) & (t + wb.WIN_S > b)
        self.strict_excl = self.calib | self.overlap
        self.stats = {}
        for s, g in self.raw.groupby("subject"):
            cal = g[g.calib]
            if len(cal) < 2:                                   # published fallback
                cal = g[g.label == 1]
            self.stats[s] = {
                "mu": cal[self.F].mean().to_numpy(float),
                "sdc": cal[self.F].std().replace(0, np.nan).fillna(1.0).to_numpy(float),
                "var": cal[self.F].var().to_numpy(float),
                "w": g[self.F].std().replace(0, 1.0).fillna(1.0).to_numpy(float),
                "idx": g.index.to_numpy(),
            }
        if real:
            n_ov = int((self.overlap & ~self.calib).sum())
            acc = pd.read_csv(HARNESS_ACCOUNTING).set_index("category").n_windows
            assert n_ov == 50 == int(acc["scored_only_baseline_overlap_calibration"]), \
                f"strict overlap recount {n_ov} != Round 1 accounting"


def train_mask(D: Data, policy: str, h: str) -> np.ndarray:
    m = D.subj != h
    if policy == "cal_out":
        m &= ~D.calib
    elif policy == "strict":
        m &= ~D.strict_excl
    else:
        assert policy == "cal_in", policy
    return m


def score_mask(D: Data, policy: str) -> np.ndarray:
    return ~D.strict_excl if policy == "strict" else ~D.calib


def assert_training_rows(D: Data, policy: str, h: str, tr: np.ndarray) -> None:
    assert not (tr & (D.subj == h)).any(), "LEAKAGE: held-out subject in training rows"
    assert set(D.subj[tr]) == set(D.subjects) - {h}, "training rows must cover exactly the other subjects"
    if policy in ("cal_out", "strict"):
        assert not (tr & D.calib).any(), "LEAKAGE: calib=True rows in calibration-excluded training"
    if policy == "strict":
        assert not (tr & D.overlap).any(), "calibration-overlap rows in strict training"


# ----------------------------------------------------------------------------- transforms
def _nanmean0(a: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(a, axis=0)


def fold_statistics(D: Data, tf: str, policy: str, h: str) -> dict:
    """Population statistics for fold h, computed ONLY from the training subjects / training rows."""
    T = [s for s in D.subjects if s != h]
    st = {"stat_subjects": T}
    if tf == "V1":
        st["floor"] = 0.1 * np.median(np.vstack([D.stats[s]["w"] for s in T]), axis=0)
    elif tf in ("V4a", "V4b"):
        sig = np.sqrt(_nanmean0(np.vstack([D.stats[s]["var"] for s in T])))
        bad = ~np.isfinite(sig) | (sig == 0)
        st["scale"], st["scale_fallback"] = np.where(bad, 1.0, sig), int(bad.sum())
        if tf == "V4b":
            mu = _nanmean0(np.vstack([D.stats[s]["mu"] for s in T]))
            badm = ~np.isfinite(mu)
            st["center"], st["center_fallback"] = np.where(badm, 0.0, mu), int(badm.sum())
    elif tf == "V5":
        Xt = D.X[train_mask(D, policy, h)]
        mu = _nanmean0(Xt)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            sd = np.nanstd(Xt, axis=0, ddof=0)
        bad, badm = ~np.isfinite(sd) | (sd == 0), ~np.isfinite(mu)
        st["scale"], st["scale_fallback"] = np.where(bad, 1.0, sd), int(bad.sum())
        st["center"], st["center_fallback"] = np.where(badm, 0.0, mu), int(badm.sum())
    return st


def assert_fold_stats(D: Data, tf: str, policy: str, h: str, st: dict) -> None:
    """Leakage guard: the statistics actually used must equal a fresh recomputation that excludes h."""
    assert h not in st["stat_subjects"], "LEAKAGE: held-out subject contributes population statistics"
    ref = fold_statistics(D, tf, policy, h)
    for k in ("floor", "scale", "center"):
        if k in ref:
            assert k in st and np.array_equal(st[k], ref[k]), f"LEAKAGE: fold statistic '{k}' differs from training-only"


def apply_transform(D: Data, tf: str, st: dict) -> np.ndarray:
    if tf == "raw":
        return D.X
    if tf == "V0":
        return D.pers_v0
    if tf in ("V4b", "V5"):                                   # one transform for every subject; h contributes nothing
        return (D.X - st["center"]) / st["scale"]
    Z = np.empty_like(D.X)
    for s in D.subjects:
        g = D.stats[s]
        if tf == "V1":                                         # own calib mean/SD, training-only floor
            Z[g["idx"]] = (D.X[g["idx"]] - g["mu"]) / np.maximum(g["sdc"], st["floor"])
        elif tf == "V4a":                                      # own calib mean, population calib scale
            Z[g["idx"]] = (D.X[g["idx"]] - g["mu"]) / st["scale"]
        else:
            raise ValueError(tf)
    return Z


def personalise_with_floor(D: Data, floor_by_subject: dict) -> np.ndarray:
    """Generic form of wesad_baseline.personalise (tests: with the published per-subject floors it must be identical)."""
    Z = np.empty_like(D.X)
    for s in D.subjects:
        g = D.stats[s]
        Z[g["idx"]] = (D.X[g["idx"]] - g["mu"]) / np.maximum(g["sdc"], floor_by_subject[s])
    return Z


def fill_from_train(Z: np.ndarray, tr: np.ndarray, te: np.ndarray, cols: list):
    """Published missing-value treatment: median of the TRAINING rows (pandas median skips NaN)."""
    Ztr = pd.DataFrame(Z[tr], columns=cols)
    med = Ztr.median()
    return Ztr.fillna(med).to_numpy(float), pd.DataFrame(Z[te], columns=cols).fillna(med).to_numpy(float)


# ----------------------------------------------------------------------------- LOSO for one compute key
def target(D: Data, task: str) -> np.ndarray:
    if task == "binary":
        return (D.label == 2).astype(int)
    return pd.Series(D.label).map({1: 0, 2: 1, 3: 2}).to_numpy(int)


def run_loso(D: Data, key: Key) -> dict:
    wb = rc.import_baseline()
    if key.kind == "xgb":
        rc.assert_no_thread_cap()
    n_cls = 2 if key.task == "binary" else 3
    y, ybin = target(D, key.task), (D.label == 2).astype(int)
    hr = D.F.index("hr_mean")
    preds = np.full(len(D.X), -1)
    imps, folds = {}, []
    for h in D.subjects:
        tr, te = train_mask(D, key.policy, h), D.subj == h
        assert_training_rows(D, key.policy, h, tr)
        st = fold_statistics(D, key.transform, key.policy, h)
        assert_fold_stats(D, key.transform, key.policy, h, st)
        Z = apply_transform(D, key.transform, st)
        assert Z.shape == (len(D.X), 14)
        if key.kind == "rule":
            assert key.task == "binary"
            t = wb.fit_threshold(Z[tr, hr], ybin[tr])
            preds[te] = (np.nan_to_num(Z[te, hr], nan=-np.inf) >= t).astype(int)     # missing HR -> no alert
        else:
            Xtr, Xte = fill_from_train(Z, tr, te, D.F)
            mdl = wb.make_model(key.kind, n_cls).set_params(random_state=key.seed, n_jobs=model_threads(key.kind))
            mdl.fit(Xtr, y[tr])
            preds[te] = mdl.predict(Xte)
            if key.kind == "rf":
                imps[h] = [float(v) for v in mdl.feature_importances_]
        folds.append(h)
    assert (preds >= 0).all() and folds == D.subjects
    return {"preds": preds, "importances": imps, "folds": folds}


# ----------------------------------------------------------------------------- checkpoints
def config_fp(key: Key) -> str:
    if key.kind == "rule":
        params = {"rule": "wesad_baseline.fit_threshold on hr_mean; NaN HR -> no alert"}
    else:
        wb = rc.import_baseline()
        params = wb.make_model(key.kind, 2 if key.task == "binary" else 3).get_params()
        params.update(random_state=key.seed, n_jobs=model_threads(key.kind))
    blob = json.dumps({"key": key._asdict(), "params": params}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def piece_path(key: Key) -> Path:
    return PIECES / f"{key.name}.json"


def write_piece(D: Data, key: Key, res: dict, runtime_s: float) -> None:
    doc = {"status": "complete", "key": key._asdict(), "name": key.name, "config_fp": config_fp(key),
           "input_fp": D.input_fp, "impl_fp": IMPL_FP, "folds": res["folds"], "n_rows": int(len(res["preds"])),
           "threads": model_threads(key.kind) if key.kind != "rule" else None, "runtime_s": round(runtime_s, 2),
           "written": time.strftime("%Y-%m-%d %H:%M:%S"), "preds": [int(v) for v in res["preds"]],
           "importances": res["importances"]}
    p = piece_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc))
    os.replace(tmp, p)


def load_piece(D: Data, key: Key):
    """Return the checkpoint only if complete and every fingerprint matches; otherwise None (=> recompute)."""
    p = piece_path(key)
    if not p.exists():
        return None
    try:
        doc = json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    ok = (doc.get("status") == "complete" and doc.get("name") == key.name and doc.get("config_fp") == config_fp(key)
          and doc.get("input_fp") == D.input_fp and doc.get("impl_fp") == IMPL_FP and doc.get("folds") == D.subjects
          and doc.get("n_rows") == len(D.X) and len(doc.get("preds", [])) == len(D.X)
          and min(doc["preds"]) >= 0
          and (key.kind != "rf" or sorted(doc.get("importances", {}), key=rc.subj_key) == D.subjects))
    if not ok:
        return None
    doc["preds"] = np.asarray(doc["preds"], dtype=int)
    return doc


def _compute(D: Data, key: Key) -> str:
    t0 = time.time()
    res = run_loso(D, key)
    write_piece(D, key, res, time.time() - t0)
    return key.name


def run_pieces(D: Data, keys: list, max_workers: int = 4) -> dict:
    keys = list(dict.fromkeys(keys))
    pending = [k for k in keys if load_piece(D, k) is None]
    print(f"{len(keys) - len(pending)} of {len(keys)} pieces valid and reused; {len(pending)} to run", flush=True)
    log, t_all = [], time.time()
    cpu = [k for k in pending if k.kind != "xgb"]               # RF + rules: n_jobs 1, worker processes
    xgb = [k for k in pending if k.kind == "xgb"]               # XGB: 12 threads, sequential, main process
    while cpu:
        w = rc.n_workers(max_workers)
        ram = round(rc.free_ram_gb(), 2)
        batch, cpu = cpu[:2 * w], cpu[2 * w:]
        t0 = time.time()
        if w == 1:
            for k in batch:
                _compute(D, k)
        else:
            Parallel(n_jobs=w)(delayed(_compute)(D, k) for k in batch)
        log.append({"kind": "rf/rule", "workers": w, "free_ram_gb_before": ram, "n": len(batch),
                    "seconds": round(time.time() - t0, 1)})
        print(f"  RF/rule batch {len(batch)} on {w} workers: {log[-1]['seconds']} s; {len(cpu)} left", flush=True)
    t0 = time.time()
    for i, k in enumerate(xgb):
        _compute(D, k)
        if (i + 1) % 10 == 0 or i + 1 == len(xgb):
            print(f"  XGB {i + 1}/{len(xgb)} ({round(time.time() - t0)} s)", flush=True)
    if xgb:
        log.append({"kind": "xgb", "workers": 1, "threads": rc.XGB_THREADS, "n": len(xgb),
                    "seconds": round(time.time() - t0, 1)})
    bad = [k.name for k in keys if load_piece(D, k) is None]
    assert not bad, f"pieces failed validation after running: {bad[:5]}"
    return {"batches": log, "seconds": round(time.time() - t_all, 1), "n_run": len(pending), "n_total": len(keys)}


def all_keys() -> list:
    keys = []
    for v in MAIN_VARIANTS:
        for d in DETECTORS:
            for s in ([None] if d.startswith("rule") else ALL_SEEDS):
                keys.append(detector_key(v, d, "binary", s))
    for d in DETECTORS:
        keys.append(detector_key("V3_strict", d, "binary", REF_SEED))
    for v in THREE_VARIANTS:
        for d in ML_DETECTORS:
            for s in ALL_SEEDS:
                keys.append(detector_key(v, d, "three", s))
    return list(dict.fromkeys(keys))


# ----------------------------------------------------------------------------- seed-42 checkpoint (V0)
def check_seed42(D: Data, max_workers: int) -> dict:
    """Unmodified wesad_baseline.loso (n_jobs -1, as published) vs the Round 2 engine (V0, seed 42, Round 1 execution
    settings) and both vs the published files. STOP (SystemExit) on any difference."""
    wb = rc.import_baseline()
    rc.assert_no_thread_cap()
    pers = wb.personalise(D.raw)
    sc = ~D.calib
    raw_s = D.raw[sc].reset_index(drop=True)
    res = {"impl_fp": IMPL_FP, "input_fp": D.input_fp, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    for task in ("binary", "three"):
        t0 = time.time()
        methods, pref, _, imp_ref = wb.loso(D.raw, pers, task)
        t_ref = time.time() - t0
        dets = methods if task == "binary" else [m for m in methods if not m.startswith("rule")]
        keys = {m: detector_key("V0", m, task, REF_SEED) for m in dets}
        run_info = run_pieces(D, list(keys.values()), max_workers)
        mine = {m: load_piece(D, k) for m, k in keys.items()}
        r = {"wesad_baseline_loso_runtime_s": round(t_ref, 1), "engine_runtime_s": run_info["seconds"],
             "prediction_mismatches_vs_unmodified_loso": {m: int((mine[m]["preds"] != pref[m]).sum()) for m in dets}}
        per, _, pooled = wb.score(raw_s, {m: mine[m]["preds"][sc] for m in dets}, dets, task)
        pub = pd.read_csv(rc.BASELINE_OUT / f"per_subject_{task}.csv")
        pub = pub[pub.method.isin(dets)]
        chk = per.merge(pub, on=["method", "subject"], suffixes=("", "_pub"), how="outer", indicator=True)
        r["rows_compared"] = int(len(chk))
        r["rows_unmatched"] = int((chk._merge != "both").sum())
        r["max_abs_f1_diff_vs_published"] = float((chk.f1 - chk.f1_pub).abs().max())
        r["max_abs_accuracy_diff_vs_published"] = float((chk.accuracy - chk.accuracy_pub).abs().max())
        r["n_windows_mismatches"] = int((chk.n_windows != chk.n_windows_pub).sum())
        pj = json.loads((rc.BASELINE_OUT / f"results_{task}.json").read_text())["pooled"]
        r["pooled_confusion_mismatches"] = {m: int(pooled[m]["confusion_matrix"] != pj[m]["confusion_matrix"])
                                            for m in dets}
        summ = per.groupby("method")[["f1", "accuracy"]].agg(["mean", "std"]).round(3)
        pub_s = pd.read_csv(rc.BASELINE_OUT / f"summary_{task}.csv", header=[0, 1], index_col=0).loc[dets]
        r["max_abs_summary_diff_3dp"] = float(np.abs(summ.loc[dets].values - pub_s.values).max())
        ok = (r["rows_unmatched"] == 0 and r["rows_compared"] == 15 * len(dets)
              and r["max_abs_f1_diff_vs_published"] <= TOL and r["max_abs_accuracy_diff_vs_published"] <= TOL
              and r["n_windows_mismatches"] == 0 and r["max_abs_summary_diff_3dp"] < 1e-9
              and sum(r["prediction_mismatches_vs_unmodified_loso"].values()) == 0
              and sum(r["pooled_confusion_mismatches"].values()) == 0)
        if task == "binary":
            pub_imp = pd.read_csv(rc.BASELINE_OUT / "feature_importance_binary.csv", index_col=0)
            for vt in ("universal", "personal"):
                fold = np.array([mine[f"rf_{vt}"]["importances"][h] for h in D.subjects])     # 15 x 14
                ref_cols = [f"{h}_{vt}" for h in D.subjects]
                r[f"importance_{vt}_max_abs_diff_vs_unmodified_loso_folds"] = float(
                    np.abs(fold - imp_ref[ref_cols].T.values).max())
                r[f"importance_{vt}_max_abs_diff_vs_published_csv"] = float(
                    np.abs(fold.mean(axis=0) - pub_imp.loc[D.F, vt].values).max())
                ok = ok and r[f"importance_{vt}_max_abs_diff_vs_unmodified_loso_folds"] == 0.0 \
                    and r[f"importance_{vt}_max_abs_diff_vs_published_csv"] <= TOL
        r["passed"] = bool(ok)
        res[task] = r
    res["passed"] = bool(res["binary"]["passed"] and res["three"]["passed"])
    PARTIAL.mkdir(parents=True, exist_ok=True)
    (PARTIAL / "seed42_check.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2), flush=True)
    if not res["passed"]:
        raise SystemExit("STOP: V0 seed-42 does NOT reproduce the published results (see _partial/seed42_check.json)")
    return res


def seed42_passed(D: Data) -> bool:
    p = PARTIAL / "seed42_check.json"
    if not p.exists():
        return False
    r = json.loads(p.read_text())
    return bool(r.get("passed")) and r.get("impl_fp") == IMPL_FP and r.get("input_fp") == D.input_fp


# ----------------------------------------------------------------------------- Round 1 cross-check (V0 seeds 0-9)
def check_round1(D: Data) -> dict:
    """V0 seeds 0-9, recomputed here, must equal Round 1 seeds_per_subject_binary.csv (main group) exactly."""
    wb = rc.import_baseline()
    r1 = pd.read_csv(rc.OUT / "seeds_per_subject_binary.csv")
    r1 = r1[r1.group == "main"].set_index(["method", "seed", "subject"])
    sc = ~D.calib
    raw_s = D.raw[sc].reset_index(drop=True)
    mx, n = 0.0, 0
    for d in ML_DETECTORS:
        for s in SEEDS:
            P = load_piece(D, detector_key("V0", d, "binary", s))
            per, _, _ = wb.score(raw_s, {d: P["preds"][sc]}, [d], "binary")
            for _, row in per.iterrows():
                ref = r1.loc[(d, s, row.subject)]
                mx = max(mx, abs(row.f1 - ref.f1), abs(row.accuracy - ref.accuracy))
                assert row.n_windows == ref.n_windows
                n += 1
    res = {"rows_compared": n, "max_abs_diff_vs_round1": mx, "passed": bool(n == 600 and mx <= TOL)}
    (PARTIAL / "round1_crosscheck.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res), flush=True)
    if not res["passed"]:
        raise SystemExit("STOP: V0 seeds 0-9 differ from Round 1 (see _partial/round1_crosscheck.json)")
    return res


# ----------------------------------------------------------------------------- fold diagnostics (no model fitting)
def fold_diagnostics(D: Data) -> pd.DataFrame:
    rows = []
    for v, (policy, tf, group) in VARIANTS.items():
        sm = score_mask(D, policy)
        for h in D.subjects:
            tr, te = train_mask(D, policy, h), D.subj == h
            st = fold_statistics(D, tf, policy, h)
            Z = apply_transform(D, tf, st)
            g = D.stats[h]
            a = np.abs(Z[np.isfinite(Z)])
            ah = np.abs(Z[te & sm])
            ah = ah[np.isfinite(ah)]
            r = {"variant": v, "variant_group": group, "policy": policy, "transform": tf, "held_out_subject": h,
                 "n_train_rows": int(tr.sum()), "n_train_calib_rows": int((tr & D.calib).sum()),
                 "n_train_overlap_rows": int((tr & D.overlap).sum()), "n_heldout_scored": int((te & sm).sum()),
                 "n_heldout_nan_cells_before_imputation": int(np.isnan(Z[te & sm]).sum()),
                 "n_abs_z_gt10_all_rows": int((a > 10).sum()), "prop_abs_z_gt10_all_rows": float((a > 10).mean()),
                 "max_abs_z_all_rows": float(a.max()), "n_abs_z_gt10_heldout_scored": int((ah > 10).sum()),
                 "prop_abs_z_gt10_heldout_scored": float((ah > 10).mean()) if len(ah) else np.nan,
                 "max_abs_z_heldout_scored": float(ah.max()) if len(ah) else np.nan,
                 "n_features_floor_binding_heldout": np.nan, "n_features_floor_binding_train_mean": np.nan,
                 "floor_ratio_training_over_published_median_features": np.nan,
                 "scale_fallback_count": st.get("scale_fallback", np.nan),
                 "center_fallback_count": st.get("center_fallback", np.nan)}
            if tf in ("V0", "V1"):
                fl = (lambda s: 0.1 * D.stats[s]["w"]) if tf == "V0" else (lambda s: st["floor"])
                r["n_features_floor_binding_heldout"] = int((fl(h) > g["sdc"]).sum())
                r["n_features_floor_binding_train_mean"] = float(np.mean(
                    [(fl(s) > D.stats[s]["sdc"]).sum() for s in D.subjects if s != h]))
                if tf == "V1":
                    r["floor_ratio_training_over_published_median_features"] = float(
                        np.median(st["floor"] / (0.1 * g["w"])))
            rows.append(r)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- main
def _reexec_without_thread_caps() -> None:
    bad = [k for k in rc.THREAD_CAP_VARS if k in os.environ]
    if bad and not os.environ.get("ROUND2_REEXEC"):
        print(f"removing thread-cap variables {bad} for this experiment subprocess only", flush=True)
        env = {k: v for k, v in os.environ.items() if k not in rc.THREAD_CAP_VARS}
        env["ROUND2_REEXEC"] = "1"
        sys.exit(subprocess.run([sys.executable, "-m", "src.round2_variants", *sys.argv[1:]], env=env,
                                cwd=str(rc.ROOT)).returncode)


RESUME = r"..\..\..\.venv\Scripts\python -m src.round2_variants --run   (from software\ml-models\wesad_edge_model)"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check-seed42", action="store_true")
    g.add_argument("--run", action="store_true")
    ap.add_argument("--max-workers", type=int, default=4)
    args = ap.parse_args()
    _reexec_without_thread_caps()
    rc.assert_no_thread_cap()
    t0 = time.time()
    D = Data()
    PARTIAL.mkdir(parents=True, exist_ok=True)
    meta_path = PARTIAL / "run_meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"runs": []}
    try:
        if args.check_seed42:
            check_seed42(D, args.max_workers)
            meta["runs"].append({"step": "check_seed42", "seconds": round(time.time() - t0, 1),
                                 "started": time.strftime("%Y-%m-%d %H:%M:%S")})
        else:
            if not seed42_passed(D):
                raise SystemExit("run --check-seed42 first (no passing seed-42 check for this implementation)")
            info = run_pieces(D, all_keys(), args.max_workers)
            rc.atomic_write_csv(fold_diagnostics(D), PARTIAL / "diagnostics_folds.csv")
            check_round1(D)
            meta["runs"].append({"step": "run", **info, "wall_seconds": round(time.time() - t0, 1),
                                 "started": time.strftime("%Y-%m-%d %H:%M:%S")})
    except KeyboardInterrupt:
        print(f"\ninterrupted; completed pieces are kept. Resume with:\n  {RESUME}", flush=True)
        sys.exit(130)
    finally:
        meta_path.write_text(json.dumps(meta, indent=2))
    print(f"done in {time.time() - t0:.0f} s", flush=True)


if __name__ == "__main__":
    main()
