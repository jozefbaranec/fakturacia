import json
from datetime import date
from decimal import Decimal

import pytest
from lxml import etree, html

from app import db, invoices, mailer, peppol, peppol_invoices, profiles, ubl, validate, verteco
from app.calc import Line
from app.main import app
from app.peppol import Delivery
from app.sapi import PeppolError, Sent
from tests.web_client import FormClient

TODAY = date.today().isoformat()
OWN, BUYER = "0245:2020123456", "0245:2021987654"


class Postman:
    def __init__(self):
        self.sent, self.registered, self.errors = [], True, ()
        self.answer = Sent("doc-1", True)
        self.state = Delivery("submitted", sent_at="2026-12-27T10:00:00.123456789Z", fs_state="pending")

    def send(self, access, xml, **kwargs):
        self.sent.append((xml, kwargs))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def delivery(self, access, document_id):
        if isinstance(self.state, Exception):
            raise self.state
        return self.state


@pytest.fixture(autouse=True)
def postman(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(validate, "validate", lambda xml: validate.Result())
    found = Postman()
    for name, function in {
        "login": lambda self, access: None,
        "check": lambda self, access, xml: (found.errors, ()),
        "is_registered": lambda self, access, participant: found.registered,
        "send": lambda self, access, xml, **k: found.send(access, xml, **k),
        "delivery": lambda self, access, i: found.delivery(access, i),
    }.items():
        monkeypatch.setattr(verteco.Verteco, name, function)
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"company_name": "Firma", "company_street": "Hlavná 1", "company_city": "Žilina",
                      "company_zip": "01001", "company_ico": "12345678", "company_dic": "2020123456",
                      "company_ic_dph": "SK2020123456", "iban": "SK31 1200 0000 1987 4263 7541"})
    with db.tx() as c:
        c.execute("INSERT INTO partners (name, street, city, zip, ico, dic, ic_dph, email) VALUES ('Odberateľ', "
                  "'Dlhá 5', 'Košice', '04001', '87654321', '2021987654', 'SK2021987654', 'ucto@odberatel.sk')")
    connect()
    yield found
    db.release(token)


@pytest.fixture
def client():
    return FormClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5000), follow_redirects=False)


@pytest.fixture
def emails(monkeypatch):
    sent = []

    def send(**kwargs):
        sent.append(kwargs)
        return mailer.Delivery([kwargs["to"]], [], [], {})
    monkeypatch.setattr(mailer, "send", send)
    monkeypatch.setattr(mailer, "setup_error", lambda *a: "")
    return sent


def connect(connector="verteco", state="active"):
    peppol._write("firma", peppol.Connection(connector, "id", "vpt_x", OWN, state, "", "2026-12-27T10:00"))


def invoice(number="20260001", price="100", rate="23", invoice_id=None, issued=TODAY):
    header = {"number": number, "partner_id": "1", "issue_date": issued, "delivery_date": issued, "due_date": issued,
              "variable_symbol": "1", "constant_symbol": "", "buyer_reference": "", "order_reference": "",
              "currency": "EUR", "note": "", "footer_note": ""}
    return invoices.save(invoice_id, header, [Line("Práca", Decimal(1), "ks", Decimal(price), Decimal(rate))], True)


def send(invoice_id, **kwargs):
    return peppol_invoices.send("firma", invoice_id, **kwargs)


# ---------- sending ----------

def test_sent_invoice_keeps_its_xml_and_is_locked(postman, monkeypatch):
    i = invoice()
    document = send(i)
    assert (document.state, document.fs_state, document.receiver) == ("submitted", "pending", BUYER)
    assert document.sent_at.startswith("2026-12-27T")
    [(xml, kwargs)] = postman.sent
    assert kwargs["receiver"] == BUYER
    monkeypatch.setattr(ubl, "_build", lambda inv: b"another version of the app")
    assert ubl.build(invoices.load(i)) == xml
    with pytest.raises(ValueError, match="nedá upraviť"):
        invoice(price="5", invoice_id=i)
    with pytest.raises(ValueError, match="nedá upraviť"):
        invoices.delete(i)
    with pytest.raises(PeppolError, match="už cez Peppol išla"):
        send(i)
    assert len(postman.sent) == 1


