#!/usr/bin/env python3
"""
Device evidence parser and report generator for the AURALIS ESP32 diagnostic firmware (Python 3.8+, standard library
only, so it runs without the research environment).

    python firmware/esp32/tools/device_evidence.py LOG.txt
           [--manifest firmware/esp32/build/xiao_esp32c3/build_manifest.json]
           [--reference firmware/esp32/verification/device_reference_v1.json] [--out-dir DIR]

Reads a serial log (any mix of human-readable lines and "AUR1 <json> *<crc32>" records), and:
  * validates every record: envelope, CRC-32, JSON, schema name and version, sequence numbers (missing, duplicated,
    out-of-order records; truncated or corrupted lines are counted as malformed), device resets (new boot);
  * checks identities: the model digest must equal the one computed from the frozen model JSON (stored in the
    reference), the reference-vector digest must equal the reference file's, and the firmware source digest and
    board must equal the build manifest's (if given; 0 = unknown identity);
  * requires the device's cycle-counter check (timer_check: CPU cycles against esp_timer, within 2 %) before any
    latency target can pass;
  * recomputes every verdict from the recorded values (the device's own PASS/FAIL is only cross-checked), including
    benchmark statistics from the raw samples (nearest-rank percentiles);
  * evaluates the acceptance targets and writes device_evidence_report.md and device_evidence_summary.json.

Statuses: PASS, FAIL, NOT RUN (no record of the test), INCOMPLETE (started but records missing, too few samples,
identity unverified). Missing measurements are never filled in. Records from platform "host" (the host test build,
synthetic timer) are labelled HOST and can never satisfy a device acceptance criterion.

What the checks prove: the CRC-32 detects corrupted or truncated lines; the digests show that the log is consistent
with a given source tree, build and model. They are not authentication and do not prove which physical device
produced a log. Synthetic fixtures are never hardware evidence.

Raw device logs stay local by default (firmware/esp32/evidence/ is git-ignored). The summary JSON contains no raw
samples and no personal data.
"""

import argparse
import json
import math
import re
import sys
import zlib
from pathlib import Path

SCHEMA, VERSION = "auralis.device-evidence", 1
HERE = Path(__file__).resolve().parent
DEFAULT_REFERENCE = HERE.parent / "verification" / "device_reference_v1.json"
LINE_RE = re.compile(r"^AUR1 (\{.*\}) \*([0-9a-f]{8})$")
VALID, A_ACTIVE = 2, 1
WINDOW_COLUMNS = ["w", "t_ms", "phase", "cal", "cal_bits", "inference", "reasons", "hr", "slope", "scr", "z", "q", "nb",
                  "eda_mean", "eda_range", "window_alert", "smoothed_alert", "alert", "actuator"]
EXACT_COLUMNS = ["w", "t_ms", "phase", "cal", "cal_bits", "inference", "reasons", "nb", "window_alert",
                 "smoothed_alert", "alert", "actuator"]
DECISION_COLUMNS = ("window_alert", "smoothed_alert", "alert", "actuator")
# Tolerances of the auxiliary window statistics (fixed with this parser, before any device run): ppg_quality is a
# ratio of beat counts (float32 rounding only), eda_mean / eda_range are float32 sums of uS samples.
AUX_TOL = {"q": 1e-6, "eda_mean": 1e-4, "eda_range": 1e-4}
REQUIRED = {"hello": ("schema", "version", "platform", "board", "build", "source_digest", "model_digest",
                      "reference_digest", "timer", "boot_id"),
            "timer_check": ("timer", "cpu_mhz", "reference_us", "cycles", "cycles_per_us"),
            "model_vector": ("i", "z", "d", "repeat_identical"), "gate_case": ("i", "inference", "reasons"),
            "alert_step": ("q", "k", "window_alert", "smoothed_alert", "alert", "actuator"), "cal_case": ("i", "bits"),
            "e2e_window": tuple(["s"] + WINDOW_COLUMNS), "e2e_summary": ("s", "windows"),
            "bench_samples": ("bench", "offset", "v"), "bench_summary": ("bench", "n", "cpu_mhz"),
            "test_begin": ("test",), "test_end": ("test", "n", "failures"),
            "device_status": ("ds",)}
TARGETS = {"model_inference_p95_ms": 10.0, "feature_to_decision_p95_ms": 100.0, "min_samples": 1000,
           "soak_duration_s": 7200, "acquisition_loss_max": 0.01, "model_parameter_bytes_max": 100_000}
# Cycle-counter rate check (timer_check record: CPU cycles over a 200 ms esp_timer interval). The CPU clock and
# esp_timer derive from the same crystal, so a working counter agrees far better than this; the tolerance only has to
# catch a stopped counter or a CPU clock other than the reported cpu_mhz. It is not a latency acceptance target.
TIMER_CHECK_TOLERANCE = 0.02


