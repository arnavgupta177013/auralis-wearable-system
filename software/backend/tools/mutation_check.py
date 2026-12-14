"""Controlled mutation check of the backend's fail-closed and integrity logic.

Each mutant disables one safety rule (compatibility policy, session gate, domain contract, redaction, network
exposure, ...). For every mutant the tool copies ``src/`` into a temporary directory, applies the single textual
change there, and runs the tests that must catch it with ``PYTHONPATH`` pointing at the copy (verified per run).
A mutant that survives - the tests still pass - is a gap in the tests and fails the check.

The working tree is never edited: the SHA-256 of every source file is recorded before and compared after.

    .venv\\Scripts\\python.exe tools\\mutation_check.py            # all mutants
    .venv\\Scripts\\python.exe tools\\mutation_check.py --list     # names only
    .venv\\Scripts\\python.exe tools\\mutation_check.py M03 M11    # selected mutants
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
PKG = "auralis_backend"


@dataclass(frozen=True)
class Mutant:
    name: str
    file: str  # relative to src/auralis_backend
    old: str
    new: str
    tests: tuple[str, ...]
    what: str


C, G, T, D = "ble/compatibility.py", "ble/gate.py", "tests/test_ble_compatibility.py", "tests/test_ble_gate.py"
MUTANTS: tuple[Mutant, ...] = (
    Mutant("M01", C, "    if missing:\n", "    if False:\n", (T,), "missing mandatory capability accepted"),
    Mutant("M02", C, 'if policy.minor_version_policy == "known_only":', "if False:", (T,), "newer minor accepted"),
    Mutant("M03", C, "    if retired is not None:\n", "    if False:\n", (T,), "retired Rev C / P1 identity accepted"),
    Mutant("M04", C, "    elif line is None:\n", "    elif False:\n", (T,), "invalid board/revision accepted"),
    Mutant(
        "M05",
        C,
        "            reject(Finding.UNDEFINED_CAPABILITY_BITS",
        "            warn(Finding.UNDEFINED_CAPABILITY_BITS",
        (T,),
        "undefined capability bits of a known minor accepted",
    ),
    Mutant(
        "M06",
        C,
        'elif ident.security_level == "lesc_just_works_bonded" and state_cmds:',
        "elif False:",
        (T,),
        "state commands on Just Works accepted",
    ),
    Mutant(
        "M07",
        C,
        "    if model != (model_d.MODEL_CONFIG",
        "    if False and model != (model_d.MODEL_CONFIG",
        (T,),
        "model identity not checked",
    ),
    Mutant(
        "M08",
        C,
        "        if policy.allow_synthetic_device_data:\n",
        "        if True:\n",
        (T, D),
        "synthetic data on a physical transport accepted",
    ),
    Mutant(
        "M09",
        C,
        "        if len(msg.body) != expected:\n",
        "        if False:\n",
        (T,),
        "DEVICE_INFO length not checked",
    ),
    Mutant(
        "M10",
        C,
        "    if ident.security_level not in P.SECURITY_NAMES.values():\n",
        "    if False:\n",
        (T,),
        "unknown security level accepted",
    ),
    Mutant(
        "M11",
        C,
        "        if not ident.synthetic_flag:\n            reject(Finding.SIMULATOR_RECORD_NOT_SYNTHETIC",
        "        if False:\n            reject(Finding.SIMULATOR_RECORD_NOT_SYNTHETIC",
        (T,),
        "unflagged simulator records accepted",
    ),
    Mutant("M12", G, "        if not a.compatible:\n", "        if False:\n", (D,), "incompatible device admitted"),
    Mutant(
        "M13",
        G,
        "            if conflict is not None:\n",
        "            if False:\n",
        (D,),
        "same-boot identity conflict ignored on reconnect",
    ),
    Mutant(
        "M14",
        G,
        "        if msg.minor != ident.protocol_minor:\n",
        "        if False:\n",
        (D,),
        "protocol minor change mid-connection ignored",
    ),
    Mutant(
        "M15",
        G,
        "        if msg.synthetic != ident.synthetic_flag:\n",
        "        if False:\n",
        (D,),
        "data origin change mid-connection ignored",
    ),
    Mutant(
        "M16",
        G,
        "        elif self.state is not S.STREAMING:\n",
        "        elif False:\n",
        (D,),
        "records admitted before SESSION_START",
    ),
    Mutant(
        "M17",
        G,
        "        if needed is not None and needed not in ident.capabilities:\n",
        "        if False:\n",
        (D,),
        "undeclared record type admitted",
    ),
    Mutant(
        "M18",
        G,
        "        if rejections:\n            self._reject_connection(rejections, r)\n",
        "        if False:\n            self._reject_connection(rejections, r)\n",
        (D,),
        "missing GATT profile accepted",
    ),
    Mutant(
        "M19",
        G,
        "            if not diag.encrypted:\n",
        "            if False:\n",
        (D,),
        "unencrypted link report ignored",
    ),
    Mutant(
        "M20",
        G,
        '        self._check(S.COMPATIBILITY_CHECKING, "link established")  # before any state is replaced\n',
        "",
        (D,),
        "illegal connected() call replaces the live connection",
    ),
    Mutant(
        "M21",
        G,
        "            if restated is None or restated != ident:\n",
        "            if False:\n",
        (D,),
        "changed in-stream DEVICE_INFO ignored",
    ),
    Mutant(
        "M22",
        G,
        "(st.hardware.board, st.hardware.hw_revision) != (",
        "(st.hardware.board, st.hardware.hw_revision) == (",
        (D,),
        "status naming another board accepted",
    ),
    Mutant(
        "M23",
        G,
        "        if self.state is S.COMPATIBILITY_CHECKING and now_ms >= c.deadline_ms:\n",
        "        if False:\n",
        (D,),
        "DEVICE_INFO deadline not enforced",
    ),
    Mutant(
        "M24",
        "domain/telemetry.py",
        "    if model_d.f32(w.score.threshold) != model_d.LOGIT_THRESHOLD_OP1_F32:\n",
        "    if False:\n",
        ("tests/test_domain_contracts.py", D),
        "non-OP1 threshold accepted",
    ),
    Mutant(
        "M25",
        "domain/telemetry.py",
        "        if w.decision.window_alert is not None or w.decision.smoothed_alert is not None:\n",
        "        if False:\n",
        ("tests/test_domain_contracts.py",),
        "decision on a withheld window accepted",
    ),
    Mutant(
        "M26",
        "ble/stream.py",
        "            gap = (seq - self.last_seq - 1) & 0xFFFF\n",
        "            gap = 0\n",
        ("tests/test_ble_stream.py", D),
        "transport sequence gaps hidden",
    ),
    Mutant(
        "M27",
        "observability.py",
        "    if key in PHYSIOLOGICAL_FIELDS or SECRET_FIELD_PATTERN.search(key):\n",
        "    if SECRET_FIELD_PATTERN.search(key):\n",
        ("tests/test_runtime_support.py",),
        "physiological values logged",
    ),
    Mutant(
        "M28",
        "observability.py",
        '            doc["frames"] = exception_frames(record.exc_info[2])\n',
        '            doc["frames"] = self.formatException(record.exc_info)\n',
        ("tests/test_runtime_support.py",),
        "exception messages logged",
    ),
    Mutant(
        "M29",
        "settings.py",
        "        if not is_loopback_address(self.bind_host):\n",
        "        if False:\n",
        ("tests/test_settings.py",),
        "non-loopback bind address accepted by the configuration",
    ),
    Mutant(
        "M30",
        "api/middleware.py",
        "        return name in self.allowed\n",
        "        return True\n",
        ("tests/test_http_api.py",),
        "untrusted Host accepted (DNS rebinding)",
    ),
    Mutant(
        "M31",
        G,
        "ev.event_device_ms, bounded_delivery=False",
        "ev.event_device_ms, bounded_delivery=True",
        (D,),
        "event time given an invented lower bound",
    ),
    Mutant(
        "M32",
        "model_d.py",
        'MODEL_DIGEST: Final = "f52d357a"',
        'MODEL_DIGEST: Final = "f52d357b"',
        ("tests/test_model_identity.py",),
        "frozen model digest drifted",
    ),
    Mutant(
        "M33",
        "domain/device_status.py",
        '    if eda.excitation in ("wrist", "finger") and not perm.eda_excitation:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "EDA excitation without permission accepted",
    ),
    Mutant(
        "M34",
        "domain/device_status.py",
        '        if eda.excitation not in ("idle", "not_present"):\n',
        "        if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "EDA excited during the power interlock accepted",
    ),
    Mutant(
        "M35",
        "api/middleware.py",
        '            path = getattr(route, "path", None) or UNMATCHED_ROUTE\n',
        '            path = getattr(route, "path", None) or str(scope.get("path", ""))\n',
        ("tests/test_http_api.py",),
        "raw request path logged",
    ),
    Mutant(
        "M36",
        "settings.py",
        '        if unknown:\n            raise ValueError(f"unknown configuration variables: {unknown}")\n',
        '        if False:\n            raise ValueError(f"unknown configuration variables: {unknown}")\n',
        ("tests/test_settings.py",),
        "misspelt configuration variable ignored",
    ),
    Mutant(
        "M37",
        "ble/mapping.py",
        '        payload |= {"raised": d["raised"], "cleared": d["cleared"], "faults": d["faults"]}\n',
        '        payload |= {"raised": d["cleared"], "cleared": d["raised"], "faults": d["faults"]}\n',
        ("tests/test_event_mapping.py",),
        "raised and cleared faults swapped in the event mapping",
    ),
    Mutant(
        "M38",
        "api/middleware.py",
        "        if not host_header:\n            return False\n",
        "        if not host_header:\n            return True\n",
        ("tests/test_boundary_paths.py",),
        "request without a Host header accepted",
    ),
    Mutant(
        "M39",
        "__main__.py",
        "    if not is_loopback_address(settings.bind_host):\n",
        "    if False:\n",
        ("tests/test_serve_process.py",),
        "serve reaches the server for unvalidated non-loopback settings",
    ),
    Mutant(
        "M40",
        "__main__.py",
        "    if not shutdown_completed or unfinished_tasks:\n        return EXIT_SHUTDOWN_INCOMPLETE\n",
        "    if not shutdown_completed or unfinished_tasks:\n        return EXIT_OK\n",
        ("tests/test_serve_process.py",),
        "an incomplete shutdown reported as a clean stop",
    ),
    Mutant(
        "M41",
        G,
        "        if ss.first_session:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "a reused boot_id (first session since boot) not separated",
    ),
    Mutant(
        "M42",
        G,
        "        if ss.next_inference_seq < track.inference_floor:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "a restarted inference sequence under a known boot_id not separated",
    ),
    Mutant(
        "M43",
        G,
        "        if track.max_device_ms is not None and t_ms < track.max_device_ms:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "device time going back under a known boot_id not separated",
    ),
    Mutant(
        "M44",
        G,
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"',
        'f"sts:{boot}:{M.body_digest(msg.body)}"',
        ("tests/test_record_identity.py",),
        "identical status observations at different times merged",
    ),
    Mutant(
        "M45",
        G,
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"',
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(m.raw)}"',
        ("tests/test_record_identity.py",),
        "a re-sent status kept apart from the original (header in the identity)",
    ),
    Mutant(
        "M46",
        G,
        'f"ses:{boot}:{ss.session_id}:{c.connection_id}"',
        'f"ses:{boot}:{ss.session_id}"',
        ("tests/test_record_identity.py",),
        "a repeated session counter merges two SESSION_STARTs",
    ),
    Mutant(
        "M47",
        "ble/mapping.py",
        "    latest = received_at - timedelta(milliseconds=math.floor(age * (1 - CLOCK_RATE_TOLERANCE)))\n",
        "    latest = received_at - timedelta(milliseconds=age)\n",
        ("tests/test_time_bounds.py",),
        "upper time bound not widened for the device clock rate",
    ),
    Mutant(
        "M48",
        "observability.py",
        "    if key in PHYSIOLOGICAL_FIELDS or SECRET_FIELD_PATTERN.search(key):\n",
        "    if key in PHYSIOLOGICAL_FIELDS:\n",
        ("tests/test_runtime_support.py",),
        "credential values logged",
    ),
    Mutant(
        "M49",
        "observability.py",
        "    handler.addFilter(RedactionFilter())\n",
        "",
        ("tests/test_runtime_support.py",),
        "handler logs whatever the caller passes (redaction filter not installed)",
    ),
    Mutant(
        "M50",
        "ble/compatibility.py",
        '    if line in NO_BATTERY_SENSE_LINES and "battery_voltage" in declared:\n',
        "    if False:\n",
        ("tests/test_ble_compatibility.py",),
        "battery_voltage accepted from a board without a battery divider",
    ),
    Mutant(
        "M51",
        "ble/compatibility.py",
        '    ("xiao_esp32c3_p4", "perfboard_p4"): (\n',
        '    ("xiao_esp32c3_p4_unused", "perfboard_p4"): (\n',
        ("tests/test_ble_compatibility.py",),
        "retired as-designed P4 identity admitted",
    ),
    Mutant(
        "M52",
        "domain/device_status.py",
        '    if state == "not_fitted" and not perm.bench_only and not pw.interlock_active:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "interlock released without a battery measurement accepted",
    ),
    Mutant(
        "M53",
        "domain/device_status.py",
        '    if (state == "not_fitted") != (hw.board in BOARDS_WITHOUT_BATTERY_SENSE):\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "not_fitted accepted from a board with a battery divider",
    ),
    Mutant(
        "M54",
        "domain/device_status.py",
        '(state in ("unknown", "not_sensed", "not_fitted"))',
        '(state in ("unknown", "not_sensed"))',
        ("tests/test_status_hardware_rules.py",),
        "absent battery measurement required to carry a voltage",
    ),
    Mutant(
        "M55",
        "domain/device_status.py",
        '    if ("battery_not_fitted" in reasons) != (state == "not_fitted"):\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "battery_not_fitted interlock reason not checked",
    ),
    Mutant(
        "M56",
        "domain/device_status.py",
        '    if state == "not_fitted" and reasons & {"battery_unknown", "battery_low"}:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "battery readings accepted from a board without a divider",
    ),
    Mutant(
        "M57",
        G,
        "        if last is None or seq > last:\n            setattr(c, attr, seq)\n",
        "        setattr(c, attr, seq)\n",
        (D,),
        "a late window rewinds the sequence counter (false gap reported for the next window)",
    ),
    Mutant(
        "M58",
        G,
        "            if not self.admitting:\n",
        "            if False:\n",
        (D,),
        "held records admitted after their release faulted the connection",
    ),
)


def tree_digest() -> dict[str, str]:
    return {
        p.relative_to(BACKEND).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted((BACKEND / "src").rglob("*.py"))
    }


def run_mutant(m: Mutant, workdir: Path) -> tuple[str, float, str]:
    copy = workdir / m.name
    shutil.copytree(SRC, copy / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    target = copy / "src" / PKG / m.file
    text = target.read_text(encoding="utf-8")
    if text.count(m.old) != 1:
        return "anchor_not_found", 0.0, f"expected the anchor once in {m.file}, found {text.count(m.old)}"
    target.write_text(text.replace(m.old, m.new), encoding="utf-8", newline="\n")
    env = {**os.environ, "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    probe = subprocess.run(  # fixed argv, our own interpreter
        [sys.executable, "-c", f"import {PKG}, pathlib; print(pathlib.Path({PKG}.__file__).resolve())"],
        capture_output=True,
        text=True,
        env=env,
        cwd=BACKEND,
        check=False,
    )
    if Path(probe.stdout.strip()).resolve().parents[1] != (copy / "src").resolve():
        return "copy_not_imported", 0.0, probe.stdout.strip() or probe.stderr.strip()
    started = time.monotonic()
    proc = subprocess.run(  # fixed argv, our own interpreter
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *m.tests],
        capture_output=True,
        text=True,
        env=env,
        cwd=BACKEND,
        check=False,
    )
    elapsed = time.monotonic() - started
    last = (proc.stdout.strip().splitlines() or [""])[-1]
    return ("killed" if proc.returncode != 0 else "survived"), elapsed, last


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="mutant names (default: all)")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    selected = [m for m in MUTANTS if not a.names or m.name in a.names]
    if a.list:
        for m in selected:
            print(f"{m.name}  {m.file:<22} {m.what}")
        return 0
    before = tree_digest()
    results = []
    with tempfile.TemporaryDirectory(prefix="auralis-backend-mutants-") as tmp:
        for m in selected:
            outcome, secs, detail = run_mutant(m, Path(tmp))
            results.append((m, outcome))
            print(f"{m.name}  {outcome:<18} {secs:6.1f} s  {m.what}  [{detail}]", flush=True)
    after = tree_digest()
    unchanged = before == after
    killed = sum(o == "killed" for _, o in results)
    print(f"\n{killed}/{len(results)} mutants killed; working tree unchanged: {unchanged} ({len(before)} files hashed)")
    return 0 if unchanged and killed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