def test_unknown_result_is_repeated_with_the_same_key(postman):
    i = invoice()
    postman.answer = PeppolError("Poštár neodpovedá.", retryable=True)
    with pytest.raises(PeppolError, match="Skúsiť znova"):
        send(i)
    assert invoices.load(i).peppol.state == "sending" and invoices.load(i).locked
    postman.answer = PeppolError("Nemá prístup", status=403)  # says nothing about the first attempt
    with pytest.raises(PeppolError):
        peppol_invoices.resume("firma", i)
    assert invoices.load(i).locked
    postman.answer = Sent("doc-1", True)
    assert peppol_invoices.resume("firma", i).state == "submitted"
    assert postman.sent[0] == postman.sent[1] == postman.sent[2]
    with pytest.raises(PeppolError, match="netreba"):
        peppol_invoices.resume("firma", i)


def test_lost_details_do_not_hide_that_it_was_sent(postman):
    postman.state = PeppolError("Poštár neodpovedá.", retryable=True)
    i = invoice()
    assert send(i).state == "pending"
    postman.state = Delivery("delivered", delivered_at="2026-12-27T10:00:00Z")
    assert peppol_invoices.refresh("firma", i).state == "delivered"


@pytest.mark.parametrize("answer, state", [
    (PeppolError("Číslo je obsadené", status=409), None),
    (Sent("doc-1", False, "BR-1"), Delivery("rejected", True, "validation_failed", "BR-1")),
])
def test_invoice_refused_before_leaving_can_be_corrected(postman, answer, state):
    i = invoice()
    postman.answer, postman.state = answer, state
    with pytest.raises(PeppolError):
        send(i)
    assert invoices.load(i).peppol is None
    invoice(price="5", invoice_id=i)


def test_rejected_by_the_network_stays_locked(postman):
    postman.state = Delivery("rejected", False, "mls_rejected", "x")
    i = invoice()
    assert send(i).state == "rejected" and invoices.load(i).locked


def test_test_environment_does_not_lock(postman):
    connect("verteco-test")
    i = invoice()
    assert send(i).test
    invoice(price="5", invoice_id=i)
    connect()
    assert not send(i).test and invoices.load(i).locked


def test_unregistered_buyer_needs_a_decision(postman):
    postman.registered = False
    i = invoice()
    with pytest.raises(peppol_invoices.NotRegistered):
        send(i)
    assert not postman.sent and not invoices.load(i).peppol
    send(i, unregistered=True)
    assert len(postman.sent) == 1


@pytest.mark.parametrize("break_it, message", [
    (lambda i: connect(state="unverified"), "povolené odosielanie"),
    (lambda i: peppol.disconnect("firma"), "nie je pripojený"),
    (lambda i: invoice(price="-5", invoice_id=i), "Dobropis"),
    (lambda i: _change(i, "buyer_json", dic="123"), "10 číslic"),
    (lambda i: _change(i, "buyer_json", dic="", ic_dph=""), "chýba DIČ"),
    (lambda i: _change(i, "supplier_json", company_dic="2020000009"), "DIČ dodávateľa"),
])
def test_problems_stop_it(postman, break_it, message):
    i = invoice()
    break_it(i)
    with pytest.raises(PeppolError, match=message):
        send(i)
    assert not postman.sent


def _change(i, column, **values):
    with db.tx() as c:
        saved = json.loads(c.execute(f"SELECT {column} FROM invoices WHERE id = ?", (i,)).fetchone()[0])
        c.execute(f"UPDATE invoices SET {column} = ? WHERE id = ?", (json.dumps(saved | values), i))


@pytest.mark.parametrize("severity, rule", [("error", "BR-1"), ("warning", validate.SKIPPED)])
def test_only_fully_checked_xml_leaves(postman, monkeypatch, severity, rule):
    monkeypatch.setattr(validate, "validate",
                        lambda xml: validate.Result([validate.Issue("Peppol", rule, severity, "x")]))
    with pytest.raises(PeppolError):
        send(invoice())
    assert not postman.sent


