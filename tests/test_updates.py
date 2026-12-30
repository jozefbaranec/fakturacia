import json
import threading
from contextlib import nullcontext
from datetime import date
from html import escape
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from lxml import html
from starlette.datastructures import State
from starlette.websockets import WebSocketDisconnect

from app import db, mailer, notes, updates, version
from app.main import app
from app.security import allowed_hosts
from app.web import templates
from tests.web_client import FormClient

TODAY = date(2026, 12, 23)
HOST = {"Host": "localhost"}  # TestClient ignores base_url for WebSockets


@pytest.fixture
def released(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)

    def set_copy(released):
        copy = version.Copy("1.1.0", released, "abc1234")
        monkeypatch.setattr(version, "CURRENT", copy)
        monkeypatch.setitem(templates.globals, "app_copy", copy)

    set_copy(True)
    return set_copy


@pytest.fixture
def github(monkeypatch, released):
    """Set the answer; an exception is raised. Collects the requests."""
    class GitHub:
        answer = "v1.2.0"
        feed = b"<feed/>"
        requests = []

        def urlopen(self, request, **kwargs):
            if request.full_url == updates.FEED_URL:
                return nullcontext(SimpleNamespace(read=lambda size: self.feed))
            self.requests.append(request)
            if isinstance(self.answer, Exception):
                raise self.answer
            return nullcontext(SimpleNamespace(url=f"{updates.PROJECT_URL}/releases/tag/{self.answer}"))

    fake = GitHub()
    fake.requests = []
    monkeypatch.setattr(updates.urllib.request, "urlopen", fake.urlopen)
    return fake


@pytest.fixture
def installed(monkeypatch, github):
    """The app as started by `python -m app`, with a new release known."""
    tags = []
    monkeypatch.setattr(app, "state", State({"allowed_hosts": allowed_hosts(), "install_update": tags.append}))
    updates.check_now(TODAY)
    return tags


@pytest.mark.parametrize("latest, offered", [
    ("v1.2.0", "v1.2.0"), ("v1.10.0", "v1.10.0"), ("v1.1.0", ""), ("v1.0.9", "")])
def test_only_a_newer_release_is_offered(github, latest, offered):
    github.answer = latest
    assert updates.check_now(TODAY) == offered
    assert (f"Vyšla verzia {latest}" in FormClient(app).get("/firmy").text) is bool(offered)


def test_checks_once_a_day_and_sends_nothing(github):
    updates.check_due(TODAY)
    updates.check_due(TODAY)
    [request] = github.requests
    assert request.full_url == updates.LATEST_URL
    assert request.data is None
    assert set(request.headers) == {"User-agent"}
    assert request.headers["User-agent"] == "fakturacia"
    updates.check_due(date(2026, 12, 24))
    assert len(github.requests) == 2


@pytest.mark.parametrize("answer", [OSError("bez siete"), TimeoutError(), "../zle", "v1.3.0-rc1", ""])
def test_failed_check_is_silent_and_keeps_the_known_release(github, answer):
    updates.check_now(TODAY)
    github.answer = answer
    updates.check_due(date(2026, 12, 24))
    updates.check_due(date(2026, 12, 24))
    assert len(github.requests) == 2
    assert updates.available() == "v1.2.0"


def test_slow_github_does_not_delay_the_exit(monkeypatch, released):
    asked, release = threading.Event(), threading.Event()

    def hang(*args, **kwargs):
        asked.set()
        release.wait(30)
        raise OSError

    monkeypatch.setattr(updates.urllib.request, "urlopen", hang)
    with FormClient(app) as client:
        assert asked.wait(5)
        assert client.get("/firmy").status_code == 200
    assert not release.is_set()
    release.set()


def test_dev_copy_is_not_checked(github, released):
    released(False)
    updates.check_due(TODAY)
    client = FormClient(app)
    client.post("/firmy/nova", data={"name": "Firma", "slug": "firma"})
    assert client.post("/p/firma/nastavenia/aktualizacie/skontrolovat").status_code == 409
    assert not github.requests
    updates._save_state(latest="v9.0.0")
    assert updates.available() == ""


