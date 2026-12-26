"""What the start may believe of ``consent-withdrawals.json``. The file is written by this application only, so a file
that is not byte for byte what it writes was changed or is incomplete. Then something was withdrawn and nobody can say
what: every consent ends and is asked again. It is never read as "nothing was withdrawn"."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from _store import make_store
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence import withdrawals as W
from auralis_backend.persistence.store import StorageError
from test_consent_persistence import T0
from test_withdrawal_durability import (
    ANALYTICS,
    CHILD,
    EXPORT,
    FILE,
    REOPENING_CHILD,
    STORAGE,
    STORE,
    abandon,
    kept_beside,
    reopened,
    run_child,
    status,
    withdraw_unstored,
)

MAX_REVISION = getattr(W, "MAX_REVISION", 2**31 - 1)
PATHS = "auralis_backend.security.paths"
NAMES = '"format": "auralis-consent-withdrawals"'


def signed(withdrawals: str = '{"analytics": 4}', version: str = "2", more: str = "") -> bytes:
    """A file as the application lays it out, with a checksum that fits whatever it says."""
    checked = f'{{{NAMES}, "version": {version}, "withdrawals": {withdrawals}{more}}}'
    digest = hashlib.sha256(checked.encode()).hexdigest()
    return f'{{{NAMES}, "sha256": "{digest}", "version": {version}, "withdrawals": {withdrawals}{more}}}\n'.encode()


def first_version(withdrawals: str = '{"analytics": 4}') -> bytes:
    return f'{{{NAMES}, "version": 1, "withdrawals": {withdrawals}}}\n'.encode()


def checksum(raw: bytes) -> bytes:
    return str(json.loads(raw)["sha256"]).encode()


def waiting(root: Path) -> bytes:
    """The user agreed to analytics (revision 3) and to export, and withdrew analytics (4), which was not stored."""
    store = make_store(root)
    store.change_consent(EXPORT, "granted")
    for decision in ("granted", "withdrawn", "granted"):
        store.change_consent(ANALYTICS, decision)
    withdraw_unstored(store)
    abandon(store)
    return (root / W.FILE_NAME).read_bytes()


def events(store: Any) -> set[str]:
    return {e["kind"] for e in store.reader().storage_events()}


def beside(root: Path) -> list[str]:
    return [n for n in os.listdir(root) if W.FILE_NAME in n]


# ------------------------------------------------------------------------------------------------- what is written
def test_the_file_is_what_the_format_says(tmp_path):
    raw = waiting(tmp_path)
    assert raw == signed()
    assert set(json.loads(raw)) == {"format", "version", "withdrawals", "sha256"}
    assert W._parse(raw) == ({ANALYTICS: 4}, True)


def test_a_sound_file_ends_what_it_names_and_nothing_else(tmp_path):
    waiting(tmp_path)
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "granted", "granted")
    assert "withdrawals_unreadable" not in events(store)
    assert beside(tmp_path) == []
    store.close()


@pytest.mark.parametrize("revision", [1, MAX_REVISION])
def test_the_limits_of_a_revision_are_valid(revision):
    assert W._parse(signed(f'{{"analytics": {revision}}}')) == ({ANALYTICS: revision}, True)


# ------------------------------------------------------------------------------------------------ what is not believed
def test_no_single_changed_byte_is_overlooked():
    raw = signed('{"analytics": 4, "local_storage": 12}')
    assert W._parse(raw) == ({ANALYTICS: 4, STORAGE: 12}, True)
    for i, byte in enumerate(raw):
        for other in {byte ^ 1, byte ^ 2, byte ^ 0x20, 0, ord("1"), ord(" ")} - {byte}:
            changed = raw[:i] + bytes([other]) + raw[i + 1 :]
            assert W._parse(changed) == ({}, False), changed


def test_no_incomplete_file_is_believed():
    for raw in (signed(), first_version()):
        for length in range(len(raw)):
            assert W._parse(raw[:length]) == ({}, False), length
        assert W._parse(raw + raw) == ({}, False)
        assert W._parse(raw[:40] + b"\x00" * (len(raw) - 40)) == ({}, False)


NOT_BELIEVED = {
    "no withdrawal": signed("{}"),
    "no withdrawal, first version": first_version("{}"),
    "changed revision": signed().replace(b'"analytics": 4', b'"analytics": 1'),
    "changed purpose": signed().replace(b"analytics", b"export"),
    "purpose twice": signed('{"analytics": 4, "analytics": 1}'),
    "purpose twice, alike": signed('{"analytics": 4, "analytics": 4}'),
    "purpose twice, first version": first_version('{"analytics": 4, "analytics": 1}'),
    "withdrawals twice": signed('{"analytics": 4}, "withdrawals": {"export": 1}'),
    "version twice": signed(version='3, "version": 2'),
    "format twice": signed(more=f", {NAMES}"),
    "another field": signed(more=', "note": 1'),
    "unknown purpose": signed('{"research": 4}'),
    "unknown purpose beside a known one": signed('{"analytics": 4, "research": 4}'),
    "revision zero": signed('{"analytics": 0}'),
    "revision negative": signed('{"analytics": -4}'),
    "revision too high": signed(f'{{"analytics": {MAX_REVISION + 1}}}'),
    "revision beyond any column": signed(f'{{"analytics": {2**63}}}'),
    "revision too high, first version": first_version(f'{{"analytics": {MAX_REVISION + 1}}}'),
    "revision true": signed('{"analytics": true}'),
    "revision true, first version": first_version('{"analytics": true}'),
    "revision with a fraction": signed('{"analytics": 4.0}'),
    "revision as text": signed('{"analytics": "4"}'),
    "revision null": signed('{"analytics": null}'),
    "withdrawals a list": signed('["analytics"]'),
    "withdrawals null": signed("null"),
    "version true": signed(version="true"),
    "version with a fraction": signed(version="2.0"),
    "version as text": signed(version='"2"'),
    "version null": signed(version="null"),
    "version of a later release": signed(version="3"),
    "first version with a checksum": signed(version="1"),
    "first version, version true": first_version().replace(b'"version": 1', b'"version": true'),
    "second version without a checksum": first_version().replace(b'"version": 1', b'"version": 2'),
    "checksum empty": json.dumps(json.loads(signed()) | {"sha256": ""}, sort_keys=True).encode() + b"\n",
    "checksum null": json.dumps(json.loads(signed()) | {"sha256": None}, sort_keys=True).encode() + b"\n",
    "checksum of another file": signed().replace(checksum(signed()), checksum(signed('{"analytics": 5}'))),
    "another format": signed().replace(b"consent-withdrawals", b"consent-withdrawalz"),
    "line end changed": signed().replace(b"\n", b"\r\n"),
    "byte order mark": b"\xef\xbb\xbf" + signed(),
    "another encoding": signed().decode().encode("utf-16"),
    "laid out anew": json.dumps(json.loads(signed()), indent=1).encode(),
    "empty": b"",
    "not text": b"\xff" * 80,
    "not an object": b"7\n",
    "nested too deep": b"[" * W.MAX_BYTES,
    "a number of 4000 digits": signed(f'{{"analytics": {"9" * 3900}}}'),
    "too long": signed() + b" " * W.MAX_BYTES,
}


@pytest.mark.parametrize("name", NOT_BELIEVED)
def test_a_file_that_cannot_be_relied_on_ends_every_consent(tmp_path, name):
    waiting(tmp_path)
    (tmp_path / W.FILE_NAME).write_bytes(NOT_BELIEVED[name])
    store = reopened(tmp_path)
    assert {status(store, p) for p in ConsentPurpose} == {"not_asked"}
    assert not any(store.consent.permits(p, r) for p in ConsentPurpose for r in range(6))
    assert "withdrawals_unreadable" in events(store)
    assert beside(tmp_path) == []
    granted = store.change_consent(ANALYTICS, "granted")  # the user is asked again, and that decision stays
    store.close()
    store = reopened(tmp_path, at=T0 + timedelta(days=1))
    assert store.consent.state(ANALYTICS) == granted
    store.close()


# ------------------------------------------------------------------------------------------------ the first version
def test_a_file_of_the_first_version_is_applied_and_everything_else_is_asked_again(tmp_path):
    """It has no checksum: what it names is withdrawn, and that it names everything is not certain."""
    waiting(tmp_path)
    (tmp_path / W.FILE_NAME).write_bytes(first_version())
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "not_asked", "not_asked")
    assert "withdrawals_unreadable" in events(store)
    assert beside(tmp_path) == []
    granted = store.change_consent(ANALYTICS, "granted")
    store.close()
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS) == granted
    store.close()


def test_a_revision_that_changed_in_the_first_version_does_not_bring_the_consent_back(tmp_path):
    waiting(tmp_path)
    (tmp_path / W.FILE_NAME).write_bytes(first_version('{"analytics": 1}'))
    store = reopened(tmp_path)
    assert status(store) == "not_asked"
    store.close()


# --------------------------------------------------------------------------------- a replacement that was interrupted
@pytest.mark.parametrize(
    ("step", "left", "purpose_after", "other_after"),
    [
        ("os.open", 0, "granted", "granted"),  # nothing on the disk says that anything was withdrawn
        ("os.fdopen", 1, "not_asked", "not_asked"),  # an empty file: something was, and it cannot be told what
        ("os.fsync", 1, "withdrawn", "granted"),
        ("os.replace", 1, "withdrawn", "granted"),
    ],
)
def test_a_process_that_ends_while_it_writes_the_file(tmp_path, step, left, purpose_after, other_after):
    root = tmp_path / "store"
    run_child(CHILD, str(root), ANALYTICS.value, PATHS, step, "before")
    assert kept_beside(root) is None
    assert len(beside(root)) == left
    store = reopened(root)
    assert (status(store), status(store, STORAGE)) == (purpose_after, other_after)
    assert beside(root) == []
    store.close()


SECOND_WITHDRAWAL = CHILD.replace(
    "owner = importlib",
    """s.change_consent(ConsentPurpose.EXPORT, "granted")
