"""How a client keeps a session on screen up to date (frontend-session-integration.md section 5), followed against the
API: ``View`` is the guide's procedure, step for step. The tests show what a tail refresh finds, what only a
reconciliation finds, and that the coverage totals cannot tell the client that a list changed.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

import _wire as W
from _devices import KEY, enrol, on_loop
from _sessions import CHILDREN, Recorder, annotate, get, history_client, live_recorder, recording, refusal, service
from test_device_restore import backup, restore
from test_session_totals import add_gap, window

GUIDE = W.REPO / "documentation" / "system-architecture" / "frontend-session-integration.md"


class CursorRefusedError(Exception):
    pass


class View:
    """The pages a client holds of each list, with the cursor that requested each page."""

    def __init__(self, c: Any, s: Any, session_id: str, limit: int = 5) -> None:
        self.c, self.s, self.path, self.limit = c, s, f"/{session_id}", limit
        self.pages: dict[str, list[tuple[str | None, list[dict[str, Any]]]]] = {}

    def _read_from(self, name: str, cursor: str | None) -> list[tuple[str | None, list[dict[str, Any]]]]:
        out = []
        while True:
            r = get(self.c, self.s, f"{self.path}/{name}", limit=self.limit, **({"cursor": cursor} if cursor else {}))
            if r.status_code in (400, 410):
                raise CursorRefusedError(r.json()["error"]["code"])
            assert r.status_code == 200, r.text
            out.append((cursor, r.json()["items"]))
            cursor = r.json()["page"]["next_cursor"]
            if cursor is None:
                return out

    def reconcile(self, *names: str) -> None:
        for name in names or CHILDREN:
            self.pages[name] = self._read_from(name, None)

    def refresh_tail(self, *names: str) -> None:
        for name in names or CHILDREN:
            held = self.pages[name]
            try:
                self.pages[name] = held[:-1] + self._read_from(name, held[-1][0])
            except CursorRefusedError:
                self.reconcile(name)

    def items(self, name: str) -> list[dict[str, Any]]:
        return [i for _, page in self.pages[name] for i in page]

    def seqs(self) -> list[int]:
        return [w["window"]["device_seq"] for w in self.items("inferences")]

    def session(self) -> dict[str, Any]:
        doc: dict[str, Any] = get(self.c, self.s, self.path).json()
        return doc

    def complete(self) -> bool:
        """Every list equals a fresh traversal, without a repeated item."""
        fresh = View(self.c, self.s, self.path[1:], self.limit)
        fresh.reconcile()
        for name in CHILDREN:
            texts = [json.dumps(i, sort_keys=True) for i in self.items(name)]
            assert len(texts) == len(set(texts)), name
        return all(self.items(n) == fresh.items(n) for n in CHILDREN)


@pytest.fixture
def live(tmp_path):
    """The application with a recorder that commits while the client reads."""
    with history_client(tmp_path) as c:
        s = enrol(c)
        d = live_recorder(c, "peer-refresh")
        d.boot()
        yield c, s, d


@pytest.mark.parametrize("held", [0, 3, 5, 12])
def test_a_tail_refresh_finds_everything_appended_whatever_the_number_of_pages(live, held):
    """Also from an empty list and a single page, for which the API never issued a cursor."""
    c, s, d = live
    if held:
        d.windows(held)
    v = View(c, s, d.session_id)
    v.reconcile()
    for n in (1, 4, 11):
        d.windows(n).status().event()
        annotate(c, s, d.session_id, text=f"after {n}")
        v.refresh_tail()
        assert v.complete()


def test_a_conflicting_redelivery_changes_no_total_and_is_found_by_reconciling(live):
    c, s, d = live
    d.windows(12)
    v = View(c, s, d.session_id)
    v.reconcile()
    before = v.session()["coverage"]
    window(d, 2, "withheld")  # another version of a window on the first page
    assert v.session()["coverage"] == before
    v.refresh_tail()
    assert not v.complete()
    v.reconcile()
    assert v.complete()
    versions = [w for w in v.items("inferences") if w["window"]["device_seq"] == 2]
    assert len(versions) == 2  # both are kept: one record_key, two contents
    assert len({w["provenance"]["record_key"] for w in versions}) == 1
    assert [w["window"]["inference"]["state"] for w in versions] == ["valid", "withheld"]
    assert len({w["provenance"]["record_key"] for w in v.items("inferences")}) == before["windows"]["observed"]


def test_a_late_window_lies_behind_the_cursor_further_than_any_overlap(live):
    c, s, d = live
    d.windows(2).lose(1).windows(20)
    v = View(c, s, d.session_id)
    v.reconcile()
    window(d, 2)
    assert v.session()["coverage"]["windows"]["observed"] == 23
    v.refresh_tail()
    assert v.seqs() == [0, 1, *range(3, 23)]  # the total says that something is missing, not where
    v.reconcile()
    assert v.seqs() == list(range(23))


def test_gaps_annotations_status_and_events_change_without_the_window_totals(live):
    c, s, d = live
    d.windows(3)
    v = View(c, s, d.session_id)
    v.reconcile()
    before = v.session()
    call = service(c).ingestion.call_writer
    write, d.store = d.store, _OnWriter(c, call, d.store)  # type: ignore[assignment]
    add_gap(d, kind="gateway_interrupted")
    d.store = write
    assert annotate(c, s, d.session_id, KEY).status_code == 201
    assert v.session() == before  # neither shows in the session at all
    v.refresh_tail("gaps", "annotations")
    assert (len(v.items("gaps")), len(v.items("annotations"))) == (1, 1)
    d.status().event()
    assert v.session()["coverage"] == before["coverage"]
    v.refresh_tail()
    assert (len(v.items("device-status")), len(v.items("events"))) == (1, 1)
    assert v.complete()


class _OnWriter:
    """A store whose batches are written by the application's writer thread."""

    def __init__(self, c: Any, call: Any, store: Any) -> None:
        self._c, self._call, self._store = c, call, store

    def write_batch(self, b: Any) -> Any:
        return on_loop(self._c, self._call, self._store.write_batch, b)


