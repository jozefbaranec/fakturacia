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