def test_settings_switch_the_check_off_and_run_it_now(github):
    client = FormClient(app)
    client.post("/firmy/nova", data={"name": "Firma", "slug": "firma"})
    page = "/p/firma/nastavenia"
    assert "je zapnutá" in client.get(page).text
    updates.check_now(TODAY)
    assert "je vypnutá" in client.post(f"{page}/aktualizacie", data={"enabled": "0"}).text
    assert updates.available() == ""
    updates.check_due(date(2026, 12, 25))
    assert len(github.requests) == 1

    assert "Vyšla verzia v1.2.0" in client.post(f"{page}/aktualizacie/skontrolovat").json()["message"]
    assert "Vyšla verzia v1.2.0" in client.get(page).text
    github.answer = "v1.1.0"
    answer = client.post(f"{page}/aktualizacie/skontrolovat").json()
    assert "Máš najnovšiu verziu" in answer["message"]
    assert answer["link"] == {"url": "/p/firma/aktualizacia/novinky", "text": "Čo je nové"}
    assert "<h1>Čo je nové</h1>" in client.get(answer["link"]["url"]).text
    github.answer = OSError("bez siete")
    response = client.post(f"{page}/aktualizacie/skontrolovat")
    assert (response.status_code, "nepodarilo zistiť" in response.json()["detail"]) == (502, True)


def test_check_and_offer_work_without_a_company(installed, github):
    updates._save_state(latest="")
    client = FormClient(app)
    page = client.get("/firmy").text
    assert "Zatiaľ žiadna firma" in page and 'action="/aktualizacia/skontrolovat"' in page
    page = client.post("/aktualizacia/skontrolovat").text
    assert "Vyšla verzia v1.2.0" in page and 'action="/aktualizacia"' in page
    assert client.post("/aktualizacia", data={"tag": "v1.2.0"}).status_code == 202
    assert installed == ["v1.2.0"]
    github.answer = "v1.1.0"
    assert "Máš najnovšiu verziu." in client.post("/aktualizacia/skontrolovat").text
    github.answer = OSError("bez siete")
    assert "nepodarilo zistiť" in client.post("/aktualizacia/skontrolovat").text


def test_dev_copy_is_not_checked_without_a_company(github, released):
    released(False)
    assert "neaktualizuje" in FormClient(app).post("/aktualizacia/skontrolovat").text
    assert not github.requests


def test_install_needs_the_form_token_and_the_offered_release(installed):
    client = FormClient(app)
    form = html.fromstring(client.get("/firmy").text).xpath("//form[@action='/aktualizacia']")[0]
    assert form.fields["tag"] == "v1.2.0"
    assert client.post("/aktualizacia", data={"tag": "v1.2.0", "_csrf": "a" * 43}).status_code == 403
    assert client.post("/aktualizacia", data={"tag": "v1.3.0"}).status_code == 409
    assert installed == []
    response = client.post("/aktualizacia", data={"tag": "v1.2.0"})
    assert (response.status_code, response.json()) == (202, client.get("/aktualizacia/stav").json())
    assert installed == ["v1.2.0"]


@pytest.mark.parametrize("unverified", [True, False])
def test_copy_that_cannot_restart_itself_only_gets_instructions(installed, released, unverified):
    if unverified:
        released(None)
    else:
        del app.state.install_update
    client = FormClient(app)
    page = client.get("/firmy").text
    assert "Ako aktualizovať" in page and 'action="/aktualizacia"' not in page
    assert client.post("/aktualizacia", data={"tag": "v1.2.0"}).status_code == 409


def test_install_waits_for_a_draft_and_an_email(installed, monkeypatch):
    # One event loop for the socket and the requests.
    with FormClient(app) as client:
        with client.websocket_connect("/rozpisane", headers={**HOST, "Origin": "http://localhost"}):
            response = client.post("/aktualizacia", data={"tag": "v1.2.0"})
            assert (response.status_code, "rozpísanú" in response.json()["detail"]) == (409, True)
        assert not updates.drafts_open()

        statuses = []
        monkeypatch.setattr(mailer.gmail, "account", lambda slug: statuses.append(
            client.post("/aktualizacia", data={"tag": "v1.2.0"}).status_code))
        with pytest.raises(AttributeError):  # the fake account ends the sending
            mailer.send(settings={"email_provider": "gmail"}, slug="firma", subject="", body="", attachments=[])
        assert statuses == [409] and installed == []
        assert client.post("/aktualizacia", data={"tag": "v1.2.0"}).status_code == 202


def test_draft_socket_rejects_other_sites(released):
    with pytest.raises(WebSocketDisconnect):
        with FormClient(app).websocket_connect("/rozpisane", headers={**HOST, "Origin": "https://example.com"}):
            pass


def test_forms_with_unsaved_work_report_it_and_offer_no_update(installed):
    client = FormClient(app)
    client.post("/firmy/nova", data={"name": "Firma", "slug": "firma"})
    page = client.get("/p/firma/faktury/nova").text
    assert "draft.js" in page and 'data-draft=""' in page and "Vyšla verzia" not in page
    assert 'data-draft="open"' in client.post("/p/firma/faktury/nova", data={"number": "1"}).text