def test_an_expired_cursor_falls_back_to_a_reconciliation(live, monkeypatch):
    c, s, d = live
    d.windows(12)
    v = View(c, s, d.session_id)
    v.reconcile()
    svc = service(c)
    real = svc._utc
    monkeypatch.setattr(svc, "_utc", lambda: real() + timedelta(hours=25))
    cursor = v.pages["inferences"][-1][0]
    assert refusal(get(c, s, f"/{d.session_id}/inferences", cursor=cursor)) == (410, "cursor_expired")
    window(d, 1, "withheld")
    d.windows(2)
    v.refresh_tail()
    assert v.complete()


def test_a_finished_session_is_reconciled_when_it_closes_and_loaded_again_when_reopened(live):
    c, s, d = live
    d.windows(8)
    old = d.session_id
    v = View(c, s, old)
    v.reconcile()
    held: list[Any] = []
    write, d._write = d._write, held.append
    d.lose(1).windows(1)  # received, still queued in the gateway when the next boot begins
    d._write = write
    d.boot()
    assert v.session()["open"] is False
    v.reconcile()
    assert v.complete()
    for b in held:
        d._write(b)
    annotate(c, s, old)
    assert v.session()["open"] is False
    assert not v.complete()  # closed is not sealed
    reopened = View(c, s, old)
    reopened.reconcile()
    assert reopened.seqs() == [*range(8), 9]
    assert len(reopened.items("annotations")) == 1


def test_after_a_restore_everything_held_is_replaced(tmp_path, capsys):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(12)
        sid = d.session_id
    name = backup(tmp_path, capsys)
    with history_client(tmp_path) as c:
        s = enrol(c)
        annotate(c, s, sid, text="after the backup")
        v = View(c, s, sid)
        v.reconcile()
        assert len(v.items("annotations")) == 1
    restore(tmp_path, capsys, name)
    with history_client(tmp_path) as c:
        assert get(c, s, f"/{sid}").status_code == 401
        v.c, v.s = c, enrol(c)
        with pytest.raises(CursorRefusedError):
            v._read_from("inferences", v.pages["inferences"][-1][0])
        v.reconcile()
        assert v.items("annotations") == []
        assert v.complete()


def test_the_guide_does_not_tie_reading_to_a_total():
    text = " ".join(GUIDE.read_text(encoding="utf-8").split())
    assert "only when `coverage.windows.observed` has changed" not in text
    assert "never make reading a list depend on `coverage.windows.observed` or `last_received_at`" in text
    assert "**Never deduplicate by `record_key` alone**" in text
