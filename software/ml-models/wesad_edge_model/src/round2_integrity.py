"""
Round 2 protected-file integrity (NOTES.md, "Reviewer runs round 2 — pre-registration").

Run from software/ml-models/wesad_edge_model:
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_integrity --snapshot   # once, before any Round 2 code ran
    ..\\..\\..\\.venv\\Scripts\\python -m src.round2_integrity --compare    # at the end (exit 1 on any change)

SHA-256 of every protected file (baseline code + outputs, edge-model code/tests/models/results incl. Round 1, firmware,
hardware, docs, the Round 2 backup). Excluded: __pycache__, the Round 2 output folder, the new Round 2 source/test
files and NOTES.md (the only edited file; its hash is recorded separately). The WESAD dataset is NOT hashed (large raw
data; never written): its junction target and the S*/ listing (names + sizes) are recorded instead. The separate
publication worktree is checked read-only via `git -C <path> rev-parse HEAD` / `status --porcelain`.

Machine-specific folders come from the environment: AURALIS_ROUND2_BACKUP and AURALIS_PUBLICATION_WORKTREE
(both required), WESAD_ROOT (default C:/datasets/WESAD).
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

EDGE = Path(__file__).resolve().parents[1]
REPO = EDGE.parents[2]
R2 = EDGE / "results" / "reviewer_runs" / "round2"
SNAP = R2 / "_partial" / "integrity_snapshot.json"
BACKUP = Path(os.environ.get("AURALIS_ROUND2_BACKUP", "AURALIS_ROUND2_BACKUP-not-set"))
PUB_WORKTREE = Path(os.environ.get("AURALIS_PUBLICATION_WORKTREE", "AURALIS_PUBLICATION_WORKTREE-not-set"))
DATASET = Path(os.environ.get("WESAD_ROOT", "C:/datasets/WESAD"))
ROOTS = {"baseline": EDGE.parent / "wesad_baseline", "edge": EDGE, "firmware": REPO / "firmware",
         "hardware": REPO / "hardware", "docs": REPO / "docs", "backup": BACKUP}
NEW_FILES = {"src/round2_integrity.py", "src/round2_variants.py", "src/round2_report.py",
             "tests/test_round2.py", "NOTES.md"}


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _walk(root: Path, key: str) -> dict:
    out = {}
    for dp, dns, fns in os.walk(root, followlinks=False):
        dns[:] = [d for d in dns if d != "__pycache__" and not os.path.islink(os.path.join(dp, d))]
        for fn in fns:
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            if key == "edge" and (rel.startswith("results/reviewer_runs/round2/") or rel in NEW_FILES):
                continue
            out[rel] = _sha(p)
    return out


def snapshot() -> dict:
    snap = {k: _walk(r, k) for k, r in ROOTS.items()}
    snap["_notes_md_sha"] = _sha(EDGE / "NOTES.md")
    snap["_dataset"] = {"junction_target": os.path.realpath(REPO / "data" / "raw" / "WESAD"),
                        "listing": {p.name: sorted((c.name, c.stat().st_size) for c in p.iterdir())
                                    for p in sorted(DATASET.glob("S*"))}}
    git = lambda *a: subprocess.run(["git", "-C", str(PUB_WORKTREE), *a], capture_output=True, text=True).stdout
    snap["_pub_worktree"] = {"head": git("rev-parse", "HEAD").strip(), "porcelain": git("status", "--porcelain")}
    return snap


REBUILT_BY_TESTS = ("build/",)   # git-ignored compiler outputs that the EXISTING test_stream_esp32 rebuilds each run


def compare(a: dict, b: dict) -> dict:
    b = json.loads(json.dumps(b))                     # same JSON normalisation as the stored snapshot (tuples -> lists)
    res = {}
    for k in list(ROOTS) + ["_dataset", "_pub_worktree"]:
        if k.startswith("_"):
            res[k] = "unchanged" if a[k] == b[k] else "CHANGED"
            continue
        added = sorted(set(b[k]) - set(a[k]))
        removed = sorted(set(a[k]) - set(b[k]))
        changed = sorted(f for f in set(a[k]) & set(b[k]) if a[k][f] != b[k][f])
        res[k] = {"n_files": len(a[k]), "added": added, "removed": removed, "changed": changed}
    # reported, never hidden: changes limited to git-ignored test build outputs are listed separately
    res["edge"]["changed_build_outputs_rebuilt_by_existing_tests"] = [
        f for f in res["edge"]["changed"] if f.startswith(REBUILT_BY_TESTS)]
    res["edge"]["changed"] = [f for f in res["edge"]["changed"] if not f.startswith(REBUILT_BY_TESTS)]
    res["notes_md_changed"] = a["_notes_md_sha"] != b["_notes_md_sha"]
    res["all_protected_unchanged"] = all(
        (v == "unchanged") if isinstance(v, str) else not (v["added"] or v["removed"] or v["changed"])
        for k, v in res.items() if k in ROOTS or k in ("_dataset", "_pub_worktree"))
    return res


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--snapshot", action="store_true")
    g.add_argument("--compare", action="store_true")
    args = ap.parse_args()
    for var, path in (("AURALIS_ROUND2_BACKUP", BACKUP), ("AURALIS_PUBLICATION_WORKTREE", PUB_WORKTREE)):
        if var not in os.environ or not path.is_dir():       # never snapshot or compare against nothing
            sys.exit(f"set {var} to an existing folder")
    if args.snapshot:
        assert not SNAP.exists(), f"{SNAP} exists; the initial snapshot is never overwritten"
        SNAP.parent.mkdir(parents=True, exist_ok=True)
        s = snapshot()
        tmp = SNAP.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1))
        os.replace(tmp, SNAP)
        # backup vs originals (same relative paths) must be identical at snapshot time
        bk = {"baseline": {f[len("wesad_baseline/"):]: h for f, h in s["backup"].items()
                           if f.startswith("wesad_baseline/")},
              "edge": {f[len("wesad_edge_model/"):]: h for f, h in s["backup"].items()
                       if f.startswith("wesad_edge_model/")}}
        diff = {k: sorted(f for f in set(bk[k]) | set(s[k]) if bk[k].get(f) != s[k].get(f)) for k in bk}
        print(json.dumps({k: len(v) for k, v in s.items() if not k.startswith("_")}),
              "| backup-vs-original differing files:", {k: v[:10] for k, v in diff.items()},
              "| pub HEAD", s["_pub_worktree"]["head"][:7], "| dataset junction", s["_dataset"]["junction_target"])
    else:
        r = compare(json.loads(SNAP.read_text()), snapshot())
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["all_protected_unchanged"] else 1)


if __name__ == "__main__":
    main()
