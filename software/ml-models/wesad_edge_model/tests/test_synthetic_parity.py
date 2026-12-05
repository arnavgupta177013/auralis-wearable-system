"""
SELF-CONTAINED numerical parity on SYNTHETIC inputs. This is implementation agreement on a PC: it is not evidence
about real data, about accuracy, or about anything running on an ESP32.

  scorer      sklearn pipeline == folded-weight JSON scorer == independently written standardised form
  C header    models/stress_lr_D_w30.h compiled for the host (float, double) against the same vectors
  firmware    firmware/esp32/auralis_model_d/auralis_features.h (unchanged) against src.stream_ref on synthetic signals

    python -m unittest tests.test_synthetic_parity -v
"""

import io
import subprocess
import unittest

import numpy as np
import pandas as pd

from src import export_esp32 as X
from src import stream_ref as S
from src.predict import load, proba_joblib, proba_json
from src.runner import smooth
from tests import synthetic_signals as syn
from tests import synthetic_tables as tables
from tests.prerequisites import HOST_COMPILER, REPO, host_compiler

FIRMWARE_HARNESS = REPO / "firmware" / "esp32" / "auralis_model_d" / "test" / "harness.c"


class ScorerParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle, cls.coef, _ = load()
        cls.X = tables.feature_vectors(cls.coef)
        cls.p = tables.oracle_score(cls.coef, cls.X)

    def test_vectors_cover_missing_values_and_both_decisions(self):
        self.assertEqual(len({tuple(r) for r in self.X.isna().to_numpy()}), 8)      # every NaN pattern and none
        alert = self.p >= self.coef["threshold_op1"]
        self.assertTrue(alert.any() and (~alert).any())
        self.assertEqual(alert[-18:].tolist(), [False, True] * 9)                  # rows astride the boundary

    def test_three_implementations_agree(self):
        thr = self.coef["threshold_op1"]
        for name, got in (("joblib", proba_joblib(self.bundle, self.X)), ("json", proba_json(self.coef, self.X))):
            np.testing.assert_allclose(got, self.p, rtol=0, atol=1e-12, err_msg=name)
            np.testing.assert_array_equal(got >= thr, self.p >= thr, err_msg=name)

    def test_wrong_input_rejected(self):
        o = self.coef["feature_order"]
        for bad in (self.X[o[::-1]], self.X[[o[1], o[0], o[2]]], self.X.to_numpy(), self.X[o[:2]]):
            with self.assertRaises(ValueError):
                proba_joblib(self.bundle, bad)
            with self.assertRaises(ValueError):
                proba_json(self.coef, bad)


