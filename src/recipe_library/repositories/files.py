"""Atomic file writes and path containment checks."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from recipe_library.errors import UnsafePathError

TEMP_SUFFIX = ".tmp"
# Largest single JSON record or image read out of an uploaded archive; guards against zip bombs.
MAX_ARCHIVE_MEMBER_BYTES = 32 * 1024 * 1024
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def is_temp_file(path: Path) -> bool:
    return path.name.endswith(TEMP_SUFFIX)


def _fsync_directory(directory: Path) -> None:
    # Makes the rename durable. Not every filesystem allows fsync on a directory.
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write to a temporary sibling, fsync, then atomically replace `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=TEMP_SUFFIX, dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.chmod(0o644)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_directory(path.parent)


def dump_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, dump_json(value))


def read_json(path: Path) -> Any:
    with path.open("rb") as handle:
        return json.loads(handle.read().decode("utf-8-sig"))


def read_zip_member(archive: zipfile.ZipFile, name: str, limit: int = MAX_ARCHIVE_MEMBER_BYTES) -> bytes:
    """Read one archive member into memory, refusing anything that would unpack beyond `limit`."""
    size = archive.getinfo(name).file_size
    if size > limit:
        raise ValueError(f"{name} unpacks to {size} bytes, which is over the {limit} byte limit")
    return archive.read(name)


def check_relative_path(relative: str) -> PurePosixPath:
    """Reject anything that is not a plain forward-slash relative path without `..`."""
    if (
        not relative
        or "\x00" in relative
        or "\\" in relative
        or relative.startswith("/")
        or _DRIVE_PREFIX.match(relative)
    ):
        raise UnsafePathError(f"not a safe relative path: {relative!r}")
    pure = PurePosixPath(relative)
    if any(part in {"..", "."} for part in pure.parts) or not pure.parts:
        raise UnsafePathError(f"not a safe relative path: {relative!r}")
    return pure


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve `relative` under `root`, following symlinks, and refuse anything that lands outside."""
    check_relative_path(relative)
    resolved_root = root.resolve()
    candidate = (resolved_root / relative).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise UnsafePathError(f"path escapes the library: {relative!r}")
    return candidate
