"""Collapsible rows of the settings page."""

import pytest
from lxml import etree, html

from app import db, profiles, settings_rows
from app.main import _SETTINGS_ROWS, app
from tests.web_client import FormClient

URL = "/p/firma/nastavenia"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    path = profiles.create("Firma s. r. o.", "firma").path
    token = db.use(path)
    yield FormClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    db.release(token)


def rows(response) -> dict:
    return {d.get("id"): d for d in html.fromstring(response.text).xpath("//details[@class='setting']")}


def summary(row) -> str:
    return " ".join(row.find("summary").text_content().split())


def test_everything_is_collapsed_and_says_what_is_missing(client):
    found = rows(client.get(URL))
    assert not [i for i, row in found.items() if "open" in row.attrib]
    assert "Treba doplniť" in summary(found["firma"])
    assert "Chýba IBAN" in summary(found["banka"])
    assert "Treba nastaviť" in summary(found["email"]) and "Neposiela sa" in summary(found["zaloha"])


def test_summaries_show_the_saved_settings(client, monkeypatch):
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD", "tajne")
    db.save_settings({"company_ico": "12345678", "iban": "SK3112000000198742637541", "smtp_host": "smtp.example.sk",
                      "smtp_user": "ucto", "smtp_from": "Firma <faktury@example.sk>", "default_due_days": "21"})
    found = rows(client.get(URL))
    assert "IČO 12345678" in summary(found["firma"]) and "Treba" not in summary(found["firma"])
    assert "SK31 1200 0000 1987 4263 7541" in summary(found["banka"])
    assert "splatnosť 21 dní" in summary(found["cislovanie"])
    assert "Nastavené" in summary(found["email"]) and "Denne e-mailom na faktury@example.sk" in summary(found["zaloha"])
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD", "")
    assert "Chýba heslo" in summary(rows(client.get(URL))["email"])


def test_each_saved_field_is_in_its_row(client):
    found = rows(client.get(URL))
    for row, keys in _SETTINGS_ROWS.items():
        for key in keys:
            assert found[row].xpath(f".//*[@name='{key}']"), key
    assert {k for keys in _SETTINGS_ROWS.values() for k in keys} == set(db.DEFAULT_SETTINGS) - {"license_notice_hidden", "travel_pocket_percent"}


def test_refused_form_opens_and_marks_only_the_changed_rows(client):
    body = db.get_settings()["email_body"].replace("\n", "\r\n")  # as a browser sends it
    found = rows(client.post(URL, data={"default_due_days": "x", "company_web": "firma.sk", "email_body": body}))
    marked = {i for i, row in found.items() if "data-unsaved" in row.attrib}
    assert marked == {"cislovanie", "firma"} == {i for i, row in found.items() if "open" in row.attrib}
    assert "splatnosť 14 dní" in summary(found["cislovanie"])  # still the saved one


def test_stored_wrong_value_opens_its_row(client):
    db.save_settings({"default_due_days": "14 dní"})
    row = rows(client.get(URL))["cislovanie"]
    assert "open" in row.attrib and "data-unsaved" not in row.attrib and "Treba opraviť" in summary(row)


def test_error_opens_the_row_it_belongs_to(client):
    assert "open" in rows(client.post(URL + "/logo"))["vzhlad"].attrib
    found = rows(client.post(URL + "/gmail/heslo", data={"gmail_email": "x", "gmail_app_password": "y"}))
    assert "open" in found["email"].attrib and "open" not in found["vzhlad"].attrib


def test_every_button_outside_its_form_has_one(client):
    page = html.fromstring(client.get(URL).text)
    assert {e.get("form") for e in page.xpath("//*[@form]")} <= set(page.xpath("//form/@id"))
    assert not page.xpath("//form//form")


def test_postman_with_another_company_id_is_reported():
    from app import peppol
    connection = peppol.Connection("verteco", "id", "tajne", "0245:2120000001", "active")
    row = settings_rows._peppol(connection, peppol.connectors(), "0245:2120000002")
    assert (row.badge, row.level) == ("Zmenilo sa DIČ", "warn")


def test_tab_title_names_the_open_company(client):
    def title(url):
        return html.fromstring(client.get(url).text).findtext(".//title")

    assert title(URL) == "Nastavenia · Firma s. r. o. · Fakturácia"
    assert title("/firmy") == "Firmy · Fakturácia"


@pytest.mark.parametrize("name, letter", [("Firma s. r. o.", "F"), ("„žltý kôň“ s. r. o.", "Ž"), ("", "F")])
def test_tab_icon_shows_the_letter_of_the_open_company(client, name, letter):
    db.save_settings({"company_name": name})
    [url] = html.fromstring(client.get(URL).text).xpath("//head/link[@rel='icon']/@href")
    icon = client.get(url, follow_redirects=False)
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert etree.fromstring(icon.content).findtext("{*}text") == letter


def test_tab_icon_takes_only_a_letter_from_the_address(client):
    icon = client.get("/favicon.svg", params={"pismeno": "<script>"})
    assert etree.fromstring(icon.content).findtext("{*}text") == "S"