# ---------- choice on the page ----------

def test_nothing_goes_through_peppol_without_the_choice(client, postman, emails):
    url = f"/p/firma/faktury/{invoice()}/odoslat"
    page = html.fromstring(client.get(url).text)
    assert not page.xpath("//input[@name='peppol']/@checked") and not page.xpath("//input[@name='peppol']/@disabled")
    client.post(url, data={"to": "a@b.sk", "subject": "s", "body": ""})
    assert len(emails) == 1 and not postman.sent


def test_only_peppol(client, postman, emails):
    i = invoice()
    r = client.post(f"/p/firma/faktury/{i}/odoslat", data={"peppol": "1"})
    assert r.headers["location"].startswith(f"/p/firma/faktury/{i}?msg=")
    assert len(postman.sent) == 1 and not emails
    page = client.get(f"/p/firma/faktury/{i}").text
    assert "Peppol: odoslaná" in page and "/upravit" not in page and "/zmazat" not in page
    assert "Peppol: odoslaná" in client.get("/p/firma/faktury").text
    assert "err=" in client.get(f"/p/firma/faktury/{i}/upravit").headers["location"]


def test_both_carry_the_same_xml(client, postman, emails):
    client.post(f"/p/firma/faktury/{invoice()}/odoslat",
                data={"peppol": "1", "to": "a@b.sk", "subject": "s", "body": "", "attach_xml": "1"})
    assert emails[0]["attachments"][1][1] == postman.sent[0][0]


def test_language_of_a_locked_invoice_can_change_but_not_its_xml(client, postman, emails):
    i = invoice()
    client.post(f"/p/firma/faktury/{i}/odoslat",
                data={"peppol": "1", "to": "a@b.sk", "subject": "s", "body": "", "attach_xml": "1", "pdf_language": "de"})
    inv = invoices.load(i)
    assert inv.locked and inv.pdf_language == "de" and emails[0]["attachments"][1][1] == postman.sent[0][0]
    client.post(f"/p/firma/faktury/{i}/jazyk", data={"pdf_language": "en"})
    inv = invoices.load(i)
    assert inv.pdf_language == "en" and ubl.build(inv) == postman.sent[0][0]


def test_failed_peppol_keeps_the_form_and_sends_no_email(client, postman, emails):
    postman.registered = False
    r = client.post(f"/p/firma/faktury/{invoice()}/odoslat",
                    data={"peppol": "1", "to": "iny@b.sk", "subject": "Môj predmet", "body": "", "pdf_language": "en"})
    page = html.fromstring(r.text)
    assert "nie je v sieti Peppol" in r.text and not emails and not postman.sent
    assert page.xpath("//input[@name='to']/@value") == ["iny@b.sk"]
    assert page.xpath("//select[@name='pdf_language']/option[@selected]/@value") == ["en"]
    assert page.xpath("//input[@name='unregistered']") and page.xpath("//input[@name='peppol']/@checked")


def test_nothing_chosen(client, postman, emails):
    r = client.post(f"/p/firma/faktury/{invoice()}/odoslat")
    assert "Vyber, či" in r.text and not emails and not postman.sent


def test_domestic_obligation_is_mentioned_since_2027(client):
    old, new = invoice(issued="2026-12-31"), invoice("20270001", issued="2027-01-01")
    pages = [client.get(f"/p/firma/faktury/{i}/odoslat").text for i in (old, new)]
    assert ["potrebuješ na to ich súhlas" in p for p in pages] == [False, True]


# ---------- XML of a supplier who does not pay VAT ----------

def test_supplier_without_vat(monkeypatch):
    monkeypatch.undo()
    db.save_settings({"company_ic_dph": ""})
    xml = ubl.build(invoices.load(invoice(rate="0")))
    root = etree.fromstring(xml)
    assert root.xpath("//*[local-name()='ClassifiedTaxCategory' or local-name()='TaxCategory']"
                      "/*[local-name()='ID']/text()") == ["O", "O"]
    assert not root.xpath("//*[local-name()='Percent' or local-name()='PartyTaxScheme']")
    result = validate.validate(xml)
    assert result.ok, result.errors
