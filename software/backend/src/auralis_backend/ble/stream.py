"""DATA-notification stream adapter built from the reference client's own primitives.

``auralis_ble.session.ClientSession`` returns decoded records only. The gateway also needs each message's header
and raw bytes (to assess an in-stream DEVICE_INFO and to derive record keys) and every rejection individually (to
apply its error budget). ``GatewayStream`` therefore composes the same primitives ClientSession uses - the
client's ``Reassembler``, ``parse_message`` and ``decode`` - and applies the same sequence-gap rule. It decodes
nothing itself. tests/test_ble_stream.py proves it yields the same records and the same gap and error counts as
ClientSession on the golden vectors under loss, duplication and reordering.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from auralis_ble import protocol as P


@dataclass(frozen=True)
class StreamMessage:
    """A complete message that passed framing, CRC, major-version and body decoding."""

    transport_seq: int
    message: P.Message
    raw: bytes
    data: dict[str, object]


@dataclass(frozen=True)
class StreamError:
    """A fragment or message the client primitives rejected. ``kind`` is a protocol status name
    (``P.STATUS_NAMES``) or ``unknown_type``."""

    kind: str
    detail: str
    message_type: int | None = None


@dataclass
class StreamOutput:
    messages: list[StreamMessage] = field(default_factory=list)
    errors: list[StreamError] = field(default_factory=list)
    messages_missed: int = 0


@dataclass
class StreamCounters:
    fragments: int = 0
    messages: int = 0
    decode_errors: int = 0
    unknown_types: int = 0
    sequence_gaps: int = 0
    messages_missed: int = 0


class GatewayStream:
    """One per connection. Feed it every DATA notification value with the gateway's monotonic time in ms."""

    def __init__(self) -> None:
        self.reasm = P.Reassembler()
        self.counters = StreamCounters()
        self.last_seq: int | None = None

    def tick(self, now_ms: int) -> bool:
        """Expire a stalled partial message (counted as a reassembly timeout)."""
        return bool(self.reasm.tick(now_ms))

    def push(self, value: bytes, now_ms: int) -> StreamOutput:
        out = StreamOutput()
        self.counters.fragments += 1
        try:
            m = self.reasm.push(bytes(value), now_ms)
        except P.ProtocolError as e:
            out.errors.append(StreamError(e.kind, str(e)))
            return out
        if m is None:
            return out
        seq = struct.unpack("<H", bytes(value[:2]))[0]
        try:
            msg = P.parse_message(m)
        except P.ProtocolError as e:
            self.counters.decode_errors += 1
            out.errors.append(StreamError(e.kind, str(e)))
            out.messages_missed += self._note_seq(seq, None)
            return out
        try:
            data = P.decode(msg)
        except P.ProtocolError as e:
            if e.kind == "unknown_type":
                self.counters.unknown_types += 1
            else:
                self.counters.decode_errors += 1
            out.errors.append(StreamError(e.kind, str(e), msg.type))
            out.messages_missed += self._note_seq(seq, None)
            return out
        out.messages_missed += self._note_seq(seq, msg.type)
        self.counters.messages += 1
        out.messages.append(StreamMessage(seq, msg, bytes(m), data))
        return out

    def _note_seq(self, seq: int, msg_type: int | None) -> int:
        """ClientSession._note_seq: SESSION_START restarts the transport sequence; otherwise count the gap."""
        if msg_type == P.T_SESSION_START:
            self.last_seq = seq
            return 0
        gap = 0
        if self.last_seq is not None:
            gap = (seq - self.last_seq - 1) & 0xFFFF
            if gap:
                self.counters.sequence_gaps += 1
                self.counters.messages_missed += gap
        self.last_seq = seq
        return gap

    def reset(self) -> None:
        """Discard any partial message (disconnect)."""
        self.reasm.reset()
        self.last_seq = None
