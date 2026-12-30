"""Finds new releases on GitHub and hands the update over to scripts/update.py."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

from . import db, notes, tls, version

log = logging.getLogger(__name__)

PROJECT_URL = "https://github.com/jozefbaranec/fakturacia"
# Redirects to the newest release, leaving out drafts and pre-releases. Unlike the GitHub API
# it has no hourly limit, which people behind one address would share.
LATEST_URL = f"{PROJECT_URL}/releases/latest"
FEED_URL = f"{PROJECT_URL}/releases.atom"
MAX_FEED = 2_000_000  # bytes
TIMEOUT = 10
_TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)")
UPDATER = version.ROOT / "scripts" / "update.py"

INSTANCE = uuid4().hex  # tells the waiting page that a new server answers

_state_lock = Lock()
_drafts = 0  # open pages with unsaved work; changed only on the event loop


def _numbers(tag: str) -> tuple[int, ...] | None:
    match = _TAG.fullmatch(tag)
    return tuple(map(int, match.groups())) if match else None


def open_url(url: str, method: str):
    """The requests carry no data about the user, the company or this copy."""
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "fakturacia"})
    return urllib.request.urlopen(request, timeout=TIMEOUT, context=tls.context())


def latest_release() -> str:
    """Tag of the newest release."""
    with open_url(LATEST_URL, "HEAD") as response:
        url = response.url
    tag = url.removeprefix(release_url(""))
    if _numbers(tag) is None:
        raise ValueError(f"neznáme vydanie {url}")
    return tag


# ---------- state shared by all companies ----------

def _state_path() -> Path:
    return db.DATA_DIR / "aktualizacie.json"


def _result_path() -> Path:
    return db.DATA_DIR / "aktualizacia-vysledok.json"


def _notes_path() -> Path:
    return db.DATA_DIR / "novinky.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    draft.replace(path)


def _save_state(**changes) -> None:
    with _state_lock:
        _write(_state_path(), _read(_state_path()) | changes)


def enabled() -> bool:
    return _read(_state_path()).get("enabled") is not False


def set_enabled(value: bool) -> None:
    # Switching it off also hides the release found before.
    _save_state(enabled=value, **({} if value else {"latest": ""}))


def available() -> str:
    """Tag of a known release newer than this copy, otherwise an empty string."""
    if version.CURRENT.is_dev:
        return ""
    tag = _read(_state_path()).get("latest")
    found = _numbers(tag) if isinstance(tag, str) else None
    current = _numbers(f"v{version.CURRENT.version}")
    return tag if found and current and found > current else ""


def release_url(tag: str) -> str:
    return f"{PROJECT_URL}/releases/tag/{tag}"


def check_now(today: date) -> str:
    """Ask GitHub now; returns available(). Raises OSError or ValueError."""
    _save_state(checked_on=today.isoformat())
    latest = latest_release()
    _save_state(latest=latest)
    try:
        _save_notes(latest)
    except (OSError, ValueError) as exc:  # the update itself does not need them
        log.info("Poznámky k vydaniam sa nepodarilo stiahnuť: %s", exc)
    return available()


def _save_notes(latest: str) -> None:
    with open_url(FEED_URL, "GET") as response:
        found = notes.parse(response.read(MAX_FEED))
    # The feed contains pre-releases too: leave out marked tags and everything after the latest release.
    kept = [n for n in found if (numbers := _numbers(n["tag"])) and numbers <= _numbers(latest)]
    with _state_lock:
        _write(_notes_path(), {"releases": sorted(kept, key=lambda n: _numbers(n["tag"]), reverse=True)})


def release_notes() -> list[dict]:
    """Stored notes, newest first, marked as newer than this copy or belonging to it."""
    current = _numbers(f"v{version.CURRENT.version}")
    return [n | {"newer": _numbers(n["tag"]) > current,
                 "current": version.CURRENT.released is True and _numbers(n["tag"]) == current}
            for n in _read(_notes_path()).get("releases", [])]


def check_due(today: date) -> None:
    # A failed check counts too, the next one is tomorrow.
    if version.CURRENT.is_dev or not enabled() or _read(_state_path()).get("checked_on", "") >= today.isoformat():
        return
    try:
        check_now(today)
    except (OSError, ValueError) as exc:
        log.info("Nové vydanie sa nepodarilo zistiť: %s", exc)


def run_daily(stop: Event) -> None:
    while not stop.is_set():
        try:
            check_due(date.today())
        except Exception:
            log.exception("Kontrola vydaní zlyhala")
        stop.wait(60)


def last_result() -> dict:
    """How the last update ended, until the user hides it."""
    return _read(_result_path())


def forget_result() -> None:
    _result_path().unlink(missing_ok=True)


# ---------- unsaved work ----------

@contextmanager
def draft() -> Iterator[None]:
    global _drafts
    _drafts += 1
    try:
        yield
    finally:
        _drafts -= 1


def drafts_open() -> bool:
    return _drafts > 0


# ---------- installation ----------

def _updater_command(tag: str) -> list[str]:
    # Python outside .venv: Windows cannot replace the libraries of a running process.
    python = Path(getattr(sys, "_base_executable", None) or sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return [str(python), str(UPDATER), tag, "--result", str(_result_path().resolve())]


def install_and_restart(tag: str, argv: list[str]) -> None:
    """Called by app/__main__.py once the server has stopped. Does not return on macOS and Linux."""
    forget_result()
    command = _updater_command(tag)
    restart = [sys.executable, "-m", "app", *argv]
    if "--no-browser" not in argv:
        restart.append("--no-browser")  # the page that asked for the update is still open
    output = sys.stdout if sys.stdout else subprocess.DEVNULL
    if sys.stdout:
        sys.stdout.flush()

    if sys.platform == "win32":
        # The updater waits for the end of this process, which closes the pipe, and then starts the app.
        flags = subprocess.CREATE_NO_WINDOW if Path(sys.executable).name.lower() == "pythonw.exe" else 0
        subprocess.Popen([*command, "--restart", *restart], stdin=subprocess.PIPE,
                         stdout=output, stderr=subprocess.STDOUT, creationflags=flags)
        return

    # The process stays the same, so the Dock icon or the terminal keeps watching it.
    # Ctrl+C is held back meanwhile: the updater runs in its own session and must finish.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                   start_new_session=True)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    os.execv(restart[0], restart)


def download(tag: str, target: Path) -> None:
    """Save the ZIP of the release; scripts/update.py checks its content."""
    if _numbers(tag) is None:
        raise ValueError(f"neznáme vydanie {tag}")
    try:
        with open_url(f"{PROJECT_URL}/releases/download/{tag}/fakturacia.zip", "GET") as response, \
                target.open("wb") as file:
            shutil.copyfileobj(response, file)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # attached a few minutes after the release
            raise SystemExit("Súbor fakturacia.zip pri vydaní zatiaľ nie je. Skús to o chvíľu.") from exc
        raise


if __name__ == "__main__":  # used by scripts/update.py
    if sys.argv[1:2] == ["--download"]:
        download(sys.argv[2], Path(sys.argv[3]))
    else:
        print(latest_release())
