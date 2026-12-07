"""
Deterministic SYNTHETIC device-status fixture (contract auralis.device_status v1).

Run from software/ml-models/wesad_edge_model:
    python -m src.device_status_fixtures --write     regenerate the fixture
    python -m src.device_status_fixtures --check     regenerate in memory and compare with the committed file

The fixture is produced by the production reliability, alert-management and record-emission code
(firmware/esp32/auralis_model_d/{reliability_manager,alert_manager,progress_watchdog,device_verification}.h)
compiled for the host with the integrated session simulator of test/reliability_tests.c ("fixture" group):
boot, EDA zero step, a rejected and a retried calibration, monitoring, a stress alert interrupted by signal loss,
recovery, cooldown, a user dismissal, a PPG sensor fault with recovery, and prolonged EDA loss that invalidates
the calibration. One record is written per change of state, alert state, faults, calibration outcome or
invalidation (and at the first energised step of each alert episode), as the firmware does.

Synthetic signals only: no WESAD data, participant-derived value or restricted prediction. Software behaviour
only; never evidence about sensors, skin or physiology.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FIXTURE = REPO / "documentation" / "system-architecture" / "telemetry" / "fixtures" / "device_status" / "reliability_session.jsonl"
TOOLS = REPO / "firmware" / "esp32" / "tools"


def _load_tool(name: str):
    import importlib.util
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def build_host() -> Path:
    from tests import embedded_build as EB
    return EB.compile_c(EB.FIRMWARE / "test" / "reliability_tests.c", "reliability_tests")


def host_records(exe: Path, group: str) -> list:
    """AUR1 device_status records of one host run, parsed and CRC-checked by the evidence parser."""
    import subprocess
    r = subprocess.run([str(exe), group], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"host run '{group}' exit {r.returncode}: {r.stderr[-2000:]}")
    P = _load_tool("device_evidence")
    recs, stats = P.parse_lines(r.stdout.splitlines())
    if stats["malformed"] or stats["crc_errors"]:
        raise RuntimeError(f"host output malformed: {stats}")
    return recs, r.stdout.splitlines()


def render(exe: Path) -> str:
    recs, _ = host_records(exe, "fixture")
    lines = [json.dumps(r["ds"], separators=(",", ":")) for r in recs if r["type"] == "device_status"]
    return "\n".join(lines) + "\n"


def generate(write: bool) -> dict:
    exe = build_host()
    body = render(exe)
    T = _load_tool("telemetry_contract")
    res = T.validate_status_lines(body.splitlines(), T.load_status_schema(), "synthetic")
    problems = [f"fixture fails the contract: {e}" for e in res["errors"]]
    if write and not problems:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(body, encoding="utf-8", newline="\n")
    elif not write and (not FIXTURE.exists() or FIXTURE.read_text(encoding="utf-8") != body):
        problems.append(f"{FIXTURE.name} is not up to date")
    return {"problems": problems, "records": res["records"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    r = generate(write=a.write)
    for p in r["problems"]:
        print("PROBLEM:", p)
    print(f"records: {r['records']}")
    print("RESULT:", "PASS" if not r["problems"] else "FAIL")
    return 0 if not r["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
