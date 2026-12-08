"""Checks a golden vector (firmware/esp32/verification/ble_protocol_vectors_v1.json) against this decoder.

A vector is {"name", "hex", "expect"}. `expect` lists field values the decoded message must have:
  * "type": message type code; "error": the ProtocolError kind the message must raise;
  * "<key>_include": the list field <key> must contain the value;
  * "synthetic", "message_bytes", "fragments_at_mtu_23": properties of the message itself;
  * "cmd_recalibrate": whether the capability bit "cmd_recalibrate" is set;
  * any other key: a field of the decoded body, found by name (shallowest match first) or via ALIASES.
Floats compare as float32 values; null means the field is null.
"""
from __future__ import annotations

from collections import deque

from . import protocol as P

ALIASES = {
    "reliability_state": ("reliability", "state"), "calibration_valid": ("calibration", "valid"),
    "ppg_status": ("sensors", "ppg", "status"), "alert_state": ("alert", "state"),
    "reset_reason": ("reset", "reason"), "latched": ("reset", "latched"),
    "faults": ("reliability", "faults"), "inhibit": ("alert", "inhibit"),
}


def _leaves(d: dict) -> dict:
    """key -> value of every field, shallowest first (a deeper field never hides a shallower one)."""
    out, q = {}, deque([d])
    while q:
        cur = q.popleft()
        for k, v in cur.items():
            out.setdefault(k, v)
            if isinstance(v, dict):
                q.append(v)
    return out


def _get(data: dict, leaves: dict, key: str):
    if key in ALIASES and isinstance(data.get(ALIASES[key][0]), dict):
        v = data
        for p in ALIASES[key]:
            v = v[p]
        return True, v
    if key in leaves:
        return True, leaves[key]
    return False, None


def _same(want, got) -> bool:
    if want is None or got is None:
        return want is got
    if isinstance(want, bool) or isinstance(got, bool):
        return want is got
    if isinstance(want, float) or isinstance(got, float):
        return P.f32_value(float(want)) == P.f32_value(float(got))
    return want == got


def check_vector(vec: dict) -> list:
    raw, exp, problems = bytes.fromhex(vec["hex"]), vec["expect"], []
    try:
        m = P.parse_message(raw)
        data = P.decode(m)
    except P.ProtocolError as e:
        if exp.get("error") != e.kind:
            problems.append(f"raised {e.kind!r}, expected {exp.get('error')!r}")
        return problems
    if "error" in exp:
        return [f"decoded, expected error {exp['error']!r}"]
    leaves = _leaves(data)
    for key, want in exp.items():
        if key == "type":
            ok, got = True, m.type
        elif key == "synthetic":
            ok, got = True, m.synthetic
        elif key == "message_bytes":
            ok, got = True, len(raw)
        elif key == "fragments_at_mtu_23":
            ok, got = True, P.frag_count(len(raw), 23)
        elif key == "cmd_recalibrate":
            ok, got = True, "cmd_recalibrate" in data.get("capabilities", [])
        elif key == "seq" and "tm_seq" in data:
            ok, got = True, data["tm_seq"]
        elif key.endswith("_include"):
            ok, lst = _get(data, leaves, key[:-len("_include")])
            if not ok or not isinstance(lst, list) or want not in lst:
                problems.append(f"{key}: {want!r} not in {lst!r}")
            continue
        else:
            ok, got = _get(data, leaves, key)
        if not ok:
            problems.append(f"{key}: field missing")
        elif not _same(want, got):
            problems.append(f"{key}: got {got!r}, expected {want!r}")
    return problems