@pytest.mark.parametrize("result, text", [
    ({"ok": True, "tag": "v1.1.0", "backup": "/zalohy/x", "warning": ""}, "aktualizovaná na v1.1.0"),
    ({"ok": False, "tag": "v1.2.0", "error": "Knižnice <b>"}, "zlyhala. Knižnice &lt;b&gt;")])
def test_result_is_shown_until_hidden(released, result, text):
    updates._result_path().write_text(json.dumps(result), encoding="utf-8")
    client = FormClient(app)
    assert text in client.get("/firmy").text
    assert text not in client.post("/aktualizacia/skryt").text


def feed(**contents):
    entries = "".join(
        f'<entry><link href="{updates.PROJECT_URL}/releases/tag/{tag.replace("_", ".")}"/>'
        f"<updated>2026-12-23T08:54:14Z</updated><content type='html'>{escape(content)}</content></entry>"
        for tag, content in contents.items())
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def test_notes_of_official_releases_are_shown_newest_first_and_kept_offline(github):
    github.feed = feed(v1_0_0="<p>Prvé</p>", v1_2_0="<h2>Novinky</h2><ul><li>Rýchlejšie</li></ul>",
                       v1_1_0="<p>Druhé</p>", v1_3_0="<p>Predbežné</p>", **{"v1_2_0-rc1": "<p>Skúšobné</p>"})
    updates.check_now(TODAY)
    github.answer = OSError("bez siete")
    client = FormClient(app)
    assert 'href="/aktualizacia/novinky">Čo je nové' in client.get("/firmy").text
    page = client.get("/aktualizacia/novinky").text
    headings = [" ".join(h.text_content().split()) for h in html.fromstring(page).xpath("//main//h2")]
    assert headings == ["Verzia v1.2.0 zatiaľ nenainštalovaná", "Verzia v1.1.0 táto verzia", "Verzia v1.0.0"]
    assert "<h3>Novinky</h3><ul><li>Rýchlejšie</li></ul>" in page
    assert "23.12.2026" in page
    client.post("/firmy/nova", data={"name": "Firma", "slug": "firma"})
    assert 'href="/p/firma/faktury"' in client.get("/p/firma/aktualizacia/novinky").text


@pytest.mark.parametrize("broken", [b"", b"<html", b"<feed/>"])
def test_missing_notes_do_not_stop_the_offer(github, broken):
    github.feed = broken
    assert updates.check_now(TODAY) == "v1.2.0"
    page = FormClient(app).get("/aktualizacia/novinky")
    assert page.status_code == 200 and "ešte nestiahli" in page.text


@pytest.mark.parametrize("dirty, safe", [
    ("<p onclick='x()'>a &lt;b&gt;</p><!-- c --><script>zle()</script>d", "<p>a &lt;b&gt;</p>d"),
    ('<a href="javascript:x()">a</a> <a href="http://x.sk">b</a>', "a b"),
    ('<a href="https://x.sk/?a=1&amp;b=&quot;" onmouseover="x()">a</a>',
     '<a href="https://x.sk/?a=1&amp;b=&quot;" target="_blank" rel="noopener noreferrer">a</a>'),
    ('<img src=x onerror="x()"><div><b>tučné</b><br><strong>silné</strong></div>', "tučné<br><strong>silné</strong>"),
    ("<svg><p>x</p></svg><h1>Nadpis</h1>", "<h3>Nadpis</h3>"),
])
def test_notes_keep_only_safe_html(dirty, safe):
    assert notes.clean(dirty) == safe


def test_download_saves_the_zip_of_the_release(monkeypatch, tmp_path):
    asked = []

    def urlopen(request, **kwargs):
        asked.append(request.full_url)
        if "v1.3.0" in request.full_url:
            raise HTTPError(request.full_url, 404, "Not Found", {}, None)
        return BytesIO(b"zip")

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    updates.download("v1.2.0", tmp_path / "x.zip")
    assert (tmp_path / "x.zip").read_bytes() == b"zip"
    assert asked == [f"{updates.PROJECT_URL}/releases/download/v1.2.0/fakturacia.zip"]
    with pytest.raises(SystemExit, match="zatiaľ nie je"):
        updates.download("v1.3.0", tmp_path / "y.zip")
    with pytest.raises(ValueError):
        updates.download("../zle", tmp_path / "y.zip")
