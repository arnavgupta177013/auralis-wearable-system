"""The internal change feed (sync/feed.py) over the encrypted store: incremental and resumable reads, stable pages
under concurrent ingestion, tamper-evident scoped cursors, expiry (TTL, deletion, epoch), tombstones, origin
isolation, consumer checkpoints and bounds."""

from __future__ import annotations

import base64
import struct
from datetime import UTC, datetime, timedelta

import pytest

from _store import Session, batch, device, make_store
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.store import TelemetryStore, write_checkpoint
from auralis_backend.sync.feed import (
    CURSOR_EXPIRED,
    CURSOR_INVALID,
    MAX_LIMIT,
    ChangeFeedReader,
    CursorError,
    FeedScope,
)

SIM = FeedScope(frozenset({DataOrigin.SIMULATED}))
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class Now:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "s")
    yield s
    s.close()


def fill(store: TelemetryStore, windows: int, peer: str = "peer-synthetic-01") -> Session:
    s = Session(device(store, peer))
    store.write_batch(batch(s.start(), s.windows(windows)))
    return s


def read_all(feed: ChangeFeedReader, cursor: str, scope: FeedScope, limit: int) -> tuple[list[int], str]:
    seqs: list[int] = []
    while True:
        page = feed.read(cursor, scope, limit=limit)
        seqs += [c.change_seq for c in page.changes]
        cursor = page.next_cursor
        if not page.has_more:
            return seqs, cursor


def expect(code: str, fn, *args, **kw) -> None:
    with pytest.raises(CursorError) as e:
        fn(*args, **kw)
    assert e.value.code == code


def test_pages_cover_every_change_once_in_commit_order(store):
    fill(store, 9)
    feed = ChangeFeedReader(store)
    seqs, _ = read_all(feed, feed.start(SIM), SIM, limit=4)
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs))
    assert len(seqs) == 1 + 1 + 9  # the session, SESSION_START and nine windows
    assert seqs[-1] == store.reader().max_change_seq()


def test_a_page_carries_what_a_consumer_needs(store):
    fill(store, 2)
    feed = ChangeFeedReader(store, utc_now=Now())
    page = feed.read(feed.start(SIM), SIM)
    assert [c.kind for c in page.changes] == ["session", "record", "record", "record"]
    assert {c.origin for c in page.changes} == {"simulated"}
    assert page.cursor_expires_at == T0 + timedelta(days=30)
    assert page.high_watermark == store.reader().max_change_seq()
    assert len(page.next_cursor) <= 128


def test_the_cursor_resumes_where_it_stopped(store):
    s = fill(store, 3)
    feed = ChangeFeedReader(store)
    first, cursor = read_all(feed, feed.start(SIM), SIM, limit=2)
    store.write_batch(batch(s.windows(2)))
    second, cursor = read_all(feed, cursor, SIM, limit=2)
    assert len(second) == 2
    assert min(second) > max(first)
    assert feed.read(cursor, SIM).changes == []  # nothing new: an empty page, the cursor stays usable


def test_pages_are_stable_under_concurrent_ingestion(store):
    """A traversal is bounded by the watermark of its first page: changes committed during it are read by the
    next traversal, never shifted into or out of the current one."""
    s = fill(store, 6)
    feed = ChangeFeedReader(store)
    page = feed.read(feed.start(SIM), SIM, limit=3)
    hw = page.high_watermark
    store.write_batch(batch(s.windows(4)))  # committed mid-traversal
    rest, cursor = read_all(feed, page.next_cursor, SIM, limit=3)
    first = [c.change_seq for c in page.changes] + rest
    assert max(first) == hw
    later, _ = read_all(feed, cursor, SIM, limit=3)
    assert len(later) == 4
    assert min(later) > hw


def test_replaying_a_cursor_returns_the_same_page(store):
    fill(store, 5)
    feed = ChangeFeedReader(store)
    cursor = feed.start(SIM)
    a = feed.read(cursor, SIM, limit=3)
    b = feed.read(cursor, SIM, limit=3)
    assert [c.change_seq for c in a.changes] == [c.change_seq for c in b.changes]


def test_every_altered_byte_is_detected(store):
    fill(store, 1)
    feed = ChangeFeedReader(store)
    raw = bytearray(base64.urlsafe_b64decode(feed.start(SIM) + "=="))
    for i in range(len(raw)):
        bad = bytearray(raw)
        bad[i] ^= 0x01
        cursor = base64.urlsafe_b64encode(bytes(bad)).rstrip(b"=").decode()
        expect(CURSOR_INVALID, feed.read, cursor, SIM)


