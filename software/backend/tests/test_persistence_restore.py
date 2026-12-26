"""Offline restore as a recorded, repeatable sequence (persistence/store.py, ``restore_backup``).

A database and its journal files cannot be replaced in one atomic step. These tests interrupt the restore at every
file-operation boundary of that sequence (and again while repeating it) and check, at each point and after the
repeat, that:

* the store refuses to open while the restore is incomplete, and never pairs an old write-ahead log with the
  restored database;
* the displaced database and its journal files end up together in one directory, never written over, and still
  hold every committed record (including those that were only in the write-ahead log of an unclean stop);
* the restored database passes the integrity checks, holds the backup's records and has a new cursor epoch, so a
  cursor issued before the restore is refused as expired;
* restores in the same instant (identical clock values) each keep their own displaced database.

The source store is left by a writer process killed after its last commit, so its newest records exist only in
the write-ahead log: separating that log from its database would lose them.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from _store import SIM, FakeProtector, Session, batch, device, make_store
from auralis_backend.cli_storage import run_storage_command
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence import store as ST
from auralis_backend.persistence.store import (
    REPLACED_DIR,
    RESTORE_INTENT,
    StorageConfig,
    StorageError,
    StorageState,
    TelemetryStore,
    pending_restore,
    restore_backup,
)
from auralis_backend.settings import Settings
from auralis_backend.sync.feed import CURSOR_EXPIRED, ChangeFeedReader, CursorError, FeedScope

TESTS = Path(__file__).resolve().parent
SCOPE = FeedScope(SIM)
BACKUP_WINDOWS = 1  # in the backup
WAL_ONLY_WINDOWS = 7  # committed after the backup, then the writer was killed: only in the write-ahead log
JOURNAL = ("gateway.db-wal", "gateway.db-shm")
FIXED = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

KILLED_WRITER = textwrap.dedent(
    """
    import os, pathlib, sys
    from _store import Session, batch, device, make_store
    s = make_store(pathlib.Path(sys.argv[1]))
    sess = Session(device(s))
    s.write_batch(batch(sess.start(), sess.windows(int(sys.argv[2]))))
    print(s.backup().name, flush=True)
    s.write_batch(batch(sess.windows(int(sys.argv[3]))))
    os._exit(17)  # no checkpoint, no close: the last batch is only in the write-ahead log
    """
)


@pytest.fixture(scope="module")
def unclean_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    root = tmp_path_factory.mktemp("unclean") / "store"
    proc = subprocess.run(  # noqa: S603 - the test's own interpreter and script
        [sys.executable, "-c", KILLED_WRITER, str(root), str(BACKUP_WINDOWS), str(WAL_ONLY_WINDOWS)],
        capture_output=True,
        text=True,
        timeout=120,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")])),
        check=False,
    )
    assert proc.returncode == 17, proc.stderr
    assert {p.name for p in root.glob("gateway.db*")} == {"gateway.db", *JOURNAL}
    return root, proc.stdout.strip()


@pytest.fixture
def unclean(unclean_template: tuple[Path, str], tmp_path: Path) -> tuple[Path, str]:
    src, name = unclean_template
    root = tmp_path / "store"
    shutil.copytree(src, root)
    return root, name


def _open(root: Path) -> TelemetryStore:
    s = TelemetryStore(StorageConfig(root), FakeProtector())
    s.open()
    return s


def _refusal(root: Path) -> tuple[StorageState, str]:
    s = TelemetryStore(StorageConfig(root), FakeProtector())
    with pytest.raises(StorageError) as e:
        s.open()
    return s.state, e.value.code


def _inspect(root: Path, group: Path, tmp_path: Path) -> dict[str, int]:
    """Open a copy of a displaced group (its own files, the store's key ring) and return its record counts."""
    probe = tmp_path / f"probe-{group.name}"
    shutil.copytree(root / "keys", probe / "keys")
    for f in group.iterdir():
        shutil.copyfile(f, probe / f.name)
    s = _open(probe)
    try:
        rd = s.reader()
        assert rd.integrity_summary() == dict.fromkeys(rd.integrity_summary(), 0)
        return rd.record_counts(origins=SIM)
    finally:
        s.close()


def _issued_cursor(root: Path, tmp_path: Path) -> str:
    """A cursor issued by the original store (taken from a copy, so the original files stay untouched)."""
    probe = tmp_path / "cursor-probe"
    shutil.copytree(root, probe)
    s = _open(probe)
    try:
        return ChangeFeedReader(s).start(SCOPE)
    finally:
        s.close()


def _groups(root: Path) -> list[Path]:
    d = root / REPLACED_DIR
    return sorted(p for p in d.iterdir()) if d.exists() else []


def _assert_restored(root: Path, out: dict[str, object], cursor: str, tmp_path: Path) -> None:
    assert not (root / RESTORE_INTENT).exists()
    assert {p.name for p in root.glob("gateway.db*")} == {"gateway.db"}  # no journal file beside it
    [group] = _groups(root)
    assert out["replaced"] == f"{REPLACED_DIR}/{group.name}"
    assert {p.name for p in group.iterdir()} == {"gateway.db", *JOURNAL}  # kept together
    # The displaced database still holds everything it committed, including what was only in its WAL.
    assert _inspect(root, group, tmp_path) == {"session_start": 1, "inference": BACKUP_WINDOWS + WAL_ONLY_WINDOWS}
    r = _open(root)
    try:
        rd = r.reader()
        assert rd.record_counts(origins=SIM) == {"session_start": 1, "inference": BACKUP_WINDOWS}
        assert rd.integrity_summary() == dict.fromkeys(rd.integrity_summary(), 0)
        assert [e["kind"] for e in rd.storage_events()].count("backup_restored") == 1
        with pytest.raises(CursorError) as e:
            ChangeFeedReader(r).read(cursor, SCOPE)
        assert e.value.code == CURSOR_EXPIRED  # issued before the restore: the consumer resynchronises
    finally:
        r.close()


class Interrupt:
    """Stand-in for ``os.replace`` that records every file move of the restore and fails at the ``at``-th one,
    before (``when='before'``) or after (``'after'``) performing it, as a crash at that point would."""

    def __init__(self, at: int = 0, when: str = "before") -> None:
        self.at, self.when = at, when
        self.moves: list[tuple[str, str]] = []
        self._real: Callable[[str, str], None] = os.replace

    def __call__(self, src: str | Path, dst: str | Path) -> None:
        self.moves.append((Path(src).name, Path(dst).parent.name + "/" + Path(dst).name))
        n = len(self.moves)
        if n == self.at and self.when == "before":
            raise OSError("simulated interruption before a file move")
        self._real(src, dst)
        if n == self.at and self.when == "after":
            raise OSError("simulated interruption after a file move")


def _restore(root: Path, name: str, monkeypatch: pytest.MonkeyPatch, hook: Interrupt | None = None) -> dict:
    if hook is not None:
        monkeypatch.setattr(ST.os, "replace", hook)
    try:
        return restore_backup(StorageConfig(root), FakeProtector(), name)
    finally:
        monkeypatch.setattr(ST.os, "replace", Interrupt()._real)


def test_the_restore_sequence_moves_files_in_the_documented_order(unclean, monkeypatch, tmp_path):
    root, name = unclean
    cursor = _issued_cursor(root, tmp_path)
    hook = Interrupt()
    out = _restore(root, name, monkeypatch, hook)
    group = Path(str(out["replaced"])).name
    assert [m[1] for m in hook.moves] == [
        f"store/{RESTORE_INTENT}",  # 1: the intent record (atomic write), before any database file moves
        f"{group}/gateway.db",  # 2: the database
        f"{group}/gateway.db-wal",  # 3: its write-ahead log
        f"{group}/gateway.db-shm",  # 4: its WAL index
        "store/gateway.db",  # 5: the restored copy is installed; the intent record is removed afterwards
    ]
    _assert_restored(root, out, cursor, tmp_path)


# Every boundary of the sequence above: (file move, before/after it, what an open must say, files beside the
# database path at that moment).
POINTS = [
    (1, "before", None, {"gateway.db", *JOURNAL}),  # nothing recorded or moved: the original store is intact
    (1, "after", "restore_incomplete", {"gateway.db", *JOURNAL}),  # recorded, before the database moves
    (2, "after", "restore_incomplete", set(JOURNAL)),  # the database moved, its journal files not yet
    (3, "after", "restore_incomplete", {"gateway.db-shm"}),  # between the journal files
    (4, "after", "restore_incomplete", set()),  # everything moved, before the restored copy is installed
    (5, "after", "restore_incomplete", {"gateway.db"}),  # installed, before the intent record is removed
]


@pytest.mark.parametrize("point", POINTS)
def test_a_restore_interrupted_at_any_boundary_fails_closed_and_completes_when_repeated(
    unclean, monkeypatch, tmp_path, point
):
    at, when, refusal, beside = point
    root, name = unclean
    cursor = _issued_cursor(root, tmp_path)
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(at, when))
    assert {p.name for p in root.glob("gateway.db*") if not p.name.endswith(".restoring")} == beside
    if refusal is not None:
        assert pending_restore(root) is not None
        assert _refusal(root) == (StorageState.RECOVERY_REQUIRED, refusal)
        # A journal file beside a database at the main path is still that database's own: the original has not
        # moved yet. Once it has moved, its journal files follow it before anything is installed.
        if (root / "gateway.db").exists() and beside & set(JOURNAL):
            assert not (_groups(root)[0] / "gateway.db").exists()
    else:
        assert pending_restore(root) is None
        assert _groups(root) == []  # the directory created for this attempt was removed again
    out = _restore(root, name, monkeypatch)
    _assert_restored(root, out, cursor, tmp_path)


