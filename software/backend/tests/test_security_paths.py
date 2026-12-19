"""Storage location safety (security/paths.py): absolute, local, not a link, outside source checkouts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from auralis_backend.security import paths as S
from auralis_backend.security.paths import UnsafeStoragePathError, atomic_write_bytes, check_file, check_storage_dir

REPO = Path(__file__).resolve().parents[3]


def junction(link: Path, target: Path) -> None:
    import _winapi  # noqa: PLC0415 - Windows-only standard library module; creating a junction needs no privilege

    _winapi.CreateJunction(str(target), str(link))


def code(e: pytest.ExceptionInfo[UnsafeStoragePathError]) -> str:
    return e.value.code


def test_valid_directory_is_created_with_parents(tmp_path):
    target = tmp_path / "a" / "b"
    assert check_storage_dir(target) == target
    assert target.is_dir()
    assert check_storage_dir(target) == target  # idempotent


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (Path("relative/dir"), "storage_dir_not_absolute"),
        (Path("\\\\server\\share\\auralis"), "storage_dir_network_path"),
    ],
)
def test_refused_locations(path, expected):
    with pytest.raises(UnsafeStoragePathError) as e:
        check_storage_dir(path)
    assert code(e) == expected


def test_a_source_checkout_is_refused(tmp_path):
    """Checked in a scratch checkout, never in the real one: a defect (or a mutant) that skipped the check would
    otherwise create a directory inside the repository."""
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    target = checkout / "software" / "backend" / "store-here"
    with pytest.raises(UnsafeStoragePathError) as e:
        check_storage_dir(target)
    assert code(e) == "storage_dir_in_working_tree"
    assert not target.exists()


def test_this_repository_is_recognised_as_a_working_tree():
    assert (REPO / ".git").exists()
    assert S._inside_working_tree(REPO / "software" / "backend" / "store-here")  # a pure check: creates nothing


def test_a_file_in_place_of_the_directory_is_refused(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(UnsafeStoragePathError) as e:
        check_storage_dir(f)
    assert code(e) == "storage_dir_not_directory"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_links_and_junctions_are_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    junction(link, real)
    assert S.is_link_or_reparse_point(link)
    assert not S.is_link_or_reparse_point(real)
    with pytest.raises(UnsafeStoragePathError) as e:
        check_storage_dir(link)
    assert code(e) == "storage_dir_is_link"
    with pytest.raises(UnsafeStoragePathError) as e:
        check_file(link / "gateway.db")
    assert code(e) == "storage_file_is_link"


def test_symbolic_links_are_detected(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()

    class LinkStat:
        st_mode = 0o120777  # S_IFLNK
        st_file_attributes = 0

    monkeypatch.setattr(S.os, "lstat", lambda p: LinkStat())
    assert S.is_link_or_reparse_point(real)


def test_missing_paths_are_not_links(tmp_path):
    assert not S.is_link_or_reparse_point(tmp_path / "nothing")


def test_check_file_refuses_a_directory_where_a_file_belongs(tmp_path):
    (tmp_path / "gateway.db").mkdir()
    with pytest.raises(UnsafeStoragePathError) as e:
        check_file(tmp_path / "gateway.db")
    assert code(e) == "storage_file_not_regular"
    assert check_file(tmp_path / "other.db") == tmp_path / "other.db"


def test_atomic_write_replaces_and_leaves_no_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "ring.json"
    atomic_write_bytes(target, b"one")
    atomic_write_bytes(target, b"two")
    assert target.read_bytes() == b"two"
    assert [p.name for p in tmp_path.iterdir()] == ["ring.json"]

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(S.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(target, b"three")
    assert target.read_bytes() == b"two"  # the old content survives a failed write
    assert [p.name for p in tmp_path.iterdir()] == ["ring.json"]


def test_default_storage_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert S.default_storage_dir() == tmp_path / "AURALIS" / "backend"
    monkeypatch.delenv("LOCALAPPDATA")
    with pytest.raises(UnsafeStoragePathError) as e:
        S.default_storage_dir()
    assert code(e) == "storage_dir_unavailable"
