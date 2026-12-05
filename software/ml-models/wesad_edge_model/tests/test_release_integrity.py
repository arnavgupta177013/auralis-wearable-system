"""
SELF-CONTAINED integrity checks on tracked files: frozen model artefacts, the published results-only tables and the
repository's exclusion rules. The published tables are summaries derived from WESAD; these tests check that they are
complete and internally consistent. They do not re-run any experiment and are not a validation of the results.

    python -m unittest tests.test_release_integrity -v
"""

import hashlib
import json
import re
import subprocess
import unittest

import numpy as np
import pandas as pd

from src import reviewer_common as rc
from src.predict import MODELS
from tests.prerequisites import REPO, ROOT

OUT = rc.BASELINE_OUT


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO), "-c", "core.excludesFile=", *args], capture_output=True, text=True)


class FrozenArtefacts(unittest.TestCase):
    def test_model_files_match_recorded_hashes(self):
        meta = json.loads((MODELS / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(len(meta["model_files"]), 3)
        for entry in meta["model_files"]:
            self.assertEqual(_sha(MODELS / entry["file"]), entry["sha256"], entry["file"])
        self.assertEqual(_sha(ROOT / "feature_spec.json"), _sha(MODELS / "feature_spec.json"))

    def test_headers_come_from_the_recorded_model(self):
        header = (MODELS / "stress_lr_D_w30.h").read_text(encoding="utf-8")
        recorded = re.search(r"Source JSON sha256: ([0-9a-f]{64})", header).group(1)
        self.assertEqual(recorded, _sha(MODELS / "stress_lr_D_w30.json"))
        copy = REPO / "firmware" / "esp32" / "auralis_model_d" / "stress_lr_D_w30.h"
        self.assertEqual(copy.read_text(encoding="utf-8"), header)

    def test_round2_engine_fingerprint_matches_notes(self):
        self.assertEqual(_sha(ROOT / "src" / "round2_variants.py")[:16], "40de10ebe92288c5")
        self.assertIn("fingerprint 40de10ebe92288c5", (ROOT / "NOTES.md").read_text(encoding="utf-8"))


class PublishedResults(unittest.TestCase):
    def read(self, name):
        return pd.read_csv(OUT / name)

    def test_record_counts(self):
        counts = {"harness15_per_subject_binary.csv": 180, "harness15_summary_binary.csv": 12,
                  "harness15_wilcoxon_binary.csv": 6, "seeds_per_seed_binary.csv": 100,
                  "seeds_per_subject_binary.csv": 1500, "seeds_summary_binary.csv": 16,
                  "seeds_reference_per_subject_binary.csv": 90, "round2_per_subject_binary.csv": 6900,
                  "round2_per_seed_binary.csv": 460, "round2_summary_binary.csv": 100,
                  "round2_wilcoxon_binary.csv": 87, "round2_variant_diagnostics_aggregate.csv": 11}
        for name, n in counts.items():
            self.assertEqual(len(self.read(name)), n, name)

    def _check_means(self, detail, summary, keys, pairs):
        g = detail.groupby(keys, dropna=False)
        merged = summary.set_index(keys)
        self.assertEqual(len(g), len(merged))
        for column, mean_name, sd_name in pairs:
            mean, sd = g[column].mean(), g[column].std()
            np.testing.assert_allclose(merged.loc[mean.index, mean_name], mean, rtol=0, atol=1e-12)
            np.testing.assert_allclose(merged.loc[sd.index, sd_name], sd, rtol=0, atol=1e-12)

    def test_summaries_recompute_from_per_subject_rows(self):
        self._check_means(self.read("harness15_per_subject_binary.csv"), self.read("harness15_summary_binary.csv"),
                          ["method", "decision_rule"], [("f1", "f1_mean", "f1_sd"),
                                                        ("accuracy", "accuracy_mean", "accuracy_sd")])
        self._check_means(self.read("seeds_per_subject_binary.csv"), self.read("seeds_per_seed_binary.csv"),
                          ["group", "method", "seed"], [("f1", "f1_mean", "f1_subject_sd"),
                                                        ("accuracy", "accuracy_mean", "accuracy_subject_sd")])
        detail, per_seed = (self.read(f"round2_{n}_binary.csv").fillna({"seed": -1})   # deterministic rules: no seed
                            for n in ("per_subject", "per_seed"))
        self._check_means(detail, per_seed,
                          ["variant", "detector", "run_type", "seed"],
                          [("f1", "f1_mean", "f1_within_seed_subject_sd"),
                           ("accuracy", "accuracy_mean", "accuracy_within_seed_subject_sd")])

    def test_holm_adjustment_recomputes(self):
        for name, family in (("harness15_wilcoxon_binary.csv", "holm_family"),
                             ("seeds_wilcoxon_binary.csv", "family"), ("round2_wilcoxon_binary.csv", "family")):
            table = self.read(name)
            for key, g in table.groupby(family):
                np.testing.assert_allclose(g.p_holm, rc.holm(g.p_raw), rtol=0, atol=1e-12, err_msg=f"{name} {key}")

    def test_release_carries_no_window_level_columns(self):
        restricted = {"t_start_s", "t_end_s", "window_hash", "compute_key"}
        tables = sorted(OUT.glob("*.csv"))
        tracked = set(_git("ls-files", "software/ml-models/wesad_baseline/out").stdout.split())
        checked = [p for p in tables if p.relative_to(REPO).as_posix() in tracked]
        self.assertGreater(len(checked), 25)
        for p in checked:
            self.assertFalse(restricted & set(pd.read_csv(p, nrows=0).columns), p.name)


class RepositoryExclusions(unittest.TestCase):
    EDGE = "software/ml-models/wesad_edge_model"
    MUST_IGNORE = [
        "data/raw/WESAD", "data/raw/WESAD/S2/S2.pkl", "somewhere/S5.pkl", "docs/draft.pdf", "secrets/key.txt",
        ".env", ".env.local", "device.pem", "software/ml-models/wesad_baseline/out/features.csv",
        EDGE + "/models/roundtrip_windows.csv", EDGE + "/results/metrics/features_w30.csv",
        EDGE + "/results/metrics/stream_parity_run.log", EDGE + "/results/reviewer_runs/round2/_partial/pieces/a.json",
        EDGE + "/results/reviewer_runs/_partial/seed42_check.json", EDGE + "/build/esp32_export/h.obj",
        EDGE + "/harness", EDGE + "/bvp.txt"]
    MUST_KEEP = [
        "documentation/system-architecture/new-page.md", EDGE + "/results/metrics/new_summary.json",
        EDGE + "/results/metrics/new_write_up.md", "software/ml-models/wesad_baseline/out/new_summary.csv",
        EDGE + "/src/new_module.py", "firmware/esp32/auralis_model_d/new.h", "hardware/bom/BOM.csv"]

    def test_sensitive_paths_are_ignored_by_repository_rules(self):
        for path in self.MUST_IGNORE:
            r = _git("check-ignore", "--no-index", "-v", path)
            self.assertEqual(r.returncode, 0, f"NOT ignored: {path}")
            self.assertTrue(r.stdout.startswith(".gitignore:"), r.stdout)

    def test_public_material_is_not_ignored(self):
        for path in self.MUST_KEEP:
            self.assertEqual(_git("check-ignore", "--no-index", "-q", path).returncode, 1, f"ignored: {path}")

    def test_nothing_restricted_is_tracked(self):
        tracked = _git("ls-files").stdout.splitlines()
        self.assertGreater(len(tracked), 100)
        bad = [p for p in tracked if p.endswith(".pkl") or p.startswith(("data/", "docs/")) or "/_partial/" in p
               or p.endswith(("/roundtrip_windows.csv", "/out/features.csv"))
               or re.search(r"/results/metrics/[^/]+\.(csv|log)$", p)]
        self.assertEqual(bad, [])
        self.assertEqual(_git("ls-files", "-ci", "--exclude-standard").stdout, "", "tracked files match ignore rules")


if __name__ == "__main__":
    unittest.main()
