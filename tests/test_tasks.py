"""Tasks of a company (app/tasks.py)."""

import pytest
from lxml import html

from app import db, history, profiles, tasks
from app.main import app
from tests.web_client import FormClient

URL = "/p/firma/ulohy"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    profiles.create("Iná", "ina")
    token = db.use(profiles.create("Firma", "firma").path)
    yield FormClient(app)
    db.release(token)


def shown(response) -> list[str]:
    assert response.status_code == 200
    return [p.text for p in html.fromstring(response.text).xpath('//p[@class="task-text"]')]


def count(client, company="firma") -> list[str]:
    return html.fromstring(client.get(f"/p/{company}/faktury").text).xpath('//span[@title="Otvorené úlohy"]/text()')


def test_task_from_adding_to_deleting(client):
    assert shown(client.post(URL, data={"text": " Zavolať\r\n<b>účtovníkovi</b> "})) == ["Zavolať\n<b>účtovníkovi</b>"]
    assert shown(client.post(URL, data={"text": "Druhá"})) == ["Druhá", "Zavolať\n<b>účtovníkovi</b>"]
    assert count(client) == ["2"]
    assert shown(client.post(f"{URL}/1", data={"text": "Prvá"})) == ["Druhá", "Prvá"]
    assert shown(client.post(f"{URL}/1/stav", data={"done": "1"})) == ["Druhá"]
    assert shown(client.get(URL, params={"stav": "done"})) == ["Prvá"]
    # a new task is visible even when the done ones were shown last
    assert shown(client.post(URL, data={"text": "Tretia"})) == ["Tretia", "Druhá"]
    client.post(f"{URL}/1/stav", data={"done": "0"})
    assert shown(client.post(f"{URL}/2/zmazat")) == ["Tretia", "Prvá"]


def test_tasks_belong_to_one_company(client):
    client.post(URL, data={"text": "Iba tu"})
    assert shown(client.get("/p/ina/ulohy")) == []
    assert (count(client), count(client, "ina")) == (["1"], [])


def test_empty_text_changes_nothing(client):
    client.post(URL, data={"text": "Prvá"})
    for url in (URL, f"{URL}/1"):
        page = client.post(url, data={"text": " \r\n "})
        assert "Napíš text úlohy" in page.text and shown(page) == ["Prvá"]


def test_missing_task(client):
    for url, data in ((f"{URL}/9", {"text": "x"}), (f"{URL}/9/stav", {"done": "1"}), (f"{URL}/9/zmazat", {})):
        assert client.post(url, data=data).status_code == 404


def test_finished_twice_keeps_the_first_time(client, monkeypatch):
    task_id = tasks.add("Prvá")
    for now in ("2027-01-02T10:00:00", "2027-01-03T10:00:00"):
        monkeypatch.setattr(tasks, "_now", lambda: now)
        tasks.set_done(task_id, True)
    assert tasks.find("done")[0]["done_at"] == "2027-01-02T10:00:00"


def test_deleted_task_can_be_returned(client):
    client.post(URL, data={"text": "Prvá\núloha"})
    client.post(f"{URL}/1/zmazat")
    [change] = history.find("ulohy")[0][:1]
    assert (change.label, change.subject) == ("Zmazanie úlohy", "Úloha Prvá úloha")
    client.post(f"/p/firma/historia/{change.id}/vratit")
    assert shown(client.get(URL)) == ["Prvá\núloha"]


def test_panel_over_other_pages(client):
    """What tasks.js relies on."""
    page = html.fromstring(client.get("/p/firma/faktury").text)
    assert page.xpath("//header//a[@data-tasks]/@href") == [URL]
    assert page.xpath('//script[contains(@src, "tasks.js")]')
    page = html.fromstring(client.get(URL).text)
    assert not page.xpath('//script[contains(@src, "tasks.js")]')
    content, = page.xpath("//*[@data-tasks-content]")
    assert content.xpath('.//form[contains(@class, "task-new")]//textarea[@name="text"]')
    assert "tasks.js" not in client.get("/firmy").text