@pytest.mark.parametrize(("first", "second"), [((2, "after"), (1, "after")), ((1, "after"), (3, "after"))])
def test_a_repeated_restore_that_is_interrupted_again_still_completes(unclean, monkeypatch, tmp_path, first, second):
    root, name = unclean
    cursor = _issued_cursor(root, tmp_path)
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(*first))
    recorded = pending_restore(root)
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(*second))  # the repeat writes no new record: it reuses it
    assert pending_restore(root) == recorded
    assert len(_groups(root)) == 1
    out = _restore(root, name, monkeypatch)
    _assert_restored(root, out, cursor, tmp_path)


def test_restores_in_the_same_instant_each_keep_their_displaced_database(tmp_path):
    root = tmp_path / "store"
    s = make_store(root)
    sess = Session(device(s))
    s.write_batch(batch(sess.start(), sess.windows(1)))
    info = s.backup()
    s.write_batch(batch(sess.windows(4)))  # the original: 5 windows
    s.close()
    stamp = FIXED.strftime("%Y%m%dT%H%M%S%fZ")
    occupied = root / REPLACED_DIR / stamp  # a directory of that name already exists: it is never reused
    occupied.mkdir(parents=True)
    (occupied / "unrelated").write_bytes(b"kept")
    replaced = []
    for extra in (2, 6, 0):  # each restored store gets new records before the next restore displaces it
        out = restore_backup(StorageConfig(root), FakeProtector(), info.name, clock=lambda: FIXED)
        replaced.append(out["replaced"])
        r = _open(root)
        if extra:
            r.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # a restore ends every consent
            peer = Session(device(r, "peer-synthetic-02"))
            r.write_batch(batch(peer.start(), peer.windows(extra)))
        r.close()
    groups = [g for g in _groups(root) if g != occupied]
    assert [g.name for g in groups] == [f"{stamp}-2", f"{stamp}-3", f"{stamp}-4"]
    assert replaced == [f"{REPLACED_DIR}/{g.name}" for g in groups]
    assert (occupied / "unrelated").read_bytes() == b"kept"
    # Each displaced database is the one its restore replaced: the original, then each restored store as it was
    # when the next restore displaced it.
    assert _inspect(root, groups[0], tmp_path) == {"session_start": 1, "inference": 5}
    assert _inspect(root, groups[1], tmp_path) == {"session_start": 2, "inference": 1 + 2}
    assert _inspect(root, groups[2], tmp_path) == {"session_start": 2, "inference": 1 + 6}


