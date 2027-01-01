import base64
import io
import json
import os
import re
import sqlite3
import secrets
from datetime import date
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, unquote, urlsplit

import pypdf
import pytest
import requests
from lxml import etree, html

from app import calc, db, gmail, invoices, mailer, main, paybysquare, pdf, profiles, ubl, validate
from app.main import _load_env, app
from tests.web_client import FormClient

P = "/p/test"  # URL prefix of the test company


@pytest.fixture(scope="module")
def seeded():
    if not profiles.exists("test"):
        profiles.create("Moja Firma s.r.o.", "test")
    db.use(profiles.path_of("test"))
    db.save_settings({
        "company_name": "Moja Firma s.r.o.", "company_street": "Hlavná 1", "company_city": "Bratislava",
        "company_zip": "811 01", "company_ico": "12345678", "company_dic": "2020123456",
        "company_ic_dph": "SK2020123456", "iban": "SK31 1200 0000 1987 4263 7541", "bic": "SUBASKBX",
        "company_register": 'Zapísaná v OR OS Bratislava I, oddiel Sro, vložka č. 1/B "test"',
        "company_email": "faktury@firma.sk",
    })
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO partners (name, street, city, zip, ico, dic, ic_dph, email) "
            "VALUES ('Odberateľ a.s.', 'Dlhá 5', 'Košice', '040 01', '87654321', '2021987654', "
            "'SK2021987654', 'ucto@odberatel.sk')"
        ).lastrowid
    return pid


def test_rounding_per_vat_group():
    lines = [
        calc.Line("A", Decimal("3"), "ks", Decimal("0.333"), Decimal("23")),
        calc.Line("B", Decimal("1.5"), "hod", Decimal("40"), Decimal("23")),
        calc.Line("C", Decimal("1"), "ks", Decimal("10.05"), Decimal("5")),
    ]
    t = calc.compute(lines)
    assert [ln.net for ln in lines] == [Decimal("1.00"), Decimal("60.00"), Decimal("10.05")]
    assert [(g.rate, g.base, g.vat) for g in t.groups] == [
        (Decimal("23"), Decimal("61.00"), Decimal("14.03")),
        (Decimal("5"), Decimal("10.05"), Decimal("0.50")),
    ]
    assert t.gross == Decimal("85.58")


def test_money_format():
    assert calc.fmt_money(Decimal("1234567.5")) == "1\u00a0234\u00a0567,50\u00a0€"
    assert calc.fmt_num(Decimal("1.500")) == "1,5"


def test_paybysquare_roundtrip():
    text = paybysquare.payload(amount=Decimal("123.40"), iban="SK31 1200 0000 1987 4263 7541",
                               bic="SUBASKBX", due_date=date(2026, 12, 31), variable_symbol="20260001",
                               note="Faktúra 20260001")
    code = paybysquare.encode(text)
    assert set(code) <= set("0123456789ABCDEFGHIJKLMNOPQRSTUV")
    assert paybysquare.decode(code) == text
    fields = text.split("\t")
    assert fields[3] == "123.40" and fields[5] == "20261231" and fields[12] == "SK3112000000198742637541"


def test_numbering(seeded):
    assert invoices.next_number("{RRRR}{C:4}", date(2026, 3, 1)) == "20260001"
    assert invoices.next_number("FA-{RR}-{C:3}", date(2026, 3, 1)) == "FA-26-001"


def _make_invoice(pid) -> int:
    s = db.get_settings()
    h = invoices.defaults_for_new(s, pid)
    lines = [calc.Line("Vývoj softvéru\nnovember 2026", Decimal("10"), "hod", Decimal("50"), Decimal("23")),
             calc.Line("Licencia", Decimal("1"), "ks", Decimal("99.99"), Decimal("5"))]
    return invoices.save(None, h, lines, True)


def test_ubl_structure(seeded):
    inv = invoices.load(_make_invoice(seeded))
    xml = ubl.build(inv)
    root = etree.fromstring(xml)
    ns = {"cbc": ubl.NS_CBC, "cac": ubl.NS_CAC}
    assert root.findtext("cbc:CustomizationID", namespaces=ns) == ubl.CUSTOMIZATION_ID
    assert root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount", namespaces=ns) == "719.99"
    assert root.findtext("cac:TaxTotal/cbc:TaxAmount", namespaces=ns) == "120.00"
    ep = root.find("cac:AccountingCustomerParty/cac:Party/cbc:EndpointID", ns)
    assert ep.get("schemeID") == "0245" and ep.text == "2021987654"
    assert root.findtext("cac:PaymentMeans/cac:PayeeFinancialAccount/cbc:ID", namespaces=ns) == \
        "SK3112000000198742637541"
    assert len(root.findall("cac:InvoiceLine", ns)) == 2
    # line nets sum == LineExtensionAmount (BR-CO-10)
    nets = sum(Decimal(e.text) for e in root.findall("cac:InvoiceLine/cbc:LineExtensionAmount", ns))
    assert nets == Decimal(root.findtext("cac:LegalMonetaryTotal/cbc:LineExtensionAmount", namespaces=ns))


@pytest.mark.parametrize("advance", ["", "10.00", "114.53"])
def test_xml_passes_validation(seeded, advance):
    h = invoices.defaults_for_new(db.get_settings(), seeded)
    h["advance_amount"] = advance
    lines = [calc.Line("Práca", Decimal("2"), "hod", Decimal("40"), Decimal("23")),
             calc.Line("Kniha", Decimal("1"), "ks", Decimal("12.5"), Decimal("5")),
             calc.Line("Poplatok", Decimal("1"), "ks", Decimal("3"), Decimal("0"))]
    inv = invoices.load(invoices.save(None, h, lines, True))
    res = validate.validate(ubl.build(inv))
    assert res.ok, [(i.layer, i.rule, i.message) for i in res.errors]
    assert not res.warnings, [(i.layer, i.rule, i.message) for i in res.warnings]


def test_foreign_buyer_endpoint_uses_vat_scheme(seeded):
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO partners (name, street, city, zip, country, ico, ic_dph, email) "
            "VALUES ('Muster GmbH', 'Musterstraße 1', 'Wien', '1010', 'AT', 'FN123456a', "
            "'ATU12345678', 'office@example.at')"
        ).lastrowid
    h = invoices.defaults_for_new(db.get_settings(), pid)
    lines = [calc.Line("Konzultácie", Decimal("1"), "ks", Decimal("100"), Decimal("0"))]
    xml = ubl.build(invoices.load(invoices.save(None, h, lines, True)))
    ep = etree.fromstring(xml).find("cac:AccountingCustomerParty/cac:Party/cbc:EndpointID",
                                    {"cbc": ubl.NS_CBC, "cac": ubl.NS_CAC})
    assert (ep.get("schemeID"), ep.text) == ("9914", "ATU12345678")
    res = validate.validate(xml)
    assert "PEPPOL-EN16931-CL008" not in {i.rule for i in res.errors + res.warnings}


def test_validation_reports_errors(seeded):
    xml = ubl.build(invoices.load(_make_invoice(seeded)))
    # wrong payable amount → EN 16931 business rule BR-CO-16
    res = validate.validate(xml.replace(b'<cbc:PayableAmount currencyID="EUR">719.99',
                                        b'<cbc:PayableAmount currencyID="EUR">700.00'))
    assert not res.ok
    assert "BR-CO-16" in {i.rule for i in res.errors}
    # unknown element → XSD error
    res = validate.validate(xml.replace(b"<cbc:IssueDate>", b"<cbc:Foo>x</cbc:Foo><cbc:IssueDate>"))
    assert any(i.layer == "XSD" for i in res.errors)
    assert not validate.validate(b"<Invoice").ok


def test_pdf_has_embedded_xml(seeded):
    inv = invoices.load(_make_invoice(seeded))
    data = pdf.build(inv)
    assert data.startswith(b"%PDF")
    atts = pypdf.PdfReader(io.BytesIO(data)).attachments
    assert atts[f"faktura-{inv.number}.xml"][0] == ubl.build(inv)


def test_pdf_shows_separate_vat_breakdown_only_for_multiple_rates(seeded):
    inv = invoices.load(_make_invoice(seeded))
    mixed_rates = pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages[0].extract_text()
    assert "Sadzba DPH" in mixed_rates

    for line in inv.totals.lines:
        line.vat_rate = Decimal("23")
    inv.totals = calc.compute(inv.totals.lines)
    single_rate = pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages[0].extract_text()
    assert "Sadzba DPH" not in single_rate
    assert "DPH (23 %)" in single_rate


def test_pdf_shows_exact_unit_price(seeded):
    h = invoices.defaults_for_new(db.get_settings(), seeded)
    lines = [calc.Line("Skrutka", Decimal("3"), "ks", Decimal("0.333"), Decimal("23")),
             calc.Line("Stroj", Decimal("1"), "ks", Decimal("1234.5"), Decimal("23"))]
    inv = invoices.load(invoices.save(None, h, lines, True))
    text = pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages[0].extract_text().replace("\u00a0", " ")
    assert "0,333 €" in text and "0,33 €" not in text
    assert "1,00 €" in text and "1 234,50 €" in text


def test_pdf_has_no_line_totals_with_vat(seeded):
    # Two lines of 0,03 € would each show 0,04 € with VAT, while the invoice is for 0,07 €.
    h = invoices.defaults_for_new(db.get_settings(), seeded)
    lines = [calc.Line(name, Decimal("1"), "ks", Decimal("0.03"), Decimal("23")) for name in ("A", "B")]
    inv = invoices.load(invoices.save(None, h, lines, True))
    text = pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages[0].extract_text().replace("\u00a0", " ")
    assert "0,07 €" in text and "0,04 €" not in text


