"""The application and the garbage collector of its interpreter (collector.py): an ordinary application leaves it alone;
one with a dedicated process keeps its start-up objects from full collections while it runs, and nobody else's.

Every scenario runs in an interpreter of its own (``_collector_scenarios.py``), as the state is interpreter-wide."""

from __future__ import annotations

import gc
import json
import subprocess
import sys
from pathlib import Path

import pytest

from _collector_scenarios import SCENARIOS

SCRIPT = Path(__file__).with_name("_collector_scenarios.py")


def run(name: str) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, str(SCRIPT), name], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    return done


def events(done: subprocess.CompletedProcess[str], prefix: str) -> list[tuple[str, dict[str, object]]]:
    lines = [json.loads(line) for line in done.stderr.splitlines() if line.startswith("{")]
    return [(e["event"], e["fields"]) for e in lines if e["event"].startswith(prefix)]


@pytest.mark.parametrize("name", [n for n in SCENARIOS if n != "serve_uses_a_dedicated_process"])
def test_in_an_interpreter_of_its_own(name):
    before = (gc.isenabled(), gc.get_threshold(), gc.get_freeze_count())
    logged = events(run(name), "collector.")
    withheld = [("collector.release_withheld", {"reason": "frozen_by_another_caller"})]
    assert logged == (withheld if name == "what_another_caller_froze_meanwhile_is_not_released" else [])
    assert (gc.isenabled(), gc.get_threshold(), gc.get_freeze_count()) == before


def test_serve_keeps_its_startup_objects_permanent_and_says_so():
    done = run("serve_uses_a_dedicated_process")
    assert events(done, "collector.") == [("collector.startup_objects", {"outcome": "permanent"})]
