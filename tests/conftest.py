import os
import tempfile

# Point the app at a throwaway database before anything imports app.db
os.environ["FAKTURACIA_DATA"] = tempfile.mkdtemp(prefix="fakturacia-test-")

import pytest


@pytest.fixture(autouse=True)
def no_release_check(monkeypatch):
    """The server started by TestClient checks for releases; tests must not ask GitHub."""
    from app import updates

    def fail(*args, **kwargs):
        raise OSError("bez siete")

    monkeypatch.setattr(updates.urllib.request, "urlopen", fail)


@pytest.fixture(autouse=True)
def no_failed_prices(monkeypatch):
    """A failed download of fuel prices in one test must not silence the next one."""
    from app import fuel_prices

    monkeypatch.setattr(fuel_prices, "_failed", {})


@pytest.fixture(autouse=True)
def system_commands(monkeypatch, tmp_path_factory):
    """Tests must not touch the scheduler of this computer. Returns the commands it would get."""
    from app import schedule

    commands = []
    folder = tmp_path_factory.mktemp("planovac")
    monkeypatch.setattr(schedule, "_file", lambda: folder / "sub" / "kontrola.service")
    monkeypatch.setattr(schedule, "_run", lambda *command, check=True: commands.append(command) or 0)
    return commands
