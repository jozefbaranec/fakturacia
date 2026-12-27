"""The reminder of the turnover limit from LICENSE in the invoice list."""

import re
import tomllib
from datetime import date
from pathlib import Path

import pytest
from lxml import html

from app import db, licensing, main, profiles
from app.main import app
from tests.web_client import FormClient

ROOT = Path(__file__).resolve().parents[1]
P = "/p/test"


class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2027, 1, 5)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "date", FixedDate)
    profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    return client


def issue(client, number, price, issued="2026-12-20", currency="EUR"):
    response = client.post(f"{P}/faktury/nova", follow_redirects=False, data={
        "partner_id": "1", "number": number, "issue_date": issued, "delivery_date": issued, "due_date": "2027-01-31",
        "currency": currency, "desc": ["Práca"], "qty": ["1"], "unit": ["ks"], "price": [price], "vat": ["23"]})
    assert response.status_code == 303 and "err=" not in response.headers["location"]


def shown(client):
    page = html.fromstring(client.get(f"{P}/faktury").text)
    found = page.xpath('//*[@id="license-notice"]')
    return found[0] if found else None


def test_notice_counts_last_year_without_vat_in_euro(client):
    issue(client, "A", "200000")  # with VAT it is over the limit
    issue(client, "B", "900000", currency="CZK")
    issue(client, "C", "900000", issued="2027-01-02")
    issue(client, "D", "200000", issued="2025-12-31")
    assert shown(client) is None

    issue(client, "E", "0.01")
    text = " ".join(shown(client).text_content().split())
    assert "za rok 2026" in text and "30.06.2027" in text


def test_six_months_are_not_offered_again_the_next_year(client):
    issue(client, "A", "200001", issued="2025-12-31")
    assert shown(client) is None

    issue(client, "B", "200001")
    text = " ".join(shown(client).text_content().split())
    assert "za rok 2025 aj 2026" in text and "už potrebuje licenciu" in text
    assert "30.06." not in text


def test_notice_can_be_hidden_for_the_year(client, monkeypatch):
    issue(client, "A", "200001")
    issue(client, "B", "200001", issued="2027-01-02")
    form = shown(client).xpath(".//form")[0]
    client.post(form.action, data=dict(form.form_values()))
    assert shown(client) is None

    monkeypatch.setattr(FixedDate, "today", classmethod(lambda cls: cls(2028, 1, 5)))
    assert "za rok 2026 aj 2027" in " ".join(shown(client).text_content().split())


def test_limit_matches_the_license():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert re.search(r"nepresahuje\s+([\d ]+) EUR", text)[1] == f"{licensing.LIMIT:,}".replace(",", " ")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "LicenseRef-Fakturacia"
