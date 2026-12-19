"""The change feed under concurrent deletion: a page, its watermark and the floor it is checked against come from one
read snapshot, so a retention run that commits while a page is being read can never let a cursor step over deleted
changes without expiring.

Deletion is injected at every statement boundary inside ``ChangeFeedReader.read`` (an SQLAlchemy cursor-execute
hook on the reader engine: after validation, before the watermark is chosen, during and after page retrieval,
before the next cursor is made) and between successive pages. The invariant, whatever the timing: every change of
the deleted session that lies after the cursor's position is either delivered, or the traversal is refused with
``cursor_expired`` (the consumer then resynchronises). Nothing is skipped silently.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event

from _store import Session, batch, device, make_store
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.store import TelemetryStore
from auralis_backend.sync.feed import CURSOR_EXPIRED, ChangeFeedReader, CursorError, FeedPage, FeedScope

SIM_ORIGINS = frozenset({DataOrigin.SIMULATED})
SIM = FeedScope(SIM_ORIGINS)
OTHER = FeedScope(frozenset({DataOrigin.DEVICE_SYNTHETIC}))


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "s")
    yield s
    s.close()


def _scenario(store: TelemetryStore) -> tuple[str, set[int]]:
    """Session A (peer a), then session S (peer s), then more of A. Returns S's session id and change sequences."""
    a = Session(device(store, "peer-synthetic-0a"))
    store.write_batch(batch(a.start(), a.windows(2)))
    s = Session(device(store, "peer-synthetic-0s"))
    store.write_batch(batch(s.start(), s.windows(5)))
    store.write_batch(batch(a.windows(3)))
    sid = store.reader().sessions(device_id=s.ref.device_id, origins=SIM_ORIGINS)[0]["session_id"]
    with store.reader().snapshot() as conn:
        seqs = {
            r[0] for r in conn.exec_driver_sql("SELECT change_seq FROM change_log WHERE session_id = ?", (sid,)).all()
        }
    return sid, seqs


@contextmanager
def _delete_at_statement(store: TelemetryStore, k: int, sid: str) -> Iterator[dict[str, int]]:
    """Delete session ``sid`` (committed by the writer) just before the reader executes its ``k``-th statement."""
    seen = {"n": 0, "deleted": 0}

    def hook(*_: Any) -> None:
        seen["n"] += 1
        if seen["n"] == k and not seen["deleted"]:
            seen["deleted"] = 1
            store.delete_sessions([sid], reason="retention")

    event.listen(store._reader, "before_cursor_execute", hook)
    try:
        yield seen
    finally:
        event.remove(store._reader, "before_cursor_execute", hook)


def _statements_in_one_read(store: TelemetryStore, read: Callable[[], object]) -> int:
    seen = {"n": 0}

    def hook(*_: Any) -> None:
        seen["n"] += 1

    event.listen(store._reader, "before_cursor_execute", hook)
    try:
        read()
    finally:
        event.remove(store._reader, "before_cursor_execute", hook)
    return seen["n"]


def _read_or_expired(feed: ChangeFeedReader, cursor: str, limit: int) -> FeedPage | None:
    """A page, or None when the feed refuses the cursor as expired (any other refusal fails the test)."""
    try:
        return feed.read(cursor, SIM, limit=limit)
    except CursorError as e:
        if e.code != CURSOR_EXPIRED:
            raise
        return None


def _traverse(feed: ChangeFeedReader, cursor: str, limit: int) -> tuple[list[int], bool]:
    """Read to the end of the current traversal and one page beyond. Returns the delivered sequences and whether the
    feed refused the cursor as expired."""
    got: list[int] = []
    for _ in range(50):
        page = _read_or_expired(feed, cursor, limit)
        if page is None:
            return got, True
        got += [c.change_seq for c in page.changes]
        cursor = page.next_cursor
        if not page.has_more and not page.changes:
            return got, False
    raise AssertionError("the traversal did not end")


def _never_skipped(delivered: list[int], expired: bool, deleted_after_position: set[int]) -> None:
    assert delivered == sorted(set(delivered))  # in commit order, never twice
    assert expired or deleted_after_position <= set(delivered), (
        "changes of the deleted session after the cursor were neither delivered nor did the cursor expire"
    )


