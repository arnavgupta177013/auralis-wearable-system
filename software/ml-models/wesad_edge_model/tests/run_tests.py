"""
Tiered test runner (run from software/ml-models/wesad_edge_model).

    python -m tests.run_tests selfcontained   clean checkout: tracked files and synthetic signals only
    python -m tests.run_tests full            every test; needs WESAD, the local derived files and a C compiler
    python -m tests.run_tests list            show which tests need what

In both run tiers ANY skipped test is a failure. selfcontained does not run tests that need the dataset or local
derived files; it prints how many it left out. --allow-no-compiler (selfcontained only) accepts skips of the C host
tests on a machine without a compiler and says so in the summary.
"""

import argparse
import os
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOT_IN_CHECKOUT = {"dataset", "local-artifacts"}


def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        else:
            yield item


def _needs(test, attribute: str) -> set:
    method = getattr(test, getattr(test, "_testMethodName", ""), None)
    return set(getattr(type(test), attribute, ())) | set(getattr(method, attribute, ()))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tier", choices=("selfcontained", "full", "list"))
    ap.add_argument("--allow-no-compiler", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    if args.tier == "selfcontained":                    # prove independence from any dataset on this machine
        os.environ["WESAD_ROOT"] = str(ROOT / "no-dataset-in-selfcontained-tier")
    sys.path.insert(0, str(ROOT))
    from tests.prerequisites import ATTRIBUTE

    found = list(_flatten(unittest.TestLoader().discover(str(ROOT / "tests"), top_level_dir=str(ROOT))))
    if args.tier == "list":
        for t in found:
            print(f"{','.join(sorted(_needs(t, ATTRIBUTE))) or 'self-contained':32s} {t.id()}")
        return 0

    left_out = [t for t in found if args.tier == "selfcontained" and _needs(t, ATTRIBUTE) & NOT_IN_CHECKOUT]
    ids = {id(t) for t in left_out}
    selected = [t for t in found if id(t) not in ids]
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(unittest.TestSuite(selected))

    allowed = [(t, why) for t, why in result.skipped
               if args.tier == "selfcontained" and args.allow_no_compiler and why.startswith("no host C compiler")]
    bad = [(t, why) for t, why in result.skipped if (t, why) not in allowed]
    print(f"\ntier {args.tier}: discovered {len(found)}, selected {len(selected)}, ran {result.testsRun}")
    print(f"  failures {len(result.failures)}, errors {len(result.errors)}, "
          f"unexpected successes {len(result.unexpectedSuccesses)}, expected failures {len(result.expectedFailures)}")
    if left_out:
        counts = Counter(k for t in left_out for k in _needs(t, ATTRIBUTE) & NOT_IN_CHECKOUT)
        print(f"  NOT RUN in this tier: {len(left_out)} tests that need "
              + ", ".join(f"{k} ({n})" for k, n in sorted(counts.items())))
    if allowed:
        print(f"  NOT RUN: {len(allowed)} C host tests (no compiler, accepted by --allow-no-compiler)")
    for t, why in bad:
        print(f"  UNEXPECTED SKIP (counts as failure): {t.id()}: {why}")
    ok = result.wasSuccessful() and not bad and result.testsRun > 0
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