def test_web_flow(seeded):
    client = FormClient(app)
    assert client.get(P + "/faktury").status_code == 200
    assert client.get(P + "/partneri").status_code == 200
    assert client.get(P + "/nastavenia").status_code == 200
    r = client.get(f"{P}/faktury/nova?partner_id={seeded}")
    assert r.status_code == 200
    form = {
        "partner_id": str(seeded), "number": "TEST-1", "issue_date": "2026-12-20",
        "delivery_date": "2026-12-20", "due_date": "2027-01-03", "variable_symbol": "1",
        "desc": ["Položka 1", "Položka 2"], "qty": ["2", "1,5"], "unit": ["ks", "hod"],
        "price": ["10", "20,00"], "vat": ["23", "23"],
    }
    r = client.post(P + "/faktury/nova", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    url = r.headers["location"].split("?")[0]
    assert url.startswith(P + "/faktury/")
    r = client.get(url)
    assert r.status_code == 200 and "XML je platné" in r.text
    assert client.get(url + "/pdf").headers["content-type"] == "application/pdf"
    assert b"<Invoice" in client.get(url + "/xml").content
    r = client.post(url + "/uhrada", data={"paid_date": "2026-12-21"}, follow_redirects=False)
    assert r.status_code == 303
    inv_id = int(url.rsplit("/", 1)[1])
    assert invoices.load(inv_id).is_paid
    # duplicate number is rejected with a message, not a crash
    r = client.post(P + "/faktury/nova", data=form)
    assert "už existuje" in r.text


def test_fmt_price_keeps_two_decimals():
    from app.calc import fmt_price
    assert fmt_price(Decimal("45.9")) == "45,90"
    assert fmt_price(Decimal("0.125")) == "0,125"
    assert fmt_price(Decimal("100")) == "100,00"


def test_slovak_plural_faktur():
    from app.web import templates
    f = templates.filters["faktur"]
    assert [f(n) for n in (0, 1, 2, 4, 5, 11)] == ["faktúr", "faktúra", "faktúry", "faktúry", "faktúr", "faktúr"]


def _legacy_db(path):
    """A database as the app created it before billing profiles (user_version 0)."""
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1)
    conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [
        ("company_name", "Stará Firma s.r.o."), ("iban", "SK3112000000198742637541"),
        ("number_format", "FA{RRRR}{C:3}"), ("smtp_host", "smtp.example.sk"),
    ])
    pid = conn.execute("INSERT INTO partners (name) VALUES ('Odberateľ')").lastrowid
    iid = conn.execute(
        "INSERT INTO invoices (number, partner_id, buyer_json, supplier_json, issue_date, "
        "delivery_date, due_date, paid_date) VALUES ('FA2026001', ?, '{}', '{}', '2026-01-05', "
        "'2026-01-05', '2026-01-19', '2026-01-10')", (pid,)).lastrowid
    conn.execute("INSERT INTO invoice_items (invoice_id, position, description, quantity, unit_price, "
                 "vat_rate) VALUES (?, 1, 'Práca', '1', '100', '23')", (iid,))
    conn.commit()
    conn.close()


def _assert_current_schema(path):
    c = db.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "profiles" not in tables
    settings = dict(c.execute("SELECT key, value FROM settings").fetchall())
    assert settings["company_name"] == "Stará Firma s.r.o."
    assert settings["number_format"] == "FA{RRRR}{C:3}" and settings["smtp_host"] == "smtp.example.sk"
    assert "active_profile_id" not in settings
    inv = dict(c.execute("SELECT * FROM invoices").fetchone())
    assert "profile_id" not in inv and inv["number"] == "FA2026001" and inv["advance_amount"] == "0.00"
    payment = c.execute("SELECT invoice_id, amount, payment_date FROM invoice_payments").fetchone()
    assert tuple(payment) == (inv["id"], "123.00", "2026-01-10")
    migrated_invoice = invoices._load(c, inv["id"])
    assert migrated_invoice.is_paid and migrated_invoice.paid_date == "2026-01-10"
    assert migrated_invoice.balance == 0
    # table rebuilds must not cascade-delete the items
    assert c.execute("SELECT count(*) FROM invoice_items WHERE invoice_id = ?", (inv["id"],)).fetchone()[0] == 1
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(sqlite3.IntegrityError):  # numbers unique within the file again
        c.execute("INSERT INTO invoices (number, buyer_json, supplier_json, issue_date, delivery_date, "
                  "due_date) VALUES ('FA2026001', '{}', '{}', '2026-01-05', '2026-01-05', '2026-01-19')")
    c.close()


def test_migration_from_single_database(tmp_path):
    path = tmp_path / "fakturacia.sqlite"
    _legacy_db(path)
    db.init(path)
    _assert_current_schema(path)

    backups = list(tmp_path.glob("fakturacia.sqlite.bak-*"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("PRAGMA user_version").fetchone()[0] == 0
    old.close()

    db._ready.clear()
    db.init(path)  # already current: no second backup
    assert len(list(tmp_path.glob("fakturacia.sqlite.bak-*"))) == 1


def test_migration_from_shared_profiles_table(tmp_path, monkeypatch):
    """Databases that ran step 1 (profiles table + invoices.profile_id) are split back."""
    path = tmp_path / "fakturacia.sqlite"
    _legacy_db(path)
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:2])
        db.init(path)
    c = db.connect(path)
    assert c.execute("SELECT profile_id FROM invoices").fetchone()[0] == 1
    c.close()
    db._ready.discard(path.resolve())
    db.init(path)
    _assert_current_schema(path)


def test_newer_database_is_refused(tmp_path):
    path = tmp_path / "x.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {len(db.MIGRATIONS) + 1}")
    conn.close()
    with pytest.raises(RuntimeError, match="novšej verzie"):
        db.init(path)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    return tmp_path


def test_legacy_database_moves_into_profiles(data_dir):
    _legacy_db(data_dir / "fakturacia.sqlite")
    p = profiles.migrate_legacy()
    assert p.slug == "stara-firma-s-r-o" and p.name == "Stará Firma s.r.o."
    assert p.path == data_dir / "profiles" / "stara-firma-s-r-o.sqlite"
    assert not (data_dir / "fakturacia.sqlite").exists()
    assert list(data_dir.glob("fakturacia.sqlite.bak-*"))
    _assert_current_schema(p.path)
    assert profiles.migrate_legacy() is None  # only once


def _invoice_form(partner_id, number=""):
    return {"partner_id": str(partner_id), "number": number, "issue_date": "2026-12-20",
            "delivery_date": "2026-12-20", "due_date": "2027-01-03", "desc": ["Práca"], "qty": ["1"],
            "unit": ["ks"], "price": ["100"], "vat": ["23"]}


def test_invoice_year_filter_uses_issue_date_and_active_profile(data_dir):
    profiles.create("Firma", "test")
    profiles.create("Iná firma", "ina")
    client = FormClient(app)
    url = f"{P}/faktury"
    other_url = "/p/ina/faktury"

    for profile_url in (P, "/p/ina"):
        client.post(f"{profile_url}/partneri/novy", data={"name": "Zákazník"})
    for invoice_url, number, issue_date in [
        (url, "FA-DEC", "2026-12-31"),
        (url, "FA-JAN", "2027-01-01"),
        (url, "INA-DEC", "2026-12-30"),
        (other_url, "INA-FIRMA", "2025-12-31"),
    ]:
        form = _invoice_form(1, number) | {"issue_date": issue_date}
        assert client.post(f"{invoice_url}/nova", data=form, follow_redirects=False).status_code == 303

    all_years = client.get(url, params={"year": ""})
    assert all_years.status_code == 200
    assert "<b>FA-DEC</b>" in all_years.text and "<b>FA-JAN</b>" in all_years.text

    response = client.get(url, params={"year": "2026", "q": "FA-"})
    assert response.status_code == 200
    page = html.fromstring(response.text)
    assert page.xpath('//table/tbody/tr/td[1]/a/b/text()') == ["FA-DEC"]
    assert page.xpath('//select[@name="year"]/option/@value') == ["", "2027", "2026"]
    filter_form = page.forms[0]
    assert filter_form.fields["year"] == "2026"
    assert not page.xpath('//form[contains(@class, "invoice-filters")]//button')
    # invoice-filters.js swaps these two parts and must not touch the search field
    assert page.xpath('//*[@id="invoice-stats"]') and page.xpath('//*[@id="invoice-results"]/table')
    assert not page.xpath('//*[@id="invoice-stats" or @id="invoice-results"]//input[@type!="hidden"]')
    assert page.xpath('//dl[@class="stats"]/div[dt="Neuhradené"]/dd/span/text()') == ["1 faktúra"]

    filter_form.fields["year"] = ""
    response = client.get(filter_form.action, params=filter_form.form_values())
    assert html.fromstring(response.text).xpath('//table/tbody/tr/td[1]/a/b/text()') == [
        "FA-JAN", "FA-DEC",
    ]

    unpaid_url = page.xpath('//div[@class="tabs"]/a[.="Neuhradené"]/@href')[0]
    unpaid_page = html.fromstring(client.get(unpaid_url).text)
    assert unpaid_page.forms[0].fields["year"] == "2026"
    assert unpaid_page.forms[0].fields["q"] == "FA-"
    payment_form = unpaid_page.forms[1]
    response = client.post(payment_form.action, data=dict(payment_form.form_values()))
    assert response.url.path == url
    assert response.url.params["status"] == "unpaid"
    assert response.url.params["year"] == "2026"
    assert response.url.params["q"] == "FA-"
    assert "Žiadne faktúry nezodpovedajú filtrom." in response.text


