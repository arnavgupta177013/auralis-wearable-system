"""
What a test needs beyond a clean checkout.

A test with no marker is SELF-CONTAINED: tracked files plus synthetic signals only. A marked test needs something
the repository does not distribute. It is skipped with the reason when that thing is absent, never altered, and
`python -m tests.run_tests full` treats every such skip as a failure.

    @dataset                    the WESAD dataset (folder from WESAD_ROOT)
    @local_artifacts(paths...)  WESAD-derived files produced locally by the pipeline (paths relative to this module)
    @host_compiler              gcc, clang or MSVC on this machine
"""

import os
import unittest
from pathlib import Path

from src import export_esp32

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
WESAD = Path(os.environ.get("WESAD_ROOT", r"C:\datasets\WESAD"))
HAVE_WESAD = (WESAD / "S5" / "S5.pkl").exists()
HOST_COMPILER = export_esp32.find_host_compiler()
ATTRIBUTE = "auralis_prerequisites"


def _marker(kind: str, available: bool, reason: str):
    def apply(obj):
        setattr(obj, ATTRIBUTE, frozenset(getattr(obj, ATTRIBUTE, ())) | {kind})
        return unittest.skipUnless(available, reason)(obj)
    return apply


def local_artifacts(*paths: str):
    missing = [p for p in paths if not (ROOT / p).exists()]
    return _marker("local-artifacts", not missing,
                   "needs local WESAD-derived file(s), not distributed with the repository: " + ", ".join(missing))


dataset = _marker("dataset", HAVE_WESAD, "needs the WESAD dataset (set WESAD_ROOT)")
host_compiler = _marker("host-compiler", HOST_COMPILER is not None,
                        "no host C compiler: the C code is NOT compiled or run")
