"""QR code on an issued invoice: PAY by square, the European EPC QR or none."""

import io
from datetime import date
from decimal import Decimal

import pypdf
import pytest
from lxml import html

from app import bank_payments, calc, db, invoices, payment_qr, pdf, profiles, statement, ubl
from app.main import app
from tests.web_client import FormClient

P = "/p/qr-test"
IBAN = "SK3112000000198742637541"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Moja Firma s.r.o.", "qr-test").path)
    try:
        db.save_settings({"company_name": "Žltá Firma s.r.o.", "iban": "SK31 1200 0000 1987 4263 7541",
                          "bic": "SUBASKBX"})
        client = FormClient(app)
        for name, country in (("Slovák", "SK"), ("Muster GmbH", "AT")):
            client.post(P + "/partneri/novy", data={"name": name, "country": country})
        yield client
    finally:
        db.release(token)


def _save(partner_id=2, invoice_id=None, **header):
    h = invoices.defaults_for_new(db.get_settings(), partner_id) | header
    lines = [calc.Line("Práca", Decimal("1"), "hod", Decimal("100"), Decimal("23"))]
    return invoices.load(invoices.save(invoice_id, h, lines, True))


def _form(**changes):
    return {"partner_id": "2", "number": "QR-1", "issue_date": "2026-12-20", "delivery_date": "2026-12-19",
            "due_date": "2027-01-03", "variable_symbol": "20260001", "desc": "Práca", "qty": "1", "unit": "hod",
            "price": "100", "vat": "23"} | changes


def _selected(page):
    return html.fromstring(page.text).xpath("//select[@name='qr_code']/option[@selected]/@value")


def _text(inv):
    return pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages[0].extract_text()


def test_epc_payload():
    assert payment_qr.epc_payload(
        name="Žltá Firma s.r.o.", iban="sk31 1200 0000 1987 4263 7541", bic="SUBASKBX", amount=Decimal("1234.5"),
        variable_symbol="20260001", number="FA-1",
    ).split("\n") == ["BCD", "002", "1", "SCT", "SUBASKBX", "Žltá Firma s.r.o.", IBAN, "EUR1234.50", "", "",
                      "VS20260001 Faktura FA-1"]


def test_epc_payload_limits():
    def payload(**changes):
        return payment_qr.epc_payload(**{"name": "Firma", "iban": IBAN, "amount": Decimal("1")} | changes)

    fields = payload(name="Ž" * 90, number="Č" * 200, bic="zle", variable_symbol="1").split("\n")
    assert fields[4] == "" and fields[5] == "Ž" * 70 and fields[10].startswith("VS1 Faktura Č")
    assert len("\n".join(fields).encode()) <= 331 and len(fields[10]) <= 140
    assert payload(name="A\nB", number="1\n2").split("\n")[5:] == ["A B", IBAN, "EUR1.00", "", "", "Faktura 1 2"]
    assert payload(amount=Decimal("1000000000")) is None and payload(name=" ") is None


@pytest.mark.parametrize("country,chosen,currency,expected", [
    ("SK", "", "EUR", "by_square"), ("", "", "EUR", "by_square"), ("AT", "", "EUR", "epc"), ("CZ", "", "EUR", "epc"),
    ("SK", "epc", "EUR", "epc"), ("AT", "by_square", "EUR", "by_square"), ("AT", "none", "EUR", "none"),
    ("AT", "", "CZK", "by_square"), ("AT", "epc", "CZK", "by_square"),
])
def test_suggested_format(country, chosen, currency, expected):
    assert payment_qr.suggest({"country": country, "qr_code": chosen}, currency) == expected


def test_pdf_has_the_chosen_code(client):
    epc, square, none = _save(), _save(1), _save(qr_code="none")
    assert "Európsky QR kód (EPC)" in pdf.qr_svg(epc) and "EPC QR (SEPA)" in _text(epc)
    assert "PAY by square" in pdf.qr_svg(square) and "PAY by square" in _text(square)
    assert pdf.qr_svg(none) is None and "PAY by square" not in _text(none) and "EPC QR" not in _text(none)


