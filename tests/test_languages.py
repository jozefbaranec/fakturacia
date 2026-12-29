"""PDF of an invoice in Slovak, German and English. The XML must not depend on it."""

import io
import json
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pypdf
import pytest
from lxml import html

from app import calc, db, invoices, mailer, pdf, profiles, ubl, vat
from app.languages import LANGUAGES
from app.main import app
from tests.web_client import FormClient

ROOT = Path(__file__).resolve().parents[1]
P = "/p/jazyky"
SK, DE, EN = LANGUAGES.values()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Moja Firma s.r.o.", "jazyky").path)
    try:
        db.save_settings({"company_name": "Moja Firma s.r.o.", "company_dic": "2020123456",
                          "company_ico": "12345678", "company_ic_dph": "SK2020123456",
                          "iban": "SK31 1200 0000 1987 4263 7541", "issued_by": "Test"})
        client = FormClient(app, follow_redirects=False)
        client.post(P + "/partneri/novy", data={
            "name": "Muster GmbH", "country": "AT", "ic_dph": "ATU12345678", "email": "a@muster.at",
            "pdf_language": "de"})
        yield client
    finally:
        db.release(token)


@pytest.fixture
def emails(monkeypatch):
    sent = []

    def send(**kwargs):
        sent.append(kwargs)
        return mailer.Delivery([kwargs["to"]], [], [], {})
    monkeypatch.setattr(mailer, "send", send)
    monkeypatch.setattr(mailer, "setup_error", lambda *a: "")
    return sent


def _save(**header):
    h = invoices.defaults_for_new(db.get_settings(), 1) | {
        "vat_regime": vat.DOMESTIC, "issue_date": "2026-12-20", "due_date": "2027-01-03"} | header
    rates = ("23", "5") if h["vat_regime"] == vat.DOMESTIC else ("0", "0")
    return invoices.load(invoices.save(None, h, [
        calc.Line("Práca", Decimal("1.5"), "hod", Decimal("1000.125"), Decimal(rates[0])),
        calc.Line("Licencia", Decimal("1"), "krabica", Decimal("100"), Decimal(rates[1]))], True))


def _text(data):
    return " ".join(" ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages).split())


def _selected(response):
    return html.fromstring(response.text).xpath("//select[@name='pdf_language']/option[@selected]/@value")


def test_every_text_of_the_pdf_is_translated():
    template = (ROOT / "app/templates/invoice_pdf.html").read_text(encoding="utf-8")
    used = {text for _, text in re.findall(r"""_\((['"])(.+?)\1\)""", template)}
    assert len(used) > 30
    for language in (DE, EN):
        assert used <= set(language.texts)
    assert set(DE.texts) == set(EN.texts) and set(DE.units) == set(EN.units) <= set(calc.UNITS)


@pytest.mark.parametrize("language,amount,foreign,price,number,day", [
    (SK, "-1 234,50 €", "1 234,50 CZK", "0,125 €", "1,5", "03.01.2027"),
    (DE, "-1.234,50 €", "1.234,50 CZK", "0,125 €", "1,5", "03.01.2027"),
    (EN, "-€1,234.50", "CZK 1,234.50", "€0.125", "1.5", "3 Jan 2027"),
])
def test_formats(language, amount, foreign, price, number, day):
    found = (language.money(Decimal("-1234.5")), language.money(Decimal("1234.5"), "CZK"),
             language.unit_price(Decimal("0.125")), language.num(Decimal("1.50")), language.date("2027-01-03"))
    assert tuple(f.replace("\u00a0", " ") for f in found) == (amount, foreign, price, number, day)


@pytest.mark.parametrize("code,expected,missing", [
    ("sk", ["Faktúra", "Dátum vystavenia", "1 000,125 €", "hod", "Strana 1"], ["Rechnung", "Invoice"]),
    ("de", ["Rechnung", "USt-IdNr. (IČ DPH)", "1.000,125 €", "Std.", "Seite 1", "03.01.2027"], ["Faktúra", "Dátum vystavenia"]),
    ("en", ["Invoice", "VAT ID (IČ DPH)", "€1,000.125", "hrs", "Page 1", "3 Jan 2027"], ["Faktúra", "Dátum vystavenia"]),
])
def test_pdf(client, code, expected, missing):
    text = _text(pdf.build(_save(pdf_language=code)))
    assert [e for e in expected if e not in text] == []
    assert [m for m in missing if m in text] == []
    assert "Práca" in text and "krabica" in text  # written by the user


@pytest.mark.parametrize("regime", [vat.DOMESTIC, vat.EU_SERVICES, vat.EU_GOODS])
def test_xml_is_the_same_in_all_languages(client, regime):
    inv = _save(vat_regime=regime)
    versions = [inv.in_language(code) for code in LANGUAGES]
    assert len({ubl.build(v) for v in versions}) == 1
    embedded = [next(iter(pypdf.PdfReader(io.BytesIO(pdf.build(v))).attachments.values())) for v in versions]
    assert embedded == [[ubl.build(inv)]] * 3


@pytest.mark.parametrize("regime,german,english", [
    (vat.EU_SERVICES, "Steuerschuldnerschaft des Leistungsempfängers", "Reverse charge"),
    (vat.EU_GOODS, "Steuerfreie innergemeinschaftliche Lieferung", "VAT-exempt intra-Community supply"),
])
def test_vat_statement(regime, german, english):
    for country in ("CZ", "AT"):  # the default statement contains German only for Austria and Germany
        stored = vat.default_text(regime, country)
        shown = vat.in_language(regime, stored, "de")
        assert shown.startswith(stored) and shown.count(german) == 1
        assert vat.in_language(regime, stored, "en") == vat.in_language(regime, stored, "sk") == stored
    assert vat.in_language(regime, "Vlastný text", "en") == f"Vlastný text / {english}"


def test_partner_language_is_only_the_default(client):
    assert _selected(client.get(P + "/faktury/nova?partner_id=1")) == ["de"]
    inv = _save(pdf_language="en")
    with db.tx() as c:
        c.execute("UPDATE partners SET pdf_language = 'sk'")
    assert _selected(client.get(P + "/partneri/1")) == ["sk"]
    assert _selected(client.get(P + f"/faktury/{inv.id}/upravit")) == ["en"]
    assert _selected(client.get(P + f"/faktury/nova?kopia={inv.id}")) == ["en"]
    assert "<html lang=\"en\">" in client.get(P + f"/faktury/{inv.id}/nahlad").text


def test_unknown_language_is_refused(client):
    inv = _save()
    with pytest.raises(ValueError, match="jazyk PDF"):
        _save(number="2", pdf_language="fr")
    assert "err=" in client.post(P + f"/faktury/{inv.id}/jazyk", data={"pdf_language": "fr"}).headers["location"]
    assert "Vyber jazyk PDF" in client.post(P + "/partneri/1", data={"name": "X", "pdf_language": "fr"}).text
    assert invoices.load(inv.id).pdf_language == "de"


def test_older_database_is_slovak(tmp_path, monkeypatch):
    path = tmp_path / "stara.sqlite"
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:10])
        db.init(path, cache=False)
    c = db.connect(path)
    c.execute("INSERT INTO partners (name) VALUES ('Starý')")
    c.commit()
    c.close()
    db.init(path, cache=False)
    c = db.connect(path)
    assert c.execute("SELECT pdf_language FROM partners").fetchone()[0] == "sk"
    c.close()


