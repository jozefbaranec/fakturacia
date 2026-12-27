"""One check for received invoices without the server: `python -m app.check --data <folder>`.

Started by the scheduler of the system, see app/schedule.py. Only the standard library is imported
before the lock is held, because an update may be replacing the others."""

from __future__ import annotations

import argparse
import os
import socket
import time
from datetime import datetime
from pathlib import Path

from . import locks, logfile

ATTEMPTS = 4   # the network may not be ready right after the computer wakes up
PAUSE = 20     # seconds; together less than the updater waits


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.check")
    parser.add_argument("--data", type=Path, required=True)
    data = parser.parse_args(argv).data.resolve()
    if not data.is_dir():  # moved or deleted; nothing may be created in its place
        return
    os.environ["FAKTURACIA_DATA"] = str(data)  # read by app/db.py
    logfile.log_to(data / "kontrola.log")
    with locks.held(data / locks.CHECK) as free:
        if not free:
            _say("Prebieha iná kontrola alebo aktualizácia.")
        elif _server_runs(data):
            _say("Aplikácia je otvorená, kontroluje sama.")
        else:
            _check()


def _say(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M} {text}", flush=True)


def _server_runs(data: Path) -> bool:
    """app/__main__.py records the address of every server."""
    for marker in data.glob("server-*.txt"):
        try:
            host, _, port = marker.read_text(encoding="utf-8").strip().rpartition(" ")
            with socket.create_connection((host, int(port)), timeout=1):
                return True
        except (OSError, ValueError):
            continue  # left behind by a server that crashed
    return False


def _check() -> None:
    from . import notify, received

    new = 0
    for attempt in range(ATTEMPTS):
        done = received.download_all()
        new += done.new
        if not done.retry or attempt == ATTEMPTS - 1:
            break
        time.sleep(PAUSE)
    failing = received.failing_long()
    _say(f"Nové doklady: {new}." + (" Niektoré sa nepodarilo načítať." if done.failed else ""))
    if new:
        # without names and amounts, it can be seen on a locked screen
        notify.show("Nový prijatý doklad" if new == 1 else f"Nové prijaté doklady: {new}", "Nájdeš ich v časti Prijaté.")
    if failing:
        notify.show("Prijaté faktúry sa nedarí načítať", "Trvá to už viac ako deň. Otvor aplikáciu, časť Prijaté.")


if __name__ == "__main__":
    main()
