"""Scanners connected to the computer. Only macOS so far, through its own framework (scan_mac.js)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

SCRIPT = Path(__file__).with_name("scan_mac.js")
AVAILABLE = sys.platform == "darwin"
_busy = threading.Lock()


class ScannerError(ValueError):
    """Message for the user."""


def _run(*args: str, timeout: int):
    if not AVAILABLE:
        raise ScannerError("Skenovanie z aplikácie zatiaľ funguje iba na Macu. Sken nahraj ako súbor.")
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", str(SCRIPT), *args], capture_output=True, timeout=timeout)
        if done.returncode == 0:
            return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    raise ScannerError("Skener neodpovedá. Skús ho vypnúť a zapnúť.")


def scanners() -> list[dict]:
    """[{id, name}]"""
    return sorted(_run("list", timeout=20), key=lambda s: s["name"].casefold())


def scan(scanner_id: str) -> list[tuple[str, bytes]]:
    """Pages as (file name, JPEG). From the feeder when there is paper in it, otherwise from the glass."""
    if not _busy.acquire(blocking=False):
        raise ScannerError("Skener práve pracuje. Počkaj, kým skončí.")
    try:
        with tempfile.TemporaryDirectory(prefix="fakturacia-sken-") as folder:
            answer = _run("scan", scanner_id, folder, timeout=330)
            pages = [(f"sken {n}.jpg", Path(path).read_bytes()) for n, path in enumerate(answer["files"], 1)]
    except OSError as e:
        raise ScannerError("Sken sa nepodarilo načítať.") from e
    finally:
        _busy.release()
    if not pages:  # pages scanned before a paper jam are kept
        raise ScannerError(f"Skenovanie sa nepodarilo. {answer['error']}".strip())
    return pages
