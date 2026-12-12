"""GatewayStream is the reference client's receive path, not a second decoder: same records, same counts."""

from __future__ import annotations

from auralis_ble import protocol as P
from auralis_ble.session import ClientSession
from hypothesis import given, settings
from hypothesis import strategies as st

import _wire as W
from auralis_backend.ble.stream import GatewayStream

#: Every golden message, including the four that must be rejected (unknown type, major 2, short body, bad CRC).
MESSAGES = [bytes.fromhex(v["hex"]) for v in W.load_vectors().values()]


def run_both(frames: list[tuple[bytes, int]]) -> tuple[ClientSession, GatewayStream, list, list]:
    client, stream = ClientSession(), GatewayStream()
    client_records, stream_records = [], []
    for value, now in frames:
        client_records += client.on_notification(value, now)
        out = stream.push(value, now)
        stream_records += [
            {
                "type": m.message.type_name,
                "t_ms": m.message.t_ms,
                "flags": m.message.flags,
                "seq": m.transport_seq,
                "data": m.data,
            }
            for m in out.messages
        ]
    return client, stream, client_records, stream_records


def assert_equivalent(frames: list[tuple[bytes, int]]) -> None:
    client, stream, crec, srec = run_both(frames)
    assert [{k: r[k] for k in ("type", "t_ms", "flags", "seq", "data")} for r in crec] == srec
    s, c = client.stats, stream.counters
    assert (s.fragments, s.messages, s.decode_errors, s.unknown_types, s.sequence_gaps, s.messages_missed) == (
        c.fragments,
        c.messages,
        c.decode_errors,
        c.unknown_types,
        c.sequence_gaps,
        c.messages_missed,
    )
    assert client.reasm.errors == stream.reasm.errors
    assert client.reasm.duplicates == stream.reasm.duplicates


def framed(messages: list[bytes], mtu: int = 23, start_seq: int = 0) -> list[bytes]:
    out: list[bytes] = []
    for i, m in enumerate(messages):
        out += P.build_fragments(m, (start_seq + i) & 0xFFFF, mtu)
    return out


def test_clean_stream_of_every_golden_message():
    frames = [(f, i) for i, f in enumerate(framed(MESSAGES))]
    assert_equivalent(frames)
    _, stream, _, srec = run_both(frames)
    assert len(srec) == len(MESSAGES) - 4
    assert stream.counters.decode_errors == 3  # major 2, short body, CRC
    assert stream.counters.unknown_types == 1


@settings(max_examples=300, deadline=None)
@given(
    mtu=st.sampled_from([23, 27, 64, 185, 247]),
    order=st.permutations(range(len(MESSAGES))),
    ops=st.lists(st.tuples(st.sampled_from(["drop", "dup", "swap", "pause"]), st.integers(0, 10_000)), max_size=12),
    start=st.integers(0, 0xFFFF),
)
def test_property_equivalent_under_loss_duplication_and_reordering(mtu, order, ops, start):
    frags = framed([MESSAGES[i] for i in order], mtu, start)
    times = list(range(0, 10 * len(frags), 10))
    for op, pos in ops:
        if not frags:
            break
        i = pos % len(frags)
        if op == "drop":
            del frags[i]
            del times[i]
        elif op == "dup":
            frags.insert(i, frags[i])
            times.insert(i, times[i])
        elif op == "swap" and i + 1 < len(frags):
            frags[i], frags[i + 1] = frags[i + 1], frags[i]
        elif op == "pause":
            times[i:] = [t + P.REASM_TIMEOUT_MS for t in times[i:]]
    assert_equivalent(list(zip(frags, times, strict=True)))


@settings(max_examples=200, deadline=None)
@given(values=st.lists(st.binary(max_size=40), max_size=30))
def test_property_equivalent_on_arbitrary_notifications(values):
    assert_equivalent([(v, i * 5) for i, v in enumerate(values)])


def test_reset_discards_partial_message_and_sequence():
    stream = GatewayStream()
    frags = P.build_fragments(MESSAGES[0], 5, 23)
    stream.push(frags[0], 0)
    stream.reset()
    out = stream.push(frags[1], 1)
    assert out.messages == []
    assert [e.kind for e in out.errors] == ["out_of_order"]
    assert stream.last_seq is None


def test_tick_expires_a_stalled_message():
    stream = GatewayStream()
    stream.push(P.build_fragments(MESSAGES[0], 0, 23)[0], 0)
    assert not stream.tick(P.REASM_TIMEOUT_MS - 1)
    assert stream.tick(P.REASM_TIMEOUT_MS)
    assert stream.reasm.errors["timeout"] == 1
