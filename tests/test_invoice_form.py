"""Invoice validation must preserve the draft and leave persisted data intact."""

from dataclasses import replace
from decimal import Decimal

import pytest
from lxml import html

from app import calc, db, invoices, profiles, ubl
from app.main import app
from tests.web_client import FormClient


@pytest.fixture
def company(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    profile = profiles.create("Test formulára", "form-test")
    token = db.use(profile.path)
    try:
        client = FormClient(app, raise_server_exceptions=False)
        prefix = "/p/form-test/faktury"
        client.post("/p/form-test/partneri/novy", data={"name": "Odberateľ"})
        yield client, prefix
    finally:
        db.release(token)


def _draft():
    return {
        "partner_id": "1", "number": "TEST-20", "issue_date": "2026-12-20",
        "delivery_date": "2026-12-19", "due_date": "2027-01-03",
        "variable_symbol": "20001", "constant_symbol": "0308", "currency": "EUR",
        "advance_amount": "1,23", "vat_regime": "domestic", "vat_text": "Text <1>", "pdf_language": "de",
        "qr_code": "by_square",
        "buyer_reference": 'Zmluva "A" & B', "order_reference": "OBJ-20",
        "note": "Poznámka <test>\nDruhý riadok", "footer_note": "Ďakujeme & dovidenia",
        "desc": [" Práca <vývoj> ", "Licencia", ""],
        "qty": [" 1,500 ", "", ""], "unit": ["hod", "ks", "ks"],
        "price": ["0,125", "100", ""], "vat": ["23", "0", "19"],
    }


def _form_values(response):
    document = html.fromstring(response.text)
    values = {}
    for name, value in document.forms[0].form_values():
        if name in {"desc", "qty", "unit", "price", "vat"}:
            values.setdefault(name, []).append(value)
        else:
            values[name] = value
    return document, values


def _database_dump():
    with db.tx() as c:
        return list(c.iterdump())


@pytest.mark.parametrize("editing", [False, True], ids=["create", "edit"])
@pytest.mark.parametrize("field", ["price", "qty"])
@pytest.mark.parametrize("row", [0, 1], ids=["first-item", "later-item"])
def test_invalid_number_preserves_draft_and_can_be_corrected(company, editing, field, row):
    client, prefix = company
    url = prefix + "/nova"
    if editing:
        response = client.post(url, data=_draft(), follow_redirects=False)
        assert response.status_code == 303
        url = prefix + "/1/upravit"

    draft = _draft()
    if editing:
        draft.update(number="TEST-20-UPRAVA", refresh_snapshots="1")
    draft[field][row] = "abc"
    before = _database_dump()

    response = client.post(url, data=draft, follow_redirects=False)
    assert response.status_code == 200, response.text
    document, preserved = _form_values(response)
    assert preserved == draft | {"_csrf": client.form_token}  # Includes every header, blank row and checkbox.
    assert _database_dump() == before
    invalid = document.xpath('//*[@aria-invalid="true"]')
    assert len(invalid) == 1 and invalid[0].get("name") == field
    error_id = invalid[0].get("aria-describedby")
    assert error_id == f"{field}-error-{row}"
    assert "zadaj platné číslo" in document.get_element_by_id(error_id).text_content()

    preserved[field][row] = "2,5"
    response = client.post(url, data=preserved, follow_redirects=False)
    assert response.status_code == 303, response.text
    saved = invoices.load(1)
    assert saved.number == draft["number"]
    assert saved.note == draft["note"]
    assert len(saved.items) == 2
    column = "quantity" if field == "qty" else "unit_price"
    assert calc.dec(saved.items[row][column]) == calc.dec("2,5")


@pytest.mark.parametrize("field,value", [
    ("price", '\"><script>alert("test")</script>&'),
    ("qty", "NaN"), ("price", "Infinity"), ("vat", "abc"),
    ("vat", "sNaN"), ("qty", "-Infinity"), ("price", "1e1000"), ("qty", "1e-1000"),
])
def test_invalid_numbers_are_escaped_and_not_persisted(company, field, value):
    client, prefix = company
    draft = _draft()
    draft[field][1] = value
    before = _database_dump()
    response = client.post(prefix + "/nova", data=draft, follow_redirects=False)
    assert response.status_code == 200, response.text
    document, preserved = _form_values(response)
    assert preserved == draft | {"_csrf": client.form_token}
    assert document.xpath('//*[@aria-invalid="true"]')[0].get("name") == field
    assert not document.xpath('//script[not(@src)]')
    assert _database_dump() == before
    assert client.get(prefix).status_code == 200


@pytest.mark.parametrize("editing", [False, True], ids=["create", "edit"])
@pytest.mark.parametrize("field,value,label", [
    ("issue_date", "2026-02-29", "vystavenia"),
    ("delivery_date", "2026-04-31", "dodania"),
    ("due_date", "nonsense", "splatnosti"),
])
def test_invalid_dates_leave_invoices_unchanged(company, editing, field, value, label):
    client, prefix = company
    assert client.post(prefix + "/nova", data=_draft(), follow_redirects=False).status_code == 303
    draft = _draft() | {"number": "INVALID-DATE", field: value}
    before = _database_dump()

    url = prefix + ("/1/upravit" if editing else "/nova")
    response = client.post(url, data=draft, follow_redirects=False)
    assert response.status_code == 200
    assert f"Zadaj platný dátum {label}." in response.text
    _, preserved = _form_values(response)
    assert preserved == draft | {"_csrf": client.form_token}
    assert _database_dump() == before
    invoice_list = client.get(prefix, params={"year": "2026"})
    assert invoice_list.status_code == 200
    assert "<b>TEST-20</b>" in invoice_list.text


@pytest.mark.parametrize("field,value", [
    ("quantity", Decimal("sNaN")),
    ("unit_price", Decimal("Infinity")),
    ("vat_rate", Decimal("-Infinity")),
    ("unit_price", Decimal("1e1000")),
    ("quantity", Decimal("1e-1000")),
    ("issue_date", "2026-02-29"),
    ("delivery_date", "2026-04-31"),
    ("due_date", "nonsense"),
])
def test_domain_save_rejects_invalid_data(company, field, value):
    header = invoices.defaults_for_new(db.get_settings(), partner_id=1)
    line = calc.Line("Práca", Decimal("1"), "hod", Decimal("100"), Decimal("23"))
    invoice_id = invoices.save(None, header, [line], True)
    invalid_header = header | {"number": "INVALID-DOMAIN"}
    if field in header:
        invalid_header[field] = value
    else:
        line = replace(line, **{field: value})
    before = _database_dump()

    for target in (None, invoice_id):
        with pytest.raises(ValueError, match="Zadaj platný dátum|zadaj platné číslo|zadaj najviac"):
            invoices.save(target, invalid_header, [line], False)
        assert _database_dump() == before


def test_save_normalizes_valid_iso_dates(company):
    client, prefix = company
    draft = _draft() | {
        "issue_date": "20240229", "delivery_date": "20240228", "due_date": "20240315",
    }
    response = client.post(prefix + "/nova", data=draft, follow_redirects=False)
    assert response.status_code == 303, response.text
    inv = invoices.load(1)
    assert (inv.issue_date, inv.delivery_date, inv.due_date) == (
        "2024-02-29", "2024-02-28", "2024-03-15",
    )


def test_settlement_validates_date_before_writing(company):
    client, prefix = company
    assert client.post(prefix + "/nova", data=_draft(), follow_redirects=False).status_code == 303
    before = _database_dump()
    url = prefix + "/1/uhrada"
    response = client.post(url, data={"paid_date": "2026-02-29"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith(prefix + "/1?err=")
    assert _database_dump() == before

    response = client.post(url, data={"paid_date": "20240229"}, follow_redirects=False)
    assert response.status_code == 303
    assert invoices.load(1).paid_date == "2024-02-29"


def test_all_numeric_errors_keep_original_row_indices(company):
    client, prefix = company
    draft = _draft()
    draft["desc"][0] = draft["price"][0] = ""  # An ignored blank row precedes the errors.
    draft["qty"][1] = draft["price"][1] = "abc"
    response = client.post(prefix + "/nova", data=draft, follow_redirects=False)
    assert response.status_code == 200, response.text
    document, preserved = _form_values(response)
    assert preserved == draft | {"_csrf": client.form_token}
    assert {el.get("aria-describedby") for el in document.xpath('//*[@aria-invalid="true"]')} == {
        "qty-error-1", "price-error-1",
    }


def test_edit_and_copy_format_stored_values_without_losing_zero_vat(company):
    client, prefix = company
    response = client.post(prefix + "/nova", data=_draft(), follow_redirects=False)
    assert response.status_code == 303
    for url in (prefix + "/1/upravit", prefix + "/nova?kopia=1"):
        response = client.get(url)
        assert response.status_code == 200
        _, values = _form_values(response)
        assert values["qty"] == ["1,5", "1"]
        assert values["price"] == ["0,125", "100,00"]
        assert values["vat"] == ["23", "0"]


def test_copy_keeps_currency(company):
    client, prefix = company
    response = client.post(prefix + "/nova", data=_draft() | {"currency": "CZK"}, follow_redirects=False)
    assert response.status_code == 303

    _, values = _form_values(client.get(prefix + "/nova?kopia=1"))
    assert values["currency"] == "CZK"
    response = client.post(prefix + "/nova", data=values, follow_redirects=False)
    assert response.status_code == 303, response.text
    copy = invoices.load(2)
    assert copy.currency == "CZK"
    xml = ubl.build(copy)
    assert b"<cbc:DocumentCurrencyCode>CZK<" in xml
    assert b'currencyID="CZK"' in xml and b"EUR" not in xml.replace(b"urn:cen.eu", b"")
