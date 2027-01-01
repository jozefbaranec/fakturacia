"""Lists remember their last filters (app/filters.py)."""

from datetime import date

import pytest
from fastapi.responses import HTMLResponse
from lxml import html

from app import db, filters, logbook, profiles, travel
from app.filters import FilterRoute
from app.main import app
from tests.web_client import FormClient

# Query parameters of pages that open something once and are not filters.
NOT_FILTERS = {
    "/faktury/nova": {"partner_id", "kopia"},
    "/faktury/{invoice_id}/odoslat": {"jazyk"},
    "/banka/{transaction_id}": {"faktura"},
    "/historia": {"strana"},
    "/cesty": {"mesiac"},  # the month to unfold
    "/cesty/kniha-jazd/doplnit": {"auto", "mesiac"},
    "/cesty/pravidelne": {"pouzit"},
    "/cesty/blocky": {"priradene"},  # links to receipts mean the waiting ones
    "/cesty/nova": {"mesiac", "kopia", "blocky", "den", "vozidlo", "trasa"},
    "/cesty/nova/blocky": {"blocky", "od", "do", "vlastne", "cele", "pridane"},
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    profiles.create("Iná", "ina")
    token = db.use(profiles.create("Firma", "firma").path)
    yield FormClient(app)
    db.release(token)


def selected(response, name="year"):
    assert response.status_code == 200
    return html.fromstring(response.text).xpath(f'//select[@name="{name}"]/option[@selected]/@value')


def test_every_filter_is_remembered():
    """A new page or parameter fails here until it is marked as a filter or listed above."""
    pages = [r for r in app.routes if isinstance(r, FilterRoute) and "GET" in r.methods and r.response_class is HTMLResponse]
    assert len(pages) > 10
    unmarked = {}
    for page in pages:
        query = {p.name for p in page.dependant.query_params}
        if missing := query - set(filters.names(page.endpoint)) - NOT_FILTERS.get(page.path, set()):
            unmarked[page.path] = missing
    assert not unmarked


def test_invoice_filters_are_remembered_per_company(client):
    url = "/p/firma/faktury"
    client.post("/p/firma/partneri/novy", data={"name": "Zákazník"})
    this_year = str(date.today().year)
    assert selected(client.get(url)) == [this_year]
    page = html.fromstring(client.get(url, params={"status": "unpaid", "year": "", "q": "abc"}).text)
    for address in (url, url + "?msg=Hotovo"):
        page = client.get(address)
        assert selected(page) == [""]
        page = html.fromstring(page.text)
        assert page.xpath('//input[@name="q"]/@value') == ["abc"]
        assert page.xpath('//div[@class="tabs"]/a[@class="on"]/text()') == ["Neuhradené"]
    assert selected(client.get("/p/ina/faktury")) == [this_year]
    # one filter from the address, the others from memory; an empty one clears
    page = html.fromstring(client.get(url, params={"q": ""}).text)
    assert page.xpath('//input[@name="q"]/@value') == [""]
    assert page.xpath('//div[@class="tabs"]/a[@class="on"]/text()') == ["Neuhradené"]
    assert html.fromstring(client.get(url).text).xpath('//input[@name="q"]/@value') == [""]


def test_tabs_can_be_switched_back(client):
    for url in ("/p/firma/partneri", "/p/firma/faktury"):
        tabs = html.fromstring(client.get(url).text).xpath('//div[@class="tabs"]/a')
        assert len(tabs) >= 2
        for tab in reversed(tabs):
            client.get(tab.get("href"))
            [on] = html.fromstring(client.get(url).text).xpath('//div[@class="tabs"]/a[@class="on"]')
            assert on.text == tab.text


def test_trips_keep_the_year_without_the_opened_month(client, monkeypatch):
    url = "/p/firma/cesty"
    travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})
    monkeypatch.setattr(travel, "years", lambda: {"2025", "2026"})
    client.get(url, params={"year": "2025", "osoba": ""})
    assert selected(client.get(url)) == ["2025"]
    assert selected(client.get(url, params={"mesiac": "2026-03"})) == ["2026"]
    assert selected(client.get(url)) == ["2025"]


def test_deleted_vehicle_does_not_break_the_logbook(client):
    url = "/p/firma/cesty/kniha-jazd"
    first, second = (logbook.save_car(None, {"name": f"Auto {n}", "plate": f"BA00{n}AA", "started_on": "2026-01-01", "started_km": "100"})
                     for n in (1, 2))
    client.get(url, params={"auto": second, "mesiac": "2026-03"})
    page = client.get(url)
    assert selected(page, "auto") == [str(second)] and "marec 2026" in page.text
    logbook.delete_car(second)
    assert selected(client.get(url), "auto") == [str(first)]
    assert client.get(url, params={"auto": second}).status_code == 404


def test_new_partner_is_not_hidden_by_the_last_search(client):
    client.get("/p/firma/partneri", params={"q": "niečo iné"})
    assert "Nový zákazník" in client.post("/p/firma/partneri/novy", data={"name": "Nový zákazník"}).text
