"""Walks the source tree before azcopy runs (research R8). Reads metadata only (FR-016)."""

from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


class SourceError(Exception):
    """The source root itself is missing, not a directory, or cannot be listed."""


@dataclass(frozen=True)
class SourceScan:
    file_count: int
    total_bytes: int
    skipped_symlinks: tuple[str, ...]
    unreadable: tuple[str, ...]


def _rel(root: Path, path: str) -> str:
    return Path(os.path.relpath(path, root)).as_posix()


def scan(source_path: Path | str) -> SourceScan:
    root = Path(source_path)
    if not root.is_dir():
        raise SourceError("source path is not a directory")
    try:
        os.listdir(root)
    except OSError as exc:
        raise SourceError("source path cannot be listed") from exc

    file_count = 0
    total_bytes = 0
    symlinks: list[str] = []
    unreadable: list[str] = []

    def on_error(err: OSError) -> None:
        unreadable.append(_rel(root, err.filename or str(root)))

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=on_error):
        for name in sorted(dirnames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                symlinks.append(_rel(root, full))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                unreadable.append(_rel(root, full))
                continue
            if stat.S_ISLNK(st.st_mode):
                symlinks.append(_rel(root, full))
            elif stat.S_ISREG(st.st_mode):
                file_count += 1
                total_bytes += st.st_size
            # Sockets, FIFOs and device files are not regular files and are ignored.

    for path in symlinks:
        log.warning("Symbolic link not followed", extra={"event": "scan.symlink_skipped", "path": path})

    return SourceScan(
        file_count=file_count,
        total_bytes=total_bytes,
        skipped_symlinks=tuple(sorted(symlinks)),
        unreadable=tuple(sorted(unreadable)),
    )
