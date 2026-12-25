import json
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from lxml import html

from app import db, feedback, mailer, updates
from app.main import app
from tests.web_client import FormClient

BUG = {"kind": "chyba", "title": "PDF sa neotvorí", "text": "Klikol som & nič.\nČakal som PDF."}


def issue(number, title, votes=0, labels=(), **more):
    return {"number": number, "title": title, "labels": [{"name": n} for n in labels],
            "reactions": {"+1": votes}, **more}


@pytest.fixture
def github(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(feedback, "_cache", None)
    fake = SimpleNamespace(answer=[], requests=[])

    def urlopen(request, **kwargs):
        fake.requests.append(request)
        if isinstance(fake.answer, Exception):
            raise fake.answer
        return nullcontext(SimpleNamespace(read=lambda size: json.dumps(fake.answer).encode()))

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    return fake


@pytest.fixture
def mailbox(monkeypatch, github):
    monkeypatch.setattr(feedback, "MAINTAINER_EMAIL", "spravca@example.com")


@pytest.fixture
def client(github):
    client = FormClient(app)
    client.post("/firmy/nova", data={"name": "Firma", "slug": "firma"})
    return client


def test_open_issues_are_listed_by_support_and_cached(github, client):
    github.answer = [issue(3, "Nová <b>funkcia</b>", 1), issue(2, "Pád", 4, ["bug"]),
                     issue(1, "Úprava kódu", 9, pull_request={})]
    page = client.get("/podnety").text
    rows = [[" ".join(td.text_content().split()) for td in tr.xpath("td")[:3]]
            for tr in html.fromstring(page).xpath("//table[@id='issues']/tbody/tr")]
    assert rows == [["Pád", "Chyba", "4"], ["Nová <b>funkcia</b>", "Návrh", "1"]]
    assert f'href="{updates.PROJECT_URL}/issues/2"' in page
    assert 'href="/p/firma/faktury"' in client.get("/p/firma/podnety").text  # keeps the company
    [request] = github.requests
    assert (request.data, set(request.headers)) == (None, {"User-agent"})


@pytest.mark.parametrize("answer", [OSError("bez siete"), {"message": "limit"}, [{"number": 1}]])
def test_report_can_be_written_when_github_does_not_answer(github, client, answer):
    github.answer = answer
    page = client.get("/podnety")
    assert page.status_code == 200
    assert "nepodarilo načítať" in page.text and 'id="feedback"' in page.text


def test_new_issue_continues_in_the_prefilled_github_form(client, monkeypatch):
    monkeypatch.setattr(feedback, "system", lambda: "macOS 15")
    response = client.post("/podnety/github", data=BUG, follow_redirects=False)
    url = urlsplit(response.headers["location"])
    assert response.status_code == 303
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{updates.PROJECT_URL}/issues/new"
    assert parse_qs(url.query) == {
        "template": ["chyba.yml"], "title": [BUG["title"]], "popis": [BUG["text"]],
        "system": ["macOS 15"], "verzia": [feedback.version.CURRENT.label]}
    location = client.post("/podnety/github", data=BUG | {"kind": "navrh"}, follow_redirects=False).headers["location"]
    assert set(parse_qs(urlsplit(location).query)) == {"template", "title", "problem"}


def test_prefilled_fields_exist_in_the_issue_forms():
    folder = updates.version.ROOT / ".github" / "ISSUE_TEMPLATE"
    for kind, fields in {"chyba": ["system", "verzia"], "navrh": []}.items():
        _, template, text = feedback.KINDS[kind]
        content = (folder / template).read_text(encoding="utf-8")
        assert all(f"id: {name}\n" in content for name in [text, *fields])


@pytest.mark.parametrize("change", [{"title": " "}, {"text": ""}, {"kind": "ine"}, {"text": "č" * 2000}])
def test_unusable_report_stays_in_the_form(client, change):
    page = client.post("/podnety/github", data=BUG | change)
    assert 'class="flash err"' in page.text
    form = html.fromstring(page.text).get_element_by_id("feedback")
    assert form.fields["title"] == (BUG | change)["title"]


def test_no_email_is_offered_without_a_mailbox(client, monkeypatch):
    monkeypatch.setattr(feedback, "MAINTAINER_EMAIL", "")
    assert "/podnety/email" not in client.get("/podnety").text
    assert client.post("/podnety/email", data=BUG).status_code == 404


def test_company_without_email_gets_a_message_to_send(github, client, mailbox):
    github.answer = [issue(7, "Zálohy & iné")]
    assert "mailto:spravca@example.com?subject=Podporujem%20%237" in client.get("/podnety").text
    for prefix in ("", "/p/firma"):
        page = html.fromstring(client.post(f"{prefix}/podnety/email", data=BUG).text)
        [link] = page.xpath("//section[@id='sprava']//a/@href")
        assert link.startswith("mailto:spravca@example.com?subject=Chyba%3A%20PDF%20sa")
        assert "%26%20ni%C4%8D.%0D%0A" in link
        assert BUG["text"] in page.xpath("//section[@id='sprava']//@data-copy")[1]


def test_company_with_email_sends_it_from_the_app(client, mailbox, monkeypatch):
    client.post("/p/firma/nastavenia", data={"smtp_host": "smtp.example.com", "smtp_bcc": "ucto@example.com"})
    monkeypatch.setattr(mailer, "setup_error", lambda settings, slug: "")
    sent = []
    monkeypatch.setattr(mailer, "send", lambda **kwargs: sent.append(kwargs))
    page = client.post("/p/firma/podnety/email", data=BUG)
    assert "správa bola odoslaná" in page.text
    [mail] = sent
    assert (mail["to"], mail["subject"]) == ("spravca@example.com", "Chyba: PDF sa neotvorí")
    assert mail["body"].startswith(BUG["text"])
    assert (mail["settings"]["smtp_bcc"], mail["attachments"]) == ("", [])

    def fail(**kwargs):
        raise OSError("spojenie zlyhalo")

    monkeypatch.setattr(mailer, "send", fail)
    page = client.post("/p/firma/podnety/email", data=BUG).text
    assert "Odoslanie zlyhalo: spojenie zlyhalo" in page and 'id="sprava"' in page
