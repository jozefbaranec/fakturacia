"""TLS context for outgoing connections."""

from __future__ import annotations

import ssl

import certifi


def context() -> ssl.SSLContext:
    """Verify servers against the system certificates plus the certifi bundle.

    Windows downloads root certificates only when its own TLS library needs them, which
    Python does not trigger. On a fresh Windows the system store alone is not enough.
    The system store stays in use for company proxies and antivirus certificates.
    """
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(certifi.where())
    return ctx
