"""Simulated transport: replays C-encoded golden messages as DATA notifications (no radio, no device).

Every message it produces is flagged SYNTHETIC by the C generator; nothing here is a measurement. It exists to
exercise the client path (fragmentation at a chosen MTU, loss / duplication / reordering injection, reconnects)
without hardware.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from . import protocol as P

DEFAULT_VECTORS = Path(__file__).resolve().parents[3] / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1.json"


def load_vectors(path: Path = DEFAULT_VECTORS) -> list:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return doc["vectors"]


class SimulatedLink:
    """Yields the notification values of a stream of messages, fragmented for att_mtu, with optional faults."""

    def __init__(self, messages, att_mtu: int = P.ATT_MTU_MIN, seed: int = 1, drop: float = 0.0,
                 duplicate: float = 0.0, swap: float = 0.0):
        self.messages, self.att_mtu = list(messages), att_mtu
        self.rng = random.Random(seed)
        self.drop, self.duplicate, self.swap = drop, duplicate, swap
        self.injected = {"dropped": 0, "duplicated": 0, "swapped": 0}

    def notifications(self):
        seq = 0
        for m in self.messages:
            frags = P.build_fragments(m, seq, self.att_mtu)
            seq = (seq + 1) & 0xFFFF
            out = []
            for f in frags:
                if self.rng.random() < self.drop:
                    self.injected["dropped"] += 1
                    continue
                out.append(f)
                if self.rng.random() < self.duplicate:
                    self.injected["duplicated"] += 1
                    out.append(f)
            if len(out) > 1 and self.rng.random() < self.swap:
                k = self.rng.randrange(len(out) - 1)
                out[k], out[k + 1] = out[k + 1], out[k]
                self.injected["swapped"] += 1
            yield from out


def session_stream(vectors) -> list:
    """Message bytes of the valid device -> client vectors in a plausible session order."""
    order = ("session_start_after_gap", "device_info", "comm_diag_active", "status_calibrating", "inference_valid",
             "inference_withheld", "event_alert_activated", "status_power_interlock", "event_faults_power_interlock",
             "response_ok")
    by = {v["name"]: bytes.fromhex(v["hex"]) for v in vectors}
    return [by[n] for n in order if n in by]
