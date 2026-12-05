"""
SYNTHETIC tables for self-contained tests. Generated from a fixed seed; NOT derived from WESAD or from any person.
They exercise code behaviour (leakage guards, fold logic, numerical parity between implementations). Nothing computed
from them is a performance result or evidence about physiology.
"""

import numpy as np
import pandas as pd

from src.baselines import TIME_COL
from src.features import FEATURES

N_SUBJECTS = 9          # the inner GroupKFold(7) needs at least 7 training subjects
WINDOW_S, STEP_S = 20, 5
CAL_S = 300.0


def window_table(seed: int = 20261205) -> pd.DataFrame:
    """Same columns the harness gets from train.load_windows. Per subject: calibration windows, then windows that
    overlap the calibration period (never scored), then scored baseline, stress and amusement windows. Subject spread
    grows with the subject index, so the first held-out subject has the smallest calibration SD."""
    rng = np.random.default_rng(seed)
    rows = []
    blocks = [(1, 30), (2, 40), (3, 20)]                    # scored (label, n windows)
    for i in range(N_SUBJECTS):
        subject, scale, offset = f"S{i + 2}", 0.5 + 0.4 * i, rng.normal(0, 0.5)
        n_cal = int((CAL_S - WINDOW_S) // STEP_S) + 1       # windows fully inside the calibration period
        n_overlap = WINDOW_S // STEP_S - 1                  # windows straddling its end
        plan = [(1, "calib")] * n_cal + [(1, "overlap")] * n_overlap + \
               [(lab, "scored") for lab, n in blocks for _ in range(n)]
        for k, (label, role) in enumerate(plan):
            row = {"subject": subject, "t_start_s": float(STEP_S * k), "t_end_s": float(STEP_S * k + WINDOW_S),
                   "label": label, "calib_start_s": 0.0, "calib_end_s": CAL_S, "calib": role == "calib",
                   "in_calib_period": role != "scored", "scored": role == "scored",
                   "flag_ppg": False, "flag_motion": False}
            for j, f in enumerate(FEATURES):
                effect = (1.2 if label == 2 else 0.3 if label == 3 else 0.0) * (j % 3 > 0)
                row[f] = offset + effect + scale * rng.normal()
            rows.append(row)
    df = pd.DataFrame(rows)
    df["y"] = (df.label == 2).astype(int)
    df[TIME_COL] = (df.t_start_s - df.calib_start_s) / 60.0
    return df


def feature_vectors(model: dict, n: int = 400, seed: int = 20261205) -> pd.DataFrame:
    """Synthetic model-D inputs: random rows over a wide range, every missing-value pattern, and rows placed just
    above and just below the decision boundary."""
    rng = np.random.default_rng(seed)
    order = model["feature_order"]
    X = np.c_[rng.uniform(45, 160, n), rng.uniform(-0.9, 2.3, n), rng.integers(0, 16, n).astype(float)]
    patterns = [[bool(m >> j & 1) for j in range(3)] for m in range(1, 8)]
    nan_rows = X[: len(patterns) * 4].copy()
    for k, row in enumerate(nan_rows):
        row[patterns[k % len(patterns)]] = np.nan
    w, bias, thr = np.asarray(model["weights_folded"]), model["bias_folded"], model["logit_threshold_op1"]
    edge = []
    for slope in (-0.2, 0.0, 0.4):
        for count in (0.0, 2.0, 5.0):
            for dz in (-1e-3, 1e-3):
                edge.append([(thr + dz - bias - w[1] * slope - w[2] * count) / w[0], slope, count])
    return pd.DataFrame(np.vstack([X, nan_rows, np.asarray(edge)]), columns=order)


def oracle_score(model: dict, X: pd.DataFrame) -> np.ndarray:
    """Score from the STANDARDISED form (imputer, scaler, weights), written out independently of the folded weights
    that the JSON scorer and the C header use."""
    med, mu, sd, w = (np.asarray(model[k], float) for k in
                      ("imputer_medians", "scaler_means", "scaler_sds", "weights_standardised"))
    x = X[model["feature_order"]].to_numpy(float)
    x = np.where(np.isnan(x), med, x)
    z = model["bias_standardised"] + ((x - mu) / sd) @ w
    return 1.0 / (1.0 + np.exp(-z))
