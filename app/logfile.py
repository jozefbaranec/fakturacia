"""Output of a process without a terminal."""

from __future__ import annotations

import sys
from pathlib import Path

MAX_LOG = 1_000_000  # bytes; a larger log starts over


def log_to(path: Path) -> None:
    """Without a terminal (or with pythonw, where stdout is None) write the output to a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if path.exists() and path.stat().st_size > MAX_LOG else "a"
    sys.stdout = sys.stderr = path.open(mode, encoding="utf-8", buffering=1)