def test_invoice_list_defaults_to_current_year(data_dir, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 5)

    monkeypatch.setattr(main, "date", FixedDate)
    profiles.create("Firma", "test")
    client = FormClient(app)
    url = f"{P}/faktury"

    def shown(response):
        page = html.fromstring(response.text)
        return (page.xpath('//select[@name="year"]/option[@selected]/@value'),
                page.xpath('//select[@name="year"]/option/@value'),
                page.xpath('//table/tbody/tr/td[1]/a/b/text()'))

    assert shown(client.get(url)) == (["2027"], ["", "2027"], [])
    assert "Vystaviť prvú faktúru" in client.get(url).text

    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    client.post(f"{url}/nova", data=_invoice_form(1, "FA-DEC"), follow_redirects=False)
    response = client.get(url)
    assert shown(response) == (["2027"], ["", "2027", "2026"], [])
    assert "Žiadne faktúry nezodpovedajú filtrom." in response.text
    assert shown(client.get(url, params={"year": "2026"}))[::2] == (["2026"], ["FA-DEC"])
    assert shown(client.get(url, params={"year": "1999"}))[0] == ["2027"]

    all_years = client.get(url, params={"year": ""})
    assert shown(all_years)[::2] == ([""], ["FA-DEC"])
    # paying from the list of all years returns to all years
    payment = html.fromstring(all_years.text).forms[1]
    response = client.post(payment.action, data=dict(payment.form_values()))
    assert shown(response)[::2] == ([""], ["FA-DEC"])

    client.post(f"{url}/nova", data=_invoice_form(1, "FA-JAN") | {"issue_date": "2027-01-02"},
                follow_redirects=False)
    assert shown(client.get(url))[0] == [""]  # the last choice is remembered
    assert shown(client.get(url, params={"year": "2027"}))[::2] == (["2027"], ["FA-JAN"])


def test_invoice_turnover_uses_gross_amounts_by_issue_year_and_currency(data_dir):
    profiles.create("Firma", "test")
    profiles.create("Iná firma", "ina")
    client = FormClient(app)
    url = f"{P}/faktury"
    other_url = "/p/ina/faktury"

    def turnover(page):
        amounts = page.xpath('//dl[@class="stats"]/div[dt="Celkový obrat (s DPH)"]/dd/strong/text()')
        return [amount.replace("\u00a0", " ") for amount in amounts]

    assert turnover(html.fromstring(client.get(url).text)) == ["0,00 €"]
    for profile_url in (P, "/p/ina"):
        client.post(f"{profile_url}/partneri/novy", data={"name": "Zákazník"})
    for invoice_url, number, issued, currency, price, advance in [
        (url, "ZALOHA", "2022-01-01", "EUR", "100", "20"),
        (url, "UHRADENA", "2022-02-01", "EUR", "20", ""),
        (url, "USD", "2022-03-01", "USD", "50", ""),
        (url, "INY-ROK", "2023-01-01", "EUR", "10", ""),
        (other_url, "INA-FIRMA", "2022-01-01", "CZK", "110", ""),
    ]:
        form = _invoice_form(1, number) | {
            "issue_date": issued, "delivery_date": issued, "due_date": issued,
            "currency": currency, "price": [price], "advance_amount": advance,
        }
        assert client.post(f"{invoice_url}/nova", data=form, follow_redirects=False).status_code == 303

    payment = client.post(f"{url}/1/uhrady", data={"payment_key": secrets.token_hex(16), "amount": "30", "payment_date": "2022-01-03"},
                          follow_redirects=False)
    assert "msg=" in payment.headers["location"]
    payment = client.post(f"{url}/2/uhrada", data={"paid_date": "2022-02-02"}, follow_redirects=False)
    assert "msg=" in payment.headers["location"]

    page = html.fromstring(client.get(url, params={"year": "2022", "status": "paid", "q": "UHRADENA"}).text)
    assert page.xpath('//table/tbody/tr/td[1]/a/b/text()') == ["UHRADENA"]
    assert turnover(page) == ["24,60 €"]
    page = html.fromstring(client.get(url, params={"year": "2022", "status": "paid", "q": ""}).text)
    assert turnover(page) == ["147,60 €", "61,50 USD"]  # the status does not change the summary
    assert turnover(html.fromstring(client.get(url, params={"year": "2023"}).text)) == ["12,30 €"]
    assert turnover(html.fromstring(client.get(url, params={"year": ""}).text)) == ["159,90 €", "61,50 USD"]
    assert turnover(html.fromstring(client.get(other_url, params={"year": ""}).text)) == ["135,30 CZK"]


def test_invoice_summary_follows_search(data_dir):
    profiles.create("Firma", "test")
    client = FormClient(app)
    url = f"{P}/faktury"
    for name in ("Alfa", "Beta"):
        client.post(f"{P}/partneri/novy", data={"name": name})
    for partner_id, number, due, price in [
        (1, "A-1", "2022-01-15", "100"),
        (1, "A-2", "2999-01-01", "10"),
        (2, "B-1", "2022-01-15", "1000"),
    ]:
        form = _invoice_form(partner_id, number) | {
            "issue_date": "2022-01-01", "delivery_date": "2022-01-01", "due_date": due, "price": [price],
        }
        assert client.post(f"{url}/nova", data=form, follow_redirects=False).status_code == 303

    def summary(q, status=""):
        page = html.fromstring(client.get(url, params={"year": "2022", "q": q, "status": status}).text)
        return [" ".join(dd.text_content().split()) for dd in page.xpath('//dl[@class="stats"]/div/dd')]

    alfa = ["135,30 € 2 faktúry", "1 faktúra", "135,30 €"]
    assert summary("") == ["1 365,30 € 3 faktúry", "2 faktúry", "1 365,30 €"]
    assert summary("alfa") == summary("alfa", "overdue") == summary("alfa", "paid") == alfa
    assert summary("A-2") == ["12,30 € 1 faktúra", "0 faktúr", "12,30 €"]
    assert summary("nič") == ["0,00 € 0 faktúr", "0 faktúr", "0,00 €"]


def test_invoice_payment_history_and_settlement(data_dir):
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    form = _invoice_form(1, "PLATBY") | {
        "issue_date": "2022-01-01", "due_date": "2022-01-15", "delivery_date": "2022-01-01",
        "price": ["1000"], "vat": ["0"],
    }
    response = client.post(f"{P}/faktury/nova", data=form, follow_redirects=False)
    assert response.status_code == 303
    url = response.headers["location"].split("?")[0]
    client.post(f"{P}/faktury/nova", data=form | {"number": "DRUHÁ"}, follow_redirects=False)
    history = f"{url}/uhrady"
    token = db.use(profile.path)
    try:
        for amount, day in (("300,00", "2022-01-10"), ("200", "2022-01-20")):
            response = client.post(history, data={"payment_key": secrets.token_hex(16), "amount": amount, "payment_date": day},
                                   follow_redirects=False)
            assert response.status_code == 303 and "?msg=" in response.headers["location"]

        inv = invoices.load(1)
        first, second = inv.payments
        assert inv.is_partially_paid and inv.is_overdue and not inv.is_paid
        assert inv.paid_amount == 500 and inv.balance == 500 and inv.paid_date is None
        assert "Čiastočne uhradená" in client.get(url).text
        assert "<b>PLATBY</b>" in client.get(f"{P}/faktury?status=overdue&year=").text
        assert "1\u00a0500,00\u00a0€" in client.get(f"{P}/faktury?status=unpaid&year=").text

        for amount, day in (("NaN", "2022-01-20"), ("2,001", "2022-01-20"), ("50", "2022-02-31")):
            response = client.post(history, data={"payment_key": secrets.token_hex(16), "amount": amount, "payment_date": day},
                                   follow_redirects=False)
            assert "?err=" in response.headers["location"]
        assert client.post(f"{P}/faktury/2/uhrady/{second.id}/zmazat").status_code == 404
        assert len(invoices.load(1).payments) == 2

        client.post(f"{history}/{second.id}", data={"amount": "250", "payment_date": "2022-01-21"},
                    follow_redirects=False)
        client.post(f"{history}/{first.id}/zmazat", follow_redirects=False)
        inv = invoices.load(1)
        assert [(p.amount, p.payment_date) for p in inv.payments] == [(Decimal("250"), "2022-01-21")]
        assert inv.balance == 750

        for _ in range(2):
            client.post(f"{url}/uhrada", data={"paid_date": "2022-01-22"}, follow_redirects=False)
        inv = invoices.load(1)
        assert [p.amount for p in inv.payments] == [250, 750]
        assert inv.is_paid and inv.paid_date == "2022-01-22" and inv.balance == 0
        assert "<b>PLATBY</b>" in client.get(f"{P}/faktury?status=paid&year=").text
        assert "<b>PLATBY</b>" not in client.get(f"{P}/faktury?status=unpaid&year=").text
    finally:
        db.release(token)


def test_credit_note_stays_unpaid_until_refunded(data_dir):
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    form = _invoice_form(1, "DOBROPIS") | {"price": ["-100"], "vat": ["23"]}
    url = client.post(f"{P}/faktury/nova", data=form, follow_redirects=False).headers["location"].split("?")[0]
    client.post(f"{P}/faktury/nova", data=_invoice_form(1, "NULA") | {"price": ["0"]}, follow_redirects=False)
    token = db.use(profile.path)
    try:
        inv = invoices.load(1)
        assert inv.payable == -123 and not inv.is_paid and inv.balance == -123
        assert "<b>DOBROPIS</b>" in client.get(f"{P}/faktury?status=unpaid&year=").text
        assert "Vyrovnaná" not in client.get(url).text

        client.post(f"{url}/uhrady", data={"payment_key": secrets.token_hex(16), "amount": "23", "payment_date": "2026-12-01"})
        inv = invoices.load(1)
        assert inv.is_partially_paid and inv.balance == -100

        client.post(f"{url}/uhrada", data={"paid_date": "2026-12-02"}, follow_redirects=False)
        inv = invoices.load(1)
        assert [p.amount for p in inv.payments] == [23, 100]
        assert inv.is_paid and inv.balance == 0 and inv.paid_date == "2026-12-02"

        zero = invoices.load(2)
        assert zero.payable == 0 and zero.is_paid and not zero.payments
    finally:
        db.release(token)


