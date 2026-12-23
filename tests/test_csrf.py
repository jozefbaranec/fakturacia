from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from lxml import html
from starlette.datastructures import State

from app import db, profiles
from app.main import app
from app.security import allowed_hosts

ORIGIN = "http://localhost:8765"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    with TestClient(app, base_url=ORIGIN) as browser:
        yield browser


def _form(client, page, action):
    response = client.get(page)
    assert response.status_code == 200
    form, = html.fromstring(response.text).xpath("//form[@action=$action]", action=action)
    return form


@pytest.mark.parametrize(("headers", "status"), [
    ({"Origin": ORIGIN}, 303),
    ({"Referer": ORIGIN + "/firmy"}, 303),
    ({"Origin": "https://example.test", "Referer": ORIGIN + "/firmy"}, 403),
    ({"Origin": "http://localhost:9876"}, 403),
    ({"Origin": "null", "Referer": ORIGIN + "/firmy"}, 403),
    ({"Referer": "https://example.test/firmy"}, 403),
    ({}, 403),
])
def test_company_form_checks_origin_and_referer(client, headers, status):
    form = _form(client, "/firmy", "/firmy/nova")
    response = client.post(
        form.action, data=dict(form.form_values()) | {"name": "Firma", "slug": "firma"},
        headers=headers, follow_redirects=False,
    )
    assert response.status_code == status
    assert profiles.exists("firma") == (status == 303)


@pytest.mark.parametrize("invalid", [None, "", "a" * 43, "á" * 43])
def test_company_form_requires_matching_token(client, invalid):
    _form(client, "/firmy", "/firmy/nova")
    fields = {"name": "Firma", "slug": "firma"}
    if invalid is not None:
        fields["_csrf"] = invalid
    assert client.post("/firmy/nova", data=fields, headers={"Origin": ORIGIN}).status_code == 403
    assert not profiles.exists("firma")


def test_form_token_requires_its_browser_cookie(client):
    form = _form(client, "/firmy", "/firmy/nova")
    client.cookies.clear()
    response = client.post(
        form.action, data=dict(form.form_values()) | {"name": "Firma", "slug": "firma"},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 403
    assert not profiles.exists("firma")


def test_partner_form_preserves_profile_prefix_and_isolation(client):
    profiles.create("Prvá firma", "prva")
    profiles.create("Druhá firma", "druha")
    path = "/p/druha/partneri/novy"
    form = _form(client, path, path)
    fields = dict(form.form_values()) | {"name": "Odberateľ druhej firmy"}
    assert client.post(form.action, data=fields, headers={"Origin": "https://example.test"}).status_code == 403
    response = client.post(form.action, data=fields, headers={"Origin": ORIGIN}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/p/druha/partneri?")
    for slug, names in (("prva", []), ("druha", ["Odberateľ druhej firmy"])):
        with closing(db.connect(profiles.path_of(slug))) as conn:
            assert [row["name"] for row in conn.execute("SELECT name FROM partners")] == names


@pytest.mark.parametrize(("host", "status"), [
    ("localhost:8765", 200),
    ("127.0.0.1", 200),
    ("[::1]:8765", 200),
    ("app.local:8765", 200),
    ("192.168.1.10:8765", 200),
    ("other.example.test", 400),
    ("localhost:123456", 400),
    ("[::1", 400),
    ("0.0.0.0:8765", 400),
])
def test_allowed_hosts(client, monkeypatch, host, status):
    monkeypatch.setenv("FAKTURACIA_ALLOWED_HOSTS", "app.local, 0.0.0.0")
    monkeypatch.setattr(app, "state", State({"allowed_hosts": allowed_hosts("192.168.1.10")}))
    assert client.get("/firmy", headers={"Host": host}).status_code == status
