"""Host and form protection for the local web interface."""

import os
import re
import secrets
from ipaddress import IPv6Address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import PlainTextResponse, Response
from starlette.websockets import WebSocket

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_AUTHORITY = re.compile(r"(\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]+)(?::([0-9]{1,5}))?")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_FORBIDDEN = "Formulár nebolo možné bezpečne odoslať. Otvor ho znova vo Fakturácii a zopakuj akciu."
CSRF_FIELD = "_csrf"


def _hostname(host: str) -> str:
    host = host.strip("[]").lower()
    return IPv6Address(host).compressed if ":" in host else host


def allowed_hosts(bind_host: str = "") -> set[str]:
    hosts = os.environ.get("FAKTURACIA_ALLOWED_HOSTS", "").split(",")
    hosts.append(bind_host)
    return _LOCAL_HOSTS | {
        _hostname(host.strip()) for host in hosts
        if host.strip() not in ("", "0.0.0.0", "::", "[::]")
    }


def _origin(scheme: str, authority: str, hosts: set[str]) -> str | None:
    match = _AUTHORITY.fullmatch(authority)
    if scheme not in ("http", "https") or not match:
        return None
    try:
        host = _hostname(match[1])
    except ValueError:
        return None
    port = int(match[2]) if match[2] else None
    if host not in hosts or (port is not None and not 1 <= port <= 65535):
        return None
    address = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{scheme}://{address}{suffix}"


class LocalHostMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        host_headers = request.headers.getlist("host")
        hosts = request.app.state.allowed_hosts
        origin = _origin(scope["scheme"], host_headers[0], hosts) if len(host_headers) == 1 else None
        if origin is None:
            response = PlainTextResponse("Nepovolená adresa aplikácie.", status_code=400)
            return await response(scope, receive, send)
        request.state.origin = origin
        await self.app(scope, receive, send)


def same_origin_socket(websocket: WebSocket) -> bool:
    """WebSockets bypass LocalHostMiddleware and browsers allow them from any site."""
    host = websocket.headers.getlist("host")
    scheme = "https" if websocket.url.scheme == "wss" else "http"
    origin = _origin(scheme, host[0], websocket.app.state.allowed_hosts) if len(host) == 1 else None
    return origin is not None and websocket.headers.getlist("origin") == [origin]


def _cookie_name(request: Request) -> str:
    return "__Host-fakturacia_csrf" if request.url.scheme == "https" else "fakturacia_csrf"


def csrf_cookie(request: Request) -> str | None:
    token = request.cookies.get(_cookie_name(request), "")
    return token if _TOKEN.fullmatch(token) else None


def set_csrf_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(
        _cookie_name(request), token, httponly=True, samesite="strict",
        secure=request.url.scheme == "https",
    )


def _same_origin(request: Request) -> bool:
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        return False
    origin = request.headers.getlist("origin")
    if origin:
        return origin == [request.state.origin]
    referer = request.headers.getlist("referer")
    if len(referer) != 1:
        return False
    try:
        url = urlsplit(referer[0])
    except ValueError:
        return False
    return _origin(url.scheme, url.netloc, request.app.state.allowed_hosts) == request.state.origin


async def protect_forms(request: Request):
    if request.method in ("GET", "HEAD", "OPTIONS"):
        yield
        return
    cookie = csrf_cookie(request)
    if not _same_origin(request) or cookie is None:
        raise HTTPException(403, _FORBIDDEN)
    async with request.form() as form:
        values = form.getlist(CSRF_FIELD)
        if (len(values) != 1 or not isinstance(values[0], str) or not _TOKEN.fullmatch(values[0])
                or not secrets.compare_digest(cookie, values[0])):
            raise HTTPException(403, _FORBIDDEN)
        yield
