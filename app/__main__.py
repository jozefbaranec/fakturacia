"""Spustenie aplikácie: `uv run python -m app` – naštartuje server a otvorí ho v prehliadači.

Voľby: --host, --port, --no-browser, --auto-exit, --window, --log-file. Keď prehliadač nejde otvoriť automaticky,
stačí stlačiť ENTER v termináli (alebo otvoriť vypísanú adresu ručne).
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path

import uvicorn

MAX_LOG = 1_000_000  # bytes; a larger log starts over


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _open(url: str) -> bool:
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def _browser_helper(url: str, host: str, port: int, auto: bool) -> None:
    """Počká, kým server začne prijímať spojenia, otvorí prehliadač a potom
    na každý ENTER v termináli otvorí adresu znova."""
    for _ in range(200):  # najviac ~20 s
        if _port_open(host, port):
            break
        time.sleep(0.1)
    opened = auto and _open(url)
    if opened:
        print(f"\n  Fakturácia beží na {url} (otvorené v prehliadači)", flush=True)
    else:
        print(f"\n  Fakturácia beží na {url}", flush=True)
    if not sys.stdin or not sys.stdin.isatty():
        return
    print("  ENTER = otvoriť v prehliadači, Ctrl+C = ukončiť\n", flush=True)
    while True:
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError):
            return
        if line == "":  # EOF
            return
        if not _open(url):
            print(f"  Prehliadač sa nepodarilo otvoriť – otvor ručne {url}", flush=True)


def _log_to(path: Path) -> None:
    """Without a terminal (or with pythonw, where stdout is None) write the output to a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if path.exists() and path.stat().st_size > MAX_LOG else "a"
    sys.stdout = sys.stderr = path.open(mode, encoding="utf-8", buffering=1)


@contextmanager
def _recorded(host: str, port: int):
    """Lets scripts/update.py find out that a server uses the data."""
    from . import db

    marker = db.DATA_DIR / f"server-{port}.txt"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{host} {port}", encoding="utf-8")
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app", description="Fakturácia – lokálny server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="neotvárať prehliadač automaticky")
    ap.add_argument("--auto-exit", action="store_true",
                    help="ukončiť server po zavretí všetkých stránok aplikácie")
    ap.add_argument("--window", action="store_true",
                    help="zobraziť malé okno s tlačidlom na ukončenie (Windows, Linux)")
    ap.add_argument("--log-file", type=Path, help="zapisovať výstup do súboru namiesto terminálu")
    args = ap.parse_args(argv)
    if args.log_file:
        _log_to(args.log_file)

    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    authority = f"[{shown_host}]" if ":" in shown_host else shown_host
    url = f"http://{authority}:{args.port}"

    if _port_open(shown_host, args.port):
        # Server už beží (napr. v inom termináli) – len otvor prehliadač.
        print(f"Na {url} už niečo beží – server znova nespúšťam.")
        if args.no_browser or not _open(url):
            print(f"Otvor ručne {url}")
        return

    threading.Thread(
        target=_browser_helper,
        args=(url, shown_host, args.port, not args.no_browser),
        daemon=True,
    ).start()
    from .main import app
    from .security import allowed_hosts

    app.state.allowed_hosts = allowed_hosts(args.host)
    # The access log would store Google authorization codes in the file.
    options = {"host": args.host, "port": args.port, "access_log": not args.log_file}
    if args.auto_exit:
        server = _auto_exit_server(app, options)
    else:
        server = uvicorn.Server(uvicorn.Config(app, **options))
    release = ""

    def install(tag: str) -> None:
        nonlocal release
        release = tag
        server.should_exit = True

    app.state.install_update = install
    with _recorded(shown_host, args.port):
        try:
            if args.window:
                from . import window

                window.run(server, url)
            else:
                server.run()
        except KeyboardInterrupt:
            release = ""
    if not server.started:
        sys.exit(3)
    if release:
        from . import updates

        print(f"Aktualizujem na {release}.", flush=True)
        updates.install_and_restart(release, sys.argv[1:] if argv is None else argv)


def _auto_exit_server(app, options: dict) -> uvicorn.Server:
    from . import banks, gmail
    from .autoexit import AutoExit

    app.state.auto_exit = True
    guard = AutoExit(app, busy=lambda: gmail.authorization_pending() or banks.authorization_pending())
    # No pings: a sleeping tab would miss them, and a closed local connection is noticed anyway.
    server = uvicorn.Server(uvicorn.Config(guard, ws_ping_interval=None, **options))

    def stop() -> None:
        print("Žiadna stránka nie je otvorená, server sa ukončuje.", flush=True)
        server.should_exit = True

    threading.Thread(target=guard.watch, args=(stop,), daemon=True).start()
    return server


if __name__ == "__main__":
    main()
