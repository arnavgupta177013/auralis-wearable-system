"""
Real-data parity of the embedded pipeline (firmware/esp32/auralis_model_d/inference_pipeline.h, host-compiled) against
the Python streaming reference src/stream_ref.py on the 15 WESAD subjects.

Run from software/ml-models/wesad_edge_model:
    python -m src.firmware_pipeline_parity --data C:\\datasets\\WESAD [--subjects S2 S5] [--jobs 8]

Three comparisons per subject (calibration = first 300 s of the baseline condition, as in training):
  1. NUMERICAL: features and the imputing logit z of the C pipeline (float32) vs stream_ref in float32 and float64,
     on every window where both are finite. Separately, NaN-pattern mismatches.
  2. SAFETY POLICY: the C pipeline withholds windows that the research reference scores. A Python re-implementation of
     the same gating rules (training quality flags, Step F G1 on the raw BVP window, EDA flat/low, settle times,
     calibration rules) is applied to the stream_ref float32 windows; the C VALID set must equal it. Window and 4-of-5
     smoothed decisions are then compared (a) on windows eligible in both (numerical classification parity) and (b) as
     alerts of the unrestricted reference that the C pipeline withholds (policy differences, counted by reason).
  3. EMULATED MAX30100 ACQUISITION (measurement, no pass/fail): the subject's 64 Hz BVP is re-sampled with a cubic
     spline at an emulated sensor rate that differs from the configured 100 sps, quantised to 16-bit IR codes in the
     inverted polarity, read through a 16-sample FIFO at jittered intervals, and passed through ppg_frontend.h back to
     the 64 Hz grid. Reported: hr_mean differences and decision agreement vs the reference. It measures the
     resampling and sample-clock layer on real pulse shapes; it is NOT evidence about the physical sensor.

TOLERANCES (fixed before this script was first run; the firmware-vs-reference tolerances already used by
tests/test_synthetic_parity.py FirmwareFrontEndParity for the same arithmetic): vs stream_ref float32
    hr_mean <= 1e-3 bpm, eda_slope_rel <= 1e-4, scr_count_rel exact, z <= 1e-4; window and smoothed decisions on
    windows eligible in both: 100 % identical; C VALID set == Python policy reference: identical.
float64 differences are reported, not asserted (float32 vs float64 rounding is a known, documented effect).

Outputs (aggregate only; no window-level or raw data is written; the CSV is git-ignored):
    results/metrics/embedded_pipeline_parity_subjects.csv   per-subject aggregate counts and maxima
    results/metrics/embedded_pipeline_parity_summary.json   pooled numbers used by the documentation and tests
                                                            (deterministic: no run-time values, no subject identifiers)
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from src import preprocessing as pp
from src import stream_ref as S

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "results" / "metrics"
WORK = ROOT / "build" / "embedded_parity"
FEATS = ["hr_mean", "eda_slope_rel", "scr_count_rel"]
TOL = {"hr_mean": 1e-3, "eda_slope_rel": 1e-4, "scr_count_rel": 0.0, "z": 1e-4}

# reason bits (firmware/esp32/auralis_model_d/inference_status.h)
REASONS = ["not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated",
           "ppg_discontinuity", "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing",
           "eda_insufficient_data", "eda_invalid_sample", "eda_flat", "eda_low", "nonfinite_feature",
           "ppg_rate_implausible", "ppg_clock_unlocked",
           "ppg_no_pulse_evidence"]
VALID, WITHHELD, NOT_READY = 2, 1, 0

# emulated acquisition (illustrative values: the MAX30100 data sheet specifies no sample-rate accuracy)
EMU_RATE_HZ, EMU_READ_MS, EMU_JITTER_MS, EMU_SEED = 101.3, 40.0, 10.0, 7
EMU_DC, EMU_GAIN = 32768.0, 8.0


def build_replay() -> Path:
    from tests import embedded_build as EB
    return EB.compile_c(EB.FIRMWARE / "test" / "pipeline_replay.c", "pipeline_replay")


# ----------------------------------------------------------------------------- Python policy reference
def flat_railed(x: np.ndarray) -> bool:
    """src/predict.py ppg_flat_railed on float32 values (the C rule's arithmetic)."""
    if len(x) == 0:
        return True
    mx, mn = x.max(), x.min()
    if not mx - mn > 0:
        return True
    c = max(int((x == mx).sum()), int((x == mn).sum())) - 1
    return c / len(x) > 0.02


def seq_mean_f32(x: np.ndarray) -> np.float32:
    s = np.float32(0)
    for v in x:
        s = np.float32(s + v)
    return np.float32(s / np.float32(len(x)))


def motion_sd(accmag: np.ndarray, n: int) -> float:
    seg = accmag[8 * (n - 120):8 * n]
    return float(np.sqrt(max(np.mean(seg * seg) - np.mean(seg) ** 2, 0.0))) if len(seg) == 960 else np.nan


# PPG acquisition integrity (firmware/esp32/auralis_model_d/ppg_integrity.h), ported for the policy reference
PPGI_BLOCK_EDA_N, PPGI_BLOCK_MIN_N, PPGI_RATIO_MIN = 10, 80, 1.0
PPG_HORIZON_EDA_N = 144                     # (settle 6 s + 30 s) x 4 Hz: IP_PPG_HORIZON_US on the EDA clock


def integrity_blocks(bvp: np.ndarray, n_eda: int) -> tuple:
    """ppg_integrity.h on the replay stream. Replay mode has no filter resets and pushes 16 BVP samples before each EDA
    sample, so the block closed at EDA count n (n % 10 == 0) holds BVP samples [16 (n - 10), 16 n). Returns the EDA
    counts of the failed blocks and every evaluated block's ratio (band-pass in float64: the C filter runs in float32;
    blocks whose ratio lies within 1e-3 of the limit are counted so that a rounding-level disagreement is visible)."""
    from scipy.signal import sosfilt
    c = S.design_constants()
    x = bvp.astype(np.float32).astype(np.float64)
    y = sosfilt(np.asarray(c["bvp_sos"]), x, zi=np.asarray(c["bvp_zi"]) * x[0])[0]
    d2 = np.full_like(x, np.nan)
    d2[2:] = x[2:] - 2.0 * x[1:-1] + x[:-2]
    fails, ratios = [], []
    for n in range(PPGI_BLOCK_EDA_N, n_eda + 1, PPGI_BLOCK_EDA_N):
        a, b = 16 * (n - PPGI_BLOCK_EDA_N), min(16 * n, len(x))
        if b - a < PPGI_BLOCK_MIN_N:
            continue
        yy, dd = y[a:b], d2[a:b]
        dd = dd[np.isfinite(dd)]
        sy, ny, sd, nd = float(np.dot(yy, yy)), len(yy), float(np.dot(dd, dd)), len(dd)
        ok = ny > 0 and nd > 0 and sd > 0 and sy > 0 and sy * 6.0 * nd > PPGI_RATIO_MIN * sd * ny
        ratios.append((sy / ny) / (sd / (6.0 * nd)) if nd and sd > 0 else 0.0)
        if not ok:
            fails.append(n)
    return np.array(fails, dtype=int), np.array(ratios)


def policy_reference(ref32: pd.DataFrame, bvp: np.ndarray, eda: np.ndarray, accmag, i0: int, i1: int,
                     model: dict, sig: dict) -> tuple:
    """Eligibility of each stream_ref float32 window under the pipeline's rules (replay mode: no acquisition faults)."""
    b32, e32 = bvp.astype(np.float32), eda.astype(np.float32)
    n = np.rint((ref32.t_start_s.values + 30) * 4).astype(int)
    fails, _ = integrity_blocks(bvp, int(n.max()) if len(n) else 0)
    rows = []
    for k, nk in enumerate(n):
        r = ref32.iloc[k]
        why = set()
        if 16 * nk < 2304:
            why.add("ppg_insufficient_data")
        if flat_railed(b32[16 * nk - 1920:16 * nk]):
            why.add("ppg_flat_railed")
        if np.any((fails <= nk) & (nk - fails < PPG_HORIZON_EDA_N)):
            why.add("ppg_no_pulse_evidence")
        if not np.isfinite(r.hr_mean):
            why.add("hr_missing")
        elif r.ppg_quality < 0.5 or r.n_beats < 15:
            why.add("ppg_low_quality")
        if nk < 280:
            why.add("eda_insufficient_data")
        if np.float32(r.eda_range) < 0.005:
            why.add("eda_flat")
        if seq_mean_f32(e32[nk - 120:nk]) < 0.05:
            why.add("eda_low")
        rows.append((nk, why))
    # calibration rules (src/predict.py check_calibration), cal windows = those entirely inside [i0, i1)
    cal = 0
    seg = e32[i0:i1]
    if float(seg.max()) - float(seg.min()) < 0.005:
        cal |= 1 << 1
    if not float(np.mean(seg.astype(float))) >= 0.05:
        cal |= 1 << 2
    cw = [(nk, why) for nk, why in rows if i0 + 120 <= nk <= i1]
    bad = sum(1 for nk, why in cw if why & {"hr_missing", "ppg_low_quality", "ppg_flat_railed"})
    if (bad / len(cw) if cw else 1.0) > 0.5:
        cal |= 1 << 3
    if accmag is not None:
        fm = np.mean([motion_sd(accmag, nk) > 0.1 for nk, _ in cw]) if cw else 0.0
        if fm > 0.25:
            cal |= 1 << 4
    ref = model["calibration"]["wesad_reference_values_uS"]
    for s in ("sigma_lp_cal", "sigma_ph_cal"):
        v, lo, hi = sig[s], ref[f"{s}_min"], ref[f"{s}_max"]
        if not (np.isfinite(v) and v > 0):
            cal |= 1 << 0
        elif not lo / 10 <= v <= hi * 10:
            cal |= 1 << 5
        elif not lo <= v <= hi:
            cal |= 1 << 16                              # warning: outside the WESAD range, within 10x
    accepted = (cal & 0xFFFF) == 0
    elig = np.array([accepted and nk >= i1 and not why for nk, why in rows])
    return elig, [why for _, why in rows], cal, len(cw)


def smooth_policy(alerts: np.ndarray, eligible: np.ndarray, m=4, nwin=5) -> np.ndarray:
    """Device smoother: every window pushed, withheld windows as 0."""
    hist, out = [0] * nwin, []
    for a, e in zip(alerts, eligible):
        hist = hist[1:] + [int(a) if e else 0]
        out.append(int(sum(hist) >= m) if e else 0)
    return np.array(out)


# ----------------------------------------------------------------------------- one subject
def run_c(exe: Path, args: list) -> tuple:
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError(f"pipeline_replay failed: {r.stderr}")
    import io
    return pd.read_csv(io.StringIO(r.stdout)), r.stderr


def emulate_raw(bvp: np.ndarray) -> np.ndarray:
    from scipy.interpolate import CubicSpline
    t64 = np.arange(len(bvp)) / 64.0
    tk = 0.001 + np.arange(int((t64[-1] - 0.001) * EMU_RATE_HZ)) / EMU_RATE_HZ
    v = CubicSpline(t64, bvp)(tk)
    return np.clip(np.rint(EMU_DC - EMU_GAIN * v), 0, 65535).astype(int)


def subject_job(args) -> dict:
    name, pkl, exe = args
    model = json.loads((S.MODELS / "stress_lr_D_w30.json").read_text(encoding="utf-8"))
    raw = pp.load_subject(pkl)
    c0, c1 = pp.calibration_period_s(raw["label"])
    i0, i1 = int(round(c0 * 4)), int(round(c1 * 4))
    bvp, eda = raw["BVP"], raw["EDA"]
    accmag = np.linalg.norm(raw["ACC"], axis=1)
    d = WORK / name
    d.mkdir(parents=True, exist_ok=True)
    np.savetxt(d / "bvp.txt", bvp, fmt="%.17g")
    np.savetxt(d / "eda.txt", eda, fmt="%.17g")
    np.savetxt(d / "acc.txt", accmag, fmt="%.17g")
    t = time.perf_counter()
    c, c_err = run_c(exe, ["replay", d / "bvp.txt", d / "eda.txt", i0, d / "acc.txt"])
    np.savetxt(d / "raw_ir.txt", emulate_raw(bvp), fmt="%d")
    em, em_err = run_c(exe, ["max30100", d / "raw_ir.txt", EMU_RATE_HZ, EMU_READ_MS, EMU_JITTER_MS, EMU_SEED,
                             d / "eda.txt", i0, d / "acc.txt"])
    t_c = time.perf_counter() - t
    for f in d.glob("*.txt"):                       # no copies of the recording are left behind
        f.unlink()
    ref32, cal32, _ = S.run_stream(bvp, eda, i0, i1, S.design_constants(), model, T=np.float32)
    ref64, cal64, _ = S.run_stream(bvp, eda, i0, i1, S.design_constants(), model, T=float)
    j = dict(name=name, i0=i0, i1=i1, c=c, c_err=c_err, em=em, em_err=em_err, ref32=ref32, cal32=cal32,
             ref64=ref64, cal64=cal64, bvp=bvp, eda=eda, accmag=accmag, model=model, t_c=t_c)
    return analyse(j)                               # aggregates only leave the worker


def analyse(j: dict) -> tuple:
    c, ref32, ref64, model = j["c"], j["ref32"], j["ref64"], j["model"]
    out = {"subject": j["name"], "n_windows_c": len(c), "n_windows_ref": len(ref32)}
    assert len(c) == len(ref32) == len(ref64), (j["name"], len(c), len(ref32), len(ref64))
    np.testing.assert_allclose(c.t_end_s.values, ref32.t_start_s.values + 30, atol=1e-6)
    # 1. numerical
    for ref, tag in ((ref32, "f32"), (ref64, "f64")):
        for f in FEATS + ["z"]:
            a = c["z_imputed" if f == "z" else f].values.astype(float)
            b = ref[f].values.astype(float)
            both = np.isfinite(a) & np.isfinite(b)
            out[f"{f}_nan_mismatch_{tag}"] = int((np.isfinite(a) != np.isfinite(b)).sum())
            out[f"{f}_max_abs_diff_{tag}"] = float(np.max(np.abs(a[both] - b[both]))) if both.any() else 0.0
            out[f"{f}_n_both_finite_{tag}"] = int(both.sum())
    # 2. policy
    elig, why, cal_py, n_cw = policy_reference(ref32, j["bvp"], j["eda"], j["accmag"], j["i0"], j["i1"], model, j["cal32"])
    cv = c.inference.values == VALID
    out["c_cal_result"] = int(j["c_err"].split("cal_result ")[1].split()[0])
    out["cal_windows_c"] = int(j["c_err"].split("cal_windows ")[1].split()[0])
    for k in ("sigma_lp_cal", "sigma_ph_cal"):          # per-subject calibration statistics (local CSV only)
        out[k + "_c"] = float(j["c_err"].split(k + " ")[1].split()[0])
        out[k + "_py32"], out[k + "_py64"] = float(j["cal32"][k]), float(j["cal64"][k])
    out["py_cal_result"] = int(cal_py)
    out["cal_accepted_c"] = int((out["c_cal_result"] & 0xFFFF) == 0)
    out["cal_windows_py"] = n_cw
    out["valid_c"], out["eligible_py"] = int(cv.sum()), int(elig.sum())
    _, ratios = integrity_blocks(j["bvp"], int(np.rint(c.t_end_s.values.max() * 4)))
    out["integrity_blocks"], out["integrity_blocks_failed"] = len(ratios), int((ratios <= PPGI_RATIO_MIN).sum())
    out["integrity_blocks_near_limit"] = int((np.abs(ratios - PPGI_RATIO_MIN) < 1e-3).sum())
    out["integrity_ratio_min"] = float(ratios.min()) if len(ratios) else np.nan
    out["integrity_ratio_p01"] = float(np.percentile(ratios, 1)) if len(ratios) else np.nan
    nopulse = np.array([("ppg_no_pulse_evidence" in w) for w in why])
    others = np.array([bool(w - {"ppg_no_pulse_evidence"}) for w in why])
    out["windows_withheld_only_by_integrity"] = int((nopulse & ~others).sum())
    out["windows_withheld_only_by_integrity_after_cal"] = int((nopulse & ~others & (c.t_end_s.values * 4 >= j["i1"])).sum())
    out["valid_set_mismatch"] = int((cv != elig).sum())
    post = c.t_end_s.values * 4 >= j["i1"]
    out["windows_after_calibration"] = int(post.sum())
    both = cv & elig
    for ref, tag in ((ref32, "f32"), (ref64, "f64")):
        out[f"window_alert_diff_eligible_{tag}"] = int((c.window_alert.values[both] != ref.alert_z.values[both]).sum())
        pol = smooth_policy(ref.alert_z.values, cv)
        out[f"smoothed_alert_diff_vs_policy_smoother_{tag}"] = int((c.smoothed_alert.values != pol).sum())
        # unrestricted reference (every window scored, research behaviour) vs the pipeline
        ua, us = ref.alert_z.values[post], ref.alert_smoothed_device.values[post]
        out[f"ref_window_alerts_after_cal_{tag}"] = int(ua.sum())
        out[f"ref_window_alerts_withheld_by_pipeline_{tag}"] = int((ua == 1)[~cv[post]].sum())
        out[f"ref_smoothed_alerts_after_cal_{tag}"] = int(us.sum())
        out[f"smoothed_alert_lost_by_policy_{tag}"] = int(((us == 1) & (c.smoothed_alert.values[post] == 0)).sum())
        out[f"smoothed_alert_added_by_policy_{tag}"] = int(((us == 0) & (c.smoothed_alert.values[post] == 1)).sum())
    # the evaluation's scored windows (labelled, outside calibration; results/metrics/features_w30.csv)
    off = S.offline_table()
    off = off[off.subject == j["name"]]
    al = S.alerts(off, model)                                   # offline evaluation decisions (gap-aware smoothing)
    key = np.rint(c.t_end_s.values - 30).astype(int)
    pos = {k: i for i, k in enumerate(key)}
    idx = np.array([pos[int(round(t))] for t in al.t_start_s.values])
    out["scored_windows"] = len(al)
    out["scored_valid_c"] = int(cv[idx].sum())
    out["scored_offline_window_alerts"] = int(al.a_win.sum())
    out["scored_offline_window_alerts_withheld_by_c"] = int(((al.a_win.values == 1) & ~cv[idx]).sum())
    out["scored_window_alert_diff_where_c_valid"] = int((al.a_win.values[cv[idx]] != c.window_alert.values[idx][cv[idx]]).sum())
    out["scored_offline_smoothed_alerts"] = int(al.a_s45.sum())
    out["scored_offline_smoothed_alerts_not_raised_by_c"] = int(((al.a_s45.values == 1) & (c.smoothed_alert.values[idx] == 0)).sum())
    out["scored_c_smoothed_alerts_not_in_offline"] = int(((al.a_s45.values == 0) & (c.smoothed_alert.values[idx] == 1)).sum())
    out["c_window_alerts"] = int(c.window_alert.sum())
    out["c_smoothed_alerts"] = int(c.smoothed_alert.sum())
    reasons = {}
    w = ~cv & post
    for r in REASONS:
        bit = 1 << REASONS.index(r)
        reasons[r] = int(((c.reasons.values & bit) != 0)[w].sum())
        reasons[r + "__ref_alert"] = int((((c.reasons.values & bit) != 0) & (ref32.alert_z.values == 1))[w].sum())
    # 3. emulated acquisition (measurement)
    em = j["em"]
    assert len(em) == len(ref32)
    a, b = em.hr_mean.values.astype(float), ref32.hr_mean.values.astype(float)
    bf = np.isfinite(a) & np.isfinite(b)
    dh = np.abs(a[bf] - b[bf])
    ev = em.inference.values == VALID
    eb = ev & elig
    out.update(emu_windows=len(em), emu_valid=int(ev.sum()), emu_valid_set_mismatch_vs_py=int((ev != elig).sum()),
               emu_hr_both_finite=int(bf.sum()), emu_hr_nan_mismatch=int((np.isfinite(a) != np.isfinite(b)).sum()),
               emu_hr_abs_diff_median=float(np.median(dh)) if len(dh) else np.nan,
               emu_hr_abs_diff_p95=float(np.percentile(dh, 95)) if len(dh) else np.nan,
               emu_hr_abs_diff_max=float(dh.max()) if len(dh) else np.nan,
               emu_both_valid=int(eb.sum()),
               emu_window_alert_diff_both_valid=int((em.window_alert.values[eb] != ref32.alert_z.values[eb]).sum()),
               emu_cal_result=int(j["em_err"].split("cal_result ")[1].split()[0]))
    fe_line = [l for l in j["em_err"].splitlines() if l.startswith("ppg_rate_hz")][0].split()
    kv = dict(zip(fe_line[0::2], fe_line[1::2]))
    out.update(emu_rate_est_hz=float(kv["ppg_rate_hz"]), emu_timing_resyncs=int(kv["timing_resyncs"]),
               emu_overflow_events=int(kv["overflow_events"]), emu_saturated=int(kv["saturated"]),
               emu_contact_invalid=int(kv["contact_invalid"]))
    return out, reasons


def summarise(rows: list, reasons: list) -> dict:
    df = pd.DataFrame(rows)
    s = {"n_subjects": len(df), "tolerances_vs_float32": TOL,
         "emulation": {"true_rate_hz": EMU_RATE_HZ, "configured_rate_hz": 100.0, "read_ms": EMU_READ_MS,
                       "jitter_ms": EMU_JITTER_MS, "seed": EMU_SEED}}
    for col in df.columns:
        if col == "subject":
            continue
        if col.startswith("sigma_"):
            continue
        if col.startswith("integrity_ratio"):              # pooled margin above the limit: smallest subject value
            s[col + "_subject_min"] = float(df[col].min())
            continue
        if "max_abs_diff" in col or col.endswith("_max"):
            s[col] = float(df[col].max())
        elif col.startswith("emu_hr_abs_diff_median") or col.startswith("emu_hr_abs_diff_p95") or col == "emu_rate_est_hz":
            s[col + "_subject_max"] = float(df[col].max())
        elif col in ("c_cal_result", "py_cal_result", "emu_cal_result"):
            continue
        else:
            s[col] = int(df[col].sum())
    rej = 0xFFFF
    s["cal_reject_bits_c_vs_py_mismatch_subjects"] = int(((df.c_cal_result & rej) != (df.py_cal_result & rej)).sum())
    # warning bits may differ for the subjects whose sigma DEFINES the WESAD min / max (float32 rounding at the bound)
    s["cal_warning_bits_c_vs_py_mismatch_subjects"] = int(((df.c_cal_result & ~rej) != (df.py_cal_result & ~rej)).sum())
    s["sigma_max_rel_diff_c_vs_py64"] = float(max((df.sigma_lp_cal_c / df.sigma_lp_cal_py64 - 1).abs().max(),
                                                  (df.sigma_ph_cal_c / df.sigma_ph_cal_py64 - 1).abs().max()))
    s["sigma_max_rel_diff_py32_vs_py64"] = float(max((df.sigma_lp_cal_py32 / df.sigma_lp_cal_py64 - 1).abs().max(),
                                                     (df.sigma_ph_cal_py32 / df.sigma_ph_cal_py64 - 1).abs().max()))
    s["cal_result_emu_vs_c_mismatch_subjects"] = int((df.emu_cal_result != df.c_cal_result).sum())
    s["cal_windows_c_vs_py_mismatch_subjects"] = int((df.cal_windows_c != df.cal_windows_py).sum())
    s["cal_result_bits_by_subject_count"] = {str(k): int(v) for k, v in df.c_cal_result.value_counts().items()}
    s["withheld_after_cal_by_reason"] = {k: int(sum(r[k] for r in reasons)) for k in reasons[0]}
    return s, df


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--subjects", nargs="*")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--no-write", action="store_true")
    a = ap.parse_args()
    from joblib import Parallel, delayed
    exe = build_replay()
    subs = [s for s in pp.find_subjects(Path(a.data)) if not a.subjects or s[0] in a.subjects]
    t0 = time.time()
    res = Parallel(n_jobs=a.jobs)(delayed(subject_job)((n, p, exe)) for n, p in subs)
    rows, reasons = zip(*res)
    s, df = summarise(list(rows), list(reasons))
    print(json.dumps(s, indent=1))
    print(f"elapsed {time.time() - t0:.1f} s", file=sys.stderr)      # not part of the (deterministic) summary
    if not a.no_write:
        METRICS.mkdir(parents=True, exist_ok=True)
        df.to_csv(METRICS / "embedded_pipeline_parity_subjects.csv", index=False)
        (METRICS / "embedded_pipeline_parity_summary.json").write_text(json.dumps(s, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
