"""Safe local storage locations for the encrypted database, its key ring and its backups.

The storage directory holds sensitive data (encrypted) and the protected key ring. These checks refuse locations
where a file could be redirected or exposed without the user noticing:

* a relative path, a network (UNC) path or a path inside a version-controlled working tree (an encrypted database
  or a key ring could otherwise be staged by accident);
* a symbolic link, a Windows junction or any other reparse point at the directory or at a file the store opens
  (a planted link could redirect a write to another location).

Directories are created with mode 0o700. On Windows that mode is ignored; the directory inherits the access control
list of its parent, which for the default location (``%LOCALAPPDATA%``) grants access to the user, SYSTEM and
administrators only. The store never widens permissions.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Final

#: Windows FILE_ATTRIBUTE_REPARSE_POINT (junctions, symbolic links, mount points).
_FILE_ATTRIBUTE_REPARSE_POINT: Final = 0x400


class UnsafeStoragePathError(RuntimeError):
    """A storage location was refused. ``code`` is stable; the message never contains file content."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def default_storage_dir() -> Path:
    """The per-user local application-data directory (Windows ``%LOCALAPPDATA%``; not created here). Elsewhere
    the storage directory must be configured explicitly."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise UnsafeStoragePathError(
            "storage_dir_unavailable", "LOCALAPPDATA is not set; configure the storage directory explicitly"
        )
    return Path(base) / "AURALIS" / "backend"


def is_link_or_reparse_point(path: Path) -> bool:
    """True for a symbolic link, a junction or any other reparse point (never follows the link)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _inside_working_tree(path: Path) -> bool:
    return any((p / ".git").exists() for p in (path, *path.parents))


def check_storage_dir(path: Path) -> Path:
    """Validate (and create) the storage directory. Returns the absolute path."""
    validate_storage_dir(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def validate_storage_dir(path: Path) -> Path:
    """The checks of ``check_storage_dir`` without creating anything (for read-only maintenance commands)."""
    if not path.is_absolute():
        raise UnsafeStoragePathError("storage_dir_not_absolute", "the storage directory must be an absolute path")
    text = str(path)
    if text.startswith(("\\\\", "//")):
        raise UnsafeStoragePathError("storage_dir_network_path", "a network (UNC) storage path is refused")
    if is_link_or_reparse_point(path):
        raise UnsafeStoragePathError("storage_dir_is_link", "the storage directory is a link or reparse point")
    if _inside_working_tree(path):
        raise UnsafeStoragePathError(
            "storage_dir_in_working_tree", "the storage directory is inside a version-controlled working tree"
        )
    if path.exists() and not path.is_dir():
        raise UnsafeStoragePathError("storage_dir_not_directory", "the storage path is not a directory")
    return path


def check_file(path: Path) -> Path:
    """A file the store opens or replaces must not be a link or reparse point, and its directory must not be one."""
    for p in (path, path.parent):
        if is_link_or_reparse_point(p):
            raise UnsafeStoragePathError("storage_file_is_link", f"{p.name} is a link or reparse point")
    if path.exists() and not path.is_file():
        raise UnsafeStoragePathError("storage_file_not_regular", f"{path.name} is not a regular file")
    return path


def _temporary(path: Path) -> str:
    return f".{path.name}.tmp-"


def interrupted_writes(path: Path) -> list[Path]:
    """What ``atomic_write_bytes`` left beside ``path`` when its process ended before the replacement: whole, partial
    or empty. ``OSError`` if the directory cannot be read."""
    return [path.with_name(name) for name in sorted(os.listdir(path.parent)) if name.startswith(_temporary(path))]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` so that a crash leaves either the old or the new content, never a mixture:
    write a temporary file in the same directory, flush it to disk, then replace the target."""
    check_file(path)
    tmp = path.with_name(f"{_temporary(path)}{os.getpid()}")
    check_file(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