def test_a_journal_file_in_both_places_stops_the_restore_and_nothing_is_overwritten(unclean, monkeypatch, tmp_path):
    root, name = unclean
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(2, "after"))  # the database moved, its WAL did not
    [group] = _groups(root)
    (group / "gateway.db-wal").write_bytes(b"a stray file under the WAL's name")
    wal = (root / "gateway.db-wal").read_bytes()
    with pytest.raises(StorageError) as e:
        _restore(root, name, monkeypatch)
    assert e.value.code == "restore_conflict"
    assert (root / "gateway.db-wal").read_bytes() == wal
    assert (group / "gateway.db-wal").read_bytes() == b"a stray file under the WAL's name"
    assert _refusal(root) == (StorageState.RECOVERY_REQUIRED, "restore_incomplete")


def test_a_database_at_the_main_path_with_journal_files_after_the_original_moved_is_a_conflict(
    unclean, monkeypatch, tmp_path
):
    root, name = unclean
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(2, "after"))
    (root / "gateway.db").write_bytes(b"not a database of this restore")
    with pytest.raises(StorageError) as e:
        _restore(root, name, monkeypatch)
    assert e.value.code == "restore_conflict"
    assert (root / "gateway.db").read_bytes() == b"not a database of this restore"


@pytest.mark.parametrize(
    "content",
    [
        b"{torn",
        b"[]",
        json.dumps({"format": "auralis-restore-intent", "version": 1, "backup": "x", "set_aside": "../out"}).encode(),
        json.dumps({"format": "auralis-restore-intent", "version": 2, "backup": "x", "set_aside": "x"}).encode(),
    ],
)
def test_an_unreadable_restore_record_is_refused_and_nothing_moves(unclean, monkeypatch, content):
    root, name = unclean
    (root / RESTORE_INTENT).write_bytes(content)
    before = {p.name: p.read_bytes() for p in root.glob("gateway.db*")}
    with pytest.raises(StorageError) as e:
        _restore(root, name, monkeypatch)
    assert e.value.code == "restore_intent_invalid"
    assert {p.name: p.read_bytes() for p in root.glob("gateway.db*")} == before
    assert not (root / REPLACED_DIR).exists()


