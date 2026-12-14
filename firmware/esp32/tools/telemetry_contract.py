"""Validator for AURALIS window telemetry v1 and device status v1 (documentation/system-architecture/telemetry/).

    python firmware/esp32/tools/telemetry_contract.py <file.jsonl> [...] [--expect-provenance synthetic]

Input: JSON Lines, one telemetry object per line (the "tm" object of the firmware's telemetry evidence records, or
the synthetic fixtures). Checks, without third-party packages:
  * the JSON Schema telemetry-v1.schema.json (the subset of keywords it uses: type, const, enum, required,
    additionalProperties, properties, items, uniqueItems, minimum, $ref);
  * contract rules the schema cannot express: no score, decision or actuator request unless the window is valid
    (an invalid score is null, never 0); reasons empty exactly when valid and equal to the names of the reasons_raw
    bits; calibration flags equal to the flags_raw bits; seq consecutive; t_ms and window_index increasing; health
    counters consistent; one provenance per file.
Device-status files (records with "schema": "auralis.device_status", the "ds" object of device_status evidence
records) are recognised by their first record and checked against device-status-v1.schema.json plus its rules:
fault and inhibit names equal to the raw bits; inference eligible exactly in monitoring_ready; ready only with a
valid calibration and no fault; actuator commanded only when permitted, requested by the pattern and the alert is
active; permitted exactly when no permission bit is set; no actuator in diagnostic builds; cooldown time only in
cooldown; latched exactly in latched_fault; seq consecutive, t_ms non-decreasing; one provenance per file.
Exit status 0 when every file passes.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCHEMA_PATH = ROOT / "documentation" / "system-architecture" / "telemetry" / "telemetry-v1.schema.json"
STATUS_SCHEMA_PATH = SCHEMA_PATH.with_name("device-status-v1.schema.json")
AM_PERMISSION_MASK = 0x27F                  # alert inhibit bits 0-6 and 9 are permission conditions (alert_manager.h)
REFERENCE = ROOT / "firmware" / "esp32" / "verification" / "device_reference_v1.json"
CAL_FLAG_BITS = {0: "sigma_invalid", 1: "eda_flat", 2: "eda_low", 3: "ppg_poor", 4: "motion", 5: "sigma_out_of_range",
                 16: "warn_sigma_outside_wesad", 17: "warn_motion_unchecked"}
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _type_ok(v, t) -> bool:
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    return isinstance(v, TYPES[t])


def check_schema(v, s: dict, root: dict, path: str = "$") -> list:
    """Errors of value v against schema s (subset of JSON Schema 2020-12)."""
    if "$ref" in s:
        ref = s["$ref"]
        assert ref.startswith("#/$defs/"), ref
        s = {**root["$defs"][ref.split("/")[-1]], **{k: x for k, x in s.items() if k not in ("$ref", "description")}}
    err = []
    if "type" in s:
        ts = s["type"] if isinstance(s["type"], list) else [s["type"]]
        if not any(_type_ok(v, t) for t in ts):
            return [f"{path}: {v!r} is not of type {ts}"]
    if "const" in s and v != s["const"]:
        err.append(f"{path}: {v!r} != {s['const']!r}")
    if "enum" in s and v not in s["enum"]:
        err.append(f"{path}: {v!r} not in {s['enum']}")
    if "minimum" in s and isinstance(v, (int, float)) and not isinstance(v, bool) and v < s["minimum"]:
        err.append(f"{path}: {v} < {s['minimum']}")
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                err.append(f"{path}: missing '{k}'")
        props = s.get("properties", {})
        for k, x in v.items():
            if k in props:
                err += check_schema(x, props[k], root, f"{path}.{k}")
            elif s.get("additionalProperties") is False:
                err.append(f"{path}: unexpected '{k}'")
    if isinstance(v, list):
        if s.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in v}) != len(v):
            err.append(f"{path}: duplicate items")
        if "items" in s:
            for i, x in enumerate(v):
                err += check_schema(x, s["items"], root, f"{path}[{i}]")
    return err


def check_rules(r: dict, reason_names: list) -> list:
    err = []
    valid = r["inference"]["state"] == "valid"
    if not valid:
        if r["score"]["logit"] is not None:
            err.append("score.logit present on a window that is not valid")
        if r["decision"]["window_alert"] is not None or r["decision"]["smoothed_alert"] is not None:
            err.append("decision present on a window that is not valid")
        if r["alert"]["actuator_requested"]:
            err.append("actuator requested on a window that is not valid")
        if r["alert"]["state"] == "active":
            err.append("alert state active on a window that is not valid")
        if not r["inference"]["reasons"]:
            err.append("window not valid but no reason given")
    else:
        if r["score"]["logit"] is None:
            err.append("valid window without a score")
        if r["decision"]["window_alert"] is None or r["decision"]["smoothed_alert"] is None:
            err.append("valid window without a decision")
        if r["inference"]["reasons"] or r["inference"]["reasons_raw"]:
            err.append("valid window with reasons")
        if r["alert"]["state"] == "suspended_signal_loss":
            err.append("alert suspended on a valid window")
        if r["calibration"]["state"] != "valid" or r["phase"] != "running":
            err.append("valid window outside the running phase with a valid calibration")
    if r["alert"]["actuator_requested"] != (r["alert"]["state"] == "active"):
        err.append("actuator_requested inconsistent with alert.state")
    raw = r["inference"]["reasons_raw"]
    names = [reason_names[b] for b in range(len(reason_names)) if raw >> b & 1]
    if raw >> len(reason_names):
        err.append(f"reasons_raw has unknown bits: {raw:#x}")
    if names != r["inference"]["reasons"]:
        err.append(f"reasons {r['inference']['reasons']} != bits of reasons_raw {names}")
    cr = r["calibration"]["flags_raw"]
    cnames = [n for b, n in sorted(CAL_FLAG_BITS.items()) if cr >> b & 1]
    if cr & ~sum(1 << b for b in CAL_FLAG_BITS):
        err.append(f"flags_raw has unknown bits: {cr:#x}")
    if cnames != r["calibration"]["flags"]:
        err.append(f"calibration flags {r['calibration']['flags']} != bits of flags_raw {cnames}")
    h = r["health"]
    if h["windows_valid"] + h["windows_withheld"] + h["windows_not_ready"] != h["windows_total"]:
        err.append("health window counters do not add up")
    return err


def validate_lines(lines, schema: dict, reason_names: list, expect_provenance=None) -> dict:
    errors, prev, provs, n = [], None, set(), 0
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        n += 1
        try:
            r = json.loads(line, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-JSON constant {c}")))
        except ValueError as e:
            errors.append(f"line {i}: not JSON ({e})")
            continue
        e = check_schema(r, schema, schema)
        if not e:
            e = check_rules(r, reason_names)
            provs.add(r["provenance"])
            if prev is not None:
                if r["seq"] != prev["seq"] + 1:
                    e.append(f"seq {r['seq']} after {prev['seq']}")
                if r["t_ms"] <= prev["t_ms"]:
                    e.append(f"t_ms {r['t_ms']} not after {prev['t_ms']}")
                if r["window_index"] <= prev["window_index"]:
                    e.append("window_index not increasing")
            prev = r
        errors += [f"line {i}: {x}" for x in e]
    if len(provs) > 1:
        errors.append(f"several provenances in one file: {sorted(provs)}")
    if expect_provenance and provs and provs != {expect_provenance}:
        errors.append(f"provenance {sorted(provs)} != expected {expect_provenance}")
    return {"records": n, "errors": errors, "status": "PASS" if n and not errors else "FAIL"}


def _bit_names(raw: int, names: list) -> list:
    return [names[b] for b in range(len(names)) if raw >> b & 1]


def check_status_rules(r: dict, schema: dict) -> list:
    """Contract rules of one device-status record that JSON Schema cannot express."""
    err, P = [], schema["properties"]
    rel, cal, al, rs = r["reliability"], r["calibration"], r["alert"], r["reset"]
    fnames = P["reliability"]["properties"]["faults"]["items"]["enum"]      # enum order = bit order
    inames = P["alert"]["properties"]["inhibit"]["items"]["enum"]
    for raw, names, got, what in ((rel["faults_raw"], fnames, rel["faults"], "faults"),
                                  (al["inhibit_raw"], inames, al["inhibit"], "inhibit")):
        if raw >> len(names):
            err.append(f"{what}_raw has unknown bits: {raw:#x}")
        if _bit_names(raw, names) != got:
            err.append(f"{what} {got} != bits of {what}_raw {_bit_names(raw, names)}")
    ready = rel["state"] == "monitoring_ready"
    if rel["inference_eligible"] != ready:
        err.append("inference_eligible must be true exactly in monitoring_ready")
    if ready and (not cal["valid"] or rel["faults_raw"]):
        err.append("monitoring_ready without a valid calibration or with a fault")
    if cal["progress_permille"] is not None and (cal["valid"] or not 0 <= cal["progress_permille"] <= 1000):
        err.append("calibration progress present with a valid calibration, or outside 0-1000")
    if not 0 <= cal["warmup_permille"] <= 1000:
        err.append("warmup_permille outside 0-1000")
    permitted = not (al["inhibit_raw"] & AM_PERMISSION_MASK)
    if al["actuator_permitted"] != permitted:
        err.append("actuator_permitted inconsistent with the permission bits of inhibit_raw")
    if al["actuator_commanded"] and not (permitted and al["policy_output"] and al["state"] == "active"):
        err.append("actuator commanded without permission, policy request and an active alert")
    if al["actuator_commanded"] and not ready:
        err.append("actuator commanded outside monitoring_ready")
    if r["build"] == "diagnostic" and "diagnostic_build" not in al["inhibit"]:
        err.append("diagnostic build without the diagnostic_build inhibit")
    if (al["cooldown_remaining_ms"] is not None) != (al["state"] == "cooldown"):
        err.append("cooldown_remaining_ms must be present exactly in cooldown")
    if (rel["state"] == "latched_fault") != rs["latched"]:
        err.append("reset.latched must hold exactly in latched_fault")
    if rs["latched"] != ("repeated_reset_latched" in rel["faults"]):
        err.append("reset.latched inconsistent with the repeated_reset_latched fault")
    if (r["motion_quality"] == "unavailable") != (r["sensors"]["imu"]["status"] == "not_present"):
        err.append("motion_quality inconsistent with the IMU status")
    if r["watchdog"]["subscribed"] and r["watchdog"]["timeout_s"] is None:
        err.append("watchdog subscribed without a timeout")
    if ("power_interlock" in rel["faults"]) != ("power_interlock" in al["inhibit"]):
        err.append("power_interlock fault and alert inhibit disagree")
    if "hardware" in r:
        err += check_hardware_rules(r, schema)
    return err


#: Boards whose hardware has no battery-voltage divider: they report battery_state "not_fitted" (capability absent).
BOARDS_WITHOUT_BATTERY_SENSE = ("xiao_esp32c3_p4_as_built",)


def battery_capability_violations(board: str, pw: dict, perm: dict) -> list:
    """Battery semantics: "not_fitted" (no divider; capability absent), "not_sensed" (no power sensing configured),
    "unknown" (fitted, no valid fresh reading: temporary), "ok" / "low" / "recovering" (measured). An unavailable
    measurement is never a voltage, never "ok" and never releases the interlock outside the bench configuration."""
    err, state, reasons = [], pw["battery_state"], set(pw["interlock"])
    if (pw["battery_mv"] is None) != (state in ("unknown", "not_sensed", "not_fitted")):
        err.append("battery_mv must be null exactly when the battery state is unknown, not sensed or not fitted")
    if pw["sensed"] != (pw["usb"] != "not_sensed"):
        err.append("power.sensed inconsistent with usb")
    if state != "not_fitted" and pw["sensed"] != (state != "not_sensed"):
        err.append("power.sensed inconsistent with battery_state")
    if (state == "not_fitted") != (board in BOARDS_WITHOUT_BATTERY_SENSE):
        err.append("battery_state not_fitted must be reported exactly by the boards without a battery divider")
    if ("battery_not_fitted" in reasons) != (state == "not_fitted"):
        err.append("battery_not_fitted interlock reason inconsistent with battery_state")
    if state == "not_fitted" and reasons & {"battery_unknown", "battery_low"}:
        err.append("a board without a battery divider reported a battery reading failure or a measured low voltage")
    if state == "not_fitted" and not perm["bench_only"] and not pw["interlock_active"]:
        err.append("power interlock released without a battery measurement outside the bench configuration")
    return err


def check_hardware_rules(r: dict, schema: dict) -> list:
    """Rules of the optional hardware object (P4-family perfboard fields; inert defaults on the fixed-divider boards)."""
    err, hw = [], r["hardware"]
    rel, al = r["reliability"], r["alert"]
    pw, eda, perm, act = hw["power"], hw["eda"], hw["permissions"], hw["actuator"]
    pnames = schema["properties"]["hardware"]["properties"]["power"]["properties"]["interlock"]["items"]["enum"]
    if pw["interlock_raw"] >> len(pnames):
        err.append(f"interlock_raw has unknown bits: {pw['interlock_raw']:#x}")
    if _bit_names(pw["interlock_raw"], pnames) != pw["interlock"]:
        err.append(f"interlock {pw['interlock']} != bits of interlock_raw {_bit_names(pw['interlock_raw'], pnames)}")
    if pw["interlock_active"] != ("power_interlock" in rel["faults"]):
        err.append("interlock_active inconsistent with the power_interlock fault")
    if pw["interlock_active"]:
        if eda["excitation"] not in ("idle", "not_present"):
            err.append("EDA excited while the power interlock is active")
        if al["actuator_commanded"]:
            err.append("actuator commanded while the power interlock is active")
        if rel["state"] == "monitoring_ready":
            err.append("monitoring_ready while the power interlock is active")
        if "power_interlock" not in al["inhibit"]:
            err.append("power interlock active without the power_interlock alert inhibit")
    err += battery_capability_violations(hw["board"], pw, perm)
    if perm["bench_only"] and r["build"] != "diagnostic":
        err.append("bench_only configuration in a build that is not diagnostic")
    if perm["eda_excitation"] and not (perm["power_sense"] or perm["bench_only"]):
        err.append("EDA excitation permitted without power sensing outside the bench configuration")
    if perm["finger_eda"] and not perm["eda_excitation"]:
        err.append("finger EDA permitted without EDA excitation")
    if (eda["topology"] == "fixed_divider") != (eda["excitation"] == "not_present"):
        err.append("EDA topology and excitation state disagree")
    if eda["excitation"] in ("wrist", "finger") and not perm["eda_excitation"]:
        err.append("EDA excited without the eda_excitation permission")
    if eda["excitation"] == "finger" and not perm["finger_eda"]:
        err.append("finger EDA excited without the finger_eda permission")
    if eda["excitation_fault"] != "none" and (eda["excitation"] not in ("idle", "not_present")
                                             or "eda_excitation_fault" not in rel["faults"]):
        err.append("excitation fault without idle excitation and the eda_excitation_fault fault")
    if eda["topology"] == "fixed_divider" and eda["finger"] != "not_present":
        err.append("finger channel reported on the fixed-divider board")
    if act["configured"] and act["backend"] == "none":
        err.append("actuator configured without a backend")
    if al["actuator_commanded"] and not act["configured"]:
        err.append("actuator commanded but not configured")
    if perm["motor"] and act["backend"] != "pwm":
        err.append("motor permission without the PWM backend")
    if hw["status_led"] != "not_configured" and not perm["status_led"]:
        err.append("status LED pattern reported without the status_led permission")
    return err


def validate_status_lines(lines, schema: dict, expect_provenance=None) -> dict:
    errors, prev, provs, n = [], None, set(), 0
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        n += 1
        try:
            r = json.loads(line, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-JSON constant {c}")))
        except ValueError as e:
            errors.append(f"line {i}: not JSON ({e})")
            continue
        e = check_schema(r, schema, schema)
        if not e:
            e = check_status_rules(r, schema)
            provs.add(r["provenance"])
            if prev is not None:
                if r["seq"] != prev["seq"] + 1:
                    e.append(f"seq {r['seq']} after {prev['seq']}")
                if r["t_ms"] < prev["t_ms"]:
                    e.append(f"t_ms {r['t_ms']} before {prev['t_ms']}")
            prev = r
        errors += [f"line {i}: {x}" for x in e]
    if len(provs) > 1:
        errors.append(f"several provenances in one file: {sorted(provs)}")
    if expect_provenance and provs and provs != {expect_provenance}:
        errors.append(f"provenance {sorted(provs)} != expected {expect_provenance}")
    return {"records": n, "errors": errors, "status": "PASS" if n and not errors else "FAIL"}


def load_status_schema() -> dict:
    return json.loads(STATUS_SCHEMA_PATH.read_text(encoding="utf-8"))


def is_status_file(lines) -> bool:
    for line in lines:
        if line.strip():
            return '"auralis.device_status"' in line
    return False


def load_contract():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    reason_names = json.loads(REFERENCE.read_text(encoding="utf-8"))["reason_names"]
    return schema, reason_names


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--expect-provenance", choices=("live", "replay", "synthetic"))
    a = ap.parse_args(argv)
    schema, reason_names = load_contract()
    status_schema = load_status_schema()
    ok = True
    for f in a.files:
        lines = f.read_text(encoding="utf-8").splitlines()
        if is_status_file(lines):
            res = validate_status_lines(lines, status_schema, a.expect_provenance)
        else:
            res = validate_lines(lines, schema, reason_names, a.expect_provenance)
        ok &= res["status"] == "PASS"
        print(f"{f.name}: {res['status']} ({res['records']} records, {len(res['errors'])} errors)")
        for e in res["errors"][:20]:
            print("  ", e)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