@host_compiler
class CHeaderParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.coef, _ = load()
        cls.X = tables.feature_vectors(cls.coef)
        cls.p = tables.oracle_score(cls.coef, cls.X)
        table = cls.X.copy()
        table.insert(0, "t_start_s", np.arange(len(table)) * 5)
        table.insert(0, "subject", "SYN")
        table["synthetic_nan"] = cls.X.isna().any(axis=1).astype(int)
        X.BUILD.mkdir(parents=True, exist_ok=True)
        cls.input = X.BUILD / "in_synthetic_vectors.csv"
        table.to_csv(cls.input, index=False, float_format="%.17g")

    def test_header_matches_python_float_and_double(self):
        thr = self.coef["threshold_op1"]
        logit = np.log(self.p / (1 - self.p))
        self.assertGreater(np.min(np.abs(logit - self.coef["logit_threshold_op1"])), 1e-5)   # no coin-flip rows
        for real, tol in (("float", 1e-6), ("double", 1e-12)):
            out = X.BUILD / f"out_synthetic_{real}.csv"
            r = subprocess.run([str(X.build_harness(real)), "score", str(self.input), str(out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            c = pd.read_csv(out)
            self.assertEqual(len(c), len(self.X))
            self.assertLessEqual(np.max(np.abs(c.p.values - self.p)), tol, real)
            np.testing.assert_array_equal(c.alert_logit.values, (self.p >= thr).astype(int), err_msg=real)

    def test_header_smoother_matches_python(self):
        seq = np.random.default_rng(0).integers(0, 2, 700)
        src, out = X.BUILD / "smooth_in_synthetic.txt", X.BUILD / "smooth_out_synthetic.txt"
        src.write_text("\n".join(map(str, seq)) + "\n")
        r = subprocess.run([str(X.build_harness("float")), "smooth", str(src), str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        m, n = self.coef["smoothing"]["m"], self.coef["smoothing"]["n"]
        ref = smooth(seq, np.zeros(len(seq)), np.arange(len(seq)) * 5.0, m, n)
        np.testing.assert_array_equal(np.loadtxt(out, dtype=int), ref)


def _build_firmware_harness():
    """Compile the committed firmware host harness, unchanged, into the git-ignored build folder."""
    folder = X.BUILD / "firmware_parity"
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "firmware_harness.exe"
    kind, path = HOST_COMPILER
    if kind == "msvc":
        bat = folder / "build.bat"
        pre = f'call "{path}" >nul\r\n' if path else ""
        cmd = f'cl /nologo /O2 /fp:precise "{FIRMWARE_HARNESS}" /Fe:"{exe}" /Fo:"{folder / "harness.obj"}"'
        bat.write_text("@echo off\r\n" + pre + cmd + "\r\n", encoding="mbcs")
        r = subprocess.run(["cmd", "/c", str(bat)], capture_output=True, text=True)
    else:
        r = subprocess.run([path, "-O2", "-std=c99", str(FIRMWARE_HARNESS), "-o", str(exe), "-lm"],
                           capture_output=True, text=True)
    if r.returncode != 0 or not exe.exists():
        raise RuntimeError(f"firmware harness compile failed ({kind}):\n{r.stdout}\n{r.stderr}")
    return exe


@host_compiler
class FirmwareFrontEndParity(unittest.TestCase):
    """Same synthetic recording as firmware/.../test/gen_and_compare.py: warm-up and rest calibration, rest, a
    stress-like segment, rest. The tolerances allow for compiler differences in float32."""

    @classmethod
    def setUpClass(cls):
        segments = [(360, 64, 0), (300, 66, 40), (300, 98, 8), (200, 70, 40)]       # seconds, bpm, SCR spacing
        cls.bvp = np.concatenate([syn.bvp(d, h, 64, seed=i) for i, (d, h, _) in enumerate(segments)])
        parts, level = [], 2.0
        for i, (d, _, every) in enumerate(segments):
            x = syn.eda(d, level=level, scr_every_s=every, scr_amp=0.05 if every != 8 else 0.12, fs=4, seed=20 + i)
            if every == 8:
                x = x + np.linspace(0, 0.4, len(x))
            parts.append(x)
            level = x[-1]
        cls.eda = np.concatenate(parts)
        cls.cal = (240, 240 + 1200)
        exe = _build_firmware_harness()
        folder = exe.parent
        np.savetxt(folder / "bvp.txt", cls.bvp, fmt="%.9g")
        np.savetxt(folder / "eda.txt", cls.eda, fmt="%.9g")
        r = subprocess.run([str(exe), str(folder / "bvp.txt"), str(folder / "eda.txt"), *map(str, cls.cal)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        cls.c = pd.read_csv(io.StringIO(r.stdout))

    def test_matches_streaming_reference(self):
        model = load()[1]
        for name, real in (("float64", float), ("float32", np.float32)):
            ref, _, _ = S.run_stream(self.bvp, self.eda, *self.cal, S.design_constants(), model, T=real)
            self.assertEqual(len(ref), len(self.c), name)
            self.assertGreater(len(ref), 200)
            for column, tol in (("hr_mean", 1e-3), ("eda_slope_rel", 1e-4), ("scr_count_rel", 0.0), ("z", 1e-4)):
                a, b = ref[column].to_numpy(float), self.c[column].to_numpy(float)
                np.testing.assert_array_equal(np.isnan(a), np.isnan(b), err_msg=f"{name} {column} NaN pattern")
                self.assertLessEqual(np.nanmax(np.abs(a - b)), tol, f"{name} {column}")
            np.testing.assert_array_equal(self.c.alert.to_numpy(int), ref.alert_z.to_numpy(int), err_msg=name)
            np.testing.assert_array_equal(self.c.alert_smoothed.to_numpy(int),
                                          ref.alert_smoothed_device.to_numpy(int), err_msg=name)
        self.assertTrue(self.c.alert.any() and (self.c.alert == 0).any(), "the recording must exercise both decisions")


if __name__ == "__main__":
    unittest.main()