def test_migration_records_refund_of_paid_credit_note(tmp_path):
    path = tmp_path / "stara.sqlite"
    _legacy_db(path)
    conn = sqlite3.connect(path)
    iid = conn.execute(
        "INSERT INTO invoices (number, partner_id, buyer_json, supplier_json, issue_date, delivery_date, "
        "due_date, paid_date) VALUES ('DOB1', 1, '{}', '{}', '2026-02-01', '2026-02-01', '2026-02-15', "
        "'2026-02-10')").lastrowid
    conn.execute("INSERT INTO invoice_items (invoice_id, position, description, quantity, unit_price, "
                 "vat_rate) VALUES (?, 1, 'Vrátenie', '1', '-100', '23')", (iid,))
    conn.commit()
    conn.close()
    db.init(path)
    c = db.connect(path)
    inv = invoices._load(c, c.execute("SELECT id FROM invoices WHERE number = 'DOB1'").fetchone()[0])
    assert [(p.amount, p.payment_date) for p in inv.payments] == [(Decimal("123.00"), "2026-02-10")]
    assert inv.is_paid and inv.balance == 0
    c.close()


def test_invoice_advance_in_balance_and_exports(data_dir):
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/nastavenia", data={"company_name": "Firma", "iban": "SK3112000000198742637541"})
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    form = _invoice_form(1, "ZALOHA")
    response = client.post(f"{P}/faktury/nova", data=form | {"advance_amount": "123,01"})
    assert "Odpočet zálohy nesmie presiahnuť" in response.text
    assert 'name="advance_amount" value="123,01"' in response.text

    response = client.post(f"{P}/faktury/nova", data=form | {"advance_amount": "100"},
                           follow_redirects=False)
    url = response.headers["location"].split("?")[0]
    token = db.use(profile.path)
    try:
        inv = invoices.load(1)
        assert inv.totals.gross == 123 and inv.advance_amount == 100 and inv.balance == 23
        assert pdf.qr_svg(inv)
        xml = etree.fromstring(client.get(f"{url}/xml").content)
        ns = {"cbc": ubl.NS_CBC, "cac": ubl.NS_CAC}
        total = xml.find("cac:LegalMonetaryTotal", ns)
        assert total.findtext("cbc:PrepaidAmount", namespaces=ns) == "100.00"
        assert total.findtext("cbc:PayableAmount", namespaces=ns) == "23.00"
        assert "Odpočet zálohy" in client.get(f"{url}/nahlad").text
        assert client.post(f"{url}/upravit", data=form | {"advance_amount": "123"},
                           follow_redirects=False).status_code == 303
        inv = invoices.load(1)
        assert inv.is_paid and inv.balance == 0 and not inv.payments and inv.paid_date is None
        assert "<b>ZALOHA</b>" in client.get(f"{P}/faktury?status=paid&year=").text
        assert "Vyrovnaná zálohou" in client.get(url).text
        assert pdf.qr_svg(inv) is None
        assert "<b>ZALOHA</b>" not in client.get(f"{P}/faktury?status=overdue&year=").text
        assert 'name="advance_amount" value=""' in client.get(f"{P}/faktury/nova?kopia=1").text
    finally:
        db.release(token)


@pytest.mark.parametrize(("fmt", "error"), [
    ("{C:4}-{C:4}", "presne jeden čítač"),
    ("FA-{RRRR}", "presne jeden čítač"),
    ("{YYYY}-{C}", "Nepodporovaný alebo neúplný token"),
    ("FA-{C}-{MM", "Nepodporovaný alebo neúplný token"),
    ("FA-{C}}", "Nepodporovaný alebo neúplný token"),
    ("{C:0}", "1 až 32"),
    ("{C:9999999999999999999}", "1 až 32"),
])
def test_invalid_number_format_keeps_previous_settings(data_dir, fmt, error):
    profiles.create("Moja Firma", "test")
    client = FormClient(app)
    assert client.post(f"{P}/nastavenia", data={"number_format": "FA-{C}"},
                       follow_redirects=False).status_code == 303

    response = client.post(f"{P}/nastavenia", data={"number_format": fmt, "company_name": "Návrh"},
                           follow_redirects=False)
    assert response.status_code == 200 and error in response.text
    assert f'name="number_format" value="{fmt}"' in response.text
    assert 'name="company_name" value="Návrh"' in response.text

    settings = client.get(f"{P}/nastavenia")
    assert settings.status_code == 200
    assert 'name="number_format" value="FA-{C}"' in settings.text
    assert 'name="company_name" value="Moja Firma"' in settings.text
    new_invoice = client.get(f"{P}/faktury/nova")
    assert new_invoice.status_code == 200
    assert 'name="number" value="FA-0001"' in new_invoice.text


def test_previously_saved_invalid_number_format_can_be_repaired(data_dir):
    profile = profiles.create("Moja Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    issued = client.post(f"{P}/faktury/nova", data=_invoice_form(1, "TEST-1"),
                         follow_redirects=False)
    assert issued.status_code == 303

    token = db.use(profile.path)
    try:
        db.save_settings({"number_format": "{C:4}-{C:4}"})
    finally:
        db.release(token)

    settings = client.get(f"{P}/nastavenia")
    assert settings.status_code == 200
    assert 'name="number_format" value="{C:4}-{C:4}"' in settings.text
    assert "presne jeden čítač" in settings.text

    new_invoice = client.get(f"{P}/faktury/nova", follow_redirects=False)
    assert new_invoice.status_code == 303
    assert new_invoice.headers["location"].startswith(f"{P}/nastavenia?err=")

    repaired = client.post(f"{P}/nastavenia", data={"number_format": "  FA.{C:01}/{MM}  "},
                           follow_redirects=False)
    assert repaired.status_code == 303
    number = f"FA.1/{date.today():%m}"
    assert f"<b>{number}</b>" in client.get(f"{P}/nastavenia").text
    assert f'name="number" value="{number}"' in client.get(f"{P}/faktury/nova").text
    assert "TEST-1" in client.get(f"{P}/faktury?year=").text


@pytest.mark.parametrize("value", ["14 dní", "-1", "1,5", "²", "1000", "99999999999"])
def test_invalid_due_days_are_refused(data_dir, value):
    profiles.create("Moja Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/nastavenia", data={"default_due_days": "30"})

    response = client.post(f"{P}/nastavenia", data={"default_due_days": value, "company_name": "Návrh"},
                           follow_redirects=False)
    assert response.status_code == 200 and "celé číslo od 0 do 999" in response.text
    assert f'name="default_due_days" value="{value}"' in response.text
    assert 'name="company_name" value="Návrh"' in response.text
    settings = client.get(f"{P}/nastavenia").text
    assert 'name="default_due_days" value="30"' in settings and 'value="Moja Firma"' in settings

    response = client.post(f"{P}/partneri/novy", data={"name": "Zákazník", "due_days": value},
                           follow_redirects=False)
    assert response.status_code == 200 and "celé číslo od 0 do 999" in response.text
    assert "Zákazník" not in client.get(f"{P}/partneri").text


@pytest.mark.parametrize("value,days", [(" 0 ", 0), ("", 14), ("999", 999)])
def test_valid_due_days_are_used(data_dir, value, days):
    profiles.create("Moja Firma", "test")
    client = FormClient(app)
    assert client.post(f"{P}/nastavenia", data={"default_due_days": value},
                       follow_redirects=False).status_code == 303
    page = html.fromstring(client.get(f"{P}/faktury/nova").text)
    issue, due = (date.fromisoformat(page.xpath(f"//input[@name='{name}']/@value")[0])
                  for name in ("issue_date", "due_date"))
    assert (due - issue).days == days