def num(v):
    if v is None:
        return float("nan")
    if isinstance(v, str):
        return {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf")}.get(v, float("nan"))
    return float(v)


# ---------------------------------------------------------------- envelope and sequence validation
def parse_lines(lines) -> tuple:
    """Returns (records, stats). Records are de-duplicated; each gets '_boot' (0-based boot segment)."""
    st = {"lines": 0, "human_lines": 0, "records": 0, "malformed": 0, "crc_errors": 0, "missing": 0, "duplicates": 0,
          "out_of_order": 0, "boots": 0, "gaps": [], "schema_errors": 0}
    out, expect, seen, boot = [], None, {}, -1
    for raw in lines:
        st["lines"] += 1
        line = raw.rstrip("\r\n")
        if not line.startswith("AUR1"):
            st["human_lines"] += 1
            continue
        m = LINE_RE.match(line)
        if not m:
            st["malformed"] += 1
            continue
        body = m.group(1)
        if f"{zlib.crc32(body.encode('utf-8')) & 0xFFFFFFFF:08x}" != m.group(2):
            st["crc_errors"] += 1
            continue
        try:
            r = json.loads(body)
        except ValueError:
            st["malformed"] += 1
            continue
        if not isinstance(r, dict) or not isinstance(r.get("seq"), int) or not isinstance(r.get("type"), str):
            st["malformed"] += 1
            continue
        if any(k not in r for k in REQUIRED.get(r["type"], ())):
            st["schema_errors"] += 1
            continue
        if r["type"] == "hello" and r["seq"] == 0:          # a new boot restarts the sequence
            boot += 1
            st["boots"] += 1
            expect, seen = 0, {}
        if boot < 0:                                        # records before any hello (log started mid-boot)
            boot = 0
            st["boots"] = max(st["boots"], 1)
            expect = r["seq"]
        s = r["seq"]
        if s in seen:
            if seen[s] == body:
                st["duplicates"] += 1
            else:
                st["out_of_order"] += 1
            continue
        if s < expect:
            st["out_of_order"] += 1
        elif s > expect:
            st["missing"] += s - expect
            st["gaps"].append([boot, expect, s - 1])
        seen[s] = body
        expect = max(expect, s + 1)
        r["_boot"] = boot
        out.append(r)
        st["records"] += 1
    return out, st


def first(records, rtype):
    return next((r for r in records if r["type"] == rtype), None)


def by_type(records, rtype):
    return [r for r in records if r["type"] == rtype]


def _status(begun, complete, failures):
    if not begun:
        return "NOT RUN"
    if not complete:
        return "INCOMPLETE"
    return "FAIL" if failures else "PASS"


def _test_markers(records, test):
    b = [r for r in records if r["type"] == "test_begin" and r["test"] == test]
    e = [r for r in records if r["type"] == "test_end" and r["test"] == test]
    return bool(b), (e[-1] if e else None)


# ---------------------------------------------------------------- verdicts recomputed from the records
def eval_model_parity(records, ref) -> dict:
    vecs, tol, thr = ref["model_vectors"], ref["tolerances"]["logit"], ref["logit_threshold"]
    begun, end = _test_markers(records, "model_parity")
    got = {r["i"]: r for r in by_type(records, "model_vector")}
    fails, amb, maxdiff = [], [], 0.0
    for i, v in enumerate(vecs):
        r = got.get(i)
        if r is None:
            continue
        z, zr = num(r["z"]), num(v["z_ref"])
        ok = bool(r["repeat_identical"])
        if math.isnan(zr) or math.isinf(zr):
            ok = ok and (math.isnan(z) if math.isnan(zr) else z == zr)
        else:
            ok = ok and math.isfinite(z) and abs(z - zr) <= tol
            if math.isfinite(z):
                maxdiff = max(maxdiff, abs(z - zr))
        if v["ambiguous"]:
            amb.append({"i": i, "z_ref": zr, "device_decision": r["d"], "reference_decision": v["d_ref"],
                        "distance_to_threshold": zr - thr})
        elif r["d"] != v["d_ref"]:
            ok = False
        if not ok:
            fails.append(i)
    complete = end is not None and len(got) == len(vecs)
    return {"status": _status(begun or bool(got), complete, fails), "n": len(got), "expected": len(vecs),
            "failures": fails, "max_abs_logit_diff": maxdiff, "threshold_ambiguous": amb,
            "device_verdict": end["device_verdict"] if end else None,
            "details": f"{len(fails)} failing vectors" if fails else ""}


def _eval_cases(records, ref_cases, test, rtype, compare) -> dict:
    begun, end = _test_markers(records, test)
    got = {r["i"]: r for r in by_type(records, rtype)}
    fails = [i for i, c in enumerate(ref_cases) if i in got and not compare(got[i], c)]
    complete = end is not None and len(got) == len(ref_cases)
    return {"status": _status(begun or bool(got), complete, fails), "n": len(got), "expected": len(ref_cases),
            "failures": [ref_cases[i].get("name", i) for i in fails],
            "device_verdict": end["device_verdict"] if end else None, "details": ""}


def eval_gate_cases(records, ref) -> dict:
    def cmp(r, c):
        e = c["expected"]
        return (r["inference"] == e["inference"] and r["reasons"] == e["reasons"] and r["window_alert"] == e["window_alert"]
                and not (r["inference"] != VALID and (r.get("actuator") or r["window_alert"])))
    return _eval_cases(records, ref["gate_cases"], "gate_cases", "gate_case", cmp)


def eval_cal_cases(records, ref) -> dict:
    return _eval_cases(records, ref["cal_cases"], "cal_cases", "cal_case", lambda r, c: r["bits"] == c["expected_bits"])


def eval_alert_seqs(records, ref) -> dict:
    begun, end = _test_markers(records, "alert_seqs")
    got = {(r["q"], r["k"]): r for r in by_type(records, "alert_step")}
    fails, n_exp = [], 0
    for s, q in enumerate(ref["alert_seqs"]):
        for k, e in enumerate(q["expected"]):
            n_exp += 1
            r = got.get((s, k))
            if r is not None and any(r[c] != e[c] for c in ("window_alert", "smoothed_alert", "alert", "actuator")):
                fails.append(f"{q['name']}[{k}]")
    complete = end is not None and len(got) == n_exp
    return {"status": _status(begun or bool(got), complete, fails), "n": len(got), "expected": n_exp, "failures": fails,
            "device_verdict": end["device_verdict"] if end else None, "details": ""}


def extract_e2e(records) -> dict:
    per = {}
    for r in records:
        if r["type"] == "e2e_window":
            per.setdefault(r["s"], {"windows": [], "summary": None})["windows"].append([r[k] for k in WINDOW_COLUMNS])
        elif r["type"] == "e2e_summary":
            per.setdefault(r["s"], {"windows": [], "summary": None})["summary"] = {
                k: v for k, v in r.items() if k not in ("seq", "type", "s", "_boot")}
    return {"columns": WINDOW_COLUMNS, "scenarios": [per[k] for k in sorted(per)], "indices": sorted(per)}


def _boundary_bits(ref_w, col, tol_logit, thr):
    """Reason bits whose reference value lies on its threshold within tolerance (allowed to differ)."""
    q, rng, mean = num(ref_w[col["q"]]), num(ref_w[col["eda_range"]]), num(ref_w[col["eda_mean"]])
    allowed = 0
    if abs(q - 0.5) <= AUX_TOL["q"]:
        allowed |= 1 << 8
    if abs(rng - 0.005) <= AUX_TOL["eda_range"]:
        allowed |= 1 << 12
    if abs(mean - 0.05) <= AUX_TOL["eda_mean"]:
        allowed |= 1 << 13
    return allowed


def compare_e2e(dev: dict, ref_golden: dict, scenarios: list, tol: dict, thr: float = None) -> dict:
    """Window-by-window comparison of a run (device or host) with the host-golden reference."""
    col = {c: i for i, c in enumerate(WINDOW_COLUMNS)}
    ftol = {"hr": tol["hr_mean_bpm"], "slope": tol["eda_slope_rel"], "scr": tol["scr_count_rel"], "z": tol["logit"]}
    ftol.update(AUX_TOL)
    idx = dev.get("indices", list(range(len(dev["scenarios"]))))
    dmap = dict(zip(idx, dev["scenarios"]))
    per, fails, amb_total = [], [], 0
    for s, (sc, rg) in enumerate(zip(scenarios, ref_golden["scenarios"])):
        d = dmap.get(s)
        res = {"scenario": sc["name"], "status": "NOT RUN", "windows": 0, "expected": len(rg["windows"]),
               "mismatches": [], "ambiguous": [], "max_abs": {k: 0.0 for k in ftol}}
        per.append(res)
        if d is None:
            continue
        res["windows"] = len(d["windows"])
        cascade = 0
        for k, rw in enumerate(rg["windows"]):
            if k >= len(d["windows"]):
                break
            dw = d["windows"][k]
            amb_here = False
            for c, t in ftol.items():
                a, b = num(dw[col[c]]), num(rw[col[c]])
                if math.isnan(a) != math.isnan(b) or (math.isinf(a) or math.isinf(b)) and a != b:
                    res["mismatches"].append([k, c, dw[col[c]], rw[col[c]]])
                elif not math.isnan(a) and not math.isinf(a):
                    res["max_abs"][c] = max(res["max_abs"][c], abs(a - b))
                    if abs(a - b) > t:
                        res["mismatches"].append([k, c, dw[col[c]], rw[col[c]]])
            zr = num(rw[col["z"]])
            if thr is not None and math.isfinite(zr) and abs(zr - thr) <= tol["logit"]:
                amb_here, cascade = True, 5
            for c in EXACT_COLUMNS:
                if dw[col[c]] == rw[col[c]]:
                    continue
                if c == "reasons":
                    diff = dw[col[c]] ^ rw[col[c]]
                    if diff & ~_boundary_bits(rw, col, tol["logit"], thr):
                        res["mismatches"].append([k, c, dw[col[c]], rw[col[c]]])
                    else:
                        res["ambiguous"].append([k, c])
                elif c in DECISION_COLUMNS + ("inference",) and (amb_here or cascade > 0):
                    res["ambiguous"].append([k, c])
                else:
                    res["mismatches"].append([k, c, dw[col[c]], rw[col[c]]])
            cascade = max(0, cascade - 1)
        complete = len(d["windows"]) == len(rg["windows"]) and d["summary"] is not None
        if d["summary"] is not None and rg["summary"] is not None:
            for k2, v in rg["summary"].items():
                if k2 in ("alerts_raised",) and res["ambiguous"]:
                    continue
                if d["summary"].get(k2) != v:
                    res["mismatches"].append(["summary", k2, d["summary"].get(k2), v])
        res["status"] = _status(True, complete, res["mismatches"])
        amb_total += len(res["ambiguous"])
        if res["status"] != "PASS":
            fails.append(f"{sc['name']}: {res['status']} ({len(res['mismatches'])} mismatches)")
    run = [p for p in per if p["status"] != "NOT RUN"]
    status = "NOT RUN" if not run else ("PASS" if all(p["status"] == "PASS" for p in per) else
                                        "FAIL" if any(p["status"] == "FAIL" for p in per) else "INCOMPLETE")
    for p in per:
        p["mismatches"] = p["mismatches"][:20]
    return {"status": status, "scenarios": per, "threshold_ambiguous_windows": amb_total, "details": "; ".join(fails)}


def recovery_durations(dev: dict, scenarios: list) -> list:
    """Simulated recovery: fault end to the first VALID window afterwards (design behaviour, not processing time)."""
    col = {c: i for i, c in enumerate(WINDOW_COLUMNS)}
    out = []
    idx = dev.get("indices", list(range(len(dev["scenarios"]))))
    for s, d in zip(idx, dev["scenarios"]):
        sc = scenarios[s]
        for e in sc["events"]:
            if e["kind"] == "stress":
                continue
            nxt = [w[col["t_ms"]] for w in d["windows"] if w[col["t_ms"]] >= e["end_ms"] and w[col["inference"]] == VALID]
            out.append({"scenario": sc["name"], "fault": e["kind"], "fault_end_ms": e["end_ms"],
                        "first_valid_after_s": (nxt[0] - e["end_ms"]) / 1000.0 if nxt else None})
    return out


# ---------------------------------------------------------------- benchmarks
def pct(sorted_v, p):
    r = max(1, (p * len(sorted_v) + 99) // 100)
    return sorted_v[r - 1]


def eval_timer_check(records) -> dict:
    """The device's cycle-counter rate against esp_timer. Latency targets need PASS here."""
    tc = by_type(records, "timer_check")
    if not tc:
        return {"status": "NOT RUN", "note": "no timer_check record: cycle-counter rate unverified"}
    r = tc[-1]
    cpu, rate, ref_us = num(r["cpu_mhz"]), num(r["cycles_per_us"]), num(r["reference_us"])
    if not (cpu > 0 and ref_us > 0 and math.isfinite(rate)):
        return {"status": "INCOMPLETE", "note": "timer_check values missing or not finite"}
    rel = rate / cpu - 1.0
    return {"status": "PASS" if abs(rel) <= TIMER_CHECK_TOLERANCE else "FAIL", "timer": r["timer"],
            "cpu_mhz": cpu, "cycles_per_us": rate, "relative_error": rel, "tolerance": TIMER_CHECK_TOLERANCE,
            "reference_us": ref_us}


def eval_benchmarks(records, platform_ok: bool, why_not: str = "host or synthetic timer: not a device measurement") -> dict:
    begun, end = _test_markers(records, "benchmarks")
    timer = eval_timer_check(records)
    samples, summaries = {}, {r["bench"]: r for r in by_type(records, "bench_summary")}
    problems = []
    for r in by_type(records, "bench_samples"):
        samples.setdefault(r["bench"], []).append(r)
    out = {}
    for name, sm in summaries.items():
        chunks = sorted(samples.get(name, []), key=lambda r: r["offset"])
        v, ok_chunks = [], True
        for c in chunks:
            if c["offset"] != len(v):
                ok_chunks = False
            v += c["v"]
        res = {"n": len(v), "unit": sm.get("unit"), "boundary": sm.get("boundary"), "warmup": sm.get("warmup"),
               "cpu_mhz": sm["cpu_mhz"], "complete": ok_chunks and len(v) == sm["n"]}
        if v:
            s = sorted(v)
            st = {"min": s[0], "p50": pct(s, 50), "p95": pct(s, 95), "p99": pct(s, 99), "max": s[-1]}
            res["cycles"] = st
            res["device_summary_matches"] = all(sm.get(k) == st[k] for k in st)
            if not res["device_summary_matches"]:
                problems.append(f"{name}: device summary differs from the recomputed statistics")
            if sm["cpu_mhz"]:
                res["us"] = {k: val / sm["cpu_mhz"] for k, val in st.items()}
        if not res["complete"]:
            problems.append(f"{name}: samples missing ({len(v)} of {sm['n']})")
        out[name] = res
    targets = {}
    for name, key in (("model_inference", "model_inference_p95_ms"), ("feature_to_decision", "feature_to_decision_p95_ms")):
        r = out.get(name)
        if r is None:
            targets[key] = {"status": "NOT RUN"}
        elif not platform_ok:
            targets[key] = {"status": "INCOMPLETE" if why_not.startswith("firmware identity") else "NOT RUN",
                            "note": why_not}
        elif not r["complete"] or r["n"] < TARGETS["min_samples"] or "us" not in r:
            targets[key] = {"status": "INCOMPLETE", "n": r["n"]}
        elif timer["status"] != "PASS":
            targets[key] = {"status": "INCOMPLETE", "n": r["n"],
                            "note": f"cycle-counter check {timer['status']}: latency not established"}
        elif r["cycles"]["max"] == 0:
            targets[key] = {"status": "INCOMPLETE", "n": r["n"], "note": "all samples zero: counter did not advance"}
        elif r["cpu_mhz"] != timer["cpu_mhz"]:
            targets[key] = {"status": "INCOMPLETE", "n": r["n"],
                            "note": f"benchmark cpu_mhz {r['cpu_mhz']} != timer_check cpu_mhz {timer['cpu_mhz']}"}
        else:
            p95_ms = r["us"]["p95"] / 1000.0
            targets[key] = {"status": "PASS" if p95_ms <= TARGETS[key] else "FAIL", "p95_ms": p95_ms,
                            "target_ms": TARGETS[key], "n": r["n"]}
    status = _status(begun or bool(summaries), end is not None and not problems, [])
    return {"status": status, "timer_check": timer, "benchmarks": out, "targets": targets, "problems": problems}


# ---------------------------------------------------------------- sensors, faults, soak (device-only records)
EXPECTED_MAX30100 = {"part_id": 0x11, "mode": 0x02, "spo2_config": 0x47, "led_config": 0x08}


def eval_sensors(records, resistor_tolerance=None) -> dict:
    out = {}
    idr = first(records, "max30100_id")
    if idr is None:
        out["max30100_identity"] = {"status": "NOT RUN"}
    else:
        regs = {k: idr.get(k) for k in EXPECTED_MAX30100}
        bad = [k for k, v in EXPECTED_MAX30100.items() if regs.get(k) != v]
        out["max30100_identity"] = {"status": "FAIL" if bad else "PASS", "registers": regs, "mismatch": bad}
    ps = by_type(records, "ppg_stats")
    if not ps:
        out["max30100_acquisition"] = {"status": "NOT RUN"}
    else:
        last = ps[-1]
        rate = num(last.get("rate_hz"))
        lost, samples = last.get("lost_overflow", 0), last.get("samples", 0)
        loss = lost / (samples + lost) if samples + lost else float("nan")
        ok = math.isfinite(rate) and abs(rate / 100.0 - 1.0) <= 0.25 and last.get("i2c_errors", 0) == 0
        out["max30100_acquisition"] = {"status": "PASS" if ok else "FAIL", "rate_hz": rate, "loss_fraction": loss,
                                       "fifo_max": last.get("fifo_max"), "overflow_events": last.get("overflow_events"),
                                       "raw_min": last.get("raw_min"), "raw_max": last.get("raw_max"),
                                       "saturated": last.get("saturated"), "below_contact": last.get("below_contact"),
                                       "flat_railed": last.get("flat_railed"),
                                       "note": "functional check only: no physiological or polarity claim"}
    ad = first(records, "ads1115_config")
    if ad is None:
        out["ads1115_configuration"] = {"status": "NOT RUN"}
    else:
        ok = ad.get("found") and ad.get("config_match") and 3.0 <= num(ad.get("supply_v")) <= 3.6
        out["ads1115_configuration"] = {"status": "PASS" if ok else "FAIL",
                                        **{k: ad.get(k) for k in ("address", "config_written", "config_read",
                                                                  "config_match", "supply_v", "gain_fs_v", "rate_sps")}}
    ef = by_type(records, "eda_frame_stats")
    out["eda_frames"] = {"status": "NOT RUN"} if not ef else {
        "status": "PASS" if ef[-1].get("invalid_frames", 1) == 0 and ef[-1].get("conversion_errors", 1) == 0 else "FAIL",
        **{k: ef[-1].get(k) for k in ("frames", "invalid_frames", "invalid_bits", "conversion_errors", "node_mean_code",
                                      "conductance_mean_us", "frame_period_max_us")}}
    steps = by_type(records, "eda_resistor_step")
    rows = []
    for s in steps:
        r = num(s.get("nominal_ohm"))
        g_ref = 1e6 / r if r > 0 else float("nan")
        g = num(s.get("mean_us"))
        rows.append({"nominal_ohm": r, "reference_us": g_ref, "measured_mean_us": g, "measured_sd_us": num(s.get("sd_us")),
                     "frames": s.get("frames"), "invalid": s.get("invalid"), "abs_error_us": g - g_ref,
                     "rel_error": (g - g_ref) / g_ref if g_ref else float("nan")})
    if not rows:
        out["eda_resistor_bench"] = {"status": "NOT RUN"}
    elif resistor_tolerance is None:
        out["eda_resistor_bench"] = {"status": "INCOMPLETE", "steps": rows,
                                     "note": "acceptance blocked: confirm the built divider topology, the measured series "
                                             "resistor and the AIN3 reference wiring, then set --eda-rel-tolerance"}
    else:
        bad = [x for x in rows if not abs(x["rel_error"]) <= resistor_tolerance]
        out["eda_resistor_bench"] = {"status": "FAIL" if bad else "PASS", "steps": rows, "rel_tolerance": resistor_tolerance}
    for key, rtype in (("temperature_interface", "ntc_reading"), ("motion_interface", "motion_stats")):
        r = by_type(records, rtype)
        out[key] = {"status": "NOT RUN"} if not r else {"status": "MEASURED", **{k: v for k, v in r[-1].items()
                                                                                 if k not in ("seq", "type", "_boot")}}
    pol = by_type(records, "polarity_step")
    out["ppg_polarity_bench"] = {"status": "NOT RUN"} if not pol else {
        "status": "MEASURED", "steps": [{k: p.get(k) for k in ("label", "raw_mean", "raw_sd", "samples")} for p in pol],
        "note": "reflective-target bench check of the sensor transfer sign only; physiological polarity needs an "
                "approved protocol with an independent reference"}
    return out


def eval_faults(records) -> dict:
    ev = by_type(records, "fault_step")
    if not ev:
        return {"status": "NOT RUN", "steps": []}
    steps = [{k: e.get(k) for k in ("fault", "detected", "detect_s", "recovered", "recovery_s", "reasons_seen",
                                    "actuator_seen", "operator_confirmed")} for e in ev]
    bad = [s for s in steps if not s["detected"] or not s["recovered"] or s["actuator_seen"]]
    return {"status": "FAIL" if bad else "PASS", "steps": steps,
            "note": "physical faults applied by the operator on the bench (not simulated)"}


def eval_soak(records, boots: int) -> dict:
    end = first(records, "soak_end")
    health = by_type(records, "health")
    tm = by_type(records, "telemetry")
    if not health and end is None:
        return {"status": "NOT RUN"}
    bad_act = sum(1 for r in tm if r["tm"]["inference"]["state"] != "valid" and r["tm"]["alert"]["actuator_requested"])
    last = end or health[-1]
    dur = num(last.get("uptime_s"))
    ppg_loss = num(last.get("ppg_loss_fraction"))
    eda_loss = num(last.get("eda_loss_fraction"))
    res = {"duration_s": dur, "health_records": len(health), "telemetry_records": len(tm), "boots_in_log": boots,
           "actuation_on_non_valid": bad_act, "ppg_loss_fraction": ppg_loss, "eda_loss_fraction": eda_loss,
           "deadline_misses": last.get("deadline_misses"), "loop_max_us": last.get("loop_max_us"),
           "min_free_heap": last.get("min_free_heap"), "stack_hwm_bytes": last.get("stack_hwm_bytes"),
           "i2c_errors": last.get("i2c_errors"), "workload": last.get("workload")}
    if end is None or not math.isfinite(dur) or dur < TARGETS["soak_duration_s"]:
        res["status"] = "INCOMPLETE"
    else:
        ok = (boots == 1 and bad_act == 0 and ppg_loss < TARGETS["acquisition_loss_max"]
              and eda_loss < TARGETS["acquisition_loss_max"])
        res["status"] = "PASS" if ok else "FAIL"
    return res


def eval_watchdog_stall(records) -> dict:
    """Bench test 'W' (diagnostic build): acquisition stops while the loop keeps running; the progress watchdog must
    withhold its feed and the ESP-IDF task watchdog must reset the device. PASS needs the stall record followed by a
    new boot whose reset reason is task_wdt; reaching the stall's end record means no reset happened (FAIL)."""
    begins = by_type(records, "watchdog_stall_begin")
    if not begins:
        return {"status": "NOT RUN", "note": "bench test 'W' on the device (diagnostic build)"}
    b = begins[-1]
    ended = [r for r in by_type(records, "watchdog_stall_end") if r["_boot"] == b["_boot"]]
    later = [r for r in by_type(records, "hello") if r["_boot"] > b["_boot"] and r["seq"] == 0]
    res = {"stale_limit_ms": b.get("stale_limit_ms"), "timeout_s": b.get("timeout_s"),
           "reset_reason_after": later[0].get("reset_reason") if later else None}
    if ended:
        res["status"] = "FAIL"
        res["note"] = "the stall ended without a reset"
    elif not later:
        res["status"] = "INCOMPLETE"
        res["note"] = "no boot after the stall in this log (keep logging across the reset)"
    else:
        res["status"] = "PASS" if later[0].get("reset_reason") == "task_wdt" else "FAIL"
    return res


def eval_device_status(records) -> dict:
    """device_status records (contract auralis.device_status v1): count, final states and the actuator invariant
    (never commanded by the diagnostic build). Full contract validation: tools/telemetry_contract.py."""
    ds = [r["ds"] for r in by_type(records, "device_status")]
    if not ds:
        return {"status": "NOT RUN"}
    bad = [d["seq"] for d in ds if d.get("build") == "diagnostic" and d.get("alert", {}).get("actuator_commanded")]
    states = sorted({d.get("reliability", {}).get("state") for d in ds} - {None})
    return {"status": "FAIL" if bad else "PASS", "records": len(ds), "states_seen": states,
            "diagnostic_actuator_commanded": bad,
            "last": {"reliability": ds[-1].get("reliability", {}).get("state"), "alert": ds[-1].get("alert", {}).get("state"),
                     "faults": ds[-1].get("reliability", {}).get("faults")}}


# ---------------------------------------------------------------- the whole log
def evaluate(lines, reference: dict, manifest: dict = None, resistor_tolerance=None) -> dict:
    recs, st = parse_lines(lines)
    hellos = by_type(recs, "hello")
    h = hellos[-1] if hellos else None
    ident = {"status": "NOT RUN"}
    platform_ok, device_log, unknown = False, False, True
    if h is not None:
        problems = []
        if h["schema"] != SCHEMA or h["version"] != VERSION:
            problems.append(f"incompatible schema {h['schema']} v{h['version']}")
        if h["model_digest"] != reference["model_digest"]:
            problems.append(f"model digest {h['model_digest']} != frozen model {reference['model_digest']}")
        if h["reference_digest"] != reference["digest"]:
            problems.append(f"reference vectors {h['reference_digest']} != {reference['digest']}")
        src = h["source_digest"]
        if manifest is not None and src != manifest.get("source_digest32"):
            problems.append(f"firmware source digest {src} != manifest {manifest.get('source_digest32')}")
        if len({(x["model_digest"], x["source_digest"], x["reference_digest"], x["board"]) for x in hellos}) > 1:
            problems.append("several firmware identities in one log")
        app = {"status": "not checked"}
        if manifest is not None and h["platform"] == "esp32":
            want_board = (manifest.get("board") or {}).get("id")
            if want_board is None:
                problems.append("manifest names no board (rebuild with the current firmware_build.py)")
            elif h["board"] != want_board:
                problems.append(f"firmware board {h['board']} != manifest board {want_board}")
            build = manifest.get("builds", {}).get(h["build"])
            if build is None:
                problems.append(f"build '{h['build']}' not in the manifest")
            else:
                idr = first(recs, "identity")
                bins = {a.get("md5") for a in build.get("artifacts", []) if a.get("file", "").endswith(".bin")}
                if idr is None or not idr.get("app_md5"):
                    app = {"status": "not reported"}
                else:   # informational: the running image's MD5 as computed by the Arduino core (ESP.getSketchMD5)
                    app = {"status": "match" if idr["app_md5"] in bins else "differs", "device": idr["app_md5"],
                           "manifest": sorted(b for b in bins if b)}
        unknown = src == "00000000" or manifest is None
        device_log = h["platform"] == "esp32" and h["timer"] != "synthetic"
        platform_ok = device_log and not problems and not unknown   # device evidence needs a verified identity
        ident = {"status": "FAIL" if problems else ("INCOMPLETE" if unknown else "PASS"), "problems": problems,
                 "platform": h["platform"], "board": h["board"], "build": h["build"],
                 "firmware_version": h.get("firmware_version"),
                 "source_digest": src, "model_digest": h["model_digest"], "reference_digest": h["reference_digest"],
                 "timer": h["timer"], "cpu_mhz": h.get("cpu_mhz"), "reset_reasons": [x.get("reset_reason") for x in hellos
                                                                                     if x["seq"] == 0],
                 "app_image": app,
                 "note": "source identity unknown: build with firmware_build.py and pass --manifest" if unknown else ""}
    compatible = ident.get("status") in ("PASS", "INCOMPLETE")
    thr = reference["logit_threshold"]
    res = {"schema": "auralis.device-evidence-summary", "version": 1, "log": st, "identity": ident,
           "evidence_class": ("DEVICE" if platform_ok else
                              "DEVICE (firmware identity unverified)" if device_log and unknown and not ident.get("problems")
                              else "HOST (not device evidence)" if h and h["platform"] == "host" else "UNVERIFIED"),
           "tests": {}}
    if compatible:
        dev = extract_e2e(recs)
        res["tests"] = {
            "model_parity": eval_model_parity(recs, reference),
            "gate_cases": eval_gate_cases(recs, reference),
            "alert_seqs": eval_alert_seqs(recs, reference),
            "cal_cases": eval_cal_cases(recs, reference),
            "e2e": compare_e2e(dev, reference["e2e_host_golden"], reference["scenarios"][:reference["n_e2e"]],
                               reference["tolerances"], thr),
            "benchmarks": eval_benchmarks(recs, platform_ok, "firmware identity unverified: build with firmware_build.py "
                                          "and pass --manifest" if device_log else
                                          "host or synthetic timer: not a device measurement"),
            "sensors": eval_sensors(recs, resistor_tolerance),
            "faults": eval_faults(recs),
            "soak": eval_soak(recs, st["boots"]),
            "watchdog_stall": eval_watchdog_stall(recs),
            "device_status": eval_device_status(recs),
        }
        res["tests"]["e2e"]["simulated_recovery"] = recovery_durations(dev, reference["scenarios"])
        params = (manifest or {}).get("model", {}).get("parameters", {}).get("total_bytes")
        res["tests"]["model_size"] = ({"status": "NOT RUN", "note": "pass --manifest"} if params is None else
                                      {"status": "PASS" if params < TARGETS["model_parameter_bytes_max"] else "FAIL",
                                       "parameter_bytes": params, "target_bytes": TARGETS["model_parameter_bytes_max"],
                                       "note": "frozen model constants only; firmware flash use is in the manifest"})
        wd = by_type(recs, "watchdog")
        res["watchdog"] = {k: v for k, v in wd[-1].items() if k not in ("seq", "type", "_boot")} if wd else None
        res["device_errors"] = [r.get("error") for r in by_type(recs, "error")]
        mem = by_type(recs, "memory")
        res["memory"] = [{k: v for k, v in m.items() if k not in ("seq", "type", "_boot")} for m in mem]
    res["log_integrity"] = "PASS" if not (st["malformed"] or st["crc_errors"] or st["missing"] or st["out_of_order"]
                                          or st["schema_errors"]) else "FAIL"
    return res


def _fmt(v, nd=4):
    return "-" if v is None else (f"{v:.{nd}g}" if isinstance(v, float) else str(v))


def render_report(s: dict) -> str:
    L = ["# AURALIS device evidence report", "",
         f"Evidence class: **{s['evidence_class']}**. Statuses are recomputed from the recorded values; NOT RUN means no "
         "record exists, INCOMPLETE means records or identity are missing. Nothing is estimated or filled in.", "",
         "The CRC-32 per record detects corrupted or truncated lines, and the digests check that the log matches this "
         "build manifest. Neither proves which physical device produced the log: that rests on the operator's record "
         "of the test (results template).", "",
         "## Log integrity", ""]
    lg = s["log"]
    L.append(f"{lg['records']} records, {lg['human_lines']} human-readable lines, boots {lg['boots']}, malformed "
             f"{lg['malformed']}, CRC errors {lg['crc_errors']}, missing {lg['missing']}, duplicates {lg['duplicates']}, "
             f"out of order {lg['out_of_order']}, schema errors {lg['schema_errors']}: **{s['log_integrity']}**")
    L += ["", "## Identity", ""]
    for k, v in s["identity"].items():
        L.append(f"- {k}: {v}")
    t = s.get("tests", {})
    if t:
        L += ["", "## Verification", "", "| test | status | n / expected | notes |", "|---|---|---|---|"]
        for k in ("model_parity", "gate_cases", "alert_seqs", "cal_cases"):
            r = t[k]
            note = ""
            if k == "model_parity":
                note = f"max abs logit diff {_fmt(r['max_abs_logit_diff'])}; threshold-ambiguous {len(r['threshold_ambiguous'])}"
            if r["failures"]:
                note += f"; failing {r['failures'][:8]}"
            L.append(f"| {k} | {r['status']} | {r['n']} / {r['expected']} | {note} |")
        e = t["e2e"]
        L.append(f"| e2e | {e['status']} | {sum(p['windows'] for p in e['scenarios'])} windows | "
                 f"threshold-ambiguous windows {e['threshold_ambiguous_windows']} |")
        L += ["", "| scenario | status | windows | max abs hr / slope / z |", "|---|---|---|---|"]
        for p in e["scenarios"]:
            m = p["max_abs"]
            L.append(f"| {p['scenario']} | {p['status']} | {p['windows']} / {p['expected']} | "
                     f"{_fmt(m['hr'])} / {_fmt(m['slope'])} / {_fmt(m['z'])} |")
        b = t["benchmarks"]
        L += ["", f"## Latency benchmarks ({b['status']})", "",
              "| benchmark | n | p50 | p95 | p99 | max | unit | boundary |", "|---|---|---|---|---|---|---|---|"]
        for name, r in b["benchmarks"].items():
            u = r.get("us") or r.get("cycles") or {}
            unit = "us" if "us" in r else r.get("unit")
            L.append(f"| {name} | {r['n']} | {_fmt(u.get('p50'))} | {_fmt(u.get('p95'))} | {_fmt(u.get('p99'))} | "
                     f"{_fmt(u.get('max'))} | {unit} | {r.get('boundary')} |")
        L += ["", f"Cycle-counter check against esp_timer: {b['timer_check']}", "",
              "Targets (proposed engineering targets):", ""]
        for k, v in b["targets"].items():
            L.append(f"- {k}: {v}")
        L += ["", "## Sensors, faults, continuous operation", ""]
        for k, v in t["sensors"].items():
            L.append(f"- {k}: **{v['status']}** " + json.dumps({a: c for a, c in v.items() if a != 'status'})[:600])
        L.append(f"- physical fault tests: **{t['faults']['status']}**")
        L.append(f"- continuous operation: **{t['soak']['status']}** " +
                 json.dumps({a: c for a, c in t['soak'].items() if a != 'status'}))
        for k in ("watchdog_stall", "device_status"):
            if k in t:
                L.append(f"- {k.replace('_', ' ')}: **{t[k]['status']}** " +
                         json.dumps({a: c for a, c in t[k].items() if a != 'status'})[:600])
        L += ["", "## Runtime memory and watchdog (as reported by the device)", ""]
        for m in s.get("memory", []):
            L.append(f"- memory ({m.get('when')}): free heap {m.get('free_heap')} B, minimum free heap "
                     f"{m.get('min_free_heap')} B, largest block {m.get('largest_free_block')} B, loop-task stack "
                     f"high-water mark {m.get('stack_hwm_bytes')} B unused of {m.get('loop_stack_bytes')} B")
        L.append(f"- watchdog: {json.dumps(s.get('watchdog')) if s.get('watchdog') else 'NOT RUN'}")
        if s.get("device_errors"):
            L.append(f"- device error records: {s['device_errors']}")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", type=Path)
    ap.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--out-dir", type=Path)
    ap.add_argument("--eda-rel-tolerance", type=float, default=None,
                    help="relative conductance error accepted in the resistor bench (only once the circuit is confirmed)")
    a = ap.parse_args(argv)
    ref = json.loads(a.reference.read_text(encoding="utf-8"))
    man = json.loads(a.manifest.read_text(encoding="utf-8")) if a.manifest else None
    lines = a.log.read_text(encoding="utf-8", errors="replace").splitlines()
    s = evaluate(lines, ref, man, a.eda_rel_tolerance)
    out = a.out_dir or a.log.parent
    out.mkdir(parents=True, exist_ok=True)
    (out / "device_evidence_summary.json").write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8", newline="\n")
    (out / "device_evidence_report.md").write_text(render_report(s), encoding="utf-8", newline="\n")
    print(render_report(s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
