"""Pages remember their last filters.

A page marks its filters in the signature, e.g. year: Filter = "". When the address leaves one out, the page
gets the last value used in this browser. An empty value is a choice too, e.g. all years, so links
and forms that change a filter must always send it.
"""
from __future__ import annotations

from typing import Annotated, get_args, get_type_hints
from urllib.parse import parse_qsl, urlencode

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

REMEMBERED = object()
Filter = Annotated[str, REMEMBERED]  # another type: Annotated[int, REMEMBERED]

_MAX_AGE = 365 * 24 * 3600
_MAX_LENGTH = 1000  # browsers refuse cookies over 4 kB


def names(endpoint) -> list[str]:
    """Names of the filters of a page."""
    hints = get_type_hints(endpoint, include_extras=True)
    return [name for name, hint in hints.items() if any(extra is REMEMBERED for extra in get_args(hint)[1:])]


def _with_query(request: Request, query: list[tuple[str, str]]) -> Request:
    return Request(dict(request.scope, query_string=urlencode(query).encode()), request.receive)


class FilterRoute(APIRoute):
    """Fills in the remembered filters before the page runs and stores the used ones after it succeeds."""

    def get_route_handler(self):
        handler = super().get_route_handler()
        filters = names(self.endpoint)
        if not filters:
            return handler
        cookie = "filtre" + self.path.replace("/", "_")

        async def remembering(request: Request):
            given = request.query_params.multi_items()
            used = {name: request.query_params[name] for name in filters if name in request.query_params}
            stored = {k: v for k, v in parse_qsl(request.cookies.get(cookie, ""), keep_blank_values=True) if k in filters}
            missing = {k: v for k, v in stored.items() if k not in used}
            try:
                response = await handler(_with_query(request, given + list(missing.items())))
                used |= missing
            except (HTTPException, RequestValidationError):
                if not missing:
                    raise
                response = await handler(request)  # a remembered value is no longer valid, e.g. a deleted vehicle
            value = urlencode(used)
            if used != stored and response.status_code < 400 and len(value) <= _MAX_LENGTH:
                # only for this page of this company
                response.set_cookie(cookie, value, max_age=_MAX_AGE, httponly=True, samesite="lax",
                                    path=request.scope.get("root_path", "") + self.path)
            return response

        return remembering