def test_a_forged_cursor_with_another_key_is_refused(tmp_path, store):
    fill(store, 1)
    other = make_store(tmp_path / "other")
    try:
        forged = ChangeFeedReader(other).start(SIM)
    finally:
        other.close()
    expect(CURSOR_INVALID, ChangeFeedReader(store).read, forged, SIM)


@pytest.mark.parametrize(
    "cursor",
    ["", "short", "x" * 129, "!!!!!!!!!!!!!!!!!!!!", base64.urlsafe_b64encode(b"\x01" * 40).decode().rstrip("=")],
)
def test_malformed_cursors_are_refused(store, cursor):
    expect(CURSOR_INVALID, ChangeFeedReader(store).read, cursor, SIM)


def test_an_unknown_cursor_version_is_refused(store):
    feed = ChangeFeedReader(store)
    body = struct.pack("<BIQQQQ16s", 2, 1, 0, 0, 0, 2**40, SIM.digest())
    cursor = base64.urlsafe_b64encode(body + feed._mac(body)).rstrip(b"=").decode()
    expect(CURSOR_INVALID, feed.read, cursor, SIM)


def test_a_cursor_is_bound_to_its_scope(store):
    s = fill(store, 1)
    feed = ChangeFeedReader(store)
    cursor = feed.start(SIM)
    for other in (
        FeedScope(frozenset({DataOrigin.DEVICE_LIVE})),
        FeedScope(frozenset({DataOrigin.SIMULATED, DataOrigin.DEVICE_SYNTHETIC})),
        FeedScope(frozenset({DataOrigin.SIMULATED}), s.ref.device_id),
    ):
        expect(CURSOR_INVALID, feed.read, cursor, other)


def test_a_scope_names_its_origins():
    with pytest.raises(ValueError, match="origin"):
        FeedScope(frozenset())


def test_origins_never_mix(store):
    """Simulated, device-synthetic and (would-be) live data are read only by a scope naming that origin."""
    fill(store, 3)
    physical = Session(store.ensure_device(TransportKind.PHYSICAL_BLE, "peer-physical").ref)
    store.write_batch(batch(physical.start(), physical.windows(2)))
    feed = ChangeFeedReader(store)
    syn = FeedScope(frozenset({DataOrigin.DEVICE_SYNTHETIC}))
    live = FeedScope(frozenset({DataOrigin.DEVICE_LIVE}))
    both = FeedScope(frozenset({DataOrigin.SIMULATED, DataOrigin.DEVICE_SYNTHETIC}))
    by_scope = {
        name: {c.origin for c in feed.read(feed.start(scope), scope, limit=MAX_LIMIT).changes}
        for name, scope in (("sim", SIM), ("syn", syn), ("live", live), ("both", both))
    }
    assert by_scope == {
        "sim": {"simulated"},
        "syn": {"device_synthetic"},
        "live": set(),
        "both": {"simulated", "device_synthetic"},
    }


def test_a_device_scope_reads_one_device(store):
    a = fill(store, 2, "peer-a")
    fill(store, 3, "peer-b")
    feed = ChangeFeedReader(store)
    scope = FeedScope(frozenset({DataOrigin.SIMULATED}), a.ref.device_id)
    changes = feed.read(feed.start(scope), scope, limit=MAX_LIMIT).changes
    assert len(changes) == 1 + 3
    assert {c.device_id for c in changes} == {a.ref.device_id}


def test_cursors_expire_after_their_lifetime(store):
    fill(store, 1)
    now = Now()
    feed = ChangeFeedReader(store, ttl=timedelta(hours=1), utc_now=now)
    cursor = feed.start(SIM)
    now.t = T0 + timedelta(minutes=59)
    page = feed.read(cursor, SIM)  # reading renews the lifetime of the next cursor
    now.t = T0 + timedelta(minutes=61)
    expect(CURSOR_EXPIRED, feed.read, cursor, SIM)
    assert feed.read(page.next_cursor, SIM).changes == []