def test_previously_saved_invalid_due_days_can_be_repaired(data_dir):
    profile = profiles.create("Moja Firma", "test")
    token = db.use(profile.path)
    try:
        db.save_settings({"default_due_days": "14 dní"})
    finally:
        db.release(token)
    client = FormClient(app)

    response = client.get(f"{P}/faktury/nova", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith(f"{P}/nastavenia?err=")
    settings = client.get(f"{P}/nastavenia").text
    assert 'name="default_due_days" value="14 dní"' in settings and "celé číslo od 0 do 999" in settings

    client.post(f"{P}/nastavenia", data={"default_due_days": "14"})
    assert client.get(f"{P}/faktury/nova").status_code == 200


def test_partner_with_previously_saved_invalid_due_days_can_be_repaired(data_dir):
    profile = profiles.create("Moja Firma", "test")
    client = FormClient(app)
    for name in ("Chybný", "Bez splatnosti"):
        client.post(f"{P}/partneri/novy", data={"name": name})
    detail = client.post(f"{P}/faktury/nova", data=_invoice_form(1, "TEST-1"),
                         follow_redirects=False).headers["location"].split("?")[0]
    token = db.use(profile.path)
    try:
        with db.tx() as c:
            c.execute("UPDATE partners SET due_days = 4000000 WHERE id = 1")
    finally:
        db.release(token)

    for query in ("partner_id=1", f"kopia={detail.rsplit('/', 1)[1]}"):
        response = client.get(f"{P}/faktury/nova?{query}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith(f"{P}/partneri/1?err=")
        assert "oprav splatnosť partnera" in client.get(response.headers["location"]).text

    # The other partners stay usable and the form does not offer the wrong value.
    client.post(f"{P}/nastavenia", data={"default_due_days": "21"})
    for url in (f"{P}/faktury/nova", f"{P}/faktury/nova?partner_id=2", f"{detail}/upravit"):
        response = client.get(url)
        assert response.status_code == 200
        options = html.fromstring(response.text).xpath("//select[@id='partner']/option")
        assert {o.get("value"): o.get("data-due") for o in options} == {"": "21", "1": "", "2": "21"}
        assert ["neplatná splatnosť" in o.text for o in options].count(True) == 1

    client.post(f"{P}/partneri/1", data={"name": "Chybný", "due_days": "30"})
    assert client.get(f"{P}/faktury/nova?partner_id=1").status_code == 200


def test_numbering_matches_existing_numbers_with_literal_separators(data_dir):
    profile = profiles.create("Moja Firma", "test")
    client = FormClient(app)
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    for number in ("26.11/09", "26.9/08", "26x20/08", "26.10/08"):
        response = client.post(f"{P}/faktury/nova", data=_invoice_form(1, number),
                               follow_redirects=False)
        assert response.status_code == 303

    token = db.use(profile.path)
    try:
        assert invoices.next_number("{RR}.{C:1}/{MM}", date(2026, 8, 1)) == "26.11/08"
    finally:
        db.release(token)


def test_deleted_invoice_number_is_not_offered_again(data_dir):
    today = date.today()
    client = FormClient(app)
    for slug in ("test", "druha"):
        profiles.create(slug, slug)
        client.post(f"/p/{slug}/partneri/novy", data={"name": "Zákazník"})

    def offered(slug="test"):
        page = html.fromstring(client.get(f"/p/{slug}/faktury/nova").text)
        return page.xpath("//input[@name='number']/@value")[0]

    def issue(number):
        form = _invoice_form(1, number) | {"issue_date": today.isoformat()}
        return client.post(f"{P}/faktury/nova", data=form, follow_redirects=False)

    first, second = f"{today.year}0001", f"{today.year}0002"
    assert offered() == first
    url = issue(first).headers["location"].split("?")[0]
    assert issue(first).status_code == 200  # a second form opened with the same number is refused
    assert client.post(f"{url}/zmazat", follow_redirects=False).status_code == 303
    assert client.get(url).status_code == 404
    assert offered() == second and offered("druha") == first
    assert second in client.get(f"{P}/nastavenia").text

    # The series continues after a change of the year format, and in an exported copy.
    client.post(f"{P}/nastavenia", data={"number_format": "{RR}{C:3}"})
    assert offered() == f"{today.year % 100:02d}002"
    copy = profiles.import_bytes(profiles.export_bytes("test"), "kopia.sqlite")
    assert offered(copy.slug) == f"{today.year % 100:02d}002"

    # The number may still be entered by hand and the invoice deleted again.
    url = issue(first).headers["location"].split("?")[0]
    assert client.post(f"{url}/zmazat", follow_redirects=False).status_code == 303
    assert offered() == f"{today.year % 100:02d}002"


def test_new_invoice_continues_existing_series_after_year_format_change(data_dir, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 21)

    monkeypatch.setattr(invoices, "date", FixedDate)
    profiles.create("Moja Firma", "test")
    client = FormClient(app)
    settings_url = f"{P}/nastavenia"
    new_invoice_url = f"{P}/faktury/nova"
    client.post(f"{P}/partneri/novy", data={"name": "Zákazník"})
    assert client.post(settings_url, data={"number_format": "{RR}{C:3}"},
                       follow_redirects=False).status_code == 303

    for number, issue_date in [
        ("26005", "2026-12-19"),
        ("26004", "2026-12-20"),
        ("25999", "2025-12-20"),
        ("26999", "2025-12-20"),
        ("FA-26999", "2026-12-20"),
    ]:
        form = _invoice_form(1, number) | {"issue_date": issue_date}
        assert client.post(new_invoice_url, data=form, follow_redirects=False).status_code == 303

    assert client.post(settings_url, data={"number_format": "{RRRR}{C:4}"},
                       follow_redirects=False).status_code == 303
    response = client.get(new_invoice_url)
    assert response.status_code == 200
    assert 'name="number" value="20260006"' in response.text
    assert 'name="variable_symbol" value="20260006"' in response.text
    assert "<b>20260006</b>" in client.get(settings_url).text
    assert "26005" in client.get(f"{P}/faktury?year=").text

    assert client.post(new_invoice_url, data=_invoice_form(1, "20260002"),
                       follow_redirects=False).status_code == 303
    assert 'name="number" value="20260006"' in client.get(new_invoice_url).text

    assert client.post(new_invoice_url, data=_invoice_form(1, "20260006"),
                       follow_redirects=False).status_code == 303
    assert 'name="number" value="20260007"' in client.get(new_invoice_url).text


def test_companies_are_separate_databases(data_dir):
    client = FormClient(app)
    for name, slug in [("Prvá s.r.o.", "prva"), ("Druhá s.r.o.", "druha")]:
        r = client.post("/firmy/nova", data={"name": name, "slug": slug}, follow_redirects=False)
        assert r.headers["location"].startswith(f"/p/{slug}/nastavenia")
        client.post(f"/p/{slug}/nastavenia", data={"company_name": name, "iban": "SK3112000000198742637541",
                                                   "company_ico": "12345678"})
        client.post(f"/p/{slug}/partneri/novy", data={"name": f"Zákazník {slug}"})
    assert [c.slug for c in profiles.list_all()] == ["druha", "prva"]

    numbers = {}
    for slug in ("prva", "druha"):
        r = client.get(f"/p/{slug}/faktury/nova")
        numbers[slug] = re.search(r'name="number" value="([^"]+)"', r.text).group(1)
        r = client.post(f"/p/{slug}/faktury/nova", data=_invoice_form(1, numbers[slug]),
                        follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith(f"/p/{slug}/faktury/1")
    assert numbers["prva"] == numbers["druha"]  # each company has its own number series

    prva = client.get("/p/prva/faktury?year=").text
    assert "Zákazník prva" in prva and "Zákazník druha" not in prva and "Prvá s.r.o." in prva
    xml = client.get("/p/druha/faktury/1/xml").text
    assert "Druhá s.r.o." in xml and "Prvá s.r.o." not in xml

    # without a prefix there is no single company to pick → the company list
    r = client.get("/faktury", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/firmy"
    assert client.get("/p/neexistuje/faktury").status_code == 404
    assert client.get("/p/a..b/faktury").status_code == 404


def test_old_urls_redirect_to_the_only_company(data_dir):
    profiles.create("Jediná s.r.o.", "jedina")
    client = FormClient(app)
    r = client.get("/faktury?status=unpaid", follow_redirects=False)
    assert r.headers["location"] == "/p/jedina/faktury?status=unpaid"
    assert client.get("/", follow_redirects=False).headers["location"] == "/p/jedina/faktury"


def test_export_import_archive(data_dir):
    client = FormClient(app)
    profiles.create("Export s.r.o.", "export")
    client.post("/p/export/partneri/novy", data={"name": "Odberateľ exportu"})
    data = client.get("/firmy/export/export").content
    assert data.startswith(profiles.SQLITE_MAGIC)

    r = client.post("/firmy/import", files={"file": ("kopia.sqlite", data)}, data={"slug": ""},
                    follow_redirects=False)
    assert r.status_code == 303 and "err" not in r.headers["location"]
    assert "Odberateľ exportu" in client.get("/p/kopia/partneri").text

    r = client.post("/firmy/import", files={"file": ("x.sqlite", b"not a database")})
    assert "nie je SQLite" in r.text
    r = client.post("/firmy/import", files={"file": ("export.sqlite", data)}, data={"slug": "export"})
    assert "už existuje" in r.text

    # an old single-database file is migrated on import
    _legacy_db(data_dir / "stara.sqlite")
    client.post("/firmy/import", files={"file": ("stara.sqlite", (data_dir / "stara.sqlite").read_bytes())})
    _assert_current_schema(profiles.path_of("stara"))

    client.post("/firmy/kopia/archivovat")
    assert not profiles.exists("kopia") and client.get("/p/kopia/faktury").status_code == 404
    assert "kopia" in client.get("/firmy").text
    client.post("/firmy/kopia/obnovit")
    assert profiles.exists("kopia")


def test_slugify():
    assert profiles.slugify("Štúdio Ďaleko, s.r.o.") == "studio-daleko-s-r-o"
    assert profiles.slugify("!!!") == "firma"
    assert not profiles.valid_slug("../x") and not profiles.valid_slug("-a") and profiles.valid_slug("a-1")


def test_smtp_password_per_company(monkeypatch):
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD", "spolocne")
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD_MOJA_FIRMA", "vlastne")
    assert mailer.password("moja-firma") == "vlastne"
    assert mailer.password("ina") == "spolocne"


@pytest.mark.parametrize("company_password", ["vlastne", ""])
def test_settings_test_email_uses_unsaved_smtp(data_dir, monkeypatch, company_password):
    profiles.create("Uložená firma", "test")
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD_TEST", company_password)
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD", "spolocne")
    smtp_server = MagicMock()
    smtp_server.__enter__.return_value = smtp_server
    smtp = Mock(return_value=smtp_server)
    monkeypatch.setattr(mailer.smtplib, "SMTP", smtp)
    client = FormClient(app)
    settings_url = P + "/nastavenia"
    test_url = settings_url + "/email/test"
    saved_settings = {"smtp_host": "smtp.ulozene.sk", "smtp_bcc": "archiv@example.sk"}
    assert client.post(settings_url, data=saved_settings, follow_redirects=False).status_code == 303
    page = html.fromstring(client.get(settings_url).text)
    assert page.xpath("//dialog/form/@data-url") == [test_url]
    assert page.xpath("//button[@id='test-email-open']") and page.xpath("//*[@id='test-email-result']")
    saved = dict(page.forms[0].form_values())
    assert all(saved[key] == value for key, value in saved_settings.items())
    fields = {"to": "test@example.sk", "email_provider": "smtp", "company_name": "Testovacia firma",
              "smtp_host": "smtp.neulozene.sk", "smtp_port": "2525", "smtp_security": "starttls",
              "smtp_user": "ucto", "smtp_from": "Faktúry <faktury@example.sk>"}

    response = client.post(test_url, data=fields)
    assert response.status_code == 200 and response.json() == {"message": "Odoslané na test@example.sk"}
    smtp.assert_called_once_with("smtp.neulozene.sk", 2525, timeout=30)
    smtp_server.starttls.assert_called_once()
    smtp_server.login.assert_called_once_with("ucto", company_password or "spolocne")
    msg, = smtp_server.send_message.call_args.args
    assert smtp_server.send_message.call_args.kwargs == {"to_addrs": ["test@example.sk"]}
    assert str(msg["From"]) == "Faktúry <faktury@example.sk>"
    assert str(msg["To"]) == "test@example.sk"
    assert msg["Subject"] == "Testovací e-mail z Fakturácie – Testovacia firma"
    assert msg["Cc"] is None and msg["Bcc"] is None
    assert msg.get_content_type() == "text/plain" and not list(msg.iter_attachments())
    assert dict(html.fromstring(client.get(settings_url).text).forms[0].form_values()) == saved

    smtp.reset_mock()
    assert client.post(test_url, data=fields, headers={"Origin": "https://example.net"}).status_code == 403
    for invalid in ("", "test@example.sk, iny@example.sk", "test@"):
        response = client.post(test_url, data=fields | {"to": invalid})
        assert response.status_code == 400 and response.json()["detail"] == "Zadaj jednu platnú e-mailovú adresu."
    smtp.assert_not_called()

    error = mailer.smtplib.SMTPAuthenticationError(535, b"Authentication failed")
    smtp_server.login.side_effect = error
    response = client.post(test_url, data=fields)
    assert response.status_code == 400 and response.json() == {"detail": str(error)}


@pytest.mark.parametrize("google_scopes", [
    pytest.param(gmail.SCOPES, id="requested-scopes"),
    pytest.param(("openid", "email", gmail.SEND_SCOPE, "https://www.googleapis.com/auth/userinfo.profile"),
                 id="google-scope-alias-and-extra-profile"),
])
def test_invoice_email_via_gmail_and_custom_smtp(data_dir, monkeypatch, google_scopes):
    monkeypatch.setattr(validate, "validate", lambda _xml: validate.Result())
    profiles.create("Test e-mailu", "test")
    profiles.create("Iná firma", "ina")
    origin = "http://127.0.0.1:8765"
    client = FormClient(app, base_url=origin, client=("127.0.0.1", 50000), headers={"Origin": origin})
    settings_url = P + "/nastavenia"
    client.post(P + "/partneri/novy", data={"name": "Zákazník"})
    invoice = client.post(P + "/faktury/nova", data=_invoice_form(1, "MAIL-1"), follow_redirects=False)
    invoice_url = invoice.headers["location"].split("?")[0]
    send_url = invoice_url + "/odoslat"
    fields = {"to": "ucto@example.sk", "cc": "druha@example.sk", "subject": "Faktúra MAIL-1",
              "body": "Dobrý deň", "attach_xml": "1"}

    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_ID", "test.apps.googleusercontent.com")
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD_TEST", "smtp-secret")
    sent_messages = []
    exchanges = []
    refresh_revoked = False

    def google_response(_session, request, **_kwargs):
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        if request.url == gmail.TOKEN_URL:
            body = request.body.decode() if isinstance(request.body, bytes) else request.body
            params = parse_qs(body)
            assert params["client_id"] == ["test.apps.googleusercontent.com"]
            assert params["client_secret"] == ["client-secret"]
            if params["grant_type"] == ["authorization_code"]:
                exchanges.append(params)
                data = {"access_token": "user-token", "refresh_token": "refresh-secret",
                        "token_type": "Bearer", "expires_in": 3600, "scope": " ".join(google_scopes)}
            else:
                assert params["grant_type"] == ["refresh_token"]
                assert params["refresh_token"] == ["refresh-secret"]
                if refresh_revoked:
                    response.status_code = 400
                    data = {"error": "invalid_grant"}
                else:
                    data = {"access_token": "send-token", "token_type": "Bearer", "expires_in": 3600}
        elif request.url == gmail.USERINFO_URL:
            assert request.headers["Authorization"] == "Bearer user-token"
            data = {"email": "faktury@gmail.com", "email_verified": True}
        else:
            assert request.url == gmail.SEND_URL
            assert request.headers["Authorization"] == "Bearer send-token"
            raw = base64.urlsafe_b64decode(json.loads(request.body)["raw"])
            sent_messages.append(BytesParser(policy=policy.default).parsebytes(raw))
            data = {"id": "message-1"}
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", google_response)
    smtp = Mock()
    smtp_ssl = Mock()
    monkeypatch.setattr(mailer.smtplib, "SMTP", smtp)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", smtp_ssl)
    smtp_server = MagicMock()
    smtp_server.__enter__.return_value = smtp_server
    smtp_ssl.return_value = smtp_server

    assert dict(html.fromstring(client.get(settings_url).text).forms[0].form_values())["email_provider"] == "smtp"
    client.post(settings_url, data={
        "email_provider": "gmail", "smtp_host": "smtp.example.sk", "smtp_port": "465", "smtp_security": "ssl",
        "smtp_user": "ucto@example.sk", "smtp_from": "firma@example.sk", "smtp_bcc": "archiv@example.sk",
    })
    send_page = client.get(send_url)
    assert "Pripoj účet Google" in send_page.text
    assert html.fromstring(send_page.text).xpath("//button[@disabled and text()='Odoslať']")
    assert "Odoslanie zlyhalo" in client.post(send_url, data=fields).text

    result = client.post(settings_url + "/gmail/pripojit", follow_redirects=False)
    authorize_url = urlsplit(result.headers["location"])
    params = parse_qs(authorize_url.query)
    callback = settings_url + "/gmail/callback"
    assert authorize_url.hostname == "accounts.google.com"
    assert params["redirect_uri"] == [origin + callback]
    assert set(params["scope"][0].split()) == set(gmail.SCOPES)
    assert params["access_type"] == ["offline"] and params["code_challenge_method"] == ["S256"]
    assert params["code_challenge"]

    code = {"code": "authorization-code", "state": params["state"][0]}
    assert "neplatné" in client.get(callback, params=code | {"state": "nesprávny"}).text
    assert "neplatné" in client.get(callback.replace("/p/test/", "/p/ina/"), params=code).text
    assert not exchanges
    authorized = client.get(callback, params=code)
    assert "Účet Google bol pripojený" in authorized.text and "faktury@gmail.com" in authorized.text
    assert all(value not in authorized.text for value in ("refresh-secret", "client-secret", "test.apps.googleusercontent.com"))
    assert exchanges[0]["redirect_uri"] == [origin + callback]
    assert exchanges[0]["code"] == ["authorization-code"] and exchanges[0]["code_verifier"]
    assert "neplatné" in client.get(callback, params=code).text
    assert len(exchanges) == 1
    assert not (data_dir / "gmail" / "ina.json").exists()
    assert (data_dir / "gmail" / "test.json").stat().st_mode & 0o077 == 0

    refresh_revoked = True
    assert "Prístup ku Gmailu vypršal" in client.post(send_url, data=fields).text
    assert "Odoslaná" not in client.get(invoice_url).text and not sent_messages
    refresh_revoked = False
    sent = client.post(send_url, data=fields)
    assert "Faktúra bola odoslaná" in sent.text and "Odoslaná" in sent.text
    smtp.assert_not_called()
    smtp_ssl.assert_not_called()
    msg, = sent_messages
    assert msg["From"].addresses[0].addr_spec == "faktury@gmail.com"
    assert str(msg["To"]) == "ucto@example.sk" and str(msg["Cc"]) == "druha@example.sk"
    assert str(msg["Bcc"]) == "archiv@example.sk"
    assert [part.get_filename() for part in msg.iter_attachments()] == ["faktura-MAIL-1.pdf", "faktura-MAIL-1.xml"]

    client.post(settings_url, data={"email_provider": "smtp"})
    test = client.post(settings_url + "/email/test", data={"email_provider": "gmail", "to": "test@example.sk"})
    assert test.status_code == 200 and test.json() == {"message": "Odoslané na test@example.sk"}
    test_msg = sent_messages[1]
    assert test_msg["From"].addresses[0].addr_spec == "faktury@gmail.com"
    assert str(test_msg["To"]) == "test@example.sk"
    assert test_msg["Bcc"] is None and not list(test_msg.iter_attachments())
    smtp.assert_not_called()
    smtp_ssl.assert_not_called()
    client.post(settings_url, data={"email_provider": "gmail"})

    disconnected = client.post(settings_url + "/gmail/odpojit")
    assert "Účet Google bol odpojený" in disconnected.text
    assert "Pripoj účet Google" in client.get(send_url).text
    assert not (data_dir / "gmail" / "test.json").exists()
    client.post(settings_url, data={"email_provider": "smtp"})
    sent = client.post(send_url, data={**fields, "attach_xml": ""})
    assert "Faktúra bola odoslaná" in sent.text
    assert smtp_ssl.call_args.args == ("smtp.example.sk", 465)
    smtp_server.login.assert_called_with("ucto@example.sk", "smtp-secret")
    msg = smtp_server.send_message.call_args.args[0]
    assert msg["From"].addresses[0].addr_spec == "firma@example.sk"
    assert msg["Bcc"] is None
    assert [part.get_filename() for part in msg.iter_attachments()] == ["faktura-MAIL-1.pdf"]


@pytest.mark.parametrize(("token_response", "expected"), [
    ({"error": "invalid_client", "error_description": "sensitive detail"}, "invalid_client"),
    ({"error": "redirect_uri_mismatch"}, "http://127.0.0.1:9000/p/test/"),
    ({"access_token": "access", "refresh_token": "refresh", "token_type": "Bearer", "expires_in": 3600,
      "scope": f"openid {gmail.EMAIL_SCOPE}"}, "Google neudelil potrebné oprávnenia"),
])
def test_gmail_rejected_authorization_reports_reason(data_dir, monkeypatch, token_response, expected):
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_ID", "test.apps.googleusercontent.com")
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_SECRET", "client-secret")
    callback = "http://127.0.0.1:9000/p/test/nastavenia/gmail/callback"
    _, state = gmail.start_authorization("test", callback)

    def google_response(_session, request, **_kwargs):
        assert request.url == gmail.TOKEN_URL
        response = requests.Response()
        response.status_code = 400 if "error" in token_response else 200
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(token_response).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", google_response)
    with pytest.raises(gmail.GmailError, match=expected) as exc:
        gmail.finish_authorization("test", callback, state, state, "code")
    assert "sensitive detail" not in str(exc.value)
    assert not (data_dir / "gmail" / "test.json").exists()


def test_gmail_client_settings_come_from_env(data_dir, monkeypatch):
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_SECRET", "")
    profiles.create("Prvá firma", "test")
    profiles.create("Druhá firma", "ina")
    url = P + "/nastavenia"
    origin = "http://127.0.0.1:8765"
    client = FormClient(app, base_url=origin, client=("127.0.0.1", 50000), headers={"Origin": origin})
    remote_origin = "http://localhost:9000"
    remote = FormClient(app, base_url=remote_origin, client=("192.0.2.1", 50000), headers={"Origin": remote_origin})
    fields = {"email_provider": "gmail", "google_client_id": "ignored.apps.googleusercontent.com",
              "google_client_secret": "private-test-secret"}
    saved = client.post(url, data=fields)
    assert "FAKTURACIA_GOOGLE_CLIENT_ID" in saved.text
    assert saved.headers["cache-control"] == "no-store"
    assert not html.fromstring(saved.text).xpath("//input[starts-with(@name, 'google_client_')]")
    for key in ("google_client_id", "google_client_secret"):
        assert fields[key] not in saved.text
        assert fields[key].encode() not in profiles.export_bytes("test")

    monkeypatch.setattr("app.main.BASE", data_dir / "app")
    (data_dir / ".env").write_text(
        "FAKTURACIA_GOOGLE_CLIENT_ID=env.apps.googleusercontent.com\n"
        "FAKTURACIA_GOOGLE_CLIENT_SECRET=env-test-secret\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("FAKTURACIA_GOOGLE_CLIENT_ID")
    monkeypatch.delenv("FAKTURACIA_GOOGLE_CLIENT_SECRET")
    _load_env()

    connect = "/nastavenia/gmail/pripojit"
    page = client.get(url).text
    assert html.fromstring(page).xpath(f"//button[@formaction='{P}{connect}']")
    assert "env.apps.googleusercontent.com" not in page
    assert "env-test-secret" not in page
    assert not html.fromstring(remote.get(url).text).xpath(f"//button[@formaction='{P}{connect}']")
    assert "lokálnu adresu aplikácie http://127.0.0.1:9000." in remote.post(P + connect).text

    for prefix in (P, "/p/ina"):
        authorize = client.post(prefix + connect, follow_redirects=False)
        params = parse_qs(urlsplit(authorize.headers["location"]).query)
        assert params["client_id"] == ["env.apps.googleusercontent.com"]
        assert "env-test-secret" not in authorize.headers["location"]
    monkeypatch.delenv("FAKTURACIA_GOOGLE_CLIENT_SECRET")
    assert gmail.CLIENT_SETUP_ERROR in client.post(P + connect).text


def test_gmail_app_password_needs_no_google_client(data_dir, monkeypatch):
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_SECRET", "")
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD", "spolocne")
    server = MagicMock()
    server.__enter__.return_value = server
    server.send_message.return_value = {}
    smtp = Mock(return_value=server)
    monkeypatch.setattr(mailer.smtplib, "SMTP", smtp)
    profiles.create("Firma", "test")
    origin = "http://127.0.0.1:8765"
    client = FormClient(app, base_url=origin, client=("127.0.0.1", 50000))
    remote = FormClient(app, base_url=origin, client=("192.0.2.1", 50000))
    url = P + "/nastavenia"
    connect = url + "/gmail/heslo"
    account_file = data_dir / "gmail" / "test.json"
    fields = {"gmail_email": "faktury@gmail.com", "gmail_app_password": "abcd efgh ijkl mnop"}
    client.post(url, data={"smtp_host": "smtp.example.sk", "smtp_user": "ucto", "smtp_bcc": "archiv@example.sk"})

    password_link = f"//div[@class='flash warn']/a[@href='{gmail.APP_PASSWORDS_URL}']"
    assert html.fromstring(client.get(url).text).xpath(password_link)
    client.post(P + "/partneri/novy", data={"name": "Zákazník"})
    client.post(P + "/faktury/nova", data=_invoice_form(1, "HESLO-1"), follow_redirects=False)
    send_url = P + "/faktury/1/odoslat"
    assert not html.fromstring(client.get(send_url).text).xpath(password_link)  # own SMTP server
    client.post(url, data={"email_provider": "gmail"})
    assert html.fromstring(client.get(send_url).text).xpath(password_link)

    assert "lokálnu adresu" in remote.post(connect, data=fields).text
    assert "má 16 znakov" in client.post(connect, data=fields | {"gmail_app_password": "bežné heslo"}).text
    assert "platnú e-mailovú adresu" in client.post(connect, data=fields | {"gmail_email": "faktury"}).text
    smtp.assert_not_called()
    rejected = mailer.smtplib.SMTPAuthenticationError(535, b"BadCredentials")
    server.login.side_effect = rejected
    assert "Google odmietol prihlásenie" in client.post(connect, data=fields).text
    server.login.side_effect = None
    smtp.side_effect = OSError("offline")
    assert "Nepodarilo sa spojiť" in client.post(connect, data=fields).text
    smtp.side_effect = None
    assert not account_file.exists()

    smtp.reset_mock()
    connected = client.post(connect, data=fields)
    assert "Účet Google bol pripojený" in connected.text and "faktury@gmail.com" in connected.text
    assert not html.fromstring(connected.text).xpath(password_link)
    assert not html.fromstring(client.get(send_url).text).xpath(password_link)
    assert "abcdefghijklmnop" not in connected.text and "abcd efgh" not in connected.text
    assert dict(html.fromstring(connected.text).forms[0].form_values())["email_provider"] == "gmail"
    smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=30)
    server.starttls.assert_called_once()
    server.login.assert_called_with("faktury@gmail.com", "abcdefghijklmnop")
    server.send_message.assert_not_called()
    if os.name != "nt":
        assert account_file.stat().st_mode & 0o077 == 0
    assert b"abcdefghijklmnop" not in profiles.export_bytes("test")

    settings = {"email_provider": "gmail", "smtp_host": "smtp.example.sk", "smtp_user": "ucto",
                "smtp_bcc": "archiv@example.sk", "company_name": "Firma"}
    assert mailer.setup_error(settings, "test") == ""
    message = {"settings": settings, "slug": "test", "subject": "Faktúra", "body": "Text", "attachments": []}
    delivery = mailer.send(**message, to="odberatel@example.sk")
    assert delivery.accepted == ["odberatel@example.sk", "archiv@example.sk"]
    assert smtp.call_args.args == ("smtp.gmail.com", 587)
    msg, = server.send_message.call_args.args
    assert msg["From"].addresses[0].addr_spec == "faktury@gmail.com" and msg["Bcc"] is None
    server.login.side_effect = rejected
    with pytest.raises(gmail.GmailError, match="Google odmietol prihlásenie"):
        mailer.send(**message, to="odberatel@example.sk")

    # an unfinished OAuth connection cannot replace the app password
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_ID", "test.apps.googleusercontent.com")
    monkeypatch.setenv("FAKTURACIA_GOOGLE_CLIENT_SECRET", "client-secret")
    server.login.side_effect = None
    _, state = gmail.start_authorization("test", origin + url + "/gmail/callback")
    client.post(connect, data=fields)
    with pytest.raises(gmail.GmailError, match="neplatné"):
        gmail.finish_authorization("test", origin + url + "/gmail/callback", state, state, "code")
    assert gmail.account("test").app_password == "abcdefghijklmnop"

    monkeypatch.delenv("FAKTURACIA_GOOGLE_CLIENT_ID")
    client.post(url + "/gmail/odpojit")
    assert not account_file.exists()
    assert mailer.setup_error(settings, "test") == gmail.APP_PASSWORD_SETUP_ERROR


def test_refused_recipients_are_not_reported_as_sent(data_dir, monkeypatch):
    monkeypatch.setattr(validate, "validate", lambda _xml: validate.Result())
    smtp_server = MagicMock()
    smtp_server.__enter__.return_value = smtp_server
    monkeypatch.setattr(mailer.smtplib, "SMTP", Mock(return_value=smtp_server))
    deliver = smtp_server.send_message
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(P + "/nastavenia", data={"smtp_host": "smtp.example.sk", "smtp_from": "firma@example.sk",
                                         "smtp_security": "none", "smtp_bcc": "archiv@example.sk"})
    client.post(P + "/partneri/novy", data={"name": "Zákazník"})
    client.post(P + "/faktury/nova", data=_invoice_form(1, "ODMIETNUTA"), follow_redirects=False)
    detail = P + "/faktury/1"
    fields = {"to": "zly@example.sk", "cc": "ucto@example.sk", "subject": "Vlastný predmet", "body": "Vlastný text"}
    refusal = (550, b"no such user")

    def send(data):
        response = client.post(detail + "/odoslat", data=data)
        return response.text, html.fromstring(response.text)

    def record():
        token = db.use(profile.path)
        try:
            inv = invoices.load(1)
            return bool(inv.sent_at), inv.sent_to
        finally:
            db.release(token)

    # Everybody refused: a readable error, nothing recorded.
    everyone = ["zly@example.sk", "ucto@example.sk", "archiv@example.sk"]
    deliver.side_effect = mailer.smtplib.SMTPRecipientsRefused(dict.fromkeys(everyone, refusal))
    assert "zly@example.sk (550 no such user)" in send(fields)[0]
    assert record() == (False, None)

    # The customer refused, copies accepted: not sent, and the retry is only for the customer.
    deliver.side_effect = None
    deliver.return_value = {"zly@example.sk": refusal}
    text, page = send(fields)
    assert "Server odmietol: zly@example.sk (550 no such user)" in text and "bola odoslaná" not in text
    form = dict(page.xpath("//form[.//input[@name='to']]")[0].form_values())
    assert (form["to"], form["cc"], form["bcc"], form["retry"]) == ("zly@example.sk", "", "", "1")
    assert (form["subject"], form["body"]) == ("Vlastný predmet", "Vlastný text") and "attach_xml" not in form
    assert record() == (False, "ucto@example.sk, archiv@example.sk")
    assert "Odberateľovi neodoslaná" in client.get(detail).text
    assert ">Odoslaná<" not in client.get(P + "/faktury?year=").text

    # A failed retry must not bring back the recipients who already have the invoice.
    deliver.side_effect = OSError("spojenie zlyhalo")
    text, page = send(form)
    assert "Odoslanie zlyhalo: spojenie zlyhalo" in text
    assert dict(page.xpath("//form[.//input[@name='to']]")[0].form_values()) == form
    deliver.side_effect = None

    deliver.return_value = {}
    assert "Faktúra bola odoslaná" in send(form | {"to": "dobry@example.sk"})[0]
    assert deliver.call_args.kwargs["to_addrs"] == ["dobry@example.sk"]
    assert record() == (True, "ucto@example.sk, archiv@example.sk, dobry@example.sk")

    # Only a copy refused: the customer has it, the retry goes to the copy.
    deliver.return_value = {"ucto@example.sk": refusal}
    text, page = send(fields | {"to": "dobry@example.sk"})
    assert page.xpath("//input[@name='to']/@value") == ["ucto@example.sk"]
    assert record() == (True, "dobry@example.sk, archiv@example.sk")

    # A later failed attempt does not erase the earlier delivery.
    deliver.return_value = {"zly@example.sk": refusal}
    send(fields)
    assert record() == (True, "dobry@example.sk, archiv@example.sk")


def test_invoice_links_stay_in_the_company(data_dir, monkeypatch):
    monkeypatch.setattr(validate, "validate", lambda _xml: validate.Result())
    client = FormClient(app)
    for slug in ("alpha", "beta"):
        profiles.create(slug, slug)
        client.post(f"/p/{slug}/partneri/novy", data={"name": "Zákazník"})
        client.post(f"/p/{slug}/faktury/nova", data=_invoice_form(1, f"CISLO-{slug}"), follow_redirects=False)

    for slug in ("alpha", "beta"):
        base = f"/p/{slug}/faktury"
        for page, target in (("/nova", base), ("/1/upravit", base + "/1")):
            cancel, = html.fromstring(client.get(base + page).text).xpath("//a[.='Zrušiť']/@href")
            assert cancel == target
            assert f"CISLO-{slug}" in client.get(cancel, params={"year": ""}).text
        preview, = html.fromstring(client.get(base + "/1").text).xpath("//iframe/@src")
        response = client.get(preview)
        assert response.headers["content-type"] == "application/pdf"
        assert f"CISLO-{slug}" in pypdf.PdfReader(io.BytesIO(response.content)).pages[0].extract_text()


@pytest.mark.parametrize("number, name, ascii_name", [
    ("FA-číslo", "faktura-FA-číslo", "faktura-FA-cislo"),
    ('2026/01 "A"\\B', "faktura-2026-01 -A-B", "faktura-2026-01 -A-B"),
    ("Счёт-1", "faktura-Счёт-1", "faktura--1"),
])
def test_downloads_with_any_invoice_number(data_dir, monkeypatch, number, name, ascii_name):
    monkeypatch.setattr(validate, "validate", lambda _xml: validate.Result())
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(P + "/partneri/novy", data={"name": "Zákazník"})
    client.post(P + "/faktury/nova", data=_invoice_form(1, number), follow_redirects=False)
    for path, kind, extension in (("xml", "attachment", "xml"), ("pdf", "inline", "pdf"),
                                  ("pdf?download=1", "attachment", "pdf")):
        response = client.get(f"{P}/faktury/1/{path}")
        assert response.status_code == 200
        value = response.headers["content-disposition"]
        assert value.startswith(f'{kind}; filename="{ascii_name}.{extension}"; filename*=UTF-8\'\'')
        assert unquote(value.partition("UTF-8''")[2]) == f"{name}.{extension}"
    assert list(pypdf.PdfReader(io.BytesIO(response.content)).attachments) == [ascii_name + ".xml"]
    token = db.use(profile.path)
    try:
        assert invoices.load(1).number == number
    finally:
        db.release(token)


def test_archived_partner_stays_on_existing_invoice(data_dir, monkeypatch):
    monkeypatch.setattr(validate, "validate", lambda _xml: validate.Result())
    profile = profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(P + "/partneri/novy", data={"name": "Starý zákazník", "city": "Košice"})
    client.post(P + "/partneri/novy", data={"name": "Iný zákazník"})
    client.post(P + "/faktury/nova", data=_invoice_form(1, "STARA"), follow_redirects=False)
    token = db.use(profile.path)
    try:
        with db.tx() as c:
            c.execute("UPDATE partners SET archived = 1, city = 'Žilina' WHERE id = 1")

        def options(text):
            select, = html.fromstring(text).xpath("//select[@name='partner_id']")
            return select.xpath("option[@value!='']/@value"), select.xpath("option[@selected]/@value")

        edit = P + "/faktury/1/upravit"
        page = client.get(edit).text
        assert options(page) == (["2", "1"], ["1"]) and "(archivovaný)" in page
        form = _invoice_form(1, "STARA") | {"note": "Nová poznámka"}
        assert options(client.post(edit, data=form | {"price": ["abc"]}).text)[1] == ["1"]
        assert client.post(edit, data=form, follow_redirects=False).status_code == 303
        inv = invoices.load(1)
        assert (inv.note, inv.partner_id, inv.buyer["city"]) == ("Nová poznámka", 1, "Košice")

        assert options(client.get(P + "/faktury/nova").text) == (["2"], [])
        copy = client.get(P + "/faktury/nova?kopia=1").text
        assert options(copy) == (["2"], []) and "Pôvodný odberateľ je archivovaný" in copy
    finally:
        db.release(token)


def test_missing_peppol_identifier_is_explained(data_dir):
    profiles.create("Firma", "test")
    client = FormClient(app)
    client.post(P + "/nastavenia", data={"company_dic": "2020123456"})
    client.post(P + "/partneri/novy", data={"name": "Zákazník", "country": "SK", "ico": "12345678"})
    client.post(P + "/faktury/nova", data=_invoice_form(1, "BEZ-DIC"), follow_redirects=False)
    detail = P + "/faktury/1"
    page = client.get(detail).text
    assert "Odberateľovi chýba DIČ" in page and "Tvojej firme" not in page and "PEPPOL-EN16931-CL008" in page

    client.post(P + "/partneri/1", data={"name": "Zákazník", "country": "SK", "dic": "2021987654"})
    client.post(detail + "/upravit", data=_invoice_form(1, "BEZ-DIC") | {"refresh_snapshots": "1"})
    page = client.get(detail).text
    assert "elektronickú adresu" not in page and "PEPPOL-EN16931-CL008" not in page


# ---------------- VAT number check (VIES) ----------------

def _fake_vies(monkeypatch, payload):
    from app import vies
    sent = []

    def post(data):
        sent.append(data)
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(vies, "_post", post)
    return sent


def test_vies_split_and_address():
    from app import vies
    assert vies.split(" sk 2020 555 555 ") == ("SK", "2020555555")
    assert vies.split("GR123456789") == ("EL", "123456789")
    with pytest.raises(ValueError):
        vies.split("2020555555")
    assert vies.parse_address("Ukážková 28\n90001 Bratislava - Ružinov\nSlovensko") == (
        "Ukážková 28", "90001", "Bratislava - Ružinov")
    assert vies.parse_address("Na Pankráci 1\n140 00 Praha 4") == ("Na Pankráci 1", "14000", "Praha 4")
    assert vies.parse_address("Somewhere without zip") == ("Somewhere without zip", "", "")


def test_vies_valid(monkeypatch, seeded):
    sent = _fake_vies(monkeypatch, {
        "countryCode": "SK", "vatNumber": "2020555555", "requestDate": "2026-12-20T10:00:00Z",
        "valid": True, "name": "Vzorová Firma, a.s.",
        "address": "Ukážková 28\n90001 Bratislava\nSlovensko"})
    r = FormClient(app).get(P + "/overit-ic-dph", params={"ic_dph": "SK 2020555555"}).json()
    assert sent == [{"countryCode": "SK", "vatNumber": "2020555555"}]
    assert r["valid"] is True and r["name"] == "Vzorová Firma, a.s."
    assert (r["street"], r["zip"], r["city"], r["checked_at"]) == ("Ukážková 28", "90001", "Bratislava", "2026-12-20")


def test_vies_invalid_and_errors(monkeypatch):
    from app import vies
    _fake_vies(monkeypatch, {"countryCode": "SK", "vatNumber": "1", "valid": False,
                             "name": "---", "address": "---", "requestDate": "2026-12-20T10:00:00Z"})
    r = vies.check("SK1234567890")
    assert r.valid is False and r.name == "" and r.address == ""
    _fake_vies(monkeypatch, {"actionSucceed": False, "errorWrappers": [{"error": "MS_UNAVAILABLE"}]})
    r = vies.check("SK1234567890")
    assert r.valid is None and "nedostupný" in r.error
    _fake_vies(monkeypatch, OSError("no network"))
    r = vies.check("SK1234567890")
    assert r.valid is None and "spojiť" in r.error
    assert vies.check("").valid is None


def test_vies_button_on_forms(seeded):
    client = FormClient(app)
    for url in (P + "/nastavenia", P + "/partneri/novy", f"{P}/partneri/{seeded}"):
        html = client.get(url).text
        assert f'data-vies-url="{P}/overit-ic-dph"' in html and "vies.js" in html
