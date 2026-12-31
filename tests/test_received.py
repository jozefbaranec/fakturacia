import base64
import threading
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import html

from app import db, invoices, locks, pdf, peppol, profiles, received, schedule, ubl, ubl_reader, verteco
from app.calc import Line
from app.main import app
from app.sapi import INVOICE, WIPED, Downloaded, PeppolError, Received
from tests.web_client import FormClient

OWN, SUPPLIER = "0245:2020123456", "0245:2021987654"
TODAY = date.today().isoformat()
PDF = b"%PDF-1.7\nfake"


class Postman:
    """Documents by their id; failures by the operation and id."""

    def __init__(self):
        self.documents, self.acknowledged, self.failures, self.downloads = {}, set(), {}, []
        self.available_until, self.numbers = "", {}

    def _fail(self, *key):
        if key in self.failures:
            raise self.failures[key]

    def received(self, access, *, everything=False):
        self._fail("received")
        return [Received(i, INVOICE, SUPPLIER, "2026-12-27T10:00:00Z", self.numbers.get(i, "")) for i in self.documents
                if everything or i not in self.acknowledged]

    def download(self, access, i):
        self._fail("download", i)
        self.downloads.append(i)
        return Downloaded(self.documents[i], self.available_until)

    def acknowledge(self, access, i):
        self._fail("acknowledge", i)
        with db.tx() as c:
            assert c.execute("SELECT 1 FROM received_documents WHERE provider_id = ?", (i,)).fetchone(), "not stored yet"
        self.acknowledged.add(i)


@pytest.fixture(autouse=True)
def postman(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    found = Postman()
    monkeypatch.setattr(verteco.Verteco, "received", lambda self, access, **k: found.received(access, **k))
    monkeypatch.setattr(verteco.Verteco, "download", lambda self, access, i: found.download(access, i))
    monkeypatch.setattr(verteco.Verteco, "acknowledge", lambda self, access, i: found.acknowledge(access, i))
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"company_dic": "2020123456"})
    connect()
    yield found
    db.release(token)


@pytest.fixture
def client():
    return FormClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5000), follow_redirects=False)


def connect(connector="verteco", state="active"):
    peppol._write("firma", peppol.Connection(connector, "id", "vpt_x", OWN, state, "", "2026-12-27T10:00"))


def xml(number="FA-1", *, extra="", due=TODAY, name="Dodávateľ s.r.o.", credit=False, payable="123.00", code=None):
    kind = "CreditNote" if credit else "Invoice"
    due_date = "" if credit else f"<cbc:DueDate>{due}</cbc:DueDate>"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<{kind} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{kind}-2" xmlns:cac="{ubl.NS_CAC}" xmlns:cbc="{ubl.NS_CBC}">
  <cbc:ID>{number}</cbc:ID><cbc:IssueDate>{TODAY}</cbc:IssueDate>{due_date}
  <cbc:{kind}TypeCode>{code or (381 if credit else 380)}</cbc:{kind}TypeCode><cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
  <cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>FA-0</cbc:ID></cac:InvoiceDocumentReference></cac:BillingReference>
  {extra}
  <cac:AccountingSupplierParty><cac:Party><cbc:EndpointID schemeID="0245">2021987654</cbc:EndpointID>
    <cac:PartyLegalEntity><cbc:RegistrationName>{name}</cbc:RegistrationName><cbc:CompanyID>87654321</cbc:CompanyID></cac:PartyLegalEntity>
  </cac:Party></cac:AccountingSupplierParty>
  <cac:PaymentMeans><cbc:PaymentDueDate>{due}</cbc:PaymentDueDate><cbc:PaymentID>777</cbc:PaymentID>
    <cac:PayeeFinancialAccount><cbc:ID>SK3112000000198742637541</cbc:ID></cac:PayeeFinancialAccount></cac:PaymentMeans>
  <cac:TaxTotal><cbc:TaxAmount currencyID="CZK">575</cbc:TaxAmount></cac:TaxTotal>
  <cac:TaxTotal><cbc:TaxAmount currencyID="EUR">23.00</cbc:TaxAmount></cac:TaxTotal>
  <cac:LegalMonetaryTotal><cbc:TaxExclusiveAmount>100</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount>123.00</cbc:TaxInclusiveAmount>
    <cbc:PayableAmount>{payable}</cbc:PayableAmount></cac:LegalMonetaryTotal>
  <cac:{kind}Line><cbc:{'Credited' if credit else 'Invoiced'}Quantity unitCode="HUR">2</cbc:{'Credited' if credit else 'Invoiced'}Quantity>
    <cbc:LineExtensionAmount>100</cbc:LineExtensionAmount><cac:Item><cbc:Name>Práca</cbc:Name></cac:Item>
    <cac:Price><cbc:PriceAmount>50</cbc:PriceAmount></cac:Price></cac:{kind}Line>