def test_deleting_changes_ahead_of_a_cursor_expires_it(store):
    s = fill(store, 3)
    store.write_batch(batch(s.stop()))
    feed = ChangeFeedReader(store)
    behind = feed.start(SIM)
    _, caught_up = read_all(feed, feed.start(SIM), SIM, limit=50)
    sid = store.reader().sessions(device_id=s.ref.device_id, origins=frozenset({DataOrigin.SIMULATED}))[0]["session_id"]
    with pytest.raises(ValueError, match="reason"):
        store.delete_sessions([sid], reason="unlisted")
    assert store.delete_sessions([sid], reason="deletion_request") == {
        "sessions": 1,
        "records": 4,
        "gaps": 0,
        "annotations": 0,
    }
    expect(CURSOR_EXPIRED, feed.read, behind, SIM)
    # a consumer that had already read past the deleted changes continues, and sees the tombstone
    page = feed.read(caught_up, SIM)
    assert [(c.kind, c.entity_ref, c.payload_json) for c in page.changes] == [("tombstone", sid, None)]
    # a cursor issued after the deletion is valid and never sees the deleted records
    fresh, _ = read_all(feed, feed.start(SIM), SIM, limit=50)
    assert len(fresh) == 1


def test_restoring_a_backup_or_rotating_the_cursor_key_expires_cursors(store):
    fill(store, 1)
    feed = ChangeFeedReader(store)
    cursor = feed.start(SIM)
    epoch = store.reader().metadata()["cursor_epoch"]
    store.rotate_cursor_key()
    assert store.reader().metadata()["cursor_epoch"] != epoch
    # signed with the retired key: refused as invalid, not silently accepted
    expect(CURSOR_INVALID, feed.read, cursor, SIM)


def test_a_cursor_of_an_earlier_epoch_is_expired(store, monkeypatch):
    fill(store, 1)
    feed = ChangeFeedReader(store)
    cursor = feed.start(SIM)
    with store._tx() as conn:
        store._set_meta(conn, "cursor_epoch", str(int(store.reader().metadata()["cursor_epoch"]) + 1))
    expect(CURSOR_EXPIRED, feed.read, cursor, SIM)


@pytest.mark.parametrize("limit", [0, -1, MAX_LIMIT + 1])
def test_page_size_is_bounded(store, limit):
    feed = ChangeFeedReader(store)
    with pytest.raises(ValueError, match="limit"):
        feed.read(feed.start(SIM), SIM, limit=limit)


def test_consumer_checkpoints_only_move_forward(store):
    fill(store, 4)
    feed = ChangeFeedReader(store)
    page = feed.read(feed.start(SIM), SIM, limit=3)
    position = feed.position_of(page.next_cursor, SIM)
    assert position == page.changes[-1].change_seq
    digest = SIM.digest_hex()
    assert store.reader().checkpoint("consumer-a", digest) is None
    write_checkpoint(store, "consumer-a", digest, position)
    write_checkpoint(store, "consumer-a", digest, position - 1)  # a replayed older acknowledgement
    assert store.reader().checkpoint("consumer-a", digest) == position
    write_checkpoint(store, "consumer-a", digest, position + 1)
    assert store.reader().checkpoint("consumer-a", digest) == position + 1
    assert store.reader().checkpoint("consumer-b", digest) is None


def test_the_cursor_reveals_no_identifiers(store):
    s = fill(store, 1)
    feed = ChangeFeedReader(store)
    scope = FeedScope(frozenset({DataOrigin.SIMULATED}), s.ref.device_id)
    raw = base64.urlsafe_b64decode(feed.start(scope) + "==")
    assert s.ref.device_id.encode() not in raw
    assert b"simulated" not in raw


def test_a_refused_cursor_is_logged_with_its_code_only(store, caplog):
    fill(store, 1)
    feed = ChangeFeedReader(store)
    cursor = feed.start(SIM)
    tampered = cursor[:-2] + ("A" if cursor[-2] != "A" else "B") + cursor[-1]
    with caplog.at_level("INFO", logger="auralis_backend.sync"):
        expect(CURSOR_INVALID, feed.read, tampered, SIM)
        with store._tx() as conn:
            store._set_meta(conn, "cursor_epoch", str(int(store.reader().metadata()["cursor_epoch"]) + 1))
        expect(CURSOR_EXPIRED, feed.read, cursor, SIM)
    refused = [r for r in caplog.records if r.getMessage() == "sync.cursor_refused"]
    assert [(r.levelname, r.fields) for r in refused] == [
        ("WARNING", {"code": CURSOR_INVALID}),
        ("INFO", {"code": CURSOR_EXPIRED}),
    ]
    assert all(cursor not in r.getMessage() and tampered not in str(r.__dict__) for r in caplog.records)


def test_a_cursor_that_is_not_base64_is_malformed(store):
    feed = ChangeFeedReader(store)
    # 17 characters: one more than a multiple of four, which no base64 encoding produces
    expect(CURSOR_INVALID, feed.read, "A" * 17, SIM)