real_tx = s._tx
def full(*a, **k):
    raise StorageError("disk_io", "disk full")
s._tx = full
try:
    s.change_consent(ConsentPurpose.EXPORT, "withdrawn")
except StorageError:
    pass
s._tx = real_tx
owner = importlib""",
    1,
)


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("os.open", ("granted", "withdrawn", "granted")),
        ("os.fdopen", ("not_asked", "withdrawn", "not_asked")),
        ("os.replace", ("withdrawn", "withdrawn", "granted")),
    ],
)
def test_a_second_withdrawal_that_is_interrupted_leaves_the_first(tmp_path, step, expected):
    root = tmp_path / "store"
    run_child(SECOND_WITHDRAWAL, str(root), ANALYTICS.value, PATHS, step, "before")
    assert list(kept_beside(root)) == ["export"]
    store = reopened(root)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == expected
    assert beside(root) == []
    store.close()


@pytest.mark.parametrize("at", ["settle_all", "end_grants"])
def test_a_start_that_is_killed_leaves_an_interrupted_file_to_the_next(tmp_path, at):
    root = tmp_path / "store"
    run_child(CHILD, str(root), ANALYTICS.value, PATHS, "os.replace", "before")
    run_child(REOPENING_CHILD, str(root), at)
    assert len(beside(root)) == 1
    store = reopened(root)
    assert (status(store), status(store, STORAGE)) == ("withdrawn", "granted")
    assert beside(root) == []
    store.close()


def test_an_interrupted_file_that_cannot_be_removed_does_not_end_a_later_consent(tmp_path, monkeypatch):
    waiting(tmp_path)
    os.replace(tmp_path / W.FILE_NAME, tmp_path / f".{W.FILE_NAME}.tmp-4711")
    real = Path.unlink

    def denied(path: Path, missing_ok: bool = False) -> None:
        if path.name.endswith(".tmp-4711"):
            raise PermissionError(13, "in use")
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", denied)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    assert store.withdrawals.above(ANALYTICS) == 5
    granted = store.change_consent(ANALYTICS, "granted")
    store.close()
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS) == granted
    store.close()


def test_the_higher_of_two_entries_counts(tmp_path):
    waiting(tmp_path)
    (tmp_path / f".{W.FILE_NAME}.tmp-4711").write_bytes(signed('{"analytics": 1, "export": 1}'))
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "withdrawn", "granted")
    store.close()


@pytest.mark.parametrize("damaged", ["the file", "the interrupted one"])
def test_a_sound_file_does_not_make_up_for_a_damaged_one(tmp_path, damaged):
    sound = waiting(tmp_path)
    interrupted = tmp_path / f".{W.FILE_NAME}.tmp-4711"
    contents = (b"{", sound) if damaged == "the file" else (sound, b"{")
    for path, content in zip((tmp_path / W.FILE_NAME, interrupted), contents, strict=True):
        path.write_bytes(content)
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT), status(store, STORAGE)) == ("withdrawn", "not_asked", "not_asked")
    assert beside(tmp_path) == []
    store.close()


# -------------------------------------------------------------------------------------- what cannot be read just now
@pytest.mark.parametrize("what", ["the file", "the directory", "the drive"])
def test_what_cannot_be_read_now_is_neither_absent_nor_damaged(tmp_path, monkeypatch, what):
    raw = waiting(tmp_path)
    denied = PermissionError(errno.EACCES, "in use")
    if what == "the drive":
        denied = OSError(errno.EACCES, "not ready", None, 21)
    real_open, real_list, real_exists = Path.open, os.listdir, Path.exists

    def opened(path: Path, *a: Any, **k: Any) -> Any:
        if path.name == W.FILE_NAME:
            raise denied
        return real_open(path, *a, **k)

    def listed(path: Any) -> Any:
        if Path(path) == tmp_path:
            raise denied
        return real_list(path)

    with monkeypatch.context() as m:
        if what == "the directory":
            m.setattr(os, "listdir", listed)
        else:
            m.setattr(Path, "open", opened)
        if what == "the drive":  # pathlib answers "does not exist"
            m.setattr(Path, "exists", lambda path: path.name != W.FILE_NAME and real_exists(path))
        with pytest.raises(StorageError) as e:
            reopened(tmp_path)
        assert e.value.code == "withdrawals_unavailable"
    assert (tmp_path / W.FILE_NAME).read_bytes() == raw  # nothing was decided about it
    store = reopened(tmp_path)
    assert (status(store), status(store, EXPORT)) == ("withdrawn", "granted")
    store.close()


def test_something_else_in_the_place_of_an_interrupted_file_keeps_the_store_closed(tmp_path):
    waiting(tmp_path)
    (tmp_path / f".{W.FILE_NAME}.tmp-4711").mkdir()
    with pytest.raises(StorageError) as e:
        reopened(tmp_path)
    assert e.value.code == "withdrawals_unavailable"
    (tmp_path / f".{W.FILE_NAME}.tmp-4711").rmdir()
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


# ------------------------------------------------------------------------------------------- the same after an error
def test_a_withdrawal_that_fails_after_a_damaged_file_is_protected_again(tmp_path):
    waiting(tmp_path)
    (tmp_path / W.FILE_NAME).write_bytes(b"{")
    store = reopened(tmp_path)
    store.change_consent(ANALYTICS, "granted")
    withdraw_unstored(store)
    assert store.withdrawals.protected(ANALYTICS)
    abandon(store)
    store = reopened(tmp_path)
    assert status(store) == "withdrawn"
    store.close()


def test_a_kill_after_a_damaged_file_was_applied_does_not_lose_that_it_was_damaged(tmp_path):
    root = tmp_path / "store"
    run_child(CHILD, str(root), ANALYTICS.value, STORE, "TelemetryStore._tx", "fail")
    (root / W.FILE_NAME).write_bytes(b"{")
    run_child(REOPENING_CHILD, str(root), "end_grants")  # before the commit
    assert (root / W.FILE_NAME).read_bytes() == b"{"
    store = reopened(root)
    assert {status(store, p) for p in ConsentPurpose} == {"not_asked"}
    store.close()


def test_the_steps_of_the_file_are_those_that_are_interrupted_here():
    """The kills above name functions of ``security/paths.py``; the module of the file must use them."""
    assert W.atomic_write_bytes.__module__ == PATHS
    assert W.__name__ == FILE