</{kind}>""".encode()


def attachment(data=PDF, filename="faktura.pdf", mime="application/pdf"):
    return (f'<cac:AdditionalDocumentReference><cbc:ID>1</cbc:ID><cac:Attachment><cbc:EmbeddedDocumentBinaryObject '
            f'mimeCode="{mime}" filename="{filename}">{base64.b64encode(data).decode()}</cbc:EmbeddedDocumentBinaryObject>'
            f'</cac:Attachment></cac:AdditionalDocumentReference>')


def store(postman, *documents):
    for n, document in enumerate(documents, len(postman.documents) + 1):
        postman.documents[f"d{n}"] = document
    received.download("firma")
    return sorted(d.id for d in received.list_all())


# ---------- reading ----------

def test_reads_own_invoice():
    """What the application issues it can also read."""
    db.save_settings({"company_name": "Firma", "company_ico": "12345678", "company_ic_dph": "SK2020123456",
                      "iban": "SK31 1200 0000 1987 4263 7541"})
    with db.tx() as c:
        c.execute("INSERT INTO partners (name, dic) VALUES ('Odberateľ', '2021987654')")
    header = {"number": "1", "partner_id": "1", "issue_date": TODAY, "delivery_date": TODAY, "due_date": TODAY,
              "variable_symbol": "55", "constant_symbol": "", "buyer_reference": "", "order_reference": "O-1",
              "currency": "EUR", "note": "Ďakujeme", "footer_note": "", "advance_amount": "23"}
    i = invoices.save(None, header, [Line("Práca\npopis", Decimal(2), "hod", Decimal("50.5"), Decimal(23))], True)
    found = ubl_reader.read(ubl.build(invoices.load(i)))
    assert (found.number, found.due_date, found.note, found.order_reference) == ("1", TODAY, "Ďakujeme", "O-1")
    assert (found.net, found.vat, found.gross, found.prepaid, found.payable) == tuple(
        map(Decimal, ("101.00", "23.23", "124.23", "23.00", "101.23")))
    assert (found.supplier.name, found.supplier.dic, found.supplier.ic_dph) == ("Firma", "2020123456", "SK2020123456")
    assert (found.accounts[0].iban, found.accounts[0].reference) == ("SK3112000000198742637541", "55")
    assert (found.items[0].name, found.items[0].unit, found.items[0].price) == ("Práca", "hod", Decimal("50.5"))


def test_reads_credit_note():
    found = ubl_reader.read(xml(credit=True))
    assert (found.credit, found.title, found.corrects, found.due_date) == (True, "Dobropis", ["FA-0"], TODAY)
    assert (found.items[0].quantity, found.vat) == (2, 23)


@pytest.mark.parametrize("document", [
    b"", b"<a>", b"<a/>", xml().replace(b"<Invoice", b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><Invoice', 1),
    xml(payable="NaN"), xml(payable="1e999999"), xml(payable=""), xml(number=""), xml(code=389),
])
def test_refuses_unreadable(document):
    with pytest.raises(ubl_reader.UnreadableDocument):
        ubl_reader.read(document)


def test_ignores_nonsense_details():
    found = ubl_reader.read(xml(due="2026-99-99", extra=(
        "<cac:AdditionalDocumentReference><cbc:ID>1</cbc:ID><cac:Attachment><cac:ExternalReference>"
        "<cbc:URI>javascript:alert(1)</cbc:URI></cac:ExternalReference></cac:Attachment></cac:AdditionalDocumentReference>")))
    assert (found.due_date, found.files) == ("", [])


def test_large_attachment():
    data = b"%PDF-" + b"x" * 11_000_000
    assert ubl_reader.read(xml(extra=attachment(data))).supplier_pdf.data == data


@pytest.mark.parametrize("name, mime, expected", [
    ("../../a/b.pdf", "application/pdf", "b.pdf"), ("C:\\x\\b.PDF", "application/pdf", "b.PDF"),
    ("run.exe", "application/pdf", "run.exe.pdf"), ("run.exe", "application/x-msdownload", "run.exe.bin"),
    ("page.html", "text/html", "page.html.bin"), ("", "image/png", "priloha-1.png"), ("..", "text/csv", "priloha-1.csv"),
    ("a.jpeg", "image/jpeg", "a.jpeg"), ("fdp\u202eexe.pdf", "application/pdf", "fdp-exe.pdf"),
])
def test_attachment_names(name, mime, expected):
    assert ubl_reader.read(xml(extra=attachment(filename=name, mime=mime))).files[0].name == expected


# ---------- download ----------

def test_download_stores_the_original_once(postman):
    postman.documents = {"a": xml("A"), "b": xml("B", credit=True)}
    assert received.download("firma") == received.Download(2)
    assert postman.acknowledged == {"a", "b"}
    assert received.download("firma").added == 0
    assert received.download("firma", everything=True).added == 0
    assert postman.downloads == ["a", "b"]
    by_number = {d.number: d for d in received.list_all()}
    assert (by_number["A"].balance, by_number["B"].balance) == (Decimal(123), Decimal(-123))
    assert received.load(by_number["A"].id).xml == postman.documents["a"]


def test_interrupted_acknowledgement_is_repeated(postman):
    postman.documents = {"a": xml()}
    postman.failures["acknowledge", "a"] = PeppolError("výpadok", retryable=True)
    assert received.download("firma").failed == 1
    assert len(received.list_all()) == 1 and received.last("firma").error == "výpadok"
    postman.failures.clear()
    assert received.download("firma") == received.Download(0)
    assert postman.acknowledged == {"a"} and postman.downloads == ["a"]


def test_one_bad_document_does_not_stop_the_others(postman):
    postman.documents = {"a": xml("A"), "b": xml("B"), "c": b"<broken"}
    postman.failures["download", "a"] = PeppolError("vymazaný", status=404)
    done = received.download("firma")
    assert (done.added, done.failed, done.error) == (2, 1, "vymazaný")
    broken = next(d for d in received.list_all() if not d.readable)
    assert received.load(broken.id).xml == b"<broken" and "c" in postman.acknowledged


def test_wiped_document_is_recorded(postman, client):
    postman.documents, postman.numbers = {"a": b"", "b": xml("B")}, {"a": "A"}
    postman.failures["download", "a"] = PeppolError("vymazaný", WIPED, status=404)
    assert received.download("firma") == received.Download(1, wiped=1)
    assert postman.acknowledged == {"a", "b"} and received.download("firma") == received.Download(0)
    missing = next(d for d in received.list_all() if d.missing)
    assert (missing.number, missing.sender, received.unseen()) == ("A", SUPPLIER, 2)
    assert "Chýba obsah" in client.get("/p/firma/prijate").text
    assert client.get(f"/p/firma/prijate/{missing.id}/xml").status_code == 404
    uploaded = received.upload(xml("A"))
    assert uploaded.state == "added" and not any(d.missing for d in received.list_all()) and received.unseen() == 1
    received.delete(uploaded.id)
    assert "skôr, než ho aplikácia stiahla" in client.get(f"/p/firma/prijate/{missing.id}").text
    client.post(f"/p/firma/prijate/{missing.id}/zmazat")
    assert [d.number for d in received.list_all()] == ["B"]


def test_warning_that_the_postman_wipes_documents(postman, client):
    postman.available_until = "2027-01-10T10:00:00Z"
    store(postman, xml("A"))
    assert received.wiped_after("verteco") == 14 and "maže 14 dní po prijatí" in client.get("/p/firma/prijate").text
    postman.available_until = ""
    store(postman, xml("B"))
    assert received.wiped_after("verteco") is None and "po prijatí" not in client.get("/p/firma/prijate").text


def test_outage_stops_the_download(postman):
    postman.documents = {"a": xml("A"), "b": xml("B")}
    postman.failures["download", "a"] = PeppolError("výpadok", retryable=True)
    assert received.download("firma").added == 0 and not postman.downloads


def test_restored_company_gets_acknowledged_documents(postman):
    postman.documents, postman.acknowledged = {"a": xml()}, {"a"}
    assert received.download("firma").added == 0
    assert received.download("firma", everything=True).added == 1


def test_download_needs_the_same_company():
    db.save_settings({"company_dic": "2020999999"})
    with pytest.raises(PeppolError, match="DIČ"):
        received.download("firma")
    peppol.disconnect("firma")
    with pytest.raises(PeppolError, match="nie je pripojený"):
        received.download("firma")


@pytest.mark.parametrize("state, expected", [("active", 1), ("elsewhere", 1), ("sending", 0), ("unverified", 0)])
def test_automatic_download(postman, state, expected):
    connect(state=state)
    postman.documents = {"a": xml()}
    received.download_all(threading.Event())
    assert len(received.list_all()) == expected


def test_automatic_download_survives_errors(postman):
    postman.failures["received",] = PeppolError("výpadok", retryable=True)
    received.download_all(threading.Event())
    assert received.last("firma").error == "výpadok"


def test_documents_are_in_the_export(postman):
    store(postman, xml())
    copy = profiles.import_bytes(profiles.export_bytes("firma"), slug="kopia")
    token = db.use(copy.path)
    try:
        assert received.load(received.list_all()[0].id).xml == xml()
    finally:
        db.release(token)


def test_state_is_shared_by_processes(postman):
    assert received.last("firma") is None
    postman.failures["received",] = PeppolError("výpadok", retryable=True)
    assert received.download_all() == received.AllDownloads(0, True, True)
    since = received._state()["firma"]["failing_since"]
    received.download_all()
    assert received._state()["firma"]["failing_since"] == since and received.last("firma").error == "výpadok"
    postman.failures.clear()
    postman.documents = {"a": xml()}
    assert received.download_all() == received.AllDownloads(1, False, False)
    assert received.last("firma").error == ""
    received._state_path().write_text("{broken", encoding="utf-8")
    assert received.last("firma") is None


def test_long_failure_is_announced_once(postman):
    postman.failures["received",] = PeppolError("výpadok", retryable=True)
    received.download_all()
    assert not received.failing_long()
    state = received._state()
    state["firma"]["failing_since"] = "2026-01-01T10:00"
    received._save_state(state)
    received.download_all()
    assert received.failing_long() and not received.failing_long()
    received.download_all()
    assert not received.failing_long()


def test_download_waits_for_another_process(monkeypatch):
    monkeypatch.setattr(received, "WAIT", 0)
    with locks.held(db.DATA_DIR / locks.DOWNLOAD), pytest.raises(PeppolError, match="na pozadí"):
        received.download("firma")


def test_background_check_in_settings(client, postman):
    assert "aplikácii je vypnutá" in client.get("/p/firma/nastavenia").text
    postman.available_until = "2027-01-10T10:00:00Z"
    store(postman, xml())
    assert "zapni <a" in client.get("/p/firma/prijate").text
    client.post("/p/firma/nastavenia/kontrola", data={"enabled": "1"})
    assert "aplikácii je zapnutá" in client.get("/p/firma/nastavenia").text
    assert "každé 4 hodiny" in client.get("/p/firma/prijate").text
    client.post("/p/firma/nastavenia/kontrola", data={"enabled": "0"})
    assert schedule.owner() is None
    schedule.enable(schedule.Copy(Path("/stara/kopia"), Path("/stara/kopia/data")))
    assert "v inej kópii aplikácie" in client.get("/p/firma/nastavenia").text
    client.post("/p/firma/nastavenia/kontrola", data={"enabled": "0"})  # an old page must not turn off the other copy
    assert schedule.owner()


# ---------- payments ----------

def test_payments(postman):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    [i] = store(postman, xml(due=yesterday))
    assert received.load(i).is_overdue
    received.save_payment(i, "23", TODAY)
    found = received.load(i)
    assert (found.balance, found.is_partially_paid) == (Decimal(100), True)
    received.save_payment(i, "20", TODAY, found.payments[0].id)
    assert received.settle(i, TODAY) and not received.settle(i, TODAY)
    found = received.load(i)
    assert found.is_paid and not found.is_overdue and found.paid_date == TODAY
    received.delete_payment(i, found.payments[1].id)
    assert received.load(i).balance == 103
    with pytest.raises(LookupError):
        received.save_payment(999, "1", TODAY)
    with pytest.raises(ValueError):
        received.save_payment(i, "-1", TODAY)


@pytest.mark.parametrize("reference, expected", [
    ("777", "777"), ("VS0123", "0123"), ("/VS55/SS1/KS0308", "55"), ("FA-1", ""), ("12345678901", ""), ("", ""),
])
def test_variable_symbol(reference, expected):
    assert received._variable_symbol(reference) == expected


def test_payment_qr(postman, client, monkeypatch):
    payments = []
    encode = pdf.paybysquare.payload
    monkeypatch.setattr(pdf.paybysquare, "payload", lambda **k: payments.append(k) or encode(**k))
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    [i] = store(postman, xml(due=tomorrow))
    received.save_payment(i, "23", TODAY)
    page = client.get(f"/p/firma/prijate/{i}").text
    assert "PAY by square" in page and 'data-copy="777"' in page
    [qr] = html.fromstring(page).xpath("//*[@class='received-qr']/*[name()='svg']")
    assert qr.get("viewbox") or qr.get("viewBox")  # otherwise the browser crops it
    assert (payments[0]["amount"], payments[0]["iban"], payments[0]["variable_symbol"], payments[0]["due_date"].isoformat()) == (
        100, "SK3112000000198742637541", "777", tomorrow)
    received.settle(i, TODAY)
    assert "PAY by square" not in client.get(f"/p/firma/prijate/{i}").text


@pytest.mark.parametrize("document", [
    xml(credit=True), xml(payable="0"), xml().replace(b"SK3112", b"SK3212"),
    xml(extra="<cac:AccountingCustomerParty><cac:Party><cac:PartyLegalEntity><cbc:CompanyID>1</cbc:CompanyID></cac:PartyLegalEntity>"
        '<cbc:EndpointID schemeID="0245">2029999999</cbc:EndpointID></cac:Party></cac:AccountingCustomerParty>'),
])
def test_no_payment_qr(postman, client, document):
    [i] = store(postman, document)
    assert "PAY by square" not in client.get(f"/p/firma/prijate/{i}").text


def test_overdue_payment_qr_has_no_date(postman, monkeypatch):
    payments = []
    monkeypatch.setattr(pdf, "_pay_by_square", lambda **k: payments.append(k))
    [i] = store(postman, xml(due="2026-01-01"))
    pdf.received_qr_svg(received.load(i))
    assert payments[0]["due_date"] is None


def test_unreadable_document_has_no_payments(postman):
    [i] = store(postman, b"<x/>")
    with pytest.raises(ValueError):
        received.settle(i, TODAY)


# ---------- uploaded files ----------

def upload(client, *files):
    return client.post("/p/firma/prijate/nahrat", files=[("files", (f"{n}.xml", f, "text/xml")) for n, f in enumerate(files)],
                       follow_redirects=True)


def test_upload(client):
    page = upload(client, xml("A"), xml("A"), xml("B", credit=True), b"<x/>", b"\x89PNG").text
    assert "Nahraté doklady: 2 · Rovnaké už v systéme sú, nič sa nezmenilo: A" in page and "3.xml: Doklad nie je" in page and "4.xml: XML" in page
    assert sorted(d.number for d in received.list_all()) == ["A", "B"] and received.unseen() == 0
    assert upload(client, xml("C")).url.path.startswith("/p/firma/prijate/")
    assert "Vyber súbory" in client.post("/p/firma/prijate/nahrat", follow_redirects=True).text


def test_uploaded_file_and_the_same_document_from_peppol(postman):
    i = received.upload(xml()).id
    changed = xml().replace(b"</Invoice>", b"\n</Invoice>")
    ids = store(postman, changed)
    assert received.load(max(ids)).same == [i]
    assert received.upload(changed).state == "known"  # the postman has already brought it


def test_same_upload_is_only_announced(client):
    upload(client, xml())
    rewritten = xml().replace(b">123.00<", b">123<").replace(b"\n  ", b"\n")
    page = upload(client, rewritten)
    assert "už v systéme je a je rovnaký" in page.text and page.url.path.endswith("/prijate/1")
    assert received.load(1).xml == xml()


CHANGED = xml(payable="150.00", extra=attachment()).replace("Práca".encode(), "Iná práca".encode())


def decide(client, page, choice):
    return client.post(page.url.path, data={"choice_0": choice}, follow_redirects=True)


def test_changed_upload_shows_the_changes_and_can_replace(client):
    upload(client, xml())
    received.save_payment(1, "23", TODAY)
    page = upload(client, CHANGED)
    rows = [[c.text_content() for c in r] for r in html.fromstring(page.text).xpath("//table[@class='changes']/tbody/tr")]
    assert ["Na úhradu", "123,00\xa0€", "150,00\xa0€"] in rows and ["Príloha 1", "—", "faktura.pdf"] in rows
    assert {r[0] for r in rows} == {"Na úhradu", "Položka 1", "Príloha 1"}
    assert received.load(1).xml == xml()  # nothing happens before the decision
    assert "Prepísané: 1" in decide(client, page, "replace").text
    found = received.load(1)
    assert (found.xml, found.balance, len(received.list_all())) == (CHANGED, Decimal(127), 1)
    assert "už nečakajú" in decide(client, page, "replace").text


def test_changed_upload_can_be_skipped_or_added(client):
    upload(client, xml())
    assert "Preskočené: 1" in decide(client, upload(client, CHANGED), "skip").text
    assert received.load(1).xml == xml() and len(received.list_all()) == 1
    assert "Uložené ako ďalšie: 1" in decide(client, upload(client, CHANGED), "add").text
    assert received.repeated(received.list_all()) == {1, 2}
    assert "Rovnaké číslo" in client.get("/p/firma/prijate").text and "Rozdiely: 3" in client.get("/p/firma/prijate/1").text


def test_document_from_peppol_is_never_replaced(postman, client):
    store(postman, xml())
    page = upload(client, CHANGED)
    assert 'value="replace"' not in page.text
    assert "nedá prepísať" in decide(client, page, "replace").text
    assert received.load(1).xml == xml() and len(received.list_all()) == 1


def test_replacing_a_document_changed_in_the_meantime(client):
    upload(client, xml())
    page = upload(client, CHANGED)
    received.delete(1)
    assert client.get(page.url.path).status_code == 200
    assert "nedá prepísať" in decide(client, page, "replace").text and not received.list_all()


def test_other_supplier_or_kind_is_no_duplicate(client):
    page = upload(client, xml(), xml(credit=True), xml(name="Iný").replace(b"2021987654", b"2021000000"))
    assert "Nahraté doklady: 3" in page.text and not received.repeated(received.list_all())


def test_only_uploaded_documents_can_be_deleted(postman, client):
    [i] = store(postman, xml("A"))
    client.post(f"/p/firma/prijate/{i}/zmazat")
    assert received.load(i)
    j = received.upload(xml("B")).id
    received.settle(j, TODAY)
    client.post(f"/p/firma/prijate/{j}/zmazat")
    assert received.load(j) is None and received.upload(xml("B")).state == "added"


def buyer(dic="2020123456", ico="", ic_dph="", name="", zip_code=""):
    vat = (f"<cac:PartyTaxScheme><cbc:CompanyID>{ic_dph}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>"
           "</cac:PartyTaxScheme>") if ic_dph else ""
    return (f'<cac:AccountingCustomerParty><cac:Party><cbc:EndpointID schemeID="0245">{dic}</cbc:EndpointID>'
            f"<cac:PostalAddress><cbc:PostalZone>{zip_code}</cbc:PostalZone></cac:PostalAddress>{vat}<cac:PartyLegalEntity>"
            f"<cbc:RegistrationName>{name}</cbc:RegistrationName><cbc:CompanyID>{ico}</cbc:CompanyID></cac:PartyLegalEntity>"
            "</cac:Party></cac:AccountingCustomerParty>")


@pytest.mark.parametrize("changes, foreign, problems", [
    ({}, False, []),
    ({"name": "ŽLTÁ, S. R. O.", "ico": "12 345 678", "zip_code": "010 01"}, False, []),
    ({"ico": "11111111"}, False, ["IČO"]),
    ({"ic_dph": "SK2020999999"}, False, ["IČ DPH"]),
    ({"ic_dph": ""}, False, []),  # the supplier is not a VAT payer
    ({"ico": "", "name": "Iná"}, False, ["IČO", "Názov"]),
    ({"dic": "2020999999", "ico": "11111111", "ic_dph": "SK2020999999"}, True, ["IČO", "DIČ", "IČ DPH"]),
    ({"dic": "", "ico": "", "ic_dph": ""}, False, ["IČO", "DIČ"]),
])
def test_check_buyer(changes, foreign, problems):
    settings = db.get_settings() | {"company_name": "Žltá s.r.o.", "company_ico": "12345678", "company_dic": "2020123456",
                                    "company_ic_dph": "SK2020123456", "company_zip": "01001"}
    values = {"ico": "12345678", "ic_dph": "SK2020123456", "name": "Žltá s.r.o.", "zip_code": "01001"} | changes
    found = received.check_buyer(received._buyer(ubl_reader.read(xml(extra=buyer(**values)))), settings)
    assert (found.foreign, [p.split(":")[0] for p in found.problems]) == (foreign, problems)


def test_check_buyer_needs_ic_dph_from_vat_payer():
    document = ubl_reader.read(xml(extra=buyer()))
    document.supplier.ic_dph = "SK2021987654"
    problems = received.check_buyer(received._buyer(document), db.get_settings() | {"company_ic_dph": "SK2020123456"}).problems
    assert any(p.startswith("IČ DPH: na doklade chýba") for p in problems)


def test_upload_for_another_company(client):
    foreign = xml("A", extra=buyer("2020999999"))
    page = upload(client, foreign).text
    assert "je pre inú firmu" in page and "zaškrtni" in page and not received.list_all()
    page = client.post("/p/firma/prijate/nahrat", data={"foreign": "1"}, files=[("files", ("a.xml", foreign, "text/xml"))],
                       follow_redirects=True).text
    assert "Doklad je podľa odberateľa pre inú firmu" in page and len(received.list_all()) == 1


def test_documents_from_peppol_are_checked_too(postman, client):
    db.save_settings({"company_ico": "12345678"})
    store(postman, xml("A", extra=buyer("2020999999", name="Firma")),
          xml("B", extra=buyer(ico="11111111", name="Firma")), xml("C", extra=buyer(ico="12345678", name="Firma")))
    rows = {r.xpath("string(.//b)"): r.text_content() for r in
            html.fromstring(client.get("/p/firma/prijate").text).xpath("//div[@id='invoice-results']//tbody/tr")}
    assert "Iná firma" in rows["A"] and "Nesedia údaje" in rows["B"]
    assert "Iná firma" not in rows["C"] and "Nesedia" not in rows["C"]
    i = next(d.id for d in received.list_all() if d.number == "B")
    assert "na doklade je 11111111" in client.get(f"/p/firma/prijate/{i}").text
    db.save_settings({"company_ico": "11111111"})  # the settings were wrong, not the document
    assert "nesedia s tvojou firmou" not in client.get(f"/p/firma/prijate/{i}").text


def test_upload_reports_differences(client):
    db.save_settings({"company_ico": "12345678"})
    page = upload(client, xml("B", extra=buyer(ico="11111111"))).text
    assert "IČO: na doklade je 11111111, tvoja firma má 12345678." in page
    ok = buyer(ico="12345678", name="Firma")
    page = upload(client, xml("C", extra=ok), xml("D", extra=buyer(name="Firma"))).text
    assert "Nahraté doklady: 2" in page and "pozri detail: D." in page


@pytest.mark.parametrize("encoding", ["utf-8-sig", "windows-1250", "utf-16"])
def test_upload_in_another_encoding(encoding):
    data = xml(name="Čučoriedka").decode().replace("UTF-8", encoding.removesuffix("-sig")).encode(encoding)
    found = received.load(received.upload(data).id)
    assert found.supplier_name == "Čučoriedka" and found.xml == data


def test_dtd_is_refused_in_any_encoding():
    data = xml().decode().replace("UTF-8", "UTF-16").replace("<Invoice", "<!DOCTYPE Invoice><Invoice", 1).encode("utf-16")
    with pytest.raises(ubl_reader.UnreadableDocument, match="DTD"):
        received.upload(data)


def test_upload_size_limit(monkeypatch):
    monkeypatch.setattr(received, "MAX_BYTES", 100)
    with pytest.raises(ValueError, match="väčší"):
        received.upload(xml())


# ---------- pages ----------

def test_pages(postman, client):
    postman.documents = {"a": xml("FA-1", name="<script>alert(1)</script>".replace("<", "&lt;")),
                         "b": xml("DB-1", credit=True), "c": b"<x/>"}
    assert "msg=" in client.post("/p/firma/prijate/nacitat").headers["location"]
    page = client.get("/p/firma/prijate").text
    assert "FA-1" in page and "DB-1" in page and "<script>alert" not in page and "Nedá sa zobraziť" in page
    assert html.fromstring(page).xpath("string(//nav//span[@class='count'])") == "3"
    for d in received.list_all():
        assert client.get(f"/p/firma/prijate/{d.id}").status_code == 200
        assert client.get(f"/p/firma/prijate/{d.id}/pdf").status_code == (200 if d.readable else 404)
        original = client.get(f"/p/firma/prijate/{d.id}/xml")
        assert original.content == postman.documents[received.load(d.id).provider_id]
        assert original.headers["content-disposition"].startswith("attachment")
    assert received.unseen() == 0
    page = client.get("/p/firma/prijate?q=db-1").text
    assert "DB-1" in page and "FA-1" not in page


def test_payment_forms(postman, client):
    [i] = store(postman, xml())
    r = client.post(f"/p/firma/prijate/{i}/uhrada", data={"paid_date": TODAY, "back": "list", "status": "unpaid"})
    assert r.headers["location"].startswith("/p/firma/prijate?status=unpaid&msg=")
    payment = received.load(i).payments[0]
    client.post(f"/p/firma/prijate/{i}/uhrady/{payment.id}/zmazat")
    url = f"/p/firma/prijate/{i}"
    key = html.fromstring(client.get(url).text).xpath('//input[@name="payment_key"]/@value')[0]
    for _ in range(2):
        client.post(url + "/uhrady", data={"payment_key": key, "amount": "3,50", "payment_date": TODAY})
    assert received.load(i).paid_amount == Decimal("3.50")
    assert client.post("/p/firma/prijate/99/uhrada", data={"paid_date": TODAY}).status_code == 404


def test_supplier_files(postman, client):
    [i] = store(postman, xml(extra=attachment() + attachment(b"<script>", "a.html", "text/html")))
    assert client.get(f"/p/firma/prijate/{i}/pdf").content == PDF
    generated = client.get(f"/p/firma/prijate/{i}/pdf?zdroj=xml").content
    assert generated.startswith(b"%PDF-") and generated != PDF
    r = client.get(f"/p/firma/prijate/{i}/prilohy/1")
    assert (r.content, r.headers["content-type"]) == (b"<script>", "application/octet-stream")
    assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/p/firma/prijate/{i}/prilohy/2").status_code == 404


def test_same_number_twice(postman, client):
    first, second = store(postman, xml(), xml())
    assert received.load(second).same == [first]
    assert "rovnakým číslom" in client.get(f"/p/firma/prijate/{second}").text


def test_test_documents_are_not_in_the_totals(postman, client):
    connect("verteco-test")
    store(postman, xml())
    page = html.fromstring(client.get("/p/firma/prijate").text)
    assert "0 dokladov" in page.xpath("string(//*[@id='invoice-stats'])")