@pytest.mark.parametrize("language,title", [("de", "Europäischer QR-Code (EPC)"), ("en", "European QR code (EPC)")])
def test_code_is_described_in_the_language_of_the_pdf(client, language, title):
    assert title in pdf.qr_svg(_save(pdf_language=language))


def test_choice_does_not_change_xml(client):
    inv = _save(qr_code="epc")
    xml = ubl.build(inv)
    assert ubl.build(_save(invoice_id=inv.id, number=inv.number, variable_symbol=inv.variable_symbol,
                           qr_code="by_square")) == xml


def test_form_saves_edits_and_copies_the_choice(client):
    assert _selected(client.get(P + "/faktury/nova?partner_id=1")) == ["by_square"]
    assert _selected(client.get(P + "/faktury/nova?partner_id=2")) == ["epc"]
    client.post(P + "/faktury/nova", data=_form(qr_code="none"))
    assert invoices.load(1).qr_code == "none"
    client.post(P + "/partneri/2", data={"name": "Muster GmbH", "country": "AT", "qr_code": "by_square"})
    assert _selected(client.get(P + "/partneri/2")) == ["by_square"]
    assert _selected(client.get(P + "/faktury/nova?partner_id=2")) == ["by_square"]
    assert _selected(client.get(P + "/faktury/1/upravit")) == ["none"]
    assert _selected(client.get(P + "/faktury/nova?kopia=1")) == ["none"]
    client.post(P + "/faktury/1/upravit", data=_form())  # without the field the choice stays
    assert invoices.load(1).qr_code == "none"


def test_unusable_choice_is_refused(client):
    assert "iba na faktúre v eurách" in client.post(P + "/faktury/nova", data=_form(qr_code="epc", currency="CZK")).text
    assert "Neznámy formát QR kódu" in client.post(P + "/faktury/nova", data=_form(qr_code="x")).text
    assert "Neznámy formát QR kódu" in client.post(P + "/partneri/novy", data={"name": "X", "qr_code": "x"}).text
    with db.tx() as c:
        assert not c.execute("SELECT 1 FROM invoices").fetchone()


@pytest.mark.parametrize("symbol", ["20260001", "12"])
def test_payment_with_the_message_finds_its_invoice(client, symbol):
    inv = _save(variable_symbol=symbol, number="FA-X")
    message = payment_qr.epc_payload(name="F", iban=IBAN, amount=inv.payable, variable_symbol=symbol,
                                     number=inv.number).split("\n")[-1]
    assert statement._symbol(message) == symbol
    payment = bank_payments.BankPayment.__new__(bank_payments.BankPayment)
    payment.__dict__.update(variable_symbol="", message=message, currency="EUR", amount=inv.payable, assigned=[],
                            ignored=False, booked_on=date.today().isoformat())
    assert [(s.invoice.id, s.reason) for s in bank_payments.suggest(payment, [inv])] == [(inv.id, "message")]


def test_migration_keeps_by_square_on_issued_invoices(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:11])
        db.init(path, cache=False)
    conn = db.connect(path)
    conn.execute("INSERT INTO partners (name, country) VALUES ('Muster GmbH', 'AT')")
    conn.execute("INSERT INTO invoices (number, partner_id, buyer_json, supplier_json, issue_date, delivery_date, "
                 "due_date) VALUES ('1', 1, '{}', '{}', '2026-01-01', '2026-01-01', '2026-01-15')")
    conn.commit()
    conn.close()
    db.init(path, cache=False)
    conn = db.connect(path)
    assert conn.execute("SELECT qr_code FROM invoices").fetchone()[0] == "by_square"
    assert payment_qr.suggest(conn.execute("SELECT * FROM partners").fetchone()) == "epc"
    conn.close()
