import asyncio
import time

import pytest
import uvicorn
from starlette.datastructures import State
from starlette.websockets import WebSocketDisconnect

from app import gmail
from app.autoexit import GRACE, SOCKET_PATH, STARTUP_GRACE, AutoExit
from app.main import app
from app.security import allowed_hosts
from tests.web_client import FormClient

# TestClient ignores base_url for WebSockets
HOST = {"Host": "localhost"}


@pytest.fixture
def auto_exit(monkeypatch):
    monkeypatch.setattr(app, "state", State({"allowed_hosts": allowed_hosts(), "auto_exit": True}))


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_waits_for_browser_then_exits_after_last_page():
    clock = Clock()
    busy = False
    closing = asyncio.Event()

    async def page(scope, receive, send):
        await closing.wait()

    guard = AutoExit(page, busy=lambda: busy, clock=clock)
    clock.now = STARTUP_GRACE - 1
    assert not guard.expired()

    async def visit():
        nonlocal busy
        tabs = [asyncio.create_task(guard({"type": kind}, None, None)) for kind in ("websocket", "http")]
        await asyncio.sleep(0)
        clock.now += 10_000
        assert not guard.expired()
        closing.set()
        await asyncio.gather(*tabs)
        clock.now += GRACE - 1
        assert not guard.expired()
        busy = True  # the user is on Google's page
        clock.now += 10_000
        assert not guard.expired()
        busy = False
        clock.now += GRACE - 1
        assert not guard.expired()
        clock.now += 1
        assert guard.expired()

    asyncio.run(visit())


def test_exits_when_browser_never_comes():
    clock = Clock()
    guard = AutoExit(None, busy=lambda: False, clock=clock)
    clock.now = STARTUP_GRACE
    assert guard.expired()


def test_pages_hold_the_socket_only_with_auto_exit(monkeypatch):
    client = FormClient(app)
    assert "presence.js" not in client.get("/firmy").text
    monkeypatch.setattr(app, "state", State({"allowed_hosts": allowed_hosts(), "auto_exit": True}))
    assert "presence.js" in client.get("/firmy").text


def test_socket_accepts_own_page(auto_exit):
    with FormClient(app).websocket_connect(SOCKET_PATH, headers={**HOST, "Origin": "http://localhost"}):
        pass


def test_server_supports_websockets():
    # TestClient does not need the websockets package, the real server would only refuse the connection.
    config = uvicorn.Config(app)
    config.load()
    assert config.ws_protocol_class is not None


@pytest.mark.parametrize("headers", [
    {}, {"Origin": "https://example.com"}, {"Origin": "http://localhost:9999"},
    {"Origin": "http://example.com", "Host": "example.com"},
])
def test_socket_rejects_other_sites(auto_exit, headers):
    with pytest.raises(WebSocketDisconnect):
        with FormClient(app).websocket_connect(SOCKET_PATH, headers={**HOST, **headers}):
            pass


def test_gmail_authorization_keeps_server_running(monkeypatch):
    pending = gmail.PendingAuthorization("state", None, time.monotonic() + 60)
    monkeypatch.setattr(gmail, "_pending", {"firma": pending})
    assert gmail.authorization_pending()
    pending.used = True
    assert not gmail.authorization_pending()
    pending.used, pending.expires = False, time.monotonic() - 1
    assert not gmail.authorization_pending()
