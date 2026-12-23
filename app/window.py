"""Small window that shows the running app in the taskbar (Windows, Linux).

macOS does not need it, its launcher is an app of its own (scripts/install_launcher.py).
"""

from __future__ import annotations

import signal
import sys
import threading
import webbrowser

import uvicorn

from .web import BASE

NAME = "Fakturácia"
WM_CLASS = "Fakturacia"  # StartupWMClass of the Linux menu entry


def _create(tk):
    if sys.platform == "win32":
        import ctypes

        # otherwise the taskbar shows the window as Python
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("sk.fakturacia.app")
    root = tk.Tk(className=WM_CLASS)
    root.title(NAME)
    root.resizable(False, False)
    root.iconphoto(True, tk.PhotoImage(file=BASE / "static" / "icon.png").subsample(8))
    return root


def run(server: uvicorn.Server, url: str) -> None:
    """Run the server until it ends or the window is closed."""
    try:
        import tkinter as tk

        root = _create(tk)
    except Exception as exc:  # no tkinter, no display: the window is optional
        print(f"Okno aplikácie sa nedá zobraziť ({exc}), server beží bez neho.", flush=True)
        server.run()
        return

    def stop(*_) -> None:
        server.should_exit = True
        status.set("Ukončuje sa…")

    status = tk.StringVar(value="Fakturácia je spustená.")
    tk.Label(root, textvariable=status).pack(padx=32, pady=(20, 12))
    buttons = tk.Frame(root)
    buttons.pack(padx=32, pady=(0, 20))
    tk.Button(buttons, text="Otvoriť", command=lambda: webbrowser.open(url)).pack(side="left", padx=4)
    tk.Button(buttons, text="Ukončiť", command=stop).pack(side="left", padx=4)
    root.protocol("WM_DELETE_WINDOW", stop)

    # Tk needs the main thread, where uvicorn would handle the signals.
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    thread = threading.Thread(target=server.run, name="fakturacia-server")

    def watch() -> None:
        if thread.is_alive():
            root.after(300, watch)
        else:
            root.destroy()

    thread.start()
    root.iconify()
    root.after(300, watch)
    root.mainloop()
    server.should_exit = True
    thread.join()
