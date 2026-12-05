"""
Shared helpers for the reviewer runs (NOTES.md, "Reviewer runs — pre-registration").

Used by src/harness15.py (Part 1) and src/seed_study.py (Parts 2-3). Nothing here changes an existing module:
the frozen baseline (../wesad_baseline/wesad_baseline.py) is imported read-only and none of its globals are modified.
"""

import ctypes
import hashlib
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import wilcoxon

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "results" / "metrics"
OUT = ROOT / "results" / "reviewer_runs"
PARTIAL = OUT / "_partial"
BASELINE_DIR = ROOT.parent / "wesad_baseline"
BASELINE_OUT = BASELINE_DIR / "out"
SHORTCUT_LABEL = "Shortcut diagnostic — NOT a candidate deployment model"

# Threading (see NOTES.md, reviewer runs, deviation 1). XGBoost 3.2 `hist` results depend on the number of threads
# (deterministic for a fixed count). The published baseline ran xgboost with n_jobs=-1 = 12 threads on this machine
# and no thread-capping environment variable; OMP_NUM_THREADS=1 caps xgboost even with an explicit n_jobs=12.
# Therefore: XGBoost always runs with exactly XGB_THREADS threads, sequentially in the main process (no workers,
# no oversubscription), and no thread-capping variable may be set. RF (verified thread-invariant) runs with
# n_jobs=1 inside up to 4 joblib worker processes.
XGB_THREADS = 12
THREAD_CAP_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                   "VECLIB_MAXIMUM_THREADS")


def assert_no_thread_cap() -> None:
    bad = {k: os.environ[k] for k in THREAD_CAP_VARS if k in os.environ}
    assert not bad, f"thread-capping environment variables set ({bad}); XGBoost would not match the published run"
    assert (os.cpu_count() or 0) >= XGB_THREADS, f"need >= {XGB_THREADS} logical CPUs (published run used 12)"


def import_baseline():
    """Import the frozen baseline module in-process. Read-only: no global (SEED, HAVE_XGB, ...) is changed."""
    if str(BASELINE_DIR) not in sys.path:
        sys.path.insert(0, str(BASELINE_DIR))
    import wesad_baseline as wb
    assert wb.HAVE_XGB, "xgboost must be importable (the published baseline ran with xgboost)"
    assert wb.SEED == 42 and wb.WIN_S == 60 and wb.STEP_S == 15, "unexpected baseline constants"
    return wb


# ----------------------------------------------------------------------------- resources
class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def free_ram_gb() -> float:
    """Available physical RAM in GB (Windows API; no extra dependency). NaN if unavailable."""
    try:
        m = _MemStatus()
        m.dwLength = ctypes.sizeof(_MemStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullAvailPhys / 1e9
    except Exception:                                      # non-Windows: be conservative
        return float("nan")


def n_workers(max_workers: int = 4) -> int:
    """Pre-registered rule: 4 workers if free RAM > 4 GB, 2 if 2.5-4 GB, else 1 (sequential)."""
    gb = free_ram_gb()
    if np.isnan(gb):
        return 1
    if gb > 4.0:
        return min(4, max_workers)
    if gb > 2.5:
        return min(2, max_workers)
    return 1


# ----------------------------------------------------------------------------- files
def atomic_write_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    os.replace(tmp, path)


def window_hash(t_start: np.ndarray, label: np.ndarray) -> str:
    """Hash of a subject's scored windows (start times + labels); lets us assert matched windows across runs
    without writing timestamps to any output."""
    a = np.ascontiguousarray(np.asarray(t_start, dtype=np.float64))
    b = np.ascontiguousarray(np.asarray(label, dtype=np.int64))
    return hashlib.sha256(a.tobytes() + b.tobytes()).hexdigest()[:16]


def subj_key(s: str) -> int:
    return int(s[1:])


# ----------------------------------------------------------------------------- statistics
def wilcoxon_pair(a: pd.Series, b: pd.Series) -> dict:
    """Paired two-sided Wilcoxon signed-rank on per-subject values, a vs b (aligned by subject).

    Same convention as wesad_baseline.wilcoxon_tests: scipy.stats.wilcoxon(a, b, method="auto"); the reported
    method is "exact" only if n <= 50 and there are no zero and no tied |differences|, otherwise
    "normal approximation". All differences zero -> degenerate: W NaN, p 1.0 (stated in the row)."""
    idx = sorted(set(a.index) & set(b.index), key=subj_key)
    assert len(idx) == len(a) == len(b), "paired comparison needs the same subjects on both sides"
    x, y = a.loc[idx].values.astype(float), b.loc[idx].values.astype(float)
    d = x - y
    nz = np.abs(d[d != 0])
    n_zero = int(np.count_nonzero(d == 0))
    n_tied = int(len(nz) - len(np.unique(nz)))
    row = {"n_subjects": len(d), "median_diff_f1": float(np.median(d)), "mean_diff_f1": float(np.mean(d)),
           "n_zero_diffs": n_zero, "n_tied_abs_diffs": n_tied}
    if len(nz) == 0:
        return {**row, "W": np.nan, "p_raw": 1.0, "scipy_method": "degenerate (all differences zero)"}
    exact = (len(d) <= 50) and n_zero == 0 and n_tied == 0
    res = wilcoxon(x, y, alternative="two-sided", method="auto")
    return {**row, "W": float(res.statistic), "p_raw": float(res.pvalue),
            "scipy_method": "exact" if exact else "normal approximation"}


def holm(p) -> np.ndarray:
    """Holm step-down adjusted p-values (identical algorithm to wesad_baseline.wilcoxon_tests)."""
    p = np.asarray(p, float)
    order = np.argsort(p)
    m, running, out = len(p), 0.0, np.empty(len(p))
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p[i]))
        out[i] = running
    return out


def latex_pm(mean: float, sd: float) -> str:
    if pd.isna(mean):
        return ""
    if pd.isna(sd):
        return f"${mean:.3f}$"
    return f"${mean:.3f} \\pm {sd:.3f}$"
