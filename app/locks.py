"""Locks between processes: the application, the check in the background and the updater. The system
releases them when the process ends, so a crash leaves nothing behind. scripts/update.py has its own copy."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

CHECK = "kontrola.lock"        # the background check runs, or an update does and no check may start
DOWNLOAD = "prijate.lock"      # received documents are being downloaded


@contextmanager
def held(path: Path, wait: float = 0) -> Iterator[bool]:
    """Yields whether the lock was acquired within `wait` seconds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    with path.open("a+b") as file:
        while not (locked := _lock(file)) and time.monotonic() < deadline:
            time.sleep(0.2)
        try:
            yield locked
        finally:
            if locked:
                _unlock(file)


if sys.platform == "win32":
    import msvcrt

    def _lock(file) -> bool:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(file) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(file) -> bool:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)
