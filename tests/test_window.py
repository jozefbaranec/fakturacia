import sys
from types import SimpleNamespace

from app import window


def test_server_runs_without_a_display(monkeypatch, capsys):
    def no_display(tk):
        raise Exception("no display name")

    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace())
    monkeypatch.setattr(window, "_create", no_display)
    runs = []
    window.run(SimpleNamespace(run=lambda: runs.append(True)), "http://127.0.0.1:8765")
    assert runs == [True]
    assert "no display name" in capsys.readouterr().out
