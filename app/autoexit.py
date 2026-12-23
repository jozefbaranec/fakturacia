"""Ends the server started with --auto-exit once no page of the app is open.

Every page holds a WebSocket (static/presence.js). Unlike periodic requests it survives
background-tab throttling and computer sleep, and closing the tab ends it at once.
"""

from __future__ import annotations

import time
from collections.abc import Callable

GRACE = 30           # s without any page or request; covers moving between pages
STARTUP_GRACE = 120  # s for the browser to open the first page
SOCKET_PATH = "/spojenie"


class AutoExit:
    """ASGI wrapper counting the requests and WebSockets in progress."""

    def __init__(self, app, busy: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
        self.app = app
        self._busy = busy
        self._clock = clock
        self._active = 0
        self._limit = STARTUP_GRACE
        self._idle_since = clock()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        self._active += 1
        self._limit = GRACE
        try:
            await self.app(scope, receive, send)
        finally:
            self._idle_since = self._clock()
            self._active -= 1

    def expired(self) -> bool:
        if self._active or self._busy():
            self._idle_since = self._clock()
            return False
        return self._clock() - self._idle_since >= self._limit

    def watch(self, stop: Callable[[], None]) -> None:
        while not self.expired():
            time.sleep(1)
        stop()