def test_one_read_uses_a_bounded_number_of_statements(store):
    _scenario(store)
    feed = ChangeFeedReader(store)
    first = feed.read(feed.start(SIM), SIM, limit=3)
    assert 1 <= _statements_in_one_read(store, lambda: feed.read(first.next_cursor, SIM, limit=3)) <= 6


@pytest.mark.parametrize("k", range(1, 7))
def test_a_deletion_committed_at_any_point_inside_a_read_never_skips_history_silently(store, k):
    sid, s_seqs = _scenario(store)
    feed = ChangeFeedReader(store)
    first = feed.read(feed.start(SIM), SIM, limit=3)  # position 3: every change of S lies ahead
    position = first.changes[-1].change_seq
    ahead = {q for q in s_seqs if q > position}
    assert ahead == s_seqs
    with _delete_at_statement(store, k, sid) as seen:
        page = _read_or_expired(feed, first.next_cursor, 3)
    if page is None:
        return  # the check saw the deletion: the consumer resynchronises
    if not seen["deleted"]:  # the read used fewer statements than k: delete right after it instead
        store.delete_sessions([sid], reason="retention")
    delivered = [c.change_seq for c in page.changes]
    rest, expired = _traverse(feed, page.next_cursor, 3)
    _never_skipped(delivered + rest, expired, ahead)


def test_a_deletion_between_pages_expires_the_traversal(store):
    sid, s_seqs = _scenario(store)
    feed = ChangeFeedReader(store)
    first = feed.read(feed.start(SIM), SIM, limit=3)
    store.delete_sessions([sid], reason="retention")
    rest, expired = _traverse(feed, first.next_cursor, 3)
    assert expired
    _never_skipped([c.change_seq for c in first.changes] + rest, expired, s_seqs)


def test_a_deletion_of_changes_already_read_lets_the_consumer_continue_to_the_tombstone(store):
    sid, s_seqs = _scenario(store)
    feed = ChangeFeedReader(store)
    page = feed.read(feed.start(SIM), SIM, limit=max(s_seqs))  # everything of S has been read; more of A follows
    assert page.has_more
    store.delete_sessions([sid], reason="retention")
    cursor, kinds = page.next_cursor, []
    for _ in range(10):
        nxt = feed.read(cursor, SIM, limit=3)  # never expired: nothing after the position was deleted
        kinds += [(c.kind, c.entity_ref, c.change_seq) for c in nxt.changes]
        cursor = nxt.next_cursor
        if not nxt.changes and not nxt.has_more:
            break
    assert ("tombstone", sid) in [(k, ref) for k, ref, _ in kinds]
    assert not s_seqs & {q for _, _, q in kinds}


def test_a_checkpoint_position_is_refused_and_logged_once_a_deletion_expired_the_cursor(store, caplog):
    sid, _ = _scenario(store)
    feed = ChangeFeedReader(store)
    first = feed.read(feed.start(SIM), SIM, limit=3)
    assert feed.position_of(first.next_cursor, SIM) == first.changes[-1].change_seq
    store.delete_sessions([sid], reason="retention")
    with caplog.at_level("INFO", logger="auralis_backend.sync"), pytest.raises(CursorError) as e:
        feed.position_of(first.next_cursor, SIM)
    assert e.value.code == CURSOR_EXPIRED
    refused = [r for r in caplog.records if r.getMessage() == "sync.cursor_refused"]
    assert [(r.levelname, r.fields) for r in refused] == [("INFO", {"code": CURSOR_EXPIRED})]


def test_a_cursor_of_another_scope_is_never_served_during_a_concurrent_deletion(store):
    sid, _ = _scenario(store)
    feed = ChangeFeedReader(store)
    first = feed.read(feed.start(SIM), SIM, limit=3)
    with _delete_at_statement(store, 1, sid), pytest.raises(CursorError) as e:
        feed.read(first.next_cursor, OTHER, limit=3)
    assert e.value.code == "cursor_invalid"
