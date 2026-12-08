"""Client-side session handling: reassembly, decoding, sequence-gap and data-gap accounting, command tracking.

Transport independent: feed it the value of every DATA notification (bytes) with the host's monotonic time.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from . import protocol as P


@dataclass
class PendingCommand:
    request_id: int
    cmd: int
    sent_ms: int


@dataclass
class SessionStats:
    fragments: int = 0
    messages: int = 0
    decode_errors: int = 0
    unknown_types: int = 0
    sequence_gaps: int = 0
    messages_missed: int = 0
    sessions: int = 0
    command_timeouts: int = 0
    errors: dict = field(default_factory=dict)


class ClientSession:
    """Turns DATA notifications into decoded records.

    Each returned record is a dict {"type", "t_ms", "flags", "synthetic", "snapshot", "seq", "data"} where data is
    the decoded body (and, for inference / device_status, "canonical" holds the serial-record equivalent).
    Records flagged synthetic come from generated test data and are never measurements."""

    COMMAND_TIMEOUT_MS = 3000

    def __init__(self):
        self.reasm = P.Reassembler()
        self.stats = SessionStats()
        self.last_seq = None
        self.session = None
        self.latest = {}
        self.pending = {}
        self.next_request_id = 1
        self.status_seq = 0

    # ---- receive
    def on_notification(self, value: bytes, now_ms: int) -> list:
        self.stats.fragments += 1
        out = []
        try:
            m = self.reasm.push(bytes(value), now_ms)
        except P.ProtocolError as e:
            self.stats.errors[e.kind] = self.stats.errors.get(e.kind, 0) + 1
            return out
        if m is None:
            return out
        seq = struct.unpack("<H", bytes(value[:2]))[0]
        try:
            msg = P.parse_message(m)
            data = P.decode(msg)
        except P.ProtocolError as e:
            if e.kind == "unknown_type":
                self.stats.unknown_types += 1        # a newer minor version's type: skipped, not an error
            else:
                self.stats.decode_errors += 1
                self.stats.errors[e.kind] = self.stats.errors.get(e.kind, 0) + 1
            self._note_seq(seq, msg_type=None)
            return out
        self._note_seq(seq, msg.type)
        self.stats.messages += 1
        rec = {"type": msg.type_name, "t_ms": msg.t_ms, "flags": msg.flags, "synthetic": msg.synthetic,
               "snapshot": msg.snapshot, "seq": seq, "data": data}
        if msg.type == P.T_INFERENCE:
            rec["canonical"] = P.to_telemetry(msg, data)
        elif msg.type == P.T_DEVICE_STATUS:
            self.status_seq += 1
            rec["canonical"] = P.to_device_status(msg, data, self.status_seq)
        elif msg.type == P.T_SESSION_START:
            self.session = data
            self.stats.sessions += 1
        elif msg.type == P.T_CMD_RESPONSE:
            self.pending.pop(data["request_id"], None)
        self.latest[msg.type_name] = rec
        out.append(rec)
        return out

    def _note_seq(self, seq: int, msg_type):
        if msg_type == P.T_SESSION_START:            # every session restarts the transport sequence at 0
            self.last_seq = seq
            return
        if self.last_seq is not None:
            gap = (seq - self.last_seq - 1) & 0xFFFF
            if gap:
                self.stats.sequence_gaps += 1
                self.stats.messages_missed += gap
        self.last_seq = seq

    def on_disconnect(self):
        self.reasm.reset()
        self.last_seq = None
        self.pending.clear()

    # ---- commands
    def make_command(self, cmd, now_ms: int, att_mtu: int = P.ATT_MTU_MIN) -> list:
        """Fragments of one command (cmd: code or name). Only read-only queries are useful on current hardware:
        state-changing commands are refused by the firmware unless built with AURALIS_BLE_STATE_COMMANDS=1 and
        the link is MITM-authenticated, and prohibited commands are always refused."""
        code = P.COMMAND_CODES[cmd] if isinstance(cmd, str) else int(cmd)
        rid = self.next_request_id
        self.next_request_id = (self.next_request_id % 0xFFFE) + 1          # 0xFFFF is reserved (untrusted id)
        self.pending[rid] = PendingCommand(rid, code, now_ms)
        return P.build_fragments(P.build_command(code, rid, now_ms), seq=rid, att_mtu=att_mtu)

    def expire_commands(self, now_ms: int) -> list:
        gone = [p for p in self.pending.values() if now_ms - p.sent_ms >= self.COMMAND_TIMEOUT_MS]
        for p in gone:
            del self.pending[p.request_id]
            self.stats.command_timeouts += 1
        return gone