# ---------- sending ----------

def test_question_before_sending(client, emails):
    inv = _save()
    response = client.get(P + f"/faktury/{inv.id}/odoslat")
    page = html.fromstring(response.text)
    assert _selected(response) == ["de"]
    assert page.xpath("//input[@name='subject']/@value") == [f"Rechnung {inv.number}"]
    assert "fällig am 03.01.2027" in page.xpath("//textarea[@name='body']")[0].text
    assert "due on 3\u00a0Jan\u00a02027" in page.xpath("//option[@value='en']/@data-body")[0]


def test_sent_language_is_remembered(client, emails):
    inv = _save()
    client.post(P + f"/faktury/{inv.id}/odoslat",
                data={"to": "a@muster.at", "subject": "s", "body": "", "pdf_language": "en"})
    assert "Amount due" in _text(emails[0]["attachments"][0][1])
    assert invoices.load(inv.id).pdf_language == "en"


def test_failed_sending_keeps_the_choice_but_not_in_the_invoice(client, emails, monkeypatch):
    def fail(**kwargs):
        raise ValueError("server nefunguje")
    monkeypatch.setattr(mailer, "send", fail)
    inv = _save()
    response = client.post(P + f"/faktury/{inv.id}/odoslat",
                           data={"to": "a@muster.at", "subject": "s", "body": "", "pdf_language": "en"})
    assert _selected(client.get(response.headers["location"])) == ["en"]
    assert invoices.load(inv.id).pdf_language == "de"


def test_retry_for_refused_addresses_keeps_the_language(client, emails, monkeypatch):
    monkeypatch.setattr(mailer, "send", lambda **k: mailer.Delivery(["a@b.at", "zla@b.at"], [], [], {"zla@b.at": "550"}))
    inv = _save()
    response = client.post(P + f"/faktury/{inv.id}/odoslat",
                           data={"to": "a@b.at, zla@b.at", "subject": "s", "body": "", "pdf_language": "en"})
    assert html.fromstring(response.text).xpath("//input[@name='pdf_language']/@value") == ["en"]


def test_own_template_for_a_language(client, emails):
    client.post(P + "/nastavenia", data={"email_subject_de": "Neue Rechnung {cislo}"})
    inv = _save()
    assert mailer.message(inv, db.get_settings(), "de")[0] == f"Neue Rechnung {inv.number}"
    assert mailer.message(inv, db.get_settings(), "sk")[0] == f"Faktúra {inv.number}"


SCRIPT = """
const bind = require(process.argv[1]).bind;
const { subject, body, chosen } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const options = [["sk", "Faktúra", "Dobrý deň\\r\\nFirma"], ["de", "Rechnung", "Guten Tag"]].map(
  ([value, subject, body]) => ({ value, dataset: { subject, body } }));
const language = Object.assign(new EventTarget(), { options, selectedOptions: [options[chosen]] });
const form = { language, subject: { value: subject }, body: { value: body } };
bind(form);
language.dispatchEvent(new Event("change"));
console.log(JSON.stringify([form.subject.value, form.body.value]));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("subject,body,expected", [
    ("Faktúra", "Dobrý deň\nFirma", ["Rechnung", "Guten Tag"]),
    ("Moja faktúra", "Dobrý deň\nFirma", ["Moja faktúra", "Guten Tag"]),
    ("Faktúra", "Dobrý deň, pán Novák", ["Rechnung", "Dobrý deň, pán Novák"]),
])
def test_message_follows_the_language_until_edited(subject, body, expected):
    run = subprocess.run(["node", "-e", SCRIPT, str(ROOT / "app/static/language.js")],
                         input=json.dumps({"subject": subject, "body": body, "chosen": 1}),
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == expected
