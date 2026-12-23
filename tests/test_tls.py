import http.client
import ssl

import pytest

from app import registry, tls, vies


@pytest.fixture
def empty_system_store(monkeypatch):
    """A fresh Windows: the system store does not have the needed root certificates yet."""
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self, purpose=None: None)


def _assert_verifies(ctx):
    assert ctx is not None
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    names = {value for cert in ctx.get_ca_certs() for rdn in cert["subject"] for _, value in rdn}
    # the roots of ec.europa.eu and api.statistics.sk
    assert {"GlobalSign Root R46", "Sectigo Public Server Authentication Root R46"} <= names


def test_context_works_without_system_roots(empty_system_store):
    _assert_verifies(tls.context())


def test_lookups_use_the_context(empty_system_store, monkeypatch):
    seen = []

    class Connection:
        def __init__(self, host, timeout=None, context=None):
            seen.append(context)
            raise OSError("stop")

    def urlopen(req, timeout=None, context=None):
        seen.append(context)
        raise OSError("stop")

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(registry.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(registry, "_cooldown", {})
    assert vies.check("SK1234567890").valid is None
    with pytest.raises(registry.RegistryError):
        registry._get_json(registry.RPO_URL, {"q": "x"})
    assert len(seen) == 2
    for ctx in seen:
        _assert_verifies(ctx)