def test_storage_status_reports_an_interrupted_restore(unclean, monkeypatch, capsys):
    root, name = unclean
    with pytest.raises(OSError, match="simulated interruption"):
        _restore(root, name, monkeypatch, Interrupt(2, "after"))  # no database at the main path
    settings = Settings(storage_dir=root)
    assert run_storage_command("storage-status", settings, None, protector=FakeProtector()) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["state"] == "restore_incomplete"
    assert doc["backup"] == name
    assert doc["replaced"] == f"{REPLACED_DIR}/{pending_restore(root)['set_aside']}"
    assert run_storage_command("storage-backup", settings, None, protector=FakeProtector()) == 1
    assert capsys.readouterr().err.startswith("restore_incomplete:")


def test_a_restore_without_a_database_to_displace_leaves_no_empty_group(tmp_path):
    root = tmp_path / "store"
    s = make_store(root)
    sess = Session(device(s))
    s.write_batch(batch(sess.start()))
    info = s.backup()
    s.close()
    for f in root.glob("gateway.db*"):
        f.unlink()
    out = restore_backup(StorageConfig(root), FakeProtector(), info.name)
    assert out["replaced"] is None
    assert _groups(root) == []
    assert not (root / RESTORE_INTENT).exists()


def test_a_link_in_place_of_the_displaced_database_directory_is_refused(unclean, monkeypatch):
    root, name = unclean
    monkeypatch.setattr(ST, "is_link_or_reparse_point", lambda p: p.name == REPLACED_DIR)
    with pytest.raises(StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), name)
    assert e.value.code == "storage_file_is_link"
    assert {p.name for p in root.glob("gateway.db*") if not p.name.endswith(".restoring")} == {
        "gateway.db",
        *JOURNAL,
    }
